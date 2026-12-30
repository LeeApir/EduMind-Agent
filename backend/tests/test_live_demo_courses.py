"""Exercise the local shared catalog's readiness and version selection."""

import asyncio
import json
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_account_isolation import publish, register
from test_accounts import guest, origin, url
from test_generated_classrooms import artifact

from app.core.auth import AuthFailure
from app.main import app, auth_failure_handler
from scripts import generated_course_catalog
from scripts import live_demo_courses as demos


def test_complete_shared_version_keeps_every_scene_and_only_question_text(monkeypatch):
    course = SimpleNamespace(id=uuid4(), user_id=uuid4())
    scene_ids = [str(uuid4()), str(uuid4())]
    bindings = [{"scene_id": sid, "scene_version_id": str(uuid4())} for sid in scene_ids]
    version = SimpleNamespace(version=3, plan_id=uuid4(), manifest_json={"scenes": bindings})
    availability = AsyncMock(return_value={"all_scenes_ready": True, "scenes": bindings})
    monkeypatch.setattr(demos, "read_availability", availability)
    plan = {
        "title": "树的遍历",
        "scenes": [{"scene_id": sid, "title": f"场景 {i}"} for i, sid in enumerate(scene_ids)],
    }
    monkeypatch.setattr(
        demos,
        "SnapshotRepository",
        lambda *_args: SimpleNamespace(get_plan=AsyncMock(return_value=plan)),
    )

    def scene_data(_db, _owner, cid, *, version, scene_id):
        return {
            "course_id": str(cid),
            "course_version": version,
            "scene_id": str(scene_id),
            "scene_version_id": bindings[scene_ids.index(str(scene_id))]["scene_version_id"],
            "actions": [],
            "diagnostics": {"internal": "hidden"},
            "blocks": [
                {"kind": "text", "anchor_id": "text", "markdown": "遍历树"},
                {
                    "kind": "exercise",
                    "items": [{"question": "先访问哪个结点？", "answer_key": "根"}],
                },
            ],
        }

    read_scene = AsyncMock(side_effect=scene_data)
    monkeypatch.setattr(demos, "read_ready_scene", read_scene)
    payload = asyncio.run(demos.read_course_version(None, course, version, None))
    assert payload["item"]["topic"] == str(course.id)
    assert [entry["title"] for entry in payload["scenes"]] == ["场景 0", "场景 1"]
    assert payload["scenes"][1]["questions"] == [{"question": "先访问哪个结点？"}]
    assert "diagnostics" not in payload["scenes"][1]["scene"]

    availability.return_value["all_scenes_ready"] = False
    assert asyncio.run(demos.read_course_version(None, course, version, None)) is None
    assert read_scene.await_count == 2


def test_only_manifest_version_is_queried(monkeypatch):
    course = SimpleNamespace(id=uuid4())
    version = SimpleNamespace(version=2)
    binding = dict(version=2, topic="head", scene_id="scene", scene_version_id="v2")
    db = SimpleNamespace(
        execute=AsyncMock(return_value=SimpleNamespace(one_or_none=lambda: (course, version)))
    )
    read = AsyncMock(return_value={"scenes": [{"scene": binding}]})
    monkeypatch.setattr(demos, "read_course_version", read)

    async def read_catalog():
        return [item async for item in demos.ready_courses(db, {course.id: binding})]

    assert len(asyncio.run(read_catalog())) == 1
    assert read.await_args.args[2].version == 2
    read.return_value = {"scenes": [{"scene": {**binding, "scene_version_id": "v3"}}]}
    assert asyncio.run(read_catalog()) == []


@pytest.mark.skipif(not url, reason="isolated PostgreSQL needed")
def test_catalog_permissions(monkeypatch, tmp_path):
    monkeypatch.setenv("EDUMIND_DATABASE_URL", url)
    monkeypatch.setattr(generated_course_catalog, "DIRECTORY", tmp_path)
    api = FastAPI(lifespan=app.router.lifespan_context)
    api.add_exception_handler(AuthFailure, auth_failure_handler)

    def client():
        return TestClient(api, base_url=origin, headers={"Origin": origin})

    from test_course_library import fetch_cover

    from app.api import auth, catalog, course_library

    api.include_router(auth.router)
    api.include_router(catalog.router)
    api.include_router(course_library.router)
    demos.mount_test_catalog(api)
    cid = uuid4()
    data = artifact(cid, "测试课")
    generated_course_catalog.register(
        cid, {"title": "测试课", "language_directive": "中文", "scene": data["scene"]}, "pending"
    )
    path = tmp_path / f"{cid}.json"
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({str(cid): sha256(path.read_bytes()).hexdigest()}))
    release, _ = asyncio.run(publish())
    base = "/api/demo-courses"
    with client() as authorized, client() as other, client() as visitor:
        user = register(authorized)
        register(other)
        guest(visitor)
        for value in ("", "invalid"):
            monkeypatch.setenv("EDUMIND_TEST_CATALOG_USER_ID", value)
            assert authorized.get(base).status_code == 404
        monkeypatch.setenv("EDUMIND_TEST_CATALOG_USER_ID", str(user))
        for browser, status in [(visitor, 403), (other, 404), (authorized, 200)]:
            assert browser.get("/api/auth/session").json()["capabilities"][
                "test_course_catalog"
            ] == (status == 200)
            assert browser.get(base).status_code == status
            assert browser.get(f"{base}/{cid}").status_code == status
            assert browser.get("/api/shared-courses/" + release).status_code == 200
            assert "answer" not in browser.get("/api/shared-courses/" + release).text
            assert browser.get("/api/shared-courses/" + str(cid)).status_code == 404
            for alias in demos.TITLES:
                assert browser.get(f"{base}/{alias}").status_code == (
                    404 if status == 200 else status
                )
        items = authorized.get(base).json()["items"]
        assert len(items) == 1
        key = items[0]["cover"]["key"]
        assert items[0]["cover"]["kind"] == "first_scene"
        assert authorized.get(f"{base}/{cid}").json()["item"]["cover"] == items[0]["cover"]
        fetch_cover(authorized, "test", cid, key)
        fetch_cover(other, "test", cid, key, 404)
        fetch_cover(visitor, "test", cid, key, 404)
        fetch_cover(authorized, "personal", cid, key, 404)
        with monkeypatch.context() as revoked:
            revoked.setenv("EDUMIND_TEST_CATALOG_USER_ID", str(uuid4()))
            fetch_cover(authorized, "test", cid, key, 404)
        fetch_cover(authorized, "test", cid, key)
        assert authorized.get(f"{base}/{uuid4()}").status_code == 404
        path.write_bytes(path.read_bytes() + b" ")
        fetch_cover(authorized, "test", cid, key, 404)
        assert authorized.get(f"{base}/{cid}").status_code == 404
        assert authorized.get(base).json()["items"] == []


def test_explicitly_failed_reviews_are_excluded():
    assert demos.teaching_available({})
    assert not demos.teaching_available(
        {"generation_source": {"teaching_review": {"verdict": "needs_revision"}}}
    )
    assert not demos.teaching_available(
        {"replay_source": {"historical_stage": "first_draft_teaching_failed"}}
    )


def test_registered_om_preview_exposes_only_admitted_artifact(monkeypatch, tmp_path):
    monkeypatch.setattr(generated_course_catalog, "DIRECTORY", tmp_path)
    course_id = uuid4()
    result = artifact(course_id, "测试课")
    element = result["scene"]["content"]["canvas"]["elements"][0]
    element["content"] = "<p>测试课</p><script>drop-me</script>"
    generated_course_catalog.register(
        course_id,
        {
            "title": result["courseTitle"],
            "language_directive": result["languageDirective"],
            "scene": result["scene"],
            "original_goal": "Do not share",
        },
        "teaching_failed",
    )
    view = generated_course_catalog.read_shared_classroom(course_id)
    assert view["item"]["review"] == "teaching_failed"
    assert set(view["om_classroom"]) == {"title", "language_directive", "scene"}
    assert (
        view["om_classroom"]["scene"]["content"]["canvas"]["elements"][0]["content"]
        == "<p>测试课</p>"
    )
    assert generated_course_catalog.read_shared_classroom(uuid4()) is None
    invalid_id = uuid4()
    (tmp_path / f"{invalid_id}.json").write_text((tmp_path / f"{course_id}.json").read_text())
    assert generated_course_catalog.read_shared_classroom(invalid_id) is None
    assert list(generated_course_catalog.list_shared_classrooms()) == [view["item"]]


def test_registered_complete_test_course_keeps_scene_order(monkeypatch, tmp_path):
    monkeypatch.setattr(generated_course_catalog, "DIRECTORY", tmp_path)
    course_id = uuid4()
    scenes = [artifact(course_id, title)["scene"] for title in ("开始", "最后一幕")]
    for order, scene in enumerate(scenes, 1):
        scene.update(order=order, id=f"scene-{order}", outlineId=f"outline-{order}")
    outlines = [
        {
            "id": scene["outlineId"],
            "type": scene["type"],
            "title": scene["title"],
            "order": scene["order"],
        }
        for scene in scenes
    ]
    generated_course_catalog.register(
        course_id,
        {"title": "整课", "language_directive": "中文", "outlines": outlines, "scenes": scenes},
        "pending",
    )
    view = generated_course_catalog.read_shared_classroom(course_id)
    assert view["om_classroom"]["outlines"] == outlines
    assert [scene["title"] for scene in view["om_classroom"]["scenes"]] == ["开始", "最后一幕"]
