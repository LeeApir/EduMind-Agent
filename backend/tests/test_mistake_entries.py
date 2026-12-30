"""Exercise the projection against migration 0068 and the live submission endpoint."""

import asyncio
from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from test_basic_quiz_answers import answer, key, paper  # noqa: F401
from test_basic_quiz_api import browsers, check  # noqa: F401
from test_basic_quiz_generation import PASS, STACK_QUIZ, ReplayAdapter
from test_course_topics import STACK, FixedAdapter, candidate, material
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_quiz_followup_common import req

from app.agents.review_agent import ReviewAgent
from app.services import basic_quiz_submissions, mistake_entries
from app.services.basic_quiz_drafts import Answer
from app.services.basic_quiz_generation import generate_questions, review_and_publish
from app.services.basic_quiz_store import read_quiz_context
from app.services.course_step_store import document_bytes, one, query
from app.services.course_topics import extract_topics, read_topic_work, save_topics
from app.services.free_course_snapshots import SnapshotError
from app.services.generated_classrooms import save_generated_classroom
from app.services.provider_gateway import ProviderGateway
from app.services.quiz_followup_common import append_attempt, resolve_source


def submit_request(paper_data, *, leave_fill_blank=False):
    browser, _, _, _, path, body, questions = paper_data
    wrong = answer(questions[0], [questions[0]["options"][0]["id"]])
    answers = [wrong, answer(questions[2], "先弹出栈顶")]
    if not leave_fill_blank:
        answers.insert(1, answer(questions[1], "1"))
    draft = browser.put(
        path + "/draft",
        json={**body, "revision": 0, "focus": None, "answers": answers},
        headers=key(),
    )
    assert draft.status_code == 200, draft.text
    assert draft.json() == {"revision": 1, "focus": None, "answers": answers}
    headers = key()
    payload = {**body, "revision": 1, "confirm_blanks": True}
    return lambda: browser.post(path + "/submissions", json=payload, headers=headers)


async def snapshot(db, submission):
    result = await one(
        db,
        """
        SELECT to_jsonb(s) AS submission,
          (SELECT jsonb_agg(to_jsonb(e) ORDER BY question_id,version)
           FROM basic_quiz_evidence e WHERE e.submission_id=s.id) AS evidence
        FROM basic_quiz_submissions s WHERE s.id=:submission
        """,
        submission=submission,
    )
    return dict(result)


async def indexed(db, submission):
    return (
        (
            await query(
                db,
                """
            SELECT m.*,s.submitted_at FROM mistake_entries m
            JOIN followup_sources s USING (owner_id,submission_id,question_id,version)
            WHERE m.submission_id=:submission ORDER BY m.origin,m.question_id
            """,
                submission=submission,
            )
        )
        .mappings()
        .all()
    )


def test_backfill_checks_history_and_indexes_a_concurrent_same_name_course(paper, monkeypatch):  # noqa: F811
    async def measure(sessions):
        async with sessions() as db:
            return await one(
                db,
                """
                SELECT (SELECT count(*) FROM basic_quiz_submissions) AS submissions,
                  (SELECT count(*) FROM basic_quiz_evidence WHERE NOT correct) AS mistakes,
                  (SELECT count(*) FROM mistake_entries
                     WHERE origin='original' AND collection='automatic') AS indexed,
                  (SELECT count(*) FROM followup_attempts) AS attempts
                """,
            )

    baseline = dbwork(measure)
    assert baseline["indexed"] <= baseline["mistakes"]
    historical = submit_request(paper)

    async def legacy_submit(*args, **kwargs):
        pass

    # Create a pre-index submission while keeping the shared 0068 schema and its rows intact.
    with monkeypatch.context() as patch:
        patch.setattr(basic_quiz_submissions, "_collect_original_mistakes", legacy_submit)
        old_review = check(historical(), 200)
    old_id = UUID(old_review["submission_id"])
    assert [item["result"] for item in old_review["items"]] == ["incorrect", "correct", "self"]

    async def read_original(sessions):
        async with sessions() as db:
            return await snapshot(db, old_id)

    before = dbwork(read_original)
    assert check(historical(), 200) == old_review

    live_paper = second_stack(paper[0], UUID(before["submission"]["owner_id"]))
    live = submit_request(live_paper, leave_fill_blank=True)
    monkeypatch.setattr(basic_quiz_submissions, "uuid4", lambda: UUID(int=old_id.int - 1))
    load = mistake_entries.load_original_source

    async def run(sessions):
        submitted = asyncio.Event()
        scanning = asyncio.Event()

        async def observe(db, **scope):
            if scope["submission_id"] == old_id:
                scanning.set()
                await asyncio.wait_for(submitted.wait(), timeout=15)
            return await load(db, **scope)

        monkeypatch.setattr(mistake_entries, "load_original_source", observe)
        async with sessions() as db:
            assert not await indexed(db, old_id)

        async def incremental():
            await asyncio.wait_for(scanning.wait(), timeout=15)
            try:
                return check(await asyncio.to_thread(live), 200)
            finally:
                submitted.set()

        async def backfill():
            async with sessions.begin() as db:
                return await mistake_entries.backfill_original_mistakes(db, batch_size=1)

        initial, fresh = await asyncio.gather(backfill(), incremental())
        assert initial == mistake_entries.BackfillResult(
            baseline["submissions"] + 1,
            baseline["mistakes"] + 1,
            baseline["mistakes"] - baseline["indexed"] + 1,
        )
        assert fresh["course_id"] != old_review["course_id"]
        assert [item["result"] for item in fresh["items"]] == ["incorrect", "blank", "self"]
        async with sessions.begin() as db:
            checked = await mistake_entries.backfill_original_mistakes(db, batch_size=1)
            assert checked == mistake_entries.BackfillResult(
                baseline["submissions"] + 2,
                baseline["mistakes"] + 2,
                0,
            )
            assert await snapshot(db, old_id) == before
            (old,) = await indexed(db, old_id)
            (new,) = await indexed(db, UUID(fresh["submission_id"]))
            assert old["course_id"] != new["course_id"] and old["owner_id"] == new["owner_id"]
            assert (
                old_review["items"][0]["question"]["prompt"]
                == fresh["items"][0]["question"]["prompt"]
            )
            for row in (old, new):
                assert row["origin"] == "original" and row["collection"] == "automatic"
                assert row["last_activity_at"] == row["submitted_at"]
                assert row["incorrect_count"] == row["revision"] == 1
                assert not row["consolidated"]
            courses = (
                (
                    await query(
                        db,
                        "SELECT original_goal FROM free_courses WHERE id IN (:old,:new)",
                        old=old["course_id"],
                        new=new["course_id"],
                    )
                )
                .scalars()
                .all()
            )
            assert courses == ["栈", "栈"]
            count = await one(db, "SELECT count(*) AS total FROM followup_attempts")
            assert count["total"] == baseline["attempts"]
            assert (
                await one(
                    db,
                    "SELECT 1 FROM followup_attempts WHERE submission_id IN (:old,:new)",
                    old=old_id,
                    new=UUID(fresh["submission_id"]),
                )
                is None
            )

    dbwork(run)
    assert check(live(), 200)["course_id"] == live_paper[5]["course_id"]


def second_stack(browser, owner):
    course = uuid4()

    async def publish(sessions):
        async with sessions.begin() as db:
            await save_generated_classroom(db, owner, course, "栈", material(course, "栈", STACK))
            source = (await read_topic_work(db, owner, course)).source
        topics = [candidate(*lesson, scene=f"scene-{i}") for i, lesson in enumerate(STACK, 1)]
        manifest = await extract_topics(source, ProviderGateway(FixedAdapter(topics)))
        async with sessions.begin() as db:
            await save_topics(db, owner, source, manifest)
            context = await read_quiz_context(db, owner, course)
        ident = await generate_questions(
            sessions,
            owner,
            context,
            uuid4(),
            ProviderGateway(ReplayAdapter("questions", STACK_QUIZ)),
        )
        await review_and_publish(
            sessions,
            owner,
            context,
            ident,
            uuid4(),
            ReviewAgent(ProviderGateway(ReplayAdapter("review", PASS))),
        )

    dbwork(publish)
    path = f"/api/courses/{course}/basic-quiz"
    ready = check(browser.get(path), 200)
    body = {name: ready[name] for name in ("course_id", "course_version", "paper_id")}
    return browser, None, None, None, path, body, ready["questions"]


def test_collection_failure_rolls_back_submission_evidence_and_source(paper, monkeypatch):  # noqa: F811
    submit = submit_request(paper)
    insert = mistake_entries._insert_automatic

    async def fail(db, **kwargs):
        assert await insert(db, **kwargs)
        raise SnapshotError("UNAVAILABLE")

    with monkeypatch.context() as patch:
        patch.setattr(mistake_entries, "_insert_automatic", fail)
        check(submit(), 503, "UNAVAILABLE")

    async def verify(sessions):
        async with sessions() as db:
            row = await one(
                db,
                "SELECT 1 FROM basic_quiz_submissions WHERE paper_id=:paper",
                paper=UUID(paper[5]["paper_id"]),
            )
            assert row is None

    dbwork(verify)
    review = check(submit(), 200)
    assert check(submit(), 200) == review


def test_backfill_refuses_inconsistent_evidence_and_rolls_back(paper):  # noqa: F811
    review = check(submit_request(paper)(), 200)
    submission = UUID(review["submission_id"])

    question = review["items"][0]["question"]["question_id"]

    async def run(sessions):
        async def update_evidence(db, correct):
            await query(
                db,
                """
                UPDATE basic_quiz_evidence SET correct=:correct
                WHERE submission_id=:submission AND question_id=:question
                """,
                submission=submission,
                question=question,
                correct=correct,
            )

        async with sessions.begin() as db:
            await query(db, "DELETE FROM mistake_entries WHERE submission_id=:id", id=submission)
            await update_evidence(db, correct=True)
        try:
            with pytest.raises(mistake_entries.BackfillError, match=f"{submission}: UNAVAILABLE"):
                async with sessions.begin() as db:
                    await mistake_entries.backfill_original_mistakes(db)
            async with sessions() as db:
                assert not await indexed(db, submission)
        finally:
            async with sessions.begin() as db:
                await update_evidence(db, correct=False)
                assert (await mistake_entries.backfill_original_mistakes(db)).inserted == 1

    dbwork(run)


@pytest.mark.parametrize("wrong", [True, False])
def test_variant_uses_the_persisted_first_attempt_and_same_transaction(paper, wrong):  # noqa: F811
    browser = paper[0]
    review = check(submit_request(paper)(), 200)
    submission = UUID(review["submission_id"])
    original = review["items"][0]["question"]
    variant = {**original, "question_id": "variant-01"}

    async def run(sessions):
        async with sessions.begin() as db:
            source = await resolve_source(
                db,
                req(browser, "/"),
                submission_id=submission,
                question_id=original["question_id"],
            )
            scoring = {
                field: source.feedback[field]
                for field in ("reference", "explanation", "topics", "dimensions")
            }
            await query(
                db,
                """
                INSERT INTO followup_jobs
                  (id,owner_id,submission_id,question_id,version,kind,generation,state,
                   step,published_generation,published_question_id,published_question_version,
                   public_content,scoring_key)
                VALUES (:id,:owner,:submission,:question,:version,'variant',1,'ready',
                        'review',1,:actual,:actual_version,
                        CAST(:question_body AS jsonb),CAST(:scoring AS jsonb))
                """,
                **source.key(),
                id=uuid4(),
                actual=variant["question_id"],
                actual_version=variant["version"],
                question_body=document_bytes(variant).decode(),
                scoring=document_bytes(scoring).decode(),
            )

        async def collect(db):
            attempt = await append_attempt(
                db,
                source=source,
                origin="variant",
                kind="variant",
                answer=Answer.model_validate(
                    answer(variant, [variant["options"][0 if wrong else 1]["id"]])
                ),
            )
            with pytest.raises(SnapshotError, match="UNAVAILABLE"):
                await mistake_entries.record_variant_mistake(
                    db, source=source, attempt=replace(attempt, id=uuid4())
                )
            assert (
                await mistake_entries.record_variant_mistake(db, source=source, attempt=attempt)
                is wrong
            )
            assert not await mistake_entries.record_variant_mistake(
                db, source=source, attempt=attempt
            )
            entries = await indexed(db, submission)
            assert [row["origin"] for row in entries] == (
                ["original", "variant"] if wrong else ["original"]
            )
            if wrong:
                assert entries[1]["variant_attempt_id"] == attempt.id
                assert entries[1]["last_activity_at"] == attempt.at

        with pytest.raises(RuntimeError, match="Simulated receipt failure"):
            async with sessions.begin() as db:
                await collect(db)
                raise RuntimeError("Simulated receipt failure")
        async with sessions.begin() as db:
            assert [row["origin"] for row in await indexed(db, submission)] == ["original"]
            assert (
                await one(
                    db, "SELECT 1 FROM followup_attempts WHERE submission_id=:id", id=submission
                )
                is None
            )
            await collect(db)

    dbwork(run)
