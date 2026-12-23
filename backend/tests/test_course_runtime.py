"""Exercise the T159 deployment selector, shared receipts and history controls."""

from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_course_generation_jobs import GOAL, URL, guest, setup, step_resume, submit  # noqa: F401
from test_free_course_api import dbwork, migrate  # noqa: F401

from app.main import app
from app.models.course_generation_job import CourseGenerationJob as Job
from app.services import course_generation_jobs as jobs
from app.services import course_handouts
from app.services.course_history import (
    HistoryApproval,
    preflight_history,
    rollback_history,
    switch_history,
)
from app.services.course_runtime import activate_dispatch, dispatch_next
from app.services.course_step_settlement import TerminalReceipt, settle_dispatch
from app.services.course_step_store import JobScope, StepConflict, query

PROTOCOL = {"X-Course-Protocol": "2"}


@pytest.fixture
def runtime(setup):  # noqa: F811
    async def activate(sessions):
        async with sessions.begin() as db:
            await activate_dispatch(db, drained=True)

    dbwork(activate)
    return setup


def owner_scope(client, value):
    owner = client.get("/api/auth/session").json()["user"]["id"]
    return JobScope(UUID(owner), UUID(value["job_id"]))


def test_selector_and_activation_fail_closed_before_legacy_drain(setup, monkeypatch):  # noqa: F811
    adapter, _ = setup
    client = TestClient(app, base_url="https://testserver")
    headers = guest(client)
    legacy = submit(client, headers).json()
    monkeypatch.setenv("EDUMIND_OM_SCHEDULER", "step")
    new = {**headers, **PROTOCOL, "Idempotency-Key": str(uuid4())}
    assert submit(client, new).status_code == 409

    async def verify(sessions):
        async with sessions.begin() as db:
            row = await jobs._claim(db)
            assert str(row.id) == legacy["job_id"]
        with pytest.raises(StepConflict, match="not fully accounted"):
            async with sessions.begin() as db:
                await activate_dispatch(db, drained=True)
        async with sessions.begin() as db:
            await query(db, "DELETE FROM om_course_jobs WHERE id=:id", id=row.id)

    dbwork(verify)
    assert not adapter.calls and submit(client, new).status_code == 409


def test_new_course_flag_fixed_at_creation_and_shared_legacy_dispatch(runtime, monkeypatch):
    adapter, _ = runtime
    client = TestClient(app, base_url="https://testserver")
    headers = guest(client)
    old = submit(client, headers).json()
    assert old["scheduler_version"] == 1
    monkeypatch.setenv("EDUMIND_OM_SCHEDULER", "step")
    next_headers = {**headers, "Idempotency-Key": str(uuid4())}
    assert submit(client, next_headers).status_code == 409
    next_headers |= PROTOCOL
    created = submit(client, next_headers)
    assert created.status_code == 202, created.json()
    new = created.json()
    assert new["scheduler_version"] == 2 and new["policy"] == "step"
    assert submit(client, headers).json()["job_id"] == old["job_id"]
    monkeypatch.setenv("EDUMIND_OM_SCHEDULER", "legacy")
    assert submit(client, next_headers).status_code == 200

    async def work(sessions):
        async with sessions.begin() as db:
            claim = await jobs._claim(db)
            assert str(claim.id) == old["job_id"]
        await jobs._execute(sessions, claim)
        assert await course_handouts.dispatch(sessions)
        assert await dispatch_next(sessions, "classroom")
        assert await dispatch_next(sessions, "handout")
        async with sessions() as db:
            rows = (
                await db.execute(
                    text("""
                SELECT j.scheduler_version,g.used_calls,g.used_bytes,g.reserved_calls
                FROM om_course_jobs j JOIN om_runtime_jobs t ON t.job_id=j.id
                JOIN om_run_grants g ON g.id=t.grant_id
                WHERE j.id IN (:old,:new) ORDER BY j.scheduler_version
            """),
                    {"old": UUID(old["job_id"]), "new": UUID(new["job_id"])},
                )
            ).all()
            assert len(rows) == 2
            assert [(version, calls, reserved) for version, calls, _, reserved in rows] == [
                (1, 4, 0),
                (2, 4, 0),
            ]
            assert all(size > 0 for _, _, size, _ in rows)
            assert not await db.scalar(text("""
                SELECT count(*) FROM om_run_slots s JOIN om_run_settlements r USING (attempt_id)
                JOIN om_runtime_jobs j USING (grant_id) WHERE j.job_id IN (:old,:new)
            """), {"old": UUID(old["job_id"]), "new": UUID(new["job_id"])})

    dbwork(work)
    for job, version in ((old, 1), (new, 2)):
        path = f"{URL}/{job['course_id']}"
        assert client.get(path, headers=PROTOCOL).json()["scheduler_version"] == version
        assert (
            client.get(path + "/classroom", headers=PROTOCOL).json()["job"]["status"] == "succeeded"
        )
        assert client.get(path + "/handout", headers=PROTOCOL).json()["status"] == "ready"
    assert len(adapter.calls) == 6 and len(adapter.handout_calls) == 2


def test_unknown_legacy_slot_blocks_step_after_worker_restart(runtime, monkeypatch):
    adapter, _ = runtime
    client = TestClient(app, base_url="https://testserver")
    headers = guest(client)
    legacy = submit(client, headers).json()
    legacy_scope = owner_scope(client, legacy)
    monkeypatch.setenv("EDUMIND_OM_SCHEDULER", "step")
    created = submit(client, {**guest(client), **PROTOCOL}).json()
    scope = owner_scope(client, created)

    async def exercise(sessions):
        async with sessions.begin() as db:
            # Model a deployment with a single permitted provider slot.
            await query(
                db,
                """
                UPDATE om_run_pools SET capacity=1 WHERE id IN
                  (SELECT provider_pool FROM om_runtime_control)
            """,
            )
            old = await jobs._claim(db)
            assert str(old.id) == legacy["job_id"]

        async def lost(_):
            raise ConnectionError

        with monkeypatch.context() as patch:
            patch.setattr(adapter, "generate_text", lost)
            await jobs._execute(sessions, old)
        assert await dispatch_next(sessions, "classroom")
        assert not adapter.calls
        async with sessions.begin() as db:
            pending = (
                await db.execute(
                    text("""
                SELECT r.attempt_id,r.reserved_bytes FROM om_legacy_dispatches l
                JOIN om_run_settlements r USING (attempt_id)
                WHERE l.job_id=:job AND r.dispatch_state='unknown'
            """),
                    {"job": old.id},
                )
            ).one()
            assert (
                await db.scalar(
                    text("""
                SELECT count(*) FROM om_run_slots WHERE attempt_id=:attempt
            """),
                    {"attempt": pending[0]},
                )
                == 4
            )
            assert (
                await db.scalar(
                    text("""
                SELECT count(*) FROM om_run_attempts
                WHERE job_id=:job AND settlement_ref IS NOT NULL
            """),
                    {"job": scope.job},
                )
                == 0
            )
            await query(db, "DELETE FROM users WHERE id=:owner", owner=legacy_scope.owner)
            assert await db.scalar(text("""
                SELECT detached_at IS NOT NULL FROM om_run_settlements WHERE attempt_id=:attempt
            """), {"attempt": pending[0]})
            receipt = TerminalReceipt("provider_terminal", 1, pending[1], 19)
            assert await settle_dispatch(db, pending[0], receipt)
            assert not await settle_dispatch(db, pending[0], receipt)
            await query(
                db,
                """
                UPDATE om_run_pools SET capacity=2 WHERE id IN
                  (SELECT provider_pool FROM om_runtime_control)
            """,
            )
        assert await dispatch_next(sessions, "classroom")
        assert await dispatch_next(sessions, "handout")

    dbwork(exercise)
    assert (
        client.get(f"{URL}/{created['course_id']}", headers=PROTOCOL).json()["status"]
        == "succeeded"
    )
    assert len(adapter.calls) == 3


def test_published_legacy_classroom_switches_only_handout_and_replays_old_keys(runtime):
    adapter, _ = runtime
    client = TestClient(app, base_url="https://testserver")
    headers = guest(client)
    old = submit(client, headers).json()
    scope = owner_scope(client, old)
    course = old["course_id"]
    adapter.handout_failure = True
    historical_key = str(uuid4())
    assert not adapter.handout_calls

    async def prepare(sessions):
        async with sessions.begin() as db:
            claim = await jobs._claim(db)
        await jobs._execute(sessions, claim)
        assert await course_handouts.dispatch(sessions)
        async with sessions.begin() as db:
            row = await db.get(Job, scope.job)
            course_handouts.save(row, {**row.progress["handout"], "keys": [historical_key]})
            grant = uuid4()
            await query(
                db,
                """
                INSERT INTO om_run_grants(id,expires_at,call_limit,byte_limit,token_limit)
                VALUES (:id,now()+interval '1 hour',10,1048576,2097152)
            """,
                id=grant,
            )
            return grant

    grant = dbwork(prepare)
    path = f"{URL}/{course}"
    before = client.get(path + "/classroom").json()

    async def verify(sessions):
        async with sessions() as db:
            digest = await preflight_history(db, scope, "handout")
        approved = HistoryApproval(scope, "handout", digest, "test-approval", "h-switch", grant)
        async with sessions.begin() as db:
            transition = await switch_history(db, approved)
            assert await switch_history(db, approved) == transition
        return transition

    transition = dbwork(verify)
    assert client.get(path + "/classroom").json() == before
    assert client.get(path + "/handout").status_code == 409
    legacy_headers = {**headers, **PROTOCOL, "Idempotency-Key": historical_key}
    assert client.post(path + "/handout/retry", headers=legacy_headers).status_code == 200
    assert not client.post(path + "/handout/retry", headers={**headers, **PROTOCOL}).is_success
    handout = client.get(path + "/handout", headers=PROTOCOL).json()
    command = step_resume(client, course, headers, handout["revision"], "handout/retry")
    assert command.status_code == 202
    replay = step_resume(client, course, headers, handout["revision"], "handout/retry")
    assert replay.status_code == 200
    adapter.handout_failure = False

    async def execute(sessions):
        assert await dispatch_next(sessions, "handout")
        with pytest.raises(StepConflict, match="prevents rollback"):
            async with sessions.begin() as db:
                await rollback_history(db, scope, transition)

    dbwork(execute)
    assert client.get(path + "/classroom").json() == before
    assert client.get(path + "/handout", headers=PROTOCOL).json()["calls_used"] == 2
    assert len(adapter.handout_calls) == 2 and len(adapter.calls) == 3


def test_missing_provider_config_has_no_dispatch_receipt(runtime, monkeypatch):
    from app.core import provider_factory
    from app.services.provider_gateway import ProviderError, ProviderErrorCode

    _, builds = runtime
    monkeypatch.setenv("EDUMIND_OM_SCHEDULER", "step")
    client = TestClient(app, base_url="https://testserver")
    headers = {**guest(client), **PROTOCOL}
    created = submit(client, headers).json()
    scope = owner_scope(client, created)
    path = f"{URL}/{created['course_id']}"

    def unavailable():
        raise ProviderError(ProviderErrorCode.CONFIGURATION_MISSING)

    async def exercise(sessions):
        with monkeypatch.context() as patch:
            patch.setattr(provider_factory, "build_default_provider_gateway", unavailable)
            assert await dispatch_next(sessions, "classroom")
        job = client.get(path, headers=PROTOCOL).json()
        assert job["error_code"] == "PROVIDER_CONFIGURATION_MISSING" and job["resume_available"]
        async with sessions() as db:
            assert not await db.scalar(
                text("""
                SELECT count(*) FROM om_run_attempts WHERE job_id=:job
                  AND settlement_ref IS NOT NULL
            """),
                scope.params(),
            )
        assert (
            step_resume(client, created["course_id"], headers, job["revision"]).status_code == 202
        )
        assert await dispatch_next(sessions, "classroom")
        assert await dispatch_next(sessions, "handout")

    dbwork(exercise)
    assert builds == [1, 1] and client.get(path, headers=PROTOCOL).json()["status"] == "succeeded"


def test_definite_legacy_outline_failure_can_start_under_approved_step_policy(runtime):
    adapter, _ = runtime
    client = TestClient(app, base_url="https://testserver")
    headers = guest(client)
    old = submit(client, headers).json()
    scope = owner_scope(client, old)
    grant = uuid4()

    async def transition(sessions):
        async with sessions.begin() as db:
            row = await db.get(Job, scope.job)
            row.state, row.stage, row.failure_code = "failed", "outline", "ENGINE_REJECTED_OUTPUT"
            row.progress = {"request_pending": False, "calls_used": 1, "prompt_bytes": 21633}
            await query(
                db,
                """
                INSERT INTO om_run_grants(id,expires_at,call_limit,byte_limit,token_limit)
                VALUES (:id,now()+interval '1 hour',5,1048576,2097152)
            """,
                id=grant,
            )
        async with sessions() as db:
            digest = await preflight_history(db, scope, "classroom")
        async with sessions.begin() as db:
            await switch_history(
                db,
                HistoryApproval(
                    scope,
                    "classroom",
                    digest,
                    "explicit-outline-fixture",
                    "switch",
                    grant,
                ),
            )

    dbwork(transition)
    path = f"{URL}/{old['course_id']}"
    job = client.get(path, headers=PROTOCOL).json()
    assert job["progress"]["calls_used"] == 1 and job["resume_available"]
    assert step_resume(client, old["course_id"], headers, job["revision"]).status_code == 202

    async def exercise(sessions):
        assert await dispatch_next(sessions, "classroom")
        assert await dispatch_next(sessions, "handout")

    dbwork(exercise)
    complete = client.get(path, headers=PROTOCOL).json()
    assert complete["status"] == "succeeded" and complete["progress"]["calls_used"] == 4
    assert adapter.calls == ["outline", "scene-content", "scene-actions"]
