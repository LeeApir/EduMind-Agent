"""Persistent jobs for private course generation."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.auth import Base
from app.models.free_course import Identity


class CourseGenerationJob(Identity, Base):
    # Retain the established database table and constraint names.
    __tablename__ = "om_course_jobs"
    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_om_job_owner_id"),
        UniqueConstraint("user_id", "idempotency_key", name="uq_om_course_job_request"),
        ForeignKeyConstraint(
            ["user_id", "published_course_id"],
            ["free_courses.user_id", "free_courses.id"],
            ondelete="CASCADE",
            name="fk_om_course_job_publication",
        ),
        CheckConstraint("length(btrim(goal)) BETWEEN 1 AND 4000", name="ck_om_course_job_goal"),
        CheckConstraint("jsonb_typeof(progress) = 'object'", name="ck_om_course_job_progress"),
        CheckConstraint(
            "state IN ('queued','running','succeeded','failed')"
            " AND (state = 'running') = (deadline_at IS NOT NULL)"
            " AND (state = 'failed') = (failure_code IS NOT NULL)"
            " AND (state = 'succeeded') = (published_course_id IS NOT NULL)"
            " AND (published_course_id IS NULL OR published_course_id = course_id)",
            name="ck_om_course_job_state",
        ),
        Index("ix_om_course_jobs_queue", "state", "created_at", "id"),
    )

    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    course_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, unique=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    goal: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(String(16), server_default="queued", nullable=False)
    stage: Mapped[str | None] = mapped_column(String(24))
    failure_code: Mapped[str | None] = mapped_column(String(64))
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    published_course_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    progress: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    scheduler_version: Mapped[int] = mapped_column(SmallInteger, server_default="1")
    handout_scheduler_version: Mapped[int] = mapped_column(SmallInteger, server_default="1")
    class_policy: Mapped[str | None] = mapped_column(Text)
    handout_policy: Mapped[str | None] = mapped_column(Text)
    plan_revision: Mapped[int] = mapped_column(Integer, server_default="0")
    prefix_count: Mapped[int] = mapped_column(Integer, server_default="0")
    class_rev: Mapped[int] = mapped_column(BigInteger, server_default="0")
    handout_rev: Mapped[int] = mapped_column(BigInteger, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
