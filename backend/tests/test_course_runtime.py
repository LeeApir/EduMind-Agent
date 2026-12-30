"""Exercise managed scheduling, shared receipts and history controls."""

import asyncio
import json
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_course_generation_jobs import GOAL, URL, account, setup, step_resume, submit  # noqa: F401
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
from app.services.provider_gateway import TextResult, TokenUsage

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


async def drain_classroom(sessions):
    assert await dispatch_next(sessions, "classroom")
    for _ in range(100):
        if not await dispatch_next(sessions, "classroom"):
            return True
    pytest.fail("managed queue did not drain")


def test_selector_and_activation_fail_closed_before_legacy_drain(setup, monkeypatch):  # noqa: F811
    adapter, _ = setup
    client = TestClient(app, base_url="https://testserver")
    headers = account(client)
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
    headers = account(client)
    monkeypatch.setenv("EDUMIND_OM_ENABLE_PROCEDURAL_SKILL", "1")
    old = submit(client, headers).json()
    assert old["scheduler_version"] == 1
    from test_course_output import configure

    configure(monkeypatch, adapter)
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
            assert not claim.progress.get("auto_procedural_skill")
            managed = await db.get(Job, UUID(new["job_id"]))
            assert managed.progress["auto_procedural_skill"] is True
        await jobs._execute(sessions, claim)
        assert await course_handouts.dispatch(sessions)
        assert await dispatch_next(sessions, "classroom")
        assert "EduMind procedural practice is available." in adapter.scene_prompts[-1][1]
        monkeypatch.setenv("EDUMIND_OM_ENABLE_PROCEDURAL_SKILL", "0")
        assert await drain_classroom(sessions)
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
    headers = account(client)
    legacy = submit(client, headers).json()
    legacy_scope = owner_scope(client, legacy)
    from test_course_output import configure

    configure(monkeypatch, adapter)
    other = TestClient(app, base_url="https://testserver")
    created = submit(other, {**account(other), **PROTOCOL}).json()
    scope = owner_scope(other, created)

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
        assert await drain_classroom(sessions)
        assert await dispatch_next(sessions, "handout")

    dbwork(exercise)
    assert (
        other.get(f"{URL}/{created['course_id']}", headers=PROTOCOL).json()["status"]
        == "succeeded"
    )
    assert len(adapter.calls) == 3


def test_published_legacy_classroom_switches_only_handout_and_replays_old_keys(runtime):
    adapter, _ = runtime
    client = TestClient(app, base_url="https://testserver")
    headers = account(client)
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

    adapter, _ = runtime
    from test_course_output import configure

    captured = configure(monkeypatch, adapter)
    client = TestClient(app, base_url="https://testserver")
    headers = {**account(client), **PROTOCOL}
    created = submit(client, headers).json()
    scope = owner_scope(client, created)
    path = f"{URL}/{created['course_id']}"

    def unavailable(**_):
        raise ProviderError(ProviderErrorCode.CONFIGURATION_MISSING)

    async def exercise(sessions):
        with monkeypatch.context() as patch:
            patch.setattr(provider_factory, "build_default_provider_gateway", unavailable)
            assert await drain_classroom(sessions)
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
        assert await drain_classroom(sessions)
        assert await dispatch_next(sessions, "handout")

    dbwork(exercise)
    assert len(captured) == 4 and client.get(path, headers=PROTOCOL).json()["status"] == "succeeded"


def test_definite_legacy_outline_failure_can_start_under_approved_step_policy(runtime):
    adapter, _ = runtime
    client = TestClient(app, base_url="https://testserver")
    headers = account(client)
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
        assert await drain_classroom(sessions)
        assert await dispatch_next(sessions, "handout")

    dbwork(exercise)
    complete = client.get(path, headers=PROTOCOL).json()
    assert complete["status"] == "succeeded" and complete["progress"]["calls_used"] == 4
    assert adapter.calls == ["outline", "scene-content", "scene-actions"]


@pytest.mark.parametrize("capacity", [1, 2])
def test_live_legacy_handout_does_not_stop_classroom(runtime, monkeypatch, capacity):
    import asyncio

    adapter, _ = runtime
    adapter.handout_pause = True
    client = TestClient(app, base_url="https://testserver")
    course = submit(client, account(client)).json()["course_id"]
    engine = jobs.run_engine
    pending = []

    async def exercise(sessions):
        async def overlap(goal, cid, ask, plan, scene, **kwargs):
            async def start_handout(value):
                await plan(value)
                pending.append(asyncio.create_task(course_handouts.dispatch(sessions)))
                async with asyncio.timeout(5):
                    while not adapter.handout_calls:
                        await asyncio.sleep(0.01)

            return await engine(goal, cid, ask, start_handout, scene, **kwargs)

        monkeypatch.setattr(jobs, "run_engine", overlap)
        async with sessions.begin() as db:
            await query(
                db,
                "UPDATE om_run_pools SET capacity=:cap WHERE id IN "
                "(SELECT provider_pool FROM om_runtime_control)",
                cap=capacity,
            )
            claim = await jobs._claim(db)
        task = asyncio.create_task(jobs._execute(sessions, claim))
        try:
            async with asyncio.timeout(8):
                while not adapter.handout_calls:
                    await asyncio.sleep(0.01)
                if capacity == 2:
                    await task
                    assert len(adapter.calls) == 3
                else:
                    await asyncio.sleep(0.2)
                    assert not task.done() and adapter.calls == ["outline"]
        finally:
            adapter.handout_release.set()
            await asyncio.gather(task, *pending)
            async with sessions.begin() as db:
                await query(
                    db,
                    "UPDATE om_run_pools SET capacity=2 WHERE id IN "
                    "(SELECT provider_pool FROM om_runtime_control)",
                )

    dbwork(exercise)
    path = f"{URL}/{course}"
    assert client.get(path).json()["status"] == "succeeded"
    assert client.get(path + "/handout").json()["status"] == "ready"
    assert len(adapter.calls) == 3 and len(adapter.handout_calls) == 1


@pytest.mark.parametrize("branch", ["classroom", "handout"])
@pytest.mark.parametrize("reason", ["auth", "balance", "temporary"])
def test_legacy_refusal_controls_shared_step_pool(runtime, monkeypatch, branch, reason):
    from app.services.provider_gateway import ProviderError, ProviderErrorCode, RejectionEvidence

    adapter, _ = runtime
    old = TestClient(app, base_url="https://testserver")
    submit(old, account(old))
    new = TestClient(app, base_url="https://testserver")
    from test_course_output import configure

    configure(monkeypatch, adapter)
    created = submit(new, {**account(new), **PROTOCOL}).json()
    refused = []

    async def fail(request):
        refused.append(request)
        if reason == "auth":
            raise ProviderError(ProviderErrorCode.AUTHENTICATION_FAILED)
        evidence = (
            RejectionEvidence.BALANCE if reason == "balance" else RejectionEvidence.RATE_LIMIT
        )
        raise ProviderError(ProviderErrorCode.RATE_LIMITED, rejection=evidence)

    async def exercise(sessions):
        async with sessions.begin() as db:
            claim = await jobs._claim(db)
        if branch == "handout":
            await jobs._execute(sessions, claim)
        before = len(adapter.calls)
        try:
            with monkeypatch.context() as patch:
                patch.setattr(adapter, "generate_text", fail)
                if branch == "handout":
                    assert await course_handouts.dispatch(sessions)
                else:
                    await jobs._execute(sessions, claim)
            assert len(refused) == 1
            async with sessions() as db:
                paused = await db.scalar(
                    text(
                        "SELECT paused FROM om_run_pools WHERE id IN "
                        "(SELECT provider_pool FROM om_runtime_control)"
                    )
                )
                assert paused == (reason != "temporary")
                assert not await db.scalar(
                    text(
                        "SELECT count(*) FROM om_legacy_dispatches l "
                        "JOIN om_run_slots USING (attempt_id) WHERE l.job_id=:job"
                    ),
                    {"job": claim.id},
                )
            assert await drain_classroom(sessions)
            assert len(adapter.calls) - before == (3 if reason == "temporary" else 0)
            if reason == "temporary":
                assert await dispatch_next(sessions, "handout")
                assert (
                    new.get(f"{URL}/{created['course_id']}", headers=PROTOCOL).json()["status"]
                    == "succeeded"
                )
        finally:
            # Restore the isolated fixture's pool for the next parametrized case.
            async with sessions.begin() as db:
                await query(
                    db,
                    "UPDATE om_run_pools SET paused=false WHERE id IN "
                    "(SELECT provider_pool FROM om_runtime_control)",
                )

    dbwork(exercise)


def test_unknown_legacy_retry_is_rejected_and_stale_queue_head_skipped(runtime, monkeypatch):
    adapter, _ = runtime

    async def classroom(sessions):
        async with sessions.begin() as db:
            claim = await jobs._claim(db)
        await jobs._execute(sessions, claim)

    async def lost(request):
        raise TimeoutError

    client = TestClient(app, base_url="https://testserver")
    headers = account(client)
    first = submit(client, headers).json()
    dbwork(classroom)
    with monkeypatch.context() as patch:
        patch.setattr(adapter, "generate_text", lost)
        assert dbwork(course_handouts.dispatch)
    path = f"{URL}/{first['course_id']}/handout"
    assert not client.get(path).json()["retry_available"]
    assert (
        client.post(
            path + "/retry", headers={**headers, "Idempotency-Key": str(uuid4())}
        ).status_code
        == 409
    )
    other = TestClient(app, base_url="https://testserver")
    second = submit(other, account(other)).json()
    dbwork(classroom)

    async def exercise(sessions):
        async with sessions.begin() as db:
            row = await db.get(Job, UUID(first["job_id"]))
            # Reproduce an accepted retry left queued by an earlier binary.
            course_handouts.save(
                row, {**row.progress["handout"], "status": "queued", "error": None}
            )
        assert await course_handouts.dispatch(sessions)
        assert not await course_handouts.dispatch(sessions)
        async with sessions.begin() as db:
            attempt, size, slots = (
                await db.execute(
                    text("""
                SELECT r.attempt_id,r.reserved_bytes,count(*) FROM om_legacy_dispatches l
                JOIN om_run_settlements r USING (attempt_id) JOIN om_run_slots USING (attempt_id)
                WHERE l.job_id=:job AND r.dispatch_state='unknown'
                GROUP BY r.attempt_id,r.reserved_bytes
            """),
                    {"job": row.id},
                )
            ).one()
            assert slots == 4
            await query(db, "DELETE FROM om_course_jobs WHERE id=:job", job=row.id)
            assert await settle_dispatch(
                db, attempt, TerminalReceipt("provider_terminal", 1, size, 19)
            )

    dbwork(exercise)
    assert other.get(f"{URL}/{second['course_id']}/handout").json()["status"] == "ready"
    assert len(adapter.handout_calls) == 1


@pytest.mark.parametrize("failure", ["BUDGET", "TEMPLATE"])
def test_history_imports_only_proven_first_handout_refusals(runtime, monkeypatch, failure):
    adapter, _ = runtime
    monkeypatch.setenv("EDUMIND_OM_MAX_MODEL_CALLS", "3")
    client = TestClient(app, base_url="https://testserver")
    headers = account(client)
    made = submit(client, headers).json()
    scope = owner_scope(client, made)
    path = f"{URL}/{made['course_id']}"
    grant = uuid4()

    async def missing_template(job):
        raise OSError("missing template")

    async def prepare(sessions):
        async with sessions.begin() as db:
            claim = await jobs._claim(db)
        await jobs._execute(sessions, claim)
        with monkeypatch.context() as patch:
            if failure == "TEMPLATE":
                patch.setattr(course_handouts, "render", missing_template)
            assert await course_handouts.dispatch(sessions)
        async with sessions.begin() as db:
            row = await db.get(Job, scope.job)
            assert row.progress["handout"] == {"status": "failed", "error": failure}
            await query(
                db,
                """
                INSERT INTO om_run_grants(id,expires_at,call_limit,byte_limit,token_limit)
                VALUES (:id,now()+interval '1 hour',4,1048576,2097152)
                """,
                id=grant,
            )
            return row.progress

    original = dbwork(prepare)
    before = client.get(path + "/classroom").json()

    async def migrate_refusal(sessions):
        async with sessions() as db:
            digest = await preflight_history(db, scope, "handout")
            assert (await db.get(Job, scope.job)).progress == original
        approval = HistoryApproval(scope, "handout", digest, "review", "zero", grant)
        for extra in (
            {"calls": 0},
            {"bytes": 0},
            {"calls": None, "bytes": 0},
            {"attempt": str(uuid4())},
            {"keys": [str(uuid4())]},
            {"input_tokens": 1},
            {"calls": 0, "bytes": 0, "keys": [str(uuid4())]},
        ):
            async with sessions.begin() as db:
                row = await db.get(Job, scope.job)
                row.progress = {**original, "handout": {**original["handout"], **extra}}
                await db.flush()
                with pytest.raises(StepConflict, match="usage evidence"):
                    await preflight_history(db, scope, "handout")
                with pytest.raises(StepConflict, match="usage evidence"):
                    await switch_history(db, approval)
                await db.rollback()  # Preserve the approved timestamp as well as progress.
        async with sessions.begin() as db:
            transition = await switch_history(db, approval)
            assert await switch_history(db, approval) == transition
            handout = (await db.get(Job, scope.job)).progress["handout"]
            assert handout["calls"] == handout["bytes"] == 0
            assert (
                await db.execute(
                    text("SELECT used_calls,used_bytes FROM om_run_grants WHERE id=:id"),
                    {"id": grant},
                )
            ).one() == (3, original["prompt_bytes"])
        if failure == "TEMPLATE":
            async with sessions.begin() as db:
                await rollback_history(db, scope, transition)
            async with sessions() as db:
                assert (await db.get(Job, scope.job)).progress == original

    dbwork(migrate_refusal)
    assert not adapter.handout_calls
    if failure == "BUDGET":
        h = client.get(path + "/handout", headers=PROTOCOL).json()
        assert h["retry_available"] and h["calls_used"] == 0
        assert (
            step_resume(
                client, made["course_id"], headers, h["revision"], "handout/retry"
            ).status_code
            == 202
        )

        async def retry(sessions):
            assert await dispatch_next(sessions, "handout")

        dbwork(retry)
        h = client.get(path + "/handout", headers=PROTOCOL).json()
        assert h["status"] == "ready" and h["calls_used"] == 1
        assert len(adapter.handout_calls) == 1
    assert len(adapter.calls) == 3
    assert client.get(path + "/classroom").json() == before


def test_history_requires_both_usage_ledgers_before_writing(runtime):
    adapter, _ = runtime
    client = TestClient(app, base_url="https://testserver")
    made = submit(client, account(client)).json()
    scope = owner_scope(client, made)
    adapter.handout_failure = True
    grant = uuid4()

    async def exercise(sessions):
        async with sessions.begin() as db:
            claim = await jobs._claim(db)
        await jobs._execute(sessions, claim)
        assert await course_handouts.dispatch(sessions)
        async with sessions.begin() as db:
            original = (await db.get(Job, scope.job)).progress
            await query(
                db,
                """
                INSERT INTO om_run_grants(id,expires_at,call_limit,byte_limit,token_limit)
                VALUES (:id,now()+interval '1 hour',10,1048576,2097152)
            """,
                id=grant,
            )
            digest = await preflight_history(db, scope, "handout")
        approval = HistoryApproval(scope, "handout", digest, "review", "missing-counter", grant)
        for field in ("calls_used", "prompt_bytes", "calls", "bytes", "stripped", "zeroed"):
            async with sessions.begin() as db:
                row = await db.get(Job, scope.job)
                broken = {**original, "handout": dict(original["handout"])}
                if field in {"stripped", "zeroed"}:
                    # A settled dispatch contradicts even an apparent first refusal.
                    broken["handout"] = {"status": "failed", "error": "BUDGET"}
                    if field == "zeroed":
                        broken["handout"].update(calls=0, bytes=0)
                elif field in {"calls_used", "prompt_bytes"}:
                    del broken[field]
                else:
                    del broken["handout"][field]
                row.progress = broken
            async with sessions.begin() as db:
                with pytest.raises(StepConflict, match="usage evidence"):
                    await preflight_history(db, scope, "handout")
                with pytest.raises(StepConflict, match="usage evidence"):
                    await switch_history(db, approval)
            async with sessions() as db:
                row = await db.get(Job, scope.job)
                assert row.handout_scheduler_version == row.scheduler_version == 1
                assert row.progress == broken
                assert not await db.scalar(
                    text("SELECT count(*) FROM om_run_transitions WHERE job_id=:job"),
                    scope.params(),
                )
                assert (
                    await db.execute(
                        text(
                            "SELECT used_calls,used_bytes,used_tokens FROM "
                            "om_run_grants WHERE id=:id"
                        ),
                        {"id": grant},
                    )
                ).one() == (0, 0, 0)

    dbwork(exercise)
    assert len(adapter.calls) == 3 and len(adapter.handout_calls) == 1


def test_incomplete_legacy_queue_head_does_not_block_next_owner(runtime):
    adapter, _ = runtime
    first = TestClient(app, base_url="https://testserver")
    second = TestClient(app, base_url="https://testserver")
    damaged = submit(first, account(first)).json()
    healthy = submit(second, account(second)).json()

    async def exercise(sessions):
        for _ in range(2):
            async with sessions.begin() as db:
                claim = await jobs._claim(db)
            await jobs._execute(sessions, claim)
        async with sessions.begin() as db:
            row = await db.get(Job, UUID(damaged["job_id"]))
            row.progress = {k: v for k, v in row.progress.items() if k != "plan"}
        assert await course_handouts.dispatch(sessions)
        assert not await course_handouts.dispatch(sessions)
        async with sessions.begin() as db:
            assert not await db.scalar(
                text("SELECT count(*) FROM om_legacy_dispatches "
                     "WHERE job_id=:id AND branch='handout'"), {"id": row.id}
            )
            await query(db, "DELETE FROM om_course_jobs WHERE id=:job", job=row.id)

    dbwork(exercise)
    assert len(adapter.handout_calls) == 1
    assert second.get(f"{URL}/{healthy['course_id']}/handout").json()["status"] == "ready"


def test_managed_turns_rotate_owners_and_do_not_claim_the_same_step(runtime, monkeypatch):
    adapter, _ = runtime
    from test_course_output import configure

    configure(monkeypatch, adapter)
    submitted = []
    for name in ("甲", "乙"):
        client = TestClient(app, base_url="https://testserver")
        value = submit(client, {**account(client), **PROTOCOL}, f"学习队列轮转·{name}").json()
        submitted.append(owner_scope(client, value))

    started = asyncio.Event()
    release = asyncio.Event()
    owner_order = []
    active = 0
    peak = 0

    async def reply(request):
        nonlocal active, peak
        system, user = (message.content for message in request.messages)
        if not system.startswith("# Scene Outline Generator"):
            pytest.fail("Only a single outline turn per course was requested")
        name = next(name for name in ("甲", "乙") if f"学习队列轮转·{name}" in user)
        owner_order.append(name)
        active += 1
        peak = max(peak, active)
        if active == 2:
            started.set()
        await release.wait()
        active -= 1
        return TextResult(json.dumps({
            "courseTitle": f"队列轮转·{name}",
            "languageDirective": "中文",
            "outlines": [{
                "id": f"scene-{index}", "type": "slide", "title": f"章节 {index}",
                "description": "学习如何轮转", "keyPoints": ["先来先服务"],
            } for index in range(1, 4)],
        }), "fixed-response", TokenUsage(13, 7))

    monkeypatch.setattr(adapter, "generate_text", reply)

    async def exercise(sessions):
        tasks = [asyncio.create_task(dispatch_next(sessions)) for _ in submitted]
        try:
            await asyncio.wait_for(started.wait(), 15)
            assert sorted(owner_order) == ["乙", "甲"]
            assert not await dispatch_next(sessions, "classroom")
            assert not await dispatch_next(sessions, "handout")
            async with sessions() as db:
                assert await db.scalar(text("""
                    SELECT count(*) FROM om_run_slots WHERE pool_id IN
                        (SELECT provider_pool FROM om_runtime_control)
                """)) == 2
        finally:
            release.set()
            assert all(await asyncio.gather(*tasks))
        assert peak == 2
        async with sessions() as db:
            for scope in submitted:
                job = await db.get(Job, scope.job)
                assert job.user_id == scope.owner and job.state == "queued"
                assert job.progress["calls_used"] == 1 and job.prefix_count == 0
            assert not await db.scalar(text("""
                SELECT count(*) FROM om_run_slots WHERE pool_id IN
                    (SELECT provider_pool FROM om_runtime_control)
            """))

    async def cleanup(sessions):
        async with sessions.begin() as db:
            for scope in submitted:
                await query(db, "DELETE FROM users WHERE id=:owner", owner=scope.owner)

    try:
        dbwork(exercise)
    finally:
        dbwork(cleanup)
