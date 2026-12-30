"""Standalone learning-position routes. Application registration is handled in T090."""

from typing import Annotated

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.personalized_practice import designated
from app.api.quiz_followup_http import Sessions, canonical_uuid, error_response, response
from app.core.auth import AuthenticatedSession, AuthFailure, resolve
from app.services.free_course_snapshots import SnapshotError
from app.services.learning_positions import (
    Kind,
    PositionCommand,
    learning_material,
    open_position,
    save_position,
)

router = APIRouter(tags=["Learning activity"])
PATH = "/api/courses/{course_id}/learning-position"


async def _account(db: AsyncSession, request: Request) -> AuthenticatedSession:
    current = await resolve(request, db, lock=request.method == "POST")
    if current is None:
        raise AuthFailure(401, "UNAUTHORIZED", "Session unavailable.")
    if current.user.kind != "account":
        raise AuthFailure(403, "LOGIN_REQUIRED", "Account required.")
    return current


@router.get(PATH, operation_id="readLearningPosition")
async def position(
    request: Request, course_id: str, sessions: Sessions, kind: str = "",
) -> JSONResponse:
    try:
        async with sessions.begin() as db:
            current = await _account(db, request)
            course = canonical_uuid(course_id)
            if kind not in ("classroom", "handout"):
                raise SnapshotError("INVALID_INPUT")
            position_kind: Kind = "classroom" if kind == "classroom" else "handout"
            material = await learning_material(db, current.user.id, course, designated(request))
            result = await open_position(
                db, current.user.id, current.record.token_hash, course, material, position_kind,
            )
        return response(result)
    except (AuthFailure, SnapshotError, SQLAlchemyError, OSError) as exc:
        return error_response(exc)


@router.post(PATH, operation_id="observeLearningPosition")
async def observe_position(
    request: Request, course_id: str, sessions: Sessions,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")] = "",
) -> JSONResponse:
    try:
        async with sessions.begin() as db:
            current = await _account(db, request)
            course = canonical_uuid(course_id)
            material = await learning_material(db, current.user.id, course, designated(request))
            if not 16 <= len(idempotency_key) <= 128 or not idempotency_key.isascii():
                raise SnapshotError("INVALID_INPUT")
            body = await request.body()
            if len(body) > 4096:
                raise SnapshotError("INVALID_INPUT")
            try:
                command = PositionCommand.model_validate_json(body)
            except ValidationError:
                raise SnapshotError("INVALID_INPUT") from None
            result = await save_position(
                db, current.user.id, current.record.token_hash, course, material,
                command, idempotency_key,
            )
        return response(result)
    except SnapshotError as exc:
        if exc.code == "POSITION_CHANGED":
            return response({"code": exc.code}, 409)
        return error_response(exc)
    except (AuthFailure, SQLAlchemyError, OSError) as exc:
        return error_response(exc)
