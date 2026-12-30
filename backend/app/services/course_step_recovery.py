"""Fence expired managed branches and recover only durable, safe work."""

from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.course_generation_job import CourseGenerationJob as Job
from app.services import course_generation_jobs as jobs
from app.services import course_handouts as handouts
from app.services import course_output_recovery as recovery
from app.services.course_failures import record_failure
from app.services.course_protocol import Branch, DemoJobs
from app.services.course_runtime import DispatchScope
from app.services.course_step_retry import continuation_enabled
from app.services.course_step_settlement import (
    GrantUnavailable,
    TerminalReceipt,
    check_grant,
    lock_capacity,
    protect_classroom_loss,
    settle_dispatch,
)
from app.services.course_step_store import document_digest, one, query

TAKEOVER_REPLAY = "TAKEOVER_REPLAY"
MAX_TAKEOVERS = 2


async def expired_branch(
    db: AsyncSession, branch: Branch | None, demo: DemoJobs | None = None, *,
    account_only: bool = False,
) -> RowMapping | None:
    return await one(
        db,
        f"""
        SELECT b.owner_id,b.job_id,b.branch,b.epoch
        FROM om_run_branches b JOIN om_runtime_jobs j USING (owner_id,job_id)
        JOIN om_course_jobs c ON c.id=b.job_id
        WHERE b.state='running' AND b.lease_until<=clock_timestamp()
          AND (CAST(:branch AS text) IS NULL OR b.branch=:branch)
          {demo.filter() if demo else ''}
          AND (NOT :account_only OR c.progress ? 'account_course_dispatch')
          AND CASE WHEN b.branch='classroom'
              THEN c.scheduler_version=2 AND c.published_course_id IS NULL AND c.state='running'
              ELSE c.handout_scheduler_version=2 AND c.progress->'handout'->>'status'='running'
          END
        ORDER BY b.last_turn_at NULLS FIRST,b.lease_until,b.job_id,b.branch LIMIT 1
        """,
        branch=branch, account_only=account_only, **(demo.params() if demo else {}),
    )


async def recover_expired(
    db: AsyncSession, scope: DispatchScope, branch: Branch, epoch: int
) -> bool:
    # Match dispatch's lock order so the old worker cannot enter the gateway after fencing.
    grant, _ = await lock_capacity(db, scope.grant, scope.pools)
    job = await db.get(Job, scope.scope.job, with_for_update=True)
    if job is None or job.user_id != scope.scope.owner:
        return False
    classroom = branch == "classroom"
    progress = job.progress
    h = progress.get("handout", {})
    if classroom:
        eligible = (
            job.scheduler_version == 2 and job.state == "running" and not job.published_course_id
        )
    else:
        eligible = job.handout_scheduler_version == 2 and h.get("status") == "running"
    if not eligible:
        return False
    params = {**scope.scope.params(), "branch": branch, "epoch": epoch}
    current = await one(
        db,
        """
        SELECT takeovers FROM om_run_branches
        WHERE owner_id=:owner AND job_id=:job AND branch=:branch AND epoch=:epoch
          AND grant_id=:grant AND state='running' AND lease_until<=clock_timestamp()
        FOR UPDATE
        """,
        **params,
        grant=scope.grant,
    )
    if current is None:
        return False

    attempts = (
        (
            await query(
                db,
                """
        SELECT s.id AS step,s.kind,s.scene_order,s.plan_revision,s.dependency_digest,
               t.id,t.state,t.settlement_ref,r.dispatch_state,r.released_at,r.settled_at,
               r.grant_id,r.detached_at,a.body,a.digest
        FROM om_run_steps s
        LEFT JOIN LATERAL (
          SELECT * FROM om_run_attempts t WHERE t.step_id=s.id ORDER BY attempt_no DESC LIMIT 1
        ) t ON true
        LEFT JOIN om_run_settlements r ON r.attempt_id=t.settlement_ref
        LEFT JOIN om_run_artifacts a ON a.attempt_id=t.id AND a.step_id=s.id
          AND a.owner_id=s.owner_id AND a.job_id=s.job_id
          AND a.role='candidate' AND a.dependency_digest=s.dependency_digest
        WHERE s.owner_id=:owner AND s.job_id=:job AND s.state='running'
          AND (s.kind='handout')=(:branch='handout')
        ORDER BY s.scene_order,s.id
        """,
                **scope.scope.params(),
                branch=branch,
            )
        )
        .mappings()
        .all()
    )
    issues: dict[str, UUID | None] = {}
    data = progress if classroom else h
    for attempt in attempts:
        checkpoint = recovery.read(data, attempt["kind"], attempt["scene_order"], job.plan_revision)
        confirmed_cut = (
            checkpoint is not None and checkpoint["attempt"] == str(attempt["id"])
            and checkpoint["dependencies"] == attempt["dependency_digest"]
            and attempt["plan_revision"] == job.plan_revision
        )
        issue = await _recover_step(db, scope, attempt, confirmed_cut=confirmed_cut)
        if issue:
            issues.setdefault(issue, attempt["id"])
        if (
            issue == "UNKNOWN_RESULT" and attempt["id"] is not None and classroom
            and continuation_enabled(job.class_policy, progress)
        ):
            await protect_classroom_loss(db, attempt["id"], scope.grant)
    reason = next(
        (
            code
            for code in (
                "UNKNOWN_RESULT",
                "CHECKPOINT_INVALID",
                "RESULT_MISSING",
                "OUTPUT_TRUNCATED",
            )
            if code in issues
        ),
        None,
    )
    if reason is None:
        try:
            check_grant(grant)
        except GrantUnavailable as exc:
            reason = exc.code
    if reason is None and current["takeovers"] >= MAX_TAKEOVERS:
        reason = "TAKEOVER_LIMIT"

    unknown = reason == "UNKNOWN_RESULT"
    await query(
        db,
        """
        UPDATE om_run_branches SET state=:state, holder=NULL, lease_until=NULL,
          epoch=epoch+1,takeovers=takeovers+:increment,pause_reason=:reason
        WHERE owner_id=:owner AND job_id=:job AND branch=:branch AND epoch=:epoch
        """,
        **params,
        state="unknown" if unknown else "paused" if reason else "queued",
        increment=int(reason is None),
        reason=reason,
    )
    status = "failed" if reason else "queued"
    if classroom:
        job.state, job.failure_code, job.deadline_at = status, reason, None
        job.progress = {
            **progress,
            "request_pending": unknown,
            "resume_blocker": reason,
            "last_failure_code": reason,
        }
        job.class_rev += 1
    else:
        restored = {
            **h,
            "status": status,
            "pending": unknown,
            "error": reason,
            "retry_allowed": reason == "OUTPUT_TRUNCATED",
            "retry_blocker": None if reason == "OUTPUT_TRUNCATED" else reason,
        }
        restored.pop("deadline", None)
        handouts.save(job, restored)
        job.handout_rev += 1
    if reason:
        await record_failure(
            db, job, branch, "takeover_paused", reason, attempt=issues.get(reason), stop=reason
        )
    else:
        jobs.log_usage(db, job, branch, "takeover")
    return True


async def _recover_step(
    db: AsyncSession, scope: DispatchScope, attempt: RowMapping, *, confirmed_cut: bool,
) -> str | None:
    state = attempt["state"]
    receipt = attempt["dispatch_state"]
    reason: str | None = None
    step_state, attempt_state, recorded = "ready", "failed", "INTERRUPTED"
    candidate: Any = attempt["body"]
    if state in {"reserved", "dispatching", "returned", "unknown"}:
        if attempt["grant_id"] != scope.grant or attempt["detached_at"] is not None:
            reason = "UNKNOWN_RESULT"
        elif state == "reserved" and receipt == "reserved":
            await settle_dispatch(
                db, attempt["id"], TerminalReceipt("cancelled_reservation", 0, 0, 0)
            )
            attempt_state = "unsent"
        elif receipt == "unsent" and attempt["released_at"] is not None:
            attempt_state = "unsent"
        elif receipt == "returned" and attempt["released_at"] is not None:
            if candidate is None:
                reason = (
                    "OUTPUT_TRUNCATED" if confirmed_cut and state == "returned"
                    and attempt["settled_at"] is not None else "RESULT_MISSING"
                )
        else:
            reason = "UNKNOWN_RESULT"
    elif state != "local":
        reason = "CHECKPOINT_INVALID"

    if reason is None and candidate is not None and attempt_state != "unsent":
        if document_digest(candidate) == attempt["digest"]:
            recorded = TAKEOVER_REPLAY
        else:
            reason = "CHECKPOINT_INVALID"
    if reason is not None:
        step_state, recorded = "paused", reason
    if reason == "UNKNOWN_RESULT":
        step_state, attempt_state = "unknown", "unknown"
        await query(
            db,
            """
            UPDATE om_run_settlements SET dispatch_state='unknown'
            WHERE attempt_id=:id AND dispatch_state='dispatching'
            """,
            id=attempt["id"],
        )
    await query(
        db,
        "UPDATE om_run_steps SET state=:state WHERE id=:step",
        step=attempt["step"],
        state=step_state,
    )
    await query(
        db,
        """
        UPDATE om_run_attempts SET state=:state,result_code=:code,finished_at=clock_timestamp()
        WHERE id=:id
        """,
        id=attempt["id"],
        state=attempt_state,
        code=recorded,
    )
    return reason
