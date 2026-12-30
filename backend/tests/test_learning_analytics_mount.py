"""Check the mounted learning analytics contract and lifespan cleanup."""

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from test_basic_quiz_answers import paper  # noqa: F401
from test_basic_quiz_api import browsers  # noqa: F401
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_learning_activity_positions import command, endpoint, send
from test_quiz_followup_common import submitted

from app.main import app
from app.services.course_step_store import one, query
from app.services.learning_history import read_events
from app.services.learning_positions import learning_material

SPEC = json.loads((Path(__file__).parents[2] / "docs/api/openapi.yaml").read_text())
PREFIX = "/api/learning-analysis/"


def test_registered_analytics_contract():
    routes = {
        (path, method): info["operationId"]
        for path, verbs in app.openapi()["paths"].items()
        if path.startswith(PREFIX) or "/analysis" in path or "/learning-profile" in path
        or path.endswith("/learning-position")
        for method, info in verbs.items()
    }
    assert len(routes) == 12
    for (path, method), operation in routes.items():
        contract = SPEC["paths"][path][method]
        assert contract["operationId"] == operation
        assert contract["security"] == [{"sessionCookie": []}]
        for value in contract["responses"].values():
            assert value["headers"]["Cache-Control"]["schema"]["const"] == "no-store"
            Draft202012Validator.check_schema(value["content"]["application/json"]["schema"])


def validate(name, data):
    Draft202012Validator({
        **SPEC["components"]["schemas"][name], "components": SPEC["components"],
    }).validate(data)


def test_lifespan_retention_preserves_latest_position_and_original(paper, monkeypatch):  # noqa: F811
    actor, _, _, _, _, body, _ = paper
    path, params = endpoint(body["course_id"])
    course = UUID(body["course_id"])
    _, _, submission, _, _ = submitted(paper)
    original = f"/api/courses/{course}/basic-quiz/submissions/{submission}"
    before = actor.get(original).json()
    current = actor.get(path, params=params).json()
    validate("AnalysisPosition", current)
    receipt = send(actor, path, command(current))
    validate("AnalysisPositionReceipt", receipt)
    validate("AnalysisHistory", actor.get(PREFIX + "history").json())
    validate("AnalysisOverview", actor.get(PREFIX + "overview").json())
    validate("CourseAnalysis", actor.get(f"/api/courses/{course}/analysis").json())

    async def age(sessions):
        async with sessions.begin() as db:
            await query(db, """
                UPDATE learning_activity_index
                SET occurred_at=clock_timestamp()-interval '8761 hours'
                WHERE course_id=:course AND source='position'
            """, course=course)
            await query(db, """
                UPDATE learning_position_receipts SET expires_at=clock_timestamp()-interval '1 hour'
                WHERE course_id=:course
            """, course=course)

    owner = UUID(actor.get("/api/auth/session").json()["user"]["id"])

    async def review_after_version_change(sessions):
        async with sessions() as db:
            material = await learning_material(db, owner, course, None)
            upgraded = replace(material, version="f" * 64)
            watermark = await one(db, """
                SELECT last_seq FROM learning_activity_watermarks WHERE owner_id=:owner
            """, owner=owner)
            events = await read_events(
                db, owner, datetime.now(UTC), watermark["last_seq"], None,
                materials={course: upgraded},
            )
            check = {event.kind: event.detail["locator"] for event in events}
            assert check["classroom"] is None
            assert check["quiz"]["submission_id"] == str(submission)

    dbwork(review_after_version_change)
    dbwork(age)
    monkeypatch.setenv("EDUMIND_PRODUCT_MODE", "catalog_only")
    with TestClient(app, base_url="https://testserver", cookies=actor.cookies) as restarted:
        assert restarted.get(path, params=params).json()["locator"] == receipt["locator"]

        async def cleared(sessions):
            for _ in range(30):
                async with sessions() as db:
                    counts = await one(db, """
                        SELECT (SELECT count(*) FROM learning_activity_index
                                WHERE course_id=:course AND source='position') AS details,
                               (SELECT count(*) FROM learning_position_receipts
                                WHERE course_id=:course) AS receipts
                    """, course=course)
                    if not counts["details"] and not counts["receipts"]:
                        return
                await asyncio.sleep(.1)
            pytest.fail("The mounted retention worker did not clean expired data")

        dbwork(cleared)
        assert restarted.get(original).json() == before
        assert restarted.get(path, params=params).json()["locator"] == receipt["locator"]
        assert restarted.get(PREFIX + "overview").json()["totals"]["completed_exercises"] == 1


def test_mounted_profile_contract_and_course_advice(paper):  # noqa: F811
    actor, other, _, _, _, body, _ = paper
    prefix = f"/api/courses/{body['course_id']}"
    version = {"course_version": body["course_version"]}
    profile = prefix + "/learning-profile"
    assert other.get(profile).status_code == 404
    assert actor.get(profile + "/behaviors/invalid", params=version).status_code == 422
    for path, name, params in (
        (profile, "LearningProfile", {}),
        (profile + "/behaviors/independent", "ProfileBehaviorPage", version),
        (prefix + "/analysis/recommendations", "CourseRecommendations", version),
    ):
        reply = actor.get(path, params=params)
        assert reply.status_code == 200, reply.text
        assert reply.headers["cache-control"] == "no-store"
        validate(name, reply.json())
    submitted(paper)
    data = actor.get(profile).json()
    validate("LearningProfile", data)
    assert data["state"] == "ready"
    assert data["evaluation"]["result"] is None
    assert actor.get(prefix + "/analysis/extensions/unknown", params=version).status_code == 404
