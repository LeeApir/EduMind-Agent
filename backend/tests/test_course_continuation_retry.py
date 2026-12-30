"""Use a fixed gateway and PostgreSQL to exercise the ADR0085 retry clock."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from test_course_generation_jobs import account, setup, submit  # noqa: F401
from test_course_output import configure
from test_course_prefetch import GOAL, OrderedReplay
from test_course_runtime import PROTOCOL, owner_scope, runtime  # noqa: F401
from test_free_course_api import dbwork, migrate  # noqa: F401

from app.main import app
from app.models.course_generation_job import CourseGenerationJob as Job
from app.services.course_runtime import dispatch_next
from app.services.course_step_retry import OUTLINE_DEADLINE_KEY, POLICY_KEY
from app.services.course_step_store import one, query
from app.services.deepseek_responses import _check_status
from app.services.provider_gateway import ProviderError, ProviderErrorCode, RejectionEvidence


@pytest.mark.parametrize(("kind", "order", "outcome", "sends"), [
    ("outline", 0, "connect", 2),
    ("actions", 1, "rate", 2),
    ("actions", 2, "exhaust", 6),
    ("actions", 2, "read", 1),
    ("actions", 2, "auth", 1),
    ("actions", 2, "unclassified", 1),
])
def test_fixed_dispatch_retry_policy(runtime, monkeypatch, kind, order, outcome, sends):  # noqa: F811
    adapter, _ = runtime
    replay = OrderedReplay(2)
    monkeypatch.setattr(adapter, "generate_text", replay.generate_text)
    captured = configure(monkeypatch, adapter, window=9000)
    monkeypatch.setattr("app.services.course_step_retry.random.uniform", lambda *_: 0)
    client = TestClient(app, base_url="https://testserver")
    headers = {**account(client), **PROTOCOL}
    posted = submit(client, headers, GOAL)
    assert posted.status_code == 202, posted.text
    scope = owner_scope(client, posted.json())

    async def reply(stage, order_seen, payload):
        if (stage, order_seen) != (kind, order):
            return payload
        first = replay.visits[kind, order] == 1
        if outcome == "connect" and first:
            raise ProviderError(ProviderErrorCode.TIMEOUT, unsent=True)
        if outcome in {"rate", "exhaust"} and (first or outcome == "exhaust"):
            _check_status(
                httpx.Response(429, headers={"Retry-After": "6"}), RejectionEvidence.RATE_LIMIT,
            )
        if outcome == "read":
            raise ProviderError(ProviderErrorCode.TIMEOUT)
        if outcome == "auth":
            _check_status(httpx.Response(401))
        if outcome == "unclassified":
            _check_status(httpx.Response(429))
        return payload

    replay.on_request = reply

    async def scenario(sessions):
        async with sessions.begin() as db:
            row = await db.get(Job, scope.job)
            row.progress = {**row.progress, POLICY_KEY: 1}
        waits = []
        for _ in range(25):
            if not await dispatch_next(sessions, "classroom"):
                async with sessions.begin() as db:
                    due = await one(db, """
                        SELECT s.id, extract(epoch FROM (s.next_at - a.finished_at)) AS delay
                        FROM om_run_steps s JOIN om_run_attempts a ON a.step_id = s.id
                        WHERE s.job_id=:job AND s.state='retry_wait'
                        ORDER BY a.attempt_no DESC LIMIT 1
                    """, job=scope.job)
                    if due is None:
                        break
                    waits.append(round(float(due["delay"])))
                    # Move only the persisted next execution time. The next dispatcher
                    # reconstructs its state from PostgreSQL as after a restart.
                    await query(db, """
                        UPDATE om_run_steps SET next_at=clock_timestamp()-interval '1 second'
                        WHERE id=:id
                    """, id=due["id"])
        assert replay.visits[kind, order] == sends
        if outcome == "connect":
            assert waits == [1]
        elif outcome == "rate":
            assert waits == [6]
        elif outcome == "exhaust":
            assert waits == [6, 6, 6, 8, 16]
        else:
            assert not waits
        for request, _ in captured:
            if request.output_plan.step == "actions":
                assert 0 < request.step_timeout <= 60
            if request.output_plan.step == "content":
                assert 0 < request.step_timeout <= 300
        async with sessions() as db:
            row = await db.get(Job, scope.job)
            grant = await one(db, """
                SELECT g.used_calls,g.reserved_calls,g.reserved_tokens FROM om_run_grants g
                JOIN om_runtime_jobs j ON j.grant_id=g.id WHERE j.job_id=:job
            """, job=scope.job)
            if outcome in {"connect", "rate"}:
                assert row.state == "succeeded"
                assert grant["used_calls"] == sum(replay.visits.values()) - 1
            elif outcome == "exhaust":
                assert row.failure_code == "PROVIDER_RATE_LIMITED"
                assert grant["used_calls"] == sum(replay.visits.values()) - sends
            else:
                assert row.failure_code == {
                    "read": "UNKNOWN_RESULT",
                    "auth": "PROVIDER_AUTH_FAILED",
                    "unclassified": "PROVIDER_429_UNCLASSIFIED",
                }[outcome]
                assert grant["reserved_tokens"] > 0
                assert grant["reserved_calls"] == int(outcome == "read")

    try:
        dbwork(scenario)
    finally:
        async def cleanup(sessions):
            async with sessions.begin() as db:
                from app.services.course_step_settlement import TerminalReceipt, settle_dispatch

                stuck = await one(db, """
                    SELECT s.attempt_id,s.reserved_bytes FROM om_run_settlements s
                    JOIN om_run_attempts a ON a.id=s.attempt_id
                    WHERE a.job_id=:job AND s.dispatch_state='unknown'
                """, job=scope.job)
                if stuck:
                    await settle_dispatch(
                        db, stuck["attempt_id"],
                        TerminalReceipt("provider_terminal", 1, stuck["reserved_bytes"], 18),
                    )
                await query(db, "DELETE FROM users WHERE id=:owner", owner=scope.owner)
                await query(db, "UPDATE om_run_pools SET paused=false WHERE scope='provider'")

        dbwork(cleanup)


@pytest.mark.parametrize("timed_out", [False, True])
def test_outline_clock_starts_with_capacity_and_survives_restarts(
    runtime, monkeypatch, timed_out,  # noqa: F811
):
    adapter, _ = runtime
    replay = OrderedReplay(1)
    monkeypatch.setattr(adapter, "generate_text", replay.generate_text)
    configure(monkeypatch, adapter, window=9000)
    client = TestClient(app, base_url="https://testserver")
    headers = {**account(client), **PROTOCOL}
    created = submit(client, headers, GOAL).json()
    scope = owner_scope(client, created)
    course = created["course_id"]
    path = f"/api/om-course-jobs/{course}"
    replay.on_request = refused

    def check_projection(available):
        view = client.get(path, headers=PROTOCOL).json()
        assert view["resume_available"] is available
        assert view["continuation"]["reason"] == (None if available else "capacity_busy")
        assert client.get(path + "/classroom", headers=PROTOCOL).json()["job"] == view
        card = client.get(f"/api/course-library/courses/{course}").json()
        assert ("resume_generation" in card["actions"]) is available
        return view["revision"]

    async def scenario(sessions):
        async with sessions.begin() as db:
            row = await db.get(Job, scope.job)
            row.progress = {**row.progress, POLICY_KEY: 1}
            await query(db, "UPDATE om_run_pools SET capacity=1 WHERE scope='provider'")
            pool = await one(db, "SELECT provider_pool FROM om_runtime_control")
            assert pool is not None
            from app.services.course_runtime import read_dispatch_scope
            from app.services.course_step_settlement import Reservation, reserve_dispatch

            auth = await read_dispatch_scope(db, scope)
            assert auth is not None
            blocker = Reservation(uuid4(), auth.grant, auth.pools, 1, 1)
            await reserve_dispatch(db, blocker)
        assert await dispatch_next(sessions, "classroom")
        async with sessions.begin() as db:
            row = await db.get(Job, scope.job)
            assert row.state == "queued" and OUTLINE_DEADLINE_KEY not in row.progress
            if timed_out:
                row.progress = {
                    **row.progress,
                    "continuation_capacity_since": (
                        datetime.now(timezone.utc) - timedelta(seconds=901)
                    ).isoformat(),
                }
        if timed_out:
            assert await dispatch_next(sessions, "classroom")
            revision = check_projection(False)
            command = {
                **headers, "Idempotency-Key": str(uuid4()), "X-Course-Revision": str(revision),
            }
            assert client.post(path + "/resume", headers=command).status_code == 409
            assert not replay.visits
        async with sessions.begin() as db:
            from app.services.course_step_settlement import TerminalReceipt, settle_dispatch

            await settle_dispatch(
                db, blocker.attempt, TerminalReceipt("cancelled_reservation", 0, 0, 0),
            )
        if timed_out:
            assert check_projection(True) == check_projection(True) == revision
            assert client.post(path + "/resume", headers=command).status_code == 202
            replay.on_request = None
            from test_course_runtime import drain_classroom

            assert await drain_classroom(sessions)
            result = client.get(path, headers=PROTOCOL).json()
            assert result["course_id"] == course and result["status"] == "succeeded"
            assert replay.visits["outline", 0] == 1
            return
        assert await dispatch_next(sessions, "classroom")
        async with sessions.begin() as db:
            row = await db.get(Job, scope.job)
            end = datetime.fromisoformat(row.progress[OUTLINE_DEADLINE_KEY])
            now = datetime.now(timezone.utc)
            assert 290 < (end - now).total_seconds() <= 300
            cutoff = (now - timedelta(seconds=1)).isoformat()
            row.progress = {**row.progress, OUTLINE_DEADLINE_KEY: cutoff}
            await query(db, """
                UPDATE om_run_steps SET next_at=clock_timestamp()-interval '1 second'
                WHERE job_id=:job AND kind='outline'
            """, job=scope.job)
        assert await dispatch_next(sessions, "classroom")
        assert not await dispatch_next(sessions, "classroom")
        assert replay.visits["outline", 0] == 1
        async with sessions.begin() as db:
            row = await db.get(Job, scope.job)
            assert row.failure_code == "GENERATION_TIMEOUT"

    try:
        dbwork(scenario)
    finally:
        from test_course_continuation_capacity import dispose

        dbwork(lambda sessions: dispose(sessions, scope))


async def refused(stage, order, payload):
    _check_status(httpx.Response(429), RejectionEvidence.RATE_LIMIT)
