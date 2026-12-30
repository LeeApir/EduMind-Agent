"""Score an authorized paper once and retain its original, ordered feedback."""

import json
from typing import Any
from uuid import UUID, uuid4

from pydantic import StrictBool
from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.account_practice_output import allow_evaluation_signal
from app.services.basic_quiz_drafts import Answer, Draft, PaperCommand, validate_draft
from app.services.basic_quiz_schema import Dimensions, QuizText, TopicID
from app.services.basic_quiz_store import SCORING_RULE_VERSION
from app.services.course_step_store import document_digest, one, query
from app.services.course_topics import StrictModel, TopicManifest
from app.services.free_course_snapshots import SnapshotError


class Submit(PaperCommand):
    confirm_blanks: StrictBool


class ScoringKey(StrictModel):
    question_id: TopicID
    version: int
    reference: str | list[TopicID]
    explanation: QuizText
    topic_ids: list[TopicID]
    dimensions: Dimensions


def _score(kind: str, value: str | list[str] | None, reference: str | list[str]) -> str:
    if value is None:
        return "blank"
    if kind == "essay":
        return "self"
    if isinstance(value, str) and isinstance(reference, str):
        correct = value.strip() == reference
    elif isinstance(value, list) and isinstance(reference, list):
        correct = set(value) == set(reference)
    else:
        raise SnapshotError("UNAVAILABLE")
    return "correct" if correct else "incorrect"


def _feedback(
    questions: list[dict[str, Any]], keys: list[ScoringKey], draft: Draft, manifest: TopicManifest
) -> list[dict[str, Any]]:
    if len(keys) != len(questions):
        raise SnapshotError("UNAVAILABLE")
    answers = {a.question_id: a.value for a in draft.answers}
    topics = {topic.id: topic for topic in manifest.topics}
    items = []
    for q, key in zip(questions, keys, strict=True):
        if q["question_id"] != key.question_id or q["version"] != key.version:
            raise SnapshotError("UNAVAILABLE")
        if not key.topic_ids or len(set(key.topic_ids)) != len(key.topic_ids):
            raise SnapshotError("UNAVAILABLE")
        if not set(key.topic_ids) <= topics.keys():
            raise SnapshotError("UNAVAILABLE")
        reference = Answer(question_id=key.question_id, version=key.version, value=key.reference)
        try:
            validate_draft(Draft(revision=0, focus=None, answers=[reference]), [q])
        except SnapshotError:
            raise SnapshotError("UNAVAILABLE") from None
        links = []
        for topic_id in key.topic_ids:
            topic = topics[topic_id]
            scene = topic.scenes[0].scene_id
            if (
                not scene
                or len(scene) > 80
                or not scene.isascii()
                or not all(c.isalnum() or c in "-_" for c in scene)
            ):
                raise SnapshotError("UNAVAILABLE")
            links.append(
                {
                    "id": topic.id,
                    "name": topic.name,
                    "scene": scene,
                    "chapter": f"ch{topic.handout_sections[0]}" if topic.handout_sections else None,
                }
            )
        value = answers.get(key.question_id)
        items.append(
            {
                "question": q,
                "response": value,
                "result": _score(q["kind"], value, key.reference),
                "reference": key.reference,
                "explanation": key.explanation,
                "topics": links,
                "dimensions": key.dimensions.model_dump(),
            }
        )
    return items


def _checked_review(row: RowMapping) -> dict[str, Any]:
    review = row["review"]
    if (
        document_digest(review) != row["review_digest"]
        or review.get("submission_id") != str(row["id"])
        or review.get("paper_id") != str(row["paper_id"])
        or review.get("course_id") != str(row["course_id"])
        or review.get("course_version") != row["course_version"]
        or review.get("state") != "submitted"
    ):
        raise SnapshotError("UNAVAILABLE")
    return dict(review)


async def read_review(
    db: AsyncSession,
    owner: UUID,
    course: UUID,
    *,
    paper: UUID | None = None,
    submission: UUID | None = None,
) -> dict[str, Any] | None:
    """Use the stored paper and receipt even when the current teaching version differs."""
    if (paper is None) == (submission is None):
        raise ValueError("Expected exactly one review selector")
    selector = "s.paper_id=:target" if paper is not None else "s.id=:target"
    row = await one(
        db,
        """
        SELECT s.id,s.paper_id,s.review,s.review_digest,p.course_id,p.course_version
        FROM basic_quiz_submissions s
        JOIN basic_quiz_papers p ON p.id=s.paper_id
        JOIN free_courses c ON c.id=p.course_id AND c.user_id=s.owner_id
        JOIN users u ON u.id=c.user_id AND u.kind='account'
        WHERE s.owner_id=:owner AND p.course_id=:course AND c.om_classroom IS NOT NULL AND
        """
        + selector,
        owner=owner,
        course=course,
        target=paper or submission,
    )
    return _checked_review(row) if row is not None else None


async def submit(
    db: AsyncSession,
    owner: UUID,
    status: dict[str, Any],
    manifest: TopicManifest,
    payload: Submit,
    key: str,
) -> dict[str, Any]:
    paper = UUID(payload.paper_id)
    scope = {"owner": owner, "paper": paper}
    digest = document_digest(payload.model_dump())
    key_digest = document_digest(key)
    previous = await one(
        db,
        """
        SELECT s.id,s.paper_id,s.key_digest,s.request_digest,s.review,s.review_digest,
               p.course_id,p.course_version
        FROM basic_quiz_submissions s JOIN basic_quiz_papers p ON p.id=s.paper_id
        WHERE s.owner_id=:owner AND s.paper_id=:paper
        """,
        **scope,
    )
    if previous is not None:
        if previous["key_digest"] != key_digest:
            raise SnapshotError("ALREADY_SUBMITTED")
        if previous["request_digest"] != digest:
            raise SnapshotError("KEY_REUSED")
        return _checked_review(previous)
    draft = Draft.model_validate(status["draft"])
    if draft.revision != payload.revision:
        raise SnapshotError("DRAFT_CONFLICT")
    questions = status["questions"]
    if len(draft.answers) < len(questions) and not payload.confirm_blanks:
        raise SnapshotError("CONFIRM_BLANKS")
    record = await one(
        db,
        "SELECT rule_version,items FROM basic_quiz_scoring_keys WHERE paper_id=:paper",
        paper=paper,
    )
    if record is None or record["rule_version"] != SCORING_RULE_VERSION:
        raise SnapshotError("UNAVAILABLE")
    keys = [ScoringKey.model_validate(item) for item in record["items"]]
    items = _feedback(questions, keys, draft, manifest)
    submission = uuid4()
    review = {
        "course_id": payload.course_id,
        "course_version": payload.course_version,
        "paper_id": payload.paper_id,
        "submission_id": str(submission),
        "generation": status["generation"],
        "state": "submitted",
        "items": items,
    }
    await allow_evaluation_signal(db)
    await query(
        db,
        """
        INSERT INTO basic_quiz_submissions
            (id,owner_id,paper_id,revision,key_digest,request_digest,review,review_digest)
        VALUES (:id,:owner,:paper,:revision,:key,:digest,CAST(:review AS jsonb),:review_digest)
        """,
        **scope,
        id=submission,
        revision=draft.revision,
        key=key_digest,
        digest=digest,
        review=json.dumps(review, ensure_ascii=False),
        review_digest=document_digest(review),
    )
    for item in items:
        if item["result"] not in ("correct", "incorrect"):
            continue
        await query(
            db,
            """
            INSERT INTO basic_quiz_evidence
              (owner_id,submission_id,question_id,version,course_version,rule_version,
               topic_ids,correct,source,first_independent)
            VALUES (:owner,:id,:question,:version,:course_version,:rule,
                    CAST(:topics AS jsonb),:correct,'after_class',true)
            """,
            owner=owner,
            id=submission,
            question=item["question"]["question_id"],
            version=item["question"]["version"],
            course_version=payload.course_version,
            rule=SCORING_RULE_VERSION,
            topics=json.dumps([t["id"] for t in item["topics"]]),
            correct=item["result"] == "correct",
        )
    wrong = [item["question"]["question_id"] for item in items if item["result"] == "incorrect"]
    if wrong:
        await _collect_original_mistakes(db, owner, submission, wrong)
    return review


async def _collect_original_mistakes(
    db: AsyncSession, owner: UUID, submission: UUID, questions: list[str]
) -> None:
    # The shared source service reuses original scoring and review verification above.
    from app.services.mistake_entries import record_original_mistake
    from app.services.quiz_followup_common import load_original_source

    # Submissions made on 0067 before the index migration are picked up by backfill.
    schema = await one(
        db,
        """
        SELECT to_regclass('mistake_entries') IS NULL AND
               EXISTS (
                   SELECT 1 FROM alembic_version WHERE version_num='0067_basic_quiz_product_prepare'
               )
               AS legacy
        """,
    )
    if schema is not None and schema["legacy"]:
        return
    for question in questions:
        source = await load_original_source(
            db,
            owner_id=owner,
            submission_id=submission,
            question_id=question,
            lock=True,
        )
        if source.feedback["result"] != "incorrect":
            raise SnapshotError("UNAVAILABLE")
        await record_original_mistake(db, source=source)
