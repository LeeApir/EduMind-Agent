"""Reconcile classroom scheduling using a fixed gateway and the dedicated test DB."""

import asyncio
from uuid import uuid4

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
from app.services.course_step_retry import POLICY_KEY, RISK_AUTHORIZED_KEY
from app.services.course_step_settlement import TerminalReceipt, settle_dispatch
from app.services.course_step_store import one, query
from app.services.provider_gateway import ProviderError, ProviderErrorCode


def new_course(client, headers):
    response = submit(client, {**headers, "Idempotency-Key": str(uuid4())}, GOAL)
    assert response.status_code == 202, response.text
    return owner_scope(client, response.json())


async def enroll(sessions, *scopes):
    async with sessions.begin() as db:
        for scope in scopes:
            row = await db.get(Job, scope.job)
            row.progress = {**row.progress, POLICY_KEY: 1, RISK_AUTHORIZED_KEY: True}


async def dispose(sessions, *scopes):
    async with sessions.begin() as db:
        for owner in {scope.owner for scope in scopes}:
            stuck = await query(db, """
                SELECT s.attempt_id,s.reserved_bytes FROM om_run_settlements s
                JOIN om_run_attempts a ON a.id=s.attempt_id
                WHERE a.owner_id=:owner AND s.dispatch_state='unknown'
            """, owner=owner)
            for attempt, size in stuck:
                receipt = TerminalReceipt("provider_terminal", 1, size, 18)
                await settle_dispatch(db, attempt, receipt)
            await query(db, "DELETE FROM users WHERE id=:owner", owner=owner)
        await query(db, """
            UPDATE om_run_pools SET capacity=2, classroom_probe=NULL,
                classroom_probe_confirmed_at=NULL, classroom_probe_cooling_until=NULL
            WHERE scope='provider'
        """)


def test_double_unknown_recycles_slots_and_keeps_independent_billing(runtime, monkeypatch):  # noqa: F811
    adapter, _ = runtime
    replay = OrderedReplay(1)
    monkeypatch.setattr(adapter, "generate_text", replay.generate_text)
    configure(monkeypatch, adapter, window=9000)
    client = TestClient(app, base_url="https://testserver")
    headers = {**account(client), **PROTOCOL}
    stalled_a, stalled_b = (new_course(client, headers) for _ in range(2))

    async def reply(kind, order, payload):
        if kind == "content" and replay.visits[kind, order] <= 2:
            raise ProviderError(ProviderErrorCode.TIMEOUT)
        return payload

    replay.on_request = reply

    async def scenario(sessions):
        await enroll(sessions, stalled_a, stalled_b)
        for _ in range(4):
            assert await dispatch_next(sessions, "classroom")
        fresh = new_course(client, headers)
        try:
            await enroll(sessions, fresh)
            assert await dispatch_next(sessions, "classroom")
            assert replay.visits["outline", 0] == 2
            async with sessions.begin() as db:
                unresolved = (await query(db, """
                    SELECT r.attempt_id,r.reserved_bytes,
                        extract(epoch FROM r.classroom_protect_until-a.finished_at)
                    FROM om_run_settlements r JOIN om_run_attempts a ON a.id=r.attempt_id
                    WHERE a.owner_id=:owner AND r.dispatch_state='unknown'
                      AND a.state='failed' AND r.released_at IS NULL
                """, owner=stalled_a.owner)).all()
                assert len(unresolved) == 2
                assert all(seconds == 300 for _, _, seconds in unresolved)
                live = await one(db, """
                    SELECT count(*) AS live FROM om_run_branches WHERE owner_id=:owner
                      AND branch='classroom' AND state='running'
                """, owner=stalled_a.owner)
                assert live["live"] == 0
                for attempt, _, _ in unresolved:
                    await query(db, """
                        UPDATE om_run_settlements SET classroom_protect_until=
                            clock_timestamp()-interval '1 second' WHERE attempt_id=:id
                    """, id=attempt)
            trial_started, trial_release = asyncio.Event(), asyncio.Event()

            async def hold_trial(kind, order, payload):
                if kind == "outline":
                    trial_started.set()
                    await trial_release.wait()
                return await reply(kind, order, payload)

            replay.on_request = hold_trial
            trial = asyncio.create_task(dispatch_next(sessions, "classroom"))
            try:
                await asyncio.wait_for(trial_started.wait(), 10)
                async with sessions.begin() as db:
                    for scope in (stalled_a, stalled_b):
                        await query(db, """
                            UPDATE om_run_steps SET next_at=clock_timestamp()-interval '1 second'
                            WHERE job_id=:job AND state='retry_wait'
                        """, job=scope.job)
                assert await dispatch_next(sessions, "classroom")
                assert replay.visits["outline", 0] == 3 and replay.visits["content", 1] == 2
            finally:
                trial_release.set()
                assert await trial
            for _ in range(15):
                if not await dispatch_next(sessions, "classroom"):
                    break
            assert replay.visits["content", 1] == 5
            async with sessions.begin() as db:
                for scope in (stalled_a, stalled_b, fresh):
                    row = await db.get(Job, scope.job)
                    assert row.state == "succeeded" and row.published_course_id == row.course_id
                entry = await one(db, """
                    SELECT r.dispatch_state,r.released_at,g.reserved_tokens
                    FROM om_run_settlements r JOIN om_run_grants g ON g.id=r.grant_id
                    WHERE r.attempt_id=:id
                """, id=unresolved[0][0])
                assert entry["dispatch_state"] == "unknown" and entry["released_at"] is None
                assert entry["reserved_tokens"] > 0
                for attempt, size, _ in unresolved:
                    receipt = TerminalReceipt("provider_terminal", 1, size, 18)
                    assert await settle_dispatch(db, attempt, receipt)
                    assert not await settle_dispatch(db, attempt, receipt)
        finally:
            await dispose(sessions, fresh)

    try:
        dbwork(scenario)
    finally:
        dbwork(lambda sessions: dispose(sessions, stalled_a, stalled_b))


@pytest.mark.parametrize("provider_capacity", [2, 4])
def test_worker_claims_share_owner_and_provider_limits(
    runtime, monkeypatch, provider_capacity,  # noqa: F811
):
    adapter, _ = runtime
    replay = OrderedReplay(1)
    monkeypatch.setattr(adapter, "generate_text", replay.generate_text)
    configure(monkeypatch, adapter, window=9000)
    first = TestClient(app, base_url="https://testserver")
    first_headers = {**account(first), **PROTOCOL}
    second = TestClient(app, base_url="https://testserver")
    second_headers = {**account(second), **PROTOCOL}
    same = [new_course(first, first_headers) for _ in range(3)]
    other = new_course(second, second_headers)

    async def scenario(sessions):
        await enroll(sessions, *same, other)
        async with sessions.begin() as db:
            await query(db, "UPDATE om_run_pools SET capacity=:limit WHERE scope='provider'",
                        limit=provider_capacity)
        release, received = asyncio.Event(), asyncio.Queue()

        async def reply(kind, order, payload):
            await received.put(kind)
            await release.wait()
            return payload

        replay.on_request = reply
        workers = [
            asyncio.create_task(dispatch_next(sessions, "classroom")) for _ in range(4)
        ]
        try:
            expected = min(3, provider_capacity)
            for _ in range(expected):
                assert await asyncio.wait_for(received.get(), 10) == "outline"
            async with sessions() as db:
                counts = await query(db, """
                    SELECT owner_id,count(*) FROM om_run_branches
                    WHERE branch='classroom' AND state='running' GROUP BY owner_id
                """)
                owners = dict(counts.all())
                assert sum(owners.values()) == expected and max(owners.values()) <= 2
                if provider_capacity == 4:
                    assert owners == {same[0].owner: 2, other.owner: 1}
                active = await one(db, """
                    SELECT count(*) AS total FROM om_run_slots s
                    JOIN om_run_pools p ON p.id=s.pool_id
                    JOIN om_run_settlements r ON r.attempt_id=s.attempt_id
                    WHERE p.scope='provider' AND r.dispatch_state='dispatching'
                """)
                assert active["total"] == expected
                print(f"Active peak {expected} at provider capacity {provider_capacity}")
            await dispatch_next(sessions, "classroom")
            assert received.empty()
        finally:
            release.set()
            await asyncio.gather(*workers)
        assert await dispatch_next(sessions, "classroom")

    try:
        dbwork(scenario)
    finally:
        dbwork(lambda sessions: dispose(sessions, *same, other))
