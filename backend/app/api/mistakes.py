"""Wrong-answer book routes. The integration task mounts this router."""

import logging
from typing import Any, Literal, cast

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.api.quiz_followup_http import Sessions, canonical_uuid, error_response, response
from app.core.auth import AuthFailure, resolve
from app.services.free_course_snapshots import SnapshotError
from app.services.mistake_book import (
    Mark,
    MistakeFilters,
    Redo,
    bookmark_essay,
    mark_mistake,
    read_book,
    read_history,
    read_redo,
    redo_mistake,
)
from app.services.personalized_book import read_mixed_book
from app.services.quiz_followup_common import (
    Origin,
    OriginalSource,
    Receipt,
    SourceBinding,
    resolve_source,
    run_command,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["Mistake book"])
_FAILURES = (AuthFailure, SnapshotError, ValidationError, SQLAlchemyError, OSError)


def _failure(error: Exception) -> JSONResponse:
    if isinstance(error, ValidationError):
        return response({"code": "INVALID_INPUT"}, 422)
    if isinstance(error, SnapshotError):
        if error.code == "REVISION_CONFLICT":
            return response({"code": error.code}, 409)
        if error.code == "UNAVAILABLE":
            logger.warning("Mistake book data could not be verified")
    return error_response(error)


def _origin(value: str) -> Origin:
    if value not in ("original", "variant"):
        raise SnapshotError("INVALID_INPUT")
    return cast(Origin, value)


def _filters(request: Request) -> MistakeFilters:
    values: dict[str, Any] = {}
    for name, value in request.query_params.multi_items():
        if name == "view":
            continue
        if name in values:
            raise SnapshotError("INVALID_INPUT")
        if name == "consolidated":
            if value not in ("true", "false"):
                raise SnapshotError("INVALID_INPUT")
            values[name] = value == "true"
        else:
            values[name] = value
    return MistakeFilters.model_validate(values)


@router.get("/mistakes")
async def mistakes(request: Request, sessions: Sessions) -> JSONResponse:
    try:
        async with sessions.begin() as db:
            current = await resolve(request, db)
            if current is None:
                raise AuthFailure(401, "UNAUTHORIZED", "Session unavailable.")
            if current.user.kind != "account":
                raise AuthFailure(403, "LOGIN_REQUIRED", "Account required.")
            views = request.query_params.getlist("view")
            if views and views != ["mixed"]:
                raise SnapshotError("INVALID_INPUT")
            read = read_mixed_book if views else read_book
            return response(
                await read(
                    db,
                    current.user.id,
                    _filters(request),
                    designated=getattr(request.app.state, "quiz_test_course_version", None),
                )
            )
    except _FAILURES as error:
        return _failure(error)


@router.get("/mistakes/{submission_id}/{question_id}/{origin}")
async def history(
    request: Request,
    submission_id: str,
    question_id: str,
    origin: str,
    sessions: Sessions,
) -> JSONResponse:
    try:
        async with sessions.begin() as db:
            source = await resolve_source(
                db,
                request,
                submission_id=canonical_uuid(submission_id),
                question_id=question_id,
            )
            return response(await read_history(db, source, _origin(origin)))
    except _FAILURES as error:
        return _failure(error)


@router.post(
    "/courses/{course_id}/basic-quiz/submissions/{submission_id}/items/{question_id}/bookmark"
)
async def bookmark(
    request: Request,
    course_id: str,
    submission_id: str,
    question_id: str,
    sessions: Sessions,
) -> JSONResponse:
    try:
        course = canonical_uuid(course_id)
        submission = canonical_uuid(submission_id)
        payload = SourceBinding.model_validate_json(await request.body())
        if payload.course_id != course_id or payload.version < 1:
            raise SnapshotError("INVALID_INPUT")
        async with sessions.begin() as db:

            async def execute(source: OriginalSource) -> Receipt:
                return Receipt(200, await bookmark_essay(db, source))

            result = await run_command(
                db,
                request,
                course_id=course,
                submission_id=submission,
                question_id=question_id,
                operation="bookmark",
                binding=payload,
                payload=payload.model_dump(),
                execute=execute,
            )
            return response(result.response, result.status)
    except _FAILURES as error:
        return _failure(error)


@router.get("/mistakes/{submission_id}/{question_id}/{origin}/redo")
async def redo_question(
    request: Request, submission_id: str, question_id: str, origin: str, sessions: Sessions
) -> JSONResponse:
    try:
        async with sessions.begin() as db:
            source = await resolve_source(
                db,
                request,
                submission_id=canonical_uuid(submission_id),
                question_id=question_id,
            )
            return response(await read_redo(db, source, _origin(origin)))
    except _FAILURES as error:
        return _failure(error)


@router.post("/mistakes/{submission_id}/{question_id}/{origin}/redo")
@router.post("/mistakes/{submission_id}/{question_id}/{origin}/mark")
async def update_mistake(
    request: Request,
    submission_id: str,
    question_id: str,
    origin: str,
    sessions: Sessions,
) -> JSONResponse:
    try:
        submission = canonical_uuid(submission_id)
        target = _origin(origin)
        operation: Literal["redo", "mark"] = (
            "redo" if request.url.path.endswith("/redo") else "mark"
        )
        model = Redo if operation == "redo" else Mark
        payload = model.model_validate_json(await request.body())
        if payload.version < 1:
            raise SnapshotError("INVALID_INPUT")
        async with sessions.begin() as db:

            async def execute(source: OriginalSource) -> Receipt:
                if isinstance(payload, Redo):
                    return Receipt(200, await redo_mistake(db, source, target, payload))
                return Receipt(200, await mark_mistake(db, source, target, payload))

            result = await run_command(
                db,
                request,
                course_id=canonical_uuid(payload.course_id),
                submission_id=submission,
                question_id=question_id,
                operation=operation,
                origin=target,
                binding=SourceBinding(
                    **payload.model_dump(exclude={"revision", "answer", "consolidated"})
                ),
                payload=payload.model_dump(),
                execute=execute,
            )
            return response(result.response, result.status)
    except _FAILURES as error:
        return _failure(error)
