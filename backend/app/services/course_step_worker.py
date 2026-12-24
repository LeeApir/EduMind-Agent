"""Fenced step execution for managed and isolated classroom jobs."""

import asyncio
import logging
import math
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import RowMapping, func, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.product_mode import course_generation_enabled, procedural_skill_enabled
from app.models.course_generation_job import CourseGenerationJob as Job
from app.services import course_generation_jobs as jobs
from app.services import course_handouts as handouts
from app.services.course_engine import (
    SIMULATION_REPAIR_GUIDANCE,
    CourseEngineError,
    EngineStep,
    run_engine_step,
    validate_engine_plan,
)
from app.services.course_failures import record_failure
from app.services.course_runtime import (
    POOL_REFUSALS,
    DispatchScope,
    course_content_prefetch_enabled,
    pause_refused_pool,
    read_dispatch_scope,
)
from app.services.course_step_recovery import TAKEOVER_REPLAY
from app.services.course_step_retry import HARD_STOP, TRANSIENT, remaining_wait, schedule_retry
from app.services.course_step_settlement import (
    CapacityBusy,
    DispatchUnavailable,
    GrantUnavailable,
    Reservation,
    TerminalReceipt,
    check_grant,
    enter_dispatch,
    record_return,
    release_ended,
    reserve_dispatch,
    settle_dispatch,
    terminal_recorded,
)
from app.services.course_step_store import (
    JobScope,
    StepConflict,
    StepKey,
    StepLease,
    accept_candidate,
    add_step,
    begin_attempt,
    document_digest,
    invalidate_content_dependents,
    lock_attempt,
    lock_lease,
    one,
    query,
    read_accepted,
    save_candidate,
)
from app.services.free_course_snapshots import SnapshotError
from app.services.generated_classrooms import (
    MAX_RESULT_BYTES,
    admit_generated_scene,
    bind_generated_scene,
    check_code_source,
    check_generated_course_size,
    generated_classroom_prefix,
    save_generated_classroom,
)
from app.services.handout_json import MAX_BYTES as MAX_HANDOUT_BYTES
from app.services.handout_json import DraftError
from app.services.playback_diagnostics import (
    PlaybackCheckError,
    PlaybackDiagnostic,
    repair_instruction,
    safe_diagnostic,
)
from app.services.provider_gateway import (
    P0_DEFAULT_MAX_OUTPUT_TOKENS,
    OutputFailureReason,
    ProviderError,
    ProviderErrorCode,
    RejectionEvidence,
    TextRequest,
    TextResult,
)

Sessions = async_sessionmaker[AsyncSession]
FixedReply = Callable[[TextRequest], Awaitable[TextResult]]
CommitArtifact = Callable[[AsyncSession, Job, dict[str, Any]], Awaitable[None]]
Timeouts = {
    "outline": 300,
    "content": 300,
    "actions": 90,
    "assemble": 30,
    "publish": 30,
    "handout": 180,
}
STAGES = {
    "outline": "outline",
    "content": "scene-content",
    "actions": "scene-actions",
    "assemble": "assembly",
    "publish": "assembly",
}
PREFETCH_BRANCH_REFUSALS = POOL_REFUSALS | {
    "PROVIDER_429_UNCLASSIFIED",
    "PROVIDER_CAPABILITY_UNAVAILABLE",
    "UNKNOWN_RESULT",
}
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class IsolatedAuthorization:
    scope: JobScope
    grant: UUID
    pools: tuple[UUID, UUID, UUID, UUID]


@dataclass(frozen=True)
class StepTrialLimits:
    """Explicit authorization for fixed responses, independent of product limits."""

    calls: int
    prompt_bytes: int
    tokens: int

    def __post_init__(self) -> None:
        if any(
            type(value) is not int or value <= 0
            for value in (self.calls, self.prompt_bytes, self.tokens)
        ):
            raise ValueError("positive explicit trial limits required")


async def provision_isolated_job(
    db: AsyncSession,
    scope: JobScope,
    *,
    automatic_retries: bool = True,
    step_trial: StepTrialLimits | None = None,
    step_handout: bool = False,
) -> IsolatedAuthorization:
    """Explicit fixture setup. No HTTP option, deployment switch or live Provider."""
    name = await db.scalar(select(func.current_database()))
    if not name or not name.startswith("edumind_catalog_p15_t020_"):
        raise DispatchUnavailable("isolated test database required")
    job = await _locked_job(db, scope)
    if job.state != "queued" or job.scheduler_version != 1 or job.published_course_id is not None:
        raise StepConflict("job is not a new isolated fixture")
    if job.progress.keys() - {"task_engine_mode"}:
        raise StepConflict("job already has generation progress")
    if step_handout and step_trial is None:
        raise ValueError("step handout requires an explicit trial grant")
    grant = uuid4()
    pools = (uuid4(), uuid4(), uuid4(), uuid4())
    if step_trial is None:
        call_limit = jobs._budget_limit("EDUMIND_OM_MAX_MODEL_CALLS", jobs.MAX_MODEL_CALLS)
        byte_limit = jobs._budget_limit("EDUMIND_OM_MAX_PROMPT_BYTES", jobs.MAX_PROMPT_BYTES)
        token_limit = call_limit * P0_DEFAULT_MAX_OUTPUT_TOKENS + byte_limit
        if call_limit == 0 or byte_limit == 0:
            raise DispatchUnavailable("isolated grant disabled")
    else:
        if not course_generation_enabled() or (
            job.progress.get("task_engine_mode") and not procedural_skill_enabled()
        ):
            raise DispatchUnavailable("isolated generation disabled")
        call_limit, byte_limit, token_limit = (
            step_trial.calls,
            step_trial.prompt_bytes,
            step_trial.tokens,
        )
    await query(
        db,
        """
        INSERT INTO om_run_grants(id, expires_at, call_limit, byte_limit, token_limit)
        VALUES (:grant,clock_timestamp()+interval '1 hour',:calls,:bytes,:tokens)
    """,
        grant=grant,
        calls=call_limit,
        bytes=byte_limit,
        tokens=token_limit,
    )
    for pool, kind in zip(pools, ("deployment", "provider", "owner", "course"), strict=True):
        await query(
            db,
            """
            INSERT INTO om_run_pools(id, scope, capacity) VALUES (:id,:scope,:capacity)
        """,
            id=pool,
            scope=kind,
            capacity=2 if step_handout else 1,
        )
    for branch in ("classroom", "handout"):
        await query(
            db,
            """
            INSERT INTO om_run_branches (owner_id, job_id, branch, state, grant_id)
            VALUES (:owner,:job,:branch,:state,:grant)
        """,
            **scope.params(),
            branch=branch,
            state="queued"
            if branch == "classroom"
            else ("stopped" if step_trial is not None and not step_handout else "paused"),
            grant=grant,
        )
    job.scheduler_version = job.handout_scheduler_version = 2
    job.class_policy = "step" if step_trial is not None else "limited"
    job.handout_policy = "step" if step_handout else "limited"
    job.progress = {
        **job.progress,
        "calls_used": 0,
        "remaining_step_calls": 1,
        "automatic_retries": automatic_retries,
        **(
            {"handout": {"status": "waiting" if step_handout else "unavailable"}}
            if step_trial is not None
            else {"call_limit": call_limit, "prompt_byte_limit": byte_limit}
        ),
    }
    return IsolatedAuthorization(scope, grant, pools)


async def _locked_job(db: AsyncSession, scope: JobScope) -> Job:
    job = await db.scalar(
        select(Job).where(Job.id == scope.job, Job.user_id == scope.owner).with_for_update()
    )
    if job is None:
        raise StepConflict("job unavailable")
    return job


@dataclass(frozen=True)
class Work:
    kind: str
    order: int
    outline: str | None
    inputs: dict[str, Any]
    anchor: UUID | None = None


class Refusal(CourseEngineError):
    def __init__(self, code: str, delay: float | None = None):
        super().__init__(code)
        self.delay = delay


class DeferredContentFailure(CourseEngineError):
    def __init__(self, work: Work, code: str, diagnostic: PlaybackDiagnostic | None):
        super().__init__(code, "scene-content", diagnostic)
        self.work = work


def failure_code(error: Exception, policy: str | None) -> str:
    if isinstance(error, (CourseEngineError, DraftError)):
        return error.code
    if isinstance(error, GrantUnavailable) and policy == "step":
        return error.code
    if isinstance(error, DispatchUnavailable):
        return "DISPATCH_UNAVAILABLE"
    if isinstance(error, TimeoutError):
        return "GENERATION_TIMEOUT"
    if isinstance(error, StepConflict):
        return "CHECKPOINT_INVALID"
    if isinstance(error, (SnapshotError, ProviderError, ConnectionError)):
        return "ARTIFACT_REJECTED"
    return "GENERATION_FAILED"


def terminal_failure(error: ProviderError) -> Refusal | None:
    if error.code == ProviderErrorCode.RATE_LIMITED:
        if error.rejection in (RejectionEvidence.RATE_LIMIT, RejectionEvidence.BALANCE):
            return Refusal(error.rejection.value, error.retry_after_seconds)
        return Refusal("PROVIDER_429_UNCLASSIFIED")
    if error.code == ProviderErrorCode.AUTHENTICATION_FAILED:
        return Refusal("PROVIDER_AUTH_FAILED")
    if error.code == ProviderErrorCode.CAPABILITY_UNAVAILABLE:
        return Refusal("PROVIDER_CAPABILITY_UNAVAILABLE")
    if error.code == ProviderErrorCode.TEMPORARILY_UNAVAILABLE and (
        error.rejection == RejectionEvidence.TRANSIENT
    ):
        return Refusal(error.rejection.value, error.retry_after_seconds)
    if error.code == ProviderErrorCode.INVALID_OUTPUT:
        if error.output_failure_reason == OutputFailureReason.EMPTY_TEXT:
            return Refusal("ENGINE_REJECTED_OUTPUT")
        if error.output_failure_reason == OutputFailureReason.OUTPUT_TOKEN_LIMIT:
            return Refusal("OUTPUT_TRUNCATED")
        if error.output_failure_reason == OutputFailureReason.RESPONSE_INCOMPLETE:
            return Refusal("OUTPUT_INCOMPLETE")
        if error.output_failure_reason is not None:
            return Refusal("PROVIDER_INVALID_OUTPUT")
    return None


async def audit(
    db: AsyncSession,
    row: Job,
    lease: StepLease,
    attempt: UUID,
    outcome: str,
    reason: str | None = None,
    **counts: int | None,
) -> None:
    meta = await one(
        db,
        """
        SELECT s.kind,s.scene_order,s.revision,t.epoch,t.attempt_no,t.id::text AS attempt_id
        FROM om_run_attempts t JOIN om_run_steps s ON s.id=t.step_id WHERE t.id=:attempt
    """,
        attempt=attempt,
    )
    if meta is not None:
        jobs.log_usage(db, row, lease.branch, outcome, reason, step={**meta, **counts})


class PendingAdmission(Exception):
    """A settled classroom step can still change the handout call allowance."""


class PrefetchYield(Exception):
    """The optional content turn lost priority before its dispatch."""


RENEW_SECONDS = 10
_deadline: ContextVar[float] = ContextVar("course_step_deadline")


def remaining_seconds() -> float:
    left = _deadline.get() - asyncio.get_running_loop().time()
    if left <= 0:
        raise TimeoutError
    return left


@asynccontextmanager
async def step_deadline(kind: str) -> AsyncIterator[None]:
    end = asyncio.get_running_loop().time() + Timeouts[kind]
    token = _deadline.set(end)
    try:
        async with asyncio.timeout_at(end):
            yield
    finally:
        _deadline.reset(token)


class LimitedStepWorker:
    def __init__(
        self,
        sessions: Sessions,
        authorization: IsolatedAuthorization | DispatchScope,
        fixed_reply: FixedReply,
        *,
        managed: bool = False,
        check_provider: Callable[[], None] | None = None,
    ) -> None:
        self.sessions = sessions
        self.authorization = authorization
        self.scope = authorization.scope
        self.fixed_reply = fixed_reply
        self.managed = managed
        self.check_provider = check_provider
        self._stopped = False
        self._active: set[asyncio.Task[None]] = set()
        self._lookahead: tuple[dict[str, Any], Work] | None = None
        self._ahead_task: asyncio.Task[str | None] | None = None

    async def shutdown(self) -> None:
        self._stopped = True
        tasks = tuple(self._active)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _renew(self, lease: StepLease) -> None:
        async with self.sessions.begin() as db:
            row = await _locked_job(db, self.scope)
            await lock_lease(db, lease)
            updated = await one(
                db,
                """
                UPDATE om_run_branches SET lease_until=clock_timestamp()+interval '45 seconds'
                WHERE owner_id=:owner AND job_id=:job AND branch=:branch AND epoch=:epoch
                  AND holder=:holder AND state='running' AND lease_until>clock_timestamp()
                RETURNING lease_until
            """,
                **self.scope.params(),
                branch=lease.branch,
                epoch=lease.epoch,
                holder=lease.holder,
            )
            if updated is None:
                raise StepConflict("lease lost")
            until = updated["lease_until"]
            await query(
                db,
                """
                UPDATE om_run_slots sl SET lease_until=:until FROM om_run_attempts t
                JOIN om_run_steps s ON s.id=t.step_id
                WHERE sl.attempt_id=t.id AND t.owner_id=:owner AND t.job_id=:job
                  AND (s.kind='handout')=:handout AND t.epoch=:epoch
                  AND t.state IN ('reserved','dispatching')
            """,
                **self.scope.params(),
                handout=lease.branch == "handout",
                epoch=lease.epoch,
                until=until,
            )
            if lease.branch == "classroom":
                row.deadline_at = until
            else:
                handouts.save(row, {**row.progress["handout"], "deadline": until.timestamp()})

    async def _guard(self, lease: StepLease) -> None:
        task = asyncio.create_task(self._drive(lease))
        try:
            while not task.done():
                done, _ = await asyncio.wait({task}, timeout=RENEW_SECONDS)
                if not done:
                    await self._renew(lease)
            await task
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def run(self, branch: str = "classroom") -> bool:
        async with self.sessions.begin() as db:
            lease = await self.claim(db, branch)
        return await self.run_claimed(lease)

    async def claim(self, db: AsyncSession, branch: str) -> StepLease | None:
        if (
            self._stopped
            or branch not in {"classroom", "handout"}
            or not course_generation_enabled()
        ):
            return None
        if self.managed:
            if await read_dispatch_scope(db, self.scope) != self.authorization:
                raise DispatchUnavailable("persisted dispatch authorization required")
        else:
            name = await db.scalar(select(func.current_database()))
            if not name or not name.startswith("edumind_catalog_p15_t020_"):
                raise DispatchUnavailable("isolated test database required")
        job = await _locked_job(db, self.scope)
        version = job.scheduler_version if branch == "classroom" else job.handout_scheduler_version
        policy = job.class_policy if branch == "classroom" else job.handout_policy
        if version != 2 or policy not in {"limited", "step"}:
            return None
        if branch == "handout" and policy == "limited" and job.class_policy == "step":
            return None
        return await self._claim(db, job, branch)

    async def run_claimed(self, lease: StepLease | None) -> bool:
        if lease is None:
            return False
        current = asyncio.current_task()
        assert current is not None
        self._active.add(current)
        try:
            if self._stopped:
                raise asyncio.CancelledError
            await self._guard(lease)
        except (CapacityBusy, PendingAdmission):
            # Reservation rolled back before begin_attempt. Yield to the next queue poll.
            await self._yield_turn(lease)
        except asyncio.CancelledError:
            await self._pause(lease, CourseEngineError("INTERRUPTED"))
            raise
        except (
            CourseEngineError,
            DispatchUnavailable,
            PlaybackCheckError,
            SnapshotError,
            StepConflict,
            TimeoutError,
            DraftError,
            ProviderError,
            ConnectionError,
        ) as error:
            await self._pause(lease, error)
        except Exception as error:
            logger.error("Isolated classroom step failed (%s)", type(error).__name__)
            await self._pause(lease, CourseEngineError("GENERATION_FAILED"))
        finally:
            self._active.discard(current)
        return True

    async def _yield_turn(self, lease: StepLease) -> None:
        async with self.sessions.begin() as db:
            row = await _locked_job(db, self.scope)
            await lock_lease(db, lease)
            await self._requeue(db, lease, row)

    async def _requeue(self, db: AsyncSession, lease: StepLease, row: Job) -> None:
        await self._branch_status(db, lease, "queued")
        if lease.branch == "classroom":
            row.state, row.deadline_at = "queued", None
            row.class_rev += 1
        else:
            handout = {**row.progress["handout"], "status": "queued"}
            handout.pop("deadline", None)
            handouts.save(row, handout)
            row.handout_rev += 1

    async def _drive(self, lease: StepLease) -> None:
        while True:
            async with self.sessions.begin() as db:
                job = await _locked_job(db, self.scope)
                await lock_lease(db, lease)
                delay = await remaining_wait(db, lease)
            policy = job.class_policy if lease.branch == "classroom" else job.handout_policy
            if policy == "step":
                # Guard each fresh claim and each retry cycle, including local-only work.
                async with self.sessions() as db:
                    grant = await one(
                        db,
                        """
                        SELECT *, expires_at > clock_timestamp() AS current
                        FROM om_run_grants WHERE id=:grant
                    """,
                        grant=self.authorization.grant,
                    )
                    check_grant(grant)
            if delay:
                if self.managed:
                    await self._yield_turn(lease)
                    return
                await asyncio.sleep(min(delay, RENEW_SECONDS))
                continue
            try:
                if lease.branch == "handout":
                    async with step_deadline("handout"):
                        await self._handout(lease, job)
                else:
                    await self._classroom(lease, job)
                return
            except (CourseEngineError, PlaybackCheckError, DraftError) as error:
                if not await self._pause(lease, error):
                    return

    async def _claim(self, db: AsyncSession, job: Job, branch: str) -> StepLease | None:
        if (
            branch == "handout"
            and job.handout_policy == "step"
            and job.state in ("queued", "running")
            and job.prefix_count == 0
        ):
            # A queued handout gets its turn after the first classroom content
            # request has been authorized, or after the classroom pauses.
            first = await one(
                db,
                """
                SELECT 1 FROM om_run_steps s JOIN om_run_attempts a ON a.step_id=s.id
                JOIN om_run_settlements r ON r.attempt_id=a.settlement_ref
                WHERE s.owner_id=:owner AND s.job_id=:job AND s.kind='content'
                  AND s.scene_order=1 AND r.dispatched_at IS NOT NULL LIMIT 1
            """,
                **self.scope.params(),
            )
            if first is None:
                return None
        holder = uuid4()
        row = await one(
            db,
            """
            UPDATE om_run_branches SET state='running', holder=:holder, epoch=epoch+1,
              lease_until=clock_timestamp()+interval '45 seconds', last_turn_at=clock_timestamp()
            WHERE owner_id=:owner AND job_id=:job AND branch=:branch AND state='queued'
              AND grant_id=:grant
            RETURNING epoch, lease_until
        """,
            **self.scope.params(),
            branch=branch,
            holder=holder,
            grant=self.authorization.grant,
        )
        if row is None:
            return None
        if branch == "classroom":
            job.state, job.failure_code, job.deadline_at = "running", None, row["lease_until"]
            job.class_rev += 1
        else:
            handouts.save(
                job,
                {
                    **job.progress["handout"],
                    "status": "running",
                    "error": None,
                    "deadline": row["lease_until"].timestamp(),
                },
            )
            job.handout_rev += 1
        return StepLease(self.scope, branch, row["epoch"], holder)

    async def _classroom(self, lease: StepLease, job: Job) -> None:
        mode = bool(job.progress.get("task_engine_mode"))
        auto_skill = job.progress.get("auto_procedural_skill") is True
        self._check_permission(jobs.requires_procedural_skill(job.progress))
        base = {"goal": job.goal, "taskEngineMode": mode}
        plan = job.progress.get("plan")
        if plan is None:
            inputs = {**base, "autoProceduralSkill": True} if auto_skill else base
            outline = Work("outline", 0, None, inputs)
            async with step_deadline("outline"):
                artifact = await self._step(lease, job, outline)
                plan = validate_engine_plan(artifact)
                await self._accept_outline(lease, job, outline, artifact, plan)
        if plan["issues"]:
            raise CourseEngineError("UNSUPPORTED_SCENE_TYPE", "outline")
        if self.managed and job.progress.get("plan") is None:
            await self._yield_turn(lease)
            return
        plan_wire = self._wire_plan(plan)
        remaining = plan["outlines"][job.prefix_count :]
        frozen = {
            **base,
            "taskEngineMode": mode or (auto_skill and bool(plan.get("skill_profile"))),
            "plan": plan_wire,
        }
        if self.managed and remaining:
            if (
                job.class_policy == "step"
                and job.prefix_count > 0
                and len(remaining) > 1
                and course_content_prefetch_enabled()
                and not job.progress.get("repair_code")
                and not job.progress.get("manual_attempt")
            ):
                following = remaining[1]
                self._lookahead = (
                    following, Work("content", following["order"], following["id"], frozen)
                )
            try:
                await self._scene(lease, job, remaining[0], frozen)
            except asyncio.CancelledError:
                if self._ahead_task is not None:
                    self._ahead_task.cancel()
                raise
            finally:
                try:
                    if self._ahead_task is not None:
                        refusal = await self._ahead_task
                        if refusal is not None:
                            raise CourseEngineError(refusal)
                finally:
                    self._lookahead = self._ahead_task = None
            await self._yield_turn(lease)
            return
        for item in remaining:
            await self._scene(lease, job, item, frozen)
        async with step_deadline("publish"):
            await self._publish(lease)

    @staticmethod
    def _check_permission(skill: bool) -> None:
        if not course_generation_enabled():
            raise CourseEngineError("GENERATION_DISABLED")
        if skill and not procedural_skill_enabled():
            raise CourseEngineError("SKILL_DISABLED")

    @staticmethod
    def _wire_plan(plan: dict[str, Any]) -> dict[str, Any]:
        result = {
            "courseTitle": plan["title"],
            "languageDirective": plan["language_directive"],
            "generationOutlines": plan["generation_outlines"],
            "issues": plan["issues"],
        }
        for kind in ("diagram", "code", "game", "three", "skill"):
            if f"{kind}_profile" in plan:
                result[f"{kind}Profile"] = plan[f"{kind}_profile"]
        return result

    async def _accept_outline(
        self, lease: StepLease, job: Job, work: Work, artifact: dict[str, Any], plan: dict[str, Any]
    ) -> None:
        async def commit(db: AsyncSession, row: Job, _: dict[str, Any]) -> None:
            row.progress = {
                **row.progress,
                "plan": plan,
                "scene_order": None if plan["issues"] else 1,
                "remaining_step_calls": len(plan["outlines"]) * 2,
            }
            if not plan["issues"]:
                if row.handout_policy == "step" or row.class_policy == "limited":
                    row.progress = {**row.progress, "handout": {"status": "queued"}}
                    row.handout_rev += 1
                    await query(
                        db,
                        """
                        UPDATE om_run_branches SET state='queued'
                        WHERE owner_id=:owner AND job_id=:job AND branch='handout'
                        """,
                        **self.scope.params(),
                    )
                row.plan_revision = 1
                row.stage = "scene-content"

        if plan["issues"]:
            await self._save_rejected(lease, job, work, artifact, commit)
            raise CourseEngineError("UNSUPPORTED_SCENE_TYPE", "outline")
        await self._commit(lease, job, work, artifact, commit)
        if job.class_policy == "limited" and job.progress.get("task_engine_mode"):
            async with self.sessions() as db:
                row = await _locked_job(db, self.scope)
                budget = jobs.shared_budget(row)
                if budget is None or budget["remaining_calls"] < budget["classroom_minimum_calls"]:
                    raise CourseEngineError("MODEL_BUDGET_EXHAUSTED", "scene-content")

    async def _scene(
        self,
        lease: StepLease,
        job: Job,
        item: dict[str, Any],
        frozen: dict[str, Any],
    ) -> None:
        order, outline = item["order"], item["id"]
        key = Work("content", order, outline, frozen)
        failed = job.progress.get("prefetch_failure")
        if isinstance(failed, dict) and failed.get("order") == order:
            raise DeferredContentFailure(
                key, failed["code"], safe_diagnostic(failed.get("diagnostic"))
            )
        raw, prepared = await self._content(lease, job, item, key)
        if self.managed and prepared:
            return
        assembly = self._content_inputs(job, key, raw)
        prior = await self._previous_speeches(lease, order)
        key = Work("actions", order, outline, {**frozen, "content": raw, "previousSpeeches": prior})
        async with step_deadline("actions"):
            actions = await self._step(lease, job, key)
            work = Work("assemble", order, outline, {**assembly, **actions})
            if not await self._accepted(key):
                probe = await run_engine_step(
                    self._binding(lease, job, work, uuid4()), work.inputs, None
                )
                self._admit(job, item, probe)
                await self._commit(lease, job, key, actions)
        async with step_deadline("assemble"):
            candidate = await self._step(lease, job, work)
            scene, source = self._admit(job, item, candidate)

            async def append(db: AsyncSession, row: Job, _: dict[str, Any]) -> None:
                progress = row.progress
                if row.prefix_count != order - 1 or progress["scene_order"] != order:
                    raise StepConflict("noncontiguous scene commit")
                prefix = [*progress.get("scenes", []), scene]
                sources = dict(progress.get("code_lab_sources", {}))
                if source is not None:
                    sources[scene["id"]] = source
                artifact = generated_classroom_prefix(job.course_id, progress["plan"], prefix)
                check_generated_course_size(artifact, sources)
                following = order + 1 if order < len(progress["plan"]["outlines"]) else None
                row.prefix_count = order
                row.progress = {
                    **progress,
                    "scenes": prefix,
                    "code_lab_sources": sources,
                    "scenes_completed": order,
                    "repair_code": None,
                    "repair_diagnostic": None,
                    "scene_order": following,
                }
                row.stage = "scene-content" if following else "assembly"

            await self._commit(lease, job, work, candidate, append)

    async def _previous_speeches(self, lease: StepLease, order: int) -> list[str]:
        async with self.sessions.begin() as db:
            row = await _locked_job(db, self.scope)
            await lock_lease(db, lease)
            if (
                row.prefix_count != order - 1
                or len(row.progress.get("scenes", [])) != row.prefix_count
                or row.progress.get("scene_order") != order
            ):
                raise StepConflict("actions must follow the committed prefix")
            if order == 1:
                return []
            [previous] = await self._verified_writes(db, row, order - 1, order - 1)
            speeches = [
                action["text"] for action in previous["actions"] if action["type"] == "speech"
            ]
            if not speeches or not all(text.strip() for text in speeches):
                raise StepConflict("committed predecessor lacks narration")
            return speeches

    async def _verified_writes(
        self, db: AsyncSession, row: Job, first: int, last: int
    ) -> list[dict[str, Any]]:
        records = (
            await query(
                db,
                """
                SELECT s.scene_order,s.outline_id,a.role,a.digest,a.body
                FROM om_run_steps s JOIN om_run_artifacts a ON a.id=s.accepted_artifact
                WHERE s.owner_id=:owner AND s.job_id=:job AND s.plan_revision=:plan
                  AND s.kind='assemble' AND s.state='accepted'
                  AND s.scene_order BETWEEN :first AND :last
                ORDER BY s.scene_order
                """,
                **self.scope.params(),
                plan=row.plan_revision,
                first=first,
                last=last,
            )
        ).mappings().all()
        if [record["scene_order"] for record in records] != list(range(first, last + 1)):
            raise StepConflict("committed scene checkpoint missing")
        scenes: list[dict[str, Any]] = []
        for record in records:
            index = record["scene_order"] - 1
            outline = row.progress["plan"]["outlines"][index]
            body = record["body"]
            if (
                record["outline_id"] != outline["id"]
                or not isinstance(body, dict)
                or document_digest(body) != record["digest"]
            ):
                raise StepConflict("committed scene checkpoint mismatch")
            if record["role"] == "historical":
                scene, source = body["scene"], body["source"]
            else:
                scene, source = self._admit(row, outline, body)
            if (
                scene != row.progress["scenes"][index]
                or source != row.progress.get("code_lab_sources", {}).get(scene["id"])
            ):
                raise StepConflict("committed scene does not match its public copy")
            scenes.append(scene)
        return scenes

    @staticmethod
    def _content_inputs(job: Job, work: Work, raw: dict[str, Any]) -> dict[str, Any]:
        return {**work.inputs, "content": raw, "timestamp": int(job.created_at.timestamp() * 1000)}

    async def _content(
        self, lease: StepLease, job: Job, item: dict[str, Any], work: Work
    ) -> tuple[dict[str, Any], bool]:
        async with step_deadline("content"):
            raw = await self._step(lease, job, work)
            if await self._accepted(work):
                return raw, False
            provisional = Work(
                "assemble",
                work.order,
                work.outline,
                {
                    **self._content_inputs(job, work, raw),
                    "actions": [{"id": "check", "type": "speech", "text": "课件校验"}],
                },
            )
            probe = await run_engine_step(
                self._binding(lease, job, provisional, uuid4()), provisional.inputs, None
            )
            self._admit(job, item, probe)
            await self._commit(lease, job, work, raw)
            return raw, True

    async def _prefetch(
        self, lease: StepLease, job: Job, item: dict[str, Any], work: Work
    ) -> str | None:
        failed = job.progress.get("prefetch_failure") or {}
        if failed.get("order") == work.order or await self._accepted(work):
            return None
        try:
            await self._content(lease, job, item, work)
        except CapacityBusy:
            return None
        except Exception as error:
            return await self._finish_prefetch_error(lease, work, error)
        return None

    async def _finish_prefetch_error(
        self, lease: StepLease, work: Work, error: Exception
    ) -> str | None:
        async with self.sessions.begin() as db:
            row = await _locked_job(db, self.scope)
            await lock_lease(db, lease)
            attempt = await one(
                db,
                """
                SELECT a.id, a.state, s.id AS step FROM om_run_attempts a
                JOIN om_run_steps s ON s.id=a.step_id
                WHERE a.owner_id=:owner AND a.job_id=:job AND a.epoch=:epoch
                  AND s.kind='content' AND s.scene_order=:scene AND s.plan_revision=:plan
                  AND a.state IN ('reserved','dispatching','returned')
                """,
                **self.scope.params(),
                epoch=lease.epoch,
                scene=work.order,
                plan=row.plan_revision,
            )
            if attempt is None:
                # No attempt exists if another course, safety gate or slot won the turn.
                return None
            state = attempt["state"]
            diagnostic = (
                error.diagnostic
                if isinstance(error, (CourseEngineError, PlaybackCheckError))
                else None
            )
            delay = error.delay if isinstance(error, Refusal) and error.delay is not None else 0
            if not math.isfinite(delay) or not 0 <= delay <= 1e10:
                delay = 1e10
            if state == "reserved":
                # _ask has already reconciled the known unsent reservation.
                code, attempt_state, step_state = "PREFETCH_YIELDED", "unsent", "ready"
            elif state == "dispatching":
                code, attempt_state, step_state = "UNKNOWN_RESULT", "unknown", "unknown"
                await query(
                    db,
                    """
                    UPDATE om_run_settlements SET dispatch_state='unknown'
                    WHERE attempt_id=:id AND dispatch_state='dispatching'
                    """,
                    id=attempt["id"],
                )
            else:
                code = failure_code(error, row.class_policy)
                attempt_state, step_state = "failed", "paused"
                row.progress = {
                    **row.progress,
                    "prefetch_failure": {
                        "order": work.order,
                        "attempt": str(attempt["id"]),
                        "delay": delay,
                        "code": code,
                        "diagnostic": (
                            diagnostic.model_dump(exclude_none=True) if diagnostic else None
                        ),
                    },
                }
            await query(
                db,
                """
                UPDATE om_run_steps SET state=:state,
                  next_at=CASE WHEN CAST(:delay AS double precision)>0 THEN
                    clock_timestamp()+make_interval(secs=>:delay) ELSE NULL END
                WHERE id=:id
                """,
                id=attempt["step"],
                state=step_state,
                delay=float(delay),
            )
            await query(
                db,
                """
                UPDATE om_run_attempts SET state=:state, result_code=:code,
                  finished_at=clock_timestamp() WHERE id=:id
                """,
                id=attempt["id"],
                state=attempt_state,
                code=code,
            )
            await record_failure(
                db, row, lease.branch, "prefetch_failed", code,
                attempt=attempt["id"], diagnostic=diagnostic,
            )
            return code if code in PREFETCH_BRANCH_REFUSALS else None

    @staticmethod
    def _admit(
        job: Job, outline: dict[str, Any], candidate: dict[str, Any]
    ) -> tuple[dict[str, Any], Any]:
        scene = admit_generated_scene(job.course_id, candidate["scene"])
        source = candidate.get("codeSource")
        check_code_source(scene, source)
        bind_generated_scene(outline, scene)
        return scene, source

    async def _local_write(
        self,
        lease: StepLease,
        work: Work,
        artifact: dict[str, Any],
        write: Callable[[], Awaitable[None]],
        candidate: UUID | None = None,
    ) -> None:
        """Never re-enter model generation. Only PostgreSQL confirmed aborts can replay."""
        expected = document_digest(artifact)
        for retry in range(3):
            try:
                await write()
                return
            except DBAPIError as exc:
                # A lost COMMIT acknowledgement may mask a durable write.
                async with self.sessions.begin() as db:
                    row = await _locked_job(db, self.scope)
                    step = await self._lookup(db, work)
                    receipt = None
                    if step is not None:
                        if candidate is None:
                            receipt = await read_accepted(db, self.scope, step["id"])
                        else:
                            receipt = await one(
                                db,
                                """
                                SELECT digest FROM om_run_artifacts
                                WHERE step_id=:step AND attempt_id=:attempt
                            """,
                                step=step["id"],
                                attempt=candidate,
                            )
                    if receipt is not None:
                        if receipt["digest"] != expected:
                            raise StepConflict("local receipt mismatch") from exc
                        return
                    await lock_lease(db, lease)
                    state = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
                    if state not in {"40001", "40P01"} or retry == 2:
                        raise CourseEngineError("GENERATION_FAILED") from exc
                    jobs.log_usage(db, row, lease.branch, "local_retry", state)

    async def _publish(self, lease: StepLease) -> None:
        async with self.sessions.begin() as db:
            row = await _locked_job(db, self.scope)
            await lock_lease(db, lease)
            p = row.progress
            if row.prefix_count != len(p["plan"]["outlines"]) or row.prefix_count <= 0:
                raise StepConflict("incomplete publication")
            artifact = generated_classroom_prefix(row.course_id, p["plan"], p["scenes"])
            check_generated_course_size(artifact, p.get("code_lab_sources", {}))
            course_digest = document_digest(artifact)
            work = Work("publish", 0, None, {"courseDigest": course_digest})
        attempt = uuid4()
        await self._local_write(
            lease,
            work,
            {"digest": course_digest},
            lambda: self._publish_once(lease, work, attempt, artifact),
        )

    async def _publish_once(
        self, lease: StepLease, work: Work, attempt: UUID, artifact: dict[str, Any]
    ) -> None:
        async with self.sessions.begin() as db:
            row = await _locked_job(db, self.scope)
            await lock_lease(db, lease)
            p = row.progress
            course_digest = work.inputs["courseDigest"]
            if (
                document_digest(generated_classroom_prefix(row.course_id, p["plan"], p["scenes"]))
                != course_digest
            ):
                raise StepConflict("publication changed")
            await self._verified_writes(db, row, 1, row.prefix_count)
            step = await self._ensure_step(db, lease, work)
            dependencies = document_digest(work.inputs)
            await begin_attempt(
                db,
                lease,
                step,
                dependencies,
                attempt=attempt,
                input_digest=dependencies,
                seconds=remaining_seconds(),
            )
            await save_generated_classroom(
                db,
                row.user_id,
                row.course_id,
                row.goal,
                {
                    "type": "result",
                    "courseTitle": artifact["title"],
                    "languageDirective": artifact["language_directive"],
                    "outlines": artifact["outlines"],
                    "scenes": artifact["scenes"],
                },
                admitted_tables=True,
            )
            receipt = await save_candidate(
                db, lease, step, dependencies, attempt, {"digest": course_digest}
            )
            await accept_candidate(db, lease, step, dependencies, attempt, receipt)
            row.state, row.published_course_id, row.deadline_at = "succeeded", row.course_id, None
            row.class_rev += 1
            row.progress = {key: value for key, value in p.items() if key != "scenes"}
            await self._branch_status(db, lease, "succeeded")
            jobs.log_usage(db, row, "classroom", "succeeded")

    async def _handout(self, lease: StepLease, job: Job) -> None:
        prompt = await handouts.render(job)
        work = Work(
            "handout",
            0,
            None,
            {"inputDigest": prompt["input"], "templateDigest": prompt["template"]},
        )
        draft = await self._step(lease, job, work, handout_prompt=prompt)

        async def commit(db: AsyncSession, row: Job, _: dict[str, Any]) -> None:
            handouts.save(
                row,
                {
                    **row.progress["handout"],
                    "status": "ready",
                    "draft": draft,
                    "error": None,
                    "local_candidate_step": None,
                },
            )
            await self._branch_status(db, lease, "succeeded")

        await self._commit(lease, job, work, draft, commit)

    @staticmethod
    def _binding(
        lease: StepLease, job: Job, work: Work, attempt: UUID, revision: int = 1
    ) -> EngineStep:
        return EngineStep(
            job.id,
            job.course_id,
            lease.epoch,
            max(1, job.plan_revision),
            work.order,
            work.outline,
            work.kind,
            revision,
            attempt,
        )

    @staticmethod
    async def _ensure_step(db: AsyncSession, lease: StepLease, work: Work) -> UUID:
        row, _ = await lock_lease(db, lease)
        plan = max(1, row["plan_revision"])
        dependencies = document_digest(work.inputs)
        if work.kind == "content":
            active = await one(
                db,
                """
                SELECT id, outline_id, dependency_digest, state FROM om_run_steps
                WHERE owner_id=:owner AND job_id=:job AND plan_revision=:plan
                  AND kind='content' AND scene_order=:order AND state<>'invalidated'
                """,
                **lease.scope.params(),
                plan=plan,
                order=work.order,
            )
            if active is not None and active["dependency_digest"] != dependencies:
                if (
                    active["outline_id"] != work.outline
                    or row["prefix_count"] >= work.order
                    or active["state"] in {"running", "unknown"}
                ):
                    raise StepConflict("content input changed while fenced")
                await invalidate_content_dependents(db, lease.scope, plan, work.order)
                await query(
                    db, "UPDATE om_run_steps SET state='invalidated' WHERE id=:id", id=active["id"]
                )
        newest = await one(
            db,
            """
            SELECT max(revision) AS version,
                   max(revision) FILTER (WHERE state <> 'invalidated') AS active
            FROM om_run_steps
            WHERE owner_id=:owner AND job_id=:job AND plan_revision=:plan
              AND kind=:kind AND scene_order=:order
        """,
            **lease.scope.params(),
            plan=plan,
            kind=work.kind,
            order=work.order,
        )
        assert newest is not None
        return await add_step(
            db,
            lease,
            StepKey(
                plan,
                work.kind,
                work.order,
                newest["active"] or (newest["version"] or 0) + 1,
                work.outline,
                dependencies,
            ),
        )

    async def _lookup(self, db: AsyncSession, work: Work) -> RowMapping | None:
        return await one(
            db,
            """
            SELECT s.id, s.state, s.dependency_digest FROM om_run_steps s
            JOIN om_course_jobs j ON j.user_id=s.owner_id AND j.id=s.job_id
            WHERE s.owner_id=:owner AND s.job_id=:job AND s.kind=:kind AND s.scene_order=:order
              AND s.plan_revision=greatest(j.plan_revision,1)
              AND s.dependency_digest=:digest AND s.state <> 'invalidated'
        """,
            **self.scope.params(),
            kind=work.kind,
            order=work.order,
            digest=document_digest(work.inputs),
        )

    async def _accepted(self, work: Work) -> bool:
        async with self.sessions() as db:
            row = await self._lookup(db, work)
            return row is not None and row["state"] == "accepted"

    async def _prepare(self, lease: StepLease, work: Work) -> UUID:
        self._check_permission(
            bool(work.inputs.get("taskEngineMode") or work.inputs.get("autoProceduralSkill"))
        )
        async with self.sessions.begin() as db:
            row = await _locked_job(db, self.scope)
            await lock_lease(db, lease)
            step = await self._ensure_step(db, lease, work)
            if (
                lease.branch == "classroom"
                and work.anchor is None
                and row.stage != STAGES[work.kind]
                and (await read_accepted(db, lease.scope, step)) is None
            ):
                row.stage = STAGES[work.kind]
                row.class_rev += 1
            return step

    async def _step(
        self,
        lease: StepLease,
        job: Job,
        work: Work,
        *,
        handout_prompt: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        step = await self._prepare(lease, work)
        dependencies = document_digest(work.inputs)
        attempt = uuid4()
        async with self.sessions.begin() as db:
            await lock_lease(db, lease)
            accepted = await read_accepted(db, self.scope, step)
            if accepted is not None:
                if document_digest(accepted["body"]) != accepted["digest"]:
                    raise StepConflict("accepted checkpoint digest mismatch")
                return dict(accepted["body"])
            checkpoint = await one(
                db,
                """
                SELECT a.body, a.digest, t.epoch FROM om_run_artifacts a
                JOIN om_run_attempts t ON a.attempt_id=t.id
                WHERE a.owner_id=:owner AND a.job_id=:job AND a.step_id=:step
                  AND a.role='candidate' AND a.body IS NOT NULL
                  AND a.dependency_digest=:digest
                  AND t.attempt_no=(SELECT max(attempt_no) FROM om_run_attempts WHERE step_id=:step)
                  AND ((t.epoch=:epoch AND t.state IN ('returned','local'))
                     OR (t.epoch<:epoch AND t.state='failed'
                       AND t.result_code IN ('GENERATION_FAILED','GENERATION_TIMEOUT',
                                             'INTERRUPTED',:replay)))
                ORDER BY t.attempt_no DESC LIMIT 1
            """,
                **self.scope.params(),
                step=step,
                epoch=lease.epoch,
                digest=dependencies,
                replay=TAKEOVER_REPLAY,
            )
            if checkpoint is not None:
                body = dict(checkpoint["body"])
                if document_digest(body) != checkpoint["digest"]:
                    raise StepConflict("checkpoint digest mismatch")
                if checkpoint["epoch"] < lease.epoch:
                    await begin_attempt(
                        db,
                        lease,
                        step,
                        dependencies,
                        attempt=attempt,
                        input_digest=dependencies,
                        seconds=30,
                    )
                    await save_candidate(db, lease, step, dependencies, attempt, body)
                return body
            if job.progress.get("local_candidate_step") == str(step) or (
                lease.branch == "handout" and job.progress["handout"].get("local_candidate_step")
            ):
                raise StepConflict("expected local candidate unavailable")
            if await one(
                db,
                """
                SELECT 1 FROM om_run_attempts a WHERE a.step_id=:step
                  AND a.attempt_no=(SELECT max(attempt_no) FROM om_run_attempts
                                    WHERE step_id=:step)
                  AND a.state='failed' AND a.result_code=:replay
                """,
                step=step,
                replay=TAKEOVER_REPLAY,
            ):
                raise CourseEngineError("RESULT_MISSING")
            version = await one(db, "SELECT revision FROM om_run_steps WHERE id=:step", step=step)
            assert version is not None
        if handout_prompt is not None:
            response = await self._ask(
                lease, job, work, step, attempt, handout_prompt["system"], handout_prompt["user"]
            )
            draft = await asyncio.to_thread(
                handouts.validate_draft, response, job.progress["plan"]["outlines"]
            )
            return await self._record_candidate(lease, work, step, attempt, draft)
        model_step = work.kind != "assemble"

        async def ask(stage: str, order: int | None, system: str, user: str) -> str:
            return await self._ask(lease, job, work, step, attempt, system, user)

        if not model_step:
            async with self.sessions.begin() as db:
                await begin_attempt(
                    db,
                    lease,
                    step,
                    dependencies,
                    attempt=attempt,
                    input_digest=dependencies,
                    seconds=remaining_seconds(),
                )
        async with asyncio.timeout(Timeouts[work.kind]):
            artifact = await run_engine_step(
                self._binding(lease, job, work, attempt, version["revision"]),
                work.inputs,
                ask if model_step else None,
            )
        return await self._record_candidate(lease, work, step, attempt, artifact)

    async def _record_candidate(
        self,
        lease: StepLease,
        work: Work,
        step: UUID,
        attempt: UUID,
        artifact: dict[str, Any],
    ) -> dict[str, Any]:
        async def write() -> None:
            async with self.sessions.begin() as db:
                await save_candidate(
                    db,
                    lease,
                    step,
                    document_digest(work.inputs),
                    attempt,
                    artifact,
                    rejected=work.kind == "outline" and bool(artifact.get("issues")),
                )

        await self._local_write(lease, work, artifact, write, candidate=attempt)
        return artifact

    async def _ask(
        self,
        lease: StepLease,
        job: Job,
        work: Work,
        step: UUID,
        attempt: UUID,
        system: str,
        user: str,
    ) -> str:
        self._check_permission(jobs.requires_procedural_skill(job.progress))
        if self.check_provider is not None:
            try:
                self.check_provider()
            except ProviderError as exc:
                raise CourseEngineError(f"PROVIDER_{exc.code.value}") from None
        dependencies = document_digest(work.inputs)
        async with self.sessions() as db:
            current = await db.get(Job, self.scope.job)
            if current is None or current.user_id != self.scope.owner:
                raise StepConflict("job unavailable")
            progress = current.progress
            if await one(
                db,
                """
                SELECT 1 FROM om_run_branches WHERE owner_id=:owner AND job_id=:job
                  AND state='unknown' LIMIT 1
            """,
                **self.scope.params(),
            ):
                raise DispatchUnavailable("unresolved request")
        if lease.branch == "classroom":
            diagnostic = safe_diagnostic(progress.get("repair_diagnostic"))
            repair_code = progress.get("repair_code")
            if diagnostic and work.kind in {"content", "actions"}:
                user += repair_instruction(diagnostic, STAGES[work.kind])
            if work.kind == "content" and repair_code in SIMULATION_REPAIR_GUIDANCE:
                user += "\n\n" + SIMULATION_REPAIR_GUIDANCE[repair_code]
        size = len(system.encode()) + len(user.encode())
        reservation = Reservation(
            attempt,
            self.authorization.grant,
            self.authorization.pools,
            size,
            size + P0_DEFAULT_MAX_OUTPUT_TOKENS,
        )
        try:
            async with self.sessions.begin() as db:
                await reserve_dispatch(db, reservation)
                if work.anchor is not None:
                    await self._check_prefetch(db, lease, work)
                if lease.branch == "handout" and current.handout_policy == "limited":
                    # Hold capacity before locking the job. A classroom return releases
                    # its slot before admission decrements remaining_step_calls.
                    row = await _locked_job(db, self.scope)
                    budget = jobs.shared_budget(row)
                    if (
                        row.state == "running"
                        and budget is not None
                        and budget["remaining_calls"] == budget["classroom_minimum_calls"]
                        and await one(
                            db,
                            """
                            SELECT 1 FROM om_run_steps s
                            JOIN om_run_branches b USING (owner_id, job_id)
                            WHERE s.owner_id=:owner AND s.job_id=:job
                              AND s.plan_revision=:plan AND s.kind IN ('content','actions')
                              AND s.state='running' AND b.branch='classroom'
                              AND b.state='running' AND b.lease_until > clock_timestamp()
                            LIMIT 1
                            """,
                            **self.scope.params(),
                            plan=row.plan_revision,
                        )
                    ):
                        # Roll back the reservation before creating any handout attempt.
                        raise PendingAdmission
                await begin_attempt(
                    db,
                    lease,
                    step,
                    dependencies,
                    attempt=attempt,
                    input_digest=document_digest([dependencies, system, user]),
                    seconds=remaining_seconds(),
                    reserved=True,
                )
            remaining_seconds()
            await self._dispatch_intent(lease, job, work, step, dependencies, reservation)
        except (CapacityBusy, PendingAdmission):
            raise
        except (Exception, asyncio.CancelledError):
            # A committed intent cannot be cancelled by this path. The
            # settlement row distinguishes that case from an untouched reservation.
            async with self.sessions.begin() as db:
                try:
                    await settle_dispatch(
                        db,
                        attempt,
                        TerminalReceipt(
                            "cancelled_reservation",
                            0,
                            0,
                            0,
                        ),
                    )
                except StepConflict:
                    pass
            raise

        if work.anchor is None and self._lookahead is not None and self._ahead_task is None:
            item, ahead = self._lookahead
            self._ahead_task = asyncio.create_task(
                self._prefetch(lease, job, item, replace(ahead, anchor=attempt))
            )
        failure = None
        try:
            request = replace(
                jobs.course_text_request(system, user), step_timeout=remaining_seconds()
            )
            answer = await self.fixed_reply(request)
            usage = answer.usage
        except ProviderError as exc:
            failure = terminal_failure(exc)
            if failure is None:
                raise
            usage = exc.usage
        reported_in = usage.input_tokens if usage else None
        reported_out = usage.output_tokens if usage else None
        complete = reported_in is not None and reported_out is not None
        tokens = (
            reported_in + reported_out
            if reported_in is not None and reported_out is not None
            else None
        )
        receipt = TerminalReceipt("provider_terminal", 1, size, tokens)
        is_h = lease.branch == "handout"

        async def settle(db: AsyncSession) -> None:
            await settle_dispatch(db, attempt, receipt)
            await pause_refused_pool(
                db, self.authorization.pools[1], failure.code if failure else None
            )

        async def settled(db: AsyncSession) -> bool:
            return await terminal_recorded(db, attempt, receipt)

        async def returned(db: AsyncSession) -> bool:
            _, _, _, current = await lock_attempt(db, lease, step, dependencies, attempt)
            if not current["within_deadline"] or current["state"] not in {
                "dispatching",
                "returned",
            }:
                raise StepConflict("inactive return")
            return bool(current["state"] == "returned")

        async def record(db: AsyncSession) -> None:
            if not await record_return(db, lease, step, dependencies, attempt):
                return
            row = await _locked_job(db, self.scope)
            counters = dict(row.progress["handout"] if is_h else row.progress)
            remaining = await self._pending(db, lease)
            counters["pending" if is_h else "request_pending"] = remaining > 0
            for key, count in (("input_tokens", reported_in), ("output_tokens", reported_out)):
                if count is not None:
                    counters[key] = counters.get(key, 0) + count
            field = "usage_reported_calls" if complete else "missing_usage"
            counters[field] = counters.get(field, 0) + 1
            if is_h:
                handouts.save(row, counters)
                row.handout_rev += 1
            else:
                row.progress = counters
                row.class_rev += 1
            await audit(
                db,
                row,
                lease,
                attempt,
                "returned",
                failure.code if failure else None,
                reported_input=reported_in,
                reported_output=reported_out,
                missing_usage=counters.get("missing_usage", 0),
                pending_count=remaining,
            )

        try:
            await self._return_transaction(settle, settled)
        except DBAPIError:
            # No business progress or credit refund. The confirmed end alone frees capacity.
            async with self.sessions.begin() as db:
                await release_ended(db, attempt)
                await pause_refused_pool(
                    db, self.authorization.pools[1], failure.code if failure else None
                )
            raise
        await self._return_transaction(record, returned)
        if failure:
            raise failure
        limit = MAX_HANDOUT_BYTES if is_h else MAX_RESULT_BYTES
        if len(answer.text.encode()) > limit:
            raise CourseEngineError("OUTPUT_SIZE_LIMIT")
        return answer.text

    async def _return_transaction(
        self,
        write: Callable[[AsyncSession], Awaitable[None]],
        confirmed: Callable[[AsyncSession], Awaitable[bool]],
    ) -> None:
        """Reconcile in a new transaction before replaying a confirmed PostgreSQL abort."""
        for retry in range(3):
            try:
                async with self.sessions.begin() as db:
                    await write(db)
                return
            except DBAPIError as exc:
                async with self.sessions.begin() as db:
                    if await confirmed(db):
                        return
                state = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
                if state not in {"40001", "40P01"} or retry == 2:
                    raise

    async def _dispatch_intent(
        self, lease: StepLease, job: Job, work: Work, step: UUID, dependencies: str,
        reservation: Reservation,
    ) -> None:
        size = reservation.input_bytes
        async with self.sessions.begin() as db:
            self._check_permission(jobs.requires_procedural_skill(job.progress))
            await enter_dispatch(db, lease, step, dependencies, reservation)
            if work.anchor is not None:
                # Locking and the dispatch intent are still within the same transaction.
                await self._check_prefetch(db, lease, work)
            row = await _locked_job(db, self.scope)
            policy = row.class_policy if lease.branch == "classroom" else row.handout_policy
            if policy == "limited":
                budget = jobs.shared_budget(row)
                if budget is None or budget["remaining_calls"] <= 0:
                    raise CourseEngineError("MODEL_BUDGET_EXHAUSTED")
                if budget["remaining_prompt_bytes"] < size:
                    raise CourseEngineError("MODEL_INPUT_BUDGET_EXHAUSTED")
                if (
                    lease.branch == "handout"
                    and budget["remaining_calls"] <= budget["classroom_minimum_calls"]
                ):
                    raise CourseEngineError("MODEL_BUDGET_EXHAUSTED")
            elif policy != "step":
                raise StepConflict("branch policy mismatch")
            if lease.branch == "handout":
                handout = row.progress["handout"]
                handouts.save(
                    row,
                    {
                        **handout,
                        "calls": handout.get("calls", 0) + 1,
                        "bytes": handout.get("bytes", 0) + size,
                        "pending": True,
                    },
                )
                row.handout_rev += 1
            else:
                p = row.progress
                row.progress = {
                    **p,
                    "calls_used": p.get("calls_used", 0) + 1,
                    "prompt_bytes": p.get("prompt_bytes", 0) + size,
                    "request_pending": True,
                }
                row.class_rev += 1
            await audit(
                db, row, lease, reservation.attempt, "dispatch",
                pending_count=await self._pending(db, lease),
            )

    async def _pending(self, db: AsyncSession, lease: StepLease) -> int:
        result = await one(
            db,
            """
            SELECT count(*) AS pending FROM om_run_attempts a JOIN om_run_steps s ON s.id=a.step_id
            WHERE a.owner_id=:owner AND a.job_id=:job AND (s.kind='handout')=:handout
              AND a.state IN ('dispatching','unknown')
            """,
            **self.scope.params(),
            handout=lease.branch == "handout",
        )
        assert result is not None
        return int(result["pending"])

    async def _check_prefetch(self, db: AsyncSession, lease: StepLease, work: Work) -> None:
        row, _ = await lock_lease(db, lease)
        if (
            not course_content_prefetch_enabled()
            or row["prefix_count"] < 1
            or row["prefix_count"] + 2 != work.order
            or not await one(
                db,
                """
                SELECT 1 FROM om_run_attempts a JOIN om_run_steps s ON s.id=a.step_id
                JOIN om_run_settlements r ON r.attempt_id=a.settlement_ref
                WHERE a.id=:anchor AND a.owner_id=:owner AND a.job_id=:job AND a.epoch=:epoch
                  AND s.plan_revision=:plan AND s.scene_order=:front
                  AND s.kind IN ('content','actions') AND a.state='dispatching'
                  AND r.dispatch_state='dispatching'
                """,
                **self.scope.params(),
                anchor=work.anchor,
                epoch=lease.epoch,
                plan=row["plan_revision"],
                front=work.order - 1,
            )
        ):
            raise PrefetchYield
        if await one(
            db,
            """
            SELECT 1 FROM om_run_branches b JOIN om_runtime_jobs j USING (owner_id,job_id)
            JOIN om_course_jobs c ON c.id=b.job_id
            WHERE b.state='queued' AND (b.branch='classroom' OR c.prefix_count>0
                  OR c.state NOT IN ('queued','running') OR c.progress->'request_pending'='true')
              AND NOT EXISTS (SELECT 1 FROM om_run_steps s
                WHERE s.job_id=b.job_id AND s.owner_id=b.owner_id
                  AND (s.kind='handout')=(b.branch='handout') AND s.state='retry_wait'
                  AND s.next_at>clock_timestamp())
            LIMIT 1
            """,
        ):
            raise PrefetchYield

    async def _commit(
        self,
        lease: StepLease,
        job: Job,
        work: Work,
        artifact: dict[str, Any],
        apply: CommitArtifact | None = None,
    ) -> None:
        await self._local_write(
            lease, work, artifact, lambda: self._commit_once(lease, work, artifact, apply)
        )

    async def _commit_once(
        self, lease: StepLease, work: Work, artifact: dict[str, Any], apply: CommitArtifact | None
    ) -> None:
        async with self.sessions.begin() as db:
            row = await _locked_job(db, self.scope)
            await lock_lease(db, lease)
            step = await self._lookup(db, work)
            if step is None:
                raise StepConflict("candidate step unavailable")
            if step["state"] == "accepted":
                return
            attempt = await one(
                db,
                """
                SELECT id FROM om_run_attempts WHERE step_id=:step AND epoch=:epoch
                  AND state IN ('local','returned')
            """,
                step=step["id"],
                epoch=lease.epoch,
            )
            if attempt is None:
                raise StepConflict("candidate attempt unavailable")
            dependencies = document_digest(work.inputs)
            receipt = await save_candidate(
                db, lease, step["id"], dependencies, attempt["id"], artifact
            )
            accepted = await accept_candidate(
                db, lease, step["id"], dependencies, attempt["id"], receipt
            )
            if accepted:
                await audit(db, row, lease, attempt["id"], "validated")
            if accepted and apply is not None:
                await apply(db, row, artifact)
            if accepted:
                await query(
                    db,
                    """
                    UPDATE om_run_branches SET takeovers=0
                    WHERE owner_id=:owner AND job_id=:job AND branch=:branch AND takeovers<>0
                    """,
                    **self.scope.params(),
                    branch=lease.branch,
                )
                await audit(db, row, lease, attempt["id"], "committed")
                if lease.branch == "classroom":
                    if work.kind in {"outline", "content", "actions"} and work.anchor is None:
                        row.progress = {
                            **row.progress,
                            "manual_attempt": False,
                            "local_candidate_step": None,
                            "repair_code": None,
                            "repair_diagnostic": None,
                        }
                    if work.kind in {"content", "actions"}:
                        row.progress = {
                            **row.progress,
                            "remaining_step_calls": max(
                                0, row.progress["remaining_step_calls"] - 1
                            ),
                        }
                    row.class_rev += 1
                else:
                    row.handout_rev += 1

    async def _save_rejected(
        self,
        lease: StepLease,
        job: Job,
        work: Work,
        artifact: dict[str, Any],
        apply: CommitArtifact,
    ) -> None:
        async with self.sessions.begin() as db:
            row = await _locked_job(db, self.scope)
            await lock_lease(db, lease)
            await apply(db, row, artifact)
            row.class_rev += 1

    async def _branch_status(
        self,
        db: AsyncSession,
        lease: StepLease,
        state: str,
        reason: str | None = None,
    ) -> None:
        await query(
            db,
            """
            UPDATE om_run_branches SET state=:state, holder=NULL, lease_until=NULL,
              takeovers=CASE WHEN :state='succeeded' THEN 0 ELSE takeovers END,
              pause_reason=:reason WHERE owner_id=:owner AND job_id=:job AND branch=:branch
              AND epoch=:epoch AND holder=:holder
        """,
            **self.scope.params(),
            branch=lease.branch,
            epoch=lease.epoch,
            holder=lease.holder,
            state=state,
            reason=reason,
        )

    async def _deferred_content_attempt(
        self, db: AsyncSession, lease: StepLease, row: Job, error: DeferredContentFailure
    ) -> RowMapping | None:
        """Recover the original return for the current scene without reopening its attempt."""
        work = error.work
        failed = row.progress.get("prefetch_failure") or {}
        if (
            lease.branch != "classroom"
            or work.order != row.prefix_count + 1
            or failed.get("order") != work.order
            or failed.get("code") != error.code
        ):
            return None
        active = await one(
            db,
            """
            SELECT s.id, s.kind, s.scene_order, s.plan_revision, s.next_at,
                   t.id AS attempt, t.state, t.result_code, t.finished_at, t.epoch,
                   a.body, a.digest, r.dispatch_state, r.released_at
            FROM om_run_steps s JOIN om_run_attempts t ON t.step_id=s.id
            LEFT JOIN om_run_settlements r ON r.attempt_id=t.settlement_ref
              AND r.grant_id=:grant AND r.detached_at IS NULL
            LEFT JOIN om_run_artifacts a ON a.attempt_id=t.id AND a.step_id=s.id
              AND a.owner_id=s.owner_id AND a.job_id=s.job_id AND a.role='candidate'
              AND a.dependency_digest=s.dependency_digest
            WHERE s.owner_id=:owner AND s.job_id=:job AND s.kind='content' AND s.state='paused'
              AND s.plan_revision=:plan AND s.scene_order=:scene AND s.outline_id=:outline
              AND s.dependency_digest=:dependencies
            ORDER BY t.attempt_no DESC LIMIT 1
            """,
            **self.scope.params(),
            grant=self.authorization.grant,
            plan=row.plan_revision,
            scene=work.order,
            outline=work.outline,
            dependencies=document_digest(work.inputs),
        )
        if (
            active is None
            or active["state"] != "failed"
            or active["result_code"] != error.code
            or active["finished_at"] is None
            or active["epoch"] >= lease.epoch
            or active["dispatch_state"] != "returned"
            or active["released_at"] is None
            or (failed.get("attempt") and failed["attempt"] != str(active["attempt"]))
        ):
            return None
        return active

    async def _pause(self, lease: StepLease, error: Exception) -> bool:
        async with self.sessions.begin() as db:
            try:
                row = await _locked_job(db, self.scope)
                await lock_lease(db, lease)
            except StepConflict:
                return False
            progress = row.progress
            handout = progress.get("handout", {})
            pending = await self._pending(db, lease)
            unknown = pending > 0
            policy = row.class_policy if lease.branch == "classroom" else row.handout_policy
            code = "UNKNOWN_RESULT" if unknown else failure_code(error, policy)
            diagnostic = (
                error.diagnostic
                if isinstance(error, (CourseEngineError, PlaybackCheckError))
                else None
            )
            active = await one(
                db,
                """
                SELECT s.id, s.kind, s.scene_order, s.plan_revision,
                       t.id AS attempt, t.state, a.body, a.digest
                FROM om_run_steps s JOIN om_run_attempts t ON t.step_id=s.id
                LEFT JOIN om_run_artifacts a ON a.attempt_id=t.id AND a.step_id=s.id
                  AND a.owner_id=s.owner_id AND a.job_id=s.job_id AND a.role='candidate'
                  AND a.dependency_digest=s.dependency_digest
                WHERE s.owner_id=:owner AND s.job_id=:job AND (s.kind='handout')=:handout
                  AND s.state='running' AND t.epoch=:epoch
                  AND t.state IN ('local','returned','dispatching','reserved')
                ORDER BY s.scene_order, t.attempt_no DESC LIMIT 1
            """,
                **self.scope.params(),
                handout=lease.branch == "handout",
                epoch=lease.epoch,
            )
            deferred = False
            if not unknown and isinstance(error, DeferredContentFailure):
                active = (
                    await self._deferred_content_attempt(db, lease, row, error)
                    if active is None else None
                )
                if active is None:
                    code, diagnostic = "CHECKPOINT_INVALID", None
                else:
                    deferred = True
                    row.stage = "scene-content"
            returned = active is not None and (deferred or active["state"] == "returned")
            local_failure = code in {"GENERATION_FAILED", "GENERATION_TIMEOUT", "INTERRUPTED"}
            retry = code in TRANSIENT or code in {
                "ENGINE_REJECTED_OUTPUT",
                "ARTIFACT_REJECTED",
                "ENGINE_UNAVAILABLE",
                "REQUIRED_TEMPLATE_UNAVAILABLE",
                "PROVIDER_CONFIGURATION_MISSING",
                "PROVIDER_INVALID_TARGET",
                *SIMULATION_REPAIR_GUIDANCE,
            } or isinstance(error, DraftError)
            reusable = (
                local_failure
                and active is not None
                and (returned or active["state"] == "local")
                and active["body"] is not None
                and document_digest(active["body"]) == active["digest"]
            )
            if local_failure:
                # A returned request with a lost candidate cannot be silently replayed.
                retry = (active is None and lease.branch == "classroom") or (
                    active is not None and (active["state"] in {"local", "reserved"} or reusable)
                )
                if not retry and returned:
                    code = "RESULT_MISSING"
            if code in HARD_STOP or (
                diagnostic
                and diagnostic.reason
                in {"SIZE_LIMIT", "INVALID_IMAGE", "INVALID_WIDGET", "COURSE_STRUCTURE"}
            ):
                retry = False
            if (
                code == "INTERRUPTED"
                and active is None
                and await one(
                    db,
                    """
                SELECT 1 FROM om_run_steps WHERE owner_id=:owner AND job_id=:job
                  AND (kind='handout')=:handout AND state='retry_wait'
            """,
                    **self.scope.params(),
                    handout=lease.branch == "handout",
                )
            ):
                await self._branch_status(db, lease, "queued")
                if lease.branch == "handout":
                    handouts.save(row, {**handout, "status": "queued"})
                    row.handout_rev += 1
                else:
                    row.state, row.deadline_at = "queued", None
                    row.class_rev += 1
                return False
            retry = retry and not unknown and not progress.get("plan", {}).get("issues")
            trial_blocker = None
            if (
                policy == "step"
                and retry
                and active is not None
                and returned
                and not reusable
            ):
                # A rejected response needs another actual call. Check only the
                # minimum reservation for that call, never the remaining outline.
                grant = await one(
                    db,
                    """
                    SELECT *, expires_at > clock_timestamp() AS current
                    FROM om_run_grants WHERE id=:grant
                """,
                    grant=self.authorization.grant,
                )
                try:
                    check_grant(
                        grant, calls=1, prompt_bytes=1, tokens=P0_DEFAULT_MAX_OUTPUT_TOKENS + 1
                    )
                except GrantUnavailable as denied:
                    retry, trial_blocker = False, denied.code
            automatic, due, stop = False, 0.0, None
            if active is not None and returned and (retry or trial_blocker is not None):
                delay = error.delay if isinstance(error, Refusal) else None
                if deferred:
                    # Older checkpoints only recorded the absolute provider deadline.
                    delay = progress["prefetch_failure"].get("delay")
                    if delay is None and active["next_at"]:
                        delay = max(0, (active["next_at"] - active["finished_at"]).total_seconds())
                automatic, due, stop = await schedule_retry(
                    db,
                    lease,
                    active,
                    progress,
                    code,
                    diagnostic,
                    delay,
                    allow_automatic=retry,
                )
                if automatic and deferred:
                    progress = {**progress, "prefetch_failure": None}
            await query(
                db,
                """
                UPDATE om_run_attempts a SET
                  state=CASE WHEN a.state='dispatching' THEN 'unknown'
                             WHEN a.state='reserved' THEN 'unsent' ELSE 'failed' END,
                  finished_at=clock_timestamp(), result_code=:code
                FROM om_run_steps s WHERE a.step_id=s.id AND s.owner_id=:owner AND s.job_id=:job
                  AND (s.kind='handout')=:handout AND a.epoch=:epoch
                  AND a.state IN ('local','returned','dispatching','reserved')
            """,
                **self.scope.params(),
                handout=lease.branch == "handout",
                epoch=lease.epoch,
                code=code,
            )
            if automatic and active is not None:
                if lease.branch == "classroom":
                    row.progress = {
                        **progress,
                        "repair_code": code,
                        "repair_diagnostic": diagnostic.model_dump() if diagnostic else None,
                    }
                    row.class_rev += 1
                else:
                    row.handout_rev += 1
                await record_failure(
                    db, row, lease.branch, "retry_wait", code,
                    attempt=active["attempt"], diagnostic=diagnostic,
                )
                if self.managed:
                    await self._requeue(db, lease, row)
                    return False
                return True
            await query(
                db,
                """
                UPDATE om_run_steps SET state=:state, failure_fingerprint=:fingerprint
                WHERE owner_id=:owner AND job_id=:job
                  AND (kind='handout')=:handout AND state='running'
            """,
                **self.scope.params(),
                handout=lease.branch == "handout",
                state="unknown" if unknown else "paused",
                fingerprint=document_digest(code),
            )
            if unknown:
                await query(
                    db,
                    """
                    UPDATE om_run_settlements r SET dispatch_state='unknown'
                    FROM om_run_attempts t JOIN om_run_steps s ON s.id=t.step_id
                    WHERE t.settlement_ref=r.attempt_id AND s.owner_id=:owner AND s.job_id=:job
                      AND (s.kind='handout')=:handout AND t.epoch=:epoch AND t.state='unknown'
                      AND r.dispatch_state='dispatching'
                """,
                    **self.scope.params(),
                    handout=lease.branch == "handout",
                    epoch=lease.epoch,
                )
            await self._branch_status(db, lease, "unknown" if unknown else "paused", code)
            if lease.branch == "handout":
                handouts.save(
                    row,
                    {
                        **handout,
                        "status": "failed",
                        "error": code,
                        "retry_allowed": retry,
                        "retry_blocker": trial_blocker,
                        "local_candidate_step": (
                            str(active["id"]) if reusable and active is not None else None
                        ),
                        "retry_after": due,
                    },
                )
                row.handout_rev += 1
            else:
                row.state, row.deadline_at, row.failure_code = "failed", None, code
                row.progress = {
                    **progress,
                    # Serial execution has at most one candidate awaiting local admission.
                    "local_candidate_step": (
                        str(active["id"])
                        if retry
                        and reusable
                        and active is not None
                        and (
                            active["kind"] in {"content", "actions"}
                            or (row.class_policy == "step" and active["kind"] == "outline")
                        )
                        else None
                    ),
                    "resume_blocker": trial_blocker or (None if retry else code),
                    "last_failure_code": code,
                    "retry_after": due,
                    "diagnostic": diagnostic.model_dump(exclude_none=True) if diagnostic else None,
                }
                row.class_rev += 1
            if active is not None:
                reason = code
                if unknown:
                    if isinstance(error, TimeoutError):
                        reason = "STEP_TIMEOUT"
                    elif (
                        isinstance(error, ProviderError) and error.code == ProviderErrorCode.TIMEOUT
                    ):
                        reason = "TRANSPORT_TIMEOUT"
                    elif isinstance(error, ConnectionError):
                        reason = "TRANSPORT_INTERRUPTED"
            else:
                reason = code
            await record_failure(
                db, row, lease.branch, "failed", code,
                attempt=active["attempt"] if active is not None else None,
                reason=reason, pending=int(unknown), stop=trial_blocker or stop or code,
                diagnostic=error if isinstance(error, DraftError) else diagnostic,
            )
            return False
