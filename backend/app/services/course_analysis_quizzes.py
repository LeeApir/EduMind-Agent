"""Read immutable submissions for course analysis, including readable historical versions."""

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, get_args
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.basic_quiz_drafts import Answer, Draft, validate_draft
from app.services.basic_quiz_schema import Dimensions, QuestionKind
from app.services.basic_quiz_submissions import _checked_review, _score
from app.services.course_step_store import query
from app.services.course_topics import TopicWork
from app.services.free_course_snapshots import SnapshotError
from app.services.mistake_book import _public_feedback


def checked_item(item: Mapping[str, Any]) -> dict[str, Any]:
    """Keep only the public review fields and verify the frozen result."""
    public = _public_feedback(dict(item))
    question = public["question"]
    kind = question["kind"]
    if kind not in get_args(QuestionKind) or not question["prompt"]:
        raise SnapshotError("UNAVAILABLE")
    Dimensions.model_validate(public["dimensions"])
    for value in (public["reference"], public["response"]):
        if value is not None:
            answer = Answer(
                question_id=question["question_id"], version=question["version"], value=value,
            )
            validate_draft(Draft(revision=0, focus=None, answers=[answer]), [question])
    if public["reference"] is None or public["result"] != _score(
        kind, public["response"], public["reference"]
    ):
        raise SnapshotError("UNAVAILABLE")
    return public


def _items(row: RowMapping) -> list[dict[str, Any]] | None:
    review = _checked_review(row)
    try:
        items = review["items"]
        questions = row["questions"]
        if (
            not isinstance(items, list) or not items
            or [item["question"] for item in items] != questions
            or len({q["question_id"] for q in questions}) != len(questions)
        ):
            return None
        return [checked_item(item) for item in items]
    except (KeyError, TypeError, ValueError, ValidationError, SnapshotError):
        return None


def counts(items: list[dict[str, Any]]) -> dict[str, Any]:
    results = Counter(item["result"] for item in items)
    objective = results["correct"] + results["incorrect"]
    return {
        "issued_count": len(items), "answered_count": objective + results["self"],
        "correct": results["correct"], "incorrect": results["incorrect"],
        "self": results["self"], "blank": results["blank"], "objective_answered": objective,
        "accuracy": results["correct"] / objective if objective else None,
    }


@dataclass(frozen=True)
class Quiz:
    submission_id: UUID
    paper_id: UUID
    version: str
    submitted_at: datetime
    items: list[dict[str, Any]] | None

    def order(self) -> tuple[float, str]:
        return (-self.submitted_at.timestamp(), str(self.submission_id))

    def summary(self, work: TopicWork) -> dict[str, Any]:
        return {
            "submission_id": str(self.submission_id), "paper_id": str(self.paper_id),
            "course_version": self.version, "submitted_at": self.submitted_at.isoformat(),
            "version_state": "current" if self.version == work.source.version else "historical",
            "detail_state": "full" if self.items is not None else "summary_only",
            "counts": counts(self.items) if self.items is not None else None,
        }


async def read_quizzes(
    db: AsyncSession, owner: UUID, work: TopicWork, *,
    submission: UUID | None = None, current_only: bool = False,
) -> list[Quiz]:
    rows = await query(db, """
        SELECT s.id,s.paper_id,s.submitted_at,s.review,s.review_digest,
               p.course_id,p.course_version,p.questions
        FROM basic_quiz_submissions s JOIN basic_quiz_papers p ON p.id=s.paper_id
        WHERE s.owner_id=:owner AND p.course_id=:course
          AND (CAST(:submission AS uuid) IS NULL OR s.id=:submission)
          AND (NOT :current_only OR p.course_version=:version)
        ORDER BY s.submitted_at DESC,s.id
    """, owner=owner, course=work.source.course_id, version=work.source.version,
        submission=submission, current_only=current_only)
    return [Quiz(row["id"], row["paper_id"], row["course_version"], row["submitted_at"],
                 _items(row)) for row in rows.mappings()]


async def quiz_stats(db: AsyncSession, owner: UUID, work: TopicWork) -> dict[str, Any]:
    quizzes = await read_quizzes(db, owner, work, current_only=True)
    if quizzes and quizzes[0].items is None:
        return {"quiz_stats_state": "unavailable", "question_types": None}
    items = (quizzes[0].items or []) if quizzes else []
    return {
        "quiz_stats_state": "ready" if quizzes else "no_submission",
        "question_types": [
            {"kind": kind, "counts": counts([i for i in items if i["question"]["kind"] == kind])}
            for kind in get_args(QuestionKind)
        ],
    }
