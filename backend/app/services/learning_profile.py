"""Read the current course's verified learning-profile facts without side effects."""

from collections import defaultdict, deque
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.course_analysis import analysis_work
from app.services.course_analysis_attempts import RelatedAttempt, read_redos
from app.services.course_analysis_quizzes import checked_item
from app.services.course_mastery_evidence import (
    ABILITIES,
    SourceAttempt,
    VerifiedEvidence,
    objective_result,
    read_scoped_attempts,
    read_scoped_evidence,
)
from app.services.course_mastery_review import Ability
from app.services.course_mastery_rules import CourseScope, ScoredEvidence
from app.services.course_step_store import document_digest
from app.services.course_topics import TopicWork
from app.services.free_course_snapshots import SnapshotError
from app.services.personalized_scope import Designated
from app.services.profile_abilities import read_ability

WINDOW = 10


@dataclass(frozen=True, slots=True)
class AttemptBasis:
    source: str
    attempt_id: str
    position: int
    submitted_at: datetime
    result: str | None

    def ref(self, scope: CourseScope) -> dict[str, str | int]:
        return {
            "course_id": scope.course_id, "course_version": scope.course_version,
            "source": self.source, "attempt_id": self.attempt_id,
        }

    def public(self, scope: CourseScope) -> dict[str, Any]:
        return {
            "ref": self.ref(scope), "position": self.position, "result": self.result,
            "submitted_at": self.submitted_at.isoformat(),
        }


@dataclass(frozen=True, slots=True)
class IndependentAttempt:
    basis: AttemptBasis
    primary_ability: Ability | None
    attributions: tuple[ScoredEvidence, ...]
    source_digest: str


@dataclass(frozen=True, slots=True)
class RedoBasis:
    basis: AttemptBasis
    original: AttemptBasis


@dataclass(frozen=True, slots=True)
class LearningProfileFacts:
    scope: CourseScope
    independent: tuple[IndependentAttempt, ...]
    redos: tuple[RedoBasis, ...]

    @property
    def topic_ids(self) -> tuple[str, ...]:
        return tuple(sorted({
            attribution.topic_id
            for attempt in self.independent
            for attribution in attempt.attributions
        }))

    def summary(self) -> dict[str, Any]:
        """Return behavior counts and six radar axes, without answer content."""
        windows = {ability: deque[AttemptBasis](maxlen=WINDOW) for ability in ABILITIES}
        for attempt in self.independent:
            if attempt.primary_ability is not None:
                windows[attempt.primary_ability].append(attempt.basis)

        dimensions = []
        for ability, attempts in windows.items():
            n = len(attempts)
            k = sum(attempt.result == "correct" for attempt in attempts)
            dimensions.append({
                "ability": ability, "correct_count": k, "evidence_count": n,
                "plot_value": (k + 1) / (n + 2) if n else None,
                "attempts": [attempt.public(self.scope) for attempt in attempts],
            })
        original_mistakes = {
            (redo.original.source, redo.original.attempt_id) for redo in self.redos
        }
        return {
            "course_id": self.scope.course_id, "course_version": self.scope.course_version,
            "behaviors": {
                "independent": {"count": len(self.independent), "state": "ready"},
                # hint_seen is an independence fence, not a direct hint delivery receipt.
                "hint": {"count": None, "state": "unavailable"},
                "redo": {"count": len(original_mistakes), "state": "ready"},
                "topics": {"count": len(self.topic_ids), "state": "ready"},
            },
            "dimensions": dimensions,
        }


def _independent_attempts(
    attempts: Sequence[SourceAttempt], records: Sequence[VerifiedEvidence]
) -> tuple[IndependentAttempt, ...]:
    by_attempt: dict[tuple[str, str], list[VerifiedEvidence]] = defaultdict(list)
    for record in records:
        fact = record.fact
        by_attempt[(fact.source, fact.attempt_id)].append(record)

    seen_questions: set[str] = set()
    independent = []
    for attempt in sorted(
        attempts, key=lambda a: (a.submitted_at, a.submission_id, a.position, a.attempt_id)
    ):
        key = attempt.key
        if key.question_id in seen_questions:
            continue
        seen_questions.add(key.question_id)
        matching = by_attempt.get((key.source, attempt.attempt_id))
        if not matching:
            continue

        first = matching[0]
        # Multiple targets can share one part. A multi-part score has no reviewed
        # representative in the current contract.
        single_score = attempt.part_scores is None or len(attempt.part_scores) == 1
        consistent = all(
            (record.part_id, record.primary_ability, record.fact.result)
            == (first.part_id, first.primary_ability, first.fact.result)
            for record in matching
        )
        representative = first if single_score and consistent else None
        basis = AttemptBasis(
            key.source, attempt.attempt_id, attempt.position, attempt.submitted_at,
            representative.fact.result if representative is not None else None,
        )
        independent.append(IndependentAttempt(
            basis, representative.primary_ability if representative is not None else None,
            tuple(record.fact for record in matching),
            document_digest([attempt.feedback, attempt.scoring, attempt.part_scores]),
        ))
    return tuple(independent)


def _redo_basis(related: Sequence[RelatedAttempt]) -> tuple[RedoBasis, ...]:
    redos = {}
    for redo in related:
        parent = redo.parent
        if parent is None or redo.feedback is None:
            continue
        try:
            if objective_result(parent) != "incorrect":
                continue
            result = checked_item(redo.feedback)["result"]
        except (KeyError, TypeError, ValueError, SnapshotError):
            continue
        if result != redo.result:
            continue
        redos[redo.attempt_id] = RedoBasis(
            AttemptBasis(redo.source, redo.attempt_id, redo.position, redo.submitted_at, result),
            AttemptBasis(
                parent.key.source, parent.attempt_id, parent.position, parent.submitted_at,
                "incorrect",
            ),
        )
    return tuple(redos.values())


async def read_profile_facts(
    db: AsyncSession, owner: UUID, course: UUID, *, designated: Designated | None
) -> LearningProfileFacts:
    """Recheck ownership, current material and all source evidence on each read."""
    work = await analysis_work(db, owner, course, designated=designated)
    return await project_profile_facts(db, owner, work)


async def project_profile_facts(
    db: AsyncSession, owner: UUID, work: TopicWork, *, attempts: list[SourceAttempt] | None = None,
) -> LearningProfileFacts:
    """Project evidence in the caller's current, owner-authorized course snapshot."""
    if attempts is None:
        attempts = await read_scoped_attempts(db, owner, work)
    course = work.source.course_id
    records = await read_scoped_evidence(db, owner, work, attempts=attempts, include_topic_only=True)
    independent = _independent_attempts(attempts, records)
    sources = {(a.key.source, a.attempt_id): a for a in attempts}
    labeled = []
    for item in independent:
        attempt = sources[(item.basis.source, item.basis.attempt_id)]
        if item.basis.result is not None and attempt.part_scores is None:
            ability = await read_ability(db, attempt.key, attempt.feedback["question"], attempt.scoring)
            if ability is not None:
                item = replace(item, primary_ability=(
                    ability if item.primary_ability in (None, ability) else None
                ))
        labeled.append(item)
    redos = await read_redos(db, owner, work, None, attempts)
    return LearningProfileFacts(
        CourseScope(str(owner), str(course), work.source.version),
        tuple(labeled),
        _redo_basis(sorted(redos, key=RelatedAttempt.order)),
    )
