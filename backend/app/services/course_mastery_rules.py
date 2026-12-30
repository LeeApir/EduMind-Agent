"""Pure course-local mastery projection for authorized, normalized evidence."""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal


class Level(StrEnum):
    UNASSESSED = "unassessed"
    NOT_MASTERED = "not_mastered"
    INITIAL = "initial"
    BASIC = "basic"
    PROFICIENT = "proficient"


_LEVELS: tuple[Level, ...] = tuple(Level)
_RANK = {level: index for index, level in enumerate(_LEVELS)}


@dataclass(frozen=True, slots=True)
class CourseScope:
    owner_id: str
    course_id: str
    course_version: str | int


@dataclass(frozen=True, slots=True)
class ScoredEvidence:
    """One independently scored attribution after provenance and access checks."""

    scope: CourseScope
    topic_id: str
    target_id: str | None
    question_id: str
    question_version: int
    attempt_id: str
    submission_id: str
    submitted_at: datetime
    position: int
    reviewed_family: str | None
    source: str
    result: Literal["correct", "incorrect"]
    shape: str | None = None


@dataclass(frozen=True, slots=True)
class TargetResult:
    target_id: str | None
    level: Level
    correct_streak: int
    error_streak: int
    review_suggested: bool
    correct_count: int
    evidence_count: int
    evidence: tuple[ScoredEvidence, ...]


@dataclass(frozen=True, slots=True)
class TopicResult:
    topic_id: str
    level: Level
    assessed_target_count: int
    target_count: int
    review_suggested: bool
    targets: tuple[TargetResult, ...]
    topic_evidence: tuple[ScoredEvidence, ...] = ()


def _order(fact: ScoredEvidence) -> tuple[datetime, str, int, str]:
    return fact.submitted_at, fact.submission_id, fact.position, fact.attempt_id


def _target_result(target_id: str | None, facts: Iterable[ScoredEvidence]) -> TargetResult:
    level = Level.UNASSESSED
    correct_streak = error_streak = correct_count = 0
    review_suggested = False
    counted = []
    seen_families: set[str] = set()
    seen_questions: set[str] = set()
    seen_shapes: set[str] = set()
    for fact in sorted(facts, key=_order):
        if (
            fact.question_id in seen_questions
            or (fact.reviewed_family is not None and fact.reviewed_family in seen_families)
            or (fact.shape is not None and fact.shape in seen_shapes)
        ):
            continue
        counted.append(fact)
        seen_questions.add(fact.question_id)
        if fact.shape is not None:
            seen_shapes.add(fact.shape)
        if fact.reviewed_family is not None:
            seen_families.add(fact.reviewed_family)
        if fact.result == "correct":
            correct_count += 1
            correct_streak += 1
            error_streak = 0
            review_suggested = False
            if level is Level.BASIC and correct_streak < 2:
                continue
            rank = max(_RANK[level] + 1, _RANK[Level.INITIAL])
            level = _LEVELS[min(rank, _RANK[Level.PROFICIENT])]
        else:
            correct_streak = 0
            error_streak += 1
            review_suggested = True
            if level is Level.UNASSESSED:
                level = Level.NOT_MASTERED
            if error_streak == 2:
                level = _LEVELS[max(_RANK[Level.NOT_MASTERED], _RANK[level] - 1)]
                error_streak = 0
    return TargetResult(
        target_id,
        level,
        correct_streak,
        error_streak,
        review_suggested,
        correct_count,
        len(counted),
        tuple(counted),
    )


def summarize_topic(
    topic_id: str, targets: Sequence[TargetResult],
    unmarked_facts: Sequence[ScoredEvidence] = (),
) -> TopicResult:
    unique = tuple({target.target_id: target for target in targets}.values())
    ranks = sorted(_RANK[target.level] for target in unique if target.level is not Level.UNASSESSED)
    level = _LEVELS[ranks[(len(ranks) - 1) // 2]] if ranks else Level.UNASSESSED
    review = any(target.review_suggested for target in unique)
    topic_evidence = ()
    if unmarked_facts:
        aggregate = _target_result(None, [
            *unmarked_facts, *(fact for target in unique for fact in target.evidence),
        ])
        topic_evidence = tuple(fact for fact in aggregate.evidence if fact.target_id is None)
        if topic_evidence:
            level = aggregate.level
            review = aggregate.review_suggested or review
    return TopicResult(
        topic_id,
        level,
        len(ranks),
        len(unique),
        review,
        unique,
        topic_evidence,
    )


def project_course_mastery(
    scope: CourseScope,
    topics: Iterable[tuple[str, Sequence[str]]],
    evidence: Iterable[ScoredEvidence],
) -> tuple[TopicResult, ...]:
    """Rebuild the current view, passing only evidence whose source remains readable."""
    facts_by_attempt: dict[tuple[str, str], set[ScoredEvidence]] = defaultdict(set)
    for fact in evidence:
        if fact.scope == scope:
            facts_by_attempt[(fact.attempt_id, fact.topic_id)].add(fact)
    by_target: dict[tuple[str, str | None], list[ScoredEvidence]] = defaultdict(list)
    for candidates in facts_by_attempt.values():
        # A conflicting replay or ambiguous same-topic attribution provides no evidence.
        if len(candidates) == 1:
            (fact,) = candidates
            by_target[(fact.topic_id, fact.target_id)].append(fact)

    return tuple(
        summarize_topic(
            topic_id,
            [
                _target_result(target, by_target[(topic_id, target)])
                for target in dict.fromkeys(targets)
            ],
            by_target[(topic_id, None)],
        )
        for topic_id, targets in topics
    )
