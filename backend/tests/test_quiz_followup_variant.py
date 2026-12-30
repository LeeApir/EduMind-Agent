"""T039 HTTP and worker exercise with isolated PostgreSQL and fixed responses."""

import json
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_basic_quiz_answers import (
    answer,
    key,
    login,
    paper,  # noqa: F401
)
from test_basic_quiz_api import browsers, check  # noqa: F401
from test_basic_quiz_generation import PASS, REJECT, ReplayAdapter, item
from test_deepseek_responses import adapter as responses_adapter
from test_deepseek_responses import response as responses_body
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_quiz_followup_common import alembic
from test_quiz_followup_explanation import expect, submit
from test_quiz_followup_worker import POLICY

from app.api.quiz_followup_variant import router
from app.services import mistake_entries
from app.services.course_runtime import activate_dispatch
from app.services.course_step_store import one, query
from app.services.free_course_snapshots import SnapshotError
from app.services.provider_gateway import ProviderGateway, StructuredResult, TokenUsage
from app.services.quiz_followup_jobs import POLICY_ENV
from app.services.quiz_followup_variant_generation import VariantHandler
from app.services.quiz_followup_worker import dispatch_next, recover

APPROVED = {
    "review": PASS,
    "novelty": "distinct",
    "family": "infer remaining current stack top after interleaved pushes and pops",
}
BANKER_REVIEW = {
    **APPROVED,
    "family": "infer maximum demand from remaining demand and held allocation",
}
STACK = item(
    "single",
    "空栈依次压入 P、Q，弹出一次，再压入 R。下次弹出后栈顶是哪个元素？",
    [1],
    "第一次弹出 Q，压入 R 后栈中依次为 P、R。第二次弹出 R，栈顶为 P。",
    options=["P", "Q", "R"],
)
BANKER = item(
    "fill",
    "若已知已分配量是 5 且剩余需求是 2，最大需求是多少？请填整数。",
    "7",
    "最大需求等于已分配量与剩余需求之和，5 加 2 得 7。",
)


@pytest.fixture
def http(monkeypatch):
    app = FastAPI()
    app.include_router(router)
    monkeypatch.setenv(POLICY_ENV, json.dumps(POLICY))

    async def activate(sessions):
        async with sessions.begin() as db:
            await activate_dispatch(db, drained=True)

    dbwork(activate)

    def browser(actor):
        client = TestClient(
            app,
            base_url="https://testserver",
            headers={"Origin": "https://testserver", "X-CSRF-Token": actor.headers["X-CSRF-Token"]},
        )
        client.cookies.update(actor.cookies)
        return client

    return browser


def tick(adapter):
    async def run(sessions):
        return await dispatch_next(
            sessions,
            handlers={"variant": VariantHandler()},
            gateway_factory=lambda: ProviderGateway(adapter),
        )

    return dbwork(run)


def url_for(submission, question_id):
    return f"{submission}/items/{question_id}/variant"


def binding(body, original, generation=0):
    return {**body, "version": original["version"], "generation": generation}


def review_for(paper_data, *, both_wrong=False):
    _, _, _, _, _, _, questions = paper_data
    answers = {0: [questions[0]["options"][-1 if len(questions) == 4 else 0]["id"]]}
    if both_wrong:
        answers[1] = "91"
    return submit(paper_data, answers)


def surface(client, url, body, original, candidate, review, *, source=None):
    expect(
        client.post(url, json=binding(body, original), headers=key()),
        202,
        {"state": "running", "generation": 1},
    )
    generation = ReplayAdapter("variant", candidate)
    assert tick(generation)
    expect(client.get(url), 200, {"state": "running", "generation": 1})
    auditor = ReplayAdapter("review", review)
    assert tick(auditor)
    prompt = generation.payloads[0]
    assert set(prompt) == {"original", "original_reference", "original_dimensions", "goals"}
    if source is not None:
        assert prompt["original"] == source["question"]
        assert prompt["original_reference"] == source["reference"]
    assert auditor.payloads == [{**prompt, "candidate": candidate}]
    ready = client.get(url)
    assert ready.status_code == 200 and ready.headers["cache-control"] == "no-store"
    assert set(ready.json()) == {"state", "generation", "question"}
    assert ready.json()["state"] == "ready" and ready.json()["generation"] == 1
    question = ready.json()["question"]
    assert question["question_id"] != original["question_id"]
    assert question["prompt"] == candidate["prompt"]
    assert set(question) == (
        {"question_id", "version", "kind", "prompt", "options"}
        if candidate["options"]
        else {"question_id", "version", "kind", "prompt"}
    )
    if candidate["options"]:
        assert [option["label"] for option in question["options"]] == candidate["options"]
        assert all(set(option) == {"id", "label"} for option in question["options"])
    return question


def stored(review, qid):
    async def run(sessions):
        async with sessions() as db:
            result = await one(
                db,
                """
                SELECT j.state,
                  (SELECT count(*) FROM followup_receipts r
                   WHERE r.submission_id=j.submission_id AND r.question_id=j.question_id
                     AND r.status=200) AS receipts,
                  (SELECT count(*) FROM mistake_entries m
                   WHERE m.variant_attempt_id=a.id) AS mistakes,
                  a.feedback,a.first_independent,a.novelty_check,a.hint_seen,a.topic_id,a.target,
                  a.reviewed_family,a.review_version
                FROM followup_jobs j LEFT JOIN followup_attempts a
                  ON a.job_id=j.id AND a.source='variant' AND a.origin='variant'
                WHERE j.submission_id=:sid AND j.question_id=:qid AND j.kind='variant'
                """,
                sid=UUID(review["submission_id"]),
                qid=qid,
            )
            return dict(result)

    return dbwork(run)


def mistake_url(review, body, original):
    async def read(sessions):
        async with sessions() as db:
            return await one(
                db,
                """
                SELECT course_id,submission_id,question_id FROM mistake_entries
                WHERE course_id=:course AND submission_id=:submission AND origin='original'
                  AND question_id=:question
                """,
                course=UUID(body["course_id"]),
                submission=UUID(review["submission_id"]),
                question=original["question_id"],
            )

    row = dbwork(read)
    base = f"/api/courses/{row['course_id']}/basic-quiz/submissions/{row['submission_id']}"
    return url_for(base, row["question_id"])


@pytest.mark.parametrize("paper", ["stack", "banker"], indirect=True)
def test_one_surface_atomic_score_retry_and_reopen(paper, http):  # noqa: F811
    first, other, reopened, account, _, body, questions = paper
    candidate, auditor = (BANKER, BANKER_REVIEW) if len(questions) == 4 else (STACK, APPROVED)
    if len(questions) == 4:
        candidate = {
            **candidate,
            "prompt": "甲最大需求为 7、已分配 3；乙的已分配量与甲的剩余需求相同，"
            "且乙还需 2。乙最大需求是多少？填整数。",
            "answer": "6",
            "explanation": "甲剩余需求是 7 减 3，即 4。乙已分配 4，还需 2，最大需求为 6。",
            "dimensions": {
                **candidate["dimensions"],
                "difficulty": "深入推理",
                "importance": "重点",
            },
        }
    submission, review = review_for(paper)
    original = questions[0]
    qid = original["question_id"]
    assert review["items"][0]["result"] == "incorrect"
    url = url_for(submission, qid)
    from_mistakes = mistake_url(review, body, original)
    with http(first) as student, http(first) as second_tab, http(other) as foreign:
        expect(student.get(url), 200, {"state": "idle", "generation": 0})
        expect(foreign.get(from_mistakes), 404, {"code": "NOT_FOUND"})
        expect(
            student.get(url_for(submission, questions[1]["question_id"])),
            409,
            {"code": "NOT_ELIGIBLE"},
        )
        accepted = {"state": "running", "generation": 1}
        start_key = key()
        with ThreadPoolExecutor(max_workers=2) as pool:
            requests = [
                pool.submit(browser.post, path, json=binding(body, original), headers=start_key)
                for browser, path in [(student, url), (second_tab, from_mistakes)]
            ]
            for request in requests:
                expect(request.result(), 202, accepted)
        generation = ReplayAdapter("variant", candidate)
        assert tick(generation)
        expect(second_tab.get(from_mistakes), 200, accepted)
        checking = ReplayAdapter("review", auditor)
        assert tick(checking)
        assert (
            "different dimensions alone are not grounds for rejection" in checking.instructions[0]
        )
        assert not tick(ReplayAdapter("review", auditor))
        ready = student.get(url).json()
        expect(second_tab.get(from_mistakes), 200, ready)
        assert set(ready) == {"state", "generation", "question"}
        assert ready["state"] == "ready"
        variant = ready["question"]
        expect(student.get(url_for(submission, variant["question_id"])), 404, {"code": "NOT_FOUND"})
        expect(
            student.post(url, json=binding(body, original, 1), headers=key()),
            409,
            {"code": "NOT_READY"},
        )
        value = [variant["options"][1]["id"]] if candidate["options"] else "99"
        payload = {**binding(body, original, 1), "answer": answer(variant, value)}
        expect(
            student.post(url + "/answer", json={**payload, "generation": 2}, headers=key()),
            409,
            {"code": "STALE_GENERATION"},
        )
        expect(
            student.post(
                url + "/answer", json={**payload, "answer": answer(original, value)}, headers=key()
            ),
            409,
            {"code": "STALE_VERSION"},
        )
        invalid = ["outside-domain"] if candidate["options"] else "  "
        expect(
            student.post(
                url + "/answer", json={**payload, "answer": answer(variant, invalid)}, headers=key()
            ),
            422,
            {"code": "INVALID_INPUT"},
        )
        submit_key = key()
        with ThreadPoolExecutor(max_workers=2) as pool:
            requests = [
                pool.submit(browser.post, path + "/answer", json=payload, headers=submit_key)
                for browser, path in [(student, url), (second_tab, from_mistakes)]
            ]
            response, duplicate = (request.result() for request in requests)
        completed = response.json()
        expect(response, 200, completed)
        expect(duplicate, 200, completed)
        expect(student.get(url), 200, completed)
        expect(
            student.post(url + "/answer", json=payload, headers=key()),
            409,
            {"code": "ALREADY_SUBMITTED"},
        )
        assert completed["feedback"]["question"] == variant
        assert completed["feedback"]["result"] == "incorrect"
        assert completed["feedback"]["explanation"] == candidate["explanation"]
        assert completed["feedback"]["dimensions"] == candidate["dimensions"]
        assert "Advanced reasoning is allowed" in generation.instructions[0]

    result = stored(review, qid)
    assert result["state"] == "submitted" and result["receipts"] == result["mistakes"] == 1
    assert result["first_independent"] is True and result["hint_seen"] is False
    assert result["feedback"] == completed["feedback"]
    assert result["reviewed_family"] and result["target"] and result["review_version"]
    assert first.post("/api/auth/logout").status_code == 204
    assert reopened.post("/api/auth/logout").status_code == 204
    login(reopened, account)
    with http(reopened) as fresh:
        expect(fresh.get(url), 200, completed)
        expect(fresh.post(url + "/answer", json=payload, headers=submit_key), 200, completed)
    assert check(reopened.get(submission), 200) == review


@pytest.mark.parametrize("defect", ["leak", "copy", "unrelated", "bad_answer", "rejected"])
def test_unreviewable_candidate_never_exposes_surface(paper, http, defect):  # noqa: F811
    first, _, _, _, _, body, questions = paper
    submission, review = review_for(paper)
    original = questions[0]
    url = url_for(submission, original["question_id"])
    defects = {
        "leak": {**STACK, "prompt": STACK["prompt"] + "答案：P"},
        "copy": {**STACK, "prompt": original["prompt"], "options": ["B", "A"]},
        "unrelated": {**STACK, "topic_ids": ["topic-2"]},
        "bad_answer": {**STACK, "answer": [9]},
        "rejected": STACK,
    }
    with http(first) as student:
        expect(
            student.post(url, json=binding(body, original), headers=key()),
            202,
            {"state": "running", "generation": 1},
        )
        reviewed = defect == "rejected"
        for attempt in range(1, 4):
            generated = ReplayAdapter("variant", defects[defect])
            assert tick(generated)
            if attempt > 1:
                assert generated.payloads[0]["repair"]["attempt"] == attempt
            if reviewed:
                assert tick(ReplayAdapter("review", {**APPROVED, "review": REJECT}))
        expect(
            student.get(url),
            200,
            {
                "state": "failed",
                "generation": 1,
                "reason": "review" if reviewed else "generation",
                "retryable": False,
            },
        )
        assert not tick(ReplayAdapter("review", APPROVED))
    assert check(first.get(submission), 200) == review
    assert review["items"][0]["reference"] and review["items"][0]["explanation"]


@pytest.mark.parametrize("mode", ["second", "third", "audit_fault"])
def test_variant_repairs_same_target_with_separate_review_receipts(paper, http, mode):  # noqa: F811
    first, _, _, _, _, body, questions = paper
    submission, review = review_for(paper)
    original = questions[0]
    qid = original["question_id"]
    url = url_for(submission, qid)
    good, approved = (BANKER, BANKER_REVIEW) if len(questions) == 4 else (STACK, APPROVED)
    with http(first) as student:
        expect(student.post(url, json=binding(body, original), headers=key()), 202,
               {"state": "running", "generation": 1})
        incomplete = {key: value for key, value in good.items() if key != "answer"}
        assert tick(ReplayAdapter("variant", incomplete))
        for _ in range(2):
            assert student.get(url).json()["auto_recovering"]
        expected = 3 if mode == "third" else 2
        final = good
        for revision in range(2, expected + 1):
            if revision == 3:
                final = (
                    item("judge", "进程甲已获配 3 个连接，还需 4 个。最大需求是 7 个连接。",
                         [1], "3 加 4 等于 7。", options=["正确", "错误"])
                    if len(questions) == 4
                    else item(
                        "fill",
                        "撤销栈依次记录草图、上色、标注。撤销两次后栈顶是哪一步？填步骤名。",
                        "草图", "先撤销标注，再撤销上色，栈顶留下草图。",
                    )
                )
            generation = ReplayAdapter("variant", final)
            assert tick(generation)
            assert generation.payloads[0]["repair"] == {
                "attempt": revision,
                "reason": "MISSING_ANSWER" if revision == 2 else "REVIEW_FACT",
                "previous_kind": good["kind"],
            }
            assert "change the situation or objective question type" in generation.instructions[0]
            if revision != expected:
                assert tick(ReplayAdapter("review", {**approved, "review": REJECT}))
        if mode == "audit_fault":
            broken = ReplayAdapter("review", {"review": {}})
            assert tick(broken)
            expect(student.get(url), 200, {
                "state": "failed", "generation": 1, "reason": "review", "retryable": True,
            })
            assert not tick(ReplayAdapter("review", approved))
            expect(student.post(url, json=binding(body, original, 1), headers=key()), 202,
                   {"state": "running", "generation": 2})
        audited = ReplayAdapter("review", approved)
        assert tick(audited)
        if mode == "audit_fault":
            assert audited.payloads == broken.payloads
        assert not tick(audited)
        ready = student.get(url)
        assert ready.status_code == 200 and ready.headers["cache-control"] == "no-store"
        result = ready.json()
        assert not result.get("auto_recovering")
        assert result["state"] == "ready" and result["question"]["prompt"] == final["prompt"]
        assert "reference" not in result

    async def inspect(sessions):
        async with sessions() as db:
            row = await one(
                db,
                """
                SELECT array_agg(d.repair_revision ORDER BY d.repair_revision)
                         FILTER (WHERE d.step='variant') AS generations,
                       array_agg(d.repair_revision ORDER BY d.repair_revision)
                         FILTER (WHERE d.step='review') AS reviews,
                       count(DISTINCT r.grant_id) AS grants
                FROM followup_jobs j JOIN followup_dispatches d ON d.job_id=j.id
                JOIN om_run_settlements r ON r.attempt_id=d.attempt_id
                WHERE j.submission_id=:sid AND j.question_id=:qid AND j.kind='variant'
                """,
                sid=UUID(review["submission_id"]),
                qid=qid,
            )
            assert row["generations"] == list(range(1, expected + 1))
            assert row["reviews"] == ([2, 3] if expected == 3 else
                                      [2, 2] if mode == "audit_fault" else [2])
            assert row["grants"] == 2

    dbwork(inspect)


@pytest.mark.parametrize("mode", ["blocked", "continue", "previous_worker"])
def test_variant_manual_round_reuses_cumulative_budget(paper, http, monkeypatch, mode):  # noqa: F811
    limit = 3 if mode == "blocked" else 4
    first, _, _, _, _, body, questions = paper
    submission, review = review_for(paper)
    original = questions[0]
    qid = original["question_id"]
    url = url_for(submission, qid)
    policy = {**POLICY, "variant": {
        **POLICY["variant"],
        "variant": {**POLICY["variant"]["variant"], "calls": limit},
    }}
    monkeypatch.setenv(POLICY_ENV, json.dumps(policy))

    class Metered(ReplayAdapter):
        async def generate_structured(self, request):
            result = await super().generate_structured(request)
            return StructuredResult(result.value, "fixed", TokenUsage(10, 4))

    bad = {field: value for field, value in STACK.items() if field != "answer"}
    with http(first) as student:
        expect(student.post(url, json=binding(body, original), headers=key()), 202,
               {"state": "running", "generation": 1})
        for _ in range(3):
            assert tick(Metered("variant", bad))
        assert not tick(Metered("variant", STACK))
        if mode == "previous_worker":
            async def undo_new_checkpoint(sessions):
                async with sessions.begin() as db:
                    await query(
                        db,
                        """
                        UPDATE followup_jobs
                        SET retryable=false,candidate=NULL,checkpoint_digest=NULL
                        WHERE submission_id=:sid AND question_id=:qid AND kind='variant'
                        """,
                        sid=UUID(review["submission_id"]), qid=qid,
                    )

            dbwork(undo_new_checkpoint)
        failed = {"state": "failed", "generation": 1, "reason": "generation",
                  "retryable": limit == 4}
        expect(student.get(url), 200, failed)
        expect(student.get(url), 200, failed)
        if limit == 3:
            blocked = student.post(url, json=binding(body, original, 1), headers=key())
            assert blocked.status_code == 409
            return
        same = key()
        with ThreadPoolExecutor(max_workers=2) as pool:
            requests = [
                pool.submit(student.post, url, json=binding(body, original, 1), headers=same)
                for _ in range(2)
            ]
            for response in requests:
                expect(response.result(), 202, {"state": "running", "generation": 2})
        restarted = Metered("variant", STACK)
        assert tick(restarted)
        assert restarted.payloads[0]["repair"] == {
            "attempt": 1, "reason": "MISSING_ANSWER",
            **({"previous_kind": STACK["kind"]} if mode == "continue" else {}),
        }
        assert tick(Metered("review", APPROVED))
        assert not tick(restarted)
        ready = student.get(url)
        assert ready.status_code == 200 and ready.json()["generation"] == 2
        assert ready.json()["state"] == "ready"
        expect(student.post(url, json=binding(body, original, 1), headers=same), 202,
               {"state": "running", "generation": 2})

    async def accounting(sessions):
        async with sessions() as db:
            row = await one(
                db,
                """
                SELECT count(DISTINCT d.generation),count(DISTINCT r.grant_id),max(g.used_calls)
                FROM followup_jobs j JOIN followup_dispatches d ON d.job_id=j.id
                JOIN om_run_settlements r ON r.attempt_id=d.attempt_id
                JOIN om_run_grants g ON g.id=r.grant_id
                WHERE j.submission_id=:sid AND j.question_id=:qid AND d.step='variant'
                """,
                sid=UUID(review["submission_id"]), qid=qid,
            )
            assert tuple(row.values()) == (2, 1, 4)

    dbwork(accounting)


@pytest.mark.parametrize("revision,revoked", [(1, False), (3, False), (1, True)])
def test_late_variant_waits_for_owner(paper, http, revision, revoked):  # noqa: F811
    first, _, _, _, _, body, questions = paper
    submission, review = review_for(paper)
    original = questions[0]
    url = url_for(submission, original["question_id"])
    bad = {k: v for k, v in STACK.items() if k != "answer"}

    async def expire(sessions):
        class Late(ReplayAdapter):
            async def generate_structured(self, request):
                async with sessions.begin() as db:
                    await query(
                        db,
                        """
                        UPDATE followup_dispatches
                        SET lease_until=clock_timestamp()-interval '1 second'
                        WHERE job_id=(SELECT id FROM followup_jobs WHERE submission_id=:sid
                                      AND kind='variant') AND repair_revision=:revision
                        """,
                        sid=UUID(review["submission_id"]), revision=revision,
                    )
                await recover(sessions)
                if revoked:
                    async with sessions.begin() as db:
                        await query(
                            db,
                            """
                            UPDATE om_run_grants SET revoked=true WHERE id IN (
                                SELECT r.grant_id FROM om_run_settlements r
                                JOIN followup_dispatches d USING(attempt_id)
                                JOIN followup_jobs j ON j.id=d.job_id
                                WHERE j.submission_id=:sid AND j.kind='variant'
                            )
                            """,
                            sid=UUID(review["submission_id"]),
                        )
                result = await super().generate_structured(request)
                return StructuredResult(result.value, "fixed", TokenUsage(11, 9))

        adapter = Late("variant", STACK)
        assert await dispatch_next(
            sessions, handlers={"variant": VariantHandler()},
            gateway_factory=lambda: ProviderGateway(adapter),
        )
        await recover(sessions)
        await recover(sessions)
        assert len(adapter.payloads) == 1
        async with sessions() as db:
            row = await one(
                db,
                """
                SELECT g.used_calls,g.reserved_calls,j.public_content
                FROM followup_jobs j JOIN followup_dispatches d ON d.job_id=j.id
                JOIN om_run_settlements r USING(attempt_id)
                JOIN om_run_grants g ON g.id=r.grant_id
                WHERE j.submission_id=:sid AND d.step='variant' AND d.repair_revision=:revision
                """,
                sid=UUID(review["submission_id"]), revision=revision,
            )
            assert tuple(row.values()) == (revision, 0, None)

    with http(first) as student:
        expect(student.post(url, json=binding(body, original), headers=key()), 202,
               {"state": "running", "generation": 1})
        for _ in range(revision - 1):
            assert tick(ReplayAdapter("variant", bad))
        dbwork(expire)
        assert not tick(ReplayAdapter("variant", STACK))
        expect(student.get(url), 200, {
            "state": "failed", "generation": 1,
            "reason": "authorization" if revoked else "generation",
            "retryable": revision == 1 and not revoked,
        })
        assert check(first.get(submission), 200) == review
        same = key()
        request = binding(body, original, 1)
        if revision == 3 or revoked:
            assert student.post(url, json=request, headers=same).status_code == 409
            return
        for _ in range(2):
            expect(student.post(url, json=request, headers=same), 202,
                   {"state": "running", "generation": 2})
        resumed = ReplayAdapter("variant", STACK)
        assert tick(resumed)
        assert resumed.payloads[0]["repair"] == {"attempt": 2, "reason": "INTERRUPTED"}
        assert tick(ReplayAdapter("review", APPROVED))
        assert not tick(resumed)
        assert student.get(url).json()["state"] == "ready"


def test_variant_transport_preserves_safe_single_item_diagnostic(paper, http):  # noqa: F811
    first, _, _, _, _, body, questions = paper
    submission, review = review_for(paper)
    original = questions[0]
    qid = original["question_id"]
    url = url_for(submission, qid)
    bad = {key: value for key, value in STACK.items() if key != "answer"}

    def respond(request: httpx.Request) -> httpx.Response:
        schema = json.loads(request.content)["text"]["format"]["schema"]
        assert "answer" in schema["required"]
        return httpx.Response(200, json=responses_body(json.dumps(bad)))

    with http(first) as student:
        expect(
            student.post(url, json=binding(body, original), headers=key()),
            202,
            {"state": "running", "generation": 1},
        )
        assert tick(responses_adapter(httpx.MockTransport(respond)))
        expect(student.get(url), 200, {
            "state": "running", "generation": 1, "auto_recovering": True,
        })
        for _ in range(2):
            assert tick(responses_adapter(httpx.MockTransport(respond)))

    async def inspect(sessions):
        async with sessions() as db:
            row = await one(
                db,
                "SELECT d.reason_code,j.candidate,j.public_content FROM followup_jobs j "
                "JOIN followup_dispatches d ON d.job_id=j.id "
                "WHERE j.submission_id=:sid AND j.question_id=:qid AND j.kind='variant' "
                "AND d.repair_revision=3",
                sid=UUID(review["submission_id"]),
                qid=qid,
            )
            assert tuple(row.values()) == (
                "MISSING_ANSWER",
                {"attempt": 1, "reason": "MISSING_ANSWER", "previous_kind": STACK["kind"]},
                None,
            )

    dbwork(inspect)
    refused = alembic("downgrade", "0069_quiz_question_checkpoint")
    assert refused.returncode != 0
    assert "Cannot downgrade follow-up repairs with recorded revisions" in refused.stderr
    dbwork(inspect)


def test_mistake_record_failure_rolls_back_score_state_and_receipt(paper, http, monkeypatch):  # noqa: F811
    first, _, _, _, _, body, questions = paper
    submission, review = review_for(paper)
    original = questions[0]
    url = url_for(submission, original["question_id"])
    real_record = mistake_entries.record_variant_mistake

    async def fail_after_index(session, **kwargs):
        assert await real_record(session, **kwargs)
        raise SnapshotError("UNAVAILABLE")

    with http(first) as student:
        variant = surface(student, url, body, original, STACK, APPROVED, source=review["items"][0])
        payload = {
            **binding(body, original, 1),
            "answer": answer(variant, [variant["options"][1]["id"]]),
        }
        request_key = key()
        with monkeypatch.context() as injected:
            injected.setattr(mistake_entries, "record_variant_mistake", fail_after_index)
            expect(
                student.post(url + "/answer", json=payload, headers=request_key),
                503,
                {"code": "UNAVAILABLE"},
            )
        after = stored(review, original["question_id"])
        assert after["state"] == "ready" and after["feedback"] is None
        assert after["receipts"] == after["mistakes"] == 0
        expect(student.get(url), 200, {"state": "ready", "generation": 1, "question": variant})
        response = student.post(url + "/answer", json=payload, headers=request_key)
        assert response.status_code == 200
        final = stored(review, original["question_id"])
        assert final["receipts"] == final["mistakes"] == 1


@pytest.mark.parametrize("paper", ["banker"], indirect=True)
@pytest.mark.parametrize(
    "duplicate", ["same_family", "same_shape", "numeric_original", "other_original", "unknown"]
)
def test_equivalence_flags_and_evidence_deduplication(paper, http, duplicate):  # noqa: F811
    first, _, _, _, _, body, questions = paper
    submission, review = review_for(paper, both_wrong=True)
    assert [item["result"] for item in review["items"][:2]] == ["incorrect", "incorrect"]
    second = item(
        "fill",
        "若已知已分配量是 6 且剩余需求是 2，最大需求是多少？请填整数。",
        "8",
        "最大需求等于已分配量加剩余需求，6 加 2 得 8。",
    )
    second_review = BANKER_REVIEW
    if duplicate == "same_family":
        second = {**second, "prompt": "总需求数应是多少？现已分配 6，尚缺 2。填写整数。"}
    elif duplicate == "same_shape":
        second_review = {**BANKER_REVIEW, "family": "reconstruct prior resource claim"}
    elif duplicate == "unknown":
        second_review = {**BANKER_REVIEW, "novelty": "unknown", "family": ""}
    else:
        second = {
            **second,
            "prompt": "最大需求为 8，已分配量为 3。剩余需求为多少？填阿拉伯数字。",
            "answer": "5",
            "explanation": "最大需求 8 减去已分配量 3，得到 5。",
        }
    candidates = (second, BANKER) if duplicate == "other_original" else (BANKER, second)
    with http(first) as student:
        for original, candidate, audit in zip(
            questions[:2], candidates, (BANKER_REVIEW, second_review), strict=True
        ):
            url = url_for(submission, original["question_id"])
            variant = surface(student, url, body, original, candidate, audit)
            payload = {**binding(body, original, 1), "answer": answer(variant, candidate["answer"])}
            submitted = student.post(url + "/answer", json=payload, headers=key())
            assert submitted.status_code == 200, submitted.text
            assert submitted.json()["feedback"]["result"] == "correct"
    initial = stored(review, questions[0]["question_id"])
    later = stored(review, questions[1]["question_id"])
    assert initial["first_independent"] is (duplicate != "other_original")
    assert later["first_independent"] is (duplicate == "other_original")
    assert initial["mistakes"] == later["mistakes"] == 0
    if duplicate == "other_original":
        assert initial["novelty_check"] == "equivalent"
        assert initial["reviewed_family"].startswith("original-")
    if duplicate in {"same_family", "same_shape"}:
        assert later["reviewed_family"] == initial["reviewed_family"]
    assert (
        later["novelty_check"]
        == {
            "same_shape": "equivalent",
            "same_family": "distinct",
            "numeric_original": "equivalent",
            "other_original": "distinct",
            "unknown": "unknown",
        }[duplicate]
    )
