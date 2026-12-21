"""Shared ready courses mounted only by the loopback live-reuse launcher."""

import ipaddress
import json
import sys
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from app.core.database import database_session_factory
from app.models.free_course import FreeCourse, FreeCourseVersion
from app.services.free_course_snapshots import SnapshotError, SnapshotRepository
from app.services.free_scene_availability import read_availability, read_ready_scene
from scripts.generated_course_catalog import list_shared_classrooms, read_shared_classroom

ROOT = Path(__file__).resolve().parents[1]
TITLES = {
    "head": "空链表头插",
    "stack": "栈与后进先出",
    "queue": "队列",
    "binary-search": "二分查找",
}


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


def teaching_available(scene: dict) -> bool:
    source = scene.get("generation_source") or scene.get("replay_source") or {}
    review = source.get("teaching_review")
    return (review is None or review.get("verdict") == "pass") and source.get(
        "historical_stage"
    ) != "first_draft_teaching_failed"


def project_scene(scene: dict, title: str) -> dict:
    fields = {
        "text": ("kind", "anchor_id", "markdown"),
        "code": ("kind", "anchor_id", "source"),
        "visualization": (
            "kind",
            "anchor_id",
            "visualization_type",
            "text_alternative",
            "steps",
        ),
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
    projection = {
        key: scene[key]
        for key in (
            "course_id",
            "course_version",
            "scene_id",
            "scene_version_id",
            "actions",
        )
    }
    projection["blocks"] = blocks
    for key in ("generation_source", "replay_source"):
        if key in scene:
            projection[key] = {
                field: scene[key][field]
                for field in (
                    "origin",
                    "candidate_digest",
                    "prompt_version",
                    "mapping_version",
                    "topic",
                    "scene_key",
                )
                if field in scene[key]
            }
    return {"title": title, "scene": projection, "questions": questions}


async def read_course_version(
    db: AsyncSession,
    course: FreeCourse,
    version: FreeCourseVersion,
    alias: str | None,
):
    # Skip outline and partial manifests before checking revocations and presentation integrity.
    bindings = version.manifest_json.get("scenes", [])
    if not bindings or any(not item.get("scene_version_id") for item in bindings):
        return None
    try:
        availability = await read_availability(
            db, course.user_id, course.id, version=version.version
        )
        if not availability["all_scenes_ready"]:
            return None
        scenes = []
        plan = await SnapshotRepository(db, course.user_id).get_plan(course.id, version.plan_id)
        titles = {item["scene_id"]: item["title"] for item in plan["scenes"]}
        for binding in availability["scenes"]:
            value = await read_ready_scene(
                db,
                course.user_id,
                course.id,
                version=version.version,
                scene_id=UUID(binding["scene_id"]),
            )
            if not teaching_available(value):
                return None
            scenes.append(project_scene(value, titles[binding["scene_id"]]))
    except SnapshotError:
        return None

    title = TITLES[alias] if alias else (plan.get("title") or scenes[0]["title"])
    if not alias and len(scenes) == 1:
        source = value.get("generation_source") or {}
        learner_case = {
            "array-first": "从数组认识栈",
            "operations-known": "已了解基本操作",
        }
        label = learner_case.get(source.get("learner_case"))
        if label:
            title = f"{title} · {label}"
    return {
        "item": {
            "topic": alias or str(course.id),
            "title": title,
            "course_id": str(course.id),
            "version": version.version,
        },
        "scenes": scenes,
    }


async def ready_courses(db: AsyncSession, aliases: dict[UUID, str], cid: UUID | None = None):
    head = aliased(FreeCourseVersion)
    query = (
        select(FreeCourse, FreeCourseVersion)
        .join(head, FreeCourse.head_version_id == head.id)
        .join(
            FreeCourseVersion,
            (FreeCourseVersion.course_id == FreeCourse.id)
            & (FreeCourseVersion.version <= head.version),
        )
        .order_by(
            FreeCourse.created_at.desc(),
            FreeCourse.id,
            FreeCourseVersion.version.desc(),
        )
    )
    if cid is not None:
        query = query.where(FreeCourse.id == cid)
    published = set()
    for course, version in (await db.execute(query)).all():
        if course.id in published:
            continue
        view = await read_course_version(db, course, version, aliases.get(course.id))
        if view is not None:
            published.add(course.id)
            yield view


def router() -> APIRouter:
    # The historical aliases preserve the URLs and bookmarks of the initial four examples.
    aliases = {UUID(binding["course_id"]): binding["topic"] for binding in saved_course_bindings()}
    course_ids = {topic: cid for cid, topic in aliases.items()}
    demos = APIRouter(prefix="/api/demo-courses", include_in_schema=False)
    sessions_dependency = Depends(database_session_factory)

    @demos.get("")
    async def list_demos(
        sessions: Annotated[async_sessionmaker[AsyncSession], sessions_dependency],
    ):
        async with sessions() as db:
            items = [view["item"] async for view in ready_courses(db, aliases)]
        classrooms = list(list_shared_classrooms())
        classroom_ids = {item["course_id"] for item in classrooms}
        return response(
            {"items": [*classrooms, *(item for item in items if item["course_id"] not in classroom_ids)]}
        )

    @demos.get("/{topic}")
    async def demo_course(
        topic: str,
        sessions: Annotated[async_sessionmaker[AsyncSession], sessions_dependency],
    ):
        cid = course_ids.get(topic)
        if cid is None:
            try:
                cid = UUID(topic)
            except ValueError:
                raise HTTPException(status_code=404, detail="Course unavailable.") from None
        if shared_classroom := read_shared_classroom(cid):
            return response(shared_classroom)
        async with sessions() as db:
            async for view in ready_courses(db, aliases, cid):
                return response(view)
        raise HTTPException(status_code=404, detail="Course unavailable.")

    return demos


def loopback_audit(event, args):
    if event in {"socket.connect", "socket.getaddrinfo"}:
        host = (
            args[1][0]
            if event == "socket.connect" and isinstance(args[1], tuple)
            else args[0]
            if event == "socket.getaddrinfo"
            else None
        )
        if host is not None and host != "localhost" and not ipaddress.ip_address(host).is_loopback:
            raise RuntimeError("Shared course reader requires loopback network")


def serve_saved_courses(port=8197):
    import uvicorn

    from app.core import provider_factory
    from app.main import app
    from app.services.course_trial_publication import LIVE_REUSE, require_database

    require_database(profile=LIVE_REUSE["head"])

    def forbidden(*args, **kwargs):
        raise RuntimeError("Saved course workspace cannot construct a Provider")

    provider_factory.build_default_provider_gateway = forbidden
    provider_factory.build_server_provider_gateway = forbidden
    app.state.test_course_catalog = True
    app.include_router(router())
    sys.addaudithook(loopback_audit)
    uvicorn.run(app, host="127.0.0.1", port=port, access_log=False, proxy_headers=False)
