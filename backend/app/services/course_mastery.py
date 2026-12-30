"""Owner-readable course mastery and the evidence behind its current projection."""

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.course_mastery_evidence import SourceAttempt, read_scoped_evidence
from app.services.course_mastery_rules import CourseScope, ScoredEvidence, project_course_mastery
from app.services.course_step_store import one
from app.services.course_topics import TopicWork, read_topic_work
from app.services.free_course_snapshots import SnapshotError
from app.services.personalized_scope import ReviewTarget


async def read_course_mastery(db: AsyncSession, owner: UUID, course: UUID) -> dict[str, Any]:
    access = await one(
        db,
        """
        SELECT c.id FROM free_courses c JOIN users u ON u.id=c.user_id
        WHERE c.id=:course AND u.id=:owner AND u.kind='account'
          AND NOT EXISTS (SELECT 1 FROM catalog_releases r WHERE r.id=c.id)
        FOR SHARE OF c
    """,
        owner=owner,
        course=course,
    )
    if access is None:
        raise SnapshotError("NOT_FOUND")
    work = await read_topic_work(db, owner, course)
    return await project_mastery(db, owner, work)


async def project_mastery(
    db: AsyncSession, owner: UUID, work: TopicWork, *,
    attempts: list[SourceAttempt] | None = None,
) -> dict[str, Any]:
    """Project the current, already-authorized material and its scoped attempts."""
    course, version = work.source.course_id, work.source.version
    data: dict[str, Any] = {"course_id": str(course), "course_version": version, "topics": []}
    if work.manifest is None:
        return data

    records = await read_scoped_evidence(
        db, owner, work, attempts=attempts, include_topic_only=True,
    )
    scope = CourseScope(str(owner), str(course), version)
    by_fact = {record.fact: record for record in records}
    topics = [topic for topic in work.manifest.topics if topic.scenes]
    projection = project_course_mastery(
        scope,
        ((topic.id, topic.target_ids()) for topic in topics),
        by_fact,
    )

    def basis(fact: ScoredEvidence) -> dict[str, Any]:
        record = by_fact[fact]
        return {
            "attempt_id": fact.attempt_id,
            "source": fact.source,
            "source_id": str(record.source_id),
            "submission_id": fact.submission_id,
            "question_id": fact.question_id,
            "question_version": fact.question_version,
            "prompt": record.prompt,
            "response": record.response,
            "result": fact.result,
            "submitted_at": fact.submitted_at.isoformat(),
        }

    data["topics"] = [
        {
            "topic_id": result.topic_id,
            "name": topic.name,
            "level": result.level.value,
            "assessed_target_count": result.assessed_target_count,
            "target_count": result.target_count,
            "evidence_count": len(result.topic_evidence) + sum(
                t.evidence_count for t in result.targets
            ),
            "topic_evidence": [basis(fact) for fact in result.topic_evidence],
            "review_suggested": result.review_suggested,
            "targets": [
                {
                    "target_id": target.target_id,
                    "level": target.level.value,
                    "correct_streak": target.correct_streak,
                    "error_streak": target.error_streak,
                    "correct_count": target.correct_count,
                    "evidence_count": target.evidence_count,
                    "review_suggested": target.review_suggested,
                    "evidence": [basis(fact) for fact in target.evidence],
                }
                for target in result.targets
            ],
        }
        for topic, result in zip(topics, projection, strict=True)
    ]
    return data


async def personalized_review_signals(
    db: AsyncSession, owner: UUID, course: UUID, version: str
) -> set[ReviewTarget]:
    result = await read_course_mastery(db, owner, course)
    if result["course_version"] != version:
        raise SnapshotError("STALE_VERSION")
    return {
        (topic["topic_id"], target["target_id"])
        for topic in result["topics"]
        for target in topic["targets"]
        if target["review_suggested"]
    }
