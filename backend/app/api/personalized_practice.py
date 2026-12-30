"""Personalized practice router. Shared application registration is handled in T076."""

from typing import Any, TypeVar
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.quiz_followup_http import Sessions, canonical_uuid, error_response, response
from app.core.auth import AuthFailure, resolve
from app.services.course_step_store import query
from app.services.course_topics import StrictModel
from app.services.free_course_snapshots import SnapshotError
from app.services.personalized_answers import (
    MarkPractice,
    RedoPractice,
    SubmitPractice,
    bookmark,
    checked_feedback,
    history,
    mistake_entry,
    source_for,
    submit_attempt,
    submitted_view,
    update_mistake,
)
from app.services.personalized_jobs import (
    PracticeCommand,
    active_job,
    change_job,
    check_generation,
    get_job,
    new_job,
    policy,
    project,
    write_command,
)
from app.services.personalized_scope import (
    MODES,
    Designated,
    StartPractice,
    available_topics,
    practice_material,
    select_scope,
)

router = APIRouter(tags=["Personalized practice"])
COURSE_PATH = "/api/courses/{course_id}/personalized-practice"
EXERCISE_PATH = COURSE_PATH + "/{exercise_id}"
_FAILURES = (AuthFailure, SnapshotError, SQLAlchemyError, OSError)
Payload = TypeVar("Payload", bound=StrictModel)


async def body(request: Request, schema: type[Payload]) -> Payload:
    try:
        return schema.model_validate_json(await request.body())
    except ValidationError:
        raise SnapshotError("INVALID_INPUT") from None


async def account(db: AsyncSession, request: Request, *, write: bool = False) -> UUID:
    session = await resolve(request, db, lock=write)
    if session is None:
        raise AuthFailure(401, "UNAUTHORIZED", "Session unavailable.")
    if session.user.kind != "account":
        raise AuthFailure(403, "LOGIN_REQUIRED", "Account required.")
    return session.user.id


def designated(request: Request) -> Designated | None:
    value: Designated | None = getattr(request.app.state, "quiz_test_course_version", None)
    return value


# The same exercise projection appears in the course entry and the direct read.
_RECOVERY_FIELD = {
    "type": "boolean", "default": False,
    "description": "Only true for an automatic repair queued or running in this exercise.",
}
_ACTIVE_EXERCISE = {"type": "object", "properties": {"auto_recovering": _RECOVERY_FIELD}}


@router.get(COURSE_PATH, responses={200: {"content": {"application/json": {"schema": {
    "type": "object", "properties": {"active": {"anyOf": [_ACTIVE_EXERCISE, {"type": "null"}]}},
}}}}})
async def course_practice(request: Request, course_id: str, sessions: Sessions) -> JSONResponse:
    try:
        async with sessions.begin() as db:
            owner, course = await account(db, request), canonical_uuid(course_id)
            work = await practice_material(db, owner, course, designated=designated(request))
            version = work.source.version
            if request.query_params.get("course_version", version) != version:
                raise SnapshotError("STALE_VERSION")
            job = await active_job(db, owner, course, version)
            try:
                await policy(db, owner, course)
                available = True
            except SnapshotError:
                available = False
            topics = available_topics(work)
            return response({
                "course_id": course_id, "course_version": version,
                "topics": [{"id": t.id, "name": t.name} for t in topics],
                "topic_basis": "manifest" if topics else "classroom",
                "available_modes": MODES, "generation_available": available,
                "active": await project(db, job, current=True) if job else None,
            })
    except _FAILURES as exc:
        return error_response(exc)


@router.post(COURSE_PATH)
async def start(request: Request, course_id: str, sessions: Sessions) -> JSONResponse:
    try:
        async with sessions.begin() as db:
            owner, course = await account(db, request, write=True), canonical_uuid(course_id)
            payload = await body(request, StartPractice)
            work = await practice_material(db, owner, course, designated=designated(request))
            if payload.course_version != work.source.version:
                raise SnapshotError("STALE_VERSION")

            async def execute() -> tuple[int, dict[str, Any]]:
                scope = await select_scope(
                    db, owner, course, work, payload,
                    signals=getattr(request.app.state, "personalized_review_signals", None),
                )
                return 202, await new_job(db, owner, course, payload.course_version, scope)

            status, result = await write_command(
                db, owner, course, request.url.path, request.headers.get("Idempotency-Key", ""),
                payload, execute,
            )
            return response(result, status)
    except _FAILURES as exc:
        return error_response(exc)


@router.get(EXERCISE_PATH, responses={
    200: {"content": {"application/json": {"schema": _ACTIVE_EXERCISE}}},
})
async def read(
    request: Request, course_id: str, exercise_id: str, sessions: Sessions
) -> JSONResponse:
    try:
        async with sessions.begin() as db:
            owner, course = await account(db, request), canonical_uuid(course_id)
            work = await practice_material(db, owner, course, designated=designated(request))
            job = await get_job(db, owner, course, canonical_uuid(exercise_id))
            if job["state"] == "submitted":
                return response(await submitted_view(db, job))
            current = job["course_version"] == work.source.version
            return response(await project(db, job, current=current))
    except _FAILURES as exc:
        return error_response(exc)


@router.post(EXERCISE_PATH + "/continue")
@router.post(EXERCISE_PATH + "/abandon")
async def update(
    request: Request, course_id: str, exercise_id: str, sessions: Sessions
) -> JSONResponse:
    try:
        async with sessions.begin() as db:
            owner, course = await account(db, request, write=True), canonical_uuid(course_id)
            work = await practice_material(db, owner, course, designated=designated(request))
            payload = await body(request, PracticeCommand)
            ident = canonical_uuid(exercise_id)
            job = await get_job(db, owner, course, ident)
            if payload.course_version != work.source.version or (
                job["course_version"] != work.source.version
            ):
                raise SnapshotError("STALE_VERSION")
            abandon = request.url.path.endswith("/abandon")

            async def execute() -> tuple[int, dict[str, Any]]:
                locked = await get_job(db, owner, course, ident, lock=True)
                return (200 if abandon else 202), await change_job(
                    db, locked, payload, abandon=abandon
                )

            status, result = await write_command(
                db, owner, course, request.url.path, request.headers.get("Idempotency-Key", ""),
                payload, execute,
            )
            return response(result, status)
    except _FAILURES as exc:
        return error_response(exc)


@router.post(EXERCISE_PATH + "/answer")
@router.post(EXERCISE_PATH + "/bookmark")
async def answer_or_bookmark(
    request: Request, course_id: str, exercise_id: str, sessions: Sessions
) -> JSONResponse:
    try:
        async with sessions.begin() as db:
            owner, course = await account(db, request, write=True), canonical_uuid(course_id)
            work = await practice_material(db, owner, course, designated=designated(request))
            ident = canonical_uuid(exercise_id)
            job = await get_job(db, owner, course, ident)
            collection = request.url.path.endswith("/bookmark")
            payload = await body(request, PracticeCommand if collection else SubmitPractice)
            if job["course_version"] != work.source.version or (
                payload.course_version != work.source.version
            ):
                raise SnapshotError("STALE_VERSION")

            async def execute() -> tuple[int, dict[str, Any]]:
                locked = await get_job(db, owner, course, ident, lock=True)
                if isinstance(payload, SubmitPractice):
                    return 200, await submit_attempt(db, locked, payload)
                check_generation(locked, payload)
                if locked["state"] != "submitted":
                    raise SnapshotError("NOT_READY")
                view = await submitted_view(db, locked)
                source = await source_for(db, owner, UUID(view["attempt_id"]))
                return 200, await bookmark(db, source)

            status, result = await write_command(
                db, owner, course, request.url.path, request.headers.get("Idempotency-Key", ""),
                payload, execute,
            )
            return response(result, status)
    except _FAILURES as exc:
        return error_response(exc)


@router.get("/api/personalized-practice")
async def overview(request: Request, sessions: Sessions) -> JSONResponse:
    try:
        async with sessions.begin() as db:
            owner = await account(db, request)
            courses = await query(db, """
                SELECT id FROM free_courses WHERE user_id=:owner AND om_classroom IS NOT NULL
                ORDER BY id
            """, owner=owner)
            visible = {}
            for course in courses.scalars():
                try:
                    work = await practice_material(
                        db, owner, course, designated=designated(request)
                    )
                except SnapshotError:
                    continue
                visible[course] = {
                    "course_id": str(course), "course_version": work.source.version,
                    "title": work.source.classroom["title"],
                }
            records = await query(db, """
                SELECT a.*,j.scope FROM personalized_attempts a
                JOIN personalized_jobs j ON j.id=a.job_id
                WHERE a.owner_id=:owner AND a.ordinal=1
                    AND a.course_id=ANY(CAST(:ids AS uuid[]))
                    AND j.state='submitted' ORDER BY a.submitted_at DESC,a.id DESC LIMIT 5
            """, owner=owner, ids=list(visible))
            recent = []
            for row in records.mappings():
                saved = checked_feedback(row)
                recent.append({
                    "exercise_id": str(row["job_id"]), "attempt_id": str(row["id"]),
                    "course_id": str(row["course_id"]), "course_version": row["course_version"],
                    "mode": row["scope"]["mode"], "topic_name": saved["topics"][0]["name"],
                    "result": saved["result"], "submitted_at": row["submitted_at"].isoformat(),
                    "href": (
                        f"/api/courses/{row['course_id']}/personalized-practice/{row['job_id']}"
                    ),
                })
            return response({"courses": list(visible.values()), "recent": recent})
    except _FAILURES as exc:
        return error_response(exc)


PERSONAL_MISTAKE = "/api/mistakes/personalized/{attempt_id}"


@router.get(PERSONAL_MISTAKE)
@router.get(PERSONAL_MISTAKE + "/redo")
@router.post(PERSONAL_MISTAKE + "/redo")
@router.post(PERSONAL_MISTAKE + "/mark")
async def personal_mistake(request: Request, attempt_id: str, sessions: Sessions) -> JSONResponse:
    try:
        async with sessions.begin() as db:
            write = request.method == "POST"
            owner = await account(db, request, write=write)
            source = await source_for(db, owner, canonical_uuid(attempt_id))
            course = source["course_id"]
            work = await practice_material(db, owner, course, designated=designated(request))
            redo = request.url.path.endswith("/redo")
            if not write:
                if redo:
                    entry = await mistake_entry(db, source)
                    return response({"revision": entry["revision"], "question": source["question"]})
                return response(await history(db, source))
            payload: RedoPractice | MarkPractice
            if redo:
                payload = await body(request, RedoPractice)
            else:
                payload = await body(request, MarkPractice)
            if work.source.version != source["course_version"]:
                raise SnapshotError("STALE_VERSION")

            async def execute() -> tuple[int, dict[str, Any]]:
                return 200, await update_mistake(db, source, payload)

            status, result = await write_command(
                db, owner, course, request.url.path, request.headers.get("Idempotency-Key", ""),
                payload, execute,
            )
            return response(result, status)
    except SnapshotError as exc:
        if exc.code == "REVISION_CONFLICT":
            return response({"code": exc.code}, 409)
        return error_response(exc)
    except _FAILURES as exc:
        return error_response(exc)
