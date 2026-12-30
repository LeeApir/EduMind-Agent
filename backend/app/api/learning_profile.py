"""Read authorized ADR0081 profile and behavior projections."""

import re
from typing import cast

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from app.api.course_analysis import (
    _FAILURES,
    _account,
    _cursor_key,
    _decode,
    _encode,
    _pagination,
    _params,
)
from app.api.personalized_practice import designated
from app.api.quiz_followup_http import Sessions, canonical_uuid, error_response, response
from app.services.course_analysis import analysis_work
from app.services.free_course_snapshots import SnapshotError
from app.services.learning_profile_view import (
    Behavior,
    read_learning_profile,
    read_profile_behavior,
)

router = APIRouter(prefix="/api/courses/{course_id}/learning-profile", tags=["Learning profile"])


@router.get("", operation_id="readLearningProfile")
async def profile(request: Request, course_id: str, sessions: Sessions) -> JSONResponse:
    try:
        async with sessions.begin() as db:
            current = await _account(db, request)
            _params(request, set())
            work = await analysis_work(
                db, current.user.id, canonical_uuid(course_id), designated=designated(request),
            )
            return response(await read_learning_profile(db, current.user.id, work))
    except ValidationError:
        return response({"code": "UNAVAILABLE"}, 503)
    except _FAILURES as error:
        return error_response(error)


@router.get("/behaviors/{kind}", operation_id="listLearningProfileBehavior")
async def behaviors(
    request: Request, course_id: str, kind: str, sessions: Sessions,
) -> JSONResponse:
    try:
        async with sessions.begin() as db:
            current = await _account(db, request)
            if kind not in ("independent", "hint", "redo", "topics"):
                raise SnapshotError("INVALID_INPUT")
            args = _params(request, {"course_version", "limit", "cursor"})
            version = args.get("course_version", "")
            if not re.fullmatch(r"[0-9a-f]{64}", version):
                raise SnapshotError("INVALID_INPUT")
            limit, cursor = _pagination(args)
            work = await analysis_work(
                db, current.user.id, canonical_uuid(course_id), designated=designated(request),
            )
            if work.source.version != version:
                raise SnapshotError("STALE_VERSION")
            key = _cursor_key(current, ["learning-profile", course_id, version, kind])
            after = _decode(cursor, key) if cursor is not None else None
            rows = await read_profile_behavior(db, current.user.id, work, cast(Behavior, kind))
            visible = [row for row in rows if after is None or row[0] > after]
            return response({
                "course_id": course_id, "course_version": version, "kind": kind,
                "items": [item for _, item in visible[:limit]],
                "next_cursor": _encode(visible[limit - 1][0], key)
                if len(visible) > limit else None,
            })
    except ValidationError:
        return response({"code": "UNAVAILABLE"}, 503)
    except _FAILURES as error:
        return error_response(error)
