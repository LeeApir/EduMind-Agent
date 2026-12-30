"""Owner-scoped manual commands for step runs."""

from datetime import datetime, timezone
from json import dumps
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthFailure
from app.core.product_mode import procedural_skill_enabled
from app.models.course_generation_job import CourseGenerationJob as Job
from app.services import course_generation_jobs as jobs
from app.services import course_handouts as handouts
from app.services import course_output_recovery as recovery
from app.services.course_continuation import (
    ResumeState,
    continuation_available,
    frontier,
    historical_resume,
    requires_loss_recovery,
    resume_capacity,
)
from app.services.course_future_output import CONFIRMATION, FutureOutputApproval, branch_output
from app.services.course_protocol import Branch, check_step_command, step_command_digest
from app.services.course_step_retry import (
    CREATION_NOTICE_KEY,
    OUTLINE_DEADLINE_KEY,
    POLICY_KEY,
    RETRY_FLOOR_KEY,
    RISK_AUTHORIZED_KEY,
)
from app.services.course_step_settlement import GrantUnavailable, check_grant
from app.services.course_step_store import (
    JobScope,
    document_digest,
    invalidate_content_dependents,
    one,
    query,
)
from app.services.generation_output_policy import OutputUnavailable
from app.services.playback_diagnostics import (
    REPAIRABLE_DIAGRAM_REASONS,
    native_diagram_outline,
    safe_diagnostic,
)
from app.services.provider_gateway import ProviderError

_COOLING = """
    SELECT 1 FROM om_run_steps s WHERE s.owner_id=:owner AND s.job_id=:job
      AND (s.kind='handout')=(:branch='handout') AND s.scene_order IN (0,:scene)
      AND s.state='paused' AND s.next_at > clock_timestamp()
"""


async def classroom_cooling(db: AsyncSession, job: Job) -> bool:
    """Older paused prefetch failures have a deadline only on the step."""
    return await one(
        db, _COOLING + " LIMIT 1", owner=job.user_id, job=job.id,
        branch="classroom", scene=job.prefix_count + 1,
    ) is not None


def _legacy_diagram_stop(progress: dict) -> str | None:
    diagnostic = progress.get("diagnostic")
    blocker = progress.get("resume_blocker", "MISSING")
    parsed = safe_diagnostic(diagnostic)
    if parsed is None:
        return None
    if blocker == "ENGINE_REJECTED_OUTPUT" and (
        parsed.reason in REPAIRABLE_DIAGRAM_REASONS
        or (parsed.reason == "INVALID_WIDGET" and parsed.field in {"data", "html", "src"})
    ):
        return blocker
    if blocker is None and parsed.reason in REPAIRABLE_DIAGRAM_REASONS:
        return "CORRECTION_LIMIT"
    return None


async def _legacy_diagram_rejection(db: AsyncSession, job: Job) -> bool:
    """Prove the old failure can be replaced, without reusing any rejected markup."""
    progress = job.progress
    stop = _legacy_diagram_stop(progress)
    if (
        stop is None or job.scheduler_version != 2 or job.class_policy != "step"
        or not continuation_available(job)
        or job.state != "failed" or job.stage != "scene-content"
        or job.failure_code != "ENGINE_REJECTED_OUTPUT"
        or progress.get("request_pending") is not False
        or progress.get("local_candidate_step") is not None
        or job.plan_revision <= 0 or progress.get("scenes_completed") != job.prefix_count
    ):
        return False
    order = job.prefix_count + 1
    outline = native_diagram_outline(progress.get("plan", {}), order)
    if outline is None:
        return False
    # Historical diagnostics do not attest that the old HTML was safe. Match
    # the current settled rejection so only a fresh local explanation can proceed.
    return await one(db, """
        SELECT 1 FROM om_run_steps s
        JOIN om_run_attempts a ON a.step_id=s.id AND a.owner_id=s.owner_id AND a.job_id=s.job_id
        JOIN om_run_branches b ON b.owner_id=s.owner_id AND b.job_id=s.job_id
            AND b.branch='classroom' AND b.epoch=a.epoch
        JOIN om_run_settlements r ON r.attempt_id=a.settlement_ref AND r.grant_id=b.grant_id
        JOIN om_run_failures f ON f.job_id=s.job_id AND f.attempt_id=a.id
        WHERE s.owner_id=:owner AND s.job_id=:job AND s.plan_revision=:plan
          AND s.kind='content' AND s.scene_order=:order AND s.outline_id=:outline
          AND s.state='paused' AND s.accepted_artifact IS NULL
          AND a.state='failed' AND a.result_code='ENGINE_REJECTED_OUTPUT'
          AND a.attempt_no=(SELECT max(t.attempt_no) FROM om_run_attempts t WHERE t.step_id=s.id)
          AND NOT EXISTS (
            SELECT 1 FROM om_run_artifacts p WHERE p.step_id=s.id AND p.attempt_id=a.id
          )
          AND b.state='paused' AND b.holder IS NULL
          AND r.dispatch_state='returned' AND r.dispatched_at IS NOT NULL
          AND r.released_at IS NOT NULL AND r.settled_at IS NOT NULL
          AND r.receipt_digest IS NOT NULL
          AND r.calls=1 AND r.tokens<=r.reserved_tokens AND r.detached_at IS NULL
          AND f.branch='classroom' AND f.stage='scene-content' AND f.outcome='failed'
          AND f.error_code='ENGINE_REJECTED_OUTPUT'
          AND f.diagnostic=CAST(:diagnostic AS jsonb) AND f.stop_reason=:stop
          AND (:stop <> 'CORRECTION_LIMIT' OR f.retry_count>0)
          AND f.id=(SELECT max(x.id) FROM om_run_failures x WHERE x.attempt_id=a.id)
        LIMIT 1
    """, owner=job.user_id, job=job.id, plan=job.plan_revision, order=order,
        outline=outline, diagnostic=dumps(progress["diagnostic"]), stop=stop) is not None


async def check_step_resume(
    db: AsyncSession, job: Job, branch: Branch, *, lock: bool = False,
) -> tuple[str, int, dict] | None:
    checkpoint, _, _ = await _step_eligibility(db, job, branch, lock=lock)
    return checkpoint


async def _step_eligibility(
    db: AsyncSession, job: Job, branch: Branch, *, lock: bool,
) -> tuple[tuple[str, int, dict] | None, UUID | None, FutureOutputApproval | None]:
    """Check branch authorization and checkpoint eligibility without reserving work."""
    is_classroom = branch == "classroom"
    progress = job.progress
    handout = progress.get("handout", {})
    budget = jobs.shared_budget(job)
    order = job.prefix_count + 1
    policy = job.class_policy if is_classroom else job.handout_policy
    truncated = (
        job.failure_code == "OUTPUT_TRUNCATED"
        if is_classroom else handout.get("error") == "OUTPUT_TRUNCATED"
    )
    try:
        output, permit = await branch_output(
            db, job, branch, required=continuation_available(job), confirmed=False,
        )
    except GrantUnavailable as denied:
        raise AuthFailure(
            409, denied.code, "The authorization cannot cover this step.",
        ) from None
    except ProviderError:
        raise AuthFailure(
            409, "PROVIDER_CAPABILITY_UNAVAILABLE", "Generation capability is unavailable.",
        ) from None

    diagram_stop = _legacy_diagram_stop(progress) if is_classroom else None
    legacy_diagram = (
        diagram_stop is not None and output is not None and await _legacy_diagram_rejection(db, job)
    )
    eligible = (
        job.state == "failed"
        and (
            (progress.get("resume_blocker", "MISSING") is None and diagram_stop is None)
            or truncated or legacy_diagram
            or (continuation_available(job) and job.failure_code in {
                "TAKEOVER_LIMIT", "COURSE_COST_CONFIRMATION_REQUIRED",
            })
        )
        and not progress.get("request_pending")
        if is_classroom
        else handout.get("status") == "failed"
        and (handout.get("retry_allowed") is True or truncated)
        and not handout.get("pending")
    )
    scope = {"owner": job.user_id, "job": job.id, "branch": branch}
    blocked = (
        not eligible
        or policy not in {"limited", "step"}
        or (policy == "limited" and budget is None)
        or (not is_classroom and policy == "limited" and job.class_policy == "step")
        or (jobs.requires_procedural_skill(progress) and not procedural_skill_enabled())
    )
    if not blocked and policy == "limited" and budget is not None:
        minimum = budget["classroom_minimum_calls"] + int(not is_classroom)
        if not is_classroom and handout.get("local_candidate_step"):
            minimum = 0
        blocked = budget["remaining_calls"] < minimum or (
            minimum > 0 and budget["remaining_prompt_bytes"] == 0
        )
    branch_row = (
        None
        if blocked
        else await one(
            db,
            f"""
        SELECT b.grant_id, g.*, g.expires_at > clock_timestamp() AS current
        FROM om_run_branches b JOIN om_run_grants g ON g.id=b.grant_id
        WHERE b.owner_id=:owner AND b.job_id=:job AND b.branch=:branch AND b.state='paused'
          AND NOT EXISTS ({_COOLING})
          AND NOT g.revoked AND g.expires_at > clock_timestamp()
          AND NOT EXISTS (SELECT 1 FROM om_run_settlements r
            WHERE r.grant_id=g.id AND r.dispatch_state='unknown' AND r.settled_at IS NULL
              AND NOT (:continuation AND r.classroom_protect_until IS NOT NULL AND EXISTS (
                SELECT 1 FROM om_run_attempts a JOIN om_run_steps s ON s.id=a.step_id
                WHERE a.settlement_ref=r.attempt_id AND a.owner_id=b.owner_id AND a.job_id=b.job_id
                  AND a.state='failed' AND s.kind IN ('outline','content','actions')
              )))
        {"FOR UPDATE OF b" if lock else ""}
        """,
            **scope,
            scene=order,
            continuation=is_classroom and continuation_available(job),
        )
    )
    if branch_row is None:
        raise AuthFailure(409, "OM_RESUME_UNAVAILABLE", "Course generation cannot resume.")

    continuation = None
    if truncated:
        stage = job.stage if is_classroom else "handout"
        kind = {"outline": "outline", "scene-content": "content",
                "scene-actions": "actions", "handout": "handout"}.get(stage)
        scene = order if kind in {"content", "actions"} else 0
        branch_progress = progress if is_classroom else handout
        if (
            kind is None or (is_classroom and kind in {"content", "actions"}
                             and progress.get("scenes_completed") != job.prefix_count)
            or progress.get("plan", {}).get("issues")
        ):
            raise AuthFailure(409, "OM_RESUME_UNAVAILABLE", "Missing truncated step.")
        prior = recovery.read(branch_progress, kind, scene, job.plan_revision)
        if prior is not None:
            known = await recovery.known_truncation(
                db, owner=job.user_id, job=job.id, grant=branch_row["grant_id"],
                attempt=UUID(prior["attempt"]),
            )
            if not known:
                prior = None
        elif not progress.get("generation_output_binding"):
            prior = await recovery.legacy_checkpoint(
                db, owner=job.user_id, job=job.id, grant=branch_row["grant_id"], kind=kind,
                order=scene, revision=job.plan_revision,
            )
        if prior is None:
            raise AuthFailure(409, "OM_RESUME_UNAVAILABLE", "Missing confirmed truncation.")
        if prior["compact"]:
            try:
                possible = output is not None and output.max_output() > prior["limit"]
            except (ProviderError, OutputUnavailable):
                possible = False
            if not possible:
                raise AuthFailure(
                    409, "OM_RESUME_UNAVAILABLE", "No available output recovery.",
                )
        continuation = kind, scene, prior

    dispatch_grant = None
    if policy == "step":
        # Local candidate admission and publication remain possible at an
        # exactly consumed authorization. A fresh request must have a permit.
        branch_progress = progress if is_classroom else handout
        fresh_request = not branch_progress.get("local_candidate_step") and await one(
            db,
            """
            SELECT kind FROM om_run_steps WHERE owner_id=:owner AND job_id=:job
              AND kind IN ('outline','content','actions','handout')
              AND (kind='handout')=:handout AND state IN ('ready','paused')
              AND scene_order IN (0,:scene)
            LIMIT 1
            """,
            owner=job.user_id,
            job=job.id,
            handout=not is_classroom,
            scene=order,
        )
        needs_outline = (
            is_classroom and not progress.get("plan") and not progress.get("local_candidate_step")
        )
        if fresh_request or continuation or needs_outline:
            dispatch_grant = branch_row["grant_id"]
        try:
            if dispatch_grant is not None and output is not None:
                # The exact Node prompt is only available during the step.
                # Check identity and remaining authority here, without promising it fits.
                grant = branch_row if permit is None else permit.bounded_grant(branch_row)
                check_grant(grant, calls=1, prompt_bytes=1, tokens=1)
            elif fresh_request:
                check_grant(
                    branch_row, calls=1, prompt_bytes=1,
                    tokens=jobs.step_output_limit(progress, fresh_request["kind"], order) + 1,
                )
            else:
                check_grant(branch_row)
        except (ProviderError, OutputUnavailable):
            raise AuthFailure(
                409, "PROVIDER_CAPABILITY_UNAVAILABLE", "Generation capability is unavailable.",
            ) from None
        except GrantUnavailable as denied:
            raise AuthFailure(
                409, denied.code, "The trial authorization cannot cover this step."
            ) from None
    return continuation, dispatch_grant, permit


async def classroom_resume(
    db: AsyncSession, job: Job, *, lock: bool = False,
) -> tuple[ResumeState, tuple[str, int, dict] | None]:
    """Use the same read-only decision for the card, progress and command."""
    step = frontier(job)
    if job.state != "failed" or step is None:
        return ResumeState(step, "step_attention"), None
    if requires_loss_recovery(job):
        return await historical_resume(db, job), None
    due = job.progress.get("retry_after")
    if due and due > datetime.now(timezone.utc).timestamp():
        retry_at = datetime.fromtimestamp(due, timezone.utc)
        return ResumeState(step, "provider_cooling", retry_at), None
    from app.services.account_course_output import enabled as account_mode, rebind_candidate

    if account_mode():
        from app.services.account_course_output import JOB_BINDINGS

        if await rebind_candidate(db, job, "classroom"):
            return ResumeState(step, "authorization_required"), None
        if "classroom" not in job.progress.get(JOB_BINDINGS, {}):
            return ResumeState(step, "step_attention"), None
    if job.failure_code in {
        "TRIAL_AUTHORIZATION_UNAVAILABLE", "TRIAL_CALL_LIMIT",
        "TRIAL_INPUT_LIMIT", "TRIAL_TOKEN_LIMIT",
    }:
        return ResumeState(step, "authorization_required"), None
    try:
        checkpoint, grant, permit = await _step_eligibility(db, job, "classroom", lock=lock)
    except AuthFailure as error:
        reason = (
            "authorization_required" if error.code.startswith("TRIAL_") else
            "service_unavailable" if error.code == "PROVIDER_CAPABILITY_UNAVAILABLE" else
            "step_attention"
        )
        return ResumeState(step, reason), None
    if grant is None:
        return ResumeState(step, None), checkpoint
    state = await resume_capacity(db, job, grant)
    if state.ready and permit is not None and job.progress.get(CONFIRMATION) != permit.digest():
        state = ResumeState(step, "cost_confirmation", confirm_cost=True)
    return state, checkpoint


async def queue_step_command(
    db: AsyncSession, job: Job, branch: Branch, key: str, revision: int | None,
    *, accept_cost: bool = False, permission: UUID | None = None,
) -> bool:
    """Queue the next eligible step under the owner-scoped job lock."""
    command = await check_step_command(db, job, branch, key, revision, accept_cost=accept_cost, permission=permission)
    if command == "replayed":
        authorized = await one(
            db,
            """
            SELECT 1 FROM om_run_branches b JOIN om_run_grants g ON g.id=b.grant_id
            WHERE b.owner_id=:owner AND b.job_id=:job AND b.branch=:branch
              AND NOT g.revoked AND g.expires_at > clock_timestamp()
            """,
            owner=job.user_id,
            job=job.id,
            branch=branch,
        )
        if authorized is None:
            raise AuthFailure(409, "OM_RESUME_UNAVAILABLE", "Course generation cannot resume.")
        if "generation_output_binding" not in job.progress:
            try:
                await branch_output(db, job, branch, required=continuation_available(job))
            except (ProviderError, GrantUnavailable):
                raise AuthFailure(
                    409, "OM_RESUME_UNAVAILABLE", "Course generation cannot resume.",
                ) from None
        return False
    from app.services.account_course_output import JOB_BINDINGS, enabled as account_mode, rebind_paused

    if account_mode() and permission is None and branch not in job.progress.get(JOB_BINDINGS, {}):
        raise AuthFailure(409, "OM_RESUME_UNAVAILABLE", "Course generation cannot resume.")
    if permission is not None:
        await rebind_paused(db, job, branch, permission)
    is_classroom = branch == "classroom"
    opted_in = is_classroom and continuation_available(job)
    progress = job.progress
    loss = None
    confirmed = False
    if opted_in:
        state, continuation = await classroom_resume(db, job, lock=True)
        if not state.ready:
            raise AuthFailure(409, "OM_RESUME_UNAVAILABLE", "Course generation cannot resume.")
        if state.confirm_cost and not accept_cost:
            raise AuthFailure(409, "COURSE_COST_CONFIRMATION_REQUIRED", "Confirmation required.")
        loss = state.attempt
        confirmed = state.confirm_cost and accept_cost
    else:
        if accept_cost:
            raise AuthFailure(409, "OM_RESUME_UNAVAILABLE", "Course generation cannot resume.")
        continuation = await check_step_resume(db, job, branch, lock=True)
    handout = progress.get("handout", {})
    permit = None
    if continuation_available(job) and "generation_output_binding" not in progress:
        try:
            _, permit = await branch_output(db, job, branch, required=True, confirmed=False)
        except (ProviderError, GrantUnavailable):
            raise AuthFailure(
                409, "OM_RESUME_UNAVAILABLE", "Course generation cannot resume.",
            ) from None
        if permit is not None:
            if is_classroom:
                progress = {**progress, CONFIRMATION: permit.digest()}
            else:
                handout = {**handout, CONFIRMATION: permit.digest()}
    if continuation is not None:
        kind, scene, prior = continuation
        if is_classroom:
            progress = dict(progress)
            recovery.write(progress, kind, scene, prior)
        else:
            handout = dict(handout)
            recovery.write(handout, kind, scene, prior)
    operation = "resume" if is_classroom else "handout_retry"
    order = job.prefix_count + 1
    scope = {"owner": job.user_id, "job": job.id, "branch": branch}
    if is_classroom:
        if opted_in and (progress.get("generation_output_binding") or permit is not None):
            progress = await reset_retry_round(db, job, progress)
            progress[POLICY_KEY] = 1
            progress[RISK_AUTHORIZED_KEY] = (
                progress.get(CREATION_NOTICE_KEY) is True
                or confirmed
                or (permit is not None and job.progress.get(CONFIRMATION) == permit.digest())
            )
            if loss is not None:
                await retire_lost_attempt(db, job, loss)
                progress["request_pending"] = False
                progress["resume_blocker"] = None
        repair = progress.get("diagnostic")
        if _legacy_diagram_stop(job.progress) is not None and await _legacy_diagram_rejection(
            db, job,
        ):
            repair = None
            progress = {**progress, "diagram_explanation_order": order}
        job.state, job.failure_code = "queued", None
        job.class_rev += 1
        job.progress = {
            **progress,
            "automatic_recovery_step": None,
            "manual_attempt": True,
            "repair_code": job.progress.get("last_failure_code"),
            "repair_diagnostic": repair,
            "diagnostic": None,
        }
        if (progress.get("prefetch_failure") or {}).get("order") == order:
            job.progress = {**job.progress, "prefetch_failure": None}
    else:
        job.handout_rev += 1
        handouts.save(
            job,
            {
                **handout,
                "status": "queued",
                "error": None,
                "repair_core_mapping": handout.get("error") == "CORE_MAPPING",
                "retry_allowed": False,
                "retry_blocker": None,
                "automatic_recovery_step": None,
                "manual_attempt": True,
            },
        )

    await query(
        db,
        """
        UPDATE om_run_branches SET state='queued', pause_reason=NULL, epoch=epoch+1,
            takeovers=CASE WHEN :reset_takeovers THEN 0 ELSE takeovers END
        WHERE owner_id=:owner AND job_id=:job AND branch=:branch
    """,
        **scope,
        reset_takeovers=opted_in,
    )
    changed = await query(
        db,
        """
        UPDATE om_run_steps SET state=CASE
            WHEN kind='content' AND :replace_content THEN 'invalidated' ELSE 'ready' END
        WHERE owner_id=:owner AND job_id=:job AND (kind='handout')=:handout AND state='paused'
          AND scene_order IN (0,:scene)
        RETURNING state
    """,
        owner=job.user_id,
        job=job.id,
        handout=not is_classroom,
        scene=order,
        replace_content=is_classroom
        and progress.get("last_failure_code")
        not in {
            "GENERATION_FAILED",
            "GENERATION_TIMEOUT",
            "INTERRUPTED",
        },
    )
    if "invalidated" in changed.scalars():
        await invalidate_content_dependents(
            db, JobScope(job.user_id, job.id), job.plan_revision, order
        )
    await query(
        db,
        """
        INSERT INTO om_run_commands
          (owner_id,job_id,operation,key_digest,params_digest,request_revision,receipt)
        VALUES (:owner,:job,:op,:key,:params,:before,
                jsonb_build_object('revision', CAST(:after AS bigint)))
    """,
        owner=job.user_id,
        job=job.id,
        op=operation,
        key=document_digest(key),
        params=step_command_digest(revision, accept_cost, permission),
        before=revision,
        after=job.class_rev if is_classroom else job.handout_rev,
    )
    jobs.log_usage(db, job, operation, "accepted")
    return True


async def reset_retry_round(db: AsyncSession, job: Job, progress: dict) -> dict:
    refreshed = {**progress}
    refreshed.pop("continuation_capacity_since", None)
    refreshed.pop(OUTLINE_DEADLINE_KEY, None)
    refreshed.pop(RETRY_FLOOR_KEY, None)
    step = frontier(job)
    if step is None:
        return refreshed
    plan, scene = max(1, job.plan_revision), step.order or 0
    count = await one(db, """
        SELECT coalesce(sum(retry_count),0) AS count FROM om_run_steps
        WHERE owner_id=:owner AND job_id=:job AND plan_revision=:plan
            AND kind=:kind AND scene_order=:scene
    """, owner=job.user_id, job=job.id, plan=plan, kind=step.kind, scene=scene)
    assert count is not None
    refreshed[RETRY_FLOOR_KEY] = {
        "step": [plan, step.kind, scene],
        "count": int(count["count"]),
    }
    return refreshed


async def retire_lost_attempt(db: AsyncSession, job: Job, attempt: UUID) -> None:
    retired = await one(db, """
        UPDATE om_run_attempts SET state='failed' WHERE id=:attempt
            AND owner_id=:owner AND job_id=:job AND state='unknown'
        RETURNING step_id
    """, attempt=attempt, owner=job.user_id, job=job.id)
    if retired is None:
        raise AuthFailure(409, "COURSE_REVISION_CONFLICT", "Read the latest branch revision.")
    await query(db, "UPDATE om_run_steps SET state='ready' WHERE id=:step AND state='unknown'",
                step=retired["step_id"])
