"""Queue and publish private classroom jobs without replaying an in-flight model call."""

import asyncio
import logging
from datetime import datetime, timedelta
from os import getenv
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import provider_factory
from app.core.product_mode import om_generation_enabled
from app.models.om_course_job import OmCourseJob
from app.services.free_course_contract import validate
from app.services.free_course_snapshots import SnapshotError
from app.services.om_classrooms import admit_om_scene, bind_om_scene, save_om_classroom
from app.services.om_engine import (
    SIMULATION_OUTPUT_ERRORS,
    SIMULATION_REPAIR_GUIDANCE,
    OmEngineError,
    run_engine,
)
from app.services.provider_gateway import (
    P0_DEFAULT_MAX_OUTPUT_TOKENS,
    ChatMessage,
    OutputFailureReason,
    ProviderError,
    TextRequest,
    TokenUsage,
)

RUN_SECONDS = 900
POLL_SECONDS = 0.5
MAX_MODEL_CALLS = 25
MAX_PROMPT_BYTES = 800 * 1024
MAX_RESUME_KEYS = 32
# Bump when the bundled engine admits an outline it previously reported as unsupported.
PREFLIGHT_REVISION = "om-v1"
RESUMABLE_FAILURES = frozenset({
    *SIMULATION_OUTPUT_ERRORS,
    "UNSUPPORTED_SCENE_TYPE",
    "ENGINE_REJECTED_OUTPUT",
    "ARTIFACT_REJECTED",
    "ENGINE_UNAVAILABLE",
    "PROVIDER_CONFIGURATION_MISSING",
    "PROVIDER_INVALID_TARGET",
    "PROVIDER_AUTHENTICATION_FAILED",
    "PROVIDER_CAPABILITY_UNAVAILABLE",
    "PROVIDER_INVALID_OUTPUT",
    "MODEL_BUDGET_EXHAUSTED",
    "MODEL_INPUT_BUDGET_EXHAUSTED",
})
logger = logging.getLogger(__name__)


def _budget_limit(name: str, ceiling: int) -> int:
    value = getenv(name)
    if value is None:
        return ceiling
    if value.isascii() and value.isdecimal() and len(value) <= len(str(ceiling)):
        return min(int(value), ceiling)
    return 0


async def reserve_job(
    db: AsyncSession,
    owner_id: UUID,
    key: str,
    goal: str,
) -> tuple[OmCourseJob, bool]:
    created = await db.scalar(
        insert(OmCourseJob)
        .values(id=uuid4(), user_id=owner_id, course_id=uuid4(), idempotency_key=key, goal=goal)
        .on_conflict_do_nothing(index_elements=[OmCourseJob.user_id, OmCourseJob.idempotency_key])
        .returning(OmCourseJob)
    )
    if created is not None:
        return created, True
    existing = await db.scalar(
        select(OmCourseJob).where(
            OmCourseJob.user_id == owner_id, OmCourseJob.idempotency_key == key
        )
    )
    if existing is None or existing.goal != goal:
        raise SnapshotError("IDEMPOTENCY_CONFLICT")
    return existing, False


async def read_job(
    db: AsyncSession,
    owner_id: UUID,
    course_id: UUID,
) -> tuple[OmCourseJob, datetime]:
    row = (
        await db.execute(
            select(OmCourseJob, func.now()).where(
                OmCourseJob.course_id == course_id,
                OmCourseJob.user_id == owner_id,
            )
        )
    ).one_or_none()
    if row is None:
        raise SnapshotError("NOT_FOUND")
    return row[0], row[1]


async def list_unfinished_jobs(
    db: AsyncSession, owner_id: UUID
) -> list[tuple[OmCourseJob, datetime]]:
    rows = await db.execute(
        select(OmCourseJob, func.now())
        .where(OmCourseJob.user_id == owner_id, OmCourseJob.published_course_id.is_(None))
        .order_by(OmCourseJob.updated_at.desc(), OmCourseJob.id.desc())
        .limit(20)
    )
    return [(job, now) for job, now in rows]


def _effective_limits(progress: dict[str, Any]) -> tuple[int, int]:
    return (
        min(progress["call_limit"], _budget_limit("EDUMIND_OM_MAX_MODEL_CALLS", MAX_MODEL_CALLS)),
        min(
            progress["prompt_byte_limit"],
            _budget_limit("EDUMIND_OM_MAX_PROMPT_BYTES", MAX_PROMPT_BYTES),
        ),
    )


def can_resume(job: OmCourseJob) -> bool:
    progress = job.progress
    plan = progress.get("plan", {})
    remaining = len(plan.get("outlines", [])) - len(progress.get("scenes", []))
    if (
        job.state != "failed"
        or job.failure_code not in RESUMABLE_FAILURES
        or not plan.get("generation_outlines")
        or (plan.get("issues") and progress.get("preflight_revision") == PREFLIGHT_REVISION)
        or remaining <= 0
        or len(progress.get("resume_keys", [])) >= MAX_RESUME_KEYS
    ):
        return False
    call_limit, byte_limit = _effective_limits(progress)
    return (
        progress.get("calls_used", 0) + 2 * remaining <= call_limit
        and progress.get("prompt_bytes", 0) < byte_limit
    )


def _widget_language(raw: dict[str, Any]) -> Any:
    outline = raw.get("widgetOutline")
    return outline.get("language") if isinstance(outline, dict) else None


def _checkpoint(progress: dict[str, Any], course_id: UUID) -> dict[str, Any]:
    plan, scenes = progress["plan"], progress.get("scenes", [])
    validate("OmCoursePlan", plan)
    outlines = plan["outlines"]
    original = plan["generation_outlines"]
    ordered_fields = ("id", "order", "type", "title")
    if (
        len(outlines) != len(original)
        or not len(scenes) < len(outlines)
        or progress.get("scenes_completed", 0) != len(scenes)
        or any(
            outline["order"] != order
            or any(outline[field] != raw.get(field) for field in ordered_fields)
            or outline.get("widget_type") != raw.get("widgetType")
            or outline.get("widget_language") != _widget_language(raw)
            for order, (outline, raw) in enumerate(zip(outlines, original, strict=True), 1)
        )
    ):
        raise SnapshotError("OM_CHECKPOINT_INVALID")
    scene_ids = set()
    for outline, scene in zip(outlines, scenes, strict=False):
        admitted = admit_om_scene(course_id, scene)
        bind_om_scene(outline, admitted)
        if admitted["id"] in scene_ids:
            raise SnapshotError("OM_CHECKPOINT_INVALID")
        scene_ids.add(admitted["id"])
    return {
        "outlines": original,
        "languageDirective": plan["language_directive"],
        "courseTitle": plan["title"],
        "startOrder": len(scenes) + 1,
        "previousSpeeches": [
            action["text"] for action in scenes[-1]["actions"] if action["type"] == "speech"
        ] if scenes else [],
    }


async def resume_job(
    db: AsyncSession, owner_id: UUID, course_id: UUID, key: str
) -> tuple[OmCourseJob, bool]:
    job = await db.scalar(
        select(OmCourseJob)
        .where(OmCourseJob.course_id == course_id, OmCourseJob.user_id == owner_id)
        .with_for_update()
    )
    if job is None:
        raise SnapshotError("NOT_FOUND")
    keys = job.progress.get("resume_keys", [])
    if key in keys:
        return job, False
    if not can_resume(job):
        raise SnapshotError("OM_RESUME_UNAVAILABLE")
    try:
        checkpoint = _checkpoint(job.progress, course_id)
    except SnapshotError:
        raise SnapshotError("OM_CHECKPOINT_INVALID") from None
    order = checkpoint["startOrder"]
    repair_code = (
        job.failure_code
        if job.stage == "scene-content"
        and job.progress.get("scene_order") == order
        and job.progress["plan"]["outlines"][order - 1].get("widget_type") == "simulation"
        and job.failure_code in SIMULATION_OUTPUT_ERRORS
        else None
    )
    job.progress = {
        **job.progress,
        "resume_keys": [*keys, key],
        "scene_order": order,
        "repair_code": repair_code,
    }
    job.state = "queued"
    job.stage = "scene-content"
    job.failure_code = None
    return job, True


async def _claim(db: AsyncSession) -> OmCourseJob | None:
    await db.execute(
        update(OmCourseJob)
        .where(OmCourseJob.state == "running", OmCourseJob.deadline_at <= func.now())
        .values(state="failed", deadline_at=None, failure_code="INTERRUPTED")
    )
    job = await db.scalar(
        select(OmCourseJob)
        .where(OmCourseJob.state == "queued")
        .order_by(OmCourseJob.created_at, OmCourseJob.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if job is not None:
        job.state = "running"
        if not job.progress.get("resume_keys"):
            job.stage = "outline"
            job.progress = {
                "call_limit": _budget_limit("EDUMIND_OM_MAX_MODEL_CALLS", MAX_MODEL_CALLS),
                "prompt_byte_limit": _budget_limit("EDUMIND_OM_MAX_PROMPT_BYTES", MAX_PROMPT_BYTES),
            }
        now = await db.scalar(select(func.now()))
        assert now is not None
        job.deadline_at = now + timedelta(seconds=RUN_SECONDS + 5)
    return job


async def _running(db: AsyncSession, job_id: UUID) -> OmCourseJob:
    job = await db.scalar(
        select(OmCourseJob)
        .where(
            OmCourseJob.id == job_id,
            OmCourseJob.state == "running",
            OmCourseJob.deadline_at > func.now(),
        )
        .with_for_update()
    )
    if job is None:
        raise OmEngineError("INTERRUPTED")
    return job


async def _fail(
    sessions: async_sessionmaker[AsyncSession],
    job_id: UUID,
    code: str,
    stage: str | None = None,
) -> None:
    values: dict[str, str | None] = {"state": "failed", "deadline_at": None, "failure_code": code}
    if stage is not None:
        values["stage"] = stage
    async with sessions.begin() as db:
        await db.execute(
            update(OmCourseJob)
            .where(OmCourseJob.id == job_id, OmCourseJob.state == "running")
            .values(**values)
        )


async def _execute(sessions: async_sessionmaker[AsyncSession], job: OmCourseJob) -> None:
    try:
        checkpoint = (
            _checkpoint(job.progress, job.course_id)
            if (job.progress or {}).get("resume_keys")
            else None
        )
        repair_code = job.progress.get("repair_code") if checkpoint else None
        gateway = provider_factory.build_default_provider_gateway()

        async def record_usage(usage: TokenUsage | None) -> None:
            if usage is None or usage.input_tokens is None or usage.output_tokens is None:
                return
            async with sessions.begin() as db:
                current = await _running(db, job.id)
                progress = current.progress
                current.progress = {
                    **progress,
                    "input_tokens": progress.get("input_tokens", 0) + usage.input_tokens,
                    "output_tokens": progress.get("output_tokens", 0) + usage.output_tokens,
                    "usage_reported_calls": progress.get("usage_reported_calls", 0) + 1,
                }

        async def ask(stage: str, order: int | None, system: str, user: str) -> str:
            if (checkpoint and order == checkpoint["startOrder"]
                    and stage == "scene-content" and repair_code in SIMULATION_OUTPUT_ERRORS):
                guidance = SIMULATION_REPAIR_GUIDANCE[repair_code]
                user += (
                    f"\n\n## Repair this simulation scene ({repair_code})\n{guidance}\n"
                    "Keep the original scene topic and teaching goals. "
                    "Return the complete replacement HTML for this scene only."
                )
            async with sessions.begin() as db:
                current = await _running(db, job.id)
                current.stage = stage
                progress = current.progress
                if progress.get("scene_order") != order:
                    raise OmEngineError("ENGINE_PROTOCOL_ERROR", stage)
                simulation_content = (
                    stage == "scene-content" and order is not None
                    and progress["plan"]["outlines"][order - 1].get("widget_type") == "simulation"
                )
                calls = progress.get("calls_used", 0)
                size = progress.get("prompt_bytes", 0) + len(system.encode()) + len(user.encode())
                call_limit, byte_limit = _effective_limits(progress)
                call_allowed = calls < call_limit
                input_allowed = size <= byte_limit
                if call_allowed and input_allowed:
                    current.progress = {**progress, "calls_used": calls + 1, "prompt_bytes": size}
            if not call_allowed:
                raise OmEngineError("MODEL_BUDGET_EXHAUSTED", stage)
            if not input_allowed:
                raise OmEngineError("MODEL_INPUT_BUDGET_EXHAUSTED", stage)
            try:
                answer = await gateway.generate_text(
                    TextRequest(
                        (ChatMessage("system", system), ChatMessage("user", user)),
                        max_output_tokens=P0_DEFAULT_MAX_OUTPUT_TOKENS,
                    ),
                    retry_safe=False,
                )
            except ProviderError as error:
                await record_usage(error.usage)
                if (
                    simulation_content
                    and error.output_failure_reason is OutputFailureReason.OUTPUT_TOKEN_LIMIT
                ):
                    raise OmEngineError("SIMULATION_OUTPUT_TRUNCATED", stage) from None
                raise
            await record_usage(answer.usage)
            return answer.text

        async def record_plan(plan: dict[str, Any]) -> None:
            async with sessions.begin() as db:
                current = await _running(db, job.id)
                prior = current.progress.get("plan")
                if prior is not None and (
                    checkpoint is None
                    or any(
                        value != prior.get(key) for key, value in plan.items() if key != "issues"
                    )
                ):
                    raise OmEngineError("ENGINE_PROTOCOL_ERROR", "outline")
                blocked = bool(plan["issues"])
                current.stage = "outline" if blocked else "scene-content"
                start_order = checkpoint["startOrder"] if checkpoint else 1
                current.progress = {
                    **current.progress,
                    "plan": plan,
                    "preflight_revision": PREFLIGHT_REVISION,
                    "scene_order": None if blocked else start_order,
                }

        async def record_scene(raw: dict[str, Any]) -> None:
            scene = admit_om_scene(job.course_id, raw)
            async with sessions.begin() as db:
                current = await _running(db, job.id)
                progress = current.progress
                outlines = progress["plan"]["outlines"]
                saved = progress.get("scenes", [])
                order = len(saved) + 1
                if progress.get("scene_order") != order or order > len(outlines):
                    raise OmEngineError("ENGINE_PROTOCOL_ERROR", "assembly")
                bind_om_scene(outlines[order - 1], scene)
                if any(item["id"] == scene["id"] for item in saved):
                    raise SnapshotError("INVALID_OM_CLASSROOM")
                next_order = order + 1 if order < len(outlines) else None
                current.stage = "scene-content" if next_order else "assembly"
                current.progress = {
                    **progress,
                    "scenes": [*saved, scene],
                    "scenes_completed": order,
                    "scene_order": next_order,
                }

        async with asyncio.timeout(RUN_SECONDS):
            await run_engine(
                job.goal, job.course_id, ask, record_plan, record_scene, checkpoint=checkpoint
            )
            async with sessions.begin() as db:
                current = await _running(db, job.id)
                plan = current.progress["plan"]
                result = {
                    "type": "result",
                    "courseTitle": plan["title"],
                    "languageDirective": plan["language_directive"],
                    "outlines": plan["outlines"],
                    "scenes": current.progress["scenes"],
                }
                await save_om_classroom(db, job.user_id, job.course_id, job.goal, result)
                current.progress = {
                    key: value for key, value in current.progress.items() if key != "scenes"
                }
                current.state = "succeeded"
                current.stage = "assembly"
                current.published_course_id = job.course_id
                current.deadline_at = None
    except asyncio.CancelledError:
        try:
            await _fail(sessions, job.id, "INTERRUPTED")
        except SQLAlchemyError as error:
            logger.warning("OM job interruption could not be stored (%s)", type(error).__name__)
        raise
    except TimeoutError:
        await _fail(sessions, job.id, "GENERATION_TIMEOUT")
    except ProviderError as error:
        await _fail(sessions, job.id, f"PROVIDER_{error.code.value}")
    except OmEngineError as error:
        await _fail(sessions, job.id, error.code, error.stage)
    except SnapshotError:
        await _fail(sessions, job.id, "ARTIFACT_REJECTED", "assembly")
    except Exception as error:
        logger.error("OM job execution failed (%s)", type(error).__name__)
        await _fail(sessions, job.id, "GENERATION_FAILED")


async def om_job_worker(sessions: async_sessionmaker[AsyncSession]) -> None:
    while True:
        if om_generation_enabled():
            try:
                async with sessions.begin() as db:
                    job = await _claim(db)
                if job is not None:
                    await _execute(sessions, job)
                    continue
            except SQLAlchemyError as error:
                logger.warning("OM job queue unavailable (%s)", type(error).__name__)
        await asyncio.sleep(POLL_SECONDS)
