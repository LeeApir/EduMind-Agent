"""Session-scoped basic quiz status and explicit preparation commands."""

import re
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import Field, ValidationError
from sqlalchemy import RowMapping, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.auth import AuthFailure, resolve, test_catalog_allowed
from app.core.database import database_session_factory
from app.core.product_mode import course_generation_enabled
from app.models.course_generation_job import CourseGenerationJob
from app.models.free_course import FreeCourse
from app.services.basic_quiz_drafts import Save, read_draft, save_draft
from app.services.basic_quiz_preparation import (
    authorized_stage,
    can_prepare,
    enqueue_preparation,
    preparation,
    retry_stage,
)
from app.services.basic_quiz_schema import QuestionKind, QuizText, TopicID
from app.services.basic_quiz_store import read_candidate, read_paper, read_quiz_context
from app.services.basic_quiz_submissions import Submit, read_review, submit
from app.services.catalog_publication import approved_release
from app.services.course_step_settlement import GrantUnavailable, check_grant
from app.services.course_step_store import document_digest, one, query
from app.services.course_topics import StrictModel, TopicWork, read_topic_work
from app.services.demo_quiz_scope import DemoQuizScope
from app.services.free_course_snapshots import SnapshotError

router = APIRouter(prefix="/api/courses/{course_id}/basic-quiz", tags=["Basic quiz"])
Sessions = Annotated[async_sessionmaker[AsyncSession], Depends(database_session_factory)]


class Prepare(StrictModel):
    course_id: TopicID
    course_version: TopicID
    generation: int = Field(ge=0)


class Option(StrictModel):
    id: TopicID
    label: QuizText


class Question(StrictModel):
    question_id: TopicID
    version: Literal[1]
    kind: QuestionKind
    prompt: QuizText
    options: list[Option] | None = Field(default=None, min_length=2, max_length=32)


def _surface(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not 1 <= len(items) <= 32:
        raise SnapshotError("UNAVAILABLE")
    questions = [Question.model_validate(item) for item in items]
    if len({q.question_id for q in questions}) != len(questions):
        raise SnapshotError("UNAVAILABLE")
    for q in questions:
        if (q.kind in ("fill", "essay")) != (q.options is None):
            raise SnapshotError("UNAVAILABLE")
        if q.options and (
            len({option.id for option in q.options}) != len(q.options)
            or (q.kind == "judge" and len(q.options) != 2)
        ):
            raise SnapshotError("UNAVAILABLE")
    return [q.model_dump(exclude_none=True) for q in questions]


def _response(content: dict[str, Any], status: int = 200) -> JSONResponse:
    return JSONResponse(content, status_code=status, headers={"Cache-Control": "no-store"})


def _error(status: int, code: str) -> JSONResponse:
    return _response({"code": code}, status)


def _preparing(base: dict[str, Any], row: RowMapping) -> dict[str, Any]:
    return {**base, "state": "preparing", "generation": row["generation"], "stage": row["stage"]}


async def _recovering(db: AsyncSession, row: RowMapping) -> bool:
    stage = row["stage"]
    if stage == "topics":
        return False
    if row["attempt_id"] is not None and not await one(db, """
        SELECT 1 FROM om_run_settlements WHERE attempt_id=:attempt
          AND dispatch_state IN ('reserved','dispatching') AND :deadline>clock_timestamp()
    """, attempt=row["attempt_id"], deadline=row["deadline_at"]):
        return False
    scope = dict(owner=row["owner_id"], course=row["course_id"], version=row["course_version"],
                 generation=row["generation"], stage=stage)
    if row["attempt_id"] is None:
        if not await can_prepare(
            db, row["owner_id"], row["course_id"], row["course_version"], stage,
        ):
            return False
    else:
        try:
            grant = await authorized_stage(
                db, row["owner_id"], row["course_id"], row["course_version"], stage,
            )
            check_grant(grant)
        except GrantUnavailable:
            return False
    if stage == "questions" and await one(db, """
        SELECT 1 FROM basic_quiz_build_failures f JOIN om_run_settlements r USING(attempt_id)
        WHERE f.course_id=:course AND f.course_version=:version AND f.stage=:stage
          AND f.reason=:reason AND r.calls=1 AND r.settled_at IS NOT NULL LIMIT 1
    """, **scope, reason=f"OUTPUT_TOKEN_LIMIT:{row['generation']}"):
        return True
    if row["candidate_id"] is None:
        return False
    # A manual command can restart from a saved candidate at the same stage.
    # Without a new, generation-bound receipt that case is ambiguous.
    if row["generation"] > 1 and await one(db, """
        SELECT 1 FROM basic_quiz_prepare_receipts
        WHERE owner_id=:owner AND course_id=:course AND course_version=:version
          AND generation=:generation AND stage=:stage
    """, **scope):
        return False
    context = await read_quiz_context(db, row["owner_id"], row["course_id"])
    if context.version != row["course_version"]:
        return False
    candidate = await read_candidate(db, row["owner_id"], context, row["candidate_id"])
    return stage == "questions" or any(
        item.revision > candidate.batch.round_base + 1 for item in candidate.batch.items
    )


async def _status(
    db: AsyncSession, owner: UUID, work: TopicWork, *, include_review: bool = False,
    demo: DemoQuizScope | None = None, lock_grants: bool = False,
) -> dict[str, Any]:
    course, version = work.source.course_id, work.source.version
    base = {"course_id": str(course), "course_version": version}

    async def may_prepare(stage: str) -> bool:
        if not course_generation_enabled():
            return False
        if demo is not None and not await demo.can_prepare(
            db, owner, course, version, stage, lock=lock_grants,
        ):
            return False
        return await can_prepare(db, owner, course, version, stage)

    row = await preparation(db, course, version)
    if row is not None and row["owner_id"] != owner:
        raise SnapshotError("NOT_FOUND")
    if work.manifest is not None:
        context = await read_quiz_context(db, owner, course)
        paper = await read_paper(db, owner, context)
        if paper is not None:
            if include_review:
                review = await read_review(db, owner, course, paper=paper.id)
                if review is not None:
                    return review
            questions = _surface(paper.questions)
            draft = await read_draft(db, owner, paper.id, questions)
            return {
                **base,
                "state": "ready",
                "generation": row["generation"] if row else 1,
                "paper_id": str(paper.id),
                "questions": questions,
                "draft": draft.model_dump(),
            }
    if row is not None:
        if row["state"] == "preparing":
            status = _preparing(base, row)
            if await _recovering(db, row):
                status["auto_recovering"] = True
            return status
        if row["state"] == "unknown":
            return {**base, "state": "unknown", "generation": row["generation"]}
        if row["state"] != "failed":
            raise SnapshotError("UNAVAILABLE")
        stage = await retry_stage(db, row) if course_generation_enabled() else None
        retryable = stage is not None and await may_prepare(stage)
        return {**base, "state": "failed", "generation": row["generation"], "retryable": retryable}
    stage = "questions" if work.manifest else "topics"
    if await may_prepare(stage):
        return {**base, "state": "not_started", "generation": 0, "retryable": True}
    return {**base, "state": "unavailable"}


async def _prepare(
    db: AsyncSession, owner: UUID, work: TopicWork, payload: Prepare, key: str,
    demo: DemoQuizScope | None = None,
) -> JSONResponse:
    course, version = work.source.course_id, work.source.version
    if payload.course_version != version:
        return _error(409, "STALE_VERSION")
    scope = {"owner": owner, "course": course, "key": document_digest(key)}
    digest = document_digest(payload.model_dump())
    receipt = await one(
        db,
        """
        SELECT request_digest, generation, stage FROM basic_quiz_prepare_receipts
        WHERE owner_id=:owner AND course_id=:course AND key_digest=:key
        """,
        **scope,
    )
    base = {"course_id": str(course), "course_version": version}
    if receipt is not None:
        if receipt["request_digest"] != digest:
            return _error(409, "KEY_REUSED")
        return _response(_preparing(base, receipt), 202)
    status = await _status(db, owner, work, demo=demo, lock_grants=True)
    if status["state"] == "unknown":
        return _error(409, "UNKNOWN_DISPATCH")
    if "generation" in status and status["generation"] != payload.generation:
        return _error(409, "STALE_GENERATION")
    if not status.get("retryable"):
        return _error(409, "DEMO_CONTINUATION_ONLY" if demo is not None else "NOT_READY")
    row = await enqueue_preparation(db, owner, work, payload.generation)
    await query(
        db,
        """
        INSERT INTO basic_quiz_prepare_receipts
            (owner_id,course_id,course_version,key_digest,request_digest,generation,stage)
        VALUES (:owner,:course,:version,:key,:digest,:generation,:stage)
        """,
        **scope,
        version=version,
        digest=digest,
        generation=row["generation"],
        stage=row["stage"],
    )
    return _response(_preparing(base, row), 202)


async def _handle(
    request: Request, course_id: str, sessions: async_sessionmaker[AsyncSession]
) -> JSONResponse:
    write = request.method != "GET"
    submission_id = request.path_params.get("submission_id")
    demo: DemoQuizScope | None = getattr(request.app.state, "demo_quiz_scope", None)
    async with sessions.begin() as db:
        current = await resolve(request, db, lock=write)
        if current is None:
            return _error(401, "UNAUTHORIZED")
        try:
            course = UUID(course_id)
        except ValueError:
            return _error(404, "NOT_FOUND")
        if str(course) != course_id:
            return _error(404, "NOT_FOUND")
        owner = current.user.id
        if demo is not None and write and owner != demo.owner:
            return _error(404, "NOT_FOUND")
        fixed = await approved_release(db, course)
        mounted = getattr(request.app.state, "quiz_test_course_version", None)
        designated = await mounted(db, course) if mounted else None
        if fixed or designated:
            if submission_id is not None:
                return _error(404, "NOT_FOUND")
            if designated and (fixed or not test_catalog_allowed(request.app, current.user)):
                return _error(404, "NOT_FOUND")
            private = await db.scalar(
                select(FreeCourse.id).where(
                    FreeCourse.id == course, FreeCourse.generated_classroom.is_not(None)
                )
            )
            job = await db.scalar(
                select(CourseGenerationJob.id).where(CourseGenerationJob.course_id == course)
            )
            if private or job:
                return _error(404, "NOT_FOUND")
            if write:
                if current.user.kind != "account":
                    return _error(403, "LOGIN_REQUIRED")
                return _error(409, "NOT_READY")
            return _response(
                {
                    "course_id": course_id,
                    "course_version": fixed.manifest_digest if fixed else designated,
                    "state": "unavailable",
                }
            )
        if current.user.kind != "account":
            return _error(404, "NOT_FOUND")
        if submission_id is not None:
            try:
                submission = UUID(submission_id)
            except ValueError:
                return _error(404, "NOT_FOUND")
            if str(submission) != submission_id:
                return _error(404, "NOT_FOUND")
            review = await read_review(db, owner, course, submission=submission)
            return _response(review) if review is not None else _error(404, "NOT_FOUND")
        if write:
            # Serialize same-key requests before checking the receipt and generation.
            await query(
                db,
                "SELECT pg_advisory_xact_lock(hashtextextended(:scope, 73))",
                scope=f"{owner}:{course}",
            )
        try:
            work = await read_topic_work(db, owner, course)
        except SnapshotError as exc:
            if exc.code not in ("INCOMPLETE_CLASSROOM", "CLASSROOM_MATERIAL_UNAVAILABLE"):
                raise
            if write:
                return _error(409, "NOT_READY")
            state = "incomplete" if exc.code == "INCOMPLETE_CLASSROOM" else "unavailable"
            return _response({"course_id": course_id, "course_version": None, "state": state})
        if not write:
            return _response(await _status(db, owner, work, include_review=True, demo=demo))
        key = request.headers.get("Idempotency-Key", "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", key):
            return _error(422, "INVALID_INPUT")
        try:
            body = await request.body()
            payload: Save | Prepare | Submit
            if request.method == "PUT":
                payload = Save.model_validate_json(body)
            elif request.url.path.endswith("/submissions"):
                payload = Submit.model_validate_json(body)
            else:
                payload = Prepare.model_validate_json(body)
        except ValidationError:
            return _error(422, "INVALID_INPUT")
        if payload.course_id != course_id:
            return _error(422, "INVALID_INPUT")
        # Preparation may issue model calls. Answering an existing paper may not.
        if demo is not None and (isinstance(payload, Prepare) or demo.home is None):
            if not await demo.permits_course(db, owner, course, work.source.version):
                return _error(409, "DEMO_CONTINUATION_ONLY")
        if isinstance(payload, Prepare):
            return await _prepare(db, owner, work, payload, key, demo)
        if payload.course_version != work.source.version:
            return _error(409, "STALE_VERSION")
        status = await _status(db, owner, work)
        if status["state"] != "ready":
            return _error(409, "NOT_READY")
        if payload.paper_id != status["paper_id"]:
            return _error(409, "STALE_VERSION")
        if isinstance(payload, Submit):
            if work.manifest is None:
                return _error(409, "NOT_READY")
            return _response(await submit(db, owner, status, work.manifest, payload, key))
        draft = await save_draft(
            db, owner, UUID(payload.paper_id), status["questions"], payload, key
        )
        return _response(draft.model_dump())


@router.get("/submissions/{submission_id}")
@router.post("/submissions")
@router.put("/draft")
@router.get("")
@router.post("/prepare", status_code=202)
async def basic_quiz(request: Request, course_id: str, sessions: Sessions) -> JSONResponse:
    try:
        return await _handle(request, course_id, sessions)
    except AuthFailure as exc:
        return _error(exc.status_code, "CSRF_FAILED" if exc.status_code == 403 else "UNAUTHORIZED")
    except SnapshotError as exc:
        if exc.code == "NOT_FOUND":
            return _error(404, "NOT_FOUND")
        if exc.code in {"INVALID_INPUT", "CONFIRM_BLANKS"}:
            return _error(422, exc.code)
        if exc.code in {
            "NOT_READY",
            "STALE_GENERATION",
            "UNKNOWN_DISPATCH",
            "KEY_REUSED",
            "DRAFT_CONFLICT",
            "ALREADY_SUBMITTED",
            "STALE_VERSION",
        }:
            return _error(409, exc.code)
    except (SQLAlchemyError, ValidationError, OSError):
        pass
    return _error(503, "UNAVAILABLE")
