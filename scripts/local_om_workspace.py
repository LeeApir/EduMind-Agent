"""Retain the original workspace discovery and historical ownership transfer helper."""

import json
import subprocess
from urllib.parse import quote
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_database_url
from app.models.free_course import FreeCourse
from app.models.course_generation_job import CourseGenerationJob
from app.services.course_trial_publication import LIVE_REUSE

WORKSPACE_DATABASE = LIVE_REUSE["head"].database
WORKSPACE_PORT = 15432


def require_local_workspace_database() -> None:
    value = make_url(get_database_url())
    if (
        value.drivername != "postgresql+asyncpg"
        or value.host != "127.0.0.1"
        or value.port != WORKSPACE_PORT
        or value.database != WORKSPACE_DATABASE
    ):
        raise RuntimeError("The local learning workspace database is required.")


def local_workspace_database_url() -> str:
    """Discover only the active Compose workspace database on loopback."""
    info = json.loads(subprocess.check_output(
        ["docker", "inspect", "edumind-postgres"], text=True, timeout=10,
    ))[0]
    labels = info["Config"].get("Labels") or {}
    ports = info["NetworkSettings"]["Ports"].get("5432/tcp")
    if (
        labels.get("com.docker.compose.project") != "edumind"
        or labels.get("com.docker.compose.service") != "postgres"
        or ports != [{"HostIp": "127.0.0.1", "HostPort": str(WORKSPACE_PORT)}]
    ):
        raise RuntimeError("Expected the edumind Compose PostgreSQL on loopback.")
    settings = dict(line.split("=", 1) for line in info["Config"]["Env"] if "=" in line)
    if settings.get("POSTGRES_DB") != WORKSPACE_DATABASE:
        raise RuntimeError("Compose PostgreSQL does not contain the configured learning workspace.")
    user, password = (quote(settings[key], safe="") for key in ("POSTGRES_USER", "POSTGRES_PASSWORD"))
    return f"postgresql+asyncpg://{user}:{password}@127.0.0.1:{WORKSPACE_PORT}/{WORKSPACE_DATABASE}"


async def merge_saved_om_courses(
    db: AsyncSession, owner_course: UUID, course_ids: list[UUID], *, apply: bool
) -> dict:
    if owner_course not in course_ids or len(set(course_ids)) != len(course_ids):
        raise ValueError("Supply distinct course IDs, including the anchor course.")
    rows = (
        await db.execute(
            select(CourseGenerationJob, FreeCourse)
            .join(FreeCourse, FreeCourse.id == CourseGenerationJob.course_id)
            .where(CourseGenerationJob.course_id.in_(course_ids))
            .order_by(CourseGenerationJob.course_id)
            .with_for_update(of=(CourseGenerationJob, FreeCourse))
        )
    ).all()
    if len(rows) != len(course_ids) or any(
        job.state != "succeeded" or job.published_course_id != course.id
        or job.user_id != course.user_id or course.generated_classroom is None
        or course.head_version_id is not None
        for job, course in rows
    ):
        raise ValueError("Every selected course must have a matching completed OM job.")
    owner = next(course.user_id for _, course in rows if course.id == owner_course)
    changes = [
        {"course_id": str(course.id), "job_id": str(job.id), "previous_owner": str(job.user_id)}
        for job, course in rows if course.user_id != owner
    ]
    if apply and changes:
        await db.execute(text("""
            INSERT INTO om_course_owner_transfers (
                course_id, job_id, previous_owner_id, new_owner_id
            ) VALUES (:course, :job, :previous_owner, :new_owner)
        """), [
            {"course": UUID(item["course_id"]), "job": UUID(item["job_id"]),
             "previous_owner": UUID(item["previous_owner"]), "new_owner": owner}
            for item in changes
        ])
        # Both sides of the immediate composite FK move in one statement.
        updated = await db.scalars(
            text("""
                WITH moved_courses AS (
                    UPDATE free_courses SET user_id = :owner
                    WHERE id = ANY(CAST(:ids AS uuid[])) AND user_id <> :owner
                    RETURNING id
                )
                UPDATE om_course_jobs SET user_id = :owner
                WHERE course_id IN (SELECT id FROM moved_courses)
                RETURNING course_id
            """),
            {"owner": owner, "ids": course_ids},
        )
        if {str(cid) for cid in updated} != {item["course_id"] for item in changes}:
            raise ValueError("The selected courses and generation jobs did not move together.")
    return {"owner": str(owner), "course_count": len(rows), "changes": changes}


if __name__ == "__main__":
    raise SystemExit("Fixed identity setup retired. See README and ADR0072.")
