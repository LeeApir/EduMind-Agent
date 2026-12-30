"""Opt-in, finite authorization for new courses on the local demo launcher."""

import logging
import re
from datetime import UTC, datetime
from os import getenv
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import RowMapping
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthFailure, resolve
from app.core.product_mode import course_generation_enabled
from app.models.course_generation_job import CourseGenerationJob as Job
from app.services.basic_quiz_preparation import enqueue_preparation, grant_quiz_stage
from app.services.course_future_output import approvals
from app.services.course_output import require_course_output, require_practice_output
from app.services.course_runtime import active_control, attach_new_step_job
from app.services.course_step_settlement import GrantUnavailable, check_grant
from app.services.course_step_store import document_digest, one, query
from app.services.course_topics import read_topic_work
from app.services.free_course_snapshots import SnapshotError
from app.services.generation_output_policy import OutputProtocol
from app.services.provider_gateway import ProviderError


# Match both verb and full path. In particular, answering an existing exercise
# must never authorize requesting or resuming generation on the same resource.
_ID = r"[0-9a-f-]{36}"
_LOCAL_WRITES = {
    "PATCH": (re.compile(rf"/api/course-library/(?:courses|folders)/{_ID}"),),
    "DELETE": (re.compile(rf"/api/course-library/folders/{_ID}"),),
    "POST": (
        re.compile(r"/api/course-library/folders"),
        re.compile(
            rf"/api/courses/{_ID}/basic-quiz/submissions/{_ID}/items/[^/]+/"
            r"(?:bookmark|variant/answer)"
        ),
        re.compile(rf"/api/mistakes/{_ID}/[^/]+/(?:original|variant)/(?:redo|mark)"),
        re.compile(rf"/api/mistakes/personalized/{_ID}/(?:redo|mark)"),
        re.compile(
            rf"/api/courses/{_ID}/personalized-practice/{_ID}/(?:answer|bookmark|abandon)"
        ),
        re.compile(rf"/api/free-courses/{_ID}/(?:attempts|feedback)"),
    ),
}


class Limit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    call_limit: int = Field(gt=0, le=2**31 - 1)
    byte_limit: int = Field(gt=0, le=2**63 - 1)
    token_limit: int = Field(gt=0, le=2**63 - 1)


class HomePermit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    owner: UUID
    approval_id: UUID
    course_limit: int = Field(gt=0, le=2**31 - 1)
    expires_at: AwareDatetime
    output: str = Field(pattern="^[0-9a-f]{64}$")
    classroom: Limit
    topics: Limit
    questions: Limit
    review: Limit


class DemoHome:
    def __init__(self, path: Path, owner: UUID, enabled: Path, model: str):
        self.path = path
        self.owner = owner
        self.enabled = enabled
        self.model = model

    def permit(self) -> HomePermit | None:
        if (
            not course_generation_enabled()
            or getenv("EDUMIND_OM_SCHEDULER") != "step"
            or getenv("EDUMIND_OM_CLASSROOM_CONTINUATION") != "1"
        ):
            return None
        try:
            if any(
                not f.is_file() or f.is_symlink()
                for f in (
                    self.enabled,
                    self.path,
                    self.path.with_suffix(".enabled"),
                    self.path.with_name("scope.enabled"),
                )
            ):
                return None
            if self.path.stat().st_mode & 0o077 or self.path.stat().st_size > 4096:
                return None
            permit = HomePermit.model_validate_json(self.path.read_bytes())
            profile, protocol = require_practice_output()
            route = profile.routes[protocol]
            text = require_course_output(OutputProtocol.RESPONSES)
            if (
                permit.owner == self.owner
                and permit.expires_at > datetime.now(UTC)
                and protocol == OutputProtocol.RESPONSES
                and route.provider == "deepseek"
                and route.model == self.model == "deepseek-flash"
                and profile.responses_approval == permit.output
                and text.routes.get(OutputProtocol.RESPONSES) == route
                and all(entry.output == text.responses_approval for entry in approvals())
            ):
                return permit
        except (OSError, ProviderError, ValidationError):
            pass
        return None

    def binding(self) -> str | None:
        permit = self.permit()
        return document_digest(permit.model_dump(mode="json")) if permit else None

    async def permits_local_write(self, request: Request) -> bool:
        """Authorize the demo account independently of the provider permit."""
        routes = _LOCAL_WRITES.get(request.method, ())
        if not any(route.fullmatch(request.url.path) for route in routes):
            return False
        try:
            async with request.state.database_runtime.factory() as db:
                current = await resolve(request, db)
                return bool(
                    current and current.user.kind == "account" and current.user.id == self.owner
                )
        except (AuthFailure, SQLAlchemyError):
            return False

    async def available(self, request: Request, *, creating: bool = False) -> bool:
        permit = self.permit()
        if not permit:
            return False
        try:
            async with request.state.database_runtime.factory() as db:
                current = await resolve(request, db)
                return bool(
                    current
                    and current.user.kind == "account"
                    and current.user.id == self.owner
                    and await active_control(db)
                    and (not creating or await self.has_room(db, permit))
                )
        except (AuthFailure, SQLAlchemyError):
            return False

    async def has_room(self, db: AsyncSession, permit: HomePermit) -> bool:
        row = await one(
            db,
            """
            SELECT count(*) AS total FROM om_course_jobs
            WHERE user_id=:owner AND progress->>'demo_home_approval'=:approval
        """,
            owner=self.owner,
            approval=str(permit.approval_id),
        )
        return row["total"] < permit.course_limit

    async def attach(self, db: AsyncSession, job: Job) -> None:
        permit = self.permit()
        if not permit or job.user_id != self.owner or job.progress.get("task_engine_mode"):
            raise AuthFailure(409, "OM_GENERATION_DISABLED", "Home generation is unavailable.")
        # Serialize admission across browser windows and processes without changing replay.
        await query(
            db,
            "SELECT pg_advisory_xact_lock(hashtextextended(:approval, 184))",
            approval=str(permit.approval_id),
        )
        if not await self.has_room(db, permit):
            raise AuthFailure(409, "OM_GENERATION_DISABLED", "Home generation is unavailable.")
        grant = uuid4()
        await query(
            db,
            """
            INSERT INTO om_run_grants(id,expires_at,call_limit,byte_limit,token_limit)
            VALUES (:grant,:expires,:call_limit,:byte_limit,:token_limit)
        """,
            grant=grant,
            expires=permit.expires_at,
            **permit.classroom.model_dump(),
        )
        await attach_new_step_job(db, job, grant=grant)
        job.progress = {
            **job.progress,
            "demo_home": document_digest(permit.model_dump(mode="json")),
            "demo_home_approval": str(permit.approval_id),
        }

    async def owns(
        self, db: AsyncSession, owner: UUID, course: UUID, version: str | None = None
    ) -> bool:
        if owner != self.owner:
            return False
        return bool(
            await one(
                db,
                """
            SELECT 1 FROM om_course_jobs j
            WHERE j.user_id=:owner AND j.course_id=:course AND j.scheduler_version=2
              AND j.progress->>'demo_home' IS NOT NULL
              AND (CAST(:version AS text) IS NULL OR (j.published_course_id=:course AND EXISTS (
                SELECT 1 FROM basic_quiz_topic_manifests m
                WHERE m.course_id=:course AND m.course_version=:version AND m.product_auto_prepare
              )))
        """,
                owner=owner,
                course=course,
                version=version,
            )
        )

    async def active_course(self, db: AsyncSession, course: UUID) -> bool:
        binding = self.binding()
        return bool(
            binding
            and await one(
                db,
                """
            SELECT 1 FROM om_course_jobs j JOIN om_runtime_jobs r
              ON r.owner_id=j.user_id AND r.job_id=j.id
            JOIN om_run_grants g ON g.id=r.grant_id
            WHERE j.user_id=:owner AND j.course_id=:course AND j.progress->>'demo_home'=:binding
              AND g.authorization_kind='trial' AND NOT g.revoked AND g.expires_at>clock_timestamp()
        """,
                owner=self.owner,
                course=course,
                binding=binding,
            )
        )

    async def publish(self, save, db, owner, course, goal, result, **kwargs):
        # The original launcher disables automatic enrollment for ALL old courses.
        permit = self.permit()
        automatic = bool(permit and owner == self.owner and await self.active_course(db, course))
        kwargs["prepare_quiz"] = automatic
        await save(db, owner, course, goal, result, **kwargs)
        if not automatic:
            return
        # A failed auxiliary enrollment must never roll back the completed classroom.
        try:
            async with db.begin_nested():
                work = await read_topic_work(db, owner, course)
                for stage in ("topics", "questions", "review"):
                    await grant_quiz_stage(
                        db,
                        owner,
                        course,
                        work.source.version,
                        stage,
                        expires_at=permit.expires_at,
                        **getattr(permit, stage).model_dump(),
                    )
                await enqueue_preparation(db, owner, work, 0)
        except (GrantUnavailable, SnapshotError, ValidationError, SQLAlchemyError) as error:
            logging.warning("Demo quiz enrollment skipped (%s)", type(error).__name__)

    async def authorize_send(self, db: AsyncSession, job: Job, receipt: RowMapping) -> None:
        binding = self.binding()
        if not binding or job.user_id != self.owner or job.progress.get("demo_home") != binding:
            raise GrantUnavailable("TRIAL_AUTHORIZATION_UNAVAILABLE")
        grant = await one(
            db,
            """
            SELECT g.*,g.expires_at>clock_timestamp() AS current
            FROM om_runtime_jobs r JOIN om_run_grants g ON g.id=r.grant_id
            JOIN om_run_branches b ON b.job_id=r.job_id AND b.owner_id=r.owner_id
            JOIN users u ON u.id=r.owner_id AND u.kind='account'
            WHERE r.job_id=:job AND r.owner_id=:owner AND b.branch=:branch
              AND b.grant_id=g.id AND g.id=:grant AND g.authorization_kind='trial'
        """,
            job=job.id,
            owner=self.owner,
            grant=receipt["grant_id"],
            branch="handout" if receipt["kind"] == "handout" else "classroom",
        )
        check_grant(grant)
