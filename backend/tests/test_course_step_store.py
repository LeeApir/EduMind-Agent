"""Exercise checkpoints and detached settlement on isolated PostgreSQL."""

import asyncio
import os
import subprocess
import sys
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError
from test_free_course_api import database_url, dbwork

from app.models.auth import User
from app.models.course_generation_job import CourseGenerationJob
from app.models.free_course import FreeCourse
from app.services.course_step_settlement import (
    DispatchUnavailable,
    Reservation,
    TerminalReceipt,
    enter_dispatch,
    record_return,
    reserve_dispatch,
    settle_dispatch,
)
from app.services.course_step_store import (
    JobScope,
    StepConflict,
    StepKey,
    StepLease,
    accept_candidate,
    add_step,
    begin_attempt,
    document_digest,
    one,
    purge_expired_candidates,
    query,
    read_accepted,
    save_candidate,
)

OLD = "0054_local_om_owner_transfer"
HEAD = "0055_om_course_steps"
DEPENDENCIES = document_digest({"goal": "fixed"})
KEY = StepKey(1, "outline", 0, 1, None, DEPENDENCIES)


def migrate(target, *, down=False):
    return subprocess.run(
        [sys.executable, "-m", "alembic", "downgrade" if down else "upgrade", target],
        env={**os.environ, "EDUMIND_DATABASE_URL": database_url()},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_existing_course_roundtrip_preserves_rows():
    result = migrate(OLD, down=True)
    assert result.returncode == 0, result.stderr

    async def sample(sessions):
        async with sessions.begin() as db:
            owner, job, course = uuid4(), uuid4(), uuid4()
            db.add(User(id=owner, is_guest=True))
            await db.flush()
            db.add(
                FreeCourse(
                    id=course,
                    user_id=owner,
                    original_goal="旧课堂",
                    generated_classroom={"title": "旧课堂", "scenes": []},
                )
            )
            await db.flush()
            await query(
                db,
                """
                INSERT INTO om_course_jobs
                  (id,user_id,course_id,published_course_id,idempotency_key,goal,state,progress)
                VALUES (:job,:owner,:course,:course,'legacy','旧课堂','succeeded','{"calls": 3}')
            """,
                job=job,
                owner=owner,
                course=course,
            )
            return owner, job, course

    owner, job, course = dbwork(sample)

    async def digest(sessions):
        async with sessions() as db:
            joined = await one(
                db,
                """
                SELECT to_jsonb(c) AS course,
                  to_jsonb(j)-ARRAY['scheduler_version','handout_scheduler_version','class_policy',
                     'handout_policy','plan_revision','prefix_count','class_rev','handout_rev']
                    AS job
                FROM free_courses c JOIN om_course_jobs j ON j.published_course_id=c.id
                WHERE c.id=:course AND j.id=:job
            """,
                course=course,
                job=job,
            )
            return document_digest(dict(joined))

    before = dbwork(digest)
    try:
        result = migrate(HEAD)
        assert result.returncode == 0, result.stderr
        assert dbwork(digest) == before

        async def defaults(sessions):
            async with sessions() as db:
                row = await db.get(CourseGenerationJob, job)
                return row.scheduler_version, row.handout_scheduler_version, row.prefix_count

        assert dbwork(defaults) == (1, 1, 0)
        result = migrate(OLD, down=True)
        assert result.returncode == 0, result.stderr
        assert dbwork(digest) == before
    finally:

        async def cleanup(sessions):
            async with sessions.begin() as db:
                await query(db, "DELETE FROM users WHERE id=:owner", owner=owner)

        dbwork(cleanup)
        result = migrate(HEAD)
        assert result.returncode == 0, result.stderr


async def seed(db, *, grant=None, published=False):
    owner, holder = uuid4(), uuid4()
    db.add(User(id=owner, is_guest=True))
    await db.flush()
    course = uuid4()
    if published:
        db.add(
            FreeCourse(
                id=course,
                user_id=owner,
                original_goal="isolated",
                generated_classroom={"title": "isolated"},
            )
        )
        await db.flush()
    job = CourseGenerationJob(
        id=uuid4(),
        user_id=owner,
        course_id=course,
        idempotency_key="fixed",
        goal="isolated",
        scheduler_version=1 if published else 2,
        class_policy=None if published else "limited",
        handout_scheduler_version=2 if published else 1,
        handout_policy="limited" if published else None,
        plan_revision=int(published),
        state="succeeded" if published else "failed",
        failure_code=None if published else "ISOLATED_FIXTURE",
        published_course_id=course if published else None,
    )
    db.add(job)
    await db.flush()
    branch = "handout" if published else "classroom"
    await query(
        db,
        """
        INSERT INTO om_run_branches
            (owner_id, job_id, branch, state, epoch, holder, lease_until, grant_id)
        VALUES (:owner,:job,:branch,'running',4,:holder,
                clock_timestamp()+interval '3 minutes',:grant)
    """,
        owner=owner,
        job=job.id,
        branch=branch,
        holder=holder,
        grant=grant,
    )
    return StepLease(JobScope(owner, job.id), branch, 4, holder)


def test_atomic_checkpoint_replay_rollback_and_scope():
    async def exercise(sessions):
        async with sessions.begin() as db:
            lease = await seed(db)
            step = await add_step(db, lease, KEY)
            assert await add_step(db, lease, KEY) == step
            attempt = uuid4()
            await begin_attempt(
                db,
                lease,
                step,
                DEPENDENCIES,
                attempt=attempt,
                input_digest=DEPENDENCIES,
                seconds=30,
            )
        async with sessions.begin() as db:
            body = {"outline": "valid", "source": {"private": True}}
            artifact = await save_candidate(db, lease, step, DEPENDENCIES, attempt, body)
        async with sessions() as db:
            assert await accept_candidate(db, lease, step, DEPENDENCIES, attempt, artifact)
            await query(
                db, "UPDATE om_course_jobs SET class_rev=1 WHERE id=:job", job=lease.scope.job
            )
            await db.rollback()
        async with sessions.begin() as db:
            assert await read_accepted(db, lease.scope, step) is None
            assert await save_candidate(db, lease, step, DEPENDENCIES, attempt, body) == artifact
            with pytest.raises(StepConflict, match="conflicting receipt"):
                await save_candidate(db, lease, step, DEPENDENCIES, attempt, {"other": 2})
            with pytest.raises(StepConflict, match="stale execution"):
                stale = StepLease(lease.scope, lease.branch, lease.epoch - 1, lease.holder)
                await accept_candidate(db, stale, step, DEPENDENCIES, attempt, artifact)
            with pytest.raises(StepConflict, match="step unavailable"):
                await accept_candidate(db, lease, step, "f" * 64, attempt, artifact)
            assert await accept_candidate(db, lease, step, DEPENDENCIES, attempt, artifact)
            assert not await accept_candidate(db, lease, step, DEPENDENCIES, attempt, artifact)
            assert (await read_accepted(db, lease.scope, step))["body"] == body
            assert await read_accepted(db, JobScope(uuid4(), lease.scope.job), step) is None
            assert await read_accepted(db, JobScope(lease.scope.owner, uuid4()), step) is None
            revision = await one(
                db, "SELECT class_rev FROM om_course_jobs WHERE id=:job", job=lease.scope.job
            )
            assert revision["class_rev"] == 0
            await query(db, "DELETE FROM om_course_jobs WHERE id=:job", job=lease.scope.job)
            assert await read_accepted(db, lease.scope, step) is None

    dbwork(exercise)


async def seed_capacity(db):
    grant = uuid4()
    await query(
        db,
        """
        INSERT INTO om_run_grants (id, expires_at, call_limit, byte_limit, token_limit)
        VALUES (:grant,clock_timestamp()+interval '1 hour',2,1000,100)
    """,
        grant=grant,
    )
    pools = tuple(uuid4() for _ in range(4))
    for pool, scope in zip(pools, ("deployment", "provider", "owner", "course"), strict=True):
        await query(
            db, "INSERT INTO om_run_pools VALUES (:pool,:scope,1,false)", pool=pool, scope=scope
        )
    return grant, pools


@pytest.mark.parametrize("sent_first", [False, True])
def test_delete_race_and_minimum_settlement(sent_first):
    async def exercise(sessions):
        async with sessions.begin() as db:
            grant, pools = await seed_capacity(db)
            lease = await seed(db, grant=grant, published=sent_first)
            key = StepKey(1, "handout", 0, 1, None, DEPENDENCIES) if sent_first else KEY
            step = await add_step(db, lease, key)
            reservation = Reservation(uuid4(), grant, pools, 100, 12)
            await reserve_dispatch(db, reservation)
            await begin_attempt(
                db,
                lease,
                step,
                DEPENDENCIES,
                attempt=reservation.attempt,
                input_digest=DEPENDENCIES,
                seconds=30,
                reserved=True,
            )

        async with sessions() as db:
            await query(db, "DELETE FROM om_course_jobs WHERE id=:job", job=lease.scope.job)
            await db.rollback()
        async with sessions.begin() as db:
            record = await one(
                db,
                "SELECT detached_at FROM om_run_settlements WHERE attempt_id=:id",
                id=reservation.attempt,
            )
            assert record["detached_at"] is None

        async def delete(db):
            if sent_first:
                await query(db, "DELETE FROM users WHERE id=:owner", owner=lease.scope.owner)
            else:
                await query(db, "DELETE FROM om_course_jobs WHERE id=:job", job=lease.scope.job)

        async def dispatch(db):
            await enter_dispatch(db, lease, step, DEPENDENCIES, reservation)

        winner, loser = (dispatch, delete) if sent_first else (delete, dispatch)
        async with sessions.begin() as db:
            await winner(db)

            async def compete():
                if sent_first:
                    async with sessions.begin() as other:
                        await loser(other)
                else:
                    with pytest.raises(StepConflict, match="job unavailable"):
                        async with sessions.begin() as other:
                            await loser(other)

            pending = asyncio.create_task(compete())
            await asyncio.sleep(0.04)
            assert not pending.done()
        await pending

        async with sessions.begin() as db:
            assert (
                await one(db, "SELECT id FROM om_course_jobs WHERE id=:job", job=lease.scope.job)
                is None
            )
            detached = await one(
                db,
                """
                SELECT detached_at, dispatch_state FROM om_run_settlements WHERE attempt_id=:id
            """,
                id=reservation.attempt,
            )
            assert detached["detached_at"] is not None
            assert detached["dispatch_state"] == ("dispatching" if sent_first else "reserved")
            with pytest.raises(DispatchUnavailable, match="capacity unavailable"):
                await reserve_dispatch(db, Reservation(uuid4(), grant, pools, 50, 9))
        receipt = (
            TerminalReceipt("provider_terminal", 1, 100, 7)
            if sent_first
            else TerminalReceipt("detached_reservation", 0, 0, 0)
        )
        async with sessions.begin() as db:
            assert await settle_dispatch(db, reservation.attempt, receipt)
        async with sessions.begin() as db:
            assert not await settle_dispatch(db, reservation.attempt, receipt)
            with pytest.raises(StepConflict, match="conflicting"):
                await settle_dispatch(db, reservation.attempt, TerminalReceipt("other", 0, 0, 0))
            with pytest.raises(StepConflict, match="job unavailable"):
                await record_return(db, lease, step, DEPENDENCIES, reservation.attempt)
            row = await one(db, "SELECT * FROM om_run_grants WHERE id=:grant", grant=grant)
            assert row["used_calls"] == int(sent_first)
            assert row["used_tokens"] == (7 if sent_first else 0)
            assert row["reserved_calls"] == row["reserved_tokens"] == 0
            slots = await one(
                db,
                """
                SELECT count(*) AS n FROM om_run_slots WHERE attempt_id=:attempt
            """,
                attempt=reservation.attempt,
            )
            assert slots["n"] == 0
            columns = (
                (
                    await query(
                        db,
                        """
                SELECT column_name FROM information_schema.columns
                WHERE table_name='om_run_settlements'
            """,
                    )
                )
                .scalars()
                .all()
            )
            assert not {"user_id", "owner_id", "job_id", "course_id", "body"} & set(columns)

    dbwork(exercise)


def test_cross_step_artifact_constraint_and_downgrade_refusal():
    async def exercise(sessions):
        async with sessions.begin() as db:
            lease = await seed(db)
            first = await add_step(db, lease, KEY)
            attempt = uuid4()
            await begin_attempt(
                db,
                lease,
                first,
                DEPENDENCIES,
                attempt=attempt,
                input_digest=DEPENDENCIES,
                seconds=30,
            )
            artifact = await save_candidate(db, lease, first, DEPENDENCIES, attempt, {"ok": True})
            await accept_candidate(db, lease, first, DEPENDENCIES, attempt, artifact)
            await query(
                db, "UPDATE om_course_jobs SET plan_revision=1 WHERE id=:job", job=lease.scope.job
            )
            second = await add_step(
                db, lease, StepKey(1, "content", 1, 1, "outline-1", DEPENDENCIES)
            )
        with pytest.raises(IntegrityError):
            async with sessions.begin() as db:
                await query(
                    db,
                    "UPDATE om_run_steps SET accepted_artifact=:id WHERE id=:step",
                    id=artifact,
                    step=second,
                )

    dbwork(exercise)
    result = migrate(OLD, down=True)
    assert result.returncode != 0 and "OM scheduling history prevents downgrade" in result.stderr


def test_cleanup_preserves_digest_and_accepted_content():
    async def exercise(sessions):
        async with sessions.begin() as db:
            lease = await seed(db)
            step = await add_step(db, lease, KEY)
            attempt = uuid4()
            await begin_attempt(
                db,
                lease,
                step,
                DEPENDENCIES,
                attempt=attempt,
                input_digest=DEPENDENCIES,
                seconds=30,
            )
            rejected = uuid4()
            await query(
                db,
                """
                INSERT INTO om_run_artifacts
                   (id, owner_id, job_id, step_id, attempt_id, role, schema_version,
                    digest, dependency_digest, body, created_at)
                VALUES (:id,:owner,:job,:step,:attempt,'rejected',1,:digest,:digest,
                        '{"private": true}',clock_timestamp()-interval '25 hours')
            """,
                id=rejected,
                **lease.scope.params(),
                step=step,
                attempt=attempt,
                digest=DEPENDENCIES,
            )
            await query(
                db, "UPDATE om_run_attempts SET state = 'failed' WHERE id=:attempt", attempt=attempt
            )
            assert await purge_expired_candidates(db, lease.scope) == 0
            await query(
                db,
                """
                UPDATE om_run_branches SET state = 'paused', holder = NULL, lease_until = NULL
                WHERE owner_id = :owner AND job_id = :job
            """,
                **lease.scope.params(),
            )
            assert await purge_expired_candidates(db, JobScope(uuid4(), lease.scope.job)) == 0
            assert await purge_expired_candidates(db, lease.scope) == 1
            assert await purge_expired_candidates(db, lease.scope) == 0
            tombstone = await one(
                db,
                """
                SELECT digest, body, purged_at FROM om_run_artifacts WHERE id=:id
            """,
                id=rejected,
            )
            assert tombstone["digest"] == DEPENDENCIES and tombstone["body"] is None
            assert tombstone["purged_at"] is not None

    dbwork(exercise)


def test_shared_pool_unknown_requires_bound_end_evidence():
    async def exercise(sessions):
        async with sessions.begin() as db:
            _, common = await seed_capacity(db)
            await query(db, "UPDATE om_run_pools SET capacity=2 WHERE id IN (:d,:p)",
                        d=common[0], p=common[1])
        lost = []
        for handout in (False, True):
            async with sessions.begin() as db:
                grant, private = await seed_capacity(db)
                lease = await seed(db, grant=grant, published=handout)
                key = StepKey(1, "handout", 0, 1, None, DEPENDENCIES) if handout else KEY
                step = await add_step(db, lease, key)
                r = Reservation(uuid4(), grant, common[:2] + private[2:], 100, 12)
                await reserve_dispatch(db, r)
                await begin_attempt(db, lease, step, DEPENDENCIES, attempt=r.attempt,
                                    input_digest=DEPENDENCIES, seconds=30, reserved=True)
                await enter_dispatch(db, lease, step, DEPENDENCIES, r)
                await query(db, "UPDATE om_run_settlements SET dispatch_state='unknown' "
                            "WHERE attempt_id=:id", id=r.attempt)
                await query(db, "DELETE FROM users WHERE id=:id", id=lease.scope.owner)
                lost.append(r.attempt)
        async with sessions.begin() as db:
            grant, private = await seed_capacity(db)
            third = Reservation(uuid4(), grant, common[:2] + private[2:], 100, 12)
            with pytest.raises(DispatchUnavailable):
                await reserve_dispatch(db, third)
            evidence = TerminalReceipt("execution_ended", 0, 0, None)
            assert await settle_dispatch(db, lost[0], evidence)
            assert not await settle_dispatch(db, lost[0], evidence)
        async with sessions.begin() as db:
            await reserve_dispatch(db, third)
            receipt = TerminalReceipt("provider_terminal", 1, 100, 10)
            assert await settle_dispatch(db, lost[0], receipt)
            assert not await settle_dispatch(db, lost[0], receipt)
            assert (await one(db, "SELECT count(*) AS n FROM om_run_slots WHERE pool_id=:p",
                              p=common[1]))["n"] == 2

    dbwork(exercise)


def test_manual_resume_of_truncated_simulation(monkeypatch):
    from unittest.mock import AsyncMock

    from app.core.auth import AuthFailure
    from app.services import course_step_commands as commands
    from app.services.course_generation_jobs import step_output_limit

    progress = {
        "scene_order": 8,
        "scenes_completed": 7,
        "resume_blocker": "OUTPUT_TRUNCATED",
        "last_failure_code": "OUTPUT_TRUNCATED",
        "request_pending": False,
        "plan": {"outlines": [{} for _ in range(7)] + [{"widget_type": "simulation"}]},
    }
    job = CourseGenerationJob(
        id=uuid4(), user_id=uuid4(), state="failed", stage="scene-content",
        class_policy="step", prefix_count=7, plan_revision=1, progress=progress,
        failure_code="OUTPUT_TRUNCATED", scheduler_version=2,
    )
    assert step_output_limit(progress, "content", 8) == 8192
    assert step_output_limit(progress, "actions", 8) == 4096
    assert step_output_limit(progress, "content", 7) == 4096
    grant = dict(
        current=True, revoked=False, authorization_kind="product", call_limit=None,
        byte_limit=None, token_limit=8193, used_tokens=0, reserved_tokens=0, grant_id=uuid4(),
    )
    previous = AsyncMock(return_value={"limit": 8192, "compact": False})
    monkeypatch.setattr(commands.recovery, "legacy_checkpoint", previous)
    read = AsyncMock(side_effect=[grant, {"kind": "content"}])
    monkeypatch.setattr(commands, "one", read)
    asyncio.run(commands.check_step_resume(None, job, "classroom"))
    grant["token_limit"] = 8192
    read.side_effect = [grant, {"kind": "content"}]
    with pytest.raises(AuthFailure) as denied:
        asyncio.run(commands.check_step_resume(None, job, "classroom"))
    assert denied.value.code == "TRIAL_TOKEN_LIMIT"
    progress["request_pending"] = True
    with pytest.raises(AuthFailure):
        asyncio.run(commands.check_step_resume(None, job, "classroom"))
    progress["request_pending"] = False
    previous.return_value = None
    read.side_effect = [grant]
    with pytest.raises(AuthFailure):
        asyncio.run(commands.check_step_resume(None, job, "classroom"))
