"""Shared immutable attribution references. Callers verify source authorization first."""

from dataclasses import asdict, dataclass
from typing import Any, Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.course_step_store import StepConflict, document_bytes, document_digest, one, query

AnnotationSource = Literal["basic_quiz", "variant", "personalized", "interaction"]


@dataclass(frozen=True)
class AnnotationKey:
    owner_id: UUID
    course_id: UUID
    course_version: str
    source: AnnotationSource
    source_id: UUID
    question_id: str
    question_version: int


_SCOPE = """
    owner_id=:owner_id AND course_id=:course_id AND course_version=:course_version
    AND source=:source AND source_id=:source_id AND question_id=:question_id
    AND question_version=:question_version
"""


async def read_annotations(
    db: AsyncSession, key: AnnotationKey, frozen_scoring: Any
) -> list[dict[str, Any]]:
    return await read_annotation_binding(db, key, frozen_scoring) or []


async def read_annotation_binding(
    db: AsyncSession, key: AnnotationKey, frozen_scoring: Any,
) -> list[dict[str, Any]] | None:
    """Only an absent row permits topic-only evidence. A conflicting row supplies no marks."""
    row = await one(db, f"""
        SELECT scoring_digest,attributions FROM mastery_question_annotations WHERE {_SCOPE}
    """, **asdict(key))
    if row is None:
        return None
    if row["scoring_digest"] != document_digest(frozen_scoring):
        return []
    return list(row["attributions"])


async def save_annotations(
    db: AsyncSession, key: AnnotationKey, frozen_scoring: Any, attributions: list[dict[str, Any]]
) -> None:
    """Persist audited metadata with the exact caller-owned scoring record."""
    if not attributions:
        return
    result = await query(db, """
        INSERT INTO mastery_question_annotations
          (owner_id,course_id,course_version,source,source_id,question_id,question_version,
            scoring_digest,attributions)
        VALUES (:owner_id,:course_id,:course_version,:source,:source_id,:question_id,
                :question_version,:digest,CAST(:attributions AS jsonb))
        ON CONFLICT DO NOTHING
    """, **asdict(key), digest=document_digest(frozen_scoring),
        attributions=document_bytes(attributions).decode())
    if not result.rowcount and await read_annotations(db, key, frozen_scoring) != attributions:
        raise StepConflict("Conflicting reviewed question annotations")
