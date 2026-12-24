"""Owner-scoped manual commands for step runs."""

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthFailure
from app.core.product_mode import procedural_skill_enabled
from app.models.course_generation_job import CourseGenerationJob as Job
from app.services import course_generation_jobs as jobs
from app.services import course_handouts as handouts
from app.services.course_protocol import Branch, check_step_command
from app.services.course_step_settlement import GrantUnavailable, check_grant
from app.services.course_step_store import (
    JobScope,
    document_digest,
    invalidate_content_dependents,
    one,
    query,
)
from app.services.provider_gateway import P0_DEFAULT_MAX_OUTPUT_TOKENS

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


async def queue_step_command(
    db: AsyncSession, job: Job, branch: Branch, key: str, revision: int | None
) -> bool:
    """Queue one additional safe attempt under the owner-scoped job lock."""
    if await check_step_command(db, job, branch, key, revision) == "replayed":
        return False
    is_classroom = branch == "classroom"
    progress = job.progress
    handout = progress.get("handout", {})
    budget = jobs.shared_budget(job)
    operation = "resume" if is_classroom else "handout_retry"
    order = job.prefix_count + 1
    policy = job.class_policy if is_classroom else job.handout_policy
    eligible = (
        job.state == "failed"
        and "resume_blocker" in progress
        and progress["resume_blocker"] is None
        and not progress.get("request_pending")
        if is_classroom
        else handout.get("status") == "failed"
        and handout.get("retry_allowed") is True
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
            WHERE r.grant_id=g.id AND r.dispatch_state='unknown' AND r.settled_at IS NULL)
        FOR UPDATE OF b
        """,
            **scope,
            scene=order,
        )
    )
    if branch_row is None:
        raise AuthFailure(409, "OM_RESUME_UNAVAILABLE", "Course generation cannot resume.")

    if policy == "step":
        # Local candidate admission and publication remain possible at an
        # exactly consumed authorization. A fresh request must have a permit.
        branch_progress = progress if is_classroom else handout
        fresh_request = not branch_progress.get("local_candidate_step") and await one(
            db,
            """
            SELECT 1 FROM om_run_steps WHERE owner_id=:owner AND job_id=:job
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
        try:
            if fresh_request:
                check_grant(
                    branch_row, calls=1, prompt_bytes=1, tokens=P0_DEFAULT_MAX_OUTPUT_TOKENS + 1
                )
            else:
                check_grant(branch_row)
        except GrantUnavailable as denied:
            raise AuthFailure(
                409, denied.code, "The trial authorization cannot cover this step."
            ) from None

    if is_classroom:
        job.state, job.failure_code = "queued", None
        job.class_rev += 1
        job.progress = {
            **progress,
            "manual_attempt": True,
            "repair_code": job.progress.get("last_failure_code"),
            "repair_diagnostic": progress.get("diagnostic"),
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
                "retry_allowed": False,
                "retry_blocker": None,
                "manual_attempt": True,
            },
        )

    await query(
        db,
        """
        UPDATE om_run_branches SET state='queued', pause_reason=NULL, epoch=epoch+1
        WHERE owner_id=:owner AND job_id=:job AND branch=:branch
    """,
        **scope,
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
        params=document_digest({"revision": revision}),
        before=revision,
        after=job.class_rev if is_classroom else job.handout_rev,
    )
    jobs.log_usage(db, job, operation, "accepted")
    return True
