"""Related attempt locators from checked submissions and their persisted redo rows."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, TypeAlias
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.course_mastery_evidence import SourceAttempt
from app.services.course_step_store import document_digest, query
from app.services.course_topics import TopicWork

AttemptOrder: TypeAlias = tuple[float, str, str, int, str]


@dataclass(frozen=True)
class RelatedAttempt:
    source: str
    attempt_id: str
    source_submission: str
    question_id: str
    question_version: int
    position: int
    submitted_at: datetime
    result: str
    role: str
    counted_target_ids: tuple[str, ...] = ()
    feedback: Mapping[str, Any] | None = None
    parent: SourceAttempt | None = None

    def order(self) -> AttemptOrder:
        return (-self.submitted_at.timestamp(), self.source, self.source_submission,
                self.position, self.attempt_id)

    def public(self, work: TopicWork, *, version: str | None = None) -> dict[str, Any]:
        return {
            "ref": {"course_id": str(work.source.course_id),
                    "course_version": version or work.source.version,
                    "source": self.source, "attempt_id": self.attempt_id},
            "question_id": self.question_id, "question_version": self.question_version,
            "position": self.position, "submitted_at": self.submitted_at.isoformat(),
            "result": self.result, "role": self.role,
            "counted_target_ids": list(self.counted_target_ids),
        }


async def read_redos(
    db: AsyncSession, owner: UUID, work: TopicWork, topic: str | None,
    first_attempts: list[SourceAttempt],
) -> list[RelatedAttempt]:
    originals = {}
    exercises = {}
    for first in first_attempts:
        if topic is not None and not any(link["id"] == topic for link in first.feedback["topics"]):
            continue
        if first.key.source == "basic_quiz":
            originals[(first.submission_id, first.key.question_id)] = first
        else:
            exercises[first.key.source_id] = first
    if not originals and not exercises:
        return []

    rows = await query(db, """
        SELECT a.id,a.job_id,a.submission_id,a.question_id AS original_id,
               m.variant_attempt_id AS first_variant,a.actual_question_id AS question_id,
               a.actual_version AS question_version,a.at,a.feedback,NULL AS digest,
               a.response,a.result
        FROM followup_attempts a
        JOIN mistake_entries m USING (owner_id,submission_id,question_id,version,origin)
        WHERE a.owner_id=:owner AND a.course_id=:course AND a.course_version=:version
          AND a.source='redo'
        UNION ALL
        SELECT a.id,a.job_id,NULL,NULL,NULL,a.question_id,a.question_version,
               a.submitted_at,a.feedback,a.digest,a.feedback->'response',a.feedback->>'result'
        FROM personalized_attempts a
        JOIN personalized_attempts first ON first.job_id=a.job_id AND first.ordinal=1
        JOIN personalized_mistakes m ON m.attempt_id=first.id AND m.owner_id=a.owner_id
        WHERE a.owner_id=:owner AND a.course_id=:course AND a.course_version=:version
          AND a.ordinal>1
    """, owner=owner, course=work.source.course_id, version=work.source.version)
    related = []
    for row in rows.mappings():
        parent = (
            exercises.get(row["job_id"]) if row["job_id"] is not None else
            originals.get((str(row["submission_id"]), row["original_id"]))
        )
        if parent is None:
            continue
        if row["first_variant"] is not None and str(row["first_variant"]) != parent.attempt_id:
            continue
        feedback = row["feedback"]
        if (
            (row["digest"] is not None and document_digest(feedback) != row["digest"])
            or (row["question_id"], row["question_version"]) != (
                parent.key.question_id, parent.key.question_version
            )
            or row["result"] not in ("correct", "incorrect", "self")
            or row["response"] is None
            or any(feedback.get(key) != parent.feedback[key] for key in (
                "question", "reference", "explanation", "topics", "dimensions",
            ))
        ):
            continue
        related.append(RelatedAttempt(
            "redo", str(row["id"]), str(row["submission_id"] or row["job_id"]),
            parent.key.question_id,
            parent.key.question_version, 1, row["at"], row["result"], "redo",
            feedback=feedback, parent=parent,
        ))
    return related
