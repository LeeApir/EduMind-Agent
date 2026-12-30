"""Confirmed truncation recovers the failed lesson or handout in isolated PostgreSQL."""

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_course_generation_jobs import (
    account,
    configure_widget_repair,
    setup,  # noqa: F401
    step_resume,
    submit,
)
from test_course_output import configure
from test_course_runtime import PROTOCOL, drain_classroom, owner_scope, runtime  # noqa: F401
from test_free_course_api import dbwork, migrate  # noqa: F401

from app.main import app
from app.models.course_generation_job import CourseGenerationJob
from app.services.course_runtime import dispatch_next
from app.services.course_step_settlement import TerminalReceipt, settle_dispatch
from app.services.course_step_store import one, query
from app.services.course_step_worker import LimitedStepWorker
from app.services.provider_gateway import (
    OutputFailureReason,
    ProviderError,
    ProviderErrorCode,
    TokenUsage,
)


@pytest.fixture
def create_course():
    scopes = []

    def create():
        client = TestClient(app, base_url="https://testserver")
        headers = {**account(client), **PROTOCOL}
        submitted = submit(client, headers)
        assert submitted.status_code == 202, submitted.text
        created = submitted.json()
        scope = owner_scope(client, created)
        scopes.append(scope)
        return client, headers, scope, created["course_id"]

    yield create

    async def cleanup(sessions):
        async with sessions.begin() as db:
            for scope in scopes:
                await query(db, "DELETE FROM om_course_jobs WHERE id=:job AND user_id=:owner",
                            **scope.params())

    dbwork(cleanup)


def truncated():
    return ProviderError(
        ProviderErrorCode.INVALID_OUTPUT,
        output_failure_reason=OutputFailureReason.OUTPUT_TOKEN_LIMIT,
        usage=TokenUsage(15, 9),
    )


@pytest.mark.parametrize("simulation", [False, True])
def test_pg_verified_legacy_cut_resumes_only_eighth_scene(
    runtime, create_course, monkeypatch, simulation,  # noqa: F811
):
    adapter, _ = runtime
    configure_widget_repair(adapter)
    adapter.failure = ""
    adapter.scene_types = ["slide"] * 7 + ["interactive" if simulation else "slide"]
    original = adapter.generate_text
    seen = []
    configure(monkeypatch, adapter)

    async def fixed(request):
        system, user = (message.content for message in request.messages)
        if ("Simulation Widget Content Generator" in system if simulation else
                "Slide Content Generator" in system and "第 8 幕" in user):
            seen.append(request)
            if len(seen) == 1:
                raise truncated()
        return await original(request)

    adapter.generate_text = fixed
    client, headers, scope, course = create_course()
    path = f"/api/om-course-jobs/{course}"

    async def drive(sessions):
        async with sessions.begin() as db:
            row = await db.get(CourseGenerationJob, scope.job)
            # Emulate a step job admitted before managed output was introduced.
            progress = dict(row.progress)
            del progress["generation_output_binding"]
            row.progress = progress
        monkeypatch.delenv("EDUMIND_COURSE_OUTPUT_CAPABILITIES")
        assert await drain_classroom(sessions)
        assert len(seen) == 1
        async with sessions.begin() as db:
            row = await db.get(CourseGenerationJob, scope.job)
            assert row.prefix_count == 7 and row.failure_code == "OUTPUT_TRUNCATED"
            prefix = row.progress["scenes"]
            # Exercise pre-policy records by removing the new optional metadata.
            row.progress = {k: v for k, v in row.progress.items() if k != "output_recovery"}
        paused = client.get(path, headers=PROTOCOL).json()
        assert paused["resume_available"]
        replay = {**headers, "Idempotency-Key": str(uuid4())}
        assert step_resume(client, course, replay, paused["revision"]).status_code == 202
        assert step_resume(client, course, replay, paused["revision"]).status_code == 200
        assert await drain_classroom(sessions)
        classroom = client.get(path + "/classroom", headers=PROTOCOL).json()
        assert classroom["job"]["status"] == "succeeded"
        assert classroom["classroom"]["scenes"][:7] == prefix

    dbwork(drive)
    assert [r.max_output_tokens for r in seen] == [8192 if simulation else 4096] * 2
    assert "Return a complete, shorter result." in seen[1].messages[0].content


@pytest.mark.parametrize("expanded", [False, True])
def test_pg_new_route_uses_one_changed_attempt_after_truncation(
    runtime, create_course, monkeypatch, expanded,  # noqa: F811
):
    adapter, _ = runtime
    configure_widget_repair(adapter)
    adapter.failure = ""
    adapter.scene_types = ["slide"]
    content = []
    original = adapter.generate_text
    monkeypatch.setattr("app.services.course_step_retry.random.uniform", lambda *_: 0)

    async def fixed(request):
        if "# Slide Content Generator" in request.messages[0].content:
            content.append(request)
            if len(content) == 2:
                assert client.get(path, headers=PROTOCOL).json()["auto_recovering"]
            if len(content) == 1 or not expanded:
                raise truncated()
        return await original(request)

    adapter.generate_text = fixed
    configure(monkeypatch, adapter, window=8192)
    client, headers, scope, course = create_course()
    path = f"/api/om-course-jobs/{course}"

    async def drive(sessions):
        assert await dispatch_next(sessions, "classroom")
        assert not client.get(path, headers=PROTOCOL).json()["auto_recovering"]
        assert await dispatch_next(sessions, "classroom")
        assert len(content) == 1
        for _ in range(2):
            assert client.get(path, headers=PROTOCOL).json()["auto_recovering"]
            assert not client.get(path + "/handout", headers=PROTOCOL).json()["auto_recovering"]
        assert len(content) == 1
        if expanded:
            configure(monkeypatch, adapter, window=14000)
        assert await drain_classroom(sessions)
        async with sessions() as db:
            job = await db.get(CourseGenerationJob, scope.job)
            assert job.state == ("succeeded" if expanded else "failed")
        assert not client.get(path, headers=PROTOCOL).json()["auto_recovering"]
        if not expanded:
            paused = client.get(path, headers=PROTOCOL).json()
            assert paused["error_code"] == "OUTPUT_TRUNCATED"
            assert not paused["resume_available"]
            assert not await dispatch_next(sessions, "classroom")

    dbwork(drive)
    assert [r.max_output_tokens for r in content] == [8192, 14000 if expanded else 8192]
    second = content[1].messages[0].content
    assert ("Return a complete, shorter result." in second) is (not expanded)


@pytest.mark.parametrize(
    "fault", ["truncated", "restart", "revoked", "budget", "unknown", "automatic"])
def test_pg_handout_resume_rechecks_independent_authority(
    runtime, create_course, monkeypatch, fault,  # noqa: F811
):
    adapter, _ = runtime
    configure(monkeypatch, adapter, window=8192)
    original = adapter.generate_text
    seen = []
    resumable = fault in {"truncated", "restart"}

    class WorkerExited(BaseException):
        pass

    async def crash_after_receipt(*_):
        raise WorkerExited

    async def fixed(request):
        if "edumind.course-handout.v1" in request.messages[0].content:
            seen.append(request)
            if len(seen) == 1:
                if fault == "unknown":
                    raise TimeoutError
                raise truncated()
        return await original(request)

    adapter.generate_text = fixed
    client, headers, scope, course = create_course()
    path = f"/api/om-course-jobs/{course}"

    async def drive(sessions):
        assert await drain_classroom(sessions)
        async with sessions.begin() as db:
            row = await db.get(CourseGenerationJob, scope.job)
            row.progress = {**row.progress, "automatic_retries": fault == "automatic"}
            if fault == "budget":
                await query(db, """
                    UPDATE om_run_grants SET authorization_kind='trial',
                      expires_at=clock_timestamp()+interval '1 hour',
                      call_limit=used_calls+1, byte_limit=1048576, token_limit=2097152
                    WHERE id IN (
                      SELECT grant_id FROM om_run_branches WHERE job_id=:job AND branch='handout'
                    )
                """, job=scope.job)
        classroom = client.get(path + "/classroom", headers=PROTOCOL).json()
        if fault == "automatic":
            monkeypatch.setattr("app.services.course_step_retry.random.uniform", lambda *_: 0)
            assert await dispatch_next(sessions, "handout")
            for _ in range(2):
                assert client.get(path + "/handout", headers=PROTOCOL).json()["auto_recovering"]
                assert client.get(path + "/classroom", headers=PROTOCOL).json() == classroom
            assert len(seen) == 1
            assert await dispatch_next(sessions, "handout")
            assert len(seen) == 2
            handout = client.get(path + "/handout", headers=PROTOCOL).json()
            assert handout["status"] == "ready" and not handout["auto_recovering"]
            assert not await dispatch_next(sessions, "handout")
            return
        if fault == "restart":
            with monkeypatch.context() as stopped_worker:
                stopped_worker.setattr(LimitedStepWorker, "_pause", crash_after_receipt)
                with pytest.raises(WorkerExited):
                    await dispatch_next(sessions, "handout")
            async with sessions.begin() as db:
                await query(db, """
                    UPDATE om_run_branches SET lease_until=clock_timestamp()
                    WHERE job_id=:job AND branch='handout'
                """, job=scope.job)
            assert await dispatch_next(sessions, "handout")
        else:
            assert await dispatch_next(sessions, "handout")
        assert len(seen) == 1
        if fault == "revoked":
            async with sessions.begin() as db:
                await query(db, """
                    UPDATE om_run_grants SET revoked=true
                    WHERE id IN (
                      SELECT grant_id FROM om_run_branches WHERE job_id=:job AND branch='handout'
                    )
                """, job=scope.job)
        handout = client.get(path + "/handout", headers=PROTOCOL).json()
        assert not handout["auto_recovering"]
        assert handout["retry_available"] is resumable, handout
        assert handout["error"] == ("UNKNOWN_RESULT" if fault == "unknown" else "OUTPUT_TRUNCATED")
        command = {
            **headers, "X-Course-Revision": str(handout["revision"]),
            "Idempotency-Key": str(uuid4()),
        }
        retry = client.post(path + "/handout/retry", headers=command)
        assert retry.status_code == (202 if resumable else 409), retry.text
        if resumable:
            assert client.post(path + "/handout/retry", headers=command).status_code == 200
            assert not client.get(path + "/handout", headers=PROTOCOL).json()["auto_recovering"]
            assert await dispatch_next(sessions, "handout")
            assert len(seen) == 2
            assert "Return a complete, shorter result." in seen[1].messages[0].content
            assert client.get(path + "/handout", headers=PROTOCOL).json()["status"] == "ready"
            async with sessions.begin() as db:
                await query(db, """
                    UPDATE om_run_grants SET revoked=true WHERE id IN (
                      SELECT grant_id FROM om_run_branches WHERE job_id=:job AND branch='handout'
                    )
                """, job=scope.job)
            assert client.post(path + "/handout/retry", headers=command).status_code == 409
        assert not await dispatch_next(sessions, "handout")
        if fault == "unknown":
            async with sessions.begin() as db:
                receipt = await one(db, """
                    SELECT r.attempt_id,r.reserved_bytes FROM om_run_settlements r
                    JOIN om_run_attempts a ON a.settlement_ref=r.attempt_id
                    JOIN om_run_steps s ON s.id=a.step_id
                    WHERE s.job_id=:job AND s.kind='handout' AND r.dispatch_state='unknown'
                """, job=scope.job)
                terminal = TerminalReceipt("provider_terminal", 1, receipt["reserved_bytes"], 24)
                assert await settle_dispatch(db, receipt["attempt_id"], terminal)
                assert not await settle_dispatch(db, receipt["attempt_id"], terminal)
            assert not await dispatch_next(sessions, "handout")
            assert client.post(path + "/handout/retry", headers=command).status_code == 409
        assert len(seen) == (2 if resumable else 1)
        after = client.get(path + "/classroom", headers=PROTOCOL).json()
        assert after["classroom"] == classroom["classroom"]
        assert after["job"] == classroom["job"]

    dbwork(drive)
