"""Assign explicit saved OM courses to one owner in the loopback workspace."""

import argparse
import asyncio
import json
import subprocess
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote
from uuid import UUID

from fastapi import FastAPI
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.database import create_database_engine, get_database_url
from app.models.auth import User
from app.models.free_course import FreeCourse
from app.models.course_generation_job import CourseGenerationJob
from app.services.course_trial_publication import LIVE_REUSE

OWNER_FILE = Path(__file__).resolve().parents[1] / "tmp/local-dev/local-owner-id"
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


def enable_on_loopback(app: FastAPI) -> None:
    """Load the persisted owner in the dedicated loopback launcher only."""
    if OWNER_FILE.is_file():
        require_local_workspace_database()
        app.state.local_workspace_owner = UUID(OWNER_FILE.read_text().strip())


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


async def run(owner_course: UUID, course_ids: list[UUID], *, apply: bool) -> dict:
    require_local_workspace_database()
    engine = create_database_engine()
    try:
        async with async_sessionmaker(engine).begin() as db:
            result = await merge_saved_om_courses(db, owner_course, course_ids, apply=apply)
            owner = await db.get(User, UUID(result["owner"]))
            if owner is None or not owner.is_guest:
                raise ValueError("The selected anchor must have a local guest owner.")
            if OWNER_FILE.exists() and OWNER_FILE.read_text().strip() != result["owner"]:
                raise ValueError("The workspace already has a different fixed owner.")
        if apply:
            OWNER_FILE.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(mode="w", dir=OWNER_FILE.parent, delete=False) as staged:
                temporary = Path(staged.name)
                try:
                    staged.write(result["owner"] + "\n")
                    staged.close()
                    temporary.replace(OWNER_FILE)
                finally:
                    temporary.unlink(missing_ok=True)
        return result
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner-course", required=True, type=UUID)
    parser.add_argument("--apply", action="store_true", help="Move selected rows and set owner.")
    parser.add_argument("courses", nargs="+", type=UUID)
    args = parser.parse_args()
    result = asyncio.run(run(args.owner_course, args.courses, apply=args.apply))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
