"""Project and recover the first missing step of an owner-bound v2 classroom."""

from dataclasses import dataclass
from datetime import datetime
from os import getenv
from uuid import UUID

from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.product_mode import course_generation_enabled, procedural_skill_enabled
from app.models.course_generation_job import CourseGenerationJob as Job
from app.services.course_future_output import CONFIRMATION, approvals, branch_output, future_output
from app.services.course_generation_jobs import requires_procedural_skill
from app.services.course_output import require_course_output
from app.services.course_protocol import DemoJobs
from app.services.course_step_retry import CREATION_NOTICE_KEY, continuation_enabled
from app.services.course_step_settlement import (
    CapacityBusy,
    DispatchUnavailable,
    GrantUnavailable,
    check_grant,
    check_slot_capacity,
    protect_classroom_loss,
)
from app.services.course_step_store import one
from app.services.generation_output_policy import OutputProtocol
from app.services.provider_gateway import ProviderError

STAGE_KIND = {
    "outline": "outline", "scene-content": "content", "scene-actions": "actions",
    "assembly": "assemble",
}


def continuation_rollout() -> bool:
    return getenv("EDUMIND_OM_CLASSROOM_CONTINUATION") == "1"


def continuation_available(job: Job) -> bool:
    return job.scheduler_version == 2 and job.class_policy == "step" and (
        continuation_rollout() or continuation_enabled(job.class_policy, job.progress)
    )


@dataclass(frozen=True)
class Frontier:
    kind: str
    order: int | None

    def public(self) -> dict:
        return {"kind": self.kind, "scene_order": self.order}


def requires_loss_recovery(job: Job) -> bool:
    return job.failure_code == "UNKNOWN_RESULT" or bool(job.progress.get("request_pending"))


def frontier(job: Job) -> Frontier | None:
    if job.state == "succeeded" or job.published_course_id is not None:
        return None
    plan = job.progress.get("plan")
    if not plan:
        return Frontier("outline", None)
    if job.prefix_count == len(plan["outlines"]):
        return Frontier("publish", None)
    kind = STAGE_KIND.get(job.stage, "content")
    if kind == "outline":
        kind = "content"
    return Frontier(kind, job.prefix_count + 1)


@dataclass(frozen=True)
class ResumeState:
    step: Frontier | None
    reason: str | None
    retry_at: datetime | None = None
    confirm_cost: bool = False
    attempt: UUID | None = None

    @property
    def ready(self) -> bool:
        return self.reason in {None, "cost_confirmation"} and self.step is not None

    def public(self) -> dict:
        return {
            "next": self.step.public() if self.step else None,
            "reason": self.reason,
            "retry_at": self.retry_at,
            "confirm_cost": self.confirm_cost,
        }


async def loss_attempt(db: AsyncSession, job: Job, step: Frontier) -> RowMapping | None:
    return await one(db, """
        SELECT a.id,r.classroom_protect_until,r.released_at,r.dispatch_state,
            r.classroom_protect_until > clock_timestamp() AS protected,
            r.detached_at,r.dispatched_at,r.grant_id=b.grant_id AS correct_grant
        FROM om_run_attempts a
        JOIN om_run_steps s ON s.id=a.step_id
        JOIN om_run_branches b ON b.job_id=a.job_id AND b.owner_id=a.owner_id
            AND b.branch='classroom'
        JOIN om_run_settlements r ON r.attempt_id=a.settlement_ref
        WHERE a.job_id=:job AND a.owner_id=:owner AND a.epoch <= b.epoch
            AND s.plan_revision=:plan AND s.kind=:kind AND s.scene_order=:scene
            AND a.state='unknown' AND s.state='unknown'
        ORDER BY a.attempt_no DESC LIMIT 1
    """, job=job.id, owner=job.user_id, plan=max(1, job.plan_revision),
        kind=step.kind, scene=step.order or 0)


async def historical_resume(db: AsyncSession, job: Job) -> ResumeState:
    """Read all prerequisites without modifying fees, history, revision or reservations."""
    step = frontier(job)
    if step is None or not course_generation_enabled() or (
        requires_procedural_skill(job.progress) and not procedural_skill_enabled()
    ):
        return ResumeState(step, "service_unavailable")
    try:
        output, permit = await branch_output(db, job, "classroom", required=True, confirmed=False)
        if output is None:
            return ResumeState(step, "service_unavailable")
    except ProviderError:
        return ResumeState(step, "service_unavailable")
    except GrantUnavailable:
        return ResumeState(step, "authorization_required")
    attempt = await loss_attempt(db, job, step)
    if (permit is not None and job.progress.get(CONFIRMATION) != permit.digest()
            and (attempt is None or attempt["id"] != permit.attempt)):
        return ResumeState(step, "step_attention")
    if attempt is None or not attempt["correct_grant"] or attempt["detached_at"] is not None or (
        attempt["dispatched_at"] is None or attempt["dispatch_state"] not in {"unknown", "returned"}
    ):
        return ResumeState(step, "step_attention")
    if attempt["released_at"] is None:
        if attempt["classroom_protect_until"] is None:
            return ResumeState(step, "protection_wait")
        if attempt["protected"]:
            return ResumeState(step, "protection_wait", attempt["classroom_protect_until"])
    if await one(db, """
        SELECT 1 FROM om_run_attempts WHERE owner_id=:owner AND job_id=:job
          AND id<>:attempt AND state IN ('unknown','reserved','dispatching') LIMIT 1
    """, owner=job.user_id, job=job.id, attempt=attempt["id"]):
        return ResumeState(step, "step_attention")
    grant = await one(db, """
        SELECT g.*,g.expires_at>clock_timestamp() AS current
        FROM om_run_branches b JOIN om_run_grants g ON g.id=b.grant_id
        WHERE b.owner_id=:owner AND b.job_id=:job AND b.branch='classroom'
          AND b.state IN ('unknown','paused') AND b.holder IS NULL
    """, owner=job.user_id, job=job.id)
    try:
        check_grant(grant, calls=1, prompt_bytes=1, tokens=1)
    except GrantUnavailable:
        return ResumeState(step, "authorization_required")
    state = await resume_capacity(db, job, grant["id"], loss=attempt["id"])
    if state.ready and permit is not None and job.progress.get(CONFIRMATION) != permit.digest():
        return ResumeState(step, "cost_confirmation", confirm_cost=True, attempt=attempt["id"])
    return state


async def resume_capacity(
    db: AsyncSession, job: Job, grant: UUID, *, loss: UUID | None = None,
) -> ResumeState:
    """Read current capacity without taking a slot or granting trial permission."""
    step = frontier(job)
    from app.services.course_runtime import read_dispatch_scope
    from app.services.course_step_store import JobScope, query

    scope = await read_dispatch_scope(db, JobScope(job.user_id, job.id))
    if scope is None or scope.grant != grant:
        return ResumeState(step, "step_attention")
    pools = (await query(db, "SELECT * FROM om_run_pools WHERE id=ANY(CAST(:pools AS uuid[]))",
                         pools=list(scope.pools))).mappings().all()
    if len(pools) != 4:
        return ResumeState(step, "step_attention")
    try:
        probe = await check_slot_capacity(db, pools, classroom_continuation=True)
    except CapacityBusy:
        return ResumeState(step, "capacity_busy")
    except DispatchUnavailable:
        return ResumeState(step, "service_unavailable")
    confirm = (loss is not None or probe is not None) and (
        job.progress.get(CREATION_NOTICE_KEY) is not True
    )
    return ResumeState(step, "cost_confirmation" if confirm else None,
                       confirm_cost=confirm, attempt=loss)


async def register_historical_loss(db: AsyncSession, demo: DemoJobs | None = None) -> bool:
    """Attach protection to one verified old request before any new claim."""
    if not continuation_rollout():
        return False
    try:
        output = require_course_output(OutputProtocol.RESPONSES)
    except ProviderError:
        return False
    row = await one(db, f"""
        SELECT a.id,g.id AS grant FROM om_course_jobs j
        JOIN om_run_branches b ON b.job_id=j.id AND b.owner_id=j.user_id
        JOIN om_runtime_jobs runtime ON runtime.job_id=j.id AND runtime.owner_id=j.user_id
        JOIN users u ON u.id=j.user_id AND u.kind='account'
        JOIN om_run_grants g ON g.id=b.grant_id AND g.id=runtime.grant_id
        JOIN om_run_attempts a ON a.job_id=j.id AND a.owner_id=j.user_id
        JOIN om_run_steps s ON s.id=a.step_id AND s.plan_revision=greatest(1,j.plan_revision)
        JOIN om_run_settlements r ON r.attempt_id=a.settlement_ref AND r.grant_id=g.id
        WHERE j.scheduler_version=2 AND j.class_policy='step'
          {demo.filter(historical=True) if demo else ''}
          AND j.state='failed' AND j.published_course_id IS NULL AND b.branch='classroom'
          AND b.state IN ('unknown','paused') AND b.holder IS NULL
          AND j.progress->>'generation_output_binding'=:binding
          AND r.classroom_protect_until IS NULL AND r.dispatch_state='unknown'
          AND r.dispatched_at IS NOT NULL AND r.detached_at IS NULL AND r.released_at IS NULL
          AND a.state='unknown' AND a.epoch<=b.epoch AND s.state='unknown'
          AND (
             (s.kind='outline' AND j.stage='outline' AND j.prefix_count=0)
             OR (s.kind='content' AND j.stage='scene-content' AND s.scene_order=j.prefix_count+1)
             OR (s.kind='actions' AND j.stage='scene-actions' AND s.scene_order=j.prefix_count+1)
          )
        ORDER BY a.finished_at NULLS LAST,a.id LIMIT 1 FOR UPDATE OF r SKIP LOCKED
    """, binding=output.binding, **(demo.params() if demo else {}))
    if row is not None:
        return await protect_classroom_loss(db, row["id"], row["grant"]) is not None
    for permit in approvals():
        if permit.branch != "classroom" or (demo and permit.job not in demo.legacy):
            continue
        job = await db.get(Job, permit.job)
        if job is None or not requires_loss_recovery(job):
            continue
        try:
            await future_output(db, job, "classroom", confirmed=False)
        except (ProviderError, GrantUnavailable):
            continue
        step = frontier(job)
        if step is None:
            continue
        attempt = await loss_attempt(db, job, step)
        if (
            attempt is not None and attempt["id"] == permit.attempt
            and attempt["dispatch_state"] == "unknown"
            and attempt["classroom_protect_until"] is None
            and await protect_classroom_loss(db, permit.attempt, permit.grant) is not None
        ):
            return True
    return False
