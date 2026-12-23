"""Owner-only commands and progress reads for private course generation."""

from datetime import datetime, timezone
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.auth import AuthenticatedSession, AuthFailure, require_authenticated_session
from app.core.database import database_session_factory
from app.core.product_mode import course_generation_enabled, procedural_skill_enabled
from app.models.course_generation_job import CourseGenerationJob
from app.services import course_handouts
from app.services.course_generation_jobs import (
    list_unfinished_jobs,
    log_usage,
    read_job,
    read_job_classroom,
    reserve_job,
    resume_blocker,
    resume_job,
    shared_budget,
)
from app.services.free_course_snapshots import SnapshotError
from app.services.playback_diagnostics import PlaybackDiagnostic, safe_diagnostic

router = APIRouter(prefix="/api/om-course-jobs", tags=["Private Classroom Jobs"])
Owner = Annotated[AuthenticatedSession, Depends(require_authenticated_session)]
Sessions = Annotated[async_sessionmaker[AsyncSession], Depends(database_session_factory)]
Key = Annotated[
    str, Header(alias="Idempotency-Key", min_length=1, max_length=128, pattern=r"^[ -~]+$")
]


# Keep existing OpenAPI component names for the public job interface.
class OmCourseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    task_engine_mode: Annotated[bool, Field(strict=True)] = False


class OmSceneProgress(BaseModel):
    id: str
    order: int
    title: str
    type: str
    widget_type: str | None = None
    widget_language: str | None = None
    game_type: str | None = None
    visualization_type: str | None = None


class OmCapabilityIssue(BaseModel):
    order: int
    capability: str


class OmGenerationProgress(BaseModel):
    scenes: list[OmSceneProgress]
    completed: int
    scene_order: int | None
    calls_used: int
    call_limit: int
    input_tokens: int | None
    output_tokens: int | None
    usage_reported_calls: int
    issues: list[OmCapabilityIssue]


class OmSharedBudget(BaseModel):
    call_limit: int
    classroom_calls: int
    handout_calls: int
    remaining_calls: int
    classroom_minimum_calls: int
    handout_minimum_calls: int
    prompt_byte_limit: int
    classroom_prompt_bytes: int
    handout_prompt_bytes: int
    remaining_prompt_bytes: int
    last_denied_prompt_bytes: int


class OmJobStatus(BaseModel):
    job_id: UUID
    course_id: UUID
    goal: str
    task_engine_mode: bool = False
    status: Literal["queued", "running", "succeeded", "failed"]
    stage: Literal["outline", "scene-content", "scene-actions", "assembly"] | None
    error_code: str | None
    resume_available: bool
    diagnostic: PlaybackDiagnostic | None = None
    budget: OmSharedBudget | None = None
    resume_blocker: str | None = None
    progress: OmGenerationProgress | None
    created_at: datetime
    updated_at: datetime


class CourseClassroomProgress(BaseModel):
    job: OmJobStatus
    classroom: dict[str, Any] | None


def _status(job: CourseGenerationJob, now: datetime) -> OmJobStatus:
    expired = job.deadline_at is not None and job.deadline_at <= now
    progress = job.progress
    blocker = "UNKNOWN_RESULT" if expired else resume_blocker(job)
    if blocker is None and not course_generation_enabled():
        blocker = "GENERATION_DISABLED"
    return OmJobStatus.model_validate(
        {
            "job_id": job.id,
            "course_id": job.course_id,
            "goal": job.goal,
            "task_engine_mode": bool(progress.get("task_engine_mode")),
            "status": "failed" if expired else job.state,
            "stage": job.stage,
            "error_code": "INTERRUPTED" if expired else job.failure_code,
            "diagnostic": safe_diagnostic(progress.get("diagnostic"))
            if job.state == "failed" and not expired
            else None,
            "resume_available": blocker is None,
            "resume_blocker": blocker if expired or job.state == "failed" else None,
            "budget": shared_budget(job),
            "progress": {
                "scenes": progress.get("plan", {}).get("outlines", []),
                "completed": progress.get("scenes_completed", 0),
                "scene_order": progress.get("scene_order"),
                "calls_used": progress.get("calls_used", 0),
                "call_limit": progress["call_limit"],
                "input_tokens": progress.get("input_tokens"),
                "output_tokens": progress.get("output_tokens"),
                "usage_reported_calls": progress.get("usage_reported_calls", 0),
                "issues": progress.get("plan", {}).get("issues", []),
            }
            if "call_limit" in progress
            else None,
            "created_at": job.created_at,
            "updated_at": job.deadline_at if expired else job.updated_at,
        }
    )


@router.post("", status_code=202, responses={200: {"model": OmJobStatus}})
async def create(
    body: OmCourseRequest,
    response: Response,
    current: Owner,
    sessions: Sessions,
    key: Key,
) -> OmJobStatus:
    if not course_generation_enabled():
        raise AuthFailure(
            409, "OM_GENERATION_DISABLED", "Private classroom generation is unavailable."
        )
    if body.task_engine_mode and not procedural_skill_enabled():
        raise AuthFailure(409, "SKILL_DISABLED", "Procedural practice is unavailable.")
    async with sessions.begin() as db:
        job, created = await reserve_job(db, current.user.id, key, body.goal, body.task_engine_mode)
        payload = _status(job, datetime.now(timezone.utc))
    response.status_code = 202 if created else 200
    response.headers["Cache-Control"] = "no-store"
    response.headers["Location"] = f"/api/om-course-jobs/{payload.course_id}"
    return payload


@router.get("")
async def list_unfinished(
    response: Response, current: Owner, sessions: Sessions
) -> list[OmJobStatus]:
    """Return the current learner's recent tasks that have no playable classroom yet."""
    async with sessions() as db:
        jobs = await list_unfinished_jobs(db, current.user.id)
        payload = [_status(job, now) for job, now in jobs]
    response.headers["Cache-Control"] = "no-store"
    return payload


@router.get("/{course_id}", name="read_om_course_job")
async def read(
    course_id: UUID, response: Response, current: Owner, sessions: Sessions
) -> OmJobStatus:
    async with sessions() as db:
        job, now = await read_job(db, current.user.id, course_id)
        payload = _status(job, now)
    response.headers["Cache-Control"] = "no-store"
    return payload


@router.get("/{course_id}/classroom")
async def read_classroom(
    course_id: UUID, response: Response, current: Owner, sessions: Sessions
) -> CourseClassroomProgress:
    """Read the job and its admitted prefix from the same stored state.

    The classroom is null before planning, contains all planned outlines and only
    committed scenes while generating, and is the published artifact on success.
    """
    async with sessions() as db:
        job, now, classroom = await read_job_classroom(db, current.user.id, course_id)
        payload = CourseClassroomProgress(job=_status(job, now), classroom=classroom)
    response.headers["Cache-Control"] = "no-store"
    return payload


async def _log_disabled(
    sessions: async_sessionmaker[AsyncSession],
    owner: UUID,
    course_id: UUID,
    action: Literal["resume", "handout_retry"],
) -> None:
    async with sessions() as db:
        try:
            job, now = await read_job(db, owner, course_id)
        except SnapshotError:
            # Keep the same 409 for unknown and foreign courses without logging their IDs.
            return
        original = job.failure_code if action == "resume" else course_handouts.view(job, now).error
        log_usage(db, job, action, "rejected", "GENERATION_DISABLED", original=original)


@router.post("/{course_id}/resume", status_code=202, responses={200: {"model": OmJobStatus}})
async def resume(
    course_id: UUID, response: Response, current: Owner, sessions: Sessions, key: Key
) -> OmJobStatus:
    if not course_generation_enabled():
        await _log_disabled(sessions, current.user.id, course_id, "resume")
        raise AuthFailure(
            409, "OM_GENERATION_DISABLED", "Private classroom generation is unavailable."
        )
    async with sessions.begin() as db:
        job, queued = await resume_job(db, current.user.id, course_id, key)
        if queued:
            await db.flush()
            await db.refresh(job, attribute_names=["updated_at"])
        payload = _status(job, datetime.now(timezone.utc))
    response.status_code = 202 if queued else 200
    response.headers["Cache-Control"] = "no-store"
    response.headers["Location"] = f"/api/om-course-jobs/{payload.course_id}"
    return payload


@router.get("/{course_id}/handout")
async def handout(
    course_id: UUID, response: Response, current: Owner, sessions: Sessions
) -> course_handouts.Handout:
    response.headers["Cache-Control"] = "no-store"
    async with sessions() as db:
        job, now = await read_job(db, current.user.id, course_id)
        return course_handouts.view(job, now)


@router.post("/{course_id}/handout/retry", status_code=202)
async def retry_handout(
    course_id: UUID, response: Response, current: Owner, sessions: Sessions, key: Key
) -> course_handouts.Handout:
    response.headers["Cache-Control"] = "no-store"
    if not course_generation_enabled():
        await _log_disabled(sessions, current.user.id, course_id, "handout_retry")
        raise AuthFailure(409, "OM_GENERATION_DISABLED", "Private generation is unavailable.")
    async with sessions.begin() as db:
        return await course_handouts.retry(db, current.user.id, course_id, key)
