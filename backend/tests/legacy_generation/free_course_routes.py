"""Isolated historical API handlers used only to seed old regression fixtures."""

from os import getenv
from typing import Any
from uuid import UUID

from fastapi.responses import JSONResponse

from app.api.free_courses import Key, Owner, Sessions, enabled, reply
from app.services.free_course_contract import validate
from app.services.free_course_snapshots import SnapshotError
from legacy_generation.free_course_revision import Revisions
from legacy_generation.free_course_scheduler import Scheduler
from legacy_generation.free_course_tutor import TutorTurns


async def create(
    body: dict[str, Any], current: Owner, sessions: Sessions, idempotency_key: Key
) -> JSONResponse:
    enabled()
    validate("CreateCourse", body)
    code = body.get("code_language", "c")
    if getenv("EDUMIND_HEAD_GOAL_DEVELOPMENT") == "1":
        from legacy_generation.head_course_generation import development_enabled, enqueue

        if development_enabled():
            result = await enqueue(sessions, current.user.id, body, idempotency_key)
            return reply("CreatedCourse", result, 201)

    result = await Scheduler(sessions).enqueue(
        current.user.id,
        body["goal"],
        key=idempotency_key,
        teaching_language=body.get("teaching_language", "zh-CN"),
        code_language="C" if code == "c" else None,
    )
    return reply("CreatedCourse", result, 201)


async def operation(
    course_id: UUID, body: dict[str, Any], current: Owner, sessions: Sessions, idempotency_key: Key
) -> JSONResponse:
    enabled()
    kind = body.get("kind")
    schema = {
        "clarify": "ClarifyRequest",
        "resume": "ResumeRequest",
        "revise_scene": "ReviseRequest",
        "adjust_outline": "AdjustRequest",
    }.get(str(kind))
    if schema is None:
        raise SnapshotError("INVALID_API_INPUT")
    validate(schema, body)
    if kind in ("resume", "clarify"):
        from legacy_generation.free_course_recovery import Recovery

        result = await Recovery(sessions).start(
            current.user.id,
            course_id,
            kind=kind,
            source_operation_id=UUID(body["source_operation_id"]),
            expected_head=body["expected_head_version"],
            supplement=body.get("supplement"),
            key=idempotency_key,
        )
    else:
        result = await Revisions(sessions).start(
            current.user.id,
            course_id,
            kind=str(kind),
            base=body["expected_head_version"],
            scene_id=UUID(body["scene_id"]) if kind == "revise_scene" else None,
            instruction=body["instruction"],
            impact_digest=body["impact_digest"],
            key=idempotency_key,
        )
    return reply("AcceptedOperation", result, 202)


async def tutor_create(
    course_id: UUID, body: dict[str, Any], current: Owner, sessions: Sessions, idempotency_key: Key
) -> JSONResponse:
    enabled()
    return reply(
        "TutorReceipt",
        await TutorTurns(sessions).enqueue(current.user.id, course_id, body, key=idempotency_key),
        202,
    )
