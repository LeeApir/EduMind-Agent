"""Read-only demo materials mounted only by the loopback live-reuse launcher."""

import json
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.database import database_session_factory
from app.models.free_course import FreeCourse
from app.services.free_course_snapshots import SnapshotError
from app.services.free_scene_availability import read_ready_scene

ROOT = Path(__file__).resolve().parents[1]
TITLES = {"head": "空链表头插", "stack": "栈与后进先出", "queue": "队列", "binary-search": "二分查找"}


def saved_course_bindings():
    package = ROOT / "docs/acceptance"
    sources = {
        "head": "phase-1.5-shared-live-reuse-t127/head-browser-verification.json",
        "stack": "phase-1.5-shared-live-reuse-t127/stack-browser-verification.json",
        "queue": "phase-1.5-shared-live-reuse-t127/queue-browser-verification.json",
        "binary-search": "phase-1.5-binary-search-program-frames-t130/browser-verification.json",
    }
    return [
        {**json.loads((package / path).read_bytes())["binding"], "topic": topic}
        for topic, path in sources.items()
    ]



def response(body):
    return JSONResponse(body, headers={"Cache-Control": "no-store"})


async def read_demo(db: AsyncSession, binding: dict):
    cid = UUID(binding["course_id"])
    course = await db.get(FreeCourse, cid)
    if course is None:
        return None
    try:
        scene = await read_ready_scene(
            db, course.user_id, cid, version=binding["version"], scene_id=UUID(binding["scene_id"]),
        )
    except SnapshotError:
        return None
    source = scene.get("generation_source", {})
    if (
        scene["scene_version_id"] != binding["scene_version_id"]
        or source.get("candidate_digest") != binding["candidate_digest"]
    ):
        return None
    fields = {
        "text": ("kind", "anchor_id", "markdown"),
        "code": ("kind", "anchor_id", "source"),
        "visualization": ("kind", "anchor_id", "visualization_type", "text_alternative", "steps"),
    }
    blocks = []
    questions = []
    for block in scene["blocks"]:
        kind = block["kind"]
        if kind in fields:
            public_block = {key: block[key] for key in fields[kind]}
            if kind == "code":
                public_block["language"] = "c"
            blocks.append(public_block)
        elif kind == "exercise" and not block.get("disabled"):
            questions.extend({"question": item["question"]} for item in block["items"])
    topic = binding["topic"]
    item = dict(topic=topic, title=TITLES[topic], course_id=str(cid),
                original_goal=course.original_goal, version=binding["version"])
    projection = {key: scene[key] for key in ("course_id", "course_version", "scene_id", "scene_version_id", "actions")}
    projection.update(blocks=blocks, generation_source={
        key: source[key] for key in ("origin", "candidate_digest", "prompt_version")
    })
    return dict(item=item, scene=projection, questions=questions)


def router() -> APIRouter:
    entries = {binding["topic"]: binding for binding in saved_course_bindings()}
    demos = APIRouter(prefix="/api/demo-courses", include_in_schema=False)
    sessions_dependency = Depends(database_session_factory)

    @demos.get("")
    async def list_demos(sessions: Annotated[async_sessionmaker[AsyncSession], sessions_dependency]):
        async with sessions() as db:
            items = []
            for binding in entries.values():
                demo = await read_demo(db, binding)
                if demo is not None:
                    items.append(demo["item"])
        return response({"items": items})

    @demos.get("/{topic}")
    async def demo_course(topic: str, sessions: Annotated[async_sessionmaker[AsyncSession], sessions_dependency]):
        binding = entries.get(topic)
        if binding is not None:
            async with sessions() as db:
                demo = await read_demo(db, binding)
            if demo is not None:
                return response(demo)
        raise HTTPException(status_code=404, detail="Demo course unavailable.")

    return demos
