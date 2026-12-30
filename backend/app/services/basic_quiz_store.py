"""Store private quiz candidates, reviewed paper projections and failure receipts."""

from dataclasses import dataclass
from typing import Any, cast
from uuid import UUID, uuid4

from sqlalchemy import Column, Integer, Select, String, Table, Uuid, select
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.basic_quiz_item_review import (
    QUIZ_ITEM_REVIEW_POLICY,
    AuditedQuizCandidate,
    ItemReviewPlan,
    QuizItemAudit,
)
from app.agents.basic_quiz_repair import PendingQuizReview
from app.models.auth import Base, User
from app.models.free_course import FreeCourse
from app.services.basic_quiz_schema import (
    CandidateQuestion,
    QuestionBatch,
    QuestionSet,
    QuizStage,
    ValidQuestion,
    _text_key,
    admit_question,
    parse_question_batch,
)
from app.services.course_mastery_review import checked_marking, comparison_inventory
from app.services.course_step_store import document_digest
from app.services.course_topics import TopicManifest, read_topic_work
from app.services.free_course_snapshots import SnapshotError
from app.services.profile_abilities import agreed_ability, save_ability
from app.services.mastery_annotations import AnnotationKey, save_annotations

SCORING_RULE_VERSION = "basic-quiz-scoring-v1"

candidates = Table(
    "basic_quiz_candidates",
    Base.metadata,
    Column("id", Uuid(), primary_key=True),
    Column("course_id", Uuid(), nullable=False),
    Column("course_version", String(64), nullable=False),
    Column("digest", String(64), nullable=False),
    Column("questions", JSONB(), nullable=False),
)
papers = Table(
    "basic_quiz_papers",
    Base.metadata,
    Column("id", Uuid(), primary_key=True),
    Column("course_id", Uuid(), nullable=False),
    Column("course_version", String(64), nullable=False),
    Column("candidate_id", Uuid(), nullable=False),
    Column("review_policy", String(64), nullable=False),
    Column("questions", JSONB(), nullable=False),
)
scoring_keys = Table(
    "basic_quiz_scoring_keys",
    Base.metadata,
    Column("paper_id", Uuid(), primary_key=True),
    Column("rule_version", String(64), nullable=False),
    Column("items", JSONB(), nullable=False),
)
build_failures = Table(
    "basic_quiz_build_failures",
    Base.metadata,
    Column("attempt_id", Uuid(), primary_key=True),
    Column("stage", String(10), primary_key=True),
    Column("course_id", Uuid(), nullable=False),
    Column("course_version", String(64), nullable=False),
    Column("reason", String(80), nullable=False),
    Column("question_number", Integer()),
)


@dataclass(frozen=True, slots=True)
class QuizContext:
    course_id: UUID
    goal: str
    title: str
    language: str
    topics: TopicManifest

    @property
    def version(self) -> str:
        return self.topics.course_version


@dataclass(frozen=True, slots=True)
class QuizCandidate:
    id: UUID
    digest: str
    batch: QuestionBatch
    audit: QuizItemAudit | None = None
    previous_audit: QuizItemAudit | None = None

    @property
    def question_set(self) -> QuestionSet:
        return self.batch.admitted()

    def approved_questions(self, version: str) -> list[CandidateQuestion]:
        return ItemReviewPlan(self.batch, version).approved_questions(
            self.audit or self.previous_audit
        )


@dataclass(frozen=True, slots=True)
class PublicPaper:
    id: UUID
    questions: list[dict[str, Any]]


async def read_quiz_context(db: AsyncSession, owner: UUID, course: UUID) -> QuizContext:
    work = await read_topic_work(db, owner, course)
    if work.manifest is None:
        raise SnapshotError("QUIZ_TOPICS_NOT_READY")
    return QuizContext(
        course,
        work.source.goal,
        work.source.classroom["title"],
        work.source.classroom["language_directive"],
        work.manifest,
    )


def _owned_course(owner: UUID, course_id: UUID) -> Select[tuple[UUID]]:
    return (
        select(FreeCourse.id)
        .join(User, User.id == FreeCourse.user_id)
        .where(FreeCourse.id == course_id, FreeCourse.user_id == owner, User.kind == "account")
    )


async def lock_quiz_context(db: AsyncSession, owner: UUID, context: QuizContext) -> None:
    # Serialize short writes against owner changes and concurrent publication.
    course = await db.scalar(_owned_course(owner, context.course_id).with_for_update(of=FreeCourse))
    if course is None:
        raise SnapshotError("NOT_FOUND")
    if await read_quiz_context(db, owner, course) != context:
        raise SnapshotError("STALE_COURSE_VERSION")


async def save_candidate(
    db: AsyncSession,
    owner: UUID,
    context: QuizContext,
    questions: QuestionSet | QuestionBatch | AuditedQuizCandidate | PendingQuizReview,
) -> UUID:
    await lock_quiz_context(db, owner, context)
    payload = questions.model_dump(mode="json")
    digest = document_digest(payload)
    written = await db.scalar(
        insert(candidates)
        .values(
            id=uuid4(),
            course_id=context.course_id,
            course_version=context.version,
            digest=digest,
            questions=payload,
        )
        .on_conflict_do_nothing(
            index_elements=[
                candidates.c.course_id,
                candidates.c.course_version,
                candidates.c.digest,
            ]
        )
        .returning(candidates.c.id)
    )
    if written is not None:
        return cast(UUID, written)
    existing = (
        await db.execute(
            select(candidates.c.id).where(
                candidates.c.course_id == context.course_id,
                candidates.c.course_version == context.version,
                candidates.c.digest == digest,
            )
        )
    ).scalar_one()
    return cast(UUID, existing)


async def read_candidate(
    db: AsyncSession, owner: UUID, context: QuizContext, candidate_id: UUID
) -> QuizCandidate:
    row = (
        await db.execute(
            select(candidates.c.digest, candidates.c.questions).where(
                candidates.c.id == candidate_id,
                candidates.c.course_id.in_(_owned_course(owner, context.course_id)),
                candidates.c.course_version == context.version,
            )
        )
    ).one_or_none()
    if row is None or document_digest(row.questions) != row.digest:
        raise SnapshotError("QUIZ_CANDIDATE_UNAVAILABLE")
    try:
        if "questions" in row.questions:
            batch = parse_question_batch(row.questions, context.topics)
            batch.admitted()
            return QuizCandidate(candidate_id, row.digest, batch)
        audit = None
        previous_audit = None
        if "previous_audit" in row.questions:
            pending = PendingQuizReview.model_validate(row.questions)
            batch = pending.batch
            previous_audit = pending.previous_audit
            if previous_audit is not None and (
                previous_audit.material_version != context.version
                or previous_audit.combination != "checked"
            ):
                raise ValueError
        elif "batch" in row.questions:
            checkpoint = AuditedQuizCandidate.model_validate(row.questions)
            batch = checkpoint.batch
            audit = ItemReviewPlan(batch, context.version).validate(checkpoint.audit)
        else:
            batch = QuestionBatch.model_validate(row.questions)
        if [item.position for item in batch.items] != list(range(1, len(batch.items) + 1)):
            raise ValueError
        known = {topic.id for topic in context.topics.topics if topic.scenes}
        prompts: set[str] = set()
        for item in batch.items:
            if isinstance(item, ValidQuestion):
                question = admit_question(item.question.model_dump(), known, number=item.position)
                prompt = _text_key(question.prompt)
                if prompt in prompts:
                    raise ValueError
                prompts.add(prompt)
    except ValueError:
        raise SnapshotError("QUIZ_CANDIDATE_UNAVAILABLE") from None
    return QuizCandidate(candidate_id, row.digest, batch, audit, previous_audit)


async def record_failure(
    db: AsyncSession,
    context: QuizContext,
    attempt: UUID,
    stage: QuizStage,
    reason: str,
    number: int | None = None,
) -> None:
    await db.execute(
        insert(build_failures)
        .values(
            attempt_id=attempt,
            stage=stage,
            course_id=context.course_id,
            course_version=context.version,
            reason=reason,
            question_number=number,
        )
        .on_conflict_do_nothing()
    )


def _split_questions(
    questions: list[CandidateQuestion],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    public, private = [], []
    for question in questions:
        question_id = uuid4().hex
        surface = {
            "question_id": question_id,
            "version": 1,
            "kind": question.kind,
            "prompt": question.prompt,
        }
        options = [{"id": uuid4().hex, "label": label} for label in question.options]
        if options:
            surface["options"] = options
        answer = question.answer
        private.append(
            {
                "question_id": question_id,
                "version": 1,
                "reference": [options[number - 1]["id"] for number in answer]
                if isinstance(answer, list)
                else answer,
                "explanation": question.explanation,
                "topic_ids": question.topic_ids,
                "dimensions": question.dimensions.model_dump(mode="json"),
            }
        )
        public.append(surface)
    return public, private


async def read_paper(db: AsyncSession, owner: UUID, context: QuizContext) -> PublicPaper | None:
    row = (
        await db.execute(
            select(papers.c.id, papers.c.questions).where(
                papers.c.course_id.in_(_owned_course(owner, context.course_id)),
                papers.c.course_version == context.version,
            )
        )
    ).one_or_none()
    return PublicPaper(row.id, row.questions) if row is not None else None


async def _publish_reviewed(
    db: AsyncSession,
    owner: UUID,
    context: QuizContext,
    candidate_id: UUID,
    reviewed_digest: str,
    review_policy: str,
) -> PublicPaper:
    await lock_quiz_context(db, owner, context)
    candidate = await read_candidate(db, owner, context, candidate_id)
    if candidate.digest != reviewed_digest:
        raise SnapshotError("QUIZ_CANDIDATE_CHANGED")
    questions = (
        candidate.approved_questions(context.version)
        if review_policy == QUIZ_ITEM_REVIEW_POLICY else candidate.question_set.questions
    )
    if not questions:
        raise SnapshotError("QUIZ_CANDIDATE_UNAVAILABLE")
    existing = await read_paper(db, owner, context)
    if existing is not None:
        return existing
    public, private = _split_questions(questions)
    audit = candidate.audit or candidate.previous_audit
    has_markings = audit is not None and any(item.mastery is not None for item in audit.items)
    inventory = (
        await comparison_inventory(
            db, owner, context.course_id, context.version,
            [question.model_dump(mode="json") for question in questions],
        )
        if has_markings else None
    )
    paper_id = uuid4()
    await db.execute(
        insert(papers).values(
            id=paper_id,
            course_id=context.course_id,
            course_version=context.version,
            candidate_id=candidate_id,
            review_policy=review_policy,
            questions=public,
        )
    )
    await db.execute(
        insert(scoring_keys).values(
            paper_id=paper_id, rule_version=SCORING_RULE_VERSION, items=private
        )
    )
    if audit is not None:
        verdicts = {item.address.digest: item for item in audit.items}
        for question, surface, scoring in zip(questions, public, private, strict=True):
            raw = question.model_dump(mode="json")
            verdict = verdicts.get(document_digest(raw))
            if verdict is None:
                continue
            annotations = checked_marking(
                verdict.mastery, proposed=question.mastery, question=raw,
                topic_ids=question.topic_ids, manifest=context.topics,
                inventory=inventory, review_version=audit.review_version,
            )
            binding = AnnotationKey(owner, context.course_id, context.version, "basic_quiz",
                                    paper_id, surface["question_id"], surface["version"])
            await save_annotations(db, binding, scoring, annotations)
            await save_ability(db, binding, surface, scoring, agreed_ability(question, verdict))
    return PublicPaper(paper_id, public)
