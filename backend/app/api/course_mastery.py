"""Read-only mastery route for the signed-in owner of a private course."""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.api.quiz_followup_http import Sessions, canonical_uuid, error_response, response
from app.core.auth import AuthFailure, resolve
from app.services.course_mastery import read_course_mastery
from app.services.free_course_snapshots import SnapshotError

router = APIRouter(prefix="/api/courses/{course_id}/mastery", tags=["Course mastery"])


@router.get("")
async def course_mastery(request: Request, course_id: str, sessions: Sessions) -> JSONResponse:
    try:
        async with sessions.begin() as db:
            current = await resolve(request, db)
            if current is None:
                raise AuthFailure(401, "UNAUTHORIZED", "Session unavailable.")
            if current.user.kind != "account":
                raise AuthFailure(403, "LOGIN_REQUIRED", "Account required.")
            return response(
                await read_course_mastery(db, current.user.id, canonical_uuid(course_id))
            )
    except ValidationError:
        return response({"code": "UNAVAILABLE"}, 503)
    except (AuthFailure, SnapshotError, SQLAlchemyError, OSError) as exc:
        return error_response(exc)
