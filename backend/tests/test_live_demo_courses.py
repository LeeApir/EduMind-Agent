"""Exercise the local shared catalog's readiness and version selection."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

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
