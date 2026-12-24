"""Kill managed worker processes at durable step boundaries."""

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from sqlalchemy import text
from test_course_prefetch import GOAL, OrderedReplay
from test_course_runtime import (
    PROTOCOL,
    TestClient,
    app,
    dbwork,
    guest,
    migrate,  # noqa: F401
    owner_scope,
    runtime,  # noqa: F401
    setup,  # noqa: F401
    submit,
)

from app.core import provider_factory
from app.services.course_runtime import dispatch_next
from app.services.course_step_store import StepConflict, StepLease, lock_lease
from app.services.course_step_worker import LimitedStepWorker
from app.services.provider_gateway import ProviderGateway


def dead_worker(boundary, branch, marker):
    replay = OrderedReplay(1)
    provider_factory.build_default_provider_gateway = lambda: ProviderGateway(replay)

    async def hold():
        marker.touch()
        await asyncio.Future()

    def trap(method, kind, after):
        original = getattr(LimitedStepWorker, method)

        async def wrapped(self, lease, *args):
            work = args[1] if method == "_dispatch_intent" else args[0]
            if work.kind == kind and not after:
                await hold()
            result = await original(self, lease, *args)
            if work.kind == kind and after:
                await hold()
            return result

        setattr(LimitedStepWorker, method, wrapped)

    if boundary == "reserved":
        trap("_dispatch_intent", "outline", False)
    elif boundary in {"dispatching", "handout_dispatching"}:

        async def reply(stage, order, payload):
            await hold()
            return payload

        if branch == "handout":
            original = replay.generate_text

            async def handout(request):
                await hold()
                return await original(request)

            replay.generate_text = handout
        else:
            replay.on_request = reply
    elif boundary == "returned":
        trap("_record_candidate", "outline", False)
    elif boundary == "candidate":
        trap("_record_candidate", "outline", True)
    elif boundary == "accepted":
        trap("_commit_once", "content", True)
    elif boundary == "before_write":
        trap("_commit_once", "assemble", False)
    elif boundary == "after_write":
        trap("_commit_once", "assemble", True)
    else:
        trap("_commit_once", "handout", False)

    async def run(sessions):
        for _ in range(8):
            assert await dispatch_next(sessions, branch)

    dbwork(run)


@pytest.mark.parametrize(
    "boundary",
    [
        "reserved",
        "dispatching",
        "returned",
        "candidate",
        "accepted",
        "before_write",
        "after_write",
        "handout_candidate",
        "handout_dispatching",
    ],
)
def test_process_death_recovery(runtime, monkeypatch, tmp_path, boundary):  # noqa: F811
    adapter, _ = runtime
    replay = OrderedReplay(1)
    monkeypatch.setattr(adapter, "generate_text", replay.generate_text)
    monkeypatch.setenv("EDUMIND_OM_SCHEDULER", "step")
    client = TestClient(app, base_url="https://testserver")
    value = submit(client, {**guest(client), **PROTOCOL}, GOAL).json()
    scope = owner_scope(client, value)
    branch = "handout" if boundary.startswith("handout") else "classroom"

    async def prepare(sessions):
        if branch == "handout":
            for _ in range(4):
                assert await dispatch_next(sessions, "classroom")

    marker = tmp_path / "boundary"
    output = tmp_path / "worker.log"

    async def takeover(sessions):
        calls_before = sum(replay.visits.values())
        async with sessions.begin() as db:
            epoch, holder = (
                await db.execute(
                    text("""
                UPDATE om_run_branches SET lease_until=clock_timestamp()-interval '1 second'
                WHERE job_id=:job AND branch=:branch AND state='running'
                RETURNING epoch,holder
            """),
                    {**scope.params(), "branch": branch},
                )
            ).one()
        lease = StepLease(scope, branch, epoch, holder)
        results = await asyncio.gather(*(dispatch_next(sessions, branch) for _ in range(4)))
        assert any(results)
        async with sessions.begin() as db:
            with pytest.raises(StepConflict, match="stale execution"):
                await lock_lease(db, lease)

        for _ in range(8):
            if not await dispatch_next(sessions, branch):
                break
        async with sessions() as db:
            state, takeovers, reason = (
                await db.execute(
                    text("""
                SELECT state,takeovers,pause_reason FROM om_run_branches
                WHERE job_id=:job AND branch=:branch
            """),
                    {**scope.params(), "branch": branch},
                )
            ).one()
            slots = await db.scalar(
                text("""
                SELECT count(*) FROM om_run_slots sl JOIN om_run_attempts a ON a.id=sl.attempt_id
                WHERE a.job_id=:job
            """),
                scope.params(),
            )
            model_calls = await db.scalar(
                text("""
                SELECT used_calls FROM om_run_grants JOIN om_runtime_jobs
                ON om_run_grants.id=om_runtime_jobs.grant_id WHERE job_id=:job
            """),
                scope.params(),
            )
        if boundary.endswith("dispatching"):
            assert (state, reason, slots) == ("unknown", "UNKNOWN_RESULT", 4)
            assert model_calls == (3 if branch == "handout" else 0)
            assert sum(replay.visits.values()) == calls_before and not replay.handout_calls
        elif boundary == "returned":
            assert (state, reason, slots, model_calls) == ("paused", "RESULT_MISSING", 0, 1)
            assert not replay.visits
        else:
            assert (state, takeovers, reason, slots) == ("succeeded", 0, None, 0)
            assert model_calls == (4 if branch == "handout" else 3)
            assert (
                sum(replay.visits.values()) - calls_before
                == {
                    "reserved": 3,
                    "candidate": 2,
                    "accepted": 1,
                    "before_write": 0,
                    "after_write": 0,
                    "handout_candidate": 0,
                }[boundary]
            )
            assert not replay.handout_calls

    async def cleanup(sessions):
        from app.services.course_step_settlement import TerminalReceipt, settle_dispatch

        async with sessions.begin() as db:
            unknown = (
                await db.execute(
                    text("""
                SELECT r.attempt_id,r.reserved_bytes FROM om_run_settlements r
                JOIN om_run_attempts a ON a.id=r.attempt_id
                WHERE a.job_id=:job AND r.dispatch_state='unknown'
            """),
                    scope.params(),
                )
            ).all()
            for attempt, size in unknown:
                await settle_dispatch(
                    db, attempt, TerminalReceipt("provider_terminal", 1, size, 18)
                )
            await db.execute(text("DELETE FROM users WHERE id=:owner"), scope.params())

    try:
        dbwork(prepare)
        with output.open("w") as log:
            env = {
                **os.environ,
                "PYTHONPATH": os.pathsep.join([str(Path.cwd()), os.environ.get("PYTHONPATH", "")]),
            }
            child = subprocess.Popen(
                [sys.executable, __file__, boundary, branch, str(marker)],
                env=env,
                stdout=log,
                stderr=log,
            )
            try:
                deadline = time.monotonic() + 20
                while not marker.exists() and child.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.02)
                assert marker.exists(), output.read_text()
            finally:
                if child.poll() is None:
                    child.kill()
                child.wait(timeout=5)
        dbwork(takeover)
    finally:
        dbwork(cleanup)


@pytest.mark.parametrize("mode", ["cap", "revoked", "stopped"])
def test_takeover_limit_and_ineligible_branches(runtime, monkeypatch, mode):  # noqa: F811
    from app.services.course_runtime import read_dispatch_scope

    adapter, _ = runtime
    monkeypatch.setenv("EDUMIND_OM_SCHEDULER", "step")
    client = TestClient(app, base_url="https://testserver")
    value = submit(client, {**guest(client), **PROTOCOL}, GOAL).json()
    scope = owner_scope(client, value)

    async def exercise(sessions):
        try:
            async with sessions() as db:
                authorization = await read_dispatch_scope(db, scope)
            assert authorization is not None
            runner = LimitedStepWorker(sessions, authorization, adapter.generate_text, managed=True)
            for count in range(3 if mode == "cap" else 1):
                async with sessions.begin() as db:
                    if mode == "stopped":
                        await db.execute(
                            text("""
                            UPDATE om_run_branches SET state='stopped'
                            WHERE job_id=:job AND branch='classroom'
                        """),
                            scope.params(),
                        )
                    else:
                        assert await runner.claim(db, "classroom")
                        await db.execute(
                            text("""
                            UPDATE om_run_branches
                            SET lease_until=clock_timestamp()-interval '1 second'
                            WHERE job_id=:job AND branch='classroom'
                        """),
                            scope.params(),
                        )
                    if mode == "revoked":
                        await db.execute(
                            text("UPDATE om_run_grants SET revoked=true WHERE id=:id"),
                            {"id": authorization.grant},
                        )
                assert await dispatch_next(sessions, "classroom") == (mode != "stopped")
                async with sessions() as db:
                    current = (
                        await db.execute(
                            text("""
                        SELECT state,takeovers,pause_reason FROM om_run_branches
                        WHERE job_id=:job AND branch='classroom'
                    """),
                            scope.params(),
                        )
                    ).one()
                if mode == "cap":
                    assert current == (
                        ("queued", count + 1, None)
                        if count < 2
                        else ("paused", 2, "TAKEOVER_LIMIT")
                    )
                elif mode == "revoked":
                    assert current == ("paused", 0, "TRIAL_AUTHORIZATION_UNAVAILABLE")
                else:
                    assert current == ("stopped", 0, None)
            assert not await dispatch_next(sessions, "classroom")
            assert not adapter.calls
        finally:
            async with sessions.begin() as db:
                await db.execute(text("DELETE FROM users WHERE id=:owner"), scope.params())

    dbwork(exercise)


if __name__ == "__main__":
    dead_worker(sys.argv[1], sys.argv[2], Path(sys.argv[3]))
