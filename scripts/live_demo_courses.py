"""Shared ready courses mounted only by the loopback live-reuse launcher."""

import ipaddress
import json
import sys
from pathlib import Path
from typing import Annotated
from uuid import UUID

from app.core.auth import require_test_catalog
from app.core.database import database_session_factory
from app.models.free_course import FreeCourse, FreeCourseVersion
from app.services import course_library_covers as covers
from app.services.course_step_store import document_digest
from app.services.free_course_snapshots import SnapshotError, SnapshotRepository
from app.services.free_scene_availability import read_availability, read_ready_scene
from fastapi import APIRouter, Depends, FastAPI, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from scripts.generated_course_catalog import read_shared_classroom, test_manifest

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
        plan = await SnapshotRepository(db, course.user_id).get_plan(
            course.id, version.plan_id
        )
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


async def ready_courses(
    db: AsyncSession, bindings: dict[UUID, dict], cid: UUID | None = None
):
    for course_id, binding in bindings.items():
        if cid is not None and cid != course_id:
            continue
        row = (
            await db.execute(
                select(FreeCourse, FreeCourseVersion)
                .join(FreeCourseVersion, FreeCourseVersion.course_id == FreeCourse.id)
                .where(
                    FreeCourse.id == course_id,
                    FreeCourseVersion.version == binding["version"],
                    FreeCourseVersion.user_id == FreeCourse.user_id,
                )
            )
        ).one_or_none()
        if row is None:
            continue
        course, version = row
        view = await read_course_version(db, course, version, binding["topic"])
        if view and any(
            item["scene"]["scene_id"] == binding["scene_id"]
            and item["scene"]["scene_version_id"] == binding["scene_version_id"]
            for item in view["scenes"]
        ):
            yield view


def test_cover(course: UUID, version: str, view: dict) -> covers.Cover | None:
    binding = ["test", str(course), version]
    if "om_classroom" in view:
        classroom = view["om_classroom"]
        scene = classroom["scenes"][0] if "scenes" in classroom else classroom["scene"]
        return covers.slide_cover(course, binding, scene)
    first = view["scenes"][0]
    return covers.legacy_cover(binding, first["title"], first["scene"])


def covered_test_item(view: dict, version: str) -> dict:
    item = view["item"]
    cover = test_cover(UUID(item["course_id"]), version, view)
    return {**item, "cover": cover.descriptor() if cover else covers.DEFAULT}


def router() -> APIRouter:
    bindings = {UUID(row["course_id"]): row for row in saved_course_bindings()}
    course_ids = {row["topic"]: cid for cid, row in bindings.items()}
    demos = APIRouter(
        prefix="/api/demo-courses",
        include_in_schema=False,
        dependencies=[Depends(require_test_catalog)],
    )
    sessions_dependency = Depends(database_session_factory)

    def samples():
        entries = test_manifest()
        if entries.keys() & bindings.keys():
            raise HTTPException(503, "Conflicting test course sources.")
        return entries

    @demos.get("")
    async def list_demos(
        sessions: Annotated[async_sessionmaker[AsyncSession], sessions_dependency],
    ):
        files = samples()
        async with sessions() as db:
            items = [
                covered_test_item(view, document_digest(view))
                async for view in ready_courses(db, bindings)
            ]
        for cid, digest in files.items():
            if view := read_shared_classroom(cid, digest):
                items.append(covered_test_item(view, digest))
        return response({"items": items})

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
                raise HTTPException(404, "Course unavailable.") from None
        files = samples()
        if cid in files:
            if view := read_shared_classroom(cid, files[cid]):
                return response({**view, "item": covered_test_item(view, files[cid])})
        elif cid in bindings:
            async with sessions() as db:
                async for view in ready_courses(db, bindings, cid):
                    return response({**view, "item": covered_test_item(view, document_digest(view))})
        raise HTTPException(404, "Course unavailable.")

    return demos


def mount_test_catalog(app: FastAPI) -> None:
    async def reviewed_course(db: AsyncSession, course: UUID) -> tuple[str, dict] | None:
        files = test_manifest()
        bindings = {UUID(row["course_id"]): row for row in saved_course_bindings()}
        if course in files and course in bindings:
            raise SnapshotError("NOT_FOUND")
        if course in files:
            if view := read_shared_classroom(course, files[course]):
                return files[course], view
        elif course in bindings:
            async for view in ready_courses(db, bindings, course):
                return document_digest(view), view
        return None

    async def quiz_test_course_version(db: AsyncSession, course: UUID) -> str | None:
        reviewed = await reviewed_course(db, course)
        return reviewed[0] if reviewed else None

    async def test_course_cover(db: AsyncSession, course: UUID) -> covers.Cover | None:
        reviewed = await reviewed_course(db, course)
        return test_cover(course, *reviewed) if reviewed else None

    def test_course_ids() -> set[UUID]:
        return set(test_manifest()) | {UUID(row["course_id"]) for row in saved_course_bindings()}

    app.state.test_course_ids = test_course_ids
    app.state.test_course_cover = test_course_cover
    app.state.quiz_test_course_version = quiz_test_course_version
    app.include_router(router())
    app.state.test_catalog_mounted = True


def loopback_audit(event, args):
    if event in {"socket.connect", "socket.getaddrinfo"}:
        host = (
            args[1][0]
            if event == "socket.connect" and isinstance(args[1], tuple)
            else args[0]
            if event == "socket.getaddrinfo"
            else None
        )
        if (
            host is not None
            and host != "localhost"
            and not ipaddress.ip_address(host).is_loopback
        ):
            raise RuntimeError("Shared course reader requires loopback network")


def serve_saved_courses(port=8197):
    import uvicorn
    from app.core import provider_factory
    from app.main import app

    from scripts.local_om_workspace import require_local_workspace_database

    require_local_workspace_database()

    def forbidden(*args, **kwargs):
        raise RuntimeError("Saved course workspace cannot construct a Provider")

    provider_factory.build_default_provider_gateway = forbidden
    provider_factory.build_server_provider_gateway = forbidden
    mount_test_catalog(app)
    sys.addaudithook(loopback_audit)
    uvicorn.run(app, host="127.0.0.1", port=port, access_log=False, proxy_headers=False)
