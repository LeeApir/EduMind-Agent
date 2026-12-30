"""Read the learner's overview in a single database snapshot."""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.api.learning_snapshot import read_snapshot
from app.api.personalized_practice import designated
from app.api.quiz_followup_http import Sessions, error_response, response
from app.core.auth import AuthFailure
from app.services.free_course_snapshots import SnapshotError
from app.services.learning_overview import read_overview

router = APIRouter(tags=["Learning activity"])


@router.get("/api/learning-analysis/overview", operation_id="readLearningOverview")
async def overview(request: Request, sessions: Sessions) -> JSONResponse:
    try:
        async with sessions.begin() as db:
            current, args, zone, clock = await read_snapshot(db, request, "7", set())
            return response(await read_overview(
                db, current.user.id, clock["now"], clock["watermark"], zone,
                args["range"], designated(request),
            ))
    except (AuthFailure, SnapshotError, SQLAlchemyError, OSError) as exc:
        return error_response(exc)
