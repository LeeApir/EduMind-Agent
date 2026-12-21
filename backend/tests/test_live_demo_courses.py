"""Exercise the local shared catalog's readiness and version selection."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from test_generated_classrooms import artifact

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


def test_latest_usable_version_wins_when_head_unavailable(monkeypatch):
    first, second = SimpleNamespace(id=uuid4()), SimpleNamespace(id=uuid4())
    newest, ready, older = (SimpleNamespace(version=i) for i in [3, 2, 1])
    rows = [(first, newest), (first, ready), (first, older), (second, newest)]
    db = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(all=lambda: rows)))
    read = AsyncMock(side_effect=[None, {"item": {"version": 2}}, {"item": {"version": 3}}])
    monkeypatch.setattr(demos, "read_course_version", read)

    async def read_catalog():
        return [item async for item in demos.ready_courses(db, {})]

    assert asyncio.run(read_catalog()) == [
        {"item": {"version": 2}},
        {"item": {"version": 3}},
    ]
    assert [call.args[2].version for call in read.await_args_list] == [3, 2, 3]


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
