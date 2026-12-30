"""Original quiz provenance and transaction helpers shared by both follow-up features."""

import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import Request
from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthFailure, resolve
from app.services.account_practice_output import allow_evaluation_signal
from app.services.basic_quiz_drafts import Answer, Draft, validate_draft
from app.services.basic_quiz_schema import Dimensions, TopicID
from app.services.basic_quiz_store import SCORING_RULE_VERSION
from app.services.basic_quiz_submissions import _checked_review, _score
from app.services.course_step_store import document_bytes, document_digest, one, query
from app.services.course_topic_publication import course_version
from app.services.course_topics import StrictModel, TopicManifest
from app.services.free_course_snapshots import SnapshotError

logger = logging.getLogger(__name__)
Origin = Literal["original", "variant"]
Operation = Literal["explanation", "variant", "variant/answer", "bookmark", "redo", "mark"]
_SCOPE = (
    "owner_id=:owner AND submission_id=:submission AND question_id=:question AND version=:version"
)
_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")


class SourceBinding(StrictModel):
    course_id: TopicID
    course_version: TopicID
    paper_id: TopicID
    version: int


@dataclass(frozen=True, slots=True)
class OriginalSource:
    owner_id: UUID
    course_id: UUID
    course_version: str
    paper_id: UUID
    submission_id: UUID
    question_id: str
    version: int
    review_digest: str
    feedback: dict[str, Any]
    submitted_at: datetime
    rule_version: str
    manifest: TopicManifest
    paper_questions: tuple[dict[str, Any], ...] = ()
    mastery_comparison: list[dict[str, Any]] | None = None

    def key(self) -> dict[str, Any]:
        return dict(
            owner=self.owner_id,
            submission=self.submission_id,
            question=self.question_id,
            version=self.version,
        )

    def binding(self) -> SourceBinding:
        return SourceBinding(
            course_id=str(self.course_id),
            course_version=self.course_version,
            paper_id=str(self.paper_id),
            version=self.version,
        )


@dataclass(frozen=True, slots=True)
class Attempt:
    id: UUID
    origin: Origin
    ordinal: int
    source: Literal["variant", "redo"]
    feedback: dict[str, Any]
    at: datetime
    first_independent: bool


@dataclass(frozen=True, slots=True)
class Evidence:
    """Private facts from the reviewed variant and server-side hint tracking."""

    reviewed_family: str | None = None
    novelty_check: Literal["distinct", "equivalent", "unknown"] = "unknown"
    hint_seen: bool | None = None
    topic_id: str | None = None
    target: str | None = None
    review_version: str | None = None


@dataclass(frozen=True, slots=True)
class Receipt:
    status: Literal[200, 202]
    response: dict[str, Any]


async def load_original_source(
    db: AsyncSession,
    *,
    owner_id: UUID,
    submission_id: UUID,
    question_id: str,
    course_id: UUID | None = None,
    binding: SourceBinding | None = None,
    lock: bool = False,
) -> OriginalSource:
    """Trusted lookup for backfill, workers and session-checked commands."""
    if not _ID.fullmatch(question_id):
        raise SnapshotError("NOT_FOUND")
    row = await one(
        db,
        """
        SELECT s.id,s.paper_id,s.review,s.review_digest,s.submitted_at,
               p.course_id,p.course_version,p.questions,k.rule_version,
               m.manifest,c.original_goal,c.om_classroom
        FROM basic_quiz_submissions s
        JOIN basic_quiz_papers p ON p.id=s.paper_id
        JOIN free_courses c ON c.id=p.course_id AND c.user_id=s.owner_id
        JOIN users u ON u.id=c.user_id AND u.kind='account'
        LEFT JOIN basic_quiz_scoring_keys k ON k.paper_id=p.id
        LEFT JOIN basic_quiz_topic_manifests m USING (course_id,course_version)
        WHERE s.owner_id=:owner AND s.id=:submission AND c.om_classroom IS NOT NULL
          AND (CAST(:course AS uuid) IS NULL OR p.course_id=:course)
          AND NOT EXISTS (SELECT 1 FROM catalog_releases r WHERE r.id=c.id)
        """
        + (" FOR SHARE OF c,s,p" if lock else ""),
        owner=owner_id,
        submission=submission_id,
        course=course_id,
    )
    if row is None:
        raise SnapshotError("NOT_FOUND")
    try:
        review = _checked_review(row)
        items = review["items"]
        if not isinstance(items, list) or [item["question"] for item in items] != row["questions"]:
            raise ValueError
        ids = [q["question_id"] for q in row["questions"]]
        if not ids or len(ids) != len(set(ids)):
            raise ValueError
        if question_id not in ids:
            raise SnapshotError("NOT_FOUND")
        feedback = items[ids.index(question_id)]
        version = feedback["question"]["version"]
        manifest = TopicManifest.model_validate(row["manifest"])
        rule = row["rule_version"]
        if not rule or manifest.course_version != row["course_version"] or type(version) is not int:
            raise ValueError
        await _verify_original_feedback(db, owner_id, row, feedback, manifest)
    except SnapshotError as exc:
        if exc.code == "NOT_FOUND":
            raise
        logger.warning("Original quiz review could not be verified")
        raise SnapshotError("UNAVAILABLE") from None
    except (ValueError, TypeError, KeyError, AttributeError):
        logger.warning("Original quiz review has invalid structure")
        raise SnapshotError("UNAVAILABLE") from None

    source = OriginalSource(
        owner_id,
        row["course_id"],
        row["course_version"],
        row["paper_id"],
        submission_id,
        question_id,
        version,
        row["review_digest"],
        feedback,
        row["submitted_at"],
        rule,
        manifest,
        tuple(row["questions"]),
    )
    if binding is not None and (
        binding != source.binding()
        or source.course_version
        != course_version(source.course_id, row["original_goal"], row["om_classroom"])
    ):
        raise SnapshotError("STALE_VERSION")
    frozen = await one(
        db,
        f"""SELECT review_digest,feedback,rule_version,course_id,course_version,
                   paper_id,submitted_at
            FROM followup_sources WHERE {_SCOPE}""",
        **source.key(),
    )
    if frozen is not None and dict(frozen) != _frozen(source):
        logger.warning("Frozen quiz source does not match its original review")
        raise SnapshotError("UNAVAILABLE")
    return source


async def _verify_original_feedback(
    db: AsyncSession,
    owner: UUID,
    row: RowMapping,
    item: dict[str, Any],
    manifest: TopicManifest,
) -> None:
    question = item["question"]
    result = item["result"]
    topics = [topic["id"] for topic in item["topics"]]
    if (
        not topics
        or len(topics) != len(set(topics))
        or not set(topics) <= {topic.id for topic in manifest.topics}
    ):
        raise ValueError
    Dimensions.model_validate(item["dimensions"])
    if (
        result not in ("correct", "incorrect", "self", "blank")
        or ((result == "blank") != (item["response"] is None))
        or (result != "blank" and (result == "self") != (question["kind"] == "essay"))
    ):
        raise ValueError
    evidence = await one(
        db,
        """
        SELECT course_version,rule_version,topic_ids,correct,source,first_independent
        FROM basic_quiz_evidence WHERE owner_id=:owner AND submission_id=:submission
          AND question_id=:question AND version=:version
        """,
        owner=owner,
        submission=row["id"],
        question=question["question_id"],
        version=question["version"],
    )
    expected = dict(
        course_version=row["course_version"],
        rule_version=row["rule_version"],
        topic_ids=topics,
        correct=result == "correct",
        source="after_class",
        first_independent=True,
    )
    if result in ("correct", "incorrect"):
        if evidence is None or dict(evidence) != expected:
            raise ValueError
    elif evidence is not None:
        raise ValueError


def _frozen(source: OriginalSource) -> dict[str, Any]:
    return dict(
        review_digest=source.review_digest,
        feedback=source.feedback,
        rule_version=source.rule_version,
        course_id=source.course_id,
        course_version=source.course_version,
        paper_id=source.paper_id,
        submitted_at=source.submitted_at,
    )


async def freeze_source(db: AsyncSession, *, source: OriginalSource) -> None:
    """Idempotent insert and row lock, usable in original submission and backfill transactions."""
    fields = _frozen(source)
    await query(
        db,
        """
        INSERT INTO followup_sources
          (owner_id,submission_id,question_id,version,course_id,course_version,paper_id,
           review_digest,rule_version,feedback,submitted_at)
        VALUES (:owner,:submission,:question,:version,:course_id,:course_version,:paper_id,
                :review_digest,:rule_version,CAST(:feedback AS jsonb),:submitted_at)
        ON CONFLICT DO NOTHING
        """,
        **source.key(),
        **{**fields, "feedback": document_bytes(source.feedback).decode()},
    )
    row = await one(
        db,
        f"""SELECT review_digest,feedback,rule_version,course_id,course_version,
                   paper_id,submitted_at
            FROM followup_sources WHERE {_SCOPE} FOR UPDATE""",
        **source.key(),
    )
    if row is None or dict(row) != fields:
        raise SnapshotError("UNAVAILABLE")


async def resolve_source(
    db: AsyncSession,
    request: Request,
    *,
    submission_id: UUID,
    question_id: str,
    course_id: UUID | None = None,
    binding: SourceBinding | None = None,
) -> OriginalSource:
    """Read or lock the current authorized source. Resolve also verifies Origin and CSRF."""
    write = request.method != "GET"
    current = await resolve(request, db, lock=write)
    if current is None:
        raise AuthFailure(401, "UNAUTHORIZED", "Session unavailable.")
    if current.user.kind != "account":
        raise AuthFailure(403, "LOGIN_REQUIRED", "Account required.")
    if write and binding is None:
        raise SnapshotError("INVALID_INPUT")
    source = await load_original_source(
        db,
        owner_id=current.user.id,
        submission_id=submission_id,
        question_id=question_id,
        course_id=course_id,
        binding=binding,
        lock=write,
    )
    designated = getattr(request.app.state, "quiz_test_course_version", None)
    if designated is not None and await designated(db, source.course_id) is not None:
        raise SnapshotError("NOT_FOUND")
    return source


def require_eligible(source: OriginalSource, operation: Operation) -> None:
    result = source.feedback["result"]
    if (
        (operation == "explanation" and result == "blank")
        or (operation in ("variant", "variant/answer") and result != "incorrect")
        or (operation == "bookmark" and result != "self")
    ):
        raise SnapshotError("NOT_ELIGIBLE")


def _command_path(source: OriginalSource, operation: Operation, origin: Origin) -> str:
    if operation in ("redo", "mark"):
        return f"/api/mistakes/{source.submission_id}/{source.question_id}/{origin}/{operation}"
    return (
        f"/api/courses/{source.course_id}/basic-quiz/submissions/"
        f"{source.submission_id}/items/{source.question_id}/{operation}"
    )


async def run_command(
    db: AsyncSession,
    request: Request,
    *,
    submission_id: UUID,
    question_id: str,
    operation: Operation,
    binding: SourceBinding,
    payload: dict[str, Any],
    execute: Callable[[OriginalSource], Awaitable[Receipt]],
    course_id: UUID | None = None,
    origin: Origin = "original",
) -> Receipt:
    """Authorize before replay; handler mutations and receipt live in the same transaction."""
    if request.method != "POST":
        raise SnapshotError("INVALID_INPUT")
    source = await resolve_source(
        db,
        request,
        submission_id=submission_id,
        question_id=question_id,
        course_id=course_id,
        binding=binding,
    )
    path = _command_path(source, operation, origin)
    key = request.headers.get("Idempotency-Key", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", key) or request.url.path != path:
        raise SnapshotError("INVALID_INPUT")
    if any(payload.get(name) != value for name, value in binding.model_dump().items()):
        raise SnapshotError("INVALID_INPUT")
    receipt_key = dict(owner=source.owner_id, path=path, key=document_digest(key))
    digest = document_digest(payload)
    async with db.begin_nested():
        await freeze_source(db, source=source)
        receipt = await one(
            db,
            """
            SELECT request_digest,status,response FROM followup_receipts
            WHERE owner_id=:owner AND method='POST' AND path=:path AND key_digest=:key
            """,
            **receipt_key,
        )
        if receipt is not None:
            if receipt["request_digest"] != digest:
                raise SnapshotError("KEY_REUSED")
            return Receipt(receipt["status"], receipt["response"])
        require_eligible(source, operation)
        result = await execute(source)
        await query(
            db,
            """
            INSERT INTO followup_receipts
              (owner_id,submission_id,question_id,version,method,path,key_digest,
               request_digest,status,response)
            VALUES (:owner,:submission,:question,:version,'POST',:path,:key,:digest,
                    :status,CAST(:response AS jsonb))
            """,
            **source.key(),
            path=path,
            key=receipt_key["key"],
            digest=digest,
            status=result.status,
            response=document_bytes(result.response).decode(),
        )
        return result


async def append_attempt(
    db: AsyncSession,
    *,
    source: OriginalSource,
    origin: Origin,
    answer: Answer,
    kind: Literal["variant", "redo"],
    evidence: Evidence | None = None,
) -> Attempt:
    """Append a local score from frozen content inside the authorized command transaction."""
    if source.rule_version != SCORING_RULE_VERSION:
        raise SnapshotError("UNAVAILABLE")
    await freeze_source(db, source=source)
    feedback = source.feedback
    job = None
    if origin == "variant":
        require_eligible(source, "variant")
        job = await one(
            db,
            f"""
            SELECT id,public_content,scoring_key FROM followup_jobs
            WHERE {_SCOPE} AND kind='variant' AND state IN ('ready','submitted') FOR UPDATE
            """,
            **source.key(),
        )
        if job is None:
            raise SnapshotError("NOT_READY")
        scoring = job["scoring_key"]
        if not all(
            name in scoring for name in ("reference", "explanation", "topics", "dimensions")
        ):
            raise SnapshotError("UNAVAILABLE")
        feedback = {
            name: scoring[name] for name in ("reference", "explanation", "topics", "dimensions")
        }
        feedback["question"] = job["public_content"]
    elif kind != "redo":
        raise SnapshotError("NOT_ELIGIBLE")
    if (
        kind == "redo"
        and await one(
            db,
            f"SELECT 1 FROM mistake_entries WHERE {_SCOPE} AND origin=:origin",
            **source.key(),
            origin=origin,
        )
        is None
    ):
        raise SnapshotError("NOT_FOUND")

    previous = await one(
        db,
        f"""SELECT ordinal,at FROM followup_attempts WHERE {_SCOPE} AND origin=:origin
            ORDER BY ordinal DESC LIMIT 1""",
        **source.key(),
        origin=origin,
    )
    if kind == "variant" and previous is not None:
        raise SnapshotError("ALREADY_SUBMITTED")
    q = feedback["question"]
    if origin == "variant" and q["kind"] not in ("single", "multiple", "judge", "fill"):
        raise SnapshotError("UNAVAILABLE")
    validate_draft(Draft(revision=0, focus=None, answers=[answer]), [q])
    try:
        reference = Answer(
            question_id=q["question_id"], version=q["version"], value=feedback["reference"]
        )
        validate_draft(Draft(revision=0, focus=None, answers=[reference]), [q])
    except (ValueError, SnapshotError):
        raise SnapshotError("UNAVAILABLE") from None
    result = _score(q["kind"], answer.value, reference.value)
    feedback = {**feedback, "result": result, "response": answer.value}
    evidence = evidence or Evidence()
    evidence_values = dict(
        reviewed_family=evidence.reviewed_family,
        novelty_check=evidence.novelty_check,
        hint_seen=evidence.hint_seen,
        topic_id=evidence.topic_id,
        target=evidence.target,
        review_version=evidence.review_version,
    )
    capable = (
        kind == "variant"
        and result in ("correct", "incorrect")
        and evidence.novelty_check == "distinct"
        and evidence.hint_seen is False
        and evidence.topic_id in {t["id"] for t in source.feedback["topics"]}
        and all(
            value and value.strip()
            for value in (evidence.reviewed_family, evidence.target, evidence.review_version)
        )
    )
    if capable:
        scope = [
            str(source.owner_id),
            str(source.course_id),
            evidence.topic_id,
            evidence.target,
            evidence.reviewed_family,
        ]
        await query(
            db,
            "SELECT pg_advisory_xact_lock(hashtextextended(:scope, 81))",
            scope=document_digest(scope),
        )
        capable = (
            await one(
                db,
                """
            SELECT 1 FROM followup_attempts WHERE owner_id=:owner AND course_id=:course
              AND topic_id=:topic AND target=:target AND reviewed_family=:family LIMIT 1
            """,
                owner=source.owner_id,
                course=source.course_id,
                topic=evidence.topic_id,
                target=evidence.target,
                family=evidence.reviewed_family,
            )
            is None
        )
    attempt_id = uuid4()
    ordinal = (previous["ordinal"] if previous else 0) + 1
    await allow_evaluation_signal(db)
    row = await one(
        db,
        """
        INSERT INTO followup_attempts
          (id,owner_id,submission_id,question_id,version,origin,ordinal,course_id,course_version,
           actual_question_id,actual_version,job_id,source,response,feedback,result,rule_version,
           reviewed_family,novelty_check,hint_seen,topic_id,target,review_version,first_independent,at)
        VALUES (:id,:owner,:submission,:question,:version,:origin,:ordinal,:course,:course_version,
                :actual,:actual_version,:job,:kind,CAST(:response AS jsonb),
                CAST(:feedback AS jsonb),
                :result,:rule,:reviewed_family,:novelty_check,:hint_seen,:topic_id,:target,
                :review_version,:independent,greatest(clock_timestamp(),:previous_at))
        RETURNING at
        """,
        **source.key(),
        id=attempt_id,
        origin=origin,
        ordinal=ordinal,
        course=source.course_id,
        course_version=source.course_version,
        actual=answer.question_id,
        actual_version=answer.version,
        job=job["id"] if job else None,
        kind=kind,
        response=document_bytes(answer.value).decode(),
        feedback=document_bytes(feedback).decode(),
        result=result,
        rule=source.rule_version,
        independent=capable,
        previous_at=previous["at"] if previous else source.submitted_at,
        **evidence_values,
    )
    if row is None:
        raise SnapshotError("UNAVAILABLE")
    return Attempt(attempt_id, origin, ordinal, kind, feedback, row["at"], capable)
