"""Queue and publish private classroom jobs without replaying an in-flight model call."""

import asyncio
import json
import logging
from collections.abc import Mapping
from datetime import datetime, timedelta
from os import getenv
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import event, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import provider_factory
from app.core.product_mode import course_generation_enabled, procedural_skill_enabled
from app.models.auth import User
from app.models.course_generation_job import CourseGenerationJob
from app.models.free_course import FreeCourse
from app.services.course_engine import (
    SIMULATION_OUTPUT_ERRORS,
    SIMULATION_REPAIR_GUIDANCE,
    CourseEngineError,
    run_engine,
)
from app.services.course_runtime import (
    enter_legacy,
    finish_legacy,
    legacy_scope,
    reserve_legacy,
)
from app.services.course_step_settlement import (
    CapacityBusy,
    DispatchUnavailable,
    TerminalReceipt,
    settle_dispatch,
)
from app.services.course_step_store import StepConflict
from app.services.free_course_contract import validate
from app.services.free_course_snapshots import SnapshotError
from app.services.generated_classrooms import (
    admit_generated_scene,
    bind_generated_scene,
    check_code_source,
    check_generated_course_size,
    generated_classroom_prefix,
    save_generated_classroom,
)
from app.services.playback_diagnostics import (
    PlaybackCheckError,
    PlaybackDiagnostic,
    repair_instruction,
    safe_diagnostic,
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
RESUMABLE_FAILURES = frozenset(
    {
        *SIMULATION_OUTPUT_ERRORS,
        "UNSUPPORTED_SCENE_TYPE",
        "ENGINE_REJECTED_OUTPUT",
        "ARTIFACT_REJECTED",
        "ENGINE_UNAVAILABLE",
        "SKILL_DISABLED",
        "REQUIRED_TEMPLATE_UNAVAILABLE",
        "PROVIDER_CONFIGURATION_MISSING",
        "PROVIDER_INVALID_TARGET",
        "PROVIDER_AUTHENTICATION_FAILED",
        "PROVIDER_CAPABILITY_UNAVAILABLE",
        "PROVIDER_INVALID_OUTPUT",
        "MODEL_BUDGET_EXHAUSTED",
        "MODEL_INPUT_BUDGET_EXHAUSTED",
    }
)
logger = logging.getLogger(__name__)


def simulation_content(progress: dict[str, Any], kind: str, order: int) -> bool:
    outlines = progress.get("plan", {}).get("outlines", [])
    return (
        kind == "content"
        and 0 < order <= len(outlines)
        and outlines[order - 1].get("widget_type") == "simulation"
    )


def step_output_limit(progress: dict[str, Any], kind: str, order: int) -> int:
    return 8192 if simulation_content(progress, kind, order) else P0_DEFAULT_MAX_OUTPUT_TOKENS


def course_text_request(system: str, user: str) -> TextRequest:
    return TextRequest(
        (ChatMessage("system", system), ChatMessage("user", user)),
        max_output_tokens=P0_DEFAULT_MAX_OUTPUT_TOKENS,
    )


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
    task_engine_mode: bool = False,
) -> tuple[CourseGenerationJob, bool]:
    created = await db.scalar(
        insert(CourseGenerationJob)
        .values(
            id=uuid4(),
            user_id=owner_id,
            course_id=uuid4(),
            idempotency_key=key,
            goal=goal,
            progress={"task_engine_mode": True} if task_engine_mode else {},
        )
        .on_conflict_do_nothing(
            index_elements=[CourseGenerationJob.user_id, CourseGenerationJob.idempotency_key]
        )
        .returning(CourseGenerationJob)
    )
    if created is not None:
        return created, True
    existing = await db.scalar(
        select(CourseGenerationJob).where(
            CourseGenerationJob.user_id == owner_id, CourseGenerationJob.idempotency_key == key
        )
    )
    if (
        existing is None
        or existing.goal != goal
        or bool(existing.progress.get("task_engine_mode")) != task_engine_mode
    ):
        raise SnapshotError("IDEMPOTENCY_CONFLICT")
    return existing, False


async def read_job(
    db: AsyncSession,
    owner_id: UUID,
    course_id: UUID,
) -> tuple[CourseGenerationJob, datetime]:
    row = (
        await db.execute(
            select(CourseGenerationJob, func.now()).where(
                CourseGenerationJob.course_id == course_id,
                CourseGenerationJob.user_id == owner_id,
            )
        )
    ).one_or_none()
    if row is None:
        raise SnapshotError("NOT_FOUND")
    return row[0], row[1]


async def read_job_classroom(
    db: AsyncSession, owner_id: UUID, course_id: UUID
) -> tuple[CourseGenerationJob, datetime, dict[str, Any] | None]:
    job, now = await read_job(db, owner_id, course_id)
    if job.state == "succeeded":
        artifact = await db.scalar(
            select(FreeCourse.generated_classroom).where(
                FreeCourse.id == job.published_course_id, FreeCourse.user_id == owner_id
            )
        )
        if artifact is None:
            raise SnapshotError("PUBLIC_PROJECTION_INVALID")
        if job.scheduler_version == 2:
            saved_scenes = artifact.get("scenes")
            saved_outline = artifact.get("outlines")
            if (
                not isinstance(saved_scenes, list)
                or not isinstance(saved_outline, list)
                or not 0 < job.prefix_count == len(saved_scenes) == len(saved_outline)
            ):
                raise SnapshotError("PUBLIC_PROJECTION_INVALID")
        return job, now, artifact
    plan = job.progress.get("plan")
    if plan is None:
        return job, now, None
    scenes = job.progress.get("scenes", [])
    if (
        job.progress.get("scenes_completed", 0) != len(scenes)
        or (job.scheduler_version == 2 and job.prefix_count != len(scenes))
    ):
        raise SnapshotError("PUBLIC_PROJECTION_INVALID")
    try:
        artifact = generated_classroom_prefix(course_id, plan, scenes)
    except (SnapshotError, KeyError, TypeError, ValueError):
        raise SnapshotError("PUBLIC_PROJECTION_INVALID") from None
    return job, now, artifact


async def list_unfinished_jobs(
    db: AsyncSession, owner_id: UUID
) -> list[tuple[CourseGenerationJob, datetime]]:
    rows = await db.execute(
        select(CourseGenerationJob, func.now())
        .where(
            CourseGenerationJob.user_id == owner_id,
            CourseGenerationJob.published_course_id.is_(None),
        )
        .order_by(CourseGenerationJob.updated_at.desc(), CourseGenerationJob.id.desc())
        .limit(20)
    )
    return [(job, now) for job, now in rows]


def _effective_limits(progress: dict[str, Any]) -> tuple[int, int]:
    branch = progress.get("legacy_handout_budget", progress.get("handout", {}))
    return (
        min(progress["call_limit"], _budget_limit("EDUMIND_OM_MAX_MODEL_CALLS", MAX_MODEL_CALLS))
        - branch.get("calls", 0),
        min(
            progress["prompt_byte_limit"],
            _budget_limit("EDUMIND_OM_MAX_PROMPT_BYTES", MAX_PROMPT_BYTES),
        )
        - branch.get("bytes", 0),
    )


def remaining_scene_calls(job: CourseGenerationJob) -> int:
    """Count new calls only. Serial v2 can finish a persisted candidate locally."""
    progress = job.progress
    if job.scheduler_version == 2 and "remaining_step_calls" in progress:
        return max(
            0,
            int(progress["remaining_step_calls"]) - int(bool(progress.get("local_candidate_step"))),
        )
    remaining = 2 * max(
        0,
        len(progress.get("plan", {}).get("outlines", []))
        - int(progress.get("scenes_completed", 0)),
    )
    if job.state == "running" and job.stage in ("scene-content", "scene-actions"):
        remaining -= int(job.stage == "scene-actions") + int(
            progress.get("dispatched_stage") == job.stage
        )
    return max(0, remaining)


def shared_budget(job: CourseGenerationJob) -> dict[str, int] | None:
    progress = job.progress
    if (
        job.class_policy == "step"
        or type(progress.get("call_limit")) is not int
        or type(progress.get("prompt_byte_limit")) is not int
    ):
        return None
    branch = progress.get("legacy_handout_budget", progress.get("handout", {}))
    calls, byte_limit = _effective_limits(progress)
    classroom_calls = progress.get("calls_used", 0)
    handout_calls = branch.get("calls", 0)
    classroom_bytes = progress.get("prompt_bytes", 0)
    handout_bytes = branch.get("bytes", 0)
    return {
        "call_limit": calls + handout_calls,
        "classroom_calls": classroom_calls,
        "handout_calls": handout_calls,
        "remaining_calls": max(0, calls - classroom_calls),
        "classroom_minimum_calls": remaining_scene_calls(job),
        "handout_minimum_calls": int(branch.get("status") in ("failed", "queued")),
        "prompt_byte_limit": byte_limit + handout_bytes,
        "classroom_prompt_bytes": classroom_bytes,
        "handout_prompt_bytes": handout_bytes,
        "remaining_prompt_bytes": max(0, byte_limit - classroom_bytes),
        "last_denied_prompt_bytes": progress.get("denied_prompt_bytes") or 0,
    }


usage_logger = logging.getLogger(f"{__name__}.usage")
usage_logger.setLevel(logging.INFO)
if not usage_logger.hasHandlers():
    usage_logger.addHandler(logging.StreamHandler())


def log_usage(
    db: AsyncSession,
    job: CourseGenerationJob,
    action: str,
    outcome: str,
    reason: str | None = None,
    *,
    original: str | None = None,
    denied_bytes: int | None = None,
    step: Mapping[str, Any] | None = None,
) -> None:
    """Snapshot only service codes and counters under the job lock. Never log payloads."""
    progress = job.progress
    branch = progress.get("handout", {})
    handout = action.startswith("handout")
    attempt = len(branch.get("keys", [])) if handout else len(progress.get("resume_keys", []))
    data: dict[str, Any] = {
        "job_id": str(job.id),
        "course_id": str(job.course_id),
        "action": action,
        "stage": "handout" if handout else "outline" if action == "preflight" else job.stage,
        "attempt": attempt + 1,
        "outcome": outcome,
        "reason": reason,
        "original_failure": original,
        "classroom_calls": progress.get("calls_used", 0),
        "classroom_prompt_bytes": progress.get("prompt_bytes", 0),
        "handout_calls": branch.get("calls", 0),
        "handout_prompt_bytes": branch.get("bytes", 0),
    }
    for name, source in (("classroom", progress), ("handout", branch)):
        for key in ("input_tokens", "output_tokens", "usage_reported_calls"):
            if key in source:
                data[f"{name}_{key}"] = source[key]
    budget = shared_budget(job)
    if budget is not None:
        data.update(budget)
        spare = budget["remaining_calls"] - budget["classroom_minimum_calls"]
        data["classroom_call_gap"] = max(0, -spare)
        data["combined_call_gap"] = max(0, budget["handout_minimum_calls"] - spare)
        size = denied_bytes if handout else budget["last_denied_prompt_bytes"]
        if size:
            data["denied_bytes"] = size
            data["prompt_byte_gap"] = max(0, size - budget["remaining_prompt_bytes"])

    if step is not None:
        for field in ("kind", "scene_order", "revision", "epoch", "attempt_no", "attempt_id",
                      "reported_input", "reported_output", "pending_count", "missing_usage",
                      "failure_id", "error_code", "stop_reason", "plan_revision", "retry_count",
                      "retry_at_ms", "output_limit", "output_model", "output_protocol",
                      "output_outcome"):
            if field in step:
                data[field] = step[field]
        data["attempt"] = step["attempt_no"]
    message = json.dumps(data, separators=(",", ":"))
    if outcome == "rejected":  # Read-only refusal rolls the request transaction back.
        usage_logger.info(message)
        return

    transaction = db.sync_session.get_transaction()

    def committed(session: Any) -> None:
        if session.get_transaction() is transaction:
            usage_logger.info(message)

    event.listen(db.sync_session, "after_commit", committed, once=True)


def requires_procedural_skill(progress: dict[str, Any]) -> bool:
    if progress.get("task_engine_mode"):
        return True
    if not progress.get("auto_procedural_skill"):
        return False
    plan = progress.get("plan")
    return plan is None or bool(plan.get("skill_profile"))


def resume_blocker(job: CourseGenerationJob) -> str | None:
    progress = job.progress
    plan = progress.get("plan", {})
    remaining = len(plan.get("outlines", [])) - len(progress.get("scenes", []))
    known_interruption = (
        job.failure_code == "INTERRUPTED" and progress.get("request_pending") is False
    )
    if job.state != "failed":
        return "NOT_FAILED"
    if progress.get("task_engine_mode") and not procedural_skill_enabled():
        return "SKILL_DISABLED"
    if job.failure_code not in RESUMABLE_FAILURES and not known_interruption:
        if job.failure_code == "INTERRUPTED" or (
            progress.get("request_pending") is True and job.failure_code != "PROVIDER_RATE_LIMITED"
        ):
            return "UNKNOWN_RESULT"
        return "FAILURE_NOT_RESUMABLE"
    if not plan.get("generation_outlines"):
        return "CHECKPOINT_MISSING"
    if plan.get("issues") and progress.get("preflight_revision") == PREFLIGHT_REVISION:
        return "UNSUPPORTED_OUTLINE"
    if remaining < 0 or progress.get("scenes_completed", 0) != len(progress.get("scenes", [])):
        return "CHECKPOINT_INVALID"
    if len(progress.get("resume_keys", [])) >= MAX_RESUME_KEYS:
        return "RESUME_LIMIT"
    if remaining == 0 and not known_interruption:
        return "FAILURE_NOT_RESUMABLE"
    if remaining:
        budget = shared_budget(job)
        if budget is None:
            return "CHECKPOINT_INVALID"
        if budget["remaining_calls"] < budget["classroom_minimum_calls"]:
            return "CALL_BUDGET"
        if budget["remaining_prompt_bytes"] == 0 or (
            job.failure_code == "MODEL_INPUT_BUDGET_EXHAUSTED"
            and job.stage == "scene-content"
            and progress.get("denied_base_prompt_bytes", 0) > budget["remaining_prompt_bytes"]
        ):
            return "INPUT_BUDGET"
    try:
        _checkpoint(progress, job.course_id)
    except (SnapshotError, KeyError, TypeError, ValueError):
        return "CHECKPOINT_INVALID"
    return None


def can_resume(job: CourseGenerationJob) -> bool:
    return resume_blocker(job) is None


def _widget_field(raw: dict[str, Any], field: str) -> Any:
    outline = raw.get("widgetOutline")
    return outline.get(field) if isinstance(outline, dict) else None


def _checkpoint(progress: dict[str, Any], course_id: UUID) -> dict[str, Any]:
    plan, scenes = progress["plan"], progress.get("scenes", [])
    validate("OmCoursePlan", plan)
    if bool(plan.get("skill_profile")) != bool(progress.get("task_engine_mode")):
        raise SnapshotError("OM_CHECKPOINT_INVALID")
    outlines = plan["outlines"]
    original = plan["generation_outlines"]
    ordered_fields = ("id", "order", "type", "title")
    if (
        len(outlines) != len(original)
        or len(scenes) > len(outlines)
        or progress.get("scenes_completed", 0) != len(scenes)
        or any(
            outline["order"] != order
            or any(outline[field] != raw.get(field) for field in ordered_fields)
            or outline.get("widget_type") != raw.get("widgetType")
            or outline.get("widget_language") != _widget_field(raw, "language")
            or (
                outline.get("widget_type") == "game"
                and "game_profile" in plan
                and outline.get("game_type") != _widget_field(raw, "gameType")
            )
            or (
                outline.get("widget_type") == "visualization3d"
                and "three_profile" in plan
                and outline.get("visualization_type") != _widget_field(raw, "visualizationType")
            )
            for order, (outline, raw) in enumerate(zip(outlines, original, strict=True), 1)
        )
    ):
        raise SnapshotError("OM_CHECKPOINT_INVALID")
    scene_ids = set()
    sources = progress.get("code_lab_sources", {})
    for outline, scene in zip(outlines, scenes, strict=False):
        admitted = admit_generated_scene(course_id, scene, admitted_tables=True)
        bind_generated_scene(outline, admitted)
        check_code_source(admitted, sources.get(admitted["id"]))
        if admitted["id"] in scene_ids:
            raise SnapshotError("OM_CHECKPOINT_INVALID")
        scene_ids.add(admitted["id"])
    return {
        "outlines": original,
        **({"diagramProfile": plan["diagram_profile"]} if "diagram_profile" in plan else {}),
        **({"skillProfile": plan["skill_profile"]} if "skill_profile" in plan else {}),
        **({"threeProfile": plan["three_profile"]} if "three_profile" in plan else {}),
        **({"gameProfile": plan["game_profile"]} if "game_profile" in plan else {}),
        **({"codeProfile": plan["code_profile"]} if "code_profile" in plan else {}),
        "languageDirective": plan["language_directive"],
        "courseTitle": plan["title"],
        "startOrder": len(scenes) + 1,
        "previousSpeeches": [
            action["text"] for action in scenes[-1]["actions"] if action["type"] == "speech"
        ]
        if scenes
        else [],
    }


async def resume_job(
    db: AsyncSession, owner_id: UUID, course_id: UUID, key: str
) -> tuple[CourseGenerationJob, bool]:
    job = await db.scalar(
        select(CourseGenerationJob)
        .where(CourseGenerationJob.course_id == course_id, CourseGenerationJob.user_id == owner_id)
        .with_for_update()
    )
    if job is None:
        raise SnapshotError("NOT_FOUND")
    keys = job.progress.get("resume_keys", [])
    if key in keys:
        return job, False
    blocker = resume_blocker(job)
    if blocker:
        log_usage(db, job, "resume", "rejected", blocker, original=job.failure_code)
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
    diagnostic = (
        safe_diagnostic(job.progress.get("diagnostic"))
        if job.failure_code in ("ARTIFACT_REJECTED", "ENGINE_REJECTED_OUTPUT")
        and job.progress.get("scene_order") == order
        else None
    )
    job.progress = {
        **job.progress,
        "resume_keys": [*keys, key],
        "scene_order": order if order <= len(checkpoint["outlines"]) else None,
        "repair_code": repair_code,
        "repair_diagnostic": diagnostic.model_dump(exclude_none=True) if diagnostic else None,
        "diagnostic": None,
        "request_pending": False,
    }
    log_usage(db, job, "resume", "accepted", original=job.failure_code)
    job.state = "queued"
    job.stage = "scene-content" if job.progress["scene_order"] is not None else "assembly"
    job.failure_code = None
    return job, True


async def _claim(db: AsyncSession) -> CourseGenerationJob | None:
    expired = await db.scalars(
        update(CourseGenerationJob)
        .where(
            CourseGenerationJob.scheduler_version == 1,
            CourseGenerationJob.state == "running",
            CourseGenerationJob.deadline_at <= func.now(),
        )
        .values(state="failed", deadline_at=None, failure_code="INTERRUPTED")
        .returning(CourseGenerationJob)
    )
    for interrupted in expired:
        log_usage(db, interrupted, "classroom", "failed", "INTERRUPTED")
    job = await db.scalar(
        select(CourseGenerationJob)
        .where(CourseGenerationJob.user_id.in_(select(User.id).where(User.kind == "account")))
        .where(CourseGenerationJob.scheduler_version == 1, CourseGenerationJob.state == "queued")
        .order_by(CourseGenerationJob.created_at, CourseGenerationJob.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if job is not None:
        job.state = "running"
        if not job.progress.get("resume_keys"):
            job.stage = "outline"
            job.progress = {
                **job.progress,
                "call_limit": _budget_limit("EDUMIND_OM_MAX_MODEL_CALLS", MAX_MODEL_CALLS),
                "prompt_byte_limit": _budget_limit("EDUMIND_OM_MAX_PROMPT_BYTES", MAX_PROMPT_BYTES),
            }
        now = await db.scalar(select(func.now()))
        assert now is not None
        job.deadline_at = now + timedelta(seconds=RUN_SECONDS + 5)
    return job


async def _running(db: AsyncSession, claim: CourseGenerationJob) -> CourseGenerationJob:
    job = await db.scalar(
        select(CourseGenerationJob)
        .where(
            CourseGenerationJob.id == claim.id,
            CourseGenerationJob.state == "running",
            CourseGenerationJob.deadline_at == claim.deadline_at,
            CourseGenerationJob.deadline_at > func.now(),
        )
        .with_for_update()
    )
    if job is None:
        raise CourseEngineError("INTERRUPTED")
    return job


async def _fail(
    sessions: async_sessionmaker[AsyncSession],
    claim: CourseGenerationJob,
    code: str,
    stage: str | None = None,
    diagnostic: PlaybackDiagnostic | None = None,
) -> None:
    values: dict[str, Any] = {"state": "failed", "deadline_at": None, "failure_code": code}
    if stage is not None:
        values["stage"] = stage
    async with sessions.begin() as db:
        current = await db.scalar(
            select(CourseGenerationJob)
            .where(
                CourseGenerationJob.id == claim.id,
                CourseGenerationJob.state == "running",
                CourseGenerationJob.deadline_at == claim.deadline_at,
            )
            .with_for_update()
        )
        if current is None:
            return
        for key, value in values.items():
            setattr(current, key, value)
        progress = dict(current.progress)
        progress.pop("diagnostic", None)
        if diagnostic is not None:
            progress["diagnostic"] = diagnostic.model_dump(exclude_none=True)
            logger.warning(
                "Classroom playback rejected stage=%s order=%s diagnostic=%s",
                current.stage,
                progress.get("scene_order"),
                progress["diagnostic"],
            )
        current.progress = progress
        log_usage(db, current, "classroom", "failed", code)


async def _execute(sessions: async_sessionmaker[AsyncSession], job: CourseGenerationJob) -> None:
    try:
        skill_mode = bool((job.progress or {}).get("task_engine_mode"))
        if skill_mode and not procedural_skill_enabled():
            raise CourseEngineError("SKILL_DISABLED", "outline")
        checkpoint = (
            _checkpoint(job.progress, job.course_id)
            if (job.progress or {}).get("resume_keys")
            else None
        )
        repair_code = job.progress.get("repair_code") if checkpoint else None
        repair_diagnostic = (
            safe_diagnostic(job.progress.get("repair_diagnostic")) if checkpoint else None
        )
        publish_only = checkpoint and checkpoint["startOrder"] > len(checkpoint["outlines"])
        gateway = None if publish_only else provider_factory.build_default_provider_gateway()
        dispatch = None if publish_only else await legacy_scope(sessions, job)

        async def record_usage(usage: TokenUsage | None, *, settled: bool = False) -> None:
            reported = (
                usage is not None
                and usage.input_tokens is not None
                and usage.output_tokens is not None
            )
            if not settled and not reported:
                return
            async with sessions.begin() as db:
                current = await _running(db, job)
                progress = dict(current.progress)
                if settled:
                    progress["request_pending"] = False
                if (
                    usage is not None
                    and usage.input_tokens is not None
                    and usage.output_tokens is not None
                ):
                    progress.update(
                        input_tokens=progress.get("input_tokens", 0) + usage.input_tokens,
                        output_tokens=progress.get("output_tokens", 0) + usage.output_tokens,
                        usage_reported_calls=progress.get("usage_reported_calls", 0) + 1,
                    )
                current.progress = progress

        async def ask(stage: str, order: int | None, system: str, user: str) -> str:
            base_prompt_bytes = len(system.encode()) + len(user.encode())
            if (
                checkpoint
                and order == checkpoint["startOrder"]
                and stage == "scene-content"
                and repair_code in SIMULATION_OUTPUT_ERRORS
            ):
                guidance = SIMULATION_REPAIR_GUIDANCE[repair_code]
                user += (
                    f"\n\n## Repair this simulation scene ({repair_code})\n{guidance}\n"
                    "Keep the original scene topic and teaching goals. "
                    "Return the complete replacement HTML for this scene only."
                )
            if checkpoint and order == checkpoint["startOrder"] and repair_diagnostic:
                user += repair_instruction(repair_diagnostic, stage)
            request_size = len(system.encode()) + len(user.encode())
            while True:
                try:
                    async with sessions.begin() as db:
                        reservation = (
                            await reserve_legacy(db, dispatch, request_size) if dispatch else None
                        )
                        current = await _running(db, job)
                        current.stage = stage
                        progress = current.progress
                        if progress.get("scene_order") != order:
                            raise CourseEngineError("ENGINE_PROTOCOL_ERROR", stage)
                        simulation_content = (
                            stage == "scene-content"
                            and order is not None
                            and progress["plan"]["outlines"][order - 1].get("widget_type")
                            == "simulation"
                        )
                        calls = progress.get("calls_used", 0)
                        size = progress.get("prompt_bytes", 0) + request_size
                        call_limit, byte_limit = _effective_limits(progress)
                        call_allowed = calls < call_limit
                        input_allowed = size <= byte_limit
                        if call_allowed and not input_allowed:
                            current.progress = {
                                **progress,
                                "denied_prompt_bytes": request_size,
                                "denied_base_prompt_bytes": base_prompt_bytes,
                            }
                        if reservation is not None:
                            if call_allowed and input_allowed:
                                await enter_legacy(
                                    db,
                                    current,
                                    "classroom",
                                    stage,
                                    current.deadline_at,
                                    reservation,
                                )
                            else:
                                await settle_dispatch(
                                    db,
                                    reservation.attempt,
                                    TerminalReceipt("cancelled_reservation", 0, 0, 0),
                                )
                        if call_allowed and input_allowed:
                            current.progress = {
                                **progress,
                                "denied_prompt_bytes": None,
                                "denied_base_prompt_bytes": 0,
                                "calls_used": calls + 1,
                                "prompt_bytes": size,
                                "request_pending": True,
                                "dispatched_stage": stage,
                            }
                    break
                except CapacityBusy:
                    await asyncio.sleep(POLL_SECONDS)
                except DispatchUnavailable:
                    raise CourseEngineError("DISPATCH_UNAVAILABLE", stage) from None
            if not call_allowed:
                raise CourseEngineError("MODEL_BUDGET_EXHAUSTED", stage)
            if not input_allowed:
                raise CourseEngineError("MODEL_INPUT_BUDGET_EXHAUSTED", stage)
            try:
                assert gateway is not None
                answer = await gateway.generate_text(
                    course_text_request(system, user),
                    retry_safe=False,
                )
            except ProviderError as error:
                if dispatch:
                    from app.services.course_step_worker import terminal_failure

                    failure = terminal_failure(error)
                    await finish_legacy(
                        sessions,
                        reservation,
                        error.usage,
                        unknown=failure is None,
                        reason=failure.code if failure else None,
                    )
                await record_usage(error.usage)
                if (
                    simulation_content
                    and error.output_failure_reason is OutputFailureReason.OUTPUT_TOKEN_LIMIT
                ):
                    raise CourseEngineError("SIMULATION_OUTPUT_TRUNCATED", stage) from None
                raise
            except (Exception, asyncio.CancelledError):
                await finish_legacy(sessions, reservation, None, unknown=True)
                raise
            await finish_legacy(sessions, reservation, answer.usage)
            await record_usage(answer.usage, settled=True)
            return answer.text

        async def record_plan(plan: dict[str, Any]) -> None:
            async with sessions.begin() as db:
                current = await _running(db, job)
                prior = current.progress.get("plan")
                if prior is not None and (
                    checkpoint is None
                    or any(
                        value != prior.get(key) for key, value in plan.items() if key != "issues"
                    )
                ):
                    raise CourseEngineError("ENGINE_PROTOCOL_ERROR", "outline")
                blocked = bool(plan["issues"])
                current.stage = "outline" if blocked else "scene-content"
                start_order = checkpoint["startOrder"] if checkpoint else 1
                current.progress = {
                    **current.progress,
                    **({"handout": {"status": "queued"}} if not blocked and prior is None else {}),
                    "plan": plan,
                    "preflight_revision": PREFLIGHT_REVISION,
                    "dispatched_stage": None,
                    "scene_order": None if blocked else start_order,
                }
                budget = shared_budget(current)
                insufficient = (
                    skill_mode
                    and not blocked
                    and budget is not None
                    and budget["remaining_calls"] < budget["classroom_minimum_calls"]
                )
                reason = (
                    "UNSUPPORTED_OUTLINE" if blocked else "CALL_BUDGET" if insufficient else None
                )
                log_usage(db, current, "preflight", "blocked" if reason else "passed", reason)
            if insufficient:
                raise CourseEngineError("MODEL_BUDGET_EXHAUSTED", "scene-content")

        async def record_scene(raw: dict[str, Any]) -> None:
            scene = admit_generated_scene(
                job.course_id, {key: value for key, value in raw.items() if key != "_code_source"}
            )
            source = raw.get("_code_source")
            check_code_source(scene, source)
            async with sessions.begin() as db:
                current = await _running(db, job)
                progress = current.progress
                outlines = progress["plan"]["outlines"]
                saved = progress.get("scenes", [])
                order = len(saved) + 1
                if progress.get("scene_order") != order or order > len(outlines):
                    raise CourseEngineError("ENGINE_PROTOCOL_ERROR", "assembly")
                bind_generated_scene(outlines[order - 1], scene)
                if any(item["id"] == scene["id"] for item in saved):
                    raise PlaybackCheckError("COURSE_STRUCTURE", field="id")
                updated_scenes = [*saved, scene]
                artifact = generated_classroom_prefix(
                    job.course_id, progress["plan"], updated_scenes
                )
                sources = {**progress.get("code_lab_sources", {})}
                if source is not None:
                    sources[scene["id"]] = source
                check_generated_course_size(artifact, sources)
                next_order = order + 1 if order < len(outlines) else None
                current.stage = "scene-content" if next_order else "assembly"
                current.progress = {
                    **progress,
                    "scenes": updated_scenes,
                    **({"code_lab_sources": sources} if sources else {}),
                    "repair_code": None,
                    "repair_diagnostic": None,
                    "dispatched_stage": None,
                    "scenes_completed": order,
                    "scene_order": next_order,
                }

        async with asyncio.timeout(RUN_SECONDS):
            if not publish_only:
                await run_engine(
                    job.goal,
                    job.course_id,
                    ask,
                    record_plan,
                    record_scene,
                    checkpoint=checkpoint,
                    **({"task_engine_mode": True} if skill_mode else {}),
                )
            async with sessions.begin() as db:
                current = await _running(db, job)
                plan = current.progress["plan"]
                result = {
                    "type": "result",
                    "courseTitle": plan["title"],
                    "languageDirective": plan["language_directive"],
                    "outlines": plan["outlines"],
                    "scenes": current.progress["scenes"],
                }
                await save_generated_classroom(
                    db, job.user_id, job.course_id, job.goal, result,
                    admitted_tables=True, prepare_quiz=True,
                )
                current.progress = {
                    key: value for key, value in current.progress.items() if key != "scenes"
                }
                current.state = "succeeded"
                current.stage = "assembly"
                current.published_course_id = job.course_id
                current.deadline_at = None
                log_usage(db, current, "classroom", "succeeded")
    except asyncio.CancelledError:
        try:
            await _fail(sessions, job, "INTERRUPTED")
        except SQLAlchemyError as error:
            logger.warning(
                "Course generation interruption could not be stored (%s)", type(error).__name__
            )
        raise
    except TimeoutError:
        await _fail(sessions, job, "GENERATION_TIMEOUT")
    except ProviderError as error:
        await _fail(sessions, job, f"PROVIDER_{error.code.value}")
    except CourseEngineError as error:
        await _fail(sessions, job, error.code, error.stage, error.diagnostic)
    except PlaybackCheckError as error:
        await _fail(sessions, job, "ARTIFACT_REJECTED", "assembly", error.diagnostic)
    except StepConflict:
        await _fail(sessions, job, "DISPATCH_UNAVAILABLE")
    except SnapshotError:
        await _fail(
            sessions,
            job,
            "ARTIFACT_REJECTED",
            "assembly",
            PlaybackDiagnostic(reason="INVALID_FIELDS"),
        )
    except Exception as error:
        logger.error("Course generation execution failed (%s)", type(error).__name__)
        await _fail(sessions, job, "GENERATION_FAILED")


async def course_generation_worker(sessions: async_sessionmaker[AsyncSession]) -> None:
    while True:
        if course_generation_enabled():
            try:
                async with sessions.begin() as db:
                    job = await _claim(db)
                if job is not None:
                    await _execute(sessions, job)
                    continue
            except (SQLAlchemyError, StepConflict) as error:
                logger.warning("Course generation queue unavailable (%s)", type(error).__name__)
        await asyncio.sleep(POLL_SECONDS)
