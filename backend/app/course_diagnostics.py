"""Read one course's scheduler evidence using the server database configuration."""

import argparse
import asyncio
import json
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import create_database_engine
from app.services.course_step_store import one


async def history(db: AsyncSession, course: UUID) -> dict[str, object] | None:
    # One snapshot. No progress, prompt, candidate, provider payload or owner identifiers.
    result = await one(
        db,
        """
        SELECT j.course_id,j.id AS job_id,
          (SELECT jsonb_object_agg(branch,jsonb_build_object(
              'state',state,'pause_reason',pause_reason))
           FROM om_run_branches WHERE job_id=j.id) AS branches,
          (SELECT jsonb_agg(jsonb_build_object(
              'attempt_id',a.id,'started_at',a.created_at,'finished_at',a.finished_at,
              'kind',s.kind,'scene_order',s.scene_order,'plan_revision',s.plan_revision,
              'revision',s.revision,'epoch',a.epoch,'attempt_no',a.attempt_no,
              'state',a.state,'result_code',a.result_code)
              ORDER BY a.created_at,a.id)
           FROM om_run_attempts a JOIN om_run_steps s ON s.id=a.step_id
           WHERE a.job_id=j.id) AS attempts,
          (SELECT jsonb_agg(jsonb_build_object(
              'failure_id',f.id,'time',f.occurred_at,'branch',f.branch,
              'stage',f.stage,'attempt_id',f.attempt_id,
              'scene_order',s.scene_order,'kind',s.kind,'attempt_no',a.attempt_no,
              'outcome',f.outcome,'error_code',f.error_code,'reason',f.reason,
              'stop_reason',f.stop_reason,
              'retry_count',f.retry_count,'next_at',f.next_at,'diagnostic',f.diagnostic)
              ORDER BY f.id)
           FROM om_run_failures f LEFT JOIN om_run_attempts a ON a.id=f.attempt_id
             AND a.job_id=f.job_id LEFT JOIN om_run_steps s ON s.id=a.step_id
           WHERE f.job_id=j.id) AS failures
        FROM om_course_jobs j WHERE j.course_id=:course
        """,
        course=course,
    )
    return dict(result) if result else None


async def main(course: UUID) -> None:
    engine = create_database_engine()
    try:
        async with AsyncSession(engine) as db:
            report = await history(db, course)
            if report is None:
                raise SystemExit("Course job not found")
            print(json.dumps(report, ensure_ascii=False, default=str, indent=2))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("course_id", type=UUID)
    asyncio.run(main(parser.parse_args().course_id))
