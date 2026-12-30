"""Submission-triggered evaluation with fixed settlements in isolated PostgreSQL."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from test_basic_quiz_answers import paper  # noqa: F401
from test_basic_quiz_api import browsers  # noqa: F401
from test_course_mastery_evidence import _json, _mark
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_quiz_followup_common import alembic
from test_quiz_followup_explanation import submit
from test_quiz_followup_variant import review_for

from app.services.basic_quiz_store import SCORING_RULE_VERSION
from app.services.course_runtime import activate_dispatch
from app.services.course_step_settlement import TerminalReceipt
from app.services.course_step_store import document_digest, one, query
from app.services.course_topics import read_topic_work
from app.services.learning_evaluation import (
    enter_evaluation,
    finish_evaluation,
    prune_evaluation,
    recover_evaluation,
    reserve_evaluation_review,
    reserve_next_evaluation,
)
from app.services.learning_evaluation_policy import EvaluationLimit, EvaluationPolicy
from app.services.mastery_annotations import AnnotationKey, save_annotations


def test_empty_migration_round_trip():
    down = alembic("downgrade", "0072_learning_activity")
    assert down.returncode == 0, down.stderr
    up = alembic("upgrade", "head")
    assert up.returncode == 0, up.stderr


def settings():
    stage = EvaluationLimit(input_bytes=2000, tokens=2400, cost_micros=100)
    return EvaluationPolicy(
        approved_at=datetime.now(UTC) - timedelta(seconds=5),
        provider="fixed", model="fixture-v1", draft=stage, review=stage,
        account_daily_micros=10000, account_monthly_micros=20000,
        instance_daily_micros=30000, instance_monthly_micros=60000,
    )


async def checkpoint(_db, _job):
    """The fixed adapter's accepted result has no evaluation body in this task."""


async def returned(sessions, claim, policy, *, tokens=15, accepted=True):
    receipt = TerminalReceipt("provider_terminal", 1, claim.reservation.input_bytes, tokens)
    await finish_evaluation(sessions, claim, receipt, policy, accepted=accepted, save=checkpoint)


async def seed(sessions, browser_paper, policy, *, mark_quiz=True, consent=True):
    *_, binding, questions = browser_paper
    course, pid = map(UUID, (binding["course_id"], binding["paper_id"]))
    version = binding["course_version"]
    async with sessions.begin() as db:
        await activate_dispatch(db, drained=True)
        paper_row = await one(db, """
            SELECT c.user_id AS owner,k.items FROM basic_quiz_scoring_keys k
            JOIN basic_quiz_papers p ON p.id=k.paper_id
            JOIN free_courses c ON c.id=p.course_id WHERE k.paper_id=:pid
        """, pid=pid)
        owner = paper_row["owner"]
        work = await read_topic_work(db, owner, course)
        consent_id = uuid4()
        if consent:
            await query(db, """
                INSERT INTO profile_evaluation_consents (id,owner_id,policy_digest,expires_at)
                VALUES (:id,:owner,:policy,clock_timestamp()+interval '1 hour')
            """, id=consent_id, owner=owner, policy=policy.binding())
        if mark_quiz:
            for index in (0, 1):
                question, scoring = questions[index], paper_row["items"][index]
                topic = next(t for t in work.manifest.topics if t.id == scoring["topic_ids"][0])
                await save_annotations(db, AnnotationKey(
                    owner, course, version, "basic_quiz", pid, question["question_id"],
                    question["version"],
                ), scoring, [
                    {**_mark(topic, f"quiz-{index}"), "primary_ability": "process_tracking"},
                ])
        topic = work.manifest.topics[0]
        return owner, course, version, consent_id, topic


async def practice(db, scope, *, qualified=True, ordinal=1):
    owner, course, version, _, topic = scope
    aid, job = uuid4(), uuid4()
    question = {"question_id": job.hex, "version": 1, "kind": "fill",
                "prompt": f"判定此练习的结果 {job.hex}。"}
    dimensions = {"difficulty": "基础理解", "importance": "核心",
                  "novelty": "课堂同类题", "breadth": "单知识点"}
    scoring = {"reference": "1", "explanation": "固定说明。", "dimensions": dimensions,
               "topic_ids": [topic.id]}
    feedback = {**scoring, "question": question, "response": "1", "result": "correct",
                "topics": [{"id": topic.id}]}
    await query(db, """
        INSERT INTO personalized_jobs (id,owner_id,course_id,course_version,scope,question,
            question_id,question_version,scoring_key,state)
        VALUES (:job,:owner,:course,:version,'{}',CAST(:question AS jsonb),:qid,1,
            CAST(:scoring AS jsonb),'submitted')
    """, job=job, owner=owner, course=course, version=version, question=_json(question),
        qid=job.hex, scoring=_json(scoring))
    if qualified:
        await save_annotations(db, AnnotationKey(
            owner, course, version, "personalized", job, job.hex, 1,
        ), scoring, [_mark(topic, job.hex)])
    await query(db, """
        INSERT INTO personalized_attempts (id,job_id,owner_id,course_id,course_version,question_id,
            question_version,ordinal,feedback,digest,rule_version,hint_seen)
        VALUES (:id,:job,:owner,:course,:version,:qid,1,:ordinal,CAST(:feedback AS jsonb),
            :digest,:rule,:hint)
    """, id=aid, job=job, owner=owner, course=course, version=version, qid=job.hex,
        ordinal=ordinal, feedback=_json(feedback), digest=document_digest(feedback),
        rule=SCORING_RULE_VERSION, hint=not qualified)
    return aid


async def state(sessions, scope):
    async with sessions() as db:
        result = await query(db, """
            SELECT trigger_seq,state,charged,first_quiz_id,
              (SELECT count(*) FROM profile_evaluation_covered WHERE job_id=j.id) AS covered
            FROM profile_evaluation_jobs j WHERE course_id=:course ORDER BY trigger_seq
        """, course=scope[1])
        return [tuple(row) for row in result]


@pytest.mark.parametrize("paper", ["stack", "banker"], indirect=True)
def test_first_quiz_incremental_threshold_and_unique_reentry(paper):  # noqa: F811
    policy = settings()
    scope = dbwork(lambda sessions: seed(sessions, paper, policy))

    async def start(sessions):
        async with sessions.begin() as db:
            await practice(db, scope)
            await practice(db, scope, ordinal=2)
        assert await reserve_next_evaluation(sessions, policy) is None
        assert await state(sessions, scope) == []

    dbwork(start)
    _, original = review_for(paper, both_wrong=True)

    async def drive(sessions):
        claims = await asyncio.gather(*(
            reserve_next_evaluation(sessions, policy) for _ in range(5)
        ))
        (claim,) = [entry for entry in claims if entry is not None]
        first = UUID(original["submission_id"])
        assert await state(sessions, scope) == [(1, "reserved", False, first, 3)]
        values = await enter_evaluation(sessions, claim, policy)
        assert [value.correct for value in values] == [True, False, False]
        assert [value.primary_ability for value in values] == [None, "process_tracking",
                                                             "process_tracking"]
        assert await enter_evaluation(sessions, claim, policy) is None
        await returned(sessions, claim, policy)
        await returned(sessions, claim, policy)
        audit = await reserve_evaluation_review(sessions, claim.job_id, policy)
        assert await enter_evaluation(sessions, audit, policy) == values
        await returned(sessions, audit, policy)
        assert await reserve_evaluation_review(sessions, claim.job_id, policy) is None

        async with sessions.begin() as db:
            for _ in range(4):
                await practice(db, scope)
        for _ in range(4):
            assert await reserve_next_evaluation(sessions, policy) is None
        async with sessions.begin() as db:
            await practice(db, scope)
            await practice(db, scope)
        next_claim = await reserve_next_evaluation(sessions, policy)
        assert next_claim is not None
        assert await reserve_next_evaluation(sessions, policy) is None
        values = await enter_evaluation(sessions, next_claim, policy)
        assert len(values) == 8
        await returned(sessions, next_claim, policy, accepted=False)
        # Sixth question is pending for the next threshold, including after restart.
        assert await reserve_next_evaluation(sessions, policy) is None
        assert await state(sessions, scope) == [
            (1, "completed", True, first, 3), (2, "failed", True, first, 5),
        ]
        async with sessions() as db:
            settled = await one(db, """
                SELECT count(*) AS steps,sum(s.calls) AS calls FROM profile_evaluation_dispatches d
                JOIN om_run_settlements s USING(attempt_id) JOIN profile_evaluation_jobs j
                ON j.id=d.job_id WHERE j.course_id=:course
            """, course=scope[1])
            assert tuple(settled.values()) == (3, 3)

    dbwork(drive)


def test_empty_first_quiz_then_post_quiz_practice_and_unknown_recovery(paper):  # noqa: F811
    policy = settings()
    scope = dbwork(lambda sessions: seed(sessions, paper, policy, mark_quiz=False))

    async def early(sessions):
        async with sessions.begin() as db:
            await practice(db, scope)
        assert await reserve_next_evaluation(sessions, policy) is None

    dbwork(early)
    _, original = submit(paper, {len(paper[-1]) - 1: "固定自评。"})

    async def recover(sessions):
        assert await reserve_next_evaluation(sessions, policy) is None
        async with sessions.begin() as db:
            await practice(db, scope, qualified=False)
            source = await practice(db, scope)
        assert await reserve_next_evaluation(sessions, policy) is None
        claim = await reserve_next_evaluation(sessions, policy)
        first = UUID(original["submission_id"])
        assert await state(sessions, scope) == [(1, "reserved", False, first, 2)]
        async with sessions.begin() as db:
            await query(db, """
                UPDATE profile_evaluation_dispatches SET lease_until=clock_timestamp()
                WHERE attempt_id=:id
            """, id=claim.reservation.attempt)
        assert await recover_evaluation(sessions) == 1
        resumed = await reserve_next_evaluation(sessions, policy)
        assert resumed.job_id == claim.job_id and resumed.reservation != claim.reservation
        assert await enter_evaluation(sessions, claim, policy) is None
        assert len(await enter_evaluation(sessions, resumed, policy)) == 2
        async with sessions.begin() as db:
            await query(db, """
                UPDATE profile_evaluation_dispatches SET lease_until=clock_timestamp()
                WHERE attempt_id=:id
            """, id=resumed.reservation.attempt)
            await query(db, "DELETE FROM personalized_attempts WHERE id=:id", id=source)
        assert await recover_evaluation(sessions) == 1
        assert await reserve_next_evaluation(sessions, policy) is None
        assert await state(sessions, scope) == [(1, "unknown", False, first, 2)]
        await returned(sessions, resumed, policy, tokens=None)
        assert await state(sessions, scope) == [(1, "unknown", True, first, 2)]
        await prune_evaluation(sessions, policy)
        # Late settlement after source deletion cannot advance to review.
        await returned(sessions, resumed, policy, tokens=9)
        assert await state(sessions, scope) == [(1, "cancelled", True, first, 2)]
        assert await reserve_evaluation_review(sessions, resumed.job_id, policy) is None
        async with sessions() as db:
            cost = await one(db, """
                SELECT used_calls,used_tokens,reserved_tokens FROM om_run_grants WHERE id=:id
            """, id=resumed.reservation.grant)
            assert tuple(cost.values()) == (1, 9, 0)

    dbwork(recover)


def test_policy_cost_and_revocation_close_without_new_dispatch(paper):  # noqa: F811
    policy = settings()
    scope = dbwork(lambda sessions: seed(sessions, paper, policy, consent=False))
    _, original = review_for(paper, both_wrong=True)

    async def exercise(sessions):
        assert await reserve_next_evaluation(sessions, policy) is None
        budget = policy.model_copy(update={"account_daily_micros": 150})
        async with sessions.begin() as db:
            # A rolled back submission cannot leave a signal or a job.
            await practice(db, scope)
            await query(db, """
                INSERT INTO profile_evaluation_consents (id,owner_id,policy_digest,expires_at)
                VALUES (:id,:owner,:policy,clock_timestamp()+interval '1 hour')
            """, id=scope[3], owner=scope[0], policy=budget.binding())
            async with db.begin_nested() as tx:
                await practice(db, scope)
                await tx.rollback()
            assert await one(db, """
                SELECT seq FROM profile_evaluation_events WHERE course_id=:course
            """, course=scope[1]) is None
            await practice(db, scope)
        assert await reserve_next_evaluation(sessions, budget) is None
        assert await state(sessions, scope) == []
        async with sessions.begin() as db:
            await query(db, """
                UPDATE profile_evaluation_consents SET revoked_at=clock_timestamp()
                WHERE id=:id
            """, id=scope[3])
            await query(db, """
                INSERT INTO profile_evaluation_consents (id,owner_id,policy_digest,expires_at)
                VALUES (:id,:owner,:policy,clock_timestamp()+interval '1 hour')
            """, id=uuid4(), owner=scope[0], policy=policy.binding())
        assert await reserve_next_evaluation(sessions, policy) is None
        async with sessions.begin() as db:
            await practice(db, scope)
        claim = await reserve_next_evaluation(sessions, policy)
        async with sessions.begin() as db:
            await query(db, """
                UPDATE profile_evaluation_consents SET revoked_at=clock_timestamp()
                WHERE owner_id=:owner AND revoked_at IS NULL
            """, owner=scope[0])
        assert await enter_evaluation(sessions, claim, policy) is None
        assert await reserve_next_evaluation(sessions, policy) is None
        assert await state(sessions, scope) == [
            (1, "cancelled", False, UUID(original["submission_id"]), 5),
        ]
        async with sessions() as db:
            ledger = await one(db, """
                SELECT dispatch_state,calls FROM om_run_settlements WHERE attempt_id=:id
            """, id=claim.reservation.attempt)
            assert tuple(ledger.values()) == ("unsent", 0)

    dbwork(exercise)


def test_large_first_batch_and_restart_keep_full_coverage(paper):  # noqa: F811
    policy = settings()
    scope = dbwork(lambda sessions: seed(sessions, paper, policy))

    async def prior(sessions):
        async with sessions.begin() as db:
            for _ in range(12):
                await practice(db, scope)
        for _ in range(12):
            assert await reserve_next_evaluation(sessions, policy) is None

    dbwork(prior)
    _, original = review_for(paper, both_wrong=True)
    claim = dbwork(lambda sessions: reserve_next_evaluation(sessions, policy))

    async def after_restart(sessions):
        first = UUID(original["submission_id"])
        assert await state(sessions, scope) == [(1, "reserved", False, first, 14)]
        values = await enter_evaluation(sessions, claim, policy)
        async with sessions() as db:
            job = await one(db, """
                SELECT snapshot FROM profile_evaluation_jobs WHERE id=:id
            """, id=claim.job_id)
            assert [item["number"] for item in job["snapshot"]] == [None, None, *range(1, 13)]
        assert len(values) == 12
        assert [item.number for item in values] == list(range(1, 13))
        assert [item.correct for item in values[-2:]] == [False, False]
        async with sessions.begin() as db:
            await query(db, """
                UPDATE profile_evaluation_dispatches SET lease_until=clock_timestamp()
                WHERE attempt_id=:id
            """, id=claim.reservation.attempt)
            for _ in range(5):
                await practice(db, scope)
        assert await recover_evaluation(sessions) == 1
        assert await reserve_next_evaluation(sessions, policy) is None
        assert await state(sessions, scope) == [(1, "unknown", False, first, 14)]
        await returned(sessions, claim, policy, accepted=False)
        for _ in range(4):
            assert await reserve_next_evaluation(sessions, policy) is None
        next_claim = await reserve_next_evaluation(sessions, policy)
        assert next_claim is not None
        assert await state(sessions, scope) == [
            (1, "failed", True, first, 14), (2, "reserved", False, first, 5),
        ]
        async with sessions.begin() as db:
            await query(db, """
                UPDATE profile_evaluation_consents SET revoked_at=clock_timestamp()
                WHERE id=:id
            """, id=scope[3])
        await prune_evaluation(sessions, policy)
        assert await enter_evaluation(sessions, next_claim, policy) is None
        assert await reserve_next_evaluation(sessions, policy) is None
        assert (await state(sessions, scope))[-1] == (2, "cancelled", False, first, 5)

    dbwork(after_restart)
    refused = alembic("downgrade", "0072_learning_activity")
    assert refused.returncode != 0
    assert "Profile evaluation data prevents downgrade" in refused.stderr
