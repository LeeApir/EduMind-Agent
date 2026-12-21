"""The deployed app must leave queued legacy work untouched and reject new writes."""

import asyncio
import os
import subprocess
import sys
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from legacy_generation.free_course_recovery import Recovery
from legacy_generation.free_course_revision import Revisions
from legacy_generation.free_course_scheduler import Scheduler
from legacy_generation.free_course_tutor import TutorTurns
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api import classroom, learning_sessions
from app.core.database import create_database_engine
from app.main import app
from app.models.auth import User
from app.services.durable_job_dispatch import TASK_NAME
from app.workers.animation_consumer import build_consumer


@pytest.mark.skipif(not os.getenv("EDUMIND_TEST_DATABASE_URL"), reason="isolated DB required")
@pytest.mark.parametrize(
    ("mode", "head_development"),
    [("catalog_only", "1"), ("dynamic", "0"), ("dynamic", "1")],
)
def test_legacy_writes_and_background_processing_are_inactive(monkeypatch, mode, head_development):
    monkeypatch.setenv("EDUMIND_PRODUCT_MODE", mode)
    monkeypatch.setenv("EDUMIND_DATABASE_URL", os.environ["EDUMIND_TEST_DATABASE_URL"])
    monkeypatch.setenv("EDUMIND_HEAD_GOAL_DEVELOPMENT", head_development)
    enqueue_head_goal = AsyncMock()
    monkeypatch.setitem(
        sys.modules,
        "app.services.head_course_generation",
        SimpleNamespace(development_enabled=lambda: True, enqueue=enqueue_head_goal),
    )
    for route in (learning_sessions, classroom):
        monkeypatch.setitem(app.dependency_overrides, route.provider_gateway, _unexpected_gateway)
    background_calls = {method: AsyncMock() for method in ("work", "claim", "deliver")}
    for method, call in background_calls.items():
        monkeypatch.setattr(Scheduler, method, call)

    async def seed_or_remove(owner, *, remove=False):
        engine = create_database_engine()
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            if remove:
                async with sessions.begin() as db:
                    await db.execute(delete(User).where(User.id == owner))
            else:
                return await Scheduler(sessions).enqueue(owner, "学习数组", key=str(uuid4()))
        finally:
            await engine.dispose()

    with TestClient(app, base_url="https://testserver") as client:
        response = client.post("/api/auth/guest")
        assert response.status_code == 201
        guest = response.json()
        owner = UUID(guest["user"]["id"])
        try:
            queued = asyncio.run(seed_or_remove(owner))
            course = f"/api/free-courses/{queued['course_id']}"
            operation = f"{course}/operations/{queued['operation_id']}"
            before = client.get(operation).json()
            assert before["state"] == "queued"
            routes = [
                ("/api/free-courses", {"goal": "学习数组"}, "FREE_COURSE_DISABLED"),
                *[
                    (f"{course}/operations", {"kind": kind}, "FREE_COURSE_DISABLED")
                    for kind in ("resume", "clarify", "revise_scene", "adjust_outline")
                ],
                (f"{course}/tutor-turns", {"message": "为什么？"}, "FREE_COURSE_DISABLED"),
                ("/api/learning-sessions", {"goal": "学习数组"}, "FEATURE_UNAVAILABLE"),
                (
                    f"/api/learning-units/{uuid4()}/classroom/messages",
                    {"text": "继续讲解", "scene_version": 1},
                    "FEATURE_UNAVAILABLE",
                ),
                (
                    f"/api/learning-units/{uuid4()}/classroom/scenes/intro/reexplanations",
                    {"action": "simpler", "base_scene_version": 1},
                    "FEATURE_UNAVAILABLE",
                ),
            ]
            with ExitStack() as stack:
                execution_calls = [
                    stack.enter_context(patch.object(service, method, new_callable=AsyncMock))
                    for service, method in [
                        (Scheduler, "enqueue"),
                        (Recovery, "start"),
                        (Revisions, "start"),
                        (TutorTurns, "enqueue"),
                    ]
                ]
                for path, body, catalog_code in routes:
                    assert client.post(path, json=body).status_code == 403
                    rejected = client.post(
                        path,
                        json=body,
                        headers={
                            "X-CSRF-Token": guest["csrf_token"],
                            "Idempotency-Key": str(uuid4()),
                            "If-Match-Classroom-Revision": "1",
                        },
                    )
                    assert rejected.status_code == 409, rejected.text
                    assert rejected.json()["code"] == (
                        catalog_code if mode == "catalog_only" else "FREE_COURSE_DISABLED"
                    )
                assert client.get(course).status_code == 200
                assert client.get(operation).json() == before
                courses = client.get("/api/free-courses").json()["items"]
                assert [item["course_id"] for item in courses] == [queued["course_id"]]
                headers = {
                    "X-CSRF-Token": guest["csrf_token"],
                    "Idempotency-Key": str(uuid4()),
                }
                stopped = client.post(operation + "/cancel", json={}, headers=headers)
                assert stopped.status_code == 200
                terminal = stopped.json()
                assert terminal["state"] == "cancelled"
                assert terminal["steps"][0]["state"] == "cancelled"
                assert terminal["budget"]["attempts_used"] == 0
                assert (
                    client.post(operation + "/cancel", json={}, headers=headers).json() == terminal
                )
                with TestClient(
                    app, base_url="https://testserver", cookies=client.cookies
                ) as reopened:
                    assert reopened.get(operation).json() == terminal
                    after = before["last_event_id"]
                    stream = reopened.get(operation + "/events", params={"after": after})
                    assert stream.status_code == 200
                    assert [
                        line.removeprefix("event: ")
                        for line in stream.text.splitlines()
                        if line.startswith("event: ")
                    ] == ["cancel_requested", "done"]
                    assert (
                        reopened.get(
                            operation + "/events",
                            params={
                                "after": terminal["last_event_id"],
                            },
                        ).status_code
                        == 204
                    )
                for mock in [*execution_calls, enqueue_head_goal]:
                    mock.assert_not_called()
        finally:
            asyncio.run(seed_or_remove(owner, remove=True))
    for call in background_calls.values():
        call.assert_not_called()


def _unexpected_gateway():
    pytest.fail("Retired routes must reject the request before constructing a model gateway")


def test_background_consumer_only_registers_animation(monkeypatch):
    monkeypatch.setenv("EDUMIND_ANIMATION_BROKER_URL", "redis://127.0.0.1:6379/0")
    consumer = build_consumer()
    try:
        assert set(consumer.tasks) == {TASK_NAME}
    finally:
        consumer.close()


def test_application_does_not_load_retired_generation_modules():
    command = """
import importlib.util
import sys
from app.main import app
for module in (
    'app.services.free_course_scheduler', 'app.services.free_course_recovery',
    'app.services.free_course_tutor_scheduler', 'app.api.hybrid_learning',
    'app.api.hybrid_reexplanation',
):
    assert importlib.util.find_spec(module) is None, module
for module in (
    'app.agents.free_course_planning', 'app.agents.free_scene_generation',
    'app.services.free_course_planning', 'app.services.free_scene_generation',
):
    assert module not in sys.modules, module
assert not any(module.startswith('legacy_generation') for module in sys.modules)
"""
    subprocess.run([sys.executable, "-c", command], check=True)
