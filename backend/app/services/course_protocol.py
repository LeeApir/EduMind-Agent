"""Version negotiation and command replay for generated course branches."""

from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthFailure
from app.models.course_generation_job import CourseGenerationJob
from app.services.course_step_store import document_digest, one

Branch = Literal["classroom", "handout"]


def require_protocol(version: int, supplied: str | None) -> None:
    if supplied not in {None, "1", "2"} or (version == 2 and supplied != "2"):
        raise AuthFailure(409, "CLIENT_UPGRADE_REQUIRED", "Reload with the current course client.")


async def check_step_command(
    db: AsyncSession,
    job: CourseGenerationJob,
    branch: Branch,
    key: str,
    revision: int | None,
) -> str:
    """Caller holds the owner-scoped job lock. Replay precedes revision checks."""
    operation = "resume" if branch == "classroom" else "handout_retry"
    key_digest = document_digest(key)
    existing = await one(
        db,
        """
        SELECT params_digest, request_revision FROM om_run_commands
        WHERE owner_id = :owner AND job_id = :job AND operation = :operation AND key_digest = :key
        """,
        owner=job.user_id,
        job=job.id,
        operation=operation,
        key=key_digest,
    )
    parameters = document_digest({"revision": revision})
    if existing is not None:
        if existing["request_revision"] == revision and existing["params_digest"] == parameters:
            return "replayed"
        raise AuthFailure(409, "IDEMPOTENCY_CONFLICT", "The command key has already been used.")
    latest = job.class_rev if branch == "classroom" else job.handout_rev
    if revision is None or revision != latest:
        raise AuthFailure(409, "COURSE_REVISION_CONFLICT", "Read the latest branch revision.")
    return "new"
