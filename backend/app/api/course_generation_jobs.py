"""Owner-only commands and progress reads for private course generation."""

from datetime import datetime, timezone
from os import getenv
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select, text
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
    requires_procedural_skill,
    reserve_job,
    resume_blocker,
    resume_job,
    shared_budget,
)
from app.services.course_protocol import require_protocol
from app.services.course_runtime import attach_new_step_job
from app.services.course_step_commands import classroom_cooling, queue_step_command
from app.services.course_step_settlement import DispatchUnavailable
from app.services.free_course_snapshots import SnapshotError
from app.services.playback_diagnostics import PlaybackDiagnostic, safe_diagnostic

router = APIRouter(
    prefix="/api/om-course-jobs",
    tags=["Private Classroom Jobs"],
    responses={
        409: {
            "description": (
                "CLIENT_UPGRADE_REQUIRED when X-Course-Protocol does not support this branch. "
                "Commands can also return IDEMPOTENCY_CONFLICT, COURSE_REVISION_CONFLICT, "
                "or OM_RESUME_UNAVAILABLE. Course responses use no-store and vary by protocol."
            )
        }
    },
)
Owner = Annotated[AuthenticatedSession, Depends(require_authenticated_session)]
Sessions = Annotated[async_sessionmaker[AsyncSession], Depends(database_session_factory)]
Key = Annotated[
    str, Header(alias="Idempotency-Key", min_length=1, max_length=128, pattern=r"^[ -~]+$")
]

Protocol = Annotated[str | None, Header(alias="X-Course-Protocol")]
Revision = Annotated[int | None, Header(alias="X-Course-Revision", ge=0, le=9007199254740991)]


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
    call_limit: int | None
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
    scheduler_version: Literal[1, 2] = 1
    policy: Literal["limited", "step"] | None = None
    revision: Annotated[int, Field(ge=0)] | None = None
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


async def _status(db: AsyncSession, job: CourseGenerationJob, now: datetime) -> OmJobStatus:
    expired = job.scheduler_version == 1 and job.deadline_at is not None and job.deadline_at <= now
    progress = job.progress
    version = job.scheduler_version
    policy = job.class_policy
    budget = None if policy == "step" else shared_budget(job)
    if version == 2:
        blocker = progress.get("resume_blocker", "FAILURE_NOT_RESUMABLE")
        if job.state != "failed":
            blocker = "NOT_FAILED"
        elif progress.get("request_pending"):
            blocker = "UNKNOWN_RESULT"
        elif requires_procedural_skill(progress) and not procedural_skill_enabled():
            blocker = "SKILL_DISABLED"
        elif (
            await classroom_cooling(db, job)
            if progress.get("prefetch_failure")
            else progress.get("retry_after", 0) > now.timestamp()
        ):
            blocker = "RETRY_AFTER"
        elif blocker is None and policy == "limited":
            if budget is None:
                blocker = "CHECKPOINT_INVALID"
            elif budget["remaining_calls"] < budget["classroom_minimum_calls"]:
                blocker = "CALL_BUDGET"
            elif budget["classroom_minimum_calls"] and budget["remaining_prompt_bytes"] == 0:
                blocker = "INPUT_BUDGET"
    else:
        blocker = resume_blocker(job)
    if expired:
        blocker = "UNKNOWN_RESULT"
    if blocker is None and not course_generation_enabled():
        blocker = "GENERATION_DISABLED"
    return OmJobStatus.model_validate(
        {
            "scheduler_version": version,
            "policy": policy,
            "revision": job.class_rev if version == 2 else None,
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
            "budget": budget,
            "progress": {
                "scenes": progress.get("plan", {}).get("outlines", []),
                "completed": progress.get("scenes_completed", 0),
                "scene_order": progress.get("scene_order"),
                "calls_used": progress.get("calls_used", 0),
                "call_limit": None if policy == "step" else progress["call_limit"],
                "input_tokens": progress.get("input_tokens"),
                "output_tokens": progress.get("output_tokens"),
                "usage_reported_calls": progress.get("usage_reported_calls", 0),
                "issues": progress.get("plan", {}).get("issues", []),
            }
            if version == 2 or "call_limit" in progress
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
    protocol: Protocol = None,
) -> OmJobStatus:
    if not course_generation_enabled():
        raise AuthFailure(
            409, "OM_GENERATION_DISABLED", "Private classroom generation is unavailable."
        )
    if body.task_engine_mode and not procedural_skill_enabled():
        raise AuthFailure(409, "SKILL_DISABLED", "Procedural practice is unavailable.")
    require_protocol(1, protocol)
    async with sessions.begin() as db:
        job, created = await reserve_job(db, current.user.id, key, body.goal, body.task_engine_mode)
        if created and getenv("EDUMIND_OM_SCHEDULER", "legacy") == "step":
            require_protocol(2, protocol)
            try:
                await attach_new_step_job(db, job)
            except DispatchUnavailable:
                raise AuthFailure(
                    409, "OM_GENERATION_DISABLED", "Common course dispatch is not active."
                ) from None
        require_protocol(job.scheduler_version, protocol)
        payload = await _status(db, job, datetime.now(timezone.utc))
    response.status_code = 202 if created else 200
    response.headers["Cache-Control"] = "no-store"
    response.headers["Location"] = f"/api/om-course-jobs/{payload.course_id}"
    return payload


@router.get("")
async def list_unfinished(
    response: Response, current: Owner, sessions: Sessions, protocol: Protocol = None
) -> list[OmJobStatus]:
    """Return the current learner's recent tasks that have no playable classroom yet."""
    async with sessions() as db:
        await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        jobs = await list_unfinished_jobs(db, current.user.id)
        require_protocol(1, protocol)
        for job, _ in jobs:
            require_protocol(job.scheduler_version, protocol)
        payload = [await _status(db, job, now) for job, now in jobs]
    response.headers["Cache-Control"] = "no-store"
    return payload


@router.get("/{course_id}", name="read_om_course_job")
async def read(
    course_id: UUID,
    response: Response,
    current: Owner,
    sessions: Sessions,
    protocol: Protocol = None,
) -> OmJobStatus:
    async with sessions() as db:
        await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        job, now = await read_job(db, current.user.id, course_id)
        require_protocol(job.scheduler_version, protocol)
        payload = await _status(db, job, now)
    response.headers["Cache-Control"] = "no-store"
    return payload


@router.get("/{course_id}/classroom")
async def read_classroom(
    course_id: UUID,
    response: Response,
    current: Owner,
    sessions: Sessions,
    protocol: Protocol = None,
) -> CourseClassroomProgress:
    """Read the job and its admitted prefix from the same stored state.

    The classroom is null before planning, contains all planned outlines and only
    committed scenes while generating, and is the published artifact on success.
    """
    async with sessions() as db:
        await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        job, now, classroom = await read_job_classroom(db, current.user.id, course_id)
        require_protocol(job.scheduler_version, protocol)
        payload = CourseClassroomProgress(job=await _status(db, job, now), classroom=classroom)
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
    course_id: UUID,
    response: Response,
    current: Owner,
    sessions: Sessions,
    key: Key,
    protocol: Protocol = None,
    revision: Revision = None,
) -> OmJobStatus:
    if not course_generation_enabled():
        await _log_disabled(sessions, current.user.id, course_id, "resume")
        raise AuthFailure(
            409, "OM_GENERATION_DISABLED", "Private classroom generation is unavailable."
        )
    async with sessions.begin() as db:
        job, now = await _locked_course(db, current.user.id, course_id)
        require_protocol(job.scheduler_version, protocol)
        if job.scheduler_version == 2:
            queued = await queue_step_command(db, job, "classroom", key, revision)
        else:
            job, queued = await resume_job(db, current.user.id, course_id, key)
        if queued:
            await db.flush()
            await db.refresh(job, attribute_names=["updated_at"])
        payload = await _status(db, job, datetime.now(timezone.utc))
    response.status_code = 202 if queued else 200
    response.headers["Cache-Control"] = "no-store"
    response.headers["Location"] = f"/api/om-course-jobs/{payload.course_id}"
    return payload


@router.get("/{course_id}/handout")
async def handout(
    course_id: UUID,
    response: Response,
    current: Owner,
    sessions: Sessions,
    protocol: Protocol = None,
) -> course_handouts.Handout:
    response.headers["Cache-Control"] = "no-store"
    async with sessions() as db:
        job, now = await read_job(db, current.user.id, course_id)
        require_protocol(job.handout_scheduler_version, protocol)
        return course_handouts.view(job, now)


@router.post(
    "/{course_id}/handout/retry",
    status_code=202,
    responses={200: {"model": course_handouts.Handout}},
)
async def retry_handout(
    course_id: UUID,
    response: Response,
    current: Owner,
    sessions: Sessions,
    key: Key,
    protocol: Protocol = None,
    revision: Revision = None,
) -> course_handouts.Handout:
    response.headers["Cache-Control"] = "no-store"
    if not course_generation_enabled():
        await _log_disabled(sessions, current.user.id, course_id, "handout_retry")
        raise AuthFailure(409, "OM_GENERATION_DISABLED", "Private generation is unavailable.")
    async with sessions.begin() as db:
        job, now = await _locked_course(db, current.user.id, course_id)
        require_protocol(job.handout_scheduler_version, protocol)
        if job.handout_scheduler_version == 2:
            accepted = await queue_step_command(db, job, "handout", key, revision)
            response.status_code = 202 if accepted else 200
            return course_handouts.view(job, now)
        return await course_handouts.retry(db, current.user.id, course_id, key)


async def _locked_course(
    db: AsyncSession, owner: UUID, course: UUID
) -> tuple[CourseGenerationJob, datetime]:
    job = await db.scalar(
        select(CourseGenerationJob)
        .where(
            CourseGenerationJob.user_id == owner,
            CourseGenerationJob.course_id == course,
        )
        .with_for_update()
    )
    if job is None:
        raise SnapshotError("NOT_FOUND")
    return job, datetime.now(timezone.utc)
