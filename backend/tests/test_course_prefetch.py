"""Exercise controlled classroom lookahead through the real Node protocol."""

import asyncio
import json
import re
from collections import Counter
from html import unescape
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text
from test_course_generation_jobs import ReplayAdapter, step_resume, temporary_refusal
from test_course_output import configure
from test_course_runtime import (
    PROTOCOL,
    URL,
    TestClient,
    account,
    app,
    dbwork,
    migrate,  # noqa: F401
    owner_scope,
    runtime,  # noqa: F401
    setup,  # noqa: F401
    submit,
)

from app.course_diagnostics import history
from app.models.course_generation_job import CourseGenerationJob as Job
from app.services.course_runtime import dispatch_next
from app.services.deepseek_responses import _check_status
from app.services.provider_gateway import (
    OutputFailureReason,
    ProviderError,
    ProviderErrorCode,
    TextResult,
    TokenUsage,
)

GOAL = "用十个有编号的场景学习任务排队与恢复顺序。"


class OrderedReplay(ReplayAdapter):
    def __init__(self, count=10, *, simulation=False):
        super().__init__()
        self.count = count
        self.simulation = simulation
        self.visits = Counter()
        self.content_inputs = {}
        self.action_inputs = {}
        self.on_request = None

    async def generate_text(self, request):
        system, user = (message.content for message in request.messages)
        if "edumind.course-handout.v1" in system:
            return await super().generate_text(request)
        if system.startswith("# Scene Outline Generator"):
            stage, order = "outline", 0
            payload = {
                "courseTitle": "队列与恢复",
                "languageDirective": "中文",
                "outlines": [{
                    "id": f"order-{index}", "type": "slide", "title": f"队列步骤 {index:02}",
                    "description": "依次处理等待中的任务。", "keyPoints": ["每个任务执行一次"],
                    **({
                        "type": "interactive", "widgetType": "simulation",
                        "widgetOutline": {"concept": "比较等待次序"},
                    } if self.simulation and index == self.count else {}),
                } for index in range(1, self.count + 1)],
            }
        elif system.startswith("# Slide Content Generator"):
            stage = "content"
            order = int(re.search(r"\*\*Title\*\*: 队列步骤 (\d+)", user)[1])
            payload = {"elements": [{
                "id": f"content-{order}",
                "type": "text", "left": 60, "top": 70, "width": 720, "height": 80,
                "content": f"<p>任务进度 {order:02}</p>", "defaultFontName": "Arial",
                "defaultColor": "#243853",
            }]}
        elif system.startswith("# Simulation Widget Content Generator"):
            stage, order = "content", self.count
            payload = '<main><button id="step" onclick="this.textContent=2">1</button></main>'
        else:
            assert system.startswith(("# Slide Action Generator", "# Interactive Scene Action"))
            stage = "actions"
            order = int(re.search(r"^Title: 队列步骤 (\d+)", user, re.M)[1])
            self.action_inputs[order] = user
            payload = [{"type": "text", "content": f"已讲解任务编号 {order:02}。"}]
        if stage == "content":
            self.content_inputs.setdefault(order, []).append(user)
        self.visits[stage, order] += 1
        if self.on_request is not None:
            payload = await self.on_request(stage, order, payload)
        body = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        return TextResult(body, "fixed", TokenUsage(11, 7))


async def stored_content(db, job, order):
    return (await db.execute(text("""
        SELECT a.digest, a.body FROM om_run_steps s
        JOIN om_run_artifacts a ON a.id=s.accepted_artifact
        WHERE s.job_id=:job AND s.kind='content' AND s.scene_order=:scene AND s.state='accepted'
    """), {"job": job, "scene": order})).one_or_none()


@pytest.mark.parametrize("mode", ["serial", "parallel", "global", "late", "unknown", "429"])
def test_bounded_lookahead_reuses_only_admitted_content(runtime, monkeypatch, mode):  # noqa: F811
    adapter, _ = runtime
    replay = OrderedReplay()
    monkeypatch.setattr(adapter, "generate_text", replay.generate_text)
    configure(monkeypatch, adapter, window=9000)
    monkeypatch.setenv("EDUMIND_OM_CONTENT_PREFETCH", "0")
    client = TestClient(app, base_url="https://testserver")
    headers = {**account(client), **PROTOCOL}
    value = submit(client, headers, GOAL).json()
    scope = owner_scope(client, value)
    course = value["course_id"]
    path = f"{URL}/{course}/classroom"
    front_release = asyncio.Event()
    ahead_seen = asyncio.Event()
    front_failed = mode in {"serial", "parallel"}
    before = {}

    async def respond(stage, order, payload):
        if stage == "content" and order == 9:
            if mode == "global":
                _check_status(httpx.Response(401))
            if mode in {"parallel", "late", "unknown", "429"}:
                await front_release.wait()
            if front_failed:
                return {}
        if stage == "content" and order == 10:
            ahead_seen.set()
            if mode == "late":
                return {}
            if mode == "unknown":
                raise ConnectionError()
            if mode == "429":
                _check_status(httpx.Response(429))
        return payload

    replay.on_request = respond

    async def to_boundary(sessions):
        async with sessions.begin() as db:
            job = await db.get(Job, scope.job)
            job.progress = {**job.progress, "automatic_retries": False}

        task = None
        for _ in range(26):
            async with sessions() as db:
                job = await db.get(Job, scope.job)
                if job.prefix_count == 8:
                    break
            assert await dispatch_next(sessions)
        else:
            pytest.fail("fixture did not publish eight scenes")
        before["scenes"] = client.get(path, headers=PROTOCOL).json()["classroom"]["scenes"]

        if mode != "serial":
            monkeypatch.setenv("EDUMIND_OM_CONTENT_PREFETCH", "1")
        if mode in {"parallel", "late", "unknown", "429"}:
            task = asyncio.create_task(dispatch_next(sessions))
            try:
                await asyncio.wait_for(ahead_seen.wait(), 15)
                if mode == "parallel":
                    async with asyncio.timeout(15):
                        while True:
                            async with sessions() as db:
                                ahead = await stored_content(db, scope.job, 10)
                            if ahead:
                                before["ahead"] = ahead
                                break
                            await asyncio.sleep(0.02)
                at_eight = client.get(path, headers=PROTOCOL).json()
                assert at_eight["job"]["progress"]["completed"] == 8
                assert at_eight["classroom"]["scenes"] == before["scenes"]
                assert replay.visits["actions", 10] == 0
            finally:
                front_release.set()
                assert await task
        else:
            assert await dispatch_next(sessions)

        if mode == "late":
            assert await dispatch_next(sessions)
            assert await dispatch_next(sessions)
        stopped = client.get(path, headers=PROTOCOL).json()["job"]
        assert stopped["status"] == "failed", stopped
        assert stopped["progress"]["scene_order"] == (10 if mode == "late" else 9)
        assert replay.visits["actions", 10] == 0

    async def finish(sessions):
        if mode in {"global", "unknown", "429"}:
            assert not await dispatch_next(sessions)
            async with sessions() as db:
                slots = await db.scalar(text("""
                    SELECT count(*) FROM om_run_slots WHERE pool_id IN
                        (SELECT provider_pool FROM om_runtime_control)
                """))
                assert slots == int(mode == "unknown")
                paused = await db.scalar(text("""
                    SELECT paused FROM om_run_pools WHERE id IN
                        (SELECT provider_pool FROM om_runtime_control)
                """))
                assert paused == (mode == "global")
                job = await db.get(Job, scope.job)
                assert job.failure_code == {
                    "global": "PROVIDER_AUTH_FAILED",
                    "429": "PROVIDER_429_UNCLASSIFIED",
                    "unknown": "UNKNOWN_RESULT",
                }[mode]
                settlement = (await db.execute(text("""
                    SELECT r.dispatch_state,r.end_evidence,r.released_at,r.tokens,r.settled_at
                    FROM om_run_settlements r JOIN om_run_attempts a ON a.id=r.attempt_id
                    JOIN om_run_steps s ON s.id=a.step_id
                    WHERE a.job_id=:job AND s.kind='content' AND s.scene_order=:scene
                """), {"job": scope.job, "scene": 9 if mode == "global" else 10})).one()
                if mode == "unknown":
                    assert tuple(settlement) == ("unknown", None, None, None, None)
                else:
                    state, evidence, released, tokens, settled = settlement
                    assert state == "returned" and evidence == "provider_http_refusal"
                    assert released is not None and tokens is None and settled is None
            assert replay.visits["content", 10] == int(mode != "global")
            return
        replay.on_request = None
        state = client.get(path, headers=PROTOCOL).json()["job"]
        command = {**headers, "Idempotency-Key": str(uuid4())}
        assert step_resume(client, course, command, state["revision"]).status_code == 202
        assert step_resume(client, course, command, state["revision"]).status_code == 200
        for _ in range(12):
            if not await dispatch_next(sessions):
                break
        result = client.get(path, headers=PROTOCOL).json()
        assert result["job"]["course_id"] == course and result["job"]["status"] == "succeeded"
        assert result["classroom"]["scenes"][:8] == before["scenes"]
        assert replay.visits["content", 10] == (2 if mode == "late" else 1)
        assert replay.visits["actions", 10] == 1
        for order in (9, 10):
            assert re.search(
                rf'Previous page speech[^\n]+\n\s*"\.\.\.已讲解任务编号 {order - 1:02}。"',
                replay.action_inputs[order],
            )
        async with sessions() as db:
            if mode == "parallel":
                assert await stored_content(db, scope.job, 10) == before["ahead"]
            assert await db.scalar(text("""
                SELECT count(*) FROM om_run_attempts a JOIN om_run_steps s ON s.id=a.step_id
                WHERE a.job_id=:job AND s.kind='content' AND s.scene_order=10
                  AND a.settlement_ref IS NOT NULL AND a.state <> 'committed'
            """), {"job": scope.job}) == int(mode == "late")

    async def cleanup(sessions):
        async with sessions.begin() as db:
            if mode == "unknown":
                from app.services.course_step_settlement import TerminalReceipt, settle_dispatch

                receipt = (await db.execute(text("""
                    SELECT r.attempt_id,r.reserved_bytes
                    FROM om_run_attempts a JOIN om_run_settlements r ON r.attempt_id=a.id
                    WHERE a.job_id=:job AND r.dispatch_state='unknown'
                """), {
                    "job": scope.job
                })).one_or_none()
                if receipt:
                    await settle_dispatch(
                        db, receipt[0], TerminalReceipt("provider_terminal", 1, receipt[1], 18)
                    )
            await db.execute(text("DELETE FROM users WHERE id=:owner"), {"owner": scope.owner})
            await db.execute(text("""
                UPDATE om_run_pools SET paused=false WHERE scope='provider'
            """))

    try:
        dbwork(to_boundary)
        dbwork(finish)
    finally:
        dbwork(cleanup)


def test_first_content_turn_allows_handout_but_no_classroom_lookahead(runtime, monkeypatch):  # noqa: F811
    adapter, _ = runtime
    replay = OrderedReplay(3)
    monkeypatch.setattr(adapter, "generate_text", replay.generate_text)
    configure(monkeypatch, adapter, window=9000)
    monkeypatch.setenv("EDUMIND_OM_CONTENT_PREFETCH", "1")
    client = TestClient(app, base_url="https://testserver")
    value = submit(client, {**account(client), **PROTOCOL}, GOAL).json()
    scope = owner_scope(client, value)
    sent, release = asyncio.Event(), asyncio.Event()

    async def respond(stage, order, payload):
        if stage == "content" and order == 1:
            sent.set()
            await release.wait()
        return payload

    replay.on_request = respond

    async def exercise(sessions):
        assert await dispatch_next(sessions)  # O
        assert not replay.handout_calls
        first = asyncio.create_task(dispatch_next(sessions))
        try:
            await asyncio.wait_for(sent.wait(), 15)
            assert await dispatch_next(sessions)  # H
            assert not await dispatch_next(sessions)
            assert replay.visits == {("outline", 0): 1, ("content", 1): 1}
            assert len(replay.handout_calls) == 1
        finally:
            release.set()
            assert await first
        try:
            assert await dispatch_next(sessions)  # A1 and W1
            async with sessions() as db:
                job = await db.get(Job, scope.job)
                assert job.prefix_count == 1
                assert not (await stored_content(db, scope.job, 2))
        finally:
            async with sessions.begin() as db:
                await db.execute(text("DELETE FROM users WHERE id=:owner"), {"owner": scope.owner})

    dbwork(exercise)


@pytest.mark.parametrize("missing_at", [1, 2])
def test_missing_write_checkpoint_stops_actions_or_publication(runtime, monkeypatch, missing_at):  # noqa: F811
    adapter, _ = runtime
    replay = OrderedReplay(2)
    monkeypatch.setattr(adapter, "generate_text", replay.generate_text)
    configure(monkeypatch, adapter, window=9000)
    client = TestClient(app, base_url="https://testserver")
    headers = {**account(client), **PROTOCOL}
    value = submit(client, headers, GOAL).json()
    scope = owner_scope(client, value)
    path = f"{URL}/{value['course_id']}/classroom"

    async def exercise(sessions):
        try:
            for _ in range(8):
                async with sessions() as db:
                    job = await db.get(Job, scope.job)
                    if job.prefix_count == missing_at:
                        break
                assert await dispatch_next(sessions)
            else:
                pytest.fail("expected a saved prefix before the consistency check")
            async with sessions.begin() as db:
                # The durable prefix and the accepted W record must agree.
                await db.execute(text("""
                    UPDATE om_run_steps SET state='invalidated'
                    WHERE job_id=:id AND kind='assemble' AND scene_order=:order
                """), {"id": scope.job, "order": missing_at})
            if missing_at == 1:
                assert await dispatch_next(sessions, "classroom")  # C2 can still be stored
            assert await dispatch_next(sessions, "classroom")
            result = client.get(path, headers=PROTOCOL).json()
            assert result["job"]["status"] == "failed"
            assert result["job"]["error_code"] == "CHECKPOINT_INVALID"
            assert result["job"]["progress"]["completed"] == missing_at
            assert replay.visits["actions", 2] == missing_at - 1
            async with sessions() as db:
                job = await db.get(Job, scope.job)
                assert job.published_course_id is None
        finally:
            async with sessions.begin() as db:
                await db.execute(text("DELETE FROM users WHERE id=:owner"), {"owner": scope.owner})

    dbwork(exercise)


@pytest.mark.parametrize("prefetch", [False, True])
@pytest.mark.parametrize("delays", [(1,), (400,), (0, 0, 2)])
def test_content_rate_limit_preserves_deadline_and_attempts(
    runtime, monkeypatch, prefetch, delays  # noqa: F811
):
    adapter, _ = runtime
    replay = OrderedReplay(3)
    monkeypatch.setattr(adapter, "generate_text", replay.generate_text)
    configure(monkeypatch, adapter, window=9000)
    monkeypatch.setenv("EDUMIND_OM_CONTENT_PREFETCH", str(int(prefetch)))
    monkeypatch.setattr("app.services.course_step_retry.random.uniform", lambda *_: 0)
    client = TestClient(app, base_url="https://testserver")
    headers = {**account(client), **PROTOCOL}
    made = submit(client, headers, GOAL).json()
    scope = owner_scope(client, made)
    course = made["course_id"]
    seen = asyncio.Event()

    async def respond(stage, order, payload):
        if (stage, order) == ("content", 2) and prefetch:
            await asyncio.wait_for(seen.wait(), 10)
        if (stage, order) == ("content", 3):
            seen.set()
            visit = replay.visits[stage, order]
            if visit <= len(delays):
                raise temporary_refusal(delays[visit - 1])
        return payload

    replay.on_request = respond

    def read():
        return client.get(f"{URL}/{course}/classroom", headers=PROTOCOL).json()["job"]

    async def exercise(sessions):
        captured = False
        first_due = None
        async with asyncio.timeout(30):
            while read()["status"] not in {"failed", "succeeded"}:
                if not await dispatch_next(sessions):
                    await asyncio.sleep(0.05)
                if prefetch and seen.is_set() and not captured:
                    captured = True
                    async with sessions() as db:
                        row = await db.get(Job, scope.job)
                        assert row.prefix_count == 1
                        assert row.progress["prefetch_failure"]["order"] == 3
                        first_due = await db.scalar(text("""
                            SELECT next_at FROM om_run_steps WHERE job_id=:job
                            AND kind='content' AND scene_order=3 AND state='paused'
                        """), scope.params())
        status = read()
        async with sessions() as db:
            retries, due = (await db.execute(text("""
                SELECT sum(retry_count),max(next_at) FROM om_run_steps
                WHERE job_id=:job AND kind='content' AND scene_order=3
            """), scope.params())).one()
            assert retries == (0 if delays == (400,) else min(2, len(delays)))
            if prefetch and len(delays) == 1:
                assert due == first_due and due is not None
        if delays != (1,):
            assert status["progress"]["completed"] == 2
            assert status["resume_blocker"] == "RETRY_AFTER" and not status["resume_available"]
            assert status["error_code"] == "PROVIDER_RATE_LIMITED"
            for _ in range(2):
                cmd = {**headers, "Idempotency-Key": str(uuid4())}
                assert step_resume(client, course, cmd, status["revision"]).status_code == 409
            assert not await dispatch_next(sessions, "classroom")
            assert replay.visits["content", 3] == len(delays)
            if delays == (400,):
                async with sessions.begin() as db:
                    row = await db.get(Job, scope.job)
                    assert row.progress["retry_after"] == due.timestamp()
                    if prefetch:
                        # Reproduce the old projection without changing the step receipt.
                        row.progress = {**row.progress, "retry_after": 0, "prefetch_failure": {
                            "order": 3, "code": "PROVIDER_RATE_LIMITED", "diagnostic": None,
                        }}
                assert read()["resume_blocker"] == "RETRY_AFTER"
                detail = client.get(f"{URL}/{course}", headers=PROTOCOL).json()
                assert not detail["resume_available"]
                return
            async with asyncio.timeout(5):
                while not read()["resume_available"]:
                    await asyncio.sleep(0.1)
            cmd = {**headers, "Idempotency-Key": str(uuid4())}
            assert step_resume(client, course, cmd, status["revision"]).status_code == 202
            assert step_resume(client, course, cmd, status["revision"]).status_code == 200
            for _ in range(5):
                if not await dispatch_next(sessions, "classroom"):
                    break
        assert read()["status"] == "succeeded"
        assert replay.visits["content", 3] == len(delays) + 1
        assert replay.visits["actions", 2] == replay.visits["actions", 3] == 1

    async def cleanup(sessions):
        async with sessions.begin() as db:
            await db.execute(text("DELETE FROM users WHERE id=:owner"), scope.params())

    try:
        dbwork(exercise)
    finally:
        dbwork(cleanup)


@pytest.mark.parametrize(("prefetch", "failure"), [
    (prefetch, failure)
    for prefetch in (False, True)
    for failure in (
        "format", "repeat", "mixed", "table", "simulation", "truncated", "image", "grant",
    )
] + [(True, "receipt")])
def test_content_correction_matches_serial_and_prefetch(
    runtime, monkeypatch, prefetch, failure  # noqa: F811
):
    adapter, _ = runtime
    replay = OrderedReplay(3, simulation=failure == "simulation")
    monkeypatch.setattr(adapter, "generate_text", replay.generate_text)
    configure(monkeypatch, adapter, window=9000)
    monkeypatch.setenv("EDUMIND_OM_CONTENT_PREFETCH", str(int(prefetch)))
    monkeypatch.setattr("app.services.course_step_retry.random.uniform", lambda *_: 0)
    client = TestClient(app, base_url="https://testserver")
    headers = {**account(client), **PROTOCOL}
    made = submit(client, headers, GOAL).json()
    scope = owner_scope(client, made)
    path = f"{URL}/{made['course_id']}/classroom"
    seen = asyncio.Event()
    table_values = ["x<y && y<z", "1.2300"]

    async def respond(stage, order, payload):
        if (stage, order) == ("content", 2) and prefetch:
            await asyncio.wait_for(seen.wait(), 10)
        if (stage, order) != ("content", 3):
            return payload
        seen.set()
        visit = replay.visits[stage, order]
        if failure == "mixed" and visit == 1:
            raise temporary_refusal()
        if failure == "repeat" or (failure == "mixed" and visit > 1):
            return {}
        if visit == 1 and failure in {"format", "grant", "receipt"}:
            return {}
        if visit == 1 and failure == "simulation":
            return '<main>PRIVATE_SIMULATION</main><script>function (</script>'
        if failure == "table":
            cells = [{"id": "cell-a", "text": table_values[0]}]
            cells += [{"id": "cell-b", "text": table_values[1]}] if visit > 1 else []
            payload["elements"].append({
                "id": "comparison-table", "type": "table", "left": 60, "top": 180,
                "width": 700, "height": 240, "colWidths": [.5, .5], "data": [cells],
                "outline": {"color": "#333", "width": 1, "style": "solid"},
            })
        if failure == "truncated":
            raise ProviderError(
                ProviderErrorCode.INVALID_OUTPUT,
                output_failure_reason=OutputFailureReason.OUTPUT_TOKEN_LIMIT,
            )
        if failure == "image":
            payload["elements"].append({
                "id": "image", "type": "image", "left": 60, "top": 180, "width": 280,
                "height": 180, "src": "https://private.invalid/rejected.png", "fixedRatio": True,
            })
        return payload

    replay.on_request = respond

    async def exercise(sessions):
        if failure == "grant":
            async with sessions.begin() as db:
                await db.execute(text("""
                    UPDATE om_run_grants SET authorization_kind='trial',call_limit=7,
                        byte_limit=2097152,token_limit=2097152
                    WHERE id IN (SELECT grant_id FROM om_runtime_jobs WHERE job_id=:job)
                """), scope.params())
        deferred_checked = not prefetch
        for _ in range(20):
            if not await dispatch_next(sessions):
                break
            if prefetch and seen.is_set() and not deferred_checked:
                async with sessions.begin() as db:
                    pending = await db.get(Job, scope.job)
                    assert pending.prefix_count == 1
                    assert pending.progress["prefetch_failure"]["order"] == 3
                    assert replay.visits["content", 3] == 1 and replay.visits["actions", 3] == 0
                    if failure == "receipt":
                        wrong_attempt = await db.scalar(text("""
                            SELECT a.id FROM om_run_attempts a JOIN om_run_steps s ON s.id=a.step_id
                            WHERE a.job_id=:job AND s.kind='content' AND s.scene_order=2
                        """), scope.params())
                        marker = {**pending.progress["prefetch_failure"],
                                  "attempt": str(wrong_attempt)}
                        pending.progress = {**pending.progress, "prefetch_failure": marker}
                    deferred_checked = True

        response = client.get(path, headers=PROTOCOL).json()
        status = response["job"]
        assert deferred_checked
        blocked = failure in {"truncated", "image", "grant", "receipt"}
        exhausted = failure in {"repeat", "mixed"}
        assert status["status"] == ("failed" if blocked or exhausted else "succeeded"), status
        assert status["progress"]["completed"] == (2 if blocked or exhausted else 3)
        assert replay.visits["content", 3] == (1 if blocked else 3 if failure == "mixed" else 2)
        assert replay.visits["actions", 3] == int(not blocked and not exhausted)
        assert all(n == 1 for key, n in replay.visits.items() if key != ("content", 3))
        assert len(replay.handout_calls) == 1
        if failure == "receipt":
            assert status["error_code"] == "CHECKPOINT_INVALID" and not status["resume_available"]
        elif blocked or exhausted:
            assert status["resume_available"] is exhausted
            assert status["stage"] == "scene-content"
            assert status["error_code"] in {
                "OUTPUT_TRUNCATED", "ARTIFACT_REJECTED", "ENGINE_REJECTED_OUTPUT",
            }
        if failure == "table":
            slide = response["classroom"]["scenes"][2]
            table = next(item for item in slide["content"]["canvas"]["elements"]
                         if item["type"] == "table")
            assert [unescape(cell["text"]) for cell in table["data"][0]] == table_values
            assert "TABLE_MISSING_COLUMNS" in replay.content_inputs[3][1]
        if failure == "simulation":
            correction = replay.content_inputs[3][1]
            assert "The previous inline JavaScript had a syntax error." in correction
            assert "PRIVATE_SIMULATION" not in correction
        if failure in {"format", "repeat", "mixed"}:
            assert "EMPTY_CONTENT" in replay.content_inputs[3][-1]
        async with sessions() as db:
            retries = await db.scalar(text("""
                SELECT sum(retry_count) FROM om_run_steps
                WHERE job_id=:job AND kind='content' AND scene_order=3
            """), scope.params())
            assert retries == (0 if blocked else 2 if failure == "mixed" else 1)
            report = await history(db, (await db.get(Job, scope.job)).course_id)
            events = report["failures"]
            if prefetch:
                assert events[0]["outcome"] == "prefetch_failed"
                assert events[0]["scene_order"] == 3
                if failure != "receipt":
                    assert events[0]["attempt_id"] == events[1]["attempt_id"]
            if failure == "grant":
                assert events[-1]["stop_reason"] == "TRIAL_CALL_LIMIT"
            if failure == "mixed":
                assert events[-1]["stop_reason"] == "RETRY_LIMIT"
            if failure == "table":
                assert events[-1]["diagnostic"]["reason"] == "TABLE_MISSING_COLUMNS"
                assert events[-1]["outcome"] == "retry_wait"
            assert not await db.scalar(text("""
                SELECT count(*) FROM om_run_slots sl JOIN om_run_attempts a ON a.id=sl.attempt_id
                WHERE a.job_id=:job
            """), scope.params())

    async def cleanup(sessions):
        async with sessions.begin() as db:
            await db.execute(text("DELETE FROM users WHERE id=:owner"), scope.params())

    try:
        dbwork(exercise)
    finally:
        dbwork(cleanup)
