"""HTTP contract shared by the per-question follow-up routers."""

from typing import Annotated, Any, TypeVar
from uuid import UUID

from fastapi import Depends, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.auth import AuthFailure
from app.core.database import database_session_factory
from app.services.free_course_snapshots import SnapshotError
from app.services.quiz_followup_common import SourceBinding

Q_PATH = "/api/courses/{course_id}/basic-quiz/submissions/{submission_id}/items/{question_id}"
Sessions = Annotated[async_sessionmaker[AsyncSession], Depends(database_session_factory)]
Command = TypeVar("Command", bound=SourceBinding)

_CONFLICTS = {
    "KEY_REUSED",
    "STALE_VERSION",
    "STALE_GENERATION",
    "NOT_ELIGIBLE",
    "NOT_READY",
    "UNKNOWN_DISPATCH",
    "ALREADY_SUBMITTED",
    "GENERATION_DISABLED",
}


def response(data: dict[str, Any], status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store"})


def canonical_uuid(value: str) -> UUID:
    try:
        ident = UUID(value)
    except ValueError:
        raise SnapshotError("NOT_FOUND") from None
    if str(ident) != value:
        raise SnapshotError("NOT_FOUND")
    return ident


async def command_payload(request: Request, model: type[Command], course_id: str) -> Command:
    try:
        payload = model.model_validate_json(await request.body())
    except ValidationError:
        raise SnapshotError("INVALID_INPUT") from None
    if payload.course_id != course_id or payload.version < 1:
        raise SnapshotError("INVALID_INPUT")
    return payload


def error_response(exc: Exception) -> JSONResponse:
    if isinstance(exc, AuthFailure):
        if exc.status_code == 403:
            code = "LOGIN_REQUIRED" if exc.code == "LOGIN_REQUIRED" else "CSRF_FAILED"
        else:
            code = "UNAUTHORIZED"
        return response({"code": code}, exc.status_code)
    if isinstance(exc, SnapshotError):
        if exc.code == "NOT_FOUND":
            return response({"code": exc.code}, 404)
        if exc.code == "INVALID_INPUT":
            return response({"code": exc.code}, 422)
        if exc.code in _CONFLICTS:
            return response({"code": exc.code}, 409)
    elif not isinstance(exc, (SQLAlchemyError, OSError)):
        raise exc
    return response({"code": "UNAVAILABLE"}, 503)
