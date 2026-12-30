"""Exercise the owner-facing continuation command through PostgreSQL and a fixed gateway."""

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_course_continuation_capacity import dispose
from test_course_generation_jobs import account, setup, step_resume, submit  # noqa: F401
from test_course_output import configure
from test_course_prefetch import GOAL, OrderedReplay, stored_content
from test_course_runtime import PROTOCOL, drain_classroom, owner_scope, runtime  # noqa: F401
from test_free_course_api import dbwork, migrate  # noqa: F401

from app.main import app
from app.services.course_runtime import dispatch_next
from app.services.course_step_settlement import TerminalReceipt, settle_dispatch
from app.services.course_step_store import one, query
from app.services.provider_gateway import (
    OutputFailureReason,
    ProviderError,
    ProviderErrorCode,
    TokenUsage,
)


@pytest.mark.parametrize(("prefix", "total", "step"), [(3, 7, "actions"), (1, 5, "content"),
                                                    (4, 8, "content")])
def test_resume_publishes_from_first_missing_step(runtime, monkeypatch, prefix, total, step):  # noqa: F811
    fixture, _ = runtime
    replay = OrderedReplay(total)
    monkeypatch.setattr(fixture, "generate_text", replay.generate_text)
    configure(monkeypatch, fixture, window=9000)
    client = TestClient(app, base_url="https://testserver")
    headers = {**account(client), **PROTOCOL}
    created = submit(client, headers, GOAL)
    assert created.status_code == 202
    scope = owner_scope(client, created.json())
    course_id = created.json()["course_id"]
    path = f"/api/om-course-jobs/{course_id}"
    library = f"/api/course-library/courses/{course_id}"

    def library_can_resume():
        card = client.get(library)
        assert card.status_code == 200, card.text
        return "resume_generation" in card.json()["actions"]
    target = step, prefix + 1

    async def reply(kind, order, payload):
        if (kind, order) == target and replay.visits[target] == 1:
            if step == "actions":
                raise ProviderError(ProviderErrorCode.TIMEOUT)
            raise ProviderError(
                ProviderErrorCode.INVALID_OUTPUT,
                output_failure_reason=OutputFailureReason.OUTPUT_TOKEN_LIMIT,
                usage=TokenUsage(11, 7),
            )
        return payload

    replay.on_request = reply

    async def run(sessions):
        async with sessions.begin() as db:
            # Recover an already accepted historical course, not a newly
            # enrolled job with proactive automatic-retry authorization.
            from app.models.course_generation_job import CourseGenerationJob
            row = await db.get(CourseGenerationJob, scope.job)
            row.progress = {**row.progress, "automatic_retries": False}
        for _ in range(20):
            if not await dispatch_next(sessions, "classroom"):
                break
        before = client.get(path + "/classroom", headers=PROTOCOL).json()
        assert before["job"]["status"] == "failed"
        scenes = before["classroom"]["scenes"]
        assert len(scenes) == prefix
        monkeypatch.setenv("EDUMIND_OM_CLASSROOM_CONTINUATION", "1")
        original = None
        if step == "actions":
            assert before["job"]["error_code"] == "UNKNOWN_RESULT"
            assert await dispatch_next(sessions, "classroom")  # Discover legacy loss.
            waiting = client.get(path, headers=PROTOCOL).json()
            assert waiting["continuation"]["reason"] == "protection_wait"
            assert not waiting["resume_available"]
            assert not library_can_resume()
            async with sessions.begin() as db:
                original = await one(db, """
                    SELECT s.attempt_id,s.reserved_bytes FROM om_run_settlements s
                    JOIN om_run_attempts a ON a.id=s.attempt_id WHERE a.job_id=:job
                    AND a.state='unknown' AND s.classroom_protect_until IS NOT NULL
                """, job=scope.job)
                assert original is not None
                await query(db, """
                    UPDATE om_run_settlements SET classroom_protect_until=clock_timestamp()
                    WHERE attempt_id=:id
                """, id=original["attempt_id"])
        paused = client.get(path, headers=PROTOCOL).json()
        assert paused["continuation"]["next"] == {"kind": step, "scene_order": prefix + 1}
        assert paused["resume_available"]
        assert library_can_resume()
        assert paused["continuation"]["confirm_cost"] is (step == "actions")
        command = {**headers, "Idempotency-Key": str(uuid4())}
        body = {"accept_duplicate_charge": True} if step == "actions" else {}
        if step == "actions":
            async with sessions() as db:
                content = await stored_content(db, scope.job, prefix + 1)
                assert content is not None
            declined = step_resume(client, course_id, command, paused["revision"])
            assert declined.status_code == 409
            assert declined.json()["code"] == "COURSE_COST_CONFIRMATION_REQUIRED"
        command["X-Course-Revision"] = str(paused["revision"])
        for status in (202, 200):
            resumed = client.post(path + "/resume", headers=command, json=body)
            assert resumed.status_code == status, resumed.text
            assert resumed.json()["course_id"] == course_id
        if step == "actions":
            different = client.post(path + "/resume", headers=command, json={})
            assert different.status_code == 409
            assert different.json()["code"] == "IDEMPOTENCY_CONFLICT"
        stale = client.post(
            path + "/resume", headers={**command, "Idempotency-Key": str(uuid4())}, json=body,
        )
        assert stale.status_code == 409 and stale.json()["code"] == "COURSE_REVISION_CONFLICT"
        assert await drain_classroom(sessions)
        reopened = client.get(path + "/classroom", headers=PROTOCOL).json()
        assert reopened["job"]["status"] == "succeeded"
        assert reopened["job"]["course_id"] == course_id
        assert len(reopened["classroom"]["scenes"]) == total
        assert reopened["classroom"]["scenes"][:prefix] == scenes
        assert replay.visits["outline", 0] == 1
        assert replay.visits[target] == 2
        for order in range(1, total + 1):
            for kind in ("content", "actions"):
                assert replay.visits[kind, order] == (2 if (kind, order) == target else 1)
        if original is not None:
            async with sessions.begin() as db:
                assert await stored_content(db, scope.job, prefix + 1) == content
                held = await one(db, """
                    SELECT r.dispatch_state,r.released_at,g.reserved_tokens
                    FROM om_run_settlements r JOIN om_run_grants g ON g.id=r.grant_id
                    WHERE r.attempt_id=:id
                """, id=original["attempt_id"])
                assert held["dispatch_state"] == "unknown" and held["released_at"] is None
                assert held["reserved_tokens"] > 0
                receipt = TerminalReceipt("provider_terminal", 1, original["reserved_bytes"], 18)
                assert await settle_dispatch(db, original["attempt_id"], receipt)
                assert not await settle_dispatch(db, original["attempt_id"], receipt)
            assert client.get(path + "/classroom", headers=PROTOCOL).json() == reopened

    try:
        dbwork(run)
    finally:
        dbwork(lambda sessions: dispose(sessions, scope))


@pytest.mark.parametrize("accepted_before_expiry", [False, True])
def test_other_course_loss_requires_own_trial_consent(
    runtime, monkeypatch, accepted_before_expiry,  # noqa: F811
):
    fixture, _ = runtime
    replay = OrderedReplay(2)
    monkeypatch.setattr(fixture, "generate_text", replay.generate_text)
    configure(monkeypatch, fixture, window=9000)
    client = TestClient(app, base_url="https://testserver")
    headers = {**account(client), **PROTOCOL}

    async def reply(kind, order, payload):
        if (kind, order) == ("content", 1) and replay.visits[kind, order] == 1:
            raise ProviderError(ProviderErrorCode.TIMEOUT)
        if (kind, order) == ("content", 2) and replay.visits[kind, order] == 1:
            raise ProviderError(
                ProviderErrorCode.INVALID_OUTPUT,
                output_failure_reason=OutputFailureReason.OUTPUT_TOKEN_LIMIT,
                usage=TokenUsage(11, 7),
            )
        return payload

    replay.on_request = reply
    old = submit(client, headers, GOAL).json()
    first = owner_scope(client, old)
    other = submit(client, {**headers, "Idempotency-Key": str(uuid4())}, GOAL).json()
    second = owner_scope(client, other)
    path = f"/api/om-course-jobs/{other['course_id']}"

    async def run(sessions):
        from app.models.course_generation_job import CourseGenerationJob

        async with sessions.begin() as db:
            for scope in (first, second):
                row = await db.get(CourseGenerationJob, scope.job)
                row.progress = {**row.progress, "automatic_retries": False}
        assert await drain_classroom(sessions)
        assert replay.visits["content", 1] == 2
        monkeypatch.setenv("EDUMIND_OM_CLASSROOM_CONTINUATION", "1")
        assert await dispatch_next(sessions, "classroom")
        if accepted_before_expiry:
            initial = client.get(path, headers=PROTOCOL).json()
            assert initial["resume_available"] and not initial["continuation"]["confirm_cost"]
            assert step_resume(
                client, other["course_id"], headers, initial["revision"],
            ).status_code == 202
        async with sessions.begin() as db:
            loss = await one(db, """
                UPDATE om_run_settlements r SET
                  classroom_protect_until=clock_timestamp()-interval '1 second'
                FROM om_run_attempts a WHERE a.id=r.attempt_id AND a.job_id=:job
                  AND r.dispatch_state='unknown' AND r.classroom_protect_until IS NOT NULL
                RETURNING r.attempt_id,r.reserved_tokens
            """, job=first.job)
            assert loss is not None
        if accepted_before_expiry:
            assert await dispatch_next(sessions, "classroom")
            assert replay.visits["content", 2] == 1
        view = client.get(path, headers=PROTOCOL).json()
        assert view["continuation"]["confirm_cost"] and view["resume_available"], view
        command = {
            **headers, "Idempotency-Key": str(uuid4()), "X-Course-Revision": str(view["revision"]),
        }
        refused = client.post(path + "/resume", headers=command, json={})
        assert refused.status_code == 409
        assert refused.json()["code"] == "COURSE_COST_CONFIRMATION_REQUIRED"
        assert not await dispatch_next(sessions, "classroom")
        assert replay.visits["content", 1] == 2
        for status in (202, 200):
            response = client.post(
                path + "/resume", headers=command, json={"accept_duplicate_charge": True},
            )
            assert response.status_code == status, response.text
        assert await drain_classroom(sessions)
        assert replay.visits["content", 1] == replay.visits["content", 2] == 2
        assert client.get(path, headers=PROTOCOL).json()["status"] == "succeeded"
        async with sessions() as db:
            held = await one(db, """
                SELECT r.dispatch_state,r.released_at,g.reserved_tokens
                FROM om_run_settlements r JOIN om_run_grants g ON g.id=r.grant_id
                WHERE r.attempt_id=:attempt
            """, attempt=loss["attempt_id"])
            assert tuple(held.values()) == ("unknown", None, loss["reserved_tokens"])
            assert (await db.get(CourseGenerationJob, first.job)).state == "failed"

    try:
        dbwork(run)
    finally:
        dbwork(lambda sessions: dispose(sessions, first, second))
