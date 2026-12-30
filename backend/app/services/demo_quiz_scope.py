"""Explicit, file-gated scope for the local continuation-only quiz deployment."""

import json
import re
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.basic_quiz_preparation import authorized_stage
from app.services.course_step_settlement import GrantUnavailable, check_grant
from app.services.course_step_store import one
from app.services.demo_home import DemoHome

_QUIZ_WRITE = re.compile(
    r"/api/courses/(?P<course>[0-9a-f-]{36})/basic-quiz/(?P<action>prepare|draft|submissions)"
)

# Selection and recovery are limited to work resulting from an actual manual receipt.
# The query must alias the preparation as p.
MANUAL_SCOPE_SQL = """
    AND p.owner_id=:demo_owner AND p.course_version=
        (CAST(:demo_versions AS jsonb)->>CAST(p.course_id AS text))
    AND EXISTS (
        SELECT 1 FROM basic_quiz_prepare_receipts d
        WHERE d.owner_id=p.owner_id AND d.course_id=p.course_id
          AND d.course_version=p.course_version AND d.generation=p.generation
    )
"""


@dataclass(frozen=True)
class DemoQuizScope:
    owner: UUID
    versions: dict[UUID, str | None]
    enable_file: Path
    route_ready: Callable[[], bool] | None = None
    home: DemoHome | None = None

    @classmethod
    def load(cls, path: Path) -> "DemoQuizScope":
        if not path.is_absolute() or path.is_symlink() or not path.is_file():
            raise ValueError("A private local quiz scope file is required")
        mode = path.stat()
        if mode.st_mode & (stat.S_IRWXG | stat.S_IRWXO) or mode.st_size > 4096:
            raise ValueError("The quiz scope file must be private and bounded")
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or set(raw) != {"owner", "courses"}:
            raise ValueError("Invalid local quiz scope")
        courses = raw["courses"]
        if not isinstance(courses, dict) or len(courses) != 3:
            raise ValueError("The local quiz scope requires exactly three courses")
        versions = {UUID(course): version for course, version in courses.items()}
        if len(versions) != 3 or any(
            version is not None and (
                not isinstance(version, str) or not re.fullmatch("[0-9a-f]{64}", version)
            )
            for version in versions.values()
        ):
            raise ValueError("Invalid quiz course version")
        return cls(UUID(raw["owner"]), versions, path.with_suffix(".enabled"))

    def enabled(self) -> bool:
        return (
            self.enable_file.is_file() and not self.enable_file.is_symlink()
            and (self.route_ready is None or self.route_ready())
        )

    def permits(self, owner: UUID, course: UUID, version: str) -> bool:
        return self.owner == owner and self.versions.get(course) == version

    async def permits_course(self, db, owner, course, version):
        return self.permits(owner, course, version) or bool(
            self.home and course not in self.versions
            and await self.home.owns(db, owner, course, version)
        )

    async def permits_home_path(self, request: Request) -> bool:
        if self.home is None:
            return False
        match = _QUIZ_WRITE.fullmatch(request.url.path)
        if not match:
            return await self.home.permits_local_write(request)
        if request.method != ("PUT" if match["action"] == "draft" else "POST"):
            return False
        try:
            course = UUID(match["course"])
        except ValueError:
            return False
        async with request.state.database_runtime.factory() as db:
            if match["action"] in {"draft", "submissions"}:
                # Route only owned papers. The API verifies the signed-in owner,
                # current version and exact paper again in the write transaction.
                return await one(db, """
                    SELECT 1 FROM free_courses c
                    JOIN basic_quiz_papers p ON p.course_id = c.id
                    WHERE c.user_id = :owner AND c.id = :course
                      AND c.om_classroom IS NOT NULL
                    LIMIT 1
                """, owner=self.owner, course=course) is not None
            return course not in self.versions and await self.home.owns(db, self.owner, course)

    def permits_path(self, request: Request) -> bool:
        match = _QUIZ_WRITE.fullmatch(request.url.path)
        if not match:
            return False
        try:
            course = UUID(match["course"])
        except ValueError:
            return False
        action = match["action"]
        return self.versions.get(course) is not None and (
            (request.method == "PUT" and action == "draft")
            or (request.method == "POST" and action in {"prepare", "submissions"})
        )

    def selection(self) -> str:
        if self.home is None:
            return MANUAL_SCOPE_SQL
        return """
            AND p.owner_id=:demo_owner AND (
                (p.course_version=(CAST(:demo_versions AS jsonb)->>CAST(p.course_id AS text))
                  AND EXISTS (SELECT 1 FROM basic_quiz_prepare_receipts d
                    WHERE d.owner_id=p.owner_id AND d.course_id=p.course_id
                      AND d.course_version=p.course_version AND d.generation=p.generation))
                OR EXISTS (
                    SELECT 1 FROM om_course_jobs j JOIN basic_quiz_topic_manifests m
                      ON m.course_id=j.published_course_id AND m.course_version=p.course_version
                    WHERE j.user_id=p.owner_id AND j.course_id=p.course_id
                      AND j.progress->>'demo_home'=:home_binding AND j.state='succeeded'
                      AND m.product_auto_prepare AND (p.generation=1 OR EXISTS (
                          SELECT 1 FROM basic_quiz_prepare_receipts d
                          WHERE d.owner_id=p.owner_id AND d.course_id=p.course_id
                            AND d.course_version=p.course_version AND d.generation=p.generation))
                )
            )
        """

    def sql_params(self) -> dict[str, object]:
        return {
            "demo_owner": self.owner,
            **({"home_binding": self.home.binding()} if self.home else {}),
            "demo_versions": json.dumps({str(course): version
                                         for course, version in self.versions.items()}),
        }

    async def can_prepare(
        self, db: AsyncSession, owner: UUID, course: UUID, version: str, stage: str,
        *, lock: bool = False,
    ) -> bool:
        if not self.enabled() or not await self.permits_course(db, owner, course, version):
            return False
        if course not in self.versions and (
            not self.home or not await self.home.active_course(db, course)
        ):
            return False
        # Questions and independent audit both require their own explicit grants.
        stages = ("topics", "questions", "review") if stage == "topics" else (
            ("questions", "review") if stage == "questions" else ("review",)
        )
        try:
            for step in stages:
                grant = await authorized_stage(db, owner, course, version, step, lock=lock)
                if grant is None or grant["authorization_kind"] != "trial":
                    return False
                check_grant(grant, calls=1, prompt_bytes=1, tokens=1)
        except GrantUnavailable:
            return False
        return True
