"""Product authorization and continuation with the real scheduler and a fixed provider."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from uuid import UUID, uuid4

import pytest
from test_basic_quiz_api import browsers, check  # noqa: F401
from test_basic_quiz_generation import STACK_QUIZ, item
from test_basic_quiz_worker import FixedQuizGateway, dispatch, grant, passing_item_audit, status
from test_course_output import configure
from test_course_topics import STACK, material
from test_free_course_api import dbwork, migrate  # noqa: F401

from app.agents.basic_quiz_item_review import QUIZ_ITEM_REVIEW_POLICY
from app.services.basic_quiz_preparation import can_prepare
from app.services.basic_quiz_store import _publish_reviewed, read_candidate, read_quiz_context
from app.services.basic_quiz_worker import basic_quiz_worker, recover_preparations
from app.services.course_runtime import activate_dispatch, bind_dispatch_scope
from app.services.course_step_store import JobScope, one, query
from app.services.course_topics import read_topic_work
from app.services.generated_classrooms import save_generated_classroom


async def product_publication(sessions, owner, *, automatic=True, policy="product"):
    course, job = uuid4(), uuid4()
    async with sessions.begin() as db:
        await activate_dispatch(db, drained=True)
        await query(
            db,
            """
            INSERT INTO om_course_jobs(id,user_id,course_id,idempotency_key,goal,state,progress)
            VALUES (:job,:owner,:course,:key,'栈','queued',
              '{"handout":{"status":"failed","error":"BUDGET"}}')
            """,
            job=job,
            owner=owner,
            course=course,
            key=str(job),
        )
        grant_id = None
        if policy == "trial":
            grant_id = uuid4()
            await query(
                db,
                """
                INSERT INTO om_run_grants(id,expires_at,call_limit,byte_limit,token_limit)
                VALUES (:id,'infinity',1,5000,5000)
                """,
                id=grant_id,
            )
        binding = await bind_dispatch_scope(db, JobScope(owner, job), grant=grant_id)
        assert binding is not None
        if policy == "revoked":
            await query(db, "UPDATE om_run_grants SET revoked=true WHERE id=:id", id=binding.grant)
        result = material(course, "栈", STACK)
        await save_generated_classroom(db, owner, course, "栈", result, prepare_quiz=automatic)
        await query(
            db,
            """
            UPDATE om_course_jobs SET state='succeeded',published_course_id=:course WHERE id=:job
            """,
            job=job,
            course=course,
        )
        await save_generated_classroom(db, owner, course, "栈", result, prepare_quiz=automatic)
        work = await read_topic_work(db, owner, course)
    return course, work.source.version, binding.grant


def command(browser, course, version, generation, key=None):
    return browser.post(
        f"/api/courses/{course}/basic-quiz/prepare",
        json={"course_id": str(course), "course_version": version, "generation": generation},
        headers={"Idempotency-Key": key or uuid4().hex},
    )


def test_product_auto_prepares_each_stage_without_grant_seeding(browsers, monkeypatch):  # noqa: F811
    owner, first, _, _ = browsers

    async def run(sessions):
        course, version, classroom = await product_publication(sessions, owner)
        async with sessions() as db:
            assert (
                await one(
                    db,
                    """
                SELECT 1 FROM basic_quiz_prepare_grants WHERE course_id=:course
                """,
                    course=course,
                )
                is None
            )
        adapter = FixedQuizGateway()
        configure(monkeypatch, adapter, structured_adapter=adapter)
        tasks = [asyncio.create_task(basic_quiz_worker(sessions)) for _ in range(2)]
        try:
            async with asyncio.timeout(8):
                while True:
                    row = await status(sessions, course, version)
                    if row is not None and row["state"] == "ready":
                        break
                    await asyncio.sleep(0.02)
        finally:
            for task in tasks:
                task.cancel()
            for outcome in await asyncio.gather(*tasks, return_exceptions=True):
                assert isinstance(outcome, asyncio.CancelledError)
        assert not await dispatch(sessions, adapter)
        assert adapter.stages == ["topics", "questions", "review"]
        assert (await status(sessions, course, version))["state"] == "ready"
        async with sessions() as db:
            result = await one(
                db,
                """
                SELECT count(*) AS total, count(DISTINCT g.id) AS grants,
                    bool_and(g.authorization_kind='product' AND g.used_calls=1) AS billed
                FROM basic_quiz_prepare_grants b JOIN om_run_grants g ON g.id=b.grant_id
                WHERE b.course_id=:course AND g.id<>:classroom
                """,
                course=course,
                classroom=classroom,
            )
            assert tuple(result.values()) == (3, 3, True)
            row = await one(
                db,
                """
                SELECT j.state,j.progress->'handout' AS handout,g.used_calls
                FROM om_course_jobs j CROSS JOIN om_run_grants g
                WHERE j.course_id=:course AND g.id=:classroom
                """,
                course=course,
                classroom=classroom,
            )
            assert row["state"] == "succeeded"
            assert row["handout"] == {"status": "failed", "error": "BUDGET"}
            assert row["used_calls"] == 0
        return course

    course = dbwork(run)
    assert check(first.get(f"/api/courses/{course}/basic-quiz"), 200)["state"] == "ready"


@pytest.mark.parametrize("historical", [False, True])
def test_manual_prepare_and_continue_same_stage(browsers, historical):  # noqa: F811
    owner, first, other, visitor = browsers
    course, version, _ = dbwork(
        lambda sessions: product_publication(sessions, owner, automatic=not historical)
    )
    path = f"/api/courses/{course}/basic-quiz"
    for _ in range(2):
        assert check(first.get(path), 200)["state"] == "not_started"

    async def no_grant(sessions):
        async with sessions() as db:
            assert (
                await one(
                    db,
                    """
                SELECT 1 FROM basic_quiz_prepare_grants WHERE course_id=:course
                """,
                    course=course,
                )
                is None
            )
            assert (
                await one(
                    db,
                    """
                SELECT 1 FROM basic_quiz_preparations WHERE course_id=:course
                """,
                    course=course,
                )
                is None
            )

    dbwork(no_grant)
    if historical:

        async def old_publication_notice(sessions):
            async with sessions.begin() as db:
                await query(
                    db,
                    """
                    UPDATE basic_quiz_topic_manifests SET auto_prepare=true
                    WHERE course_id=:course AND course_version=:version
                """,
                    course=course,
                    version=version,
                )

        dbwork(old_publication_notice)
        assert not dbwork(lambda sessions: dispatch(sessions, FixedQuizGateway()))
        check(command(first, course, version, 0), 202)
    check(command(other, course, version, 0), 404, "NOT_FOUND")
    check(command(visitor, course, version, 0), 404, "NOT_FOUND")

    async def stop(sessions):
        adapter = FixedQuizGateway()
        adapter.refuse_stage = "questions"
        assert await dispatch(sessions, adapter)
        assert await dispatch(sessions, adapter)
        assert not await dispatch(sessions, adapter)
        assert adapter.stages == ["topics", "questions"]

    dbwork(stop)
    failed = check(first.get(path), 200)
    assert failed["state"] == "failed" and failed["retryable"]
    check(command(first, course, "old-version", 1), 409, "STALE_VERSION")
    key = uuid4().hex
    continued = check(command(first, course, version, 1, key), 202)
    assert continued["stage"] == "questions" and continued["generation"] == 2
    assert check(command(first, course, version, 1, key), 202) == continued
    check(command(first, course, version, 1), 409, "STALE_GENERATION")

    async def finish(sessions):
        adapter = FixedQuizGateway()
        assert await dispatch(sessions, adapter)
        assert await dispatch(sessions, adapter)
        assert not await dispatch(sessions, adapter)
        assert adapter.stages == ["questions", "review"]

    dbwork(finish)
    assert check(first.get(path), 200)["state"] == "ready"


@pytest.mark.parametrize("policy", ["trial", "revoked", "disabled", "quiz_trial"])
def test_ineligible_course_does_not_get_product_grants(browsers, monkeypatch, policy):  # noqa: F811
    owner, first, _, _ = browsers

    async def run(sessions):
        course, version, parent = await product_publication(sessions, owner, policy=policy)
        if policy == "quiz_trial":
            trial = await grant(sessions, owner, course, version, "topics")
            async with sessions.begin() as db:
                await query(db, "UPDATE om_run_grants SET revoked=true WHERE id=:id", id=trial)
        async with sessions() as db:
            assert await can_prepare(db, owner, course, version, "questions") is False
        adapter = FixedQuizGateway()
        assert not await dispatch(sessions, adapter)
        assert adapter.stages == []
        assert await status(sessions, course, version) is None
        if policy == "disabled":
            # Keep this notice dormant after the fixture re-enables generation.
            async with sessions.begin() as db:
                await query(db, "UPDATE om_run_grants SET revoked=true WHERE id=:id", id=parent)
        return course, version

    if policy == "disabled":
        monkeypatch.setenv("EDUMIND_OM_GENERATION_DEV", "0")
    course, version = dbwork(run)
    assert check(first.get(f"/api/courses/{course}/basic-quiz"), 200)["state"] == "unavailable"
    check(command(first, course, version, 0), 409, "NOT_READY")


def test_existing_missing_grant_stop_can_continue_without_restarting_topics(browsers):  # noqa: F811
    owner, first, _, _ = browsers

    async def seed(sessions):
        course, version, _ = await product_publication(sessions, owner)
        adapter = FixedQuizGateway()
        assert await dispatch(sessions, adapter)
        async with sessions.begin() as db:
            await query(
                db,
                """
                UPDATE basic_quiz_preparations SET state='failed',retryable=false
                WHERE course_id=:course
                """,
                course=course,
            )
            await query(
                db,
                """
                INSERT INTO basic_quiz_build_failures
                    (attempt_id,stage,course_id,course_version,reason)
                VALUES (:id,'questions',:course,:version,'TRIAL_AUTHORIZATION_UNAVAILABLE')
                """,
                id=uuid4(),
                course=course,
                version=version,
            )
        return course, version

    course, version = dbwork(seed)
    path = f"/api/courses/{course}/basic-quiz"
    failed = check(first.get(path), 200)
    assert failed["state"] == "failed" and failed["retryable"]
    assert check(command(first, course, version, 1), 202)["stage"] == "questions"

    async def resume(sessions):
        adapter = FixedQuizGateway()
        for _ in range(2):
            assert await dispatch(sessions, adapter)
        assert adapter.stages == ["questions", "review"]

    dbwork(resume)
    assert check(first.get(path), 200)["state"] == "ready"


def test_explicit_trial_limit_is_neither_replenished_nor_promoted(browsers):  # noqa: F811
    owner, first, _, _ = browsers

    async def run(sessions):
        course, version, _ = await product_publication(sessions, owner)
        trial = await grant(sessions, owner, course, version, "topics")
        async with sessions.begin() as db:
            await query(db, "UPDATE om_run_grants SET call_limit=1 WHERE id=:id", id=trial)
        adapter = FixedQuizGateway()
        assert await dispatch(sessions, adapter)
        assert not await dispatch(sessions, adapter)
        assert adapter.stages == ["topics"]
        async with sessions() as db:
            row = await one(
                db,
                """
                SELECT g.authorization_kind,g.used_calls,g.call_limit
                FROM basic_quiz_prepare_grants b JOIN om_run_grants g ON g.id=b.grant_id
                WHERE b.course_id=:course
                """,
                course=course,
            )
            assert tuple(row.values()) == ("trial", 1, 1)
        return course, version

    course, version = dbwork(run)
    state = check(first.get(f"/api/courses/{course}/basic-quiz"), 200)
    assert state["state"] == "failed" and not state["retryable"]
    check(command(first, course, version, 1), 409, "NOT_READY")


@pytest.mark.parametrize("case", ["continue", "budget", "retained"])
def test_continue_starts_new_round_only_after_zero_usable_questions(browsers, case):  # noqa: F811
    owner, browser, other, _ = browsers
    first, second = STACK_QUIZ["questions"][:2]
    bad = {field: value for field, value in first.items() if field != "answer"}
    questions = [bad, second] if case == "retained" else [bad]
    adapter = FixedQuizGateway(questions={"questions": questions})

    async def exhausted(sessions):
        course, version, _ = await product_publication(sessions, owner)
        grants = {
            stage: await grant(sessions, owner, course, version, stage)
            for stage in ("topics", "questions", "review")
        }
        async with sessions.begin() as db:
            await query(
                db, "UPDATE om_run_grants SET call_limit=:limit WHERE id=:id",
                limit=3 if case == "budget" else 4, id=grants["questions"],
            )
        for _ in range(5 if case == "retained" else 4):
            assert await dispatch(sessions, adapter)
        assert not await dispatch(sessions, adapter)
        row = await status(sessions, course, version)
        assert row["state"] == ("ready" if case == "retained" else "failed")
        return course, version, grants["questions"]

    course, version, question_grant = dbwork(exhausted)
    path = f"/api/courses/{course}/basic-quiz"
    failed = check(browser.get(path), 200)
    assert check(browser.get(path), 200) == failed
    check(other.get(path), 404, "NOT_FOUND")
    if case == "retained":
        assert failed["state"] == "ready" and len(failed["questions"]) == 1
        assert failed["questions"][0]["prompt"] == second["prompt"]
    else:
        assert failed["state"] == "failed" and failed["retryable"] == (case == "continue")
    if case != "continue":
        check(command(browser, course, version, 1), 409, "NOT_READY")
        return

    same = uuid4().hex
    with ThreadPoolExecutor(max_workers=3) as pool:
        both = [pool.submit(command, browser, course, version, 1, same) for _ in range(2)]
        returned = [check(future.result(), 202) for future in both]
    assert returned[0] == returned[1]
    assert (returned[0]["generation"], returned[0]["stage"]) == (2, "questions")
    check(command(browser, course, version, 1), 409, "STALE_GENERATION")

    def replacement(request):
        target, = json.loads(request.prompt.messages[-1].content)["targets"]
        assert target["position"] == target["attempt"] == 1
        assert target["revision"] == 4 and target["issues"] == ["INVALID_REPAIR_OUTPUT"]
        assert target["topic_ids"] == first["topic_ids"]
        return {"items": [{"position": 1, "revision": 4, "question": first}]}

    async def resume(sessions):
        row = await status(sessions, course, version)
        async with sessions() as db:
            context = await read_quiz_context(db, owner, course)
            checkpoint = await read_candidate(db, owner, context, row["candidate_id"])
            assert checkpoint.batch.round_base == 3
        restarted = FixedQuizGateway()
        restarted.repair_response = replacement
        for _ in range(2):
            await asyncio.gather(dispatch(sessions, restarted), dispatch(sessions, restarted))
        assert restarted.stages == ["questions", "review"]
        assert not await dispatch(sessions, restarted)
        async with sessions() as db:
            accounting = await one(
                db, "SELECT used_calls,used_tokens,reserved_calls FROM om_run_grants WHERE id=:id",
                id=question_grant,
            )
            assert tuple(accounting.values()) == (4, 80, 0)

    dbwork(resume)
    ready = check(browser.get(path), 200)
    assert ready["state"] == "ready" and len(ready["questions"]) == 1
    assert check(command(browser, course, version, 1, same), 202) == returned[0]


@pytest.mark.parametrize("count", [8, 7, 2, 1, 0])
def test_publish_actual_qualified_count_and_score_only_published_questions(browsers, count):  # noqa: F811
    owner, first, other, _ = browsers
    payload = deepcopy(STACK_QUIZ)
    payload["questions"].extend(
        item("fill", f"容量为 {size} 的空栈压入 2 个元素，还剩几个空位？填整数。",
             str(size - 2), f"{size} 减 2 等于 {size - 2}。")
        for size in range(5, 10)
    )
    essay = payload["questions"][2]
    essay["topic_ids"] = ["topic-2"]
    essay["dimensions"]["importance"] = "拓展"
    if count <= 2:
        selected = {3} if count == 1 else {1, 3} if count == 2 else set()
    else:
        selected = set(range(1, count + 1))

    class Gateway(FixedQuizGateway):
        async def generate_structured(self, request):
            result = await super().generate_structured(request)
            if request.stage == "topics":
                result.value["topics"][1]["importance"] = "拓展"
            return result

    def reviewed(request):
        audit = passing_item_audit(request)
        related = set()
        if count == 2:
            audit["relationships"] = [
                {"kind": "reveals_answer", "source": 2, "target": 4},
                {"kind": "depends_on", "source": 5, "target": 1},
                {"kind": "duplicate", "source": 6, "target": 7},
            ]
            related = {2, 4, 5, 6, 7}
        for verdict in audit["items"]:
            if verdict["address"]["position"] not in selected | related:
                verdict.update(verdict="reject", issues=["unsupported"])
        return audit

    async def run(sessions):
        course, version, _ = await product_publication(sessions, owner)
        adapter = Gateway(questions=payload)
        adapter.review_response = reviewed
        for _ in range(3 if count == 8 else 5):
            results = await asyncio.gather(dispatch(sessions, adapter), dispatch(sessions, adapter))
            assert sum(results) == 1
        assert not await dispatch(sessions, adapter)
        assert adapter.stages == ["topics", "questions", "review"] + (
            [] if count == 8 else ["questions", "questions"]
        )
        row = await status(sessions, course, version)
        assert row["state"] == ("ready" if count else "failed")
        async with sessions() as db:
            context = await read_quiz_context(db, owner, course)
            assert context.topics.topics[1].importance == "拓展"
            stored = await read_candidate(db, owner, context, row["candidate_id"])
            entries = await one(
                db,
                """
                SELECT count(*) AS papers,count(k.paper_id) AS keys
                FROM basic_quiz_papers p LEFT JOIN basic_quiz_scoring_keys k ON k.paper_id=p.id
                WHERE p.course_id=:course
                """,
                course=course,
            )
            assert tuple(entries.values()) == (int(bool(count)),) * 2
        return course, context, stored

    course, context, stored = dbwork(run)
    path = f"/api/courses/{course}/basic-quiz"
    visible = check(first.get(path), 200)
    check(other.get(path), 404, "NOT_FOUND")
    if not count:
        assert visible["state"] == "failed" and visible["retryable"]
        return

    assert visible["state"] == "ready"
    questions = visible["questions"]
    assert len(questions) == count
    assert [q["prompt"] for q in questions] == [
        q["prompt"] for position, q in enumerate(payload["questions"], 1) if position in selected
    ]
    assert all("answer" not in q and "explanation" not in q for q in questions)
    scope = {key: visible[key] for key in ("course_id", "course_version", "paper_id")}
    drafted = first.put(
        path + "/draft",
        json={
            **scope, "revision": 0, "focus": questions[-1]["question_id"],
            "answers": [{
                "question_id": q["question_id"], "version": q["version"],
                "value": "我的推导" if q["kind"] == "essay" else [q["options"][0]["id"]],
            } for q in questions if q["kind"] == "essay" or q.get("options")],
        },
        headers={"Idempotency-Key": uuid4().hex},
    )
    assert drafted.status_code == 200 and drafted.json()["revision"] == 1
    submit = {
        **scope, "revision": 1, "confirm_blanks": True,
    }
    key = {"Idempotency-Key": uuid4().hex}
    submitted = check(first.post(path + "/submissions", json=submit, headers=key), 200)
    assert len(submitted["items"]) == count
    expected = {
        entry["question"]["question_id"]: [topic["id"] for topic in entry["topics"]]
        for entry in submitted["items"] if entry["result"] in ("correct", "incorrect")
    }
    if count == 1:
        answer, = submitted["items"]
        assert answer["result"] == "self" and answer["reference"] == essay["answer"]
        assert [topic["id"] for topic in answer["topics"]] == ["topic-2"]
        assert expected == {}
    if count == 2:
        assert list(expected.values()) == [["topic-1"]]

    async def replay(sessions):
        async def repeat():
            async with sessions.begin() as db:
                return await _publish_reviewed(
                    db, owner, context, stored.id, stored.digest, QUIZ_ITEM_REVIEW_POLICY
                )

        copies = await asyncio.gather(repeat(), repeat())
        assert all(
            copy.id == UUID(scope["paper_id"]) and copy.questions == questions for copy in copies
        )
        async with sessions() as db:
            evidence = await query(
                db, "SELECT question_id,topic_ids FROM basic_quiz_evidence WHERE submission_id=:id",
                id=UUID(submitted["submission_id"]),
            )
            assert dict(evidence.tuples().all()) == expected
            draft = await one(
                db, "SELECT revision,focus FROM basic_quiz_drafts WHERE paper_id=:id",
                id=UUID(scope["paper_id"]),
            )
            assert tuple(draft.values()) == (1, questions[-1]["question_id"])

    dbwork(replay)
    assert check(first.post(path + "/submissions", json=submit, headers=key), 200) == submitted
    assert check(first.get(path), 200) == submitted


@pytest.mark.parametrize("mode", ["late", "early", "empty", "revoked", "second"])
def test_repair_lease_boundary_uses_only_checked_questions(browsers, mode):  # noqa: F811
    owner, browser, _, _ = browsers
    first, second = STACK_QUIZ["questions"][:2]
    missing = {k: v for k, v in second.items() if k != "answer"}
    keep = mode not in {"empty", "second"}
    adapter = FixedQuizGateway(questions={"questions": [first, missing] if keep else [missing]})
    revision = 2 if mode == "second" else 3

    def replacement(request):
        target, = json.loads(request.prompt.messages[-1].content)["targets"]
        return {"items": [{
            "position": target["position"], "revision": target["revision"], "question": second,
        }]}

    async def run(sessions):
        course, version, parent = await product_publication(sessions, owner)
        for _ in range(revision + int(keep)):
            assert await dispatch(sessions, adapter)
        adapter.pause_stage = "questions"
        adapter.repair_response = replacement
        active = asyncio.create_task(dispatch(sessions, adapter))
        await asyncio.wait_for(adapter.sent.wait(), 5)
        running = await status(sessions, course, version)
        if mode != "early":
            async with sessions.begin() as db:
                await query(
                    db,
                    """
                    UPDATE basic_quiz_preparations
                    SET deadline_at=clock_timestamp()-interval '1 second' WHERE course_id=:course
                    """,
                    course=course,
                )
                await recover_preparations(db)
                if mode == "revoked":
                    await query(db, "UPDATE om_run_grants SET revoked=true WHERE id=:id", id=parent)
            assert (await status(sessions, course, version))["state"] == "unknown"
            assert not await dispatch(sessions, adapter)
        adapter.release.set()
        assert await active
        if mode == "early":
            assert await dispatch(sessions, adapter)
        for _ in range(2):
            assert not await dispatch(sessions, adapter)
        assert adapter.stages.count("questions") == revision
        row = await status(sessions, course, version)
        async with sessions() as db:
            receipt = await one(
                db,
                """
                SELECT r.calls,g.used_calls,g.reserved_calls FROM om_run_settlements r
                JOIN om_run_grants g ON g.id=r.grant_id WHERE r.attempt_id=:id
                """,
                id=running["attempt_id"],
            )
            assert tuple(receipt.values()) == (1, revision, 0)
            context = await read_quiz_context(db, owner, course)
            saved = await read_candidate(db, owner, context, row["candidate_id"])
            if mode != "revoked":
                assert saved.batch.items[-1].revision == revision
        return course, version

    course, version = dbwork(run)
    path = f"/api/courses/{course}/basic-quiz"
    current = check(browser.get(path), 200)
    if mode in {"early", "late"}:
        expected = [first, second] if mode == "early" else [first]
        assert current["state"] == "ready"
        assert [q["prompt"] for q in current["questions"]] == [q["prompt"] for q in expected]
        assert check(browser.get(path), 200) == current
        check(command(browser, course, version, 1), 409, "NOT_READY")
    elif mode == "revoked":
        assert current["state"] == "failed" and not current["retryable"]
        check(command(browser, course, version, 1), 409, "NOT_READY")
    else:
        assert current["state"] == "failed" and current["retryable"]
        same = uuid4().hex
        accepted = check(command(browser, course, version, 1, same), 202)
        assert check(command(browser, course, version, 1, same), 202) == accepted

        async def resume(sessions):
            resumed = FixedQuizGateway()
            resumed.repair_response = replacement
            assert await dispatch(sessions, resumed)
            prompt = resumed.question_requests[0].prompt
            target, = json.loads(prompt.messages[-1].content)["targets"]
            assert target["revision"] == revision + 1
            assert target["attempt"] == (1 if revision == 3 else 3)
            reason = "INVALID_REPAIR_OUTPUT" if revision == 3 else "MISSING_ANSWER"
            assert target["issues"] == [reason]
            assert await dispatch(sessions, resumed)
            assert not await dispatch(sessions, resumed)

        dbwork(resume)
        assert check(browser.get(path), 200)["state"] == "ready"


def test_revocation_after_dispatch_accounts_for_return_without_advancing(browsers):  # noqa: F811
    owner, first, _, _ = browsers

    async def run(sessions):
        course, version, parent = await product_publication(sessions, owner)
        adapter = FixedQuizGateway()
        adapter.pause_stage = "topics"
        active = asyncio.create_task(dispatch(sessions, adapter))
        try:
            await asyncio.wait_for(adapter.sent.wait(), 5)
            async with sessions.begin() as db:
                await query(db, "UPDATE om_run_grants SET revoked=true WHERE id=:id", id=parent)
            adapter.release.set()
            assert await active
        finally:
            if not active.done():
                active.cancel()
                await asyncio.gather(active, return_exceptions=True)
        assert not await dispatch(sessions, adapter)
        assert adapter.stages == ["topics"]
        async with sessions() as db:
            assert (await read_topic_work(db, owner, course)).manifest is None
            row = await one(
                db,
                """
                SELECT g.used_calls,g.reserved_calls FROM basic_quiz_prepare_grants b
                JOIN om_run_grants g ON g.id=b.grant_id WHERE b.course_id=:course
                """,
                course=course,
            )
            assert tuple(row.values()) == (1, 0)
        return course, version

    course, version = dbwork(run)
    state = check(first.get(f"/api/courses/{course}/basic-quiz"), 200)
    assert state["state"] == "failed" and not state["retryable"]
    check(command(first, course, version, 1), 409, "NOT_READY")
