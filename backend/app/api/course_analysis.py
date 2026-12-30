"""Current-course analysis routes. Application registration belongs to T090."""

import base64
import binascii
import hmac
import json
import re
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.quiz_followup_http import Sessions, canonical_uuid, error_response, response
from app.core.auth import AuthenticatedSession, AuthFailure, resolve
from app.services.course_analysis import (
    analysis_work,
    quiz_details,
    read_analysis,
    read_analysis_topic,
    read_attempt,
)
from app.services.course_analysis_quizzes import read_quizzes
from app.services.course_step_store import document_bytes
from app.services.free_course_snapshots import SnapshotError

router = APIRouter(prefix="/api/courses/{course_id}/analysis", tags=["Course analysis"])
_FAILURES = (AuthFailure, SnapshotError, SQLAlchemyError, OSError)


async def _account(db: AsyncSession, request: Request) -> AuthenticatedSession:
    await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    current = await resolve(request, db)
    if current is None:
        raise AuthFailure(401, "UNAUTHORIZED", "Session unavailable.")
    if current.user.kind != "account":
        raise AuthFailure(403, "LOGIN_REQUIRED", "Account required.")
    return current


def _params(request: Request, allowed: set[str]) -> dict[str, str]:
    values: dict[str, str] = {}
    for name, value in request.query_params.multi_items():
        if name in values or name not in allowed:
            raise SnapshotError("INVALID_INPUT")
        values[name] = value
    return values


def _cursor_key(current: AuthenticatedSession, scope: list[str]) -> bytes:
    return hmac.digest(bytes.fromhex(current.record.token_hash), document_bytes(scope), "sha256")


def _encode(order: tuple[Any, ...], key: bytes) -> str:
    body = document_bytes(order)
    return base64.urlsafe_b64encode(hmac.digest(key, body, "sha256") + body).decode("ascii")


def _decode(cursor: str, key: bytes) -> tuple[Any, ...]:
    try:
        raw = base64.b64decode(cursor, altchars=b"-_", validate=True)
        signature, body = raw[:32], raw[32:]
        if not hmac.compare_digest(signature, hmac.digest(key, body, "sha256")):
            raise ValueError
        return tuple(json.loads(body))
    except (ValueError, binascii.Error):
        raise SnapshotError("INVALID_INPUT") from None


@router.get("", operation_id="readCourseAnalysis")
async def analysis(request: Request, course_id: str, sessions: Sessions) -> JSONResponse:
    try:
        async with sessions.begin() as db:
            current = await _account(db, request)
            _params(request, set())
            work = await analysis_work(
                db, current.user.id, canonical_uuid(course_id),
                designated=getattr(request.app.state, "quiz_test_course_version", None),
            )
            return response(await read_analysis(db, current.user.id, work))
    except ValidationError:
        return response({"code": "UNAVAILABLE"}, 503)
    except _FAILURES as exc:
        return error_response(exc)


@router.get("/topics/{topic_id}", operation_id="readCourseAnalysisTopic")
async def topic(
    request: Request, course_id: str, topic_id: str, sessions: Sessions,
) -> JSONResponse:
    try:
        async with sessions.begin() as db:
            current = await _account(db, request)
            args = _params(request, {"course_version", "limit", "cursor"})
            version = args.get("course_version", "")
            limit, cursor = _pagination(args)
            if not re.fullmatch(r"[0-9a-f]{64}", version):
                raise SnapshotError("INVALID_INPUT")
            work = await analysis_work(
                db, current.user.id, canonical_uuid(course_id),
                designated=getattr(request.app.state, "quiz_test_course_version", None),
                include_handout=True,
            )
            if work.source.version != version:
                raise SnapshotError("STALE_VERSION")
            key = _cursor_key(current, ["course-analysis-topic", course_id, version, topic_id])
            after = _decode(cursor, key) if cursor is not None else None
            result = await read_analysis_topic(db, current.user.id, work, topic_id)
            ordered = [a for a in result.attempts if after is None or a.order() > after]
            size = limit
            page = ordered[:size]
            next_cursor = _encode(page[-1].order(), key) if len(ordered) > size else None
            return response({**result.data, "attempts": [a.public(work) for a in page],
                             "page": {"next_cursor": next_cursor}})
    except ValidationError:
        return response({"code": "UNAVAILABLE"}, 503)
    except _FAILURES as exc:
        return error_response(exc)


def _pagination(args: dict[str, str]) -> tuple[int, str | None]:
    limit, cursor = args.get("limit", "20"), args.get("cursor")
    if not re.fullmatch(r"[1-9]|[1-4][0-9]|50", limit) or (
        cursor is not None and not 1 <= len(cursor) <= 1024
    ):
        raise SnapshotError("INVALID_INPUT")
    return int(limit), cursor


@router.get("/quizzes", operation_id="listCourseAnalysisQuizzes")
async def quizzes(request: Request, course_id: str, sessions: Sessions) -> JSONResponse:
    try:
        async with sessions.begin() as db:
            current = await _account(db, request)
            args = _params(request, {"submission_id", "limit", "cursor"})
            limit, cursor = _pagination(args)
            submission = None
            if "submission_id" in args:
                if cursor is not None:
                    raise SnapshotError("INVALID_INPUT")
                submission = canonical_uuid(args["submission_id"])
            work = await analysis_work(
                db, current.user.id, canonical_uuid(course_id),
                designated=getattr(request.app.state, "quiz_test_course_version", None),
            )
            key = _cursor_key(current, ["course-analysis-quizzes", course_id, work.source.version])
            after = _decode(cursor, key) if cursor is not None else None
            rows = await read_quizzes(db, current.user.id, work, submission=submission)
            if submission is not None and not rows:
                raise SnapshotError("NOT_FOUND")
            visible = [row for row in rows if after is None or row.order() > after]
            items = [row.summary(work) for row in visible[:limit]]
            if submission is not None:
                attempts = await quiz_details(db, current.user.id, work, rows[0])
                items[0]["attempts"] = [a.public(work, version=rows[0].version) for a in attempts]
            next_cursor = _encode(visible[limit - 1].order(), key) if len(visible) > limit else None
            return response({"course_id": course_id, "course_version": work.source.version,
                             "items": items, "page": {"next_cursor": next_cursor}})
    except ValidationError:
        return response({"code": "UNAVAILABLE"}, 503)
    except _FAILURES as exc:
        return error_response(exc)


@router.get("/attempts/{source}/{attempt_id}", operation_id="readCourseAnalysisAttempt")
async def attempt(
    request: Request, course_id: str, source: str, attempt_id: str, sessions: Sessions,
) -> JSONResponse:
    try:
        async with sessions.begin() as db:
            current = await _account(db, request)
            version = _params(request, {"course_version"}).get("course_version", "")
            if not re.fullmatch(r"[0-9a-f]{64}", version):
                raise SnapshotError("INVALID_INPUT")
            if source not in ("basic_quiz", "variant", "personalized", "redo"):
                raise SnapshotError("NOT_FOUND")
            if source == "basic_quiz":
                sid, _, question = attempt_id.partition(":")
                canonical_uuid(sid)
                if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", question):
                    raise SnapshotError("NOT_FOUND")
            else:
                canonical_uuid(attempt_id)
            work = await analysis_work(
                db, current.user.id, canonical_uuid(course_id),
                designated=getattr(request.app.state, "quiz_test_course_version", None),
                include_handout=True,
            )
            return response(await read_attempt(
                db, current.user.id, work, version, source, attempt_id,
            ))
    except ValidationError:
        return response({"code": "UNAVAILABLE"}, 503)
    except _FAILURES as exc:
        return error_response(exc)
