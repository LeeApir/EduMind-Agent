"""Exercise the real app, PostgreSQL and embedded Node engine with a fake Provider adapter."""

import asyncio
import json
import re
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from uuid import UUID, uuid4

import pytest
import test_free_course_api
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import SQLAlchemyError
from test_accounts import credentials
from test_free_course_api import dbwork

from app.main import app
from app.models.auth import User
from app.models.course_generation_job import CourseGenerationJob
from app.services import course_generation_jobs, course_handouts
from app.services.provider_gateway import (
    OutputFailureReason,
    ProviderError,
    ProviderErrorCode,
    ProviderGateway,
    TextRequest,
    TextResult,
    TokenUsage,
)

migrate = test_free_course_api.migrate
URL = "/api/om-course-jobs"
GOAL = "空表依次插入 4 和 7，解释两次指针赋值顺序"
TITLE = "单链表头插法"
SLIDE = "先接旧链，再更新表头"
CAPTION = "把 7 的 next 指向 4，再更新 head，得到 7 → 4 → NULL。"
TERMINAL = {"succeeded", "failed"}
COMPARISON_VALUES = ["a<b", "x<y && y<z", "A & B", "&lt;", "<img src=x onerror=alert(1)>",
                     "1.2300"]


def configure_widget_repair(adapter):
    adapter.scene_types = ["slide", "interactive", "quiz"]
    adapter.fail_at = 2
    adapter.failure = "widget-target"
    adapter.comparison_table = True
    config = {
        "type": "simulation", "concept": "切换次数",
        "variables": [{"name": "count", "label": "数量", "min": 1, "max": 10,
                       "default": 2, "unit": ""}],
    }
    adapter.simulation_html = (
        '<button id="switches" onclick="this.textContent=Number(this.textContent)+1">2</button>'
        '<script type="application/json" id="widget-config">' + json.dumps(config)
        + '</script><script>window.addEventListener("message", e => {'
        'if(e.data.type==="SET_WIDGET_STATE")document.getElementById("switches").textContent='
        'e.data.state.count;});</script>'
    )



class ReplayAdapter:
    def __init__(self):
        self.calls = []
        self.handout_calls = []
        self.handout_pause = False
        self.handout_failure = False
        self.handout_release = threading.Event()
        self.failure = ""
        self.fail_at = 1
        self.pause = ""
        self.pause_order = None
        self.release = threading.Event()
        self.scene_types = ["slide"]
        self.call_offset = 0
        self.simulation_html = None
        self.simulation_prompts = []
        self.scene_prompts = []
        self.comparison_table = False

    async def generate_text(self, request: TextRequest) -> TextResult:
        system, user = request.messages
        assert (system.role, user.role) == ("system", "user")
        assert request.max_output_tokens and not request.images
        if "edumind.course-handout.v1" in system.content:
            data = json.loads(user.content[user.content.index("{"):])
            self.handout_calls.append(data)
            while self.handout_pause and not self.handout_release.is_set():
                await asyncio.sleep(0.01)
            ids = [item["id"] for item in data["outlines"]]
            draft = {
                "version": "edumind.course-handout.v1",
                "core": [{"title": SLIDE, "paragraphs": [
                    "头指针保存第一个节点的地址。新节点先保存这个地址，原链就仍然可达。",
                    "若先覆盖唯一入口，再指向当前表头，新节点会指回自身。"
                ], "outlineIds": ids}],
                "cases": [{"outlineId": ids[0], "question": "怎样检查原链是否保留？"}],
                "summary": "先接旧链，再更新入口。",
                "reflection": {"question": "如何保持整批任务的到达顺序？",
                               "hint": "考虑最后一次插入。",
                               "analysis": "逆序插入使第一项位于表头。"},
                "reading": [],
            }
            return TextResult("{}" if self.handout_failure else json.dumps(draft),
                              "fixed-response", TokenUsage(17, 9))
        self.scene_prompts.append((system.content, user.content))
        # A shared replay adapter keeps global dispatch history across sequential courses.
        if system.content.startswith("# Scene Outline Generator"):
            self.call_offset = -len(self.calls)
        order = (len(self.calls) + 1 + self.call_offset) // 2
        if system.content.startswith("# Scene Outline Generator"):
            stage = "outline"
            assert GOAL in user.content
            value = {
                "courseTitle": TITLE,
                "languageDirective": "用中文讲解。",
                "outlines": [
                    {
                        "id": f"head-insertion-{index}",
                        "type": kind,
                        "title": SLIDE if index == 1 else f"第 {index} 幕",
                        "description": "对照 next 和 head 的顺序。",
                        "keyPoints": ["先接旧链"],
                        **({"widgetType": "simulation", "widgetOutline": {"concept": "比较"}}
                           if kind == "interactive" and self.simulation_html is not None else {}),
                    }
                    for index, kind in enumerate(self.scene_types, 1)
                ],
            }
        elif system.content.startswith("# Slide Content Generator"):
            stage = "scene-content"
            assert (SLIDE if order == 1 else f"第 {order} 幕") in user.content
            value = {
                "elements": [
                    {
                        "type": "text",
                        "left": 50,
                        "top": 50,
                        "width": 700,
                        "height": 60,
                        "content": "<p>7 → 4 → NULL</p>"
                        if order == 1
                        else f"<p>第 {order} 幕：7 → 4 → NULL</p>",
                        "defaultFontName": "Arial",
                        "defaultColor": "#333333",
                    }
                ],
            }
            if self.comparison_table and order == 1:
                value["elements"].append({
                    "id": "comparisons", "type": "table", "left": 50, "top": 120,
                    "width": 800, "height": 340, "colWidths": [1],
                    "data": [[{"id": f"cell-{i}", "text": text}]
                             for i, text in enumerate(COMPARISON_VALUES)],
                    "outline": {"width": 1, "style": "solid", "color": "#333"},
                })
                raw = json.dumps(value, ensure_ascii=False)
                value = raw.replace('"1.2300"', "1.2300")
            if self.failure in ("missing-columns", "duplicate-cell") and order == self.fail_at:
                value["elements"].append({
                    "id": "table", "type": "table", "left": 50, "top": 150,
                    "width": 700, "height": 300, "colWidths": [.5, .5],
                    "data": [[{"id": "sensitive-cell", "text": "REJECTED_PRIVATE_TEXT"}] +
                             ([{"id": "sensitive-cell", "text": "second"}]
                              if self.failure == "duplicate-cell" else [])],
                    "outline": {"width": 1, "style": "solid", "color": "#333"},
                })
            if self.failure == "engine" and order == self.fail_at:
                value = {}
            if self.failure == "admission" and order == self.fail_at:
                value["elements"].append(
                    {
                        "type": "image",
                        "left": 100,
                        "top": 150,
                        "width": 180,
                        "height": 180,
                        "src": "https://example.invalid/image.png",
                        "fixedRatio": True,
                    }
                )
        elif system.content.startswith("# Slide Action Generator"):
            assert system.content.startswith("# Slide Action Generator")
            stage = "scene-actions"
            ID = re.search(r'- id: "([^"]+)", type: "text"', user.content)
            assert ID and "7 → 4 → NULL" in user.content
            value = [
                {"type": "action", "name": "spotlight", "params": {"elementId":
                    "REJECTED_PRIVATE_TARGET" if self.failure == "invalid-action"
                    and order == self.fail_at else ID.group(1)}},
                {"type": "text", "content": CAPTION},
            ]
        elif system.content.startswith("# Simulation Widget Content Generator"):
            stage = "scene-content"
            self.simulation_prompts.append(user.content)
            value = self.simulation_html
        elif system.content.startswith("# Interactive Scene Action Generator"):
            stage = "scene-actions"
            assert "switches" in user.content
            value = [{"type": "text", "content": "调整切换次数并查看开销。"}]
            if self.comparison_table:
                target = (
                    "#REJECTED_PRIVATE_TARGET" if self.failure == "widget-target" else "#switches"
                )
                state = {"count": "REJECTED_PRIVATE_VALUE" if self.failure == "widget-state" else 3}
                value = [
                    {"type": "action", "name": "widget_highlight", "params": {"target": target}},
                    {"type": "action", "name": "widget_setState", "params": {"state": state}},
                    {"type": "text", "content": CAPTION},
                ]
        elif system.content.startswith("# Quiz Content Generator"):
            stage = "scene-content"
            value = [
                {
                    "id": "head-order",
                    "type": "single",
                    "question": "先设置哪个指针？",
                    "options": ["next", "head"],
                    "answer": ["A"],
                    "points": 1,
                }
            ]
        else:
            assert system.content.startswith("# Quiz Action Generator")
            stage = "scene-actions"
            assert CAPTION in user.content
            value = [{"type": "text", "content": "请选出第一次应该设置的指针。"}]
        self.calls.append(stage)
        if stage == self.pause and (self.pause_order is None or order == self.pause_order):
            while not self.release.is_set():
                await asyncio.sleep(0.01)
        if order == self.fail_at and stage == "scene-content":
            if self.failure == "provider":
                raise ProviderError(ProviderErrorCode.RATE_LIMITED)
            if self.failure == "timeout":
                raise ProviderError(ProviderErrorCode.TIMEOUT)
            if self.failure == "simulation-output-limit":
                raise ProviderError(
                    ProviderErrorCode.INVALID_OUTPUT,
                    output_failure_reason=OutputFailureReason.OUTPUT_TOKEN_LIMIT,
                )
        return TextResult(
            value if isinstance(value, str) else json.dumps(value, ensure_ascii=False),
            "fixed-response", TokenUsage(13, 7),
        )


@pytest.fixture
def setup(monkeypatch) -> Iterator[tuple[ReplayAdapter, list]]:
    monkeypatch.setenv("EDUMIND_DATABASE_URL", test_free_course_api.database_url())
    monkeypatch.setenv("EDUMIND_PRODUCT_MODE", "dynamic")
    monkeypatch.setenv("EDUMIND_OM_GENERATION_DEV", "1")
    monkeypatch.setattr("app.services.course_generation_jobs.POLL_SECONDS", 0.05)
    adapter = ReplayAdapter()
    builds = []

    def gateway():
        builds.append(1)
        return ProviderGateway(adapter)

    monkeypatch.setattr("app.core.provider_factory.build_default_provider_gateway", gateway)
    monkeypatch.setattr("app.services.course_handouts.handout_gateway",
                        lambda: ProviderGateway(adapter))
    yield adapter, builds

    # A TestClient may close after classroom completion but before the parallel
    # queue polls. Finish this fixture's pending work with its own fake adapter.
    async def drain(sessions):
        adapter.handout_release.set()
        while await course_handouts.dispatch(sessions):
            pass

    dbwork(drain)


def guest(client):
    origin = str(client.base_url).rstrip("/")
    created = client.post("/api/auth/guest", headers={"Origin": origin})
    assert created.status_code == 201, created.text
    return {
        "Origin": origin,
        "X-CSRF-Token": created.json()["csrf_token"],
        "Idempotency-Key": str(uuid4()),
    }


def account(client, login=None):
    if login is None:
        login = credentials(uuid4().hex)
    headers = guest(client)
    registered = client.post("/api/auth/register", headers=headers, json=login)
    assert registered.status_code == 201, registered.text
    return {**headers, "X-CSRF-Token": registered.json()["csrf_token"]}


def submit(client, headers, goal=GOAL):
    return client.post(URL, headers=headers, json={"goal": goal})


def wait_for(client, path, predicate):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        job = response.json()
        if predicate(job):
            return job
        time.sleep(0.03)
    pytest.fail(f"Job did not reach expected state: {job}")


def test_concurrent_submission_and_atomic_private_publication(setup, monkeypatch):
    adapter, builds = setup
    adapter.pause = "scene-content"
    with TestClient(app, base_url="https://testserver") as client:
        assert client.get("/api/runtime").json() == {
            "mode": "dynamic",
            "om_generation_available": True,
        }
        headers = account(client)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.map(lambda _: submit(client, headers), range(2))
        assert {first.status_code, second.status_code} == {200, 202}
        assert first.json()["job_id"] == second.json()["job_id"]
        assert first.json()["goal"] == GOAL
        assert "idempotency_key" not in first.json()
        course_id = first.json()["course_id"]
        assert first.headers["Location"] == second.headers["Location"] == f"{URL}/{course_id}"
        path = first.headers["Location"]
        running = wait_for(
            client, path, lambda job: job["stage"] == "scene-content"
            and job["progress"]["calls_used"] == 2
        )
        listing = client.get(URL)
        assert listing.status_code == 200 and listing.headers["Cache-Control"] == "no-store"
        assert listing.json() == [running]
        assert client.get(f"/api/free-courses/{course_id}").status_code == 404
        assert submit(client, headers, "同一键下的另一个目标").status_code == 409
        with TestClient(app, base_url="https://testserver") as other:
            assert other.get(URL).status_code == 401
            account(other)
            assert other.get(URL).json() == []
            assert other.get(path).status_code == 404
            assert other.get(f"/api/free-courses/{course_id}").status_code == 404
            assert builds == [1]
            adapter.release.set()
            done = wait_for(client, path, lambda job: job["status"] in TERMINAL)
            assert done["status"] == "succeeded" and done["stage"] == "assembly", done
            assert client.get(URL).json() == []
            assert other.get(f"/api/free-courses/{course_id}").status_code == 404
        assert submit(client, headers).json() == done
        cookies = dict(client.cookies)

    monkeypatch.setenv("EDUMIND_PRODUCT_MODE", "catalog_only")
    with TestClient(app, base_url="https://testserver", cookies=cookies) as reopened:
        assert reopened.get(path).json() == done
        course = reopened.get(f"/api/free-courses/{course_id}").json()["om_classroom"]
        (scene,) = course["scenes"]
        assert course["title"] == TITLE and scene["stageId"] == course_id
        canvas = scene["content"]["canvas"]
        assert scene["actions"][0]["elementId"] == canvas["elements"][0]["id"]
        assert scene["actions"][1]["text"] == CAPTION
    assert adapter.calls == ["outline", "scene-content", "scene-actions"]
    assert builds == [1]


@pytest.mark.parametrize(
    ("types", "limit", "adapter_failure", "code", "completed", "stage", "calls"),
    [
        (["slide", "quiz", "slide"], 7, "", None, 3, "assembly", 7),
        (["slide", "interactive", "quiz"], 7, "", "UNSUPPORTED_SCENE_TYPE", 0, "outline", 1),
        (["slide", "slide", "quiz"], 4, "", "MODEL_BUDGET_EXHAUSTED", 1, "scene-actions", 4),
        (["slide", "slide", "quiz"], 7, "provider", "PROVIDER_RATE_LIMITED", 1, "scene-content", 4),
        (["slide", "slide", "quiz"], 7, "admission", "ARTIFACT_REJECTED", 1, "assembly", 5),
    ],
)
def test_course_plan_and_checkpoints_survive_reload(
    setup, monkeypatch, types, limit, adapter_failure, code, completed, stage, calls
):
    adapter, builds = setup
    adapter.scene_types = types
    adapter.failure = adapter_failure
    adapter.fail_at = 2
    monkeypatch.setenv("EDUMIND_OM_MAX_MODEL_CALLS", str(limit))
    with TestClient(app, base_url="https://testserver") as client:
        headers = account(client)
        course_id = submit(client, headers).json()["course_id"]
        path = f"{URL}/{course_id}"
        done = wait_for(client, path, lambda job: job["status"] in TERMINAL)
        cookies = dict(client.cookies)
    assert done["error_code"] == code and done["stage"] == stage
    assert done["status"] == ("failed" if code else "succeeded")
    progress = done["progress"]
    assert progress["completed"] == completed
    preflight = code == "UNSUPPORTED_SCENE_TYPE"
    assert progress["scene_order"] == (2 if code and not preflight else None)
    assert progress["issues"] == ([{"order": 2, "capability": "interactive"}] if preflight else [])
    assert progress["calls_used"] == len(adapter.calls) == calls
    assert builds == [1]
    assert [item["type"] for item in progress["scenes"]] == types
    reports = calls - int(adapter_failure == "provider")
    assert progress["input_tokens"] == reports * 13
    assert progress["output_tokens"] == reports * 7
    assert progress["usage_reported_calls"] == reports

    async def checkpoints(sessions):
        async with sessions() as db:
            job = await db.scalar(
                select(CourseGenerationJob).where(
                    CourseGenerationJob.course_id == UUID(course_id)
                )
            )
            return job.progress.get("scenes")

    monkeypatch.setenv("EDUMIND_PRODUCT_MODE", "catalog_only")
    with TestClient(app, base_url="https://testserver", cookies=cookies) as reopened:
        assert reopened.get(path).json() == done
        course = reopened.get(f"/api/free-courses/{course_id}")
        if code:
            assert reopened.get(URL).json() == [{**done, "resume_available": False}]
            assert course.status_code == 404
            assert [scene["order"] for scene in (dbwork(checkpoints) or [])] == list(
                range(1, completed + 1)
            )
        else:
            assert course.status_code == 200
            artifact = course.json()["om_classroom"]
            assert artifact["outlines"] == [
                {key: value for key, value in item.items() if value is not None}
                for item in progress["scenes"]
            ]
            assert [scene["type"] for scene in artifact["scenes"]] == types
            assert [scene["stageId"] for scene in artifact["scenes"]] == [course_id] * completed
            assert dbwork(checkpoints) is None


def usage_events(caplog, action):
    events = [json.loads(r.getMessage()) for r in caplog.records
              if r.name.endswith("course_generation_jobs.usage")]
    for event in events:
        assert UUID(event["job_id"]) and UUID(event["course_id"])
        assert all(value is None or type(value) is int or
                   re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value) for value in event.values())
        assert "resume-budget" not in event.values() and GOAL not in event.values()
    return [event for event in events if event["action"] == action]


def test_disabled_commands_log_only_owned_usage(setup, monkeypatch, caplog):
    adapter, builds = setup
    adapter.failure = "missing-columns"
    adapter.handout_failure = True
    with TestClient(app, base_url="https://testserver") as client:
        headers = account(client)
        path = submit(client, headers).headers["Location"]
        wait_for(client, path, lambda job: job["status"] == "failed")
        handout = wait_for(client, path + "/handout", lambda h: h["status"] == "failed")
        monkeypatch.delenv("EDUMIND_OM_GENERATION_DEV")
        before = client.get(path).json()
        counts = len(builds), len(adapter.calls), len(adapter.handout_calls)
        caplog.clear()
        with TestClient(app, base_url="https://testserver") as other:
            foreign = account(other)
            for suffix, action, original in (
                ("/resume", "resume", before["error_code"]),
                ("/handout/retry", "handout_retry", handout["error"]),
            ):
                assert client.post(path + suffix).status_code == 403
                assert other.post(path + suffix, headers=foreign).status_code == 409
                assert not usage_events(caplog, action)
                reply = client.post(path + suffix, headers=headers)
                assert reply.status_code == 409 and reply.json()["code"] == "OM_GENERATION_DISABLED"
                event, = usage_events(caplog, action)
                assert event["outcome"] == "rejected" and event["reason"] == "GENERATION_DISABLED"
                assert event["original_failure"] == original and event["job_id"] == before["job_id"]
                assert all(event[k] == v for k, v in before["budget"].items())
        assert client.get(path).json() == before
        assert (len(builds), len(adapter.calls), len(adapter.handout_calls)) == counts


def test_input_budget_stops_before_any_provider_dispatch(setup, monkeypatch, caplog):
    adapter, _ = setup
    monkeypatch.setenv("EDUMIND_OM_MAX_PROMPT_BYTES", "1")
    with TestClient(app, base_url="https://testserver") as client:
        response = submit(client, account(client))
        failed = wait_for(
            client, response.headers["Location"], lambda job: job["status"] == "failed"
        )
    assert failed["error_code"] == "MODEL_INPUT_BUDGET_EXHAUSTED"
    assert failed["stage"] == "outline" and failed["progress"]["calls_used"] == 0
    assert adapter.calls == []
    event, = usage_events(caplog, "classroom")
    assert event["classroom_calls"] == event["classroom_prompt_bytes"] == 0
    assert event["prompt_byte_gap"] == event["denied_bytes"] - 1 > 0


@pytest.mark.parametrize(
    ("failure", "stage", "code", "calls"),
    [
        ("provider", "scene-content", "PROVIDER_RATE_LIMITED", ["outline", "scene-content"]),
        ("engine", "scene-content", "ENGINE_REJECTED_OUTPUT", ["outline", "scene-content"]),
        (
            "admission",
            "assembly",
            "ARTIFACT_REJECTED",
            ["outline", "scene-content", "scene-actions"],
        ),
    ],
)
def test_failure_is_persisted_without_a_course(setup, failure, stage, code, calls):
    adapter, _ = setup
    adapter.failure = failure
    with TestClient(app, base_url="https://testserver") as client:
        headers = account(client)
        accepted = submit(client, headers)
        path = accepted.headers["Location"]
        course_id = accepted.json()["course_id"]
        wait_for(client, path + "/handout", lambda handout: handout["status"] == "ready")
        failed = wait_for(client, path, lambda job: job["status"] in TERMINAL)
        assert failed["status"] == "failed" and failed["error_code"] == code, failed
        assert failed["stage"] == stage
        assert client.get(f"/api/free-courses/{course_id}").status_code == 404
        assert submit(client, headers).json() == failed
        assert adapter.calls == calls


def test_shutdown_interrupts_active_job_and_reopen_does_not_dispatch_again(setup):
    adapter, builds = setup
    adapter.pause = "outline"
    with TestClient(app, base_url="https://testserver") as client:
        headers = account(client)
        accepted = submit(client, headers)
        path = accepted.headers["Location"]
        course_id = accepted.json()["course_id"]
        wait_for(client, path, lambda job: job["status"] == "running")
        deadline = time.monotonic() + 5
        while not adapter.calls and time.monotonic() < deadline:
            time.sleep(0.01)
        assert adapter.calls == ["outline"]
        cookies = dict(client.cookies)
    with TestClient(app, base_url="https://testserver", cookies=cookies) as reopened:
        failed = reopened.get(path).json()
        assert failed["status"] == "failed" and failed["error_code"] == "INTERRUPTED"
        assert submit(reopened, headers).json() == failed
        assert reopened.get(f"/api/free-courses/{course_id}").status_code == 404
    assert builds == [1] and adapter.calls == ["outline"]


def test_expired_claim_is_visible_and_reconciled_without_a_provider_call(setup):
    adapter, builds = setup
    # A request without the app lifespan persists the queued job for a simulated dead worker.
    client = TestClient(app, base_url="https://testserver")
    headers = account(client)
    accepted = submit(client, headers)
    path = accepted.headers["Location"]
    job_id = UUID(accepted.json()["job_id"])

    async def expire(sessions):
        async with sessions.begin() as db:
            await db.execute(
                update(CourseGenerationJob)
                .where(CourseGenerationJob.id == job_id)
                .values(
                    state="running",
                    stage="scene-content",
                    deadline_at=func.now() - text("interval '1 minute'"),
                )
            )

    dbwork(expire)
    assert client.get(path).json()["error_code"] == "INTERRUPTED"

    async def state(sessions):
        async with sessions() as db:
            return await db.scalar(
                select(CourseGenerationJob.state).where(CourseGenerationJob.id == job_id)
            )

    assert dbwork(state) == "running"
    with TestClient(app, base_url="https://testserver", cookies=dict(client.cookies)):
        deadline = time.monotonic() + 5
        while dbwork(state) != "failed" and time.monotonic() < deadline:
            time.sleep(0.03)
        assert dbwork(state) == "failed"
    client.close()
    assert not builds and not adapter.calls


def test_catalog_default_and_csrf_requirements(setup, monkeypatch):
    adapter, builds = setup
    monkeypatch.setenv("EDUMIND_PRODUCT_MODE", "catalog_only")
    with TestClient(app, base_url="https://testserver") as client:
        assert client.get("/api/runtime").json() == {"mode": "catalog_only"}
        headers = account(client)
        assert submit(client, headers).status_code == 409
        for missing in ("Origin", "X-CSRF-Token"):
            incomplete = {name: value for name, value in headers.items() if name != missing}
            rejected = submit(client, incomplete)
            assert rejected.status_code == 403 and rejected.json()["code"] == "CSRF_FAILED"
    monkeypatch.setenv("EDUMIND_PRODUCT_MODE", "dynamic")
    monkeypatch.delenv("EDUMIND_OM_GENERATION_DEV")
    with TestClient(app, base_url="https://testserver", cookies=dict(client.cookies)) as disabled:
        assert disabled.get("/api/runtime").json() == {"mode": "dynamic"}
        assert submit(disabled, headers).status_code == 409
    monkeypatch.setenv("EDUMIND_OM_GENERATION_DEV", "1")
    with TestClient(app, base_url="https://testserver") as visitor:
        rejected = submit(visitor, guest(visitor))
        assert rejected.status_code == 403 and rejected.json()["code"] == "LOGIN_REQUIRED"
    assert not builds and not adapter.calls


def test_local_workspace_requires_login_to_reopen_generated_course(setup):
    address = "https://127.0.0.1:5217"
    login = credentials(uuid4().hex)
    local = ("127.0.0.1", 32400)
    with (
        TestClient(app, base_url=address, client=local) as first,
        TestClient(app, base_url=address, client=local) as reopened,
    ):
        result = submit(first, account(first, login))
        assert result.status_code == 202
        course_id = result.json()["course_id"]
        path = f"{URL}/{course_id}"
        assert reopened.get(path).status_code == 401
        headers = guest(reopened)
        assert reopened.get(path).status_code == 403
        logged_in = reopened.post("/api/auth/login", json=login, headers=headers)
        assert logged_in.status_code == 200, logged_in.text
        done = wait_for(reopened, path, lambda job: job["status"] in TERMINAL)
        assert done["status"] == "succeeded"
        assert reopened.get(f"/api/free-courses/{course_id}").status_code == 200


def test_shutdown_keeps_its_cancellation_if_the_failure_cannot_be_stored(setup, monkeypatch):
    async def check():
        started = asyncio.Event()

        async def hold(*args, checkpoint):
            assert checkpoint is None
            started.set()
            await asyncio.Future()

        async def db_unavailable(*args):
            raise SQLAlchemyError("database unavailable")

        async def inactive_dispatch(*args):
            return None

        monkeypatch.setattr(course_generation_jobs, "legacy_scope", inactive_dispatch)
        monkeypatch.setattr(course_generation_jobs, "run_engine", hold)
        monkeypatch.setattr(course_generation_jobs, "_fail", db_unavailable)
        job = CourseGenerationJob(id=uuid4(), course_id=uuid4(), goal=GOAL)
        worker = asyncio.create_task(course_generation_jobs._execute(None, job))
        await asyncio.wait_for(started.wait(), 1)
        worker.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(worker, 1)

    asyncio.run(check())


def test_resume_from_persisted_prefix_and_idempotent_owner_only_command(setup, monkeypatch):
    adapter, builds = setup
    adapter.scene_types = ["slide", "slide", "quiz"]
    adapter.failure = "engine"
    adapter.fail_at = 2
    monkeypatch.setenv("EDUMIND_OM_MAX_MODEL_CALLS", "9")
    with TestClient(app, base_url="https://testserver") as client:
        headers = account(client)
        course_id = submit(client, headers).json()["course_id"]
        path = f"{URL}/{course_id}"
        failed = wait_for(client, path, lambda job: job["status"] == "failed")
        wait_for(client, path + "/handout", lambda b: b["status"] == "ready")
        assert len(adapter.handout_calls) == 1
        assert failed["resume_available"] and failed["progress"]["completed"] == 1
        assert len(adapter.calls) == 4
        cookies = dict(client.cookies)

    async def prefix(sessions):
        async with sessions() as db:
            job = await db.scalar(
                select(CourseGenerationJob).where(
                    CourseGenerationJob.course_id == UUID(course_id)
                )
            )
            return job.progress["scenes"]

    initial = dbwork(prefix)
    adapter.failure = ""
    adapter.call_offset = -1  # Scene 2's failed content reply was already charged.
    adapter.pause = "scene-content"
    with (
        TestClient(app, base_url="https://testserver", cookies=cookies) as reopened,
        TestClient(app, base_url="https://testserver") as other,
    ):
        action = f"{path}/resume"
        assert other.post(action, headers=account(other)).status_code == 404
        assert reopened.post(action, headers={"Idempotency-Key": "resume"}).status_code == 403
        resumed = {**headers, "Idempotency-Key": "resume"}
        start = reopened.post(action, headers=resumed)
        assert start.status_code == 202 and start.json()["job_id"] == failed["job_id"]
        assert start.json()["course_id"] == course_id and start.json()["progress"]["completed"] == 1
        assert reopened.post(action, headers=resumed).status_code == 200
        conflict = reopened.post(action, headers={**resumed, "Idempotency-Key": "second"})
        assert conflict.status_code == 409
        assert dbwork(prefix) == initial
        adapter.release.set()
        done = wait_for(reopened, path, lambda job: job["status"] in TERMINAL)
        assert done["status"] == "succeeded", done
        assert not done["resume_available"] and done["progress"]["calls_used"] == 8
        assert reopened.post(action, headers=resumed).json() == done
        course = reopened.get(f"/api/free-courses/{course_id}").json()["om_classroom"]
        assert course["scenes"][:1] == initial
        assert [scene["order"] for scene in course["scenes"]] == [1, 2, 3]
    assert builds == [1, 1] and adapter.calls == [
        "outline", "scene-content", "scene-actions", "scene-content",
        "scene-content", "scene-actions", "scene-content", "scene-actions",
    ]


@pytest.mark.parametrize("truncated", [False, True])
def test_simulation_resume_feeds_back_only_the_failed_scene(setup, monkeypatch, truncated):
    adapter, _ = setup
    adapter.scene_types = ["slide"] * 5 + ["interactive", "slide", "quiz", "slide"]
    adapter.simulation_html = "<main>切换开销</main><script>function (</script>"
    if truncated:
        adapter.failure = "simulation-output-limit"
        adapter.fail_at = 6
    reason = "SIMULATION_OUTPUT_TRUNCATED" if truncated else "SIMULATION_JS_SYNTAX_ERROR"
    monkeypatch.setenv("EDUMIND_OM_MAX_MODEL_CALLS", "21")
    with TestClient(app, base_url="https://testserver") as client:
        headers = account(client)
        course_id = submit(client, headers).json()["course_id"]
        path = f"{URL}/{course_id}"
        failed = wait_for(client, path, lambda job: job["status"] == "failed")
        wait_for(client, path + "/handout", lambda b: b["status"] == "ready")
        assert len(adapter.handout_calls) == 1
        assert failed["error_code"] == reason
        assert failed["progress"]["scene_order"] == 6
        assert failed["progress"]["completed"] == 5
        assert failed["progress"]["calls_used"] == 12 and failed["resume_available"]

        async def prefix(sessions):
            async with sessions() as db:
                job = await db.scalar(
                    select(CourseGenerationJob).where(
                        CourseGenerationJob.course_id == UUID(course_id)
                    )
                )
                return job.progress["scenes"]

        saved = dbwork(prefix)
        adapter.simulation_html = (
            '<main><button id="switches" onclick="this.textContent=4">2</button></main>'
        )
        adapter.call_offset = -1
        adapter.failure = ""
        assert client.post(f"{path}/resume", headers=headers).status_code == 202
        done = wait_for(client, path, lambda job: job["status"] in TERMINAL)
        assert done["status"] == "succeeded", done
        assert done["course_id"] == course_id
        assert done["progress"]["calls_used"] == 20
        course = client.get(f"/api/free-courses/{course_id}").json()["om_classroom"]
        assert course["scenes"][:5] == saved
        assert course["scenes"][5]["content"]["data"]["html"] == adapter.simulation_html
        assert len(course["scenes"]) == 9
    first, repaired = adapter.simulation_prompts
    assert "Repair this simulation scene" not in first
    assert reason in repaired
    assert "replacement HTML for this scene only" in repaired
    assert adapter.calls.count("outline") == 1


@pytest.mark.parametrize(
    "limit,failure,expected",
    [(7, "engine", "ENGINE_REJECTED_OUTPUT"), (8, "timeout", "PROVIDER_TIMEOUT")],
)
def test_resume_does_not_dispatch_with_insufficient_budget_or_unknown_result(
    setup, monkeypatch, limit, failure, expected
):
    adapter, builds = setup
    adapter.scene_types = ["slide", "slide", "quiz"]
    adapter.failure = failure
    adapter.fail_at = 2
    monkeypatch.setenv("EDUMIND_OM_MAX_MODEL_CALLS", str(limit))
    with TestClient(app, base_url="https://testserver") as client:
        headers = account(client)
        course_id = submit(client, headers).json()["course_id"]
        path = f"{URL}/{course_id}"
        failed = wait_for(client, path, lambda job: job["status"] == "failed")
        assert failed["error_code"] == expected and not failed["resume_available"]
        assert failed["progress"]["completed"] == 1
        assert client.post(f"{path}/resume", headers=headers).status_code == 409
        assert client.get(path).json() == failed
    assert builds == [1] and len(adapter.calls) == 4


def test_old_preflight_issues_are_rechecked_without_model_dispatch(setup, monkeypatch):
    adapter, builds = setup
    adapter.scene_types = ["slide", "interactive"]
    monkeypatch.setenv("EDUMIND_OM_MAX_MODEL_CALLS", "5")
    with TestClient(app, base_url="https://testserver") as client:
        headers = account(client)
        cid = submit(client, headers).json()["course_id"]
        path = f"{URL}/{cid}"
        failed = wait_for(client, path, lambda job: job["status"] == "failed")
        assert failed["error_code"] == "UNSUPPORTED_SCENE_TYPE" and not failed["resume_available"]

        async def old_revision(sessions):
            async with sessions.begin() as db:
                job = await db.scalar(
                    select(CourseGenerationJob).where(CourseGenerationJob.course_id == UUID(cid))
                )
                job.progress = {**job.progress, "preflight_revision": "old-capabilities"}

        dbwork(old_revision)
        assert client.get(path).json()["resume_available"]
        assert client.post(f"{path}/resume", headers=headers).status_code == 202
        checked = wait_for(client, path, lambda job: job["status"] == "failed")
        assert checked["job_id"] == failed["job_id"]
        assert checked["error_code"] == failed["error_code"]
        assert not checked["resume_available"] and checked["progress"] == failed["progress"]
    assert builds == [1, 1] and adapter.calls == ["outline"]

def test_persisted_classroom_prefix_is_readable_before_publication(setup):
    adapter, _ = setup
    adapter.scene_types = ["slide", "slide", "quiz"]
    adapter.pause = "scene-content"
    adapter.pause_order = 2
    with TestClient(app, base_url="https://testserver") as client:
        headers = account(client)
        created = submit(client, headers)
        course_id = created.json()["course_id"]
        path = f"{URL}/{course_id}"
        classroom_path = path + "/classroom"
        try:
            wait_for(client, path + "/handout", lambda handout: handout["status"] == "ready")
            running = wait_for(
                client, path,
                lambda job: job["progress"] and job["progress"]["completed"] == 1
                and job["progress"]["calls_used"] == 4,
            )
            prefix = client.get(classroom_path)
            assert prefix.status_code == 200
            assert prefix.headers["Cache-Control"] == "no-store"
            payload = prefix.json()
            assert payload["job"] == running
            artifact = payload["classroom"]
            assert len(artifact["outlines"]) == 3
            assert len(artifact["scenes"]) == 1
            assert artifact["scenes"][0]["stageId"] == course_id
            assert artifact["scenes"][0]["actions"]
            assert client.get(f"/api/free-courses/{course_id}").status_code == 404
            assert client.get(classroom_path).json() == payload
            with TestClient(
                app, base_url="https://testserver", cookies=dict(client.cookies)
            ) as reopened:
                assert reopened.get(classroom_path).json() == payload
            with TestClient(app, base_url="https://testserver") as other:
                assert other.get(classroom_path).status_code == 401
                account(other)
                assert other.get(classroom_path).status_code == 404
        finally:
            adapter.release.set()
        wait_for(client, path, lambda job: job["status"] == "succeeded")
        complete = client.get(classroom_path).json()
        assert complete["job"]["status"] == "succeeded"
        assert complete["classroom"]["scenes"][:1] == artifact["scenes"]
        assert len(complete["classroom"]["scenes"]) == 3
        published = client.get(f"/api/free-courses/{course_id}").json()["om_classroom"]
        assert complete["classroom"] == published
        assert len(adapter.calls) == 7


@pytest.mark.parametrize("scene_count", [1, 3])
def test_restart_after_committed_scene_resumes_without_unknown_dispatch(
    setup, monkeypatch, scene_count
):
    adapter, builds = setup
    adapter.scene_types = ["slide"] * scene_count
    real_engine = course_generation_jobs.run_engine

    async def pause_after_first(goal, course_id, ask, record_plan, record_scene, **kwargs):
        async def commit_and_pause(raw):
            await record_scene(raw)
            if raw["order"] == 1:
                await asyncio.Event().wait()

        await real_engine(goal, course_id, ask, record_plan, commit_and_pause, **kwargs)

    monkeypatch.setattr(course_generation_jobs, "run_engine", pause_after_first)
    with TestClient(app, base_url="https://testserver") as client:
        headers = account(client)
        course_id = submit(client, headers).json()["course_id"]
        path = f"{URL}/{course_id}"
        wait_for(client, path, lambda job: job["progress"] and job["progress"]["completed"] == 1)
        original = client.get(path + "/classroom").json()["classroom"]
        cookies = dict(client.cookies)
        assert len(adapter.calls) == 3

    monkeypatch.setattr(course_generation_jobs, "run_engine", real_engine)
    with TestClient(app, base_url="https://testserver", cookies=cookies) as reopened:
        failed = reopened.get(path).json()
        assert failed["error_code"] == "INTERRUPTED" and failed["resume_available"]
        assert reopened.get(path + "/classroom").json()["classroom"] == original
        resume_headers = {**headers, "Idempotency-Key": "after-restart"}
        response = reopened.post(path + "/resume", headers=resume_headers)
        assert response.status_code == 202
        assert reopened.post(path + "/resume", headers=resume_headers).status_code == 200
        done = wait_for(reopened, path, lambda job: job["status"] == "succeeded")
        assert done["course_id"] == course_id and done["job_id"] == failed["job_id"]
        assert done["progress"]["calls_used"] == 1 + 2 * scene_count
        artifact = reopened.get(path + "/classroom").json()["classroom"]
        assert artifact["scenes"][:1] == original["scenes"]
        assert len(artifact["scenes"]) == scene_count
        assert len(adapter.calls) == 1 + 2 * scene_count
        assert len(builds) == (1 if scene_count == 1 else 2)


def test_restart_during_unknown_model_request_preserves_readable_prefix(setup):
    adapter, _ = setup
    adapter.scene_types = ["slide", "slide"]
    adapter.pause = "scene-content"
    adapter.pause_order = 2
    with TestClient(app, base_url="https://testserver") as client:
        headers = account(client)
        course_id = submit(client, headers).json()["course_id"]
        path = f"{URL}/{course_id}"
        wait_for(client, path, lambda job: job["progress"] and job["progress"]["calls_used"] == 4)
        original = client.get(path + "/classroom").json()["classroom"]
        cookies = dict(client.cookies)
    with TestClient(app, base_url="https://testserver", cookies=cookies) as reopened:
        failed = reopened.get(path).json()
        assert failed["error_code"] == "INTERRUPTED" and not failed["resume_available"]
        assert failed["resume_blocker"] == "UNKNOWN_RESULT"
        assert reopened.get(path + "/classroom").json()["classroom"] == original
        assert reopened.post(path + "/resume", headers=headers).status_code == 409
        assert reopened.get(path).json()["progress"]["calls_used"] == 4


def test_retired_claim_cannot_modify_resumed_job(setup):
    client = TestClient(app, base_url="https://testserver")
    try:
        headers = account(client)
        created = submit(client, headers).json()
        job_id = UUID(created["job_id"])

        async def exercise(sessions):
            async with sessions.begin() as db:
                claim = await db.get(CourseGenerationJob, job_id)
                claim.state = "running"
                claim.deadline_at = await db.scalar(
                    select(func.now() - text("interval '1 minute'"))
                )
            async with sessions.begin() as db:
                latest = await db.get(CourseGenerationJob, job_id)
                latest.deadline_at = await db.scalar(
                    select(func.now() + text("interval '1 minute'"))
                )
            async with sessions.begin() as db:
                with pytest.raises(course_generation_jobs.CourseEngineError, match="INTERRUPTED"):
                    await course_generation_jobs._running(db, claim)
            await course_generation_jobs._fail(sessions, claim, "ENGINE_REJECTED_OUTPUT")
            async with sessions.begin() as db:
                latest = await db.get(CourseGenerationJob, job_id)
                assert latest.state == "running"
                assert latest.failure_code is None
                assert latest.deadline_at != claim.deadline_at
                await db.delete(latest)

        dbwork(exercise)
    finally:
        client.close()


@pytest.mark.parametrize(
    ("kind", "change_during_render"),
    [("account", False), ("guest", False), ("legacy", False), ("guest", True), ("legacy", True)],
)
def test_legacy_handout_dispatch_requires_account(setup, monkeypatch, kind, change_during_render):
    adapter, _ = setup
    # Avoid lifespan workers so the test controls when the queue can be claimed.
    with closing(TestClient(app, base_url="https://testserver")) as client:
        created = submit(client, account(client))
        assert created.status_code == 202, created.text
        job_id = UUID(created.json()["job_id"])
        owner = UUID(client.get("/api/auth/me").json()["id"])

    async def work(sessions):
        async def change_identity():
            async with sessions.begin() as db:
                user = await db.get(User, owner)
                user.kind, user.is_guest = kind, True
                user.identifier = user.identifier_key = user.password_hash = None

        async def read_handout():
            async with sessions() as db:
                job = await db.get(CourseGenerationJob, job_id)
                return job.progress["handout"]

        renders = []
        render = course_handouts.render

        async def track_render(job):
            renders.append(job.id)
            if change_during_render:
                await change_identity()
            return await render(job)

        try:
            async with sessions.begin() as db:
                claim = await course_generation_jobs._claim(db)
                assert claim.id == job_id
            await course_generation_jobs._execute(sessions, claim)
            queued = await read_handout()
            assert queued["status"] == "queued" and not adapter.handout_calls

            if kind != "account" and not change_during_render:
                await change_identity()
            monkeypatch.setattr(course_handouts, "render", track_render)
            assert await course_handouts.dispatch(sessions) is (kind == "account")
            assert len(adapter.handout_calls) == int(kind == "account")
            assert renders == ([job_id] if kind == "account" or change_during_render else [])
            handout = await read_handout()
            if kind == "account":
                assert handout["status"] == "ready" and handout["calls"] == 1
            else:
                assert handout == queued
        finally:
            async with sessions.begin() as db:
                await db.execute(delete(User).where(User.id == owner))

    dbwork(work)


def test_handout_first_survives_classroom_failure_and_reopen(setup):
    adapter, _ = setup
    adapter.pause = "scene-content"
    adapter.failure = "engine"
    with TestClient(app, base_url="https://testserver") as client:
        headers = account(client)
        job = submit(client, headers).headers["Location"]
        path = job + "/handout"
        ready = wait_for(client, path, lambda b: b["status"] == "ready")
        assert ready["draft"]["core"][0]["title"] == SLIDE
        assert client.get(job).json()["status"] == "running"
        assert adapter.handout_calls[0]["goal"] == GOAL
        adapter.release.set()
        wait_for(client, job, lambda j: j["status"] == "failed")
        assert client.get(path).json() == ready
        with TestClient(app, base_url="https://testserver") as other:
            assert other.get(path).status_code == 401
            assert other.post(path + "/retry", headers=account(other)).status_code == 404
            assert other.get(path).status_code == 404
        cookies = dict(client.cookies)
    with TestClient(app, base_url="https://testserver", cookies=cookies) as client:
        assert client.get(path).json() == ready
        adapter.call_offset = -1
        adapter.failure = ""
        assert client.post(job + "/resume", headers=headers).status_code == 202
        wait_for(client, job, lambda j: j["status"] == "succeeded")
        assert client.get(path).json() == ready
        assert len(adapter.handout_calls) == 1


def test_handout_retry_after_publication_is_single_flight(setup, caplog):
    adapter, _ = setup
    adapter.handout_pause = adapter.handout_failure = True
    with TestClient(app, base_url="https://testserver") as client:
        headers = account(client)
        job = submit(client, headers).headers["Location"]
        path = job + "/handout"
        wait_for(client, job, lambda j: j["status"] == "succeeded")
        wait_for(client, path, lambda h: h["status"] == "running")
        adapter.handout_release.set()
        failed = wait_for(client, path, lambda h: h["status"] == "failed")
        assert failed["error"] == "DRAFT_STRUCTURE"
        assert client.post(path + "/retry").status_code == 403
        adapter.handout_failure = False
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = pool.map(lambda _: client.post(path + "/retry", headers=headers), range(2))
            assert all(r.status_code == 202 for r in replies)
        ready = wait_for(client, path, lambda h: h["status"] == "ready")
        assert ready["calls_used"] == len(adapter.handout_calls) == 2
        assert len(adapter.calls) == 3
        assert client.post(path + "/retry", headers=headers).json() == ready

    async def usage(sessions):
        async with sessions() as db:
            row = await db.scalar(select(CourseGenerationJob).where(
                CourseGenerationJob.course_id == UUID(ready["course_id"])))
            return row.progress["handout"]

    record = dbwork(usage)
    assert (record["input_tokens"], record["output_tokens"]) == (34, 18)
    first, last = usage_events(caplog, "handout")
    retry, = usage_events(caplog, "handout_retry")
    assert first["reason"] == retry["original_failure"] == "DRAFT_STRUCTURE"
    assert retry["outcome"] == "accepted" and retry["handout_calls"] == 1
    assert last["attempt"] == last["handout_calls"] == 2 and last["classroom_calls"] == 3
    assert last["handout_prompt_bytes"] == record["bytes"]
    assert (last["handout_input_tokens"], last["handout_output_tokens"]) == (34, 18)
    assert record["bytes"] > 0 and record["template_digest"] and record["input_digest"]


def test_handout_preserves_classroom_budget(setup, monkeypatch, caplog):
    adapter, _ = setup
    monkeypatch.setenv("EDUMIND_OM_MAX_MODEL_CALLS", "3")
    with TestClient(app, base_url="https://testserver") as client:
        path = submit(client, account(client)).headers["Location"]
        wait_for(client, path, lambda j: j["status"] == "succeeded")
        branch = wait_for(client, path + "/handout", lambda b: b["status"] == "failed")
        assert branch["error"] == "BUDGET"
        assert not adapter.handout_calls and len(adapter.calls) == 3
        event, = usage_events(caplog, "handout")
        assert event["reason"] == "CALL_BUDGET" and event["combined_call_gap"] == 1
        assert event["handout_calls"] == event["handout_prompt_bytes"] == 0


def test_unknown_handout_is_not_replayed_on_restart(setup):
    adapter, _ = setup
    adapter.handout_pause = True
    with TestClient(app, base_url="https://testserver") as client:
        path = submit(client, account(client)).headers["Location"]
        wait_for(client, path, lambda j: j["status"] == "succeeded")
        wait_for(client, path + "/handout", lambda h: h["status"] == "running")
        cookies = dict(client.cookies)
    with TestClient(app, base_url="https://testserver", cookies=cookies) as client:
        state = client.get(path + "/handout").json()
        assert state["error"] == "UNKNOWN_RESULT"
        assert state["calls_used"] == len(adapter.handout_calls) == 1
        assert client.get(path).json()["status"] == "succeeded"

    # After verifying restart behavior, settle this fake request so it cannot
    # occupy a shared provider slot in subsequent tests using the same database.
    async def settle_fixture(sessions):
        from app.services.course_step_settlement import TerminalReceipt, settle_dispatch
        from app.services.course_step_store import one

        async with sessions.begin() as db:
            loss = await one(db, """
                SELECT r.attempt_id, r.reserved_bytes
                FROM om_legacy_dispatches l JOIN om_run_settlements r USING (attempt_id)
                JOIN om_course_jobs j ON j.id=l.job_id
                WHERE j.course_id=:course AND l.branch='handout' AND r.dispatch_state='unknown'
            """, course=UUID(path.rsplit("/", 1)[-1]))
            if loss is not None:
                await settle_dispatch(
                    db, loss["attempt_id"], TerminalReceipt(
                        "provider_terminal", 1, loss["reserved_bytes"], 26,
                    ),
                )

    dbwork(settle_fixture)


def test_shared_branch_limits_include_prior_attempt_bytes():
    progress = {"call_limit": 20, "prompt_byte_limit": 10000,
                "handout": {"calls": 1, "bytes": 4000}}
    assert course_generation_jobs._effective_limits(progress) == (19, 6000)


def test_bad_handout_references_and_duplicate_keys():
    from app.services.course_handouts import validate_draft

    with pytest.raises(ValueError, match="Duplicate"):
        validate_draft('{"summary":"a","summary":"b"}', [])
    draft = {"version": "edumind.course-handout.v1", "summary": "a",
             "reflection": {"question": "a", "hint": "b", "analysis": "c"},
             "core": [{"title": "t", "paragraphs": ["p"], "outlineIds": ["x"]}],
             "cases": [{"outlineId": "y", "question": "q"}], "reading": []}
    with pytest.raises(ValueError, match="case mapping"):
        validate_draft(json.dumps(draft), [{"id": "x", "order": 1, "type": "slide"}])


def test_truncated_handout_waits_for_manual_retry_then_repairs(setup, monkeypatch, caplog):
    adapter, _ = setup
    generate = adapter.generate_text

    async def respond(request):
        result = await generate(request)
        if "edumind.course-handout.v1" not in request.messages[0].content:
            return result
        if len(adapter.handout_calls) == 1:
            raise ProviderError(
                ProviderErrorCode.INVALID_OUTPUT,
                output_failure_reason=OutputFailureReason.OUTPUT_TOKEN_LIMIT,
                usage=result.usage,
            )
        return TextResult("讲义\n```json\n" + result.text[:-1] + ",}\n```", "fixed", result.usage)

    monkeypatch.setattr(adapter, "generate_text", respond)
    with TestClient(app, base_url="https://testserver") as client:
        headers = account(client)
        job = submit(client, headers).headers["Location"]
        path = job + "/handout"
        failed = wait_for(client, path, lambda h: h["status"] == "failed")
        assert failed["error"] == "OUTPUT_TRUNCATED"
        assert "reason=OUTPUT_TOKEN_LIMIT" in caplog.text
        complete = wait_for(client, job, lambda j: j["status"] == "succeeded")
        assert client.get(path).json() == failed
        assert len(adapter.handout_calls) == 1
        assert client.post(path + "/retry", headers=headers).status_code == 202
        ready = wait_for(client, path, lambda h: h["status"] == "ready")
        assert ready["course_id"] == failed["course_id"]
        assert ready["calls_used"] == len(adapter.handout_calls) == 2
        assert ready["draft"]["core"][0]["title"] == SLIDE
        updated = client.get(job).json()
        # The public shared budget now includes the independent handout retry.
        before, after = complete.pop("budget"), updated.pop("budget")
        assert updated == complete
        assert after["handout_calls"] == before["handout_calls"] + 1
        assert after["remaining_calls"] == before["remaining_calls"] - 1
        assert after["classroom_calls"] == before["classroom_calls"] == 3
        assert after["handout_prompt_bytes"] > before["handout_prompt_bytes"]
        assert len(adapter.calls) == 3


@pytest.mark.parametrize(("failure", "reason", "position"), [
    ("missing-columns", "TABLE_MISSING_COLUMNS", {"element": 2, "row": 1}),
    ("duplicate-cell", "DUPLICATE_CELL_ID", {"element": 2, "row": 1, "cell": 2}),
    ("invalid-action", "INVALID_ACTION_TARGET", {"action": 1}),
    ("wrong-binding", "SCENE_BINDING", {"field": "stageId"}),
])
def test_playback_diagnostic_is_private_and_persisted(setup, monkeypatch, caplog, failure,
                                                       reason, position):
    adapter, _ = setup
    adapter.scene_types = ["slide"] * 3
    adapter.failure, adapter.fail_at = failure, 2
    if failure == "wrong-binding":
        original = course_generation_jobs.run_engine

        async def wrong_binding(goal, course_id, ask, plan, record, **kwargs):
            async def swapped(scene):
                if scene["order"] == 2:
                    scene["stageId"] = str(uuid4())
                await record(scene)
            await original(goal, course_id, ask, plan, swapped, **kwargs)

        monkeypatch.setattr(course_generation_jobs, "run_engine", wrong_binding)
    with TestClient(app, base_url="https://testserver") as client:
        headers = account(client)
        path = submit(client, headers).headers["Location"]
        failed = wait_for(client, path, lambda job: job["status"] in TERMINAL)
        assert failed["status"] == "failed" and failed["progress"]["completed"] == 1
        assert failed["progress"]["scene_order"] == 2
        diagnostic = failed["diagnostic"]
        assert diagnostic["reason"] == reason
        assert all(diagnostic[key] == value for key, value in position.items())
        assert "REJECTED_PRIVATE" not in json.dumps(failed)
        assert "REJECTED_PRIVATE" not in caplog.text and reason in caplog.text
        calls = list(adapter.calls)
        with TestClient(app, base_url="https://testserver", cookies=dict(client.cookies)) as reader:
            projection = reader.get(path + "/classroom").json()
            assert projection["job"]["diagnostic"] == diagnostic
            assert len(projection["classroom"]["scenes"]) == 1
            assert reader.get(URL).json()[0]["diagnostic"] == diagnostic
        with TestClient(app, base_url="https://testserver") as stranger:
            account(stranger)
            assert stranger.get(path + "/classroom").status_code == 404
        assert adapter.calls == calls


@pytest.mark.parametrize(("stop", "length", "repeat"), [(4, 5, True), (9, 10, False)])
def test_diagnostic_repairs_only_the_failed_scene(setup, stop, length, repeat):
    adapter, _ = setup
    adapter.scene_types = ["slide"] * (length - 1) + ["quiz"]
    adapter.fail_at = stop
    adapter.failure = "missing-columns"
    with TestClient(app, base_url="https://testserver") as client:
        headers = account(client)
        path = submit(client, headers).headers["Location"]
        failed = wait_for(client, path, lambda job: job["status"] == "failed")
        assert failed["progress"]["completed"] == stop - 1
        assert failed["diagnostic"]["reason"] == "TABLE_MISSING_COLUMNS"
        assert failed["resume_available"]
        saved = client.get(path + "/classroom").json()["classroom"]
        handout = wait_for(client, path + "/handout", lambda job: job["status"] == "ready")
        assert len(adapter.handout_calls) == 1
        initial_calls = 1 + 2 * stop
        assert len(adapter.calls) == initial_calls

        def resume(failure, expected_state):
            previous_calls = len(adapter.calls)
            adapter.failure = failure
            adapter.call_offset = 2 * (stop - 1) + 1 - previous_calls
            keys = {**headers, "Idempotency-Key": str(uuid4())}
            assert client.post(path + "/resume", headers=keys).status_code == 202
            assert client.post(path + "/resume", headers=keys).status_code == 200
            result = wait_for(client, path, lambda job: job["status"] in TERMINAL)
            assert result["status"] == expected_state, result
            assert result["job_id"] == failed["job_id"]
            assert result["course_id"] == failed["course_id"]
            projection = client.get(path + "/classroom").json()["classroom"]
            assert projection["scenes"][:stop - 1] == saved["scenes"]
            assert projection["outlines"] == saved["outlines"]
            assert client.get(path + "/handout").json() == handout
            assert len(adapter.handout_calls) == 1
            prompts = adapter.scene_prompts[previous_calls:]
            assert adapter.calls[previous_calls:previous_calls + 2] == [
                "scene-content", "scene-actions",
            ]
            assert CAPTION in prompts[1][1]
            assert "REJECTED_PRIVATE" not in prompts[0][1]
            assert all("Repair this scene" not in user for _, user in prompts[1:])
            return result, prompts[0][1]

        if repeat:
            latest, message = resume("duplicate-cell", "failed")
            assert "TABLE_MISSING_COLUMNS" in message
            assert latest["diagnostic"]["reason"] == "DUPLICATE_CELL_ID"
            assert latest["progress"]["completed"] == stop - 1
            assert latest["progress"]["calls_used"] == initial_calls + 2

        done, message = resume("", "succeeded")
        assert ("DUPLICATE_CELL_ID" if repeat else "TABLE_MISSING_COLUMNS") in message
        assert len(client.get(path + "/classroom").json()["classroom"]["scenes"]) == length
        expected = initial_calls + 2 * int(repeat) + 2 * (length - stop + 1)
        assert done["progress"]["calls_used"] == expected
        assert done["diagnostic"] is None and not done["resume_available"]


def test_historical_artifact_failure_does_not_guess_repair(setup):
    adapter, _ = setup
    adapter.scene_types = ["slide", "slide", "quiz"]
    adapter.failure, adapter.fail_at = "missing-columns", 2
    with TestClient(app, base_url="https://testserver") as client:
        headers = account(client)
        path = submit(client, headers).headers["Location"]
        failed = wait_for(client, path, lambda job: job["status"] == "failed")

        async def remove_diagnostic(sessions):
            async with sessions.begin() as db:
                job = await db.get(CourseGenerationJob, UUID(failed["job_id"]))
                job.progress = {key: value for key, value in job.progress.items()
                                if key != "diagnostic"}

        dbwork(remove_diagnostic)
        adapter.failure = ""
        adapter.call_offset = -2
        count = len(adapter.calls)
        assert client.post(path + "/resume", headers=headers).status_code == 202
        done = wait_for(client, path, lambda job: job["status"] == "succeeded")
        assert done["progress"]["completed"] == 3
        assert all("Repair this scene" not in user for _, user in adapter.scene_prompts[count:])


def test_action_repair_targets_actions_of_same_scene(setup):
    adapter, _ = setup
    adapter.scene_types = ["slide", "slide", "quiz"]
    adapter.failure, adapter.fail_at = "invalid-action", 2
    with TestClient(app, base_url="https://testserver") as client:
        headers = account(client)
        path = submit(client, headers).headers["Location"]
        failed = wait_for(client, path, lambda job: job["status"] == "failed")
        assert failed["diagnostic"]["reason"] == "INVALID_ACTION_TARGET"
        count = len(adapter.calls)
        adapter.failure, adapter.call_offset = "", -2
        assert client.post(path + "/resume", headers=headers).status_code == 202
        done = wait_for(client, path, lambda job: job["status"] == "succeeded")
        assert done["progress"]["completed"] == 3
        prompts = adapter.scene_prompts[count:]
        assert "INVALID_ACTION_TARGET" in prompts[1][1]
        for i in (0, 2, 3):
            assert "Repair this scene" not in prompts[i][1]


@pytest.mark.parametrize("limit", [23, 24, 25])
def test_shared_budget_matches_classroom_and_handout_commands(setup, monkeypatch, limit, caplog):
    adapter, _ = setup
    adapter.scene_types = ["slide"] * 9 + ["quiz"]
    adapter.fail_at, adapter.failure, adapter.handout_failure = 9, "missing-columns", True
    monkeypatch.setenv("EDUMIND_OM_MAX_MODEL_CALLS", str(limit))
    # Reserve the initial handout while the classroom still has its initial
    # budget, independently of the relative speed of Node and the handout worker.
    adapter.pause, adapter.pause_order = "scene-content", 1
    with TestClient(app, base_url="https://testserver") as client:
        headers = account(client)
        path = submit(client, headers).headers["Location"]
        try:
            handout = wait_for(client, path + "/handout", lambda job: job["status"] == "failed")
        finally:
            adapter.release.set()
        wait_for(client, path, lambda job: job["status"] == "failed")
        failed = client.get(path).json()
        handout = client.get(path + "/handout").json()
        budget = failed["budget"]
        assert budget["call_limit"] == limit
        assert budget["classroom_calls"] == 19 and budget["handout_calls"] == 1
        assert budget["remaining_calls"] == limit - 20
        assert budget["classroom_minimum_calls"] == 4 and budget["handout_minimum_calls"] == 1
        assert failed["resume_available"] == (limit >= 24)
        assert handout["retry_available"] == (limit == 25)
        assert len(client.get(path + "/classroom").json()["classroom"]["scenes"]) == 8
        assert client.get(path).json() == failed
        assert len(adapter.calls) == 19 and len(adapter.handout_calls) == 1
        if limit < 24:
            assert failed["resume_blocker"] == "CALL_BUDGET"
            assert client.post(path + "/resume", headers=headers).status_code == 409
        if limit < 25:
            assert handout["retry_blocker"] == "CALL_BUDGET"
            assert client.post(path + "/handout/retry", headers=headers).status_code == 409
        preflight, = usage_events(caplog, "preflight")
        assert preflight["classroom_calls"] == 1 and preflight["classroom_minimum_calls"] == 20
        failure, = usage_events(caplog, "classroom")
        assert failure["reason"] == failed["error_code"]
        assert failure["course_id"] == failed["course_id"]
        assert all(failure[key] == value for key, value in budget.items())
        if limit < 25:
            refusal, = usage_events(caplog, "handout_retry")
            assert refusal["reason"] == "CALL_BUDGET" and refusal["combined_call_gap"] == 25 - limit
        if limit == 23:
            denied, = usage_events(caplog, "resume")
            assert denied["reason"] == "CALL_BUDGET" and denied["classroom_call_gap"] == 1
            assert denied["original_failure"] == failed["error_code"]
            assert client.get(path).json() == failed
            assert len(adapter.calls) == 19 and len(adapter.handout_calls) == 1
            return

        adapter.failure, adapter.call_offset, adapter.handout_failure = "", -2, False
        adapter.pause = "scene-content"
        adapter.pause_order = 9
        adapter.release.clear()
        keys = {**headers, "Idempotency-Key": "resume-budget"}
        with ThreadPoolExecutor(3) as pool:
            tasks = [
                pool.submit(client.post, path + "/resume", headers=keys),
                pool.submit(client.post, path + "/resume", headers=keys),
            ]
            if limit == 25:
                tasks.append(pool.submit(client.post, path + "/handout/retry", headers=headers))
            statuses = [future.result().status_code for future in tasks]
        assert sorted(statuses[:2]) == [200, 202]
        if limit == 25:
            assert statuses[2] == 202
        adapter.release.set()
        complete = wait_for(client, path, lambda job: job["status"] == "succeeded")
        if limit == 25:
            wait_for(client, path + "/handout", lambda job: job["status"] == "ready")
        complete = client.get(path).json()
        accepted, = usage_events(caplog, "resume")
        assert accepted["attempt"] == 2 and accepted["outcome"] == "accepted"
        assert accepted["classroom_calls"] == 19 and accepted["classroom_call_gap"] == 0
        assert accepted["original_failure"] == failed["error_code"]
        _, success = usage_events(caplog, "classroom")
        assert success["classroom_calls"] == 23 and success["attempt"] == 2
        assert complete["budget"]["remaining_calls"] == 0
        assert complete["budget"]["classroom_minimum_calls"] == 0
        assert complete["budget"]["classroom_calls"] == len(adapter.calls) == 23
        assert complete["budget"]["handout_calls"] == len(adapter.handout_calls) == limit - 23


def test_resume_input_budget_message(setup, monkeypatch):
    adapter, _ = setup
    adapter.scene_types = ["slide", "slide", "quiz"]
    adapter.failure, adapter.fail_at = "missing-columns", 2
    with TestClient(app, base_url="https://testserver") as client:
        headers = account(client)
        path = submit(client, headers).headers["Location"]
        wait_for(client, path, lambda job: job["status"] == "failed")
        wait_for(client, path + "/handout", lambda job: job["status"] == "ready")
        failed = client.get(path).json()
        budget = failed["budget"]
        consumed = budget["classroom_prompt_bytes"] + budget["handout_prompt_bytes"]
        monkeypatch.setenv("EDUMIND_OM_MAX_PROMPT_BYTES", str(consumed))
        blocked = client.get(path).json()
        assert blocked["budget"]["remaining_prompt_bytes"] == 0
        assert blocked["resume_blocker"] == "INPUT_BUDGET" and not blocked["resume_available"]
        assert client.post(path + "/resume", headers=headers).status_code == 409
        assert len(adapter.calls) == 5


def test_widget_failure_diagnostics_and_same_scene_action_repair(setup, caplog):
    from html import unescape

    adapter, _ = setup
    configure_widget_repair(adapter)
    with TestClient(app, base_url="https://testserver") as client:
        headers = account(client)
        path = submit(client, headers).headers["Location"]
        failed = wait_for(client, path, lambda job: job["status"] == "failed")
        saved = client.get(path + "/classroom").json()["classroom"]
        handout = wait_for(client, path + "/handout", lambda job: job["status"] == "ready")
        assert len(saved["scenes"]) == 1 and len(adapter.calls) == 5
        cells = saved["scenes"][0]["content"]["canvas"]["elements"][1]["data"]
        assert [unescape(row[0]["text"]) for row in cells] == COMPARISON_VALUES
        assert failed["diagnostic"]["reason"] == "INVALID_ACTION_TARGET"
        assert failed["diagnostic"]["action_type"] == "widget_highlight"
        assert failed["diagnostic"]["field"] == "target" and failed["diagnostic"]["action"] == 1
        for error, expected, reason in [
            ("widget-state", "failed", "INVALID_ACTION_TARGET"),
            ("", "succeeded", "INVALID_ACTION_STATE"),
        ]:
            count = len(adapter.calls)
            adapter.failure = error
            adapter.call_offset = 3 - count
            key = {**headers, "Idempotency-Key": str(uuid4())}
            assert client.post(path + "/resume", headers=key).status_code == 202
            assert client.post(path + "/resume", headers=key).status_code == 200
            done = wait_for(client, path, lambda job: job["status"] in TERMINAL)
            assert done["status"] == expected, done
            prompts = adapter.scene_prompts[count:]
            assert reason in prompts[1][1]
            assert all("Repair this scene" not in user
                       for i, (_, user) in enumerate(prompts) if i != 1)
            assert all("REJECTED_PRIVATE" not in user for _, user in prompts)
            current = client.get(path + "/classroom").json()
            assert current["job"]["job_id"] == failed["job_id"]
            assert current["classroom"]["scenes"][:1] == saved["scenes"]
            assert current["classroom"]["outlines"] == saved["outlines"]
            assert client.get(path + "/handout").json() == handout
            assert "REJECTED_PRIVATE" not in json.dumps(current)
            assert "REJECTED_PRIVATE" not in caplog.text
            if error:
                diagnostic = done["diagnostic"]
                assert diagnostic["reason"] == "INVALID_ACTION_STATE"
                assert diagnostic["field"] == "state" and diagnostic["action"] == 2
                assert diagnostic["action_type"] == "widget_setState"
                assert client.get(path).json()["diagnostic"] == diagnostic
            else:
                assert len(current["classroom"]["scenes"]) == 3
                assert done["diagnostic"] is None
        assert len(adapter.calls) == 11 and len(adapter.handout_calls) == 1

        with TestClient(
            app, base_url="https://testserver", cookies=dict(client.cookies)
        ) as reopened:
            assert reopened.get(path + "/classroom").json() == current
        with TestClient(app, base_url="https://testserver") as other:
            account(other)
            assert other.get(path + "/classroom").status_code == 404


@pytest.mark.parametrize("token", ["1.0000000000000001", "1e-400", "9007199254740993"])
def test_table_precision_diagnostic_is_saved_before_action_dispatch(setup, monkeypatch, token):
    adapter, _ = setup
    adapter.scene_types = ["slide", "slide", "quiz"]
    generate = adapter.generate_text

    async def reply(request):
        answer = await generate(request)
        if len(adapter.calls) == 4 and adapter.calls[-1] == "scene-content":
            data = json.loads(answer.text)
            data["elements"].append({
                "id": "table", "type": "table", "left": 50, "top": 150,
                "width": 700, "height": 300, "colWidths": [1],
                "data": [[{"id": "cell", "text": "RAW_TOKEN"}]],
                "outline": {"width": 1, "style": "solid", "color": "#333"},
            })
            return TextResult(json.dumps(data).replace('"RAW_TOKEN"', token), "fixed", answer.usage)
        return answer

    monkeypatch.setattr(adapter, "generate_text", reply)
    with TestClient(app, base_url="https://testserver") as client:
        headers = account(client)
        path = submit(client, headers).headers["Location"]
        failed = wait_for(client, path, lambda job: job["status"] == "failed")
        assert failed["stage"] == "scene-content"
        assert failed["progress"]["completed"] == 1
        assert failed["diagnostic"]["reason"] == "TABLE_NUMBER_PRECISION"
        assert failed["diagnostic"]["field"] == "text"
        for key, value in {"element": 2, "row": 1, "cell": 1}.items():
            assert failed["diagnostic"][key] == value
        assert len(adapter.calls) == 4 and token not in json.dumps(failed["diagnostic"])
        initial = client.get(path + "/classroom").json()["classroom"]
        adapter.call_offset = -1
        assert client.post(path + "/resume", headers=headers).status_code == 202
        done = wait_for(client, path, lambda job: job["status"] == "succeeded")
        assert done["progress"]["completed"] == 3
        final = client.get(path + "/classroom").json()["classroom"]
        assert final["scenes"][:1] == initial["scenes"]
        assert "TABLE_NUMBER_PRECISION" in adapter.scene_prompts[4][1]
        assert all("Repair this scene" not in user for _, user in adapter.scene_prompts[5:])


@pytest.mark.parametrize(
    "enabled, selected", [(False, False), (False, True), (True, False), (True, True)]
)
def test_skill_mode_requires_both_gates(setup, monkeypatch, enabled, selected):
    adapter, builds = setup
    monkeypatch.setenv("EDUMIND_OM_ENABLE_PROCEDURAL_SKILL", "1" if enabled else "0")

    # Keep this test at the actual HTTP reservation boundary.
    async def no_claim(db):
        return None

    monkeypatch.setattr(course_generation_jobs, "_claim", no_claim)
    with TestClient(app, base_url="https://testserver") as client:
        assert bool(client.get("/api/runtime").json().get("procedural_skill_available")) == enabled
        headers = account(client)
        result = client.post(
            URL, headers=headers, json={"goal": GOAL, "task_engine_mode": selected}
        )
        if selected and not enabled:
            assert result.status_code == 409
            assert result.json()["code"] == "SKILL_DISABLED"
        else:
            assert result.status_code == 202
            assert result.json()["task_engine_mode"] is selected
            repeated = client.post(
                URL, headers=headers, json={"goal": GOAL, "task_engine_mode": selected}
            )
            assert repeated.status_code == 200
            if enabled:
                conflict = client.post(
                    URL, headers=headers, json={"goal": GOAL, "task_engine_mode": not selected}
                )
                assert conflict.status_code == 409

            async def cleanup(sessions):
                async with sessions.begin() as db:
                    await db.execute(
                        delete(CourseGenerationJob).where(
                            CourseGenerationJob.id == UUID(result.json()["job_id"])
                        )
                    )

            dbwork(cleanup)
    assert not builds and not adapter.calls


def prepare_step_fixture(client, headers, adapter, *, automatic=True,
                         step_trial=None, goal=GOAL, task_engine_mode=False, step_handout=False):
    from app.services.course_step_store import JobScope
    from app.services.course_step_worker import LimitedStepWorker, provision_isolated_job

    created = client.post(URL, headers={**headers, "X-Course-Protocol": "2"}, json={
        "goal": goal, "task_engine_mode": task_engine_mode,
    })
    assert created.status_code == 202, created.json()
    assert created.json()["scheduler_version"] == 1
    course = created.json()["course_id"]
    owner = client.get("/api/auth/session").json()["user"]["id"]
    scope = JobScope(UUID(owner), UUID(created.json()["job_id"]))

    async def provision(sessions):
        async with sessions.begin() as db:
            return await provision_isolated_job(
                db, scope, automatic_retries=automatic, step_trial=step_trial,
                step_handout=step_handout,
            )

    auth = dbwork(provision)

    def run(branch="classroom"):
        async def work(sessions):
            return await LimitedStepWorker(sessions, auth, adapter.generate_text).run(branch)

        return dbwork(work)

    return course, scope, auth, run


def test_isolated_step_worker_persists_ninth_content_and_teachable_prefix(setup):
    adapter, _ = setup
    adapter.scene_types = ["slide"] * 10
    adapter.fail_at = 9
    adapter.failure = "invalid-action"
    client = TestClient(app, base_url="https://testserver")
    course, scope, auth, run = prepare_step_fixture(
        client, account(client), adapter, automatic=False
    )
    assert run()
    path = f"{URL}/{course}"
    view = client.get(path + "/classroom", headers={"X-Course-Protocol": "2"}).json()
    job = view["job"]
    assert job["status"] == "failed" and job["policy"] == "limited", job
    assert job["progress"]["completed"] == 8 and job["progress"]["scene_order"] == 9, job
    assert job["progress"]["calls_used"] == 19 and job["progress"]["call_limit"] == 25
    assert len(view["classroom"]["scenes"]) == 8
    assert job["diagnostic"]["reason"] == "INVALID_ACTION_TARGET"
    assert "REJECTED_PRIVATE_TARGET" not in json.dumps(view)
    assert not client.get(f"/api/free-courses/{course}").is_success
    assert run("handout")
    handout = client.get(path + "/handout", headers={"X-Course-Protocol": "2"}).json()
    assert handout["status"] == "ready" and handout["calls_used"] == 1, handout

    async def checkpoints(sessions):
        from app.services.course_step_store import one, query

        async with sessions() as db:
            steps = (await query(db, """
                SELECT s.kind, s.state, a.digest, a.body FROM om_run_steps s
                LEFT JOIN om_run_artifacts a ON s.accepted_artifact=a.id
                WHERE s.owner_id=:owner AND s.job_id=:job AND s.scene_order=9
                ORDER BY s.kind
            """, **scope.params())).mappings().all()
            assert [(s["kind"], s["state"]) for s in steps] == [
                ("actions", "paused"), ("content", "accepted"),
            ]
            target = steps[1]["body"]["content"]["elements"][0]["id"]
            assert target in adapter.scene_prompts[18][1]
            assert len(steps[1]["digest"]) == 64
            assert await one(db, """
                SELECT used_calls, reserved_calls FROM om_run_grants WHERE id=:grant
            """, grant=auth.grant) == {"used_calls": 20, "reserved_calls": 0}

    dbwork(checkpoints)


@pytest.mark.parametrize("unknown", [False, True])
def test_step_worker_publishes_all_scenes_or_isolates_unknown(setup, unknown):
    adapter, _ = setup
    adapter.scene_types = ["slide", "quiz"]
    if unknown:
        adapter.fail_at = 1
        adapter.failure = "timeout"
    client = TestClient(app, base_url="https://testserver")
    course, _, auth, run = prepare_step_fixture(client, account(client), adapter)
    assert run()
    path = f"{URL}/{course}"
    headers = {"X-Course-Protocol": "2"}
    view = client.get(path + "/classroom", headers=headers).json()
    if unknown:
        assert view["job"]["error_code"] == "UNKNOWN_RESULT"
        assert not view["job"]["resume_available"]
        assert view["classroom"]["scenes"] == []
        assert not run()
        assert run("handout")
        assert adapter.handout_calls == []
        assert client.get(path + "/handout", headers=headers).json()["status"] == "failed"

        async def reserved(sessions):
            from app.services.course_step_store import one

            async with sessions() as db:
                receipt = await one(db, """
                    SELECT dispatch_state, released_at, settled_at
                    FROM om_run_settlements WHERE grant_id=:grant AND dispatch_state='unknown'
                """, grant=auth.grant)
                assert receipt == {"dispatch_state": "unknown", "released_at": None,
                                   "settled_at": None}

        dbwork(reserved)
    else:
        assert view["job"]["status"] == "succeeded", view["job"]
        assert len(view["classroom"]["scenes"]) == 2
        assert adapter.calls == ["outline", "scene-content", "scene-actions",
                                 "scene-content", "scene-actions"]
        assert client.get(f"/api/free-courses/{course}").json()["course_id"] == course
        assert not run()


def step_resume(client, course, session_headers, revision, action="resume"):
    return client.post(f"{URL}/{course}/{action}", headers={
        **session_headers, "X-Course-Protocol": "2", "X-Course-Revision": str(revision),
    })


def test_step_resume_rebuilds_only_ninth_action_and_keeps_course_identity(setup):
    adapter, _ = setup
    adapter.scene_types = ["slide"] * 10
    adapter.fail_at, adapter.failure = 9, "invalid-action"
    client = TestClient(app, base_url="https://testserver")
    session = account(client)
    course, scope, _, run = prepare_step_fixture(client, session, adapter, automatic=False)
    headers = {"X-Course-Protocol": "2"}
    path = f"{URL}/{course}/classroom"
    assert run()
    assert run("handout")
    before = client.get(path, headers=headers).json()
    original_handout = client.get(f"{URL}/{course}/handout", headers=headers).json()
    action_prompt = adapter.scene_prompts[-1][1]
    ninth_target = re.search(r'- id: "([^"]+)"', action_prompt).group(1)

    async def content_record(sessions):
        from app.services.course_step_store import one

        async with sessions() as db:
            return await one(db, """
                SELECT a.id, a.digest FROM om_run_steps s
                JOIN om_run_artifacts a ON s.accepted_artifact=a.id
                WHERE s.owner_id=:owner AND s.job_id=:job
                  AND s.kind='content' AND s.scene_order=9
            """, **scope.params())

    saved_content = dbwork(content_record)
    rev = before["job"]["revision"]
    assert before["job"]["resume_available"]
    assert client.post(f"{URL}/{course}/resume", headers=session).status_code == 409
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(step_resume, client, course, session, rev)
        same = pool.submit(step_resume, client, course, session, rev)
    assert {first.result().status_code, same.result().status_code} == {200, 202}
    competing = step_resume(client, course, {**session, "Idempotency-Key": str(uuid4())}, rev)
    assert competing.status_code == 409
    assert competing.json()["code"] == "COURSE_REVISION_CONFLICT"
    assert len(adapter.calls) == 19
    adapter.failure = ""
    adapter.call_offset = -1
    assert run()
    after = client.get(path, headers=headers).json()
    assert after["job"]["status"] == "succeeded", after["job"]
    assert after["job"]["job_id"] == before["job"]["job_id"]
    assert after["job"]["course_id"] == course
    assert after["classroom"]["scenes"][:8] == before["classroom"]["scenes"]
    assert len(after["classroom"]["scenes"]) == 10
    assert after["classroom"]["scenes"][8]["actions"][0]["elementId"] == ninth_target
    assert dbwork(content_record) == saved_content
    repaired = adapter.scene_prompts[19][1]
    assert repaired.startswith(action_prompt) and "INVALID_ACTION_TARGET" in repaired
    assert client.get(f"{URL}/{course}/handout", headers=headers).json() == original_handout
    assert adapter.calls[19:] == ["scene-actions", "scene-content", "scene-actions"]
    replay = step_resume(client, course, session, rev)
    assert replay.status_code == 200 and replay.json()["status"] == "succeeded"
    assert not run()


@pytest.mark.parametrize("fault", ["outline", "publish", "after_assembly", "content"])
def test_step_resume_restores_only_missing_work(setup, monkeypatch, fault):
    from app.services import course_step_worker as worker

    adapter, _ = setup
    adapter.scene_types = ["slide", "quiz"]
    client = TestClient(app, base_url="https://testserver")
    session = account(client)
    calls = []
    original_reply = adapter.generate_text
    original_publish = worker.save_generated_classroom
    original_commit = worker.LimitedStepWorker._commit

    async def reply(request):
        stage = request.messages[0].content.splitlines()[0]
        calls.append(stage)
        if len(calls) == 1 and fault == "outline":
            return TextResult("{}", "fixed-response", TokenUsage(19, 9))
        return await original_reply(request)

    attempted_publish = 0

    async def publish(*args, **kwargs):
        nonlocal attempted_publish
        await original_publish(*args, **kwargs)
        attempted_publish += 1
        if attempted_publish == 1 and fault == "publish":
            raise RuntimeError("isolated failure before commit")

    interrupted = False

    async def commit(self, lease, job, work, artifact, apply=None):
        nonlocal interrupted
        if work.kind == "assemble" and not interrupted and fault == "after_assembly":
            interrupted = True
            raise RuntimeError("isolated failure after writing a private assembly candidate")
        await original_commit(self, lease, job, work, artifact, apply)

    if fault == "content":
        adapter.fail_at, adapter.failure = 1, "engine"
    monkeypatch.setattr(adapter, "generate_text", reply)
    monkeypatch.setattr(worker, "save_generated_classroom", publish)
    monkeypatch.setattr(worker.LimitedStepWorker, "_commit", commit)
    course, scope, _, run = prepare_step_fixture(client, session, adapter, automatic=False)
    assert run()
    headers = {"X-Course-Protocol": "2"}
    before = client.get(f"{URL}/{course}/classroom", headers=headers).json()
    assert before["job"]["status"] == "failed", before["job"]
    assert before["job"]["resume_available"], before["job"]
    assert not client.get(f"/api/free-courses/{course}").is_success
    rev = before["job"]["revision"]
    if fault == "content":
        other_key = {**session, "Idempotency-Key": str(uuid4())}
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(step_resume, client, course, session, rev)
            distinct = pool.submit(step_resume, client, course, other_key, rev)
        commands = [(session, first.result()), (other_key, distinct.result())]
        assert {result.status_code for _, result in commands} == {202, 409}
        assert next(result for _, result in commands if result.status_code == 409).json()[
            "code"
        ] == "COURSE_REVISION_CONFLICT"
        session = next(key for key, result in commands if result.status_code == 202)
    else:
        queued = step_resume(client, course, session, rev)
        assert queued.status_code == 202, queued.json()
    adapter.failure = ""
    if fault == "content":
        adapter.call_offset = -1
    assert run()
    after = client.get(f"{URL}/{course}/classroom", headers=headers).json()
    assert after["job"]["status"] == "succeeded", after["job"]
    assert after["job"]["course_id"] == course and after["job"]["job_id"] == str(scope.job)
    assert len(after["classroom"]["scenes"]) == 2
    assert len(calls) == (6 if fault in {"content", "outline"} else 5)
    assert calls.count("# Scene Outline Generator") == (2 if fault == "outline" else 1)
    if fault == "publish":
        assert attempted_publish == 2
    if fault == "after_assembly":
        assert interrupted
    assert step_resume(client, course, session, rev).status_code == 200



def test_step_handout_retry_does_not_change_classroom_revision(setup):
    adapter, _ = setup
    adapter.handout_failure = True
    client = TestClient(app, base_url="https://testserver")
    session = account(client)
    course, _, _, run = prepare_step_fixture(client, session, adapter)
    assert run() and run("handout")
    headers = {"X-Course-Protocol": "2"}
    path = f"{URL}/{course}"
    before = client.get(path + "/classroom", headers=headers).json()
    handout = client.get(path + "/handout", headers=headers).json()
    assert handout["status"] == "failed" and handout["retry_available"], handout
    assert before["job"]["revision"] != handout["revision"]
    command = step_resume(client, course, session, handout["revision"], "handout/retry")
    assert command.status_code == 202, command.json()
    adapter.handout_failure = False
    assert run("handout")
    replay = step_resume(client, course, session, handout["revision"], "handout/retry")
    assert replay.status_code == 200 and replay.json()["status"] == "ready"
    assert len(adapter.handout_calls) == 2 and len(adapter.calls) == 3
    actual = client.get(path + "/classroom", headers=headers).json()
    assert actual["job"]["revision"] == before["job"]["revision"]
    assert actual["job"]["updated_at"] == before["job"]["updated_at"]
    assert actual["classroom"] == before["classroom"]


@pytest.mark.parametrize("first", ["classroom", "handout"])
def test_step_busy_branch_stays_queued_until_slot_released(setup, monkeypatch, first):
    from app.services.course_step_worker import LimitedStepWorker

    adapter, _ = setup
    client = TestClient(app, base_url="https://testserver")
    course, scope, auth, run = prepare_step_fixture(client, account(client), adapter)
    headers = {"X-Course-Protocol": "2"}
    path = f"{URL}/{course}"
    second = "handout" if first == "classroom" else "classroom"
    planned, occupied, release = threading.Event(), threading.Event(), threading.Event()
    accept = LimitedStepWorker._accept_outline
    generate = adapter.generate_text

    async def after_plan(self, *args):
        await accept(self, *args)
        planned.set()
        if first == "handout":
            assert occupied.wait(10)

    async def delayed(request):
        system = request.messages[0].content
        marker = "edumind.course-handout.v1" if first == "handout" else "# Slide Content Generator"
        if marker in system:
            occupied.set()
            assert release.wait(10)
        return await generate(request)

    monkeypatch.setattr(adapter, "generate_text", delayed)
    monkeypatch.setattr(LimitedStepWorker, "_accept_outline", after_plan)
    with ThreadPoolExecutor(2) as pool:
        classroom = pool.submit(run)
        assert planned.wait(10)
        if first == "handout":
            handout = pool.submit(run, "handout")
        try:
            assert occupied.wait(10)
            if first == "handout":
                assert classroom.result(timeout=8)
            else:
                assert run(second)
            assert run(second)
            waiting = client.get(path + "/" + second, headers=headers).json()
            assert waiting.get("job", waiting)["status"] == "queued"
            assert adapter.calls == ["outline"] and not adapter.handout_calls
        finally:
            release.set()
        assert classroom.result()
        if first == "handout":
            assert handout.result()
    assert run(second)
    assert not run() and not run("handout")
    job = client.get(path, headers=headers).json()
    assert job["status"] == "succeeded" and job["job_id"] == str(scope.job)
    assert client.get(path + "/handout", headers=headers).json()["status"] == "ready"
    assert job["budget"]["classroom_calls"] == len(adapter.calls) == 3
    assert job["budget"]["handout_calls"] == len(adapter.handout_calls) == 1

    async def totals(sessions):
        async with sessions() as db:
            return (await db.execute(text("""
                SELECT count(*), sum(reserved_bytes), count(settled_at)
                FROM om_run_settlements WHERE grant_id=:grant
            """), {"grant": auth.grant})).one()

    budget = job["budget"]
    assert dbwork(totals) == (
        4, budget["classroom_prompt_bytes"] + budget["handout_prompt_bytes"], 4
    )


@pytest.mark.parametrize("policy", ["limited", "step"])
@pytest.mark.parametrize(
    ("kind", "scenes", "remaining"),
    [
        ("content", 1, 1),
        ("actions", 1, 0),
        ("actions", 12, 0),
        ("assemble", 1, 0),
        ("publish", 1, 0),
    ],
)
def test_step_resume_at_exact_limit_reuses_local_work(
    setup, monkeypatch, kind, scenes, remaining, policy,
):
    from app.services import course_step_worker as worker

    adapter, _ = setup
    adapter.scene_types = ["slide"] * scenes
    limit = 1 + 2 * scenes
    monkeypatch.setenv("EDUMIND_OM_MAX_MODEL_CALLS", str(limit))
    client = TestClient(app, base_url="https://testserver")
    session = account(client)
    trial = worker.StepTrialLimits(limit, 2 * 1024 * 1024, 3 * 1024 * 1024)
    course, scope, auth, run = prepare_step_fixture(
        client, session, adapter, step_trial=trial if policy == "step" else None,
    )
    original = worker.LimitedStepWorker._commit
    publish = worker.save_generated_classroom
    interrupted = False

    async def interrupt(self, lease, job, work, artifact, apply=None):
        nonlocal interrupted
        if work.kind == kind and work.order == scenes and not interrupted:
            interrupted = True
            raise RuntimeError("interrupted after saving candidate")
        await original(self, lease, job, work, artifact, apply)

    async def rollback(*args, **kwargs):
        nonlocal interrupted
        await publish(*args, **kwargs)
        if kind == "publish" and not interrupted:
            interrupted = True
            raise RuntimeError("interrupted during publication")

    monkeypatch.setattr(worker.LimitedStepWorker, "_commit", interrupt)
    monkeypatch.setattr(worker, "save_generated_classroom", rollback)
    assert run() and interrupted
    path = f"{URL}/{course}"
    headers = {"X-Course-Protocol": "2"}
    before = client.get(path + "/classroom", headers=headers).json()
    job = before["job"]
    assert job["status"] == "failed" and job["resume_available"]
    assert job["progress"]["completed"] == scenes - int(kind != "publish")
    if policy == "limited":
        assert job["budget"]["remaining_calls"] == remaining
        assert job["budget"]["classroom_minimum_calls"] == remaining
    else:
        assert job["budget"] is None and job["progress"]["call_limit"] is None
    assert len(adapter.calls) == limit - remaining
    if not remaining:
        if policy == "limited":
            monkeypatch.setenv(
                "EDUMIND_OM_MAX_PROMPT_BYTES", str(job["budget"]["classroom_prompt_bytes"])
            )
            job = client.get(path, headers=headers).json()
            assert job["budget"]["remaining_prompt_bytes"] == 0 and job["resume_available"]
        else:
            async def exhaust(sessions):
                async with sessions.begin() as db:
                    await db.execute(text("""
                        UPDATE om_run_grants SET byte_limit=used_bytes WHERE id=:id
                    """), {"id": auth.grant})
            dbwork(exhaust)
    assert step_resume(client, course, session, job["revision"]).status_code == 202
    assert run()
    final = client.get(path + "/classroom", headers=headers).json()
    assert final["job"]["job_id"] == str(scope.job) and final["job"]["status"] == "succeeded"
    if policy == "limited":
        assert final["job"]["budget"]["classroom_minimum_calls"] == 0
        assert final["job"]["budget"]["classroom_calls"] == limit
    else:
        assert final["job"]["budget"] is None
        assert step_trial_totals(scope, auth)["used_calls"] == limit
    assert final["job"]["progress"]["calls_used"] == len(adapter.calls) == limit
    assert adapter.calls == ["outline"] + ["scene-content", "scene-actions"] * scenes
    assert (
        final["classroom"]["scenes"][: job["progress"]["completed"]]
        == before["classroom"]["scenes"]
    )
    assert not run()


def test_step_rejected_actions_still_require_dispatch(setup, monkeypatch):
    adapter, _ = setup
    adapter.failure = "invalid-action"
    monkeypatch.setenv("EDUMIND_OM_MAX_MODEL_CALLS", "3")
    client = TestClient(app, base_url="https://testserver")
    session = account(client)
    course, _, _, run = prepare_step_fixture(client, session, adapter, automatic=False)
    assert run()
    job = client.get(f"{URL}/{course}", headers={"X-Course-Protocol": "2"}).json()
    assert job["diagnostic"]["reason"] == "INVALID_ACTION_TARGET"
    assert job["budget"]["classroom_minimum_calls"] == 1
    assert job["resume_blocker"] == "CALL_BUDGET" and not job["resume_available"]
    assert step_resume(client, course, session, job["revision"]).status_code == 409
    assert not run() and len(adapter.calls) == 3


@pytest.mark.parametrize("kind", ["content", "actions"])
@pytest.mark.parametrize("scenes", [1, 11])
def test_handout_waits_for_classroom_admission_at_exact_limit(setup, monkeypatch, kind, scenes):
    from app.services.course_step_worker import LimitedStepWorker

    adapter, _ = setup
    adapter.scene_types = ["slide"] * scenes
    if scenes == 1:
        monkeypatch.setenv("EDUMIND_OM_MAX_MODEL_CALLS", "4")
    client = TestClient(app, base_url="https://testserver")
    session = account(client)
    course, scope, auth, run = prepare_step_fixture(client, session, adapter, automatic=False)
    path = f"{URL}/{course}"
    headers = {"X-Course-Protocol": "2"}
    if scenes == 11:
        adapter.failure = "engine"
        assert run()
        failed = client.get(path, headers=headers).json()
        assert failed["status"] == "failed"
        assert step_resume(client, course, session, failed["revision"]).status_code == 202
        adapter.failure, adapter.call_offset = "", -1

    commit = LimitedStepWorker._commit
    reply = adapter.generate_text
    marker = "# Slide Content Generator" if kind == "content" else "# Slide Action Generator"
    observed = []

    async def during_dispatch(request):
        if not observed and request.messages[0].content.startswith(marker):
            assert await active.run("handout")
            observed.append("occupied")
        return await reply(request)

    async def during_admission(self, lease, job, work, artifact, apply=None):
        if work.order == 1 and work.kind == kind:
            for _ in range(2):
                assert await self.run("handout")
                observed.append("validating")
        await commit(self, lease, job, work, artifact, apply)

    async def execute(sessions):
        nonlocal active
        active = LimitedStepWorker(sessions, auth, during_dispatch)
        return await active.run()

    active = None
    monkeypatch.setattr(LimitedStepWorker, "_commit", during_admission)
    assert dbwork(execute)
    assert observed == ["occupied", "validating", "validating"]
    job = client.get(path, headers=headers).json()
    assert job["status"] == "succeeded" and job["progress"]["completed"] == scenes
    assert job["budget"]["remaining_calls"] == 1
    queued = client.get(path + "/handout", headers=headers).json()
    assert queued["status"] == "queued" and queued["error"] is None
    assert queued["calls_used"] == len(adapter.handout_calls) == 0
    assert run("handout") and not run("handout")
    ready = client.get(path + "/handout", headers=headers).json()
    assert ready["status"] == "ready" and ready["calls_used"] == len(adapter.handout_calls) == 1
    final = client.get(path, headers=headers).json()
    assert final["job_id"] == str(scope.job) and final["revision"] == job["revision"]
    assert final["budget"]["remaining_calls"] == 0
    assert final["budget"]["classroom_calls"] == len(adapter.calls) == (3 if scenes == 1 else 24)

    async def receipts(sessions):
        async with sessions() as db:
            return (await db.execute(text("""
                SELECT count(*), count(settled_at), sum(reserved_bytes)
                FROM om_run_settlements WHERE grant_id=:grant
            """), {"grant": auth.grant})).one()

    total = len(adapter.calls) + 1
    budget = final["budget"]
    assert dbwork(receipts) == (
        total, total, budget["classroom_prompt_bytes"] + budget["handout_prompt_bytes"]
    )


def test_handout_rechecks_budget_after_action_rejection(setup, monkeypatch):
    from app.services.course_engine import CourseEngineError
    from app.services.course_step_worker import LimitedStepWorker

    monkeypatch.setenv("EDUMIND_OM_MAX_MODEL_CALLS", "4")
    adapter, _ = setup
    client = TestClient(app, base_url="https://testserver")
    session = account(client)
    course, _, _, run = prepare_step_fixture(client, session, adapter, automatic=False)
    path = f"{URL}/{course}"
    headers = {"X-Course-Protocol": "2"}
    original = LimitedStepWorker._commit

    async def reject(self, lease, job, work, artifact, apply=None):
        if work.kind == "actions":
            assert await self.run("handout")
            raise CourseEngineError("ARTIFACT_REJECTED", "scene-actions")
        await original(self, lease, job, work, artifact, apply)

    with monkeypatch.context() as patch:
        patch.setattr(LimitedStepWorker, "_commit", reject)
        assert run()
    job = client.get(path, headers=headers).json()
    assert job["error_code"] == "ARTIFACT_REJECTED" and job["resume_available"]
    assert job["budget"]["remaining_calls"] == job["budget"]["classroom_minimum_calls"] == 1
    assert client.get(path + "/handout", headers=headers).json()["status"] == "queued"
    assert run("handout")
    blocked = client.get(path + "/handout", headers=headers).json()
    assert blocked["status"] == "failed" and not blocked["retry_available"]
    assert blocked["calls_used"] == 0 and not adapter.handout_calls
    assert step_resume(client, course, session, job["revision"]).status_code == 202
    adapter.call_offset = -1
    assert run()
    final = client.get(path, headers=headers).json()
    assert final["status"] == "succeeded" and final["budget"]["remaining_calls"] == 0
    assert adapter.calls == ["outline", "scene-content", "scene-actions", "scene-actions"]


@pytest.mark.parametrize(("code", "expected"), [
    ("balance", "PROVIDER_BALANCE_INSUFFICIENT"),
    ("auth", "PROVIDER_AUTH_FAILED"),
    ("429", "PROVIDER_429_UNCLASSIFIED"),
    ("truncated", "OUTPUT_TRUNCATED"),
    ("lost", "UNKNOWN_RESULT"),
])
def test_step_terminal_evidence(setup, caplog, code, expected):
    from app.services.provider_gateway import RejectionEvidence

    adapter, _ = setup
    client = TestClient(app, base_url="https://testserver")
    session = account(client)
    course, _, auth, run = prepare_step_fixture(client, session, adapter)
    errors = {
        "balance": ProviderError(ProviderErrorCode.RATE_LIMITED,
                                 rejection=RejectionEvidence.BALANCE),
        "auth": ProviderError(ProviderErrorCode.AUTHENTICATION_FAILED),
        "429": ProviderError(ProviderErrorCode.RATE_LIMITED),
        "truncated": ProviderError(ProviderErrorCode.INVALID_OUTPUT,
                                   output_failure_reason=OutputFailureReason.OUTPUT_TOKEN_LIMIT),
        "lost": ConnectionError("PRIVATE"),
    }

    async def reject(request):
        adapter.calls.append("outline")
        raise errors[code]

    adapter.generate_text = reject
    assert run() and not run()
    for _ in range(2):
        job = client.get(f"{URL}/{course}", headers={"X-Course-Protocol": "2"}).json()
        assert job["error_code"] == expected and not job["resume_available"], job
    assert step_resume(client, course, session, job["revision"]).status_code == 409
    assert adapter.calls == ["outline"]
    logs = [json.loads(r.message) for r in caplog.records
            if r.name == course_generation_jobs.usage_logger.name and "attempt_id" in r.message]
    assert [r["outcome"] for r in logs] == (
        ["dispatch", "failed"] if code == "lost" else ["dispatch", "returned", "failed"]
    )
    assert len({r["attempt_id"] for r in logs}) == 1
    assert all(r["kind"] == "outline" and r["attempt_no"] == 1 for r in logs)
    assert "PRIVATE" not in str(logs) and GOAL not in str(logs)

    async def verify(sessions):
        from app.services.course_step_settlement import TerminalReceipt, settle_dispatch

        async with sessions.begin() as db:
            grant = {"grant": auth.grant}
            entry = (await db.execute(text("""
                SELECT * FROM om_run_settlements WHERE grant_id=:grant
            """), grant)).mappings().one()
            assert entry["tokens"] is None and entry["settled_at"] is None
            assert (entry["released_at"] is None) == (code == "lost")
            assert await db.scalar(text("SELECT paused FROM om_run_pools WHERE id=:id"),
                                   {"id": auth.pools[1]}) == (code in {"auth", "balance"})
            attempt = entry["attempt_id"]
            if code == "lost":
                end = TerminalReceipt("execution_ended", 0, 0, None)
                assert await settle_dispatch(db, attempt, end)
                assert not await settle_dispatch(db, attempt, end)
                assert await db.scalar(text("SELECT reserved_calls FROM om_run_grants "
                                            "WHERE id=:grant"), grant) == 1
            assert not await db.scalar(text("SELECT count(*) FROM om_run_slots "
                                            "WHERE attempt_id=:id"), {"id": attempt})
            receipt = TerminalReceipt("provider_terminal", 1, entry["reserved_bytes"], 15)
            assert await settle_dispatch(db, attempt, receipt)
            assert not await settle_dispatch(db, attempt, receipt)
            assert (await db.execute(text("""
                SELECT used_calls,used_tokens,reserved_calls,reserved_tokens
                FROM om_run_grants WHERE id=:grant
            """), grant)).one() == (1, 15, 0, 0)

    dbwork(verify)


def test_step_missing_usage_does_not_discard_valid_result(setup):
    adapter, _ = setup
    client = TestClient(app, base_url="https://testserver")
    course, _, _, run = prepare_step_fixture(client, account(client), adapter)
    reply = adapter.generate_text

    async def partial(request):
        result = await reply(request)
        return TextResult(result.text, result.model_id, TokenUsage(5, None))

    adapter.generate_text = partial
    assert run() and run("handout")
    path = f"{URL}/{course}"
    headers = {"X-Course-Protocol": "2"}
    assert client.get(path, headers=headers).json()["status"] == "succeeded"
    assert client.get(path + "/handout", headers=headers).json()["status"] == "ready"


@pytest.mark.parametrize("sent", [False, True])
def test_step_interruption_either_side_of_dispatch(setup, monkeypatch, sent):
    from app.services.course_step_worker import LimitedStepWorker

    adapter, _ = setup
    client = TestClient(app, base_url="https://testserver")
    session = account(client)
    course, _, auth, run = prepare_step_fixture(client, session, adapter)

    async def interrupt(*args):
        raise RuntimeError("interrupted")

    monkeypatch.setattr(LimitedStepWorker, "_record_candidate" if sent else "_dispatch_intent",
                        interrupt)
    assert run()
    job = client.get(f"{URL}/{course}", headers={"X-Course-Protocol": "2"}).json()
    assert job["error_code"] == ("RESULT_MISSING" if sent else "GENERATION_FAILED")
    assert job["resume_available"] is not sent
    assert len(adapter.calls) == int(sent)

    async def verify(sessions):
        async with sessions() as db:
            assert (await db.execute(text("""
                SELECT used_calls,reserved_calls FROM om_run_grants WHERE id=:grant
            """), {"grant": auth.grant})).one() == (int(sent), 0)

    dbwork(verify)


def temporary_refusal(delay=0):
    from app.services.provider_gateway import RejectionEvidence

    return ProviderError(ProviderErrorCode.RATE_LIMITED, rejection=RejectionEvidence.RATE_LIMIT,
                         retry_after_seconds=delay)


@pytest.mark.parametrize("target", ["outline", "content", "actions", "handout"])
def test_step_auto_retry_only_failed_step(setup, monkeypatch, target):
    monkeypatch.setattr("app.services.course_step_retry.random.uniform", lambda *_: 0)
    adapter, _ = setup
    client = TestClient(app, base_url="https://testserver")
    course, _, _, run = prepare_step_fixture(client, account(client), adapter)
    reply = adapter.generate_text
    sequence = []
    expected = ["outline", "content", "actions", "handout"]
    position = expected.index(target)

    async def transient(request):
        system = request.messages[0].content
        stage = next((kind for marker, kind in [
            ("# Scene Outline", "outline"), ("# Slide Content", "content"),
            ("# Slide Action", "actions"),
        ] if system.startswith(marker)), "handout")
        sequence.append(stage)
        if stage == target and sequence.count(stage) == 1:
            raise temporary_refusal()
        return await reply(request)

    adapter.generate_text = transient
    assert run() and run("handout")
    assert sequence == expected[:position] + [target] + expected[position:]
    path = f"{URL}/{course}"
    headers = {"X-Course-Protocol": "2"}
    assert client.get(path, headers=headers).json()["status"] == "succeeded"
    assert client.get(path + "/handout", headers=headers).json()["status"] == "ready"


@pytest.mark.parametrize("failure", ["invalid-action", "duplicate-cell", "engine"])
def test_step_one_correction_preserves_content_binding(setup, monkeypatch, failure):
    monkeypatch.setattr("app.services.course_step_retry.random.uniform", lambda *_: 0)
    adapter, _ = setup
    adapter.fail_at, adapter.failure = 1, failure
    client = TestClient(app, base_url="https://testserver")
    course, _, _, run = prepare_step_fixture(client, account(client), adapter)
    reply = adapter.generate_text

    async def incorrect(request):
        response = await reply(request)
        if adapter.calls[-1] == ("scene-actions" if failure == "invalid-action"
                                 else "scene-content"):
            adapter.call_offset -= 1
        return response

    adapter.generate_text = incorrect
    assert run() and not run()
    job = client.get(f"{URL}/{course}", headers={"X-Course-Protocol": "2"}).json()
    assert job["status"] == "failed" and job["resume_available"], job
    if failure == "invalid-action":
        assert adapter.calls == ["outline", "scene-content", "scene-actions", "scene-actions"]
        target = re.search(r'- id: "([^"]+)"', adapter.scene_prompts[2][1]).group(1)
        assert target in adapter.scene_prompts[3][1]
    else:
        assert adapter.calls == ["outline", "scene-content", "scene-content"]
    if failure != "engine":
        assert adapter.scene_prompts[-1][1] != adapter.scene_prompts[-2][1]
        assert "REJECTED_PRIVATE" not in adapter.scene_prompts[-1][1]


@pytest.mark.parametrize("mode", ["restart", "cooldown", "budget", "handout"])
def test_step_retry_wait_bound_and_manual_command(setup, monkeypatch, mode):
    from app.services.course_step_worker import LimitedStepWorker

    monkeypatch.setattr("app.services.course_step_retry.random.uniform", lambda *_: 0)
    if mode == "budget":
        monkeypatch.setenv("EDUMIND_OM_MAX_MODEL_CALLS", "1")
    adapter, _ = setup
    client = TestClient(app, base_url="https://testserver")
    session = account(client)
    course, scope, auth, run = prepare_step_fixture(client, session, adapter)
    path = f"{URL}/{course}"
    headers = {"X-Course-Protocol": "2"}
    if mode == "handout":
        assert run()
    seen = asyncio.Event()
    calls = []

    async def fail(request):
        calls.append(request)
        seen.set()
        raise temporary_refusal(301 if mode == "cooldown" else
                                45 if mode == "restart" and len(calls) == 1 else 0)

    adapter.generate_text = fail

    async def interrupt(sessions):
        task = asyncio.create_task(LimitedStepWorker(sessions, auth, fail).run())
        await asyncio.wait_for(seen.wait(), 5)
        async with asyncio.timeout(5):
            while True:
                async with sessions() as db:
                    waiting = await db.scalar(text("""
                        SELECT retry_count FROM om_run_steps WHERE job_id=:job
                          AND state='retry_wait' AND next_at>clock_timestamp()+interval '40 sec'
                    """), scope.params())
                if waiting == 1:
                    break
                await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        async with sessions.begin() as db:
            await db.execute(text("UPDATE om_run_steps SET next_at=clock_timestamp() "
                                  "WHERE job_id=:job AND state='retry_wait'"), scope.params())

    if mode == "restart":
        dbwork(interrupt)
    if mode == "handout":
        assert run("handout") and not run("handout")
        assert len(calls) == 2
        assert client.get(path + "/handout", headers=headers).json()["retry_available"]
        assert client.get(path, headers=headers).json()["status"] == "succeeded"
        return
    assert run() and not run()
    job = client.get(path, headers=headers).json()
    assert job["status"] == "failed"
    if mode == "restart":
        assert len(calls) == 3 and job["resume_available"]
        assert step_resume(client, course, session, job["revision"]).status_code == 202
        assert step_resume(client, course, session, job["revision"]).status_code == 200
        assert run() and not run() and len(calls) == 4
    else:
        assert not job["resume_available"] and len(calls) == 1
        assert step_resume(client, course, session, job["revision"]).status_code == 409


def test_step_long_course_renews_through_backoff_and_dispatch(setup, monkeypatch):
    from sqlalchemy import event

    from app.services import course_step_worker as worker

    adapter, _ = setup
    adapter.scene_types = ["slide"] * 4
    client = TestClient(app, base_url="https://testserver")
    course, scope, auth, _ = prepare_step_fixture(client, account(client), adapter)
    monkeypatch.setattr(worker, "RENEW_SECONDS", 0.025)
    assert worker.Timeouts == {"outline": 300, "content": 300, "actions": 90,
                               "assemble": 30, "publish": 30, "handout": 180}

    async def exercise(sessions):
        elapsed = 0
        ticks = 0
        calls = []
        # Shift only this isolated engine's PG clock, by one heartbeat per tick.
        @event.listens_for(sessions.kw["bind"].sync_engine, "before_cursor_execute", retval=True)
        def clock(conn, cursor, statement, params, context, many):
            return statement.replace(
                "clock_timestamp()", f"(clock_timestamp()+interval '{elapsed} seconds')"
            ), params

        async def reply(request):
            nonlocal ticks
            calls.append(request.step_timeout)
            assert request.max_output_tokens == 4096
            if len(calls) == 1:
                ticks = 6
                raise temporary_refusal(55)
            if request.step_timeout > 100:
                ticks = 18
                while ticks:
                    await asyncio.sleep(0.01)
            return await adapter.generate_text(request)

        runner = worker.LimitedStepWorker(sessions, auth, reply)
        renew = runner._renew

        async def tick(lease):
            nonlocal elapsed, ticks
            if ticks:
                elapsed += 10
                ticks -= 1
            await renew(lease)

        monkeypatch.setattr(runner, "_renew", tick)
        async with asyncio.timeout(25):
            assert await runner.run()
        assert elapsed == 960 and len(calls) == 10
        assert all(0 < t <= limit for t, limit in zip(
            calls, [300, 300] + [300, 90] * 4, strict=True))
        async with sessions() as db:
            assert (await db.execute(text("""
                SELECT count(*),count(*) FILTER (WHERE state='committed')
                FROM om_run_attempts WHERE job_id=:job
            """), scope.params())).one() == (15, 14)

    dbwork(exercise)
    job = client.get(f"{URL}/{course}", headers={"X-Course-Protocol": "2"}).json()
    assert job["status"] == "succeeded" and job["progress"]["completed"] == 4


@pytest.mark.parametrize("fault", ["shutdown", "lost", "hang", "late"])
def test_step_execution_fence(setup, monkeypatch, fault, caplog):
    from app.services import course_step_worker as worker

    adapter, _ = setup
    client = TestClient(app, base_url="https://testserver")
    course, scope, auth, _ = prepare_step_fixture(client, account(client), adapter)
    monkeypatch.setattr(worker, "RENEW_SECONDS", 0.05)
    if fault == "hang":
        monkeypatch.setitem(worker.Timeouts, "outline", 2)

    async def exercise(sessions):
        sent = asyncio.Event()
        calls = []

        async def hold(request):
            calls.append(request)
            sent.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                if fault == "late":
                    return await adapter.generate_text(request)
                raise

        runner = worker.LimitedStepWorker(sessions, auth, hold)
        task = asyncio.create_task(runner.run())
        await asyncio.wait_for(sent.wait(), 5)
        if fault == "shutdown":
            await runner.shutdown()
            assert task.cancelled()
        else:
            if fault != "hang":
                async with sessions.begin() as db:
                    await db.execute(text("""
                        UPDATE om_run_branches SET epoch=epoch+1, holder=:holder
                        WHERE job_id=:job AND branch='classroom'
                    """), {**scope.params(), "holder": uuid4()})
            assert await asyncio.wait_for(task, 5)
        assert not await runner.run() and len(calls) == 1
        async with sessions() as db:
            receipt = (await db.execute(text("""
                SELECT settled_at,released_at FROM om_run_settlements WHERE grant_id=:grant
            """), {"grant": auth.grant})).one()
            assert (receipt.settled_at is not None) == (fault == "late")
            assert (receipt.released_at is not None) == (fault == "late")
            assert not await db.scalar(text("SELECT count(*) FROM om_run_artifacts "
                                            "WHERE job_id=:job"), scope.params())

    dbwork(exercise)
    job = client.get(f"{URL}/{course}", headers={"X-Course-Protocol": "2"}).json()
    assert not job["resume_available"] and job["status"] != "succeeded"
    if fault in {"shutdown", "hang"}:
        assert job["error_code"] == "UNKNOWN_RESULT"
    if fault == "hang":
        assert "STEP_TIMEOUT" in caplog.text


@pytest.mark.parametrize("handout", [False, True])
def test_step_output_size_limit_never_retries(setup, handout):
    from app.services.generated_classrooms import MAX_RESULT_BYTES
    from app.services.handout_json import MAX_BYTES

    adapter, _ = setup
    client = TestClient(app, base_url="https://testserver")
    course, _, _, run = prepare_step_fixture(client, account(client), adapter)
    if handout:
        assert run()
    calls = []

    async def oversized(request):
        calls.append(request)
        limit = MAX_BYTES if handout else MAX_RESULT_BYTES
        return TextResult("字" * (limit // 3 + 1), "fixed-response", TokenUsage(4, 7))

    adapter.generate_text = oversized
    branch = "handout" if handout else "classroom"
    assert run(branch) and not run(branch) and len(calls) == 1
    path = f"{URL}/{course}" + ("/handout" if handout else "")
    job = client.get(path, headers={"X-Course-Protocol": "2"}).json()
    assert job["error" if handout else "error_code"] == "OUTPUT_SIZE_LIMIT"
    assert not job["retry_available" if handout else "resume_available"]


@pytest.mark.parametrize("body", ["", " "])
def test_completed_empty_response_keeps_usage(setup, monkeypatch, body):
    import httpx
    import test_deepseek_responses as deep

    monkeypatch.setattr("app.services.course_step_retry.random.uniform", lambda *_: 0)
    adapter, _ = setup
    client = TestClient(app, base_url="https://testserver")
    course, _, auth, run = prepare_step_fixture(client, account(client), adapter)

    def handler(request):
        return httpx.Response(200, json=deep.response(body))

    gateway = ProviderGateway(deep.adapter(httpx.MockTransport(handler)))
    adapter.generate_text = gateway.generate_text
    assert run() and not run()
    job = client.get(f"{URL}/{course}", headers={"X-Course-Protocol": "2"}).json()
    assert job["error_code"] == "ENGINE_REJECTED_OUTPUT" and job["resume_available"]

    async def verify(sessions):
        async with sessions() as db:
            receipts = (await db.execute(text("""
                SELECT dispatch_state, released_at IS NOT NULL, tokens
                FROM om_run_settlements WHERE grant_id=:grant
            """), {"grant": auth.grant})).all()
            assert receipts == [("returned", True, 17)] * 2

    dbwork(verify)


def test_full_pool_requeues_independent_job_after_late_receipt(setup):
    from dataclasses import replace

    from app.services.course_step_settlement import TerminalReceipt, settle_dispatch
    from app.services.course_step_worker import LimitedStepWorker

    adapter, _ = setup

    def create():
        client = TestClient(app, base_url="https://testserver")
        course, scope, auth, _ = prepare_step_fixture(client, account(client), adapter)
        return client, course, scope, auth

    _, _, owner, first = create()
    client, course, _, second = create()
    shared = replace(second, pools=first.pools[:2] + second.pools[2:])

    async def lost(request):
        raise ConnectionError

    async def exercise(sessions):
        assert await LimitedStepWorker(sessions, first, lost).run()
        assert not await LimitedStepWorker(sessions, first, adapter.generate_text).run()
        async with sessions.begin() as db:
            await db.execute(text("DELETE FROM users WHERE id=:owner"), owner.params())
            attempt, size = (await db.execute(text("""
                SELECT attempt_id,reserved_bytes FROM om_run_settlements WHERE grant_id=:grant
            """), {"grant": first.grant})).one()
        for _ in range(2):
            assert await LimitedStepWorker(sessions, shared, adapter.generate_text).run()
            assert not adapter.calls
        async with sessions.begin() as db:
            assert not await db.scalar(text("""
                SELECT count(*) FROM om_run_settlements WHERE grant_id=:grant
            """), {"grant": second.grant})
            receipt = TerminalReceipt("provider_terminal", 1, size, 12)
            assert await settle_dispatch(db, attempt, receipt)
            assert not await settle_dispatch(db, attempt, receipt)
        assert await LimitedStepWorker(sessions, shared, adapter.generate_text).run()

    dbwork(exercise)
    assert len(adapter.calls) == 3
    assert client.get(f"{URL}/{course}", headers={"X-Course-Protocol": "2"}).json()[
        "status"
    ] == "succeeded"


@pytest.mark.parametrize(
    "kind", ["outline", "content", "actions", "assemble", "publish", "handout"]
)
def test_local_accept_retries_same_attempt_without_dispatch(setup, monkeypatch, kind):
    from app.services import course_step_worker as worker

    adapter, _ = setup
    client = TestClient(app, base_url="https://testserver")
    course, _, _, run = prepare_step_fixture(client, account(client), adapter)
    accept = worker.accept_candidate
    seen = []

    async def conflict(db, lease, step, dependencies, attempt, receipt):
        actual = await db.scalar(text("SELECT kind FROM om_run_steps WHERE id=:id"), {"id": step})
        if actual == kind:
            seen.append((dependencies, attempt))
            if len(seen) <= 2:
                await db.execute(text(
                    "DO $$ BEGIN RAISE EXCEPTION 'rollback' USING ERRCODE='40001'; END $$"
                ))
        return await accept(db, lease, step, dependencies, attempt, receipt)

    monkeypatch.setattr(worker, "accept_candidate", conflict)
    assert run() and run("handout")
    path = f"{URL}/{course}"
    headers = {"X-Course-Protocol": "2"}
    assert client.get(path, headers=headers).json()["status"] == "succeeded"
    assert client.get(path + "/handout", headers=headers).json()["status"] == "ready"
    assert len(seen) == 3 and len(set(seen)) == 1
    assert adapter.calls == ["outline", "scene-content", "scene-actions"]
    assert len(adapter.handout_calls) == 1


@pytest.mark.parametrize("fault", ["persistent", "uncertain", "lost_ack"])
def test_handout_local_receipt_fence_at_zero_budget(setup, monkeypatch, fault):
    from sqlalchemy.exc import OperationalError

    from app.services import course_step_worker as worker

    monkeypatch.setenv("EDUMIND_OM_MAX_MODEL_CALLS", "4")
    adapter, _ = setup
    client = TestClient(app, base_url="https://testserver")
    session = account(client)
    course, _, _, run = prepare_step_fixture(client, session, adapter)
    assert run()
    path = f"{URL}/{course}"
    headers = {"X-Course-Protocol": "2"}
    before = client.get(path, headers=headers).json()
    original = worker.LimitedStepWorker._commit_once
    attempts = []

    async def interrupt(self, lease, work, artifact, apply):
        attempts.append(work.kind)
        if fault == "persistent":
            async with self.sessions.begin() as db:
                await db.execute(text(
                    "DO $$ BEGIN RAISE EXCEPTION 'rollback' USING ERRCODE='40001'; END $$"
                ))
        if fault == "lost_ack":
            await original(self, lease, work, artifact, apply)
        raise OperationalError(None, None, ConnectionError("commit outcome unavailable"))

    with monkeypatch.context() as patch:
        patch.setattr(worker.LimitedStepWorker, "_commit_once", interrupt)
        assert run("handout")
    assert attempts == ["handout"] * (3 if fault == "persistent" else 1)
    handout = client.get(path + "/handout", headers=headers).json()
    if fault != "lost_ack":
        assert handout["status"] == "failed" and handout["retry_available"], handout
        assert not run("handout")
        assert step_resume(client, course, session, handout["revision"],
                           "handout/retry").status_code == 202
        assert run("handout")
    assert client.get(path + "/handout", headers=headers).json()["status"] == "ready"
    assert client.get(path, headers=headers).json()["revision"] == before["revision"]
    assert len(adapter.calls) == 3 and len(adapter.handout_calls) == 1


@pytest.mark.parametrize("stage", ["settle_dispatch", "record_return"])
@pytest.mark.parametrize("fault", ["rollback", "ack_lost", "persistent", "ambiguous", "lost_lease"])
def test_step_return_transaction_reconciliation(setup, monkeypatch, stage, fault):
    from contextlib import asynccontextmanager

    from sqlalchemy.exc import DBAPIError, OperationalError
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.services import course_step_worker as worker
    from app.services.course_step_settlement import TerminalReceipt, settle_dispatch

    adapter, _ = setup
    client = TestClient(app, base_url="https://testserver")
    course, scope, auth, run = prepare_step_fixture(client, account(client), adapter)
    assert run()
    path = f"{URL}/{course}/handout"
    headers = {"X-Course-Protocol": "2"}
    called = []
    marker = object()
    original = getattr(worker, stage)
    begin = async_sessionmaker.begin

    async def arm(db, *args, **kwargs):
        result = await original(db, *args, **kwargs)
        called.append(args[0] if stage == "settle_dispatch" else args[-1])
        db.info[marker] = True
        return result

    @asynccontextmanager
    async def intercept(factory):
        armed = False
        try:
            async with begin(factory) as db:
                yield db
                armed = db.info.get(marker, False)
                if armed and (fault == "persistent" or len(called) <= 2 and fault == "rollback"
                              or fault == "lost_lease" and len(called) == 1):
                    await db.execute(text(
                        "DO $$ BEGIN RAISE EXCEPTION 'rollback' USING ERRCODE='40001'; END $$"
                    ))
                if armed and fault == "ambiguous":
                    raise OperationalError(None, None, ConnectionError("unknown commit"))
        except DBAPIError:
            if armed and fault == "lost_lease":
                async with begin(factory) as db:
                    await db.execute(text("""
                        UPDATE om_run_branches SET epoch=epoch+1, holder=:holder
                        WHERE job_id=:job AND branch='handout'
                    """), {**scope.params(), "holder": uuid4()})
            raise
        if armed and fault == "ack_lost":
            raise OperationalError(None, None, ConnectionError("commit ack lost"))

    with monkeypatch.context() as patch:
        patch.setattr(worker, stage, arm)
        patch.setattr(async_sessionmaker, "begin", intercept)
        assert run("handout")

    ready = fault in {"rollback", "ack_lost"}
    status = client.get(path, headers=headers).json()
    assert (status["status"] == "ready") == ready
    assert not status["retry_available"] and not run("handout")
    assert len(adapter.handout_calls) == 1 and len(adapter.calls) == 3
    expected = 3 if fault in {"rollback", "persistent"} else 1
    if fault == "lost_lease" and stage == "settle_dispatch":
        expected = 2  # Independent accounting survives lease loss.
    assert len(called) == expected and len(set(called)) == 1

    async def verify(sessions):
        async with sessions.begin() as db:
            params = {"id": called[0], "grant": auth.grant}
            entry = (await db.execute(text("""
                SELECT r.reserved_bytes,r.released_at,r.tokens,g.used_calls,g.used_tokens,
                       g.reserved_calls,(SELECT count(*) FROM om_run_slots WHERE attempt_id=:id)
                FROM om_run_settlements r JOIN om_run_grants g ON g.id=r.grant_id
                WHERE r.attempt_id=:id AND g.id=:grant
            """), params)).one()
            assert entry.released_at is not None and entry[-1] == 0
            pending = stage == "settle_dispatch" and fault in {"persistent", "ambiguous"}
            assert entry[2:6] == ((None, 3, 60, 1) if pending else (26, 4, 86, 0))
            row = await db.get(CourseGenerationJob, scope.job)
            counters = row.progress["handout"]
            assert counters.get("usage_reported_calls", 0) == int(ready)
            assert counters.get("input_tokens", 0) == (17 if ready else 0)
            assert counters.get("output_tokens", 0) == (9 if ready else 0)
            receipt = TerminalReceipt("provider_terminal", 1, entry.reserved_bytes, 26)
            assert await settle_dispatch(db, called[0], receipt) == pending
            assert not await settle_dispatch(db, called[0], receipt)
            assert (await db.execute(text("""
                SELECT used_calls,used_tokens,reserved_calls FROM om_run_grants WHERE id=:grant
            """), params)).one() == (4, 86, 0)

    dbwork(verify)
    assert not run("handout") and len(adapter.handout_calls) == 1


def test_return_rollback_preserves_refused_pool_pause(setup, monkeypatch):
    from app.services import course_step_worker as worker

    adapter, _ = setup
    client = TestClient(app, base_url="https://testserver")
    _, _, auth, run = prepare_step_fixture(client, account(client), adapter)
    original = worker.settle_dispatch
    attempts = []

    async def reject(request):
        adapter.calls.append("outline")
        raise ProviderError(ProviderErrorCode.AUTHENTICATION_FAILED)

    async def abort(db, attempt, receipt):
        attempts.append(attempt)
        await original(db, attempt, receipt)
        await db.execute(text("DO $$ BEGIN RAISE EXCEPTION 'abort' USING ERRCODE='40001'; END $$"))

    adapter.generate_text = reject
    monkeypatch.setattr(worker, "settle_dispatch", abort)
    assert run() and not run()
    assert adapter.calls == ["outline"] and len(attempts) == 3 and len(set(attempts)) == 1

    async def verify(sessions):
        async with sessions() as db:
            assert await db.scalar(text("SELECT paused FROM om_run_pools WHERE id=:id"),
                                   {"id": auth.pools[1]})
            assert not await db.scalar(text("SELECT count(*) FROM om_run_slots "
                                            "WHERE attempt_id=:id"), {"id": attempts[0]})

    dbwork(verify)


def step_trial_totals(scope, auth):
    async def read(sessions):
        async with sessions() as db:
            grant = (await db.execute(text("""
                SELECT used_calls, used_bytes, used_tokens, reserved_calls,
                  reserved_bytes, reserved_tokens
                FROM om_run_grants WHERE id=:grant
            """), {"grant": auth.grant})).mappings().one()
            job = await db.get(CourseGenerationJob, scope.job)
            count = await db.scalar(text("""
                SELECT count(*) FROM om_run_settlements WHERE grant_id=:grant
                  AND dispatch_state='returned' AND settled_at IS NOT NULL
            """), {"grant": auth.grant})
            slots = await db.scalar(text("""
                SELECT count(*) FROM om_run_slots WHERE pool_id=:pool
            """), {"pool": auth.pools[0]})
            assert not slots
            assert all(grant[f"reserved_{key}"] == 0 for key in ("calls", "bytes", "tokens"))
            assert count == grant["used_calls"] == job.progress.get("calls_used", 0)
            assert grant["used_bytes"] == job.progress.get("prompt_bytes", 0)
            assert "call_limit" not in job.progress and "prompt_byte_limit" not in job.progress
            return dict(grant)

    return dbwork(read)


@pytest.mark.parametrize("skill", [False, True])
def test_step_trial_long_course_uses_actual_dispatches(setup, monkeypatch, skill):
    from pathlib import Path

    from app.services.course_step_worker import StepTrialLimits

    adapter, builds = setup
    # The old configuration remains restricted even though this fixture uses
    # an independently specified trial grant.
    monkeypatch.setenv("EDUMIND_OM_MAX_MODEL_CALLS", "1")
    monkeypatch.setenv("EDUMIND_OM_MAX_PROMPT_BYTES", "1000")
    length = 14 if skill else 20
    if skill:
        monkeypatch.setenv("EDUMIND_OM_ENABLE_PROCEDURAL_SKILL", "1")
        monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "web/tests/e2e"))
        from native_skills import EXAMPLES, SkillAdapter

        adapter = SkillAdapter()
        adapter.length = length
        goal = EXAMPLES[0][0]
    else:
        adapter.scene_types = ["slide"] * length
        goal = GOAL

    sent = []
    reply = adapter.generate_text

    async def record(request):
        assert request.max_output_tokens == 4096 and not request.images
        result = await reply(request)
        if skill and request.messages[0].content.startswith("# Task Engine Outline Generator"):
            # Large but contract-valid teaching context returned with the outline.
            # The worker renders the unchanged OM templates for all later requests.
            from dataclasses import replace

            plan = json.loads(result.text)
            topics = [
                "辨认单据", "核对订单号", "确认货品名称", "确认订单数量",
                "识别标签", "核对包装数量", "分析不一致", "记录异常",
                "选择复核工具", "复核输入", "检查反馈", "纠正遗漏",
                "确认放行条件", "总结操作",
            ]
            guidance = [
                f"第{i}幕围绕{topic}展开。教师首先说明这一环节的操作目标，明确指出学生在画面上需要观察的对象，"
                "然后解释相关字段的中文含义和单位，保留界面中原始的编号、文字和数字。"
                "对于学生需要做出的选择，使用准确的动词描述实际动作和先后顺序，"
                "讲解可能出现的错误以及如何依据现场反馈判断错误是否已被纠正。"
                "说明当前环节和前一环节记录之间的关系，强调尚未确认的信息需要经过检查才能进入后续环节。"
                "如果课件提供互动控件，教师讲解须使用课件中真实存在的控件名称，"
                "把操作结果和教学解释对应起来，使用学生能够理解的中文完整叙述。"
                for i, topic in enumerate(topics, 1)
            ]
            plan["languageDirective"] = "全部使用简体中文。\n" + "\n".join(guidance)
            assert len(plan["languageDirective"]) <= 4000
            result = replace(result, text=json.dumps(plan, ensure_ascii=False))
        sent.append(sum(len(message.content.encode()) for message in request.messages))
        return result

    monkeypatch.setattr(adapter, "generate_text", record)
    client = TestClient(app, base_url="https://testserver")
    headers = account(client)
    limits = StepTrialLimits(2 * length + 1, 2 * 1024 * 1024, 3 * 1024 * 1024)
    course, scope, auth, run = prepare_step_fixture(
        client, headers, adapter, step_trial=limits, goal=goal, task_engine_mode=skill,
    )
    protocol = {"X-Course-Protocol": "2"}
    path = f"{URL}/{course}"
    initial = client.get(path + "/classroom", headers=protocol).json()
    assert initial["job"]["policy"] == "step" and initial["job"]["budget"] is None
    assert initial["job"]["progress"]["call_limit"] is None and initial["classroom"] is None
    assert client.get(path).status_code == 409
    assert not run("handout")
    assert run() and not run() and not run("handout")
    result = client.get(path + "/classroom", headers=protocol).json()
    assert result["job"]["status"] == "succeeded", result["job"]
    assert result["job"]["progress"]["completed"] == length
    assert result["job"]["progress"]["calls_used"] == len(sent) == 2 * length + 1 > 25
    assert result["job"]["progress"]["call_limit"] is None and result["job"]["budget"] is None
    assert [scene["order"] for scene in result["classroom"]["scenes"]] == list(range(1, length + 1))
    classroom = result["classroom"]
    if skill:
        assert result["job"]["task_engine_mode"]
        assert classroom["scenes"][0]["type"] == "slide"
        assert sum(scene["content"].get("widgetType") == "procedural-skill"
                   for scene in classroom["scenes"]) == 5
    assert classroom["scenes"][-1]["outlineId"] == classroom["outlines"][-1]["id"]
    assert classroom == client.get(path + "/classroom", headers=protocol).json()["classroom"]
    assert client.get(f"/api/free-courses/{course}").json()["course_id"] == course
    assert client.get(path + "/handout", headers=protocol).json()["status"] == "unavailable"
    assert not builds
    totals = step_trial_totals(scope, auth)
    assert totals["used_bytes"] == sum(sent)
    assert totals["used_tokens"] == (19 if skill else 20) * len(sent)
    assert totals["used_bytes"] > course_generation_jobs.MAX_PROMPT_BYTES
    print(f"step trial: scenes={length}, calls={len(sent)}, prompt_bytes={sum(sent)}")


@pytest.mark.parametrize(("limits", "failure", "calls"), [
    ((1, 2 * 1024 * 1024, 3 * 1024 * 1024), "TRIAL_CALL_LIMIT", 1),
    ((40, 1, 3 * 1024 * 1024), "TRIAL_INPUT_LIMIT", 0),
    ((40, 2 * 1024 * 1024, 1), "TRIAL_TOKEN_LIMIT", 0),
])
def test_step_trial_refuses_actual_unapproved_dispatch(setup, limits, failure, calls):
    from app.services.course_step_worker import StepTrialLimits

    adapter, _ = setup
    adapter.scene_types = ["slide"] * 20
    client = TestClient(app, base_url="https://testserver")
    headers = account(client)
    course, scope, auth, run = prepare_step_fixture(
        client, headers, adapter, step_trial=StepTrialLimits(*limits),
    )
    assert run() and not run()
    job = client.get(f"{URL}/{course}", headers={"X-Course-Protocol": "2"}).json()
    assert job["status"] == "failed" and job["error_code"] == failure, job
    assert job["resume_blocker"] == failure and not job["resume_available"]
    assert job["budget"] is None and job["progress"]["call_limit"] is None
    assert job["progress"]["calls_used"] == calls == len(adapter.calls)
    assert step_resume(client, course, headers, job["revision"]).status_code == 409
    assert step_trial_totals(scope, auth)["used_calls"] == calls


def test_step_trial_resumes_after_product_ceiling_without_replanning(setup, monkeypatch):
    from app.services.course_step_worker import StepTrialLimits

    adapter, _ = setup
    adapter.scene_types = ["slide"] * 20
    adapter.fail_at, adapter.failure = 20, "invalid-action"
    client = TestClient(app, base_url="https://testserver")
    headers = account(client)
    course, scope, auth, run = prepare_step_fixture(
        client, headers, adapter, automatic=False,
        step_trial=StepTrialLimits(42, 2 * 1024 * 1024, 3 * 1024 * 1024),
    )
    protocol = {"X-Course-Protocol": "2"}
    path = f"{URL}/{course}/classroom"
    assert run()
    before = client.get(path, headers=protocol).json()
    assert before["job"]["status"] == "failed" and before["job"]["resume_available"]
    assert before["job"]["progress"]["completed"] == 19
    assert before["job"]["progress"]["calls_used"] == len(adapter.calls) == 41
    assert step_trial_totals(scope, auth)["used_bytes"] > course_generation_jobs.MAX_PROMPT_BYTES
    # Legacy settings changed while paused, but the stored step policy and
    # explicit trial authorization govern the next actual dispatch.
    monkeypatch.setenv("EDUMIND_OM_MAX_MODEL_CALLS", "0")
    monkeypatch.setenv("EDUMIND_OM_MAX_PROMPT_BYTES", "0")
    revision = before["job"]["revision"]
    assert step_resume(client, course, headers, revision).status_code == 202
    assert step_resume(client, course, headers, revision).status_code == 200
    adapter.failure = ""
    adapter.call_offset = -1
    assert run()
    after = client.get(path, headers=protocol).json()
    assert after["job"]["status"] == "succeeded", after["job"]
    assert after["job"]["progress"]["calls_used"] == len(adapter.calls) == 42
    assert adapter.calls[41:] == ["scene-actions"]
    assert after["classroom"]["outlines"] == before["classroom"]["outlines"]
    assert after["classroom"]["scenes"][:19] == before["classroom"]["scenes"]
    assert len(after["classroom"]["scenes"]) == 20
    assert step_trial_totals(scope, auth)["used_bytes"] > course_generation_jobs.MAX_PROMPT_BYTES


@pytest.mark.parametrize("when", ["before_claim", "before_intent", "while_paused"])
def test_step_trial_rechecks_revoked_authorization(setup, monkeypatch, when):
    from app.services.course_step_worker import LimitedStepWorker, StepTrialLimits

    adapter, _ = setup
    client = TestClient(app, base_url="https://testserver")
    headers = account(client)
    course, scope, auth, run = prepare_step_fixture(
        client, headers, adapter, automatic=False,
        step_trial=StepTrialLimits(40, 2 * 1024 * 1024, 3 * 1024 * 1024),
    )

    async def revoke(sessions):
        async with sessions.begin() as db:
            await db.execute(text("UPDATE om_run_grants SET revoked=true WHERE id=:id"),
                             {"id": auth.grant})

    if when == "before_claim":
        dbwork(revoke)
    elif when == "before_intent":
        intent = LimitedStepWorker._dispatch_intent

        async def revoked_intent(self, *args, **kwargs):
            await revoke(self.sessions)
            await intent(self, *args, **kwargs)

        monkeypatch.setattr(LimitedStepWorker, "_dispatch_intent", revoked_intent)
    else:
        adapter.failure = "invalid-action"
        assert run()
        dbwork(revoke)

    if when != "while_paused":
        assert run()
    job = client.get(f"{URL}/{course}", headers={"X-Course-Protocol": "2"}).json()
    assert job["status"] == "failed", job
    if when != "while_paused":
        assert job["error_code"] == "TRIAL_AUTHORIZATION_UNAVAILABLE"
        assert not job["resume_available"]
    assert step_resume(client, course, headers, job["revision"]).status_code == 409
    assert not run()
    assert step_trial_totals(scope, auth)["used_calls"] == len(adapter.calls) == (
        3 if when == "while_paused" else 0
    )


def test_step_trial_does_not_change_the_limited_policy(setup, monkeypatch):
    from app.services.course_step_worker import StepTrialLimits

    adapter, _ = setup
    monkeypatch.setenv("EDUMIND_OM_MAX_MODEL_CALLS", "1")
    client = TestClient(app, base_url="https://testserver")
    headers = account(client)
    request = client.post(URL, headers={**headers, "X-Course-Protocol": "2"}, json={
        "goal": GOAL, "scheduler_version": 2, "policy": "step",
    })
    assert request.status_code == 422
    course, _, _, run = prepare_step_fixture(client, headers, adapter)
    assert run()
    job = client.get(f"{URL}/{course}", headers={"X-Course-Protocol": "2"}).json()
    assert job["status"] == "failed" and job["policy"] == "limited"
    assert job["progress"]["calls_used"] == 1 and job["progress"]["call_limit"] == 1
    assert job["budget"]["remaining_calls"] == 0 and not job["resume_available"]
    for limit in (0, -1, True):
        with pytest.raises(ValueError):
            StepTrialLimits(limit, 100, 100)


def test_step_trial_exact_grant_preserves_original_rejection(setup):
    from app.services.course_step_worker import StepTrialLimits

    adapter, _ = setup
    adapter.failure = "invalid-action"
    client = TestClient(app, base_url="https://testserver")
    headers = account(client)
    course, scope, auth, run = prepare_step_fixture(
        client, headers, adapter, step_trial=StepTrialLimits(3, 2 * 1024 * 1024, 3 * 1024 * 1024),
    )
    assert run() and not run()
    job = client.get(f"{URL}/{course}", headers={"X-Course-Protocol": "2"}).json()
    assert job["error_code"] == "ENGINE_REJECTED_OUTPUT"
    assert job["resume_blocker"] == "TRIAL_CALL_LIMIT" and not job["resume_available"]
    assert step_resume(client, course, headers, job["revision"]).status_code == 409
    assert step_trial_totals(scope, auth)["used_calls"] == len(adapter.calls) == 3


@pytest.mark.parametrize(("mode", "length"), [("early", 12), ("late", 14), ("retry", 20)])
def test_step_handout_independent_of_classroom_size(setup, monkeypatch, mode, length):
    from pathlib import Path

    from app.services.course_step_worker import LimitedStepWorker, StepTrialLimits

    adapter, builds = setup
    skill = mode != "retry"
    if skill:
        monkeypatch.setenv("EDUMIND_OM_ENABLE_PROCEDURAL_SKILL", "1")
        monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "web/tests/e2e"))
        from native_skills import EXAMPLES, SkillAdapter

        adapter = SkillAdapter()
        adapter.length = length
        goal = EXAMPLES[0][0]
    else:
        adapter.scene_types = ["slide"] * length
        adapter.handout_failure = True
        goal = GOAL

    monkeypatch.setenv("EDUMIND_OM_MAX_MODEL_CALLS", "1")
    monkeypatch.setenv("EDUMIND_OM_MAX_PROMPT_BYTES", "1")
    client = TestClient(app, base_url="https://testserver")
    headers = account(client)
    classroom_calls = 1 + 2 * length
    handout_calls = 2 if mode == "retry" else 1
    course, scope, auth, _ = prepare_step_fixture(
        client, headers, adapter, step_trial=StepTrialLimits(
            classroom_calls + handout_calls, 2 * 1024 * 1024, 3 * 1024 * 1024,
        ), step_handout=True, goal=goal, task_engine_mode=skill,
    )
    protocol = {"X-Course-Protocol": "2"}
    path = f"{URL}/{course}"
    sent = {"classroom": [], "handout": []}

    async def exercise(sessions):
        async def reply(request):
            branch = ("handout" if "edumind.course-handout.v1" in request.messages[0].content
                      else "classroom")
            sent[branch].append(sum(len(message.content.encode()) for message in request.messages))
            if branch == "classroom" and len(sent[branch]) == 2 and mode == "early":
                # A classroom request already occupies a slot when the handout is claimed.
                before = client.get(path + "/classroom", headers=protocol).json()
                assert await runner.run("handout")
                handout = client.get(path + "/handout", headers=protocol).json()
                assert handout["status"] == "ready" and handout["calls_used"] == 1
                assert client.get(path + "/classroom", headers=protocol).json() == before
            return await adapter.generate_text(request)

        runner = LimitedStepWorker(sessions, auth, reply)
        assert not await runner.run("handout")
        assert await runner.run()
        final = client.get(path + "/classroom", headers=protocol).json()
        assert final["job"]["status"] == "succeeded", final["job"]
        assert final["job"]["progress"]["completed"] == length
        assert final["job"]["progress"]["calls_used"] == classroom_calls
        assert final["job"]["budget"] is None
        if mode != "early":
            assert await runner.run("handout")
        handout = client.get(path + "/handout", headers=protocol).json()
        if mode == "retry":
            assert handout["status"] == "failed" and handout["retry_available"]
            revision = handout["revision"]
            first = step_resume(client, course, headers, revision, "handout/retry")
            replay = step_resume(client, course, headers, revision, "handout/retry")
            assert first.status_code == 202 and replay.status_code == 200
            adapter.handout_failure = False
            assert await runner.run("handout")
            handout = client.get(path + "/handout", headers=protocol).json()
        assert handout["status"] == "ready", handout
        assert handout["policy"] == "step" and handout["calls_used"] == handout_calls
        assert client.get(path + "/classroom", headers=protocol).json() == final
        assert not await runner.run() and not await runner.run("handout")
        assert len(sent["classroom"]) == classroom_calls and len(sent["handout"]) == handout_calls
        async with sessions() as db:
            grant = (await db.execute(text("""
                SELECT used_calls,used_bytes,reserved_calls FROM om_run_grants WHERE id=:grant
            """), {"grant": auth.grant})).one()
            assert grant == (classroom_calls + handout_calls, sum(map(sum, sent.values())), 0)
            job = await db.get(CourseGenerationJob, scope.job)
            assert job.progress["prompt_bytes"] == sum(sent["classroom"])
            assert job.progress["handout"]["bytes"] == sum(sent["handout"])
        print(f"dual step: {length} scenes, C={classroom_calls}, H={handout_calls}")

    dbwork(exercise)
    assert not builds


def test_step_handout_can_use_actual_last_grant_without_preallocating_classroom(setup):
    from app.services.course_step_worker import LimitedStepWorker, StepTrialLimits

    adapter, _ = setup
    client = TestClient(app, base_url="https://testserver")
    course, scope, auth, _ = prepare_step_fixture(
        client, account(client), adapter,
        step_trial=StepTrialLimits(3, 1024 * 1024, 2 * 1024 * 1024), step_handout=True,
    )

    async def exercise(sessions):
        async def reply(request):
            if request.messages[0].content.startswith("# Slide Content Generator"):
                assert await runner.run("handout")
            return await adapter.generate_text(request)

        runner = LimitedStepWorker(sessions, auth, reply)
        assert await runner.run()
        assert not await runner.run("handout")
        async with sessions() as db:
            grant = (await db.execute(text("""
                SELECT used_calls,reserved_calls FROM om_run_grants WHERE id=:grant
            """), {"grant": auth.grant})).one()
            assert grant == (3, 0)
            job = await db.get(CourseGenerationJob, scope.job)
            assert job.failure_code == "TRIAL_CALL_LIMIT"
            assert job.progress["handout"]["status"] == "ready"
            assert job.progress["calls_used"] == 2 and job.progress["handout"]["calls"] == 1

    dbwork(exercise)
    assert len(adapter.calls) == 2 and len(adapter.handout_calls) == 1
    assert client.get(f"{URL}/{course}/handout", headers={"X-Course-Protocol": "2"}).json()[
        "status"
    ] == "ready"


def test_step_failure_history_survives_repair_and_separates_private_details(
    setup, monkeypatch, caplog
):
    import subprocess
    import sys

    from app.course_diagnostics import history

    monkeypatch.setattr("app.services.course_step_retry.random.uniform", lambda *_: 0)
    adapter, _ = setup
    client = TestClient(app, base_url="https://testserver")
    session = account(client)
    course, _, _, run = prepare_step_fixture(client, session, adapter)
    adapter.failure = "duplicate-cell"
    adapter.handout_failure = True
    reply = adapter.generate_text

    async def reject_table(request):
        response = await reply(request)
        if request.messages[0].content.startswith("# Slide Content Generator"):
            adapter.call_offset -= 1
        return response

    adapter.generate_text = reject_table
    assert run() and run("handout")
    path = f"{URL}/{course}"
    headers = {"X-Course-Protocol": "2"}
    job = client.get(path, headers=headers).json()
    assert job["status"] == "failed"
    assert step_resume(client, course, session, job["revision"]).status_code == 202
    adapter.failure = ""
    adapter.generate_text = reply
    assert run()
    assert client.get(path, headers=headers).json()["status"] == "succeeded"

    async def inspect(sessions):
        async with sessions() as db:
            assert await history(db, uuid4()) is None
            return await history(db, UUID(course))

    report = dbwork(inspect)
    assert report == dbwork(inspect)
    cli = subprocess.run(
        [sys.executable, "-m", "app.course_diagnostics", str(course)],
        capture_output=True, text=True, timeout=15, check=True,
    )
    assert json.loads(cli.stdout) == json.loads(json.dumps(report, default=str))
    assert report["branches"]["classroom"]["state"] == "succeeded"
    retry, stopped, handout = report["failures"]
    assert retry["outcome"] == "retry_wait" and retry["next_at"]
    assert retry["stop_reason"] is None
    assert stopped["stop_reason"] == "CORRECTION_LIMIT"
    assert stopped["attempt_id"] != retry["attempt_id"]
    for event in (retry, stopped):
        assert event["kind"] == "content" and event["scene_order"] == 1
        assert event["retry_count"] == 1
        detail = event["diagnostic"]
        assert detail["reason"] == "DUPLICATE_CELL_ID"
        assert (detail["element"], detail["row"], detail["cell"]) == (2, 1, 2)
    assert handout["kind"] == "handout" and handout["error_code"] == "DRAFT_STRUCTURE"
    assert handout["diagnostic"]["reason"] == "missing"
    assert handout["diagnostic"]["path"].startswith("$.")
    logs = [event for branch in ("classroom", "handout") for event in usage_events(caplog, branch)
            if event.get("failure_id")]
    assert len(logs) == 3
    for summary, event in zip(logs, report["failures"], strict=True):
        assert summary["course_id"] == course
        for key in ("failure_id", "error_code", "attempt_id", "retry_count", "stop_reason"):
            assert summary[key] == event[key]
    assert "DUPLICATE_CELL_ID" not in caplog.text
    assert handout["diagnostic"]["path"] not in caplog.text
    for private in ("REJECTED_PRIVATE_TEXT", "sensitive-cell", GOAL, session["Idempotency-Key"]):
        assert private not in caplog.text and private not in str(report)
