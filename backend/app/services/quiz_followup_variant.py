"""Read and submit the reviewed variant under its original-question identity."""

from dataclasses import replace
from typing import Any, Literal
from uuid import UUID

from fastapi import Request
from pydantic import Field, ValidationError
from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.quiz_followup_variant_review import VARIANT_REVIEW_POLICY, Novelty
from app.services import mistake_entries
from app.services.basic_quiz_drafts import Answer
from app.services.basic_quiz_schema import QuizText, TopicID
from app.services.course_step_store import document_digest, one, query
from app.services.course_topics import StrictModel
from app.services.free_course_snapshots import SnapshotError
from app.services.quiz_followup_common import (
    Evidence,
    OriginalSource,
    Receipt,
    SourceBinding,
    append_attempt,
    require_eligible,
    resolve_source,
    run_command,
)
from app.services.quiz_followup_jobs import K, get_job, project_job_status


class VariantAnswer(SourceBinding):
    generation: int = Field(ge=1)
    answer: Answer


class _Option(StrictModel):
    id: TopicID
    label: QuizText


class _Question(StrictModel):
    question_id: TopicID
    version: Literal[1]
    kind: Literal["single", "multiple", "judge", "fill"]
    prompt: QuizText
    options: list[_Option] | None = Field(default=None, min_length=2, max_length=32)


class _ReviewEvidence(StrictModel):
    novelty_check: Novelty
    reviewed_family: str | None = Field(max_length=160)
    review_version: str = Field(pattern=f"^{VARIANT_REVIEW_POLICY}$")
    shape: str = Field(pattern=r"^[0-9a-f]{64}$")


def _question(job: RowMapping) -> dict[str, Any]:
    try:
        question = _Question.model_validate(job["public_content"])
    except ValidationError:
        raise SnapshotError("UNAVAILABLE") from None
    if (
        question.question_id != job["published_question_id"]
        or question.version != job["published_question_version"]
        or job["generation"] != job["published_generation"]
        or (question.kind == "fill") != (question.options is None)
    ):
        raise SnapshotError("UNAVAILABLE")
    return question.model_dump(exclude_none=True)


async def read_variant(
    db: AsyncSession, request: Request, *, course_id: UUID, submission_id: UUID, question_id: str
) -> dict[str, Any]:
    source = await resolve_source(
        db, request, course_id=course_id, submission_id=submission_id, question_id=question_id
    )
    require_eligible(source, "variant")
    # One SQL snapshot for job state and the completed attempt, including if a submit races GET.
    job = await one(
        db,
        """
        SELECT j.*, a.feedback AS submitted_feedback
        FROM followup_jobs j LEFT JOIN followup_attempts a
          ON a.job_id=j.id AND a.origin='variant' AND a.source='variant'
        WHERE j.owner_id=:owner AND j.submission_id=:submission
          AND j.question_id=:question AND j.version=:version AND j.kind='variant'
        """,
        **source.key(),
    )
    if job is None or job["state"] not in ("ready", "submitted"):
        return await project_job_status(db, source, "variant", job)
    question = _question(job)
    if job["state"] == "ready":
        return {"state": "ready", "generation": job["generation"], "question": question}
    feedback = job["submitted_feedback"]
    if not isinstance(feedback, dict) or feedback.get("question") != question:
        raise SnapshotError("UNAVAILABLE")
    return {"state": "submitted", "generation": job["generation"], "feedback": feedback}


async def _evidence(db: AsyncSession, source: OriginalSource, job: RowMapping) -> Evidence:
    scoring = job["scoring_key"]
    if not isinstance(scoring, dict):
        raise SnapshotError("UNAVAILABLE")
    try:
        review = _ReviewEvidence.model_validate(
            {name: scoring[name] for name in _ReviewEvidence.model_fields if name in scoring}
        )
    except ValidationError:
        # A historical publication without the new audit fields is still scorable.
        return Evidence()
    # This API only serves the exact question projection before submission. No variant
    # hint or solution can be fetched while the job is ready.
    evidence = Evidence(
        reviewed_family=review.reviewed_family,
        novelty_check=review.novelty_check,
        hint_seen=False,
        review_version=review.review_version,
    )
    topics = source.feedback["topics"]
    if len(topics) != 1:
        # The persistence contract can attribute one independently scored goal per attempt.
        return evidence
    ident = topics[0]["id"]
    topic = next(topic for topic in source.manifest.topics if topic.id == ident)
    evidence = replace(evidence, topic_id=topic.id, target=topic.assessment_goal)
    if review.novelty_check != "distinct":
        return evidence

    scope = [
        str(source.owner_id),
        str(source.course_id),
        topic.id,
        topic.assessment_goal,
        review.shape,
    ]
    await query(
        db,
        "SELECT pg_advisory_xact_lock(hashtextextended(:scope, 82))",
        scope=document_digest(scope),
    )
    equivalent = await one(
        db,
        """
        SELECT a.reviewed_family
        FROM followup_attempts a JOIN followup_jobs j ON j.id=a.job_id
        WHERE a.owner_id=:owner AND a.course_id=:course AND a.topic_id=:topic
          AND a.target=:target AND a.source='variant' AND j.scoring_key->>'shape'=:shape
        ORDER BY a.at,a.id LIMIT 1
        """,
        owner=source.owner_id,
        course=source.course_id,
        topic=topic.id,
        target=topic.assessment_goal,
        shape=review.shape,
    )
    if equivalent is not None:
        return replace(
            evidence, novelty_check="equivalent", reviewed_family=equivalent["reviewed_family"]
        )
    return evidence


async def answer_variant(
    db: AsyncSession,
    request: Request,
    *,
    course_id: UUID,
    submission_id: UUID,
    question_id: str,
    payload: VariantAnswer,
) -> Receipt:
    async def accept(source: OriginalSource) -> Receipt:
        job = await get_job(db, source, "variant", lock=True)
        if job is None:
            raise SnapshotError("NOT_READY")
        if job["state"] == "unknown":
            raise SnapshotError("UNKNOWN_DISPATCH")
        if job["generation"] != payload.generation:
            raise SnapshotError("STALE_GENERATION")
        if job["state"] == "submitted":
            raise SnapshotError("ALREADY_SUBMITTED")
        if job["state"] != "ready":
            raise SnapshotError("NOT_READY")
        question = _question(job)
        if (
            payload.answer.question_id != question["question_id"]
            or payload.answer.version != question["version"]
        ):
            raise SnapshotError("STALE_VERSION")

        evidence = await _evidence(db, source, job)
        attempt = await append_attempt(
            db,
            source=source,
            origin="variant",
            answer=payload.answer,
            kind="variant",
            evidence=evidence,
        )
        await mistake_entries.record_variant_mistake(db, source=source, attempt=attempt)
        await query(
            db,
            f"""
            UPDATE followup_jobs SET state='submitted',updated_at=clock_timestamp()
            WHERE {K} AND kind='variant'
            """,
            **source.key(),
        )
        return Receipt(
            200,
            {"state": "submitted", "generation": job["generation"], "feedback": attempt.feedback},
        )

    return await run_command(
        db,
        request,
        course_id=course_id,
        submission_id=submission_id,
        question_id=question_id,
        operation="variant/answer",
        binding=SourceBinding(**payload.model_dump(exclude={"generation", "answer"})),
        payload=payload.model_dump(),
        execute=accept,
    )
