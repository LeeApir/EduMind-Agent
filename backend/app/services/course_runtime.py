"""Deployment-wide capacity and the dispatch bridge for pre-step jobs."""

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime
from os import getenv
from uuid import UUID, uuid4

from sqlalchemy import RowMapping
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.product_mode import course_generation_enabled, procedural_skill_enabled
from app.models.course_generation_job import CourseGenerationJob as Job
from app.services.course_protocol import Branch, DemoJobs
from app.services.course_step_settlement import (
    DispatchUnavailable,
    Reservation,
    TerminalReceipt,
    commit_dispatch_intent,
    reserve_dispatch,
    settle_dispatch,
)
from app.services.course_step_store import JobScope, StepConflict, one, query
from app.services.provider_gateway import (
    P0_DEFAULT_MAX_OUTPUT_TOKENS,
    TextRequest,
    TextResult,
    TokenUsage,
)


@dataclass(frozen=True)
class DispatchScope:
    scope: JobScope
    grant: UUID
    pools: tuple[UUID, UUID, UUID, UUID]


POOL_REFUSALS = {
    "PROVIDER_AUTH_FAILED",
    "PROVIDER_BALANCE_INSUFFICIENT",
}


def course_content_prefetch_enabled() -> bool:
    return getenv("EDUMIND_OM_CONTENT_PREFETCH") == "1"


async def activate_dispatch(db: AsyncSession, *, drained: bool) -> None:
    """Operator-only activation after retiring uninstrumented worker binaries."""
    if not drained:
        raise StepConflict("legacy workers must be drained first")
    await query(db, "LOCK TABLE om_course_jobs IN SHARE ROW EXCLUSIVE MODE")
    if await one(db, "SELECT singleton FROM om_runtime_control"):
        return
    if await one(
        db,
        """
        SELECT id FROM om_course_jobs WHERE
          (scheduler_version=1 AND (
             state='running' OR progress->'request_pending'='true'::jsonb
          )) OR (handout_scheduler_version=1 AND (
            progress->'handout'->>'status'='running'
            OR progress->'handout'->>'error' IN (
              'UNKNOWN_RESULT','TIMEOUT','TEMPORARILY_UNAVAILABLE','GENERATION_FAILED','INTERRUPTED'
            )
          ))
        LIMIT 1
    """,
    ):
        raise StepConflict("legacy dispatch is not fully accounted for")
    deployment, provider = uuid4(), uuid4()
    await query(
        db,
        """
        INSERT INTO om_run_pools(id,scope,capacity)
        VALUES (:deployment,'deployment',4),(:provider,'provider',2)
    """,
        deployment=deployment,
        provider=provider,
    )
    await query(
        db,
        """
        INSERT INTO om_runtime_control(deployment_pool,provider_pool) VALUES (:deployment,:provider)
    """,
        deployment=deployment,
        provider=provider,
    )


async def active_control(db: AsyncSession) -> RowMapping | None:
    return await one(db, "SELECT * FROM om_runtime_control")


async def read_dispatch_scope(db: AsyncSession, scope: JobScope) -> DispatchScope | None:
    entry = await one(
        db,
        """
        SELECT j.grant_id,j.course_pool,o.pool_id AS owner_pool,c.deployment_pool,c.provider_pool
        FROM om_runtime_jobs j JOIN om_runtime_owners o USING (owner_id)
        CROSS JOIN om_runtime_control c WHERE j.owner_id=:owner AND j.job_id=:job
    """,
        **scope.params(),
    )
    if entry is None:
        return None
    return DispatchScope(
        scope,
        entry["grant_id"],
        (
            entry["deployment_pool"],
            entry["provider_pool"],
            entry["owner_pool"],
            entry["course_pool"],
        ),
    )


async def owner_dispatch_pool(db: AsyncSession, owner_id: UUID) -> UUID:
    # Job scopes for one owner can be created simultaneously by different workers.
    await query(
        db,
        "SELECT pg_advisory_xact_lock(hashtextextended(CAST(:owner AS text), 159))",
        owner=str(owner_id),
    )
    owner = await one(
        db, "SELECT pool_id FROM om_runtime_owners WHERE owner_id=:owner", owner=owner_id
    )
    owner_pool = owner["pool_id"] if owner else uuid4()
    if owner is None:
        await query(
            db, "INSERT INTO om_run_pools(id,scope,capacity) VALUES (:id,'owner',2)", id=owner_pool
        )
        await query(
            db,
            "INSERT INTO om_runtime_owners(owner_id,pool_id) VALUES (:owner,:id)",
            owner=owner_id,
            id=owner_pool,
        )
    return owner_pool


async def bind_dispatch_scope(
    db: AsyncSession,
    scope: JobScope,
    *,
    grant: UUID | None = None,
    replace_grant: bool = False,
) -> DispatchScope | None:
    """Use the job lock at callers that may create the association."""
    control = await active_control(db)
    if control is None:
        return None
    existing = await read_dispatch_scope(db, scope)
    if existing:
        if grant is not None and existing.grant != grant:
            if not replace_grant:
                raise StepConflict("job already has another authorization")
            await query(
                db,
                """
                UPDATE om_runtime_jobs SET grant_id=:grant WHERE owner_id=:owner AND job_id=:job
            """,
                **scope.params(),
                grant=grant,
            )
            return DispatchScope(scope, grant, existing.pools)
        return existing
    owner_pool = await owner_dispatch_pool(db, scope.owner)
    if grant is None:
        grant = uuid4()
        await query(
            db,
            """
            INSERT INTO om_run_grants(id,expires_at,authorization_kind)
            VALUES (:id,'infinity'::timestamptz,'product')
        """,
            id=grant,
        )
    course = uuid4()
    await query(
        db, "INSERT INTO om_run_pools(id,scope,capacity) VALUES (:id,'course',2)", id=course
    )
    await query(
        db,
        """
        INSERT INTO om_runtime_jobs(owner_id,job_id,grant_id,course_pool)
        VALUES (:owner,:job,:grant,:pool)
    """,
        **scope.params(),
        grant=grant,
        pool=course,
    )
    return DispatchScope(
        scope,
        grant,
        (
            control["deployment_pool"],
            control["provider_pool"],
            owner_pool,
            course,
        ),
    )


async def attach_new_step_job(
    db: AsyncSession, job: Job, *, grant: UUID | None = None,
) -> None:
    dispatch = await bind_dispatch_scope(db, JobScope(job.user_id, job.id), grant=grant)
    if dispatch is None:
        raise DispatchUnavailable("common dispatch is not active")
    job.scheduler_version = job.handout_scheduler_version = 2
    job.class_policy = job.handout_policy = "step"
    from app.services.course_continuation import continuation_rollout
    from app.services.course_output import require_course_output
    from app.services.course_step_retry import CREATION_NOTICE_KEY, POLICY_KEY, RISK_AUTHORIZED_KEY
    from app.services.generation_output_policy import OutputProtocol

    from app.services.account_course_output import JOB_BINDINGS, account_branch_output, enabled, new_bindings

    if enabled() and grant is None:
        job.progress = {**job.progress, JOB_BINDINGS: await new_bindings(db, job.user_id)}
        output = await account_branch_output(db, job, "classroom")
    else:
        output = require_course_output(OutputProtocol.RESPONSES)
    job.progress = {
        **job.progress,
        "generation_output_binding": output.binding,
        "automatic_retries": True,
        "remaining_step_calls": 1,
        "handout": {"status": "waiting"},
    }
    if continuation_rollout():
        job.progress = {
            **job.progress, POLICY_KEY: 1, RISK_AUTHORIZED_KEY: True, CREATION_NOTICE_KEY: True,
        }
    if procedural_skill_enabled() and not job.progress.get("task_engine_mode"):
        job.progress = {**job.progress, "auto_procedural_skill": True}
    for branch in ("classroom", "handout"):
        await query(
            db,
            """
            INSERT INTO om_run_branches(owner_id,job_id,branch,state,grant_id)
            VALUES (:owner,:job,:branch,:state,:grant)
        """,
            **dispatch.scope.params(),
            branch=branch,
            grant=dispatch.grant,
            state="queued" if branch == "classroom" else "paused",
        )


async def legacy_scope(
    sessions: async_sessionmaker[AsyncSession],
    job: Job,
) -> DispatchScope | None:
    async with sessions.begin() as db:
        if await active_control(db) is None:
            return None
        current = await db.get(Job, job.id, with_for_update=True)
        if current is None or current.user_id != job.user_id:
            raise StepConflict("job unavailable")
        return await bind_dispatch_scope(db, JobScope(job.user_id, job.id))


async def reserve_legacy(
    db: AsyncSession,
    dispatch: DispatchScope,
    size: int,
) -> Reservation:
    reservation = Reservation(
        uuid4(), dispatch.grant, dispatch.pools, size, size + P0_DEFAULT_MAX_OUTPUT_TOKENS
    )
    await reserve_dispatch(db, reservation)
    return reservation


# A live request in the other branch is safe under the shared capacity locks.
# Expiry is never evidence that a provider stopped processing a request.
LEGACY_BLOCKER = """
    SELECT 1 FROM om_legacy_dispatches l JOIN om_run_settlements r
      ON r.attempt_id=l.attempt_id
    WHERE l.owner_id=:owner AND l.job_id=:job AND (
      r.dispatch_state='unknown' OR (r.released_at IS NULL AND (
        l.branch=:branch OR l.deadline_at<=clock_timestamp()
        OR r.dispatch_state<>'dispatching'
      )))
    UNION ALL
    SELECT 1 FROM om_run_branches WHERE owner_id=:owner AND job_id=:job
      AND state='unknown' LIMIT 1
"""


async def legacy_blocked(db: AsyncSession, job: Job, branch: Branch) -> bool:
    return await one(db, LEGACY_BLOCKER, owner=job.user_id, job=job.id, branch=branch) is not None


async def pause_refused_pool(db: AsyncSession, provider: UUID, reason: str | None) -> None:
    if reason in POOL_REFUSALS:
        await query(db, "UPDATE om_run_pools SET paused=true WHERE id=:pool", pool=provider)


async def enter_legacy(
    db: AsyncSession,
    job: Job,
    branch: Branch,
    stage: str,
    deadline: datetime | None,
    reservation: Reservation,
) -> None:
    if not course_generation_enabled():
        raise DispatchUnavailable("dispatch disabled")
    if await legacy_blocked(db, job, branch):
        raise DispatchUnavailable("unresolved request")
    await query(
        db,
        """
        INSERT INTO om_legacy_dispatches(attempt_id,owner_id,job_id,branch,stage,deadline_at)
        VALUES (:attempt,:owner,:job,:branch,:stage,:deadline)
    """,
        attempt=reservation.attempt,
        owner=job.user_id,
        job=job.id,
        branch=branch,
        stage=stage,
        deadline=deadline,
    )
    await commit_dispatch_intent(db, reservation)


async def finish_legacy(
    sessions: async_sessionmaker[AsyncSession],
    reservation: Reservation | None,
    usage: TokenUsage | None,
    *,
    unknown: bool = False,
    reason: str | None = None,
) -> None:
    if reservation is None:
        return
    async with sessions.begin() as db:
        if unknown:
            await query(
                db,
                """
                UPDATE om_run_settlements SET dispatch_state='unknown'
                WHERE attempt_id=:id AND dispatch_state='dispatching'
            """,
                id=reservation.attempt,
            )
            return
        total = None
        if usage and usage.input_tokens is not None and usage.output_tokens is not None:
            total = usage.input_tokens + usage.output_tokens
        await settle_dispatch(
            db,
            reservation.attempt,
            TerminalReceipt("provider_terminal", 1, reservation.input_bytes, total),
        )

        await pause_refused_pool(db, reservation.pools[1], reason)


async def dispatch_next(
    sessions: async_sessionmaker[AsyncSession], branch: Branch | None = None,
    *, demo: DemoJobs | None = None,
) -> bool:
    """Select and claim one turn. Only the settlement store can grant model capacity."""
    from app.core import provider_factory
    from app.services.account_course_output import JOB_BINDINGS, account_reply, enabled, wire_gateway
    from app.services.course_continuation import continuation_available, register_historical_loss
    from app.services.course_future_output import branch_output
    from app.services.generation_output_policy import OutputProtocol
    from app.services.course_step_recovery import expired_branch, recover_expired
    from app.services.course_step_settlement import GrantUnavailable
    from app.services.course_step_worker import LimitedStepWorker
    from app.services.provider_gateway import ProviderError

    if course_generation_enabled():
        async with sessions.begin() as db:
            if not enabled() and branch != "handout" and await register_historical_loss(db, demo):
                return True
            expired = await expired_branch(db, branch, demo, account_only=enabled() and demo is None)
            if expired is not None:
                scope = await read_dispatch_scope(
                    db, JobScope(expired["owner_id"], expired["job_id"])
                )
                if scope is not None and await recover_expired(
                    db, scope, expired["branch"], expired["epoch"]
                ):
                    return True

    async with sessions.begin() as db:
        # Serialize managed admission across processes without holding provider
        # locks or doing network work in the admission transaction.
        await query(db, "SELECT pg_advisory_xact_lock(77163)")
        item = await one(
            db,
            f"""
            SELECT b.owner_id,b.job_id,b.branch FROM om_run_branches b
            JOIN om_runtime_jobs j USING (owner_id,job_id)
            JOIN om_course_jobs c ON c.id=b.job_id AND c.user_id=b.owner_id
            JOIN users u ON u.id=b.owner_id AND u.kind='account'
            WHERE b.state='queued' AND (CAST(:branch AS text) IS NULL OR b.branch=:branch)
              AND (NOT :account_only OR c.progress ? :binding_key)
              {demo.filter() if demo else ''}
              AND (b.branch<>'classroom' OR (
                (SELECT count(*) FROM om_run_branches active
                 WHERE active.branch='classroom' AND active.state='running'
                   AND active.lease_until>clock_timestamp()) < 4
                AND (SELECT count(*) FROM om_run_branches active
                     WHERE active.branch='classroom' AND active.state='running'
                       AND active.lease_until>clock_timestamp() AND active.owner_id=b.owner_id) < 2
              ))
              AND NOT EXISTS (SELECT 1 FROM om_run_steps s
                WHERE s.job_id=b.job_id AND s.owner_id=b.owner_id
                  AND (s.kind='handout')=(b.branch='handout') AND s.state='retry_wait'
                  AND s.next_at > clock_timestamp())
              AND (b.branch='classroom' OR c.handout_policy<>'step'
                OR c.prefix_count>0 OR c.state NOT IN ('queued','running')
                OR EXISTS (SELECT 1 FROM om_run_steps s
                  JOIN om_run_attempts a ON a.step_id=s.id
                  JOIN om_run_settlements r ON r.attempt_id=a.settlement_ref
                  WHERE s.job_id=b.job_id AND s.owner_id=b.owner_id AND s.kind='content'
                    AND s.scene_order=1 AND r.dispatched_at IS NOT NULL))
            ORDER BY
              (SELECT max(owner_branch.last_turn_at) FROM om_run_branches owner_branch
                WHERE owner_branch.owner_id=b.owner_id) NULLS FIRST,
              (SELECT max(course_branch.last_turn_at) FROM om_run_branches course_branch
                WHERE course_branch.owner_id=b.owner_id AND course_branch.job_id=b.job_id)
                NULLS FIRST,
              c.created_at,c.id,b.last_turn_at NULLS FIRST,b.branch
            LIMIT 1 FOR UPDATE OF c SKIP LOCKED
        """,
            branch=branch, account_only=enabled() and demo is None, binding_key=JOB_BINDINGS,
            **(demo.params() if demo else {}),
        )
        if item is None:
            return False
        dispatch = await read_dispatch_scope(db, JobScope(item["owner_id"], item["job_id"]))
        if dispatch is None:
            return False

        job = await db.get(Job, item["job_id"])
        if job is None:
            return False
        output = None
        denied = None
        try:
            output, _ = await branch_output(
                db, job, item["branch"], required=continuation_available(job),
            )
        except (ProviderError, GrantUnavailable) as error:
            denied = error
        gateway = None

        def check_provider() -> None:
            nonlocal gateway
            if gateway is None:
                if denied is not None:
                    raise denied
                if JOB_BINDINGS in job.progress:
                    assert output is not None
                    route = next(iter(output.routes.values()))
                    gateway = wire_gateway(output, route.endpoint)
                elif output is None:
                    gateway = provider_factory.build_default_provider_gateway()
                else:
                    gateway = provider_factory.build_default_provider_gateway(
                        output_routes=output.routes,
                    )

        async def reply(request: TextRequest) -> TextResult:
            if JOB_BINDINGS in job.progress:
                return await account_reply(sessions, job, item["branch"], request)
            assert gateway is not None
            return await gateway.generate_text(request, retry_safe=False)

        def active_gateway():
            check_provider()
            assert gateway is not None
            return gateway

        if JOB_BINDINGS in job.progress:
            dispatch = DispatchScope(dispatch.scope, (await one(db, """
                SELECT grant_id FROM om_run_branches WHERE owner_id=:owner AND job_id=:job AND branch=:branch
            """, **dispatch.scope.params(), branch=item["branch"]))["grant_id"], dispatch.pools)
        runner = LimitedStepWorker(
            sessions, dispatch, reply, managed=True, check_provider=check_provider,
            output_gateway=active_gateway,
        )
        lease = await runner.claim(db, item["branch"])
    return await runner.run_claimed(lease)


async def step_queue_worker(sessions: async_sessionmaker[AsyncSession]) -> None:
    while True:
        if course_generation_enabled():
            try:
                await dispatch_next(sessions)
            except (SQLAlchemyError, StepConflict) as error:
                logging.getLogger(__name__).warning(
                    "Step queue unavailable (%s)", type(error).__name__
                )
        await asyncio.sleep(0.5)
