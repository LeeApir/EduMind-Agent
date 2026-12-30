"""Read and normalize current-course evidence from its immutable source records."""

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, cast, get_args
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.basic_quiz_drafts import Answer, Draft, validate_draft
from app.services.basic_quiz_store import SCORING_RULE_VERSION
from app.services.basic_quiz_submissions import _score
from app.services.course_mastery_review import Ability, question_shape
from app.services.course_mastery_rules import CourseScope, ScoredEvidence
from app.services.course_step_store import document_digest, query
from app.services.course_topics import TopicManifest, TopicWork
from app.services.free_course_snapshots import SnapshotError
from app.services.mastery_annotations import AnnotationKey, read_annotation_binding
from app.services.quiz_followup_common import load_original_source, require_eligible

ObjectiveResult = Literal["correct", "incorrect"]
ABILITIES: tuple[Ability, ...] = get_args(Ability)


@dataclass(frozen=True, slots=True)
class SourceAttempt:
    key: AnnotationKey
    attempt_id: str
    submission_id: str
    submitted_at: datetime
    position: int
    feedback: Mapping[str, Any]
    scoring: Mapping[str, Any]
    first_attempt: bool | None
    hint_seen: bool | None
    # Only a source with independently frozen part scores can supply non-whole results.
    part_scores: Mapping[str, tuple[ObjectiveResult, str]] | None = None


@dataclass(frozen=True, slots=True)
class VerifiedEvidence:
    fact: ScoredEvidence
    source_id: UUID
    prompt: str
    response: Any
    part_id: str = "whole"
    primary_ability: Ability | None = None


def objective_result(attempt: SourceAttempt) -> ObjectiveResult | None:
    """Recompute the objective result against the frozen key, if available."""
    feedback, key = attempt.feedback, attempt.key
    question = feedback["question"]
    response = feedback.get("response")
    if (
        response is None
        or question["kind"] == "essay"
        or question["question_id"] != key.question_id
        or question["version"] != key.question_version
        or attempt.scoring["reference"] != feedback["reference"]
        or attempt.scoring["explanation"] != feedback["explanation"]
        or attempt.scoring["dimensions"] != feedback["dimensions"]
    ):
        return None
    scoring = attempt.scoring
    expected_topics = scoring.get("topic_ids")
    if expected_topics is None:
        expected_topics = [topic["id"] for topic in scoring["topics"]]
    if expected_topics != [topic["id"] for topic in feedback["topics"]]:
        return None
    answer = Answer(question_id=key.question_id, version=key.question_version, value=response)
    reference = Answer(
        question_id=key.question_id, version=key.question_version, value=scoring["reference"]
    )
    for value in (answer, reference):
        validate_draft(Draft(revision=0, focus=None, answers=[value]), [question])
    result = _score(question["kind"], answer.value, reference.value)
    if result != feedback["result"]:
        return None
    if result == "correct":
        return "correct"
    return "incorrect" if result == "incorrect" else None


def normalize_attempt(
    attempt: SourceAttempt,
    manifest: TopicManifest,
    annotations: Sequence[Mapping[str, Any]],
) -> tuple[VerifiedEvidence, ...]:
    """Accept only externally bound marks and independently verifiable server scores."""
    key = attempt.key
    if (
        not annotations
        or attempt.first_attempt is not True
        or attempt.hint_seen is not False
        or key.course_version != manifest.course_version
    ):
        return ()
    try:
        whole_result = objective_result(attempt) if attempt.part_scores is None else None
        links = {link["id"] for link in attempt.feedback["topics"]}
        question = attempt.feedback["question"]
        if (question["question_id"], question["version"]) != (
            key.question_id,
            key.question_version,
        ):
            return ()
        counts = Counter(a.get("topic_id") for a in annotations)
    except (KeyError, AttributeError, TypeError, ValueError, SnapshotError):
        return ()

    targets = {topic.id: topic.target_ids() for topic in manifest.topics if topic.scenes}
    verified = []
    for mark in annotations:
        topic, target = mark.get("topic_id"), mark.get("target_id")
        part = mark.get("part_id")
        family = mark.get("reviewed_family")
        ref = mark.get("scoring_ref")
        if (
            not isinstance(topic, str)
            or topic not in links
            or counts[topic] != 1
            or not isinstance(target, str)
            or target not in targets.get(topic, ())
            or not isinstance(family, str)
            or not family.strip()
            or not isinstance(ref, str)
            or not ref.strip()
            or not mark.get("review_version")
            or mark.get("novelty_check") != "distinct"
        ):
            continue
        if attempt.part_scores is not None:
            score = attempt.part_scores.get(part) if isinstance(part, str) else None
            result = score[0] if score is not None and score[1] == ref else None
        else:
            # One total score can support a single independently audited whole target.
            result = whole_result if part == "whole" and len(annotations) == 1 else None
        if result is None or not isinstance(part, str):
            continue
        ability = mark.get("primary_ability")
        # The whole mark references the reviewed candidate, whose digest differs
        # from the published surface. Its frozen key is checked by read_annotations.
        if ability not in ABILITIES:
            ability = None
        fact = ScoredEvidence(
            scope=CourseScope(str(key.owner_id), str(key.course_id), key.course_version),
            topic_id=topic,
            target_id=target,
            question_id=key.question_id,
            question_version=key.question_version,
            attempt_id=attempt.attempt_id,
            submission_id=attempt.submission_id,
            submitted_at=attempt.submitted_at,
            position=attempt.position,
            reviewed_family=family,
            source=key.source,
            result=result,
            shape=document_digest(question_shape(question)),
        )
        verified.append(
            VerifiedEvidence(
                fact, key.source_id, question["prompt"], attempt.feedback.get("response"),
                part_id=part,
                primary_ability=cast(Ability | None, ability),
            )
        )
    return tuple(verified)


def _normalize_topic_attempt(
    attempt: SourceAttempt, manifest: TopicManifest,
) -> tuple[VerifiedEvidence, ...]:
    """A verified whole score may support topic links without assigning a target."""
    key = attempt.key
    if (
        attempt.first_attempt is not True or attempt.hint_seen is not False
        or key.course_version != manifest.course_version or attempt.part_scores is not None
    ):
        return ()
    try:
        result = objective_result(attempt)
        if result is None:
            return ()
        question = attempt.feedback["question"]
        shape = document_digest(question_shape(question))
        linked = {link["id"] for link in attempt.feedback["topics"]}
    except (KeyError, AttributeError, TypeError, ValueError, SnapshotError):
        return ()
    scope = CourseScope(str(key.owner_id), str(key.course_id), key.course_version)
    return tuple(
        VerifiedEvidence(
            ScoredEvidence(
                scope, topic.id, None, key.question_id, key.question_version,
                attempt.attempt_id, attempt.submission_id, attempt.submitted_at,
                attempt.position, None, key.source, result, shape,
            ),
            key.source_id, question["prompt"], attempt.feedback.get("response"),
        )
        for topic in manifest.topics if topic.scenes and topic.id in linked
    )


async def _original_attempts(
    db: AsyncSession,
    owner: UUID,
    course: UUID,
    version: str,
) -> list[SourceAttempt]:
    rows = (
        (
            await query(
                db,
                """
        SELECT s.id AS submission,p.id AS paper,q.item->>'question_id' AS question_id,
               q.n AS position,k.rule_version,k.items->(q.n::int-1) AS scoring
        FROM basic_quiz_submissions s
        JOIN basic_quiz_papers p ON p.id=s.paper_id
        JOIN basic_quiz_scoring_keys k ON k.paper_id=p.id
        CROSS JOIN LATERAL jsonb_array_elements(p.questions) WITH ORDINALITY AS q(item,n)
        WHERE s.owner_id=:owner AND p.course_id=:course AND p.course_version=:version
    """,
                owner=owner,
                course=course,
                version=version,
            )
        )
        .mappings()
        .all()
    )
    attempts = []
    for row in rows:
        if row["rule_version"] != SCORING_RULE_VERSION:
            continue
        try:
            source = await load_original_source(
                db,
                owner_id=owner,
                course_id=course,
                submission_id=row["submission"],
                question_id=row["question_id"],
            )
        except SnapshotError:
            continue
        key = AnnotationKey(
            owner,
            course,
            version,
            "basic_quiz",
            source.paper_id,
            source.question_id,
            source.version,
        )
        # The published paper has no pre-submit answer surface. Equivalent topics
        # and solution-bearing repeats are excluded by the publication's comparison.
        attempts.append(
            SourceAttempt(
                key,
                f"{source.submission_id}:{source.question_id}",
                str(source.submission_id),
                source.submitted_at,
                row["position"],
                source.feedback,
                row["scoring"],
                True,
                False,
            )
        )
    return attempts


async def _variant_attempts(
    db: AsyncSession,
    owner: UUID,
    course: UUID,
    version: str,
) -> list[SourceAttempt]:
    rows = (
        (
            await query(
                db,
                """
        SELECT a.id,a.submission_id,a.question_id AS original_id,a.version AS original_version,
               a.job_id,a.actual_question_id,a.actual_version,a.at,a.feedback,a.response,
               a.rule_version,a.hint_seen,j.public_content,j.scoring_key,j.published_generation,
               j.generation
        FROM followup_attempts a JOIN followup_jobs j ON j.id=a.job_id
        WHERE a.owner_id=:owner AND a.course_id=:course AND a.course_version=:version
          AND a.source='variant' AND a.ordinal=1 AND j.kind='variant' AND j.state='submitted'
    """,
                owner=owner,
                course=course,
                version=version,
            )
        )
        .mappings()
        .all()
    )
    attempts = []
    for row in rows:
        try:
            source = await load_original_source(
                db,
                owner_id=owner,
                course_id=course,
                submission_id=row["submission_id"],
                question_id=row["original_id"],
            )
            require_eligible(source, "variant")
        except SnapshotError:
            continue
        feedback = row["feedback"]
        if (
            source.course_version != version
            or source.version != row["original_version"]
            or row["generation"] != row["published_generation"]
            or row["rule_version"] != source.rule_version
            or feedback.get("question") != row["public_content"]
            or feedback.get("response") != row["response"]
        ):
            continue
        key = AnnotationKey(
            owner,
            course,
            version,
            "variant",
            row["job_id"],
            row["actual_question_id"],
            row["actual_version"],
        )
        attempts.append(
            SourceAttempt(
                key,
                str(row["id"]),
                str(row["id"]),
                row["at"],
                1,
                feedback,
                row["scoring_key"],
                True,
                row["hint_seen"],
            )
        )
    return attempts


async def _personalized_attempts(
    db: AsyncSession,
    owner: UUID,
    course: UUID,
    version: str,
) -> list[SourceAttempt]:
    rows = (
        (
            await query(
                db,
                """
        SELECT a.*,j.question,j.scoring_key FROM personalized_attempts a
        JOIN personalized_jobs j ON j.id=a.job_id
        WHERE a.owner_id=:owner AND a.course_id=:course AND a.course_version=:version
          AND a.ordinal=1 AND j.state='submitted'
    """,
                owner=owner,
                course=course,
                version=version,
            )
        )
        .mappings()
        .all()
    )
    attempts = []
    for row in rows:
        feedback = row["feedback"]
        if (
            document_digest(feedback) != row["digest"]
            or feedback.get("question") != row["question"]
            or row["rule_version"] != SCORING_RULE_VERSION
        ):
            continue
        key = AnnotationKey(
            owner,
            course,
            version,
            "personalized",
            row["job_id"],
            row["question_id"],
            row["question_version"],
        )
        attempts.append(
            SourceAttempt(
                key,
                str(row["id"]),
                str(row["id"]),
                row["submitted_at"],
                1,
                feedback,
                row["scoring_key"],
                True,
                row["hint_seen"],
            )
        )
    return attempts


async def read_scoped_attempts(
    db: AsyncSession, owner: UUID, work: TopicWork,
) -> list[SourceAttempt]:
    """Read frozen first submissions for an already-authorized course and version."""
    course, version = work.source.course_id, work.source.version
    return [
        *await _original_attempts(db, owner, course, version),
        *await _variant_attempts(db, owner, course, version),
        *await _personalized_attempts(db, owner, course, version),
    ]


async def read_scoped_evidence(
    db: AsyncSession,
    owner: UUID,
    work: TopicWork,
    *,
    attempts: list[SourceAttempt] | None = None,
    include_topic_only: bool = False,
) -> tuple[VerifiedEvidence, ...]:
    """The caller must obtain work through the current owner-checked course reader."""
    if work.manifest is None:
        return ()
    if attempts is None:
        attempts = await read_scoped_attempts(db, owner, work)

    def order(attempt: SourceAttempt) -> tuple[datetime, str, int, str]:
        return attempt.submitted_at, attempt.submission_id, attempt.position, attempt.attempt_id

    evidence: list[VerifiedEvidence] = []
    earlier_families: set[tuple[str, str, str]] = set()
    earlier_shapes: set[tuple[str, str | None, str]] = set()
    earlier_topic_shapes: set[tuple[str, str]] = set()
    earlier_questions: set[tuple[str, str]] = set()
    for attempt in sorted(attempts, key=order):
        key = attempt.key
        if (key.owner_id, key.course_id, key.course_version) != (
            owner, work.source.course_id, work.source.version,
        ):
            continue
        binding = await read_annotation_binding(db, key, attempt.scoring)
        annotations = binding or []
        records = (
            _normalize_topic_attempt(attempt, work.manifest)
            if include_topic_only and binding is None
            else normalize_attempt(attempt, work.manifest, annotations)
        )
        for record in records:
            fact = record.fact
            family = (fact.topic_id, fact.target_id, fact.reviewed_family)
            shape = fact.shape or ""
            if (
                family not in earlier_families
                and (fact.topic_id, fact.target_id, shape) not in earlier_shapes
                and (fact.topic_id, None, shape) not in earlier_shapes
                and (not include_topic_only
                     or (fact.topic_id, fact.question_id) not in earlier_questions)
                and (fact.target_id is not None
                     or (fact.topic_id, shape) not in earlier_topic_shapes)
            ):
                evidence.append(record)
        # A previous submission with the same solution may already have returned feedback.
        # Without positive delivery evidence it still prevents claiming a later independent
        # first attempt. This applies even if the previous result was excluded or blank.
        try:
            question = attempt.feedback["question"]
            if question["kind"] == "essay":
                continue
            shape = document_digest(question_shape(question))
            targets: dict[str, str] = {}
            for mark in annotations:
                topic_id, target_id, family_id = (
                    mark.get("topic_id"), mark.get("target_id"), mark.get("reviewed_family"),
                )
                if (
                    isinstance(topic_id, str) and isinstance(target_id, str)
                    and isinstance(family_id, str)
                    and mark.get("novelty_check") in ("distinct", "equivalent")
                ):
                    earlier_families.add((topic_id, target_id, family_id))
                    if mark.get("part_id") == "whole" and len(annotations) == 1:
                        targets[topic_id] = target_id
            for link in attempt.feedback["topics"]:
                topic_id = link["id"]
                earlier_shapes.add((topic_id, targets.get(topic_id), shape))
                earlier_topic_shapes.add((topic_id, shape))
                earlier_questions.add((topic_id, key.question_id))
        except (KeyError, AttributeError, TypeError, ValueError):
            continue
    return tuple(evidence)
