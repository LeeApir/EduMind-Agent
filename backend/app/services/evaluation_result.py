"""Validate and render the same reviewed claims for profile and course advice."""

from typing import Any, Literal
from uuid import UUID

from pydantic import Field, ValidationError
from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.course_analysis_quizzes import read_quizzes
from app.services.course_recommendations import (
    AttemptRef,
    EvaluationRead,
    ReviewedClaim,
    ReviewedEvaluation,
)
from app.services.course_step_store import document_digest, query
from app.services.course_topics import StrictModel, TopicWork
from app.services.learning_evaluation import EvaluationInput, _entry
from app.services.learning_profile import (
    IndependentAttempt,
    LearningProfileFacts,
    project_profile_facts,
)

VERSION = "profile-evaluation-v1"


class Claim(StrictModel):
    kind: Literal["bounded_strength", "single_error", "repeated_error"]
    numbers: list[int] = Field(min_length=1, max_length=2)


class Draft(StrictModel):
    summary: list[Claim] = Field(min_length=1, max_length=2)
    strengths: list[Claim] = Field(max_length=2)
    next_steps: list[Claim] = Field(max_length=2)


class Audit(StrictModel):
    passed: bool
    digest: str


def validate_draft(draft: Draft, inputs: tuple[EvaluationInput, ...]) -> None:
    outcomes = {item.number: item.correct for item in inputs}
    for group in (draft.summary, draft.strengths, draft.next_steps):
        for claim in group:
            positive = claim.kind == "bounded_strength"
            if (group is draft.strengths and not positive) or (
                group is draft.next_steps and positive
            ):
                raise ValueError("Wrong claim category")
            required = 2 if claim.kind == "repeated_error" else 1
            if len(set(claim.numbers)) != required or len(claim.numbers) != required:
                raise ValueError("Invalid evidence count")
            if any(outcomes.get(n) is not positive for n in claim.numbers):
                raise ValueError("Unverified outcome")


def render(
    row: RowMapping, facts: LearningProfileFacts, draft: Draft,
) -> tuple[dict[str, Any], tuple[ReviewedClaim, ...]]:
    """Bind the anonymous selection to current, independently verified original attempts."""
    indexed = {(a.basis.source, a.basis.attempt_id): a for a in facts.independent}
    snapshot = row["snapshot"]
    if document_digest([str(row["first_quiz_id"]), snapshot]) != row["snapshot_digest"]:
        raise ValueError("Invalid snapshot")
    numbered: dict[int, IndependentAttempt] = {}
    for item in snapshot:
        attempt = indexed[(item["source"], item["attempt_id"])]
        if _entry(attempt) != {k: v for k, v in item.items() if k != "number"}:
            raise ValueError("Changed source")
        if item["number"] is not None:
            numbered[item["number"]] = attempt
    validate_draft(draft, tuple(
        EvaluationInput(n, a.basis.result == "correct", a.primary_ability)
        for n, a in numbered.items()
    ))
    claims = []

    def paragraph(claim: Claim, action: bool) -> dict[str, Any]:
        items = [numbered[n] for n in claim.numbers]
        if claim.kind == "repeated_error":
            targets = [
                {(a.topic_id, a.target_id) for a in item.attributions if a.result == "incorrect"}
                for item in items
            ]
            if not targets[0].intersection(targets[1]):
                raise ValueError("Different targets")
            text = "这两道题在同一考查目标上答错了。"
        elif claim.kind == "single_error":
            text = "这道题的作答与正确结果不同。"
        else:
            text = "这道题独立答对了。"
        if action:
            text += "回看原题，核对判断依据。"
        refs = tuple(AttemptRef(
            row["course_id"], row["course_version"], item.basis.source, item.basis.attempt_id,
        ) for item in items)
        claims.append(ReviewedClaim(claim.kind, refs))
        return {"text": text, "refs": [ref.public() for ref in refs],
                "positions": [item.basis.position for item in items]}

    result = {
        "id": str(row["id"]), "as_of": row["updated_at"].isoformat(),
        "snapshot_ref": row["snapshot_digest"],
        "summary": [paragraph(c, False) for c in draft.summary],
        "strengths": [paragraph(c, False) for c in draft.strengths],
        "next_steps": [paragraph(c, True) for c in draft.next_steps],
    }
    return result, tuple(claims)


def current_snapshot(row: RowMapping, facts: LearningProfileFacts) -> bool:
    return [{k: v for k, v in entry.items() if k != "number"} for entry in row["snapshot"]] == [
        _entry(item) for item in facts.independent
    ]


async def read_evaluation(
    db: AsyncSession, owner: UUID, work: TopicWork, facts: LearningProfileFacts,
) -> tuple[dict[str, Any], EvaluationRead | None]:
    course, version = work.source.course_id, work.source.version
    quizzes = await read_quizzes(db, owner, work, current_only=True)
    if not quizzes or not facts.independent:
        return {"state": "waiting_for_evidence", "result": None, "is_stale": False}, None
    rows = await query(db, """
        SELECT j.* FROM profile_evaluation_jobs j
        JOIN profile_evaluation_consents c ON c.id=j.consent_id AND c.owner_id=j.owner_id
        WHERE j.owner_id=:owner AND j.course_id=:course AND j.course_version=:version
          AND c.revoked_at IS NULL
          AND (j.state='completed' OR c.expires_at>clock_timestamp())
        ORDER BY j.trigger_seq DESC
    """, owner=owner, course=course, version=version)
    jobs = rows.mappings().all()
    state = "not_generated"
    if jobs:
        state = {"completed": "ready", "failed": "failed", "cancelled": "unavailable",
                 "unknown": "unknown"}.get(jobs[0]["state"], "generating")
    for row in jobs:
        if (row["state"] != "completed" or row["body"] is None or row["snapshot"] is None
                or row["format_version"] != VERSION):
            continue
        if not any(q.submission_id == row["first_quiz_id"] for q in quizzes):
            continue
        try:
            result, claims = render(row, facts, Draft.model_validate(row["body"]))
        except (KeyError, TypeError, ValueError, ValidationError):
            continue
        stale = row != jobs[0] or not current_snapshot(row, facts)
        reading = None
        if not stale:
            digest = row["snapshot_digest"]
            reading = EvaluationRead(digest, ReviewedEvaluation(
                str(row["id"]), owner, course, version, digest, claims,
            ))
        return {"state": state, "result": result, "is_stale": stale}, reading
    return {"state": "unavailable" if state == "ready" else state,
            "result": None, "is_stale": False}, None


async def reviewed_evaluation(
    db: AsyncSession, owner: UUID, work: TopicWork,
) -> EvaluationRead | None:
    facts = await project_profile_facts(db, owner, work)
    _, reading = await read_evaluation(db, owner, work, facts)
    return reading
