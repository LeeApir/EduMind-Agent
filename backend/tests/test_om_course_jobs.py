"""Exercise the real app, PostgreSQL and embedded Node engine with a fake Provider adapter."""

import asyncio
import json
import re
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
import test_free_course_api
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import SQLAlchemyError
from test_free_course_api import dbwork

from app.main import app
from app.models.om_course_job import OmCourseJob
from app.services import om_course_jobs
from app.services.provider_gateway import (
    ProviderError,
    ProviderErrorCode,
    ProviderGateway,
    TextRequest,
    TextResult,
)

migrate = test_free_course_api.migrate
URL = "/api/om-course-jobs"
GOAL = "空表依次插入 4 和 7，解释两次指针赋值顺序"
TITLE = "单链表头插法"
SLIDE = "先接旧链，再更新表头"
CAPTION = "把 7 的 next 指向 4，再更新 head，得到 7 → 4 → NULL。"
TERMINAL = {"succeeded", "failed"}


class ReplayAdapter:
    def __init__(self):
        self.calls = []
        self.failure = ""
        self.pause = ""
        self.release = threading.Event()

    async def generate_text(self, request: TextRequest) -> TextResult:
        system, user = request.messages
        assert (system.role, user.role) == ("system", "user")
        assert request.max_output_tokens and not request.images
        if system.content.startswith("# Scene Outline Generator"):
            stage = "outline"
            assert GOAL in user.content
            value = {
                "courseTitle": TITLE,
                "languageDirective": "用中文讲解。",
                "outlines": [
                    {
                        "id": "head-insertion",
                        "type": "slide",
                        "title": SLIDE,
                        "description": "对照 next 和 head 的顺序。",
                        "keyPoints": ["先接旧链"],
                    }
                ],
            }
        elif system.content.startswith("# Slide Content Generator"):
            stage = "scene-content"
            assert SLIDE in user.content
            value = {
                "elements": [
                    {
                        "type": "text",
                        "left": 50,
                        "top": 50,
                        "width": 700,
                        "height": 60,
                        "content": "<p>7 → 4 → NULL</p>",
                        "defaultFontName": "Arial",
                        "defaultColor": "#333333",
                    }
                ],
            }
            if self.failure == "engine":
                value = {}
            if self.failure == "admission":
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
        else:
            assert system.content.startswith("# Slide Action Generator")
            stage = "scene-actions"
            ID = re.search(r'- id: "([^"]+)", type: "text"', user.content)
            assert ID and "7 → 4 → NULL" in user.content
            value = [
                {"type": "action", "name": "spotlight", "params": {"elementId": ID.group(1)}},
                {"type": "text", "content": CAPTION},
            ]
        self.calls.append(stage)
        if stage == self.pause:
            while not self.release.is_set():
                await asyncio.sleep(0.01)
        if self.failure == "provider" and stage == "scene-content":
            raise ProviderError(ProviderErrorCode.RATE_LIMITED)
        return TextResult(json.dumps(value, ensure_ascii=False), "fixed-response")


@pytest.fixture
def setup(monkeypatch) -> Iterator[tuple[ReplayAdapter, list]]:
    monkeypatch.setenv("EDUMIND_DATABASE_URL", test_free_course_api.database_url())
    monkeypatch.setenv("EDUMIND_PRODUCT_MODE", "dynamic")
    monkeypatch.setenv("EDUMIND_OM_GENERATION_DEV", "1")
    monkeypatch.setattr("app.services.om_course_jobs.POLL_SECONDS", 0.05)
    adapter = ReplayAdapter()
    builds = []

    def gateway():
        builds.append(1)
        return ProviderGateway(adapter)

    monkeypatch.setattr("app.core.provider_factory.build_default_provider_gateway", gateway)
    yield adapter, builds


def guest(client):
    created = client.post("/api/auth/guest")
    assert created.status_code == 201
    return {
        "X-CSRF-Token": created.json()["csrf_token"],
        "Idempotency-Key": str(uuid4()),
    }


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
            "mode": "dynamic", "om_generation_available": True,
        }
        headers = guest(client)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.map(lambda _: submit(client, headers), range(2))
        assert {first.status_code, second.status_code} == {200, 202}
        assert first.json()["job_id"] == second.json()["job_id"]
        assert first.json()["goal"] == GOAL
        assert "idempotency_key" not in first.json()
        course_id = first.json()["course_id"]
        assert first.headers["Location"] == second.headers["Location"] == f"{URL}/{course_id}"
        path = first.headers["Location"]
        wait_for(client, path, lambda job: job["stage"] == "scene-content")
        assert client.get(f"/api/free-courses/{course_id}").status_code == 404
        assert submit(client, headers, "同一键下的另一个目标").status_code == 409
        with TestClient(app, base_url="https://testserver") as other:
            guest(other)
            assert other.get(path).status_code == 404
            assert other.get(f"/api/free-courses/{course_id}").status_code == 404
            assert builds == [1]
            adapter.release.set()
            done = wait_for(client, path, lambda job: job["status"] in TERMINAL)
            assert done["status"] == "succeeded" and done["stage"] == "assembly", done
            assert other.get(f"/api/free-courses/{course_id}").status_code == 404
        assert submit(client, headers).json() == done
        cookies = dict(client.cookies)

    monkeypatch.setenv("EDUMIND_PRODUCT_MODE", "catalog_only")
    with TestClient(app, base_url="https://testserver", cookies=cookies) as reopened:
        assert reopened.get(path).json() == done
        course = reopened.get(f"/api/free-courses/{course_id}").json()["om_classroom"]
        assert course["title"] == TITLE and course["scene"]["stageId"] == course_id
        canvas = course["scene"]["content"]["canvas"]
        assert course["scene"]["actions"][0]["elementId"] == canvas["elements"][0]["id"]
        assert course["scene"]["actions"][1]["text"] == CAPTION
    assert adapter.calls == ["outline", "scene-content", "scene-actions"]
    assert builds == [1]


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
        headers = guest(client)
        accepted = submit(client, headers)
        path = accepted.headers["Location"]
        course_id = accepted.json()["course_id"]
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
        headers = guest(client)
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
    headers = guest(client)
    accepted = submit(client, headers)
    path = accepted.headers["Location"]
    job_id = UUID(accepted.json()["job_id"])

    async def expire(sessions):
        async with sessions.begin() as db:
            await db.execute(
                update(OmCourseJob)
                .where(OmCourseJob.id == job_id)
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
            return await db.scalar(select(OmCourseJob.state).where(OmCourseJob.id == job_id))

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
        headers = guest(client)
        assert submit(client, headers).status_code == 409
        assert submit(client, {"Idempotency-Key": headers["Idempotency-Key"]}).status_code == 403
    monkeypatch.setenv("EDUMIND_PRODUCT_MODE", "dynamic")
    monkeypatch.delenv("EDUMIND_OM_GENERATION_DEV")
    with TestClient(app, base_url="https://testserver", cookies=dict(client.cookies)) as disabled:
        assert disabled.get("/api/runtime").json() == {"mode": "dynamic"}
        assert submit(disabled, headers).status_code == 409
    assert not builds and not adapter.calls


def test_shutdown_keeps_its_cancellation_if_the_failure_cannot_be_stored(setup, monkeypatch):
    async def check():
        started = asyncio.Event()

        async def hold(*args):
            started.set()
            await asyncio.Future()

        async def db_unavailable(*args):
            raise SQLAlchemyError("database unavailable")

        monkeypatch.setattr(om_course_jobs, "run_engine", hold)
        monkeypatch.setattr(om_course_jobs, "_fail", db_unavailable)
        job = OmCourseJob(id=uuid4(), course_id=uuid4(), goal=GOAL)
        worker = asyncio.create_task(om_course_jobs._execute(None, job))
        await asyncio.wait_for(started.wait(), 1)
        worker.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(worker, 1)

    asyncio.run(check())
