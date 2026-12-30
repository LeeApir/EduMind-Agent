"""Local checkpoint written in the same transaction as the complete classroom."""

from typing import Any
from uuid import UUID

from sqlalchemy import Boolean, Column, ForeignKey, String, Table, Uuid, false
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import Base
from app.services.course_step_store import document_digest

topic_manifests = Table(
    "basic_quiz_topic_manifests",
    Base.metadata,
    Column(
        "course_id", Uuid(), ForeignKey("free_courses.id", ondelete="CASCADE"), primary_key=True
    ),
    Column("course_version", String(64), primary_key=True),
    Column("manifest", JSONB(none_as_null=True)),
    Column("auto_prepare", Boolean(), nullable=False, server_default=false()),
    Column("product_auto_prepare", Boolean(), nullable=False, server_default=false()),
)


def course_version(course_id: UUID, goal: str, classroom: dict[str, Any]) -> str:
    # OM publishes a complete course once per course ID, with identical replay only.
    # Neither the mutable handout nor the current owner determines the teaching version.
    return document_digest(
        {
            "schema": "om-course-topics-v1",
            "publication": str(course_id),
            "goal": goal,
            "classroom": classroom,
        }
    )


async def notify_topic_publication(
    db: AsyncSession,
    course_id: UUID,
    goal: str,
    classroom: dict[str, Any],
    *,
    auto_prepare: bool = False,
) -> None:
    # Older single-scene records can still be saved by their own workflow.
    if "scenes" in classroom:
        await db.execute(
            insert(topic_manifests)
            .values(
                course_id=course_id,
                course_version=course_version(course_id, goal, classroom),
                auto_prepare=auto_prepare,
                product_auto_prepare=auto_prepare,
            )
            .on_conflict_do_nothing()
        )
