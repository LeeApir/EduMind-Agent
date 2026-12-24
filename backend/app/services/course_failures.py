"""Write private failure evidence and emit only the correlated operational summary."""

import json
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.course_generation_job import CourseGenerationJob
from app.services import course_generation_jobs as jobs
from app.services.course_step_store import one
from app.services.handout_json import DraftError
from app.services.playback_diagnostics import PlaybackDiagnostic


async def record_failure(
    db: AsyncSession,
    job: CourseGenerationJob,
    branch: str,
    outcome: str,
    code: str,
    *,
    attempt: UUID | None = None,
    stop: str | None = None,
    diagnostic: PlaybackDiagnostic | DraftError | None = None,
    pending: int | None = None,
    reason: str | None = None,
) -> None:
    # Only validated diagnostic objects, never the rejected value or exception text.
    detail = None
    if isinstance(diagnostic, PlaybackDiagnostic):
        detail = diagnostic.model_dump(exclude_none=True)
    elif isinstance(diagnostic, DraftError):
        detail = {"reason": diagnostic.reason, "path": diagnostic.path}
        if diagnostic.offset is not None:
            detail["offset"] = diagnostic.offset
    meta = await one(
        db,
        """
        WITH target AS (
            SELECT a.id AS attempt_id,a.attempt_no,a.epoch,s.kind,s.scene_order,
                   s.revision,s.plan_revision,s.next_at,
                   (SELECT sum(r.retry_count)::int FROM om_run_steps r
                    WHERE r.job_id=s.job_id AND r.plan_revision=s.plan_revision
                      AND r.kind=s.kind AND r.scene_order=s.scene_order) AS retry_count
            FROM om_run_attempts a JOIN om_run_steps s ON s.id=a.step_id
            WHERE a.job_id=:job AND a.id=:attempt
        ), saved AS (
            INSERT INTO om_run_failures
                (job_id,branch,stage,attempt_id,outcome,error_code,reason,stop_reason,
                 retry_count,next_at,diagnostic)
            SELECT :job,:branch,:stage,t.attempt_id,:outcome,:code,:reason,:stop,
                   t.retry_count,t.next_at,
                   CAST(:detail AS jsonb)
            FROM (SELECT 1) seed LEFT JOIN target t ON true
            RETURNING id
        )
        SELECT saved.id AS failure_id,t.*,
               (extract(epoch FROM t.next_at)*1000)::bigint AS retry_at_ms
        FROM saved LEFT JOIN target t ON true
        """,
        job=job.id,
        branch=branch,
        stage="handout" if branch == "handout" else job.stage,
        attempt=attempt,
        outcome=outcome,
        code=code,
        reason=reason or code,
        stop=stop,
        detail=json.dumps(detail) if detail else None,
    )
    assert meta is not None
    summary = dict(meta)
    if attempt is not None:
        summary["attempt_id"] = str(attempt)
    summary.update(stop_reason=stop, error_code=code, pending_count=pending)
    jobs.log_usage(db, job, branch, outcome, reason or code, step=summary)
