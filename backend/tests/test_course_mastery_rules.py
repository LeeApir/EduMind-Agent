import json
from dataclasses import replace
from datetime import UTC, datetime
from itertools import permutations, repeat
from pathlib import Path

import pytest

from app.services.course_mastery_rules import (
    CourseScope,
    Level,
    ScoredEvidence,
    project_course_mastery,
)

_EXAMPLES = json.loads(
    (Path(__file__).resolve().parents[2] / "docs/api/mastery.examples.json").read_text()
)
_ATTEMPTS = {
    key: {**_EXAMPLES["defaults"], **course["scope"], **attempt}
    for course in _EXAMPLES["courses"].values()
    for key, attempt in course["attempts"].items()
}


def _fact(attempt, part):
    return ScoredEvidence(
        scope=CourseScope(attempt["owner_id"], attempt["course_id"], attempt["course_version"]),
        topic_id=part["topic_id"],
        target_id=part["target_id"],
        question_id=attempt["question_id"],
        question_version=attempt["question_version"],
        attempt_id=attempt["attempt_id"],
        submission_id=attempt["source_ref"]["id"],
        submitted_at=datetime.fromisoformat(attempt["submitted_at"]),
        position=attempt["position"],
        reviewed_family=part["reviewed_family"],
        source=attempt["source"],
        result=part["result"],
    )


@pytest.mark.parametrize("case", _EXAMPLES["cases"], ids=lambda case: case["id"])
def test_replays_the_approved_target_examples(case):
    owner, course = "learner-01", case["course"]
    target = case.get("target", _EXAMPLES["courses"][course]["scope"])
    topic_id, target_id = target["topic_id"], target["target_id"]
    scope = CourseScope(owner, course, 1)
    facts = []
    for aid, disposition, expected in case["steps"]:
        if disposition == "counted":
            attempt = _ATTEMPTS[aid]
            (part,) = (part for part in attempt["attributions"] if part["target_id"] == target_id)
            facts.append(_fact(attempt, part))
        (node,) = project_course_mastery(scope, [(topic_id, [target_id])], reversed(facts))
        (result,) = node.targets
        # ADR0078 G supersedes the earlier example's first-error level.
        if expected[0] == "unassessed" and expected[-1]:
            expected = ["not_mastered", *expected[1:]]
        assert [
            result.level,
            result.correct_streak,
            result.error_streak,
            result.review_suggested,
            result.correct_count,
            result.evidence_count,
        ] == expected, aid


def _new_fact(target, order, result, *, scope=CourseScope("learner-01", "stack", 1)):
    ident = f"{target}-{order:02}"
    return ScoredEvidence(
        scope,
        "stack-order",
        target,
        ident,
        1,
        ident,
        ident,
        datetime(2026, 12, 27, tzinfo=UTC),
        1,
        ident,
        "basic_quiz",
        result,
    )


@pytest.mark.parametrize(
    ("levels", "overall", "assessed"),
    [
        ([Level.UNASSESSED, Level.UNASSESSED], Level.UNASSESSED, 0),
        ([Level.PROFICIENT, Level.UNASSESSED, Level.UNASSESSED], Level.PROFICIENT, 1),
        ([Level.INITIAL, Level.BASIC, Level.PROFICIENT], Level.BASIC, 3),
        ([Level.PROFICIENT, Level.INITIAL, Level.UNASSESSED], Level.INITIAL, 2),
        ([Level.NOT_MASTERED, Level.INITIAL, Level.BASIC, Level.PROFICIENT], Level.INITIAL, 4),
        ([], Level.UNASSESSED, 0),
    ],
)
def test_median_of_graded_targets_and_all_coverage_counts(levels, overall, assessed):
    sequences = {
        Level.UNASSESSED: [],
        Level.NOT_MASTERED: list(repeat("incorrect", 8)),
        Level.INITIAL: ["correct"],
        Level.BASIC: ["correct", "correct"],
        Level.PROFICIENT: list(repeat("correct", 6)),
    }
    targets = [str(i) for i in range(len(levels))]
    facts = [
        _new_fact(target, i, result)
        for target, level in zip(targets, levels, strict=True)
        for i, result in enumerate(sequences[level])
    ]
    scope = CourseScope("learner-01", "stack", 1)
    for order in permutations(targets):
        (topic,) = project_course_mastery(scope, [("stack-order", [*order, *order])], facts)
        assert (topic.level, topic.assessed_target_count, topic.target_count) == (
            overall,
            assessed,
            len(levels),
        )
        assert topic.review_suggested == any(
            level is Level.NOT_MASTERED for level in levels
        )
        assert {t.target_id: t.level for t in topic.targets} == dict(zip(targets, levels))


def test_scope_replay_conflicts_duplicate_questions_and_recompute_after_revocation():
    valid = [_new_fact("pop", i, "correct") for i in range(3)]
    first, second, third = valid
    other = _new_fact("empty", 3, "incorrect")
    conflicting = replace(other, result="correct")
    redundant = replace(first, attempt_id="redundant", submission_id="zz", reviewed_family="new")
    isolated = [
        replace(other, scope=replace(first.scope, owner_id="learner-02")),
        replace(other, scope=replace(first.scope, course_id="banker")),
        replace(other, scope=replace(first.scope, course_version=2)),
    ]
    topics = [("stack-order", ["pop", "empty"])]
    (summary,) = project_course_mastery(
        first.scope, topics, [*isolated, third, other, first, redundant, first, second, conflicting]
    )
    pop, empty = summary.targets
    assert summary.level == Level.PROFICIENT
    assert not summary.review_suggested
    assert pop.evidence == tuple(valid)
    assert empty.evidence_count == 0
    (rebuilt,) = project_course_mastery(first.scope, topics, [first, third, other])
    assert rebuilt.level == Level.NOT_MASTERED
    assert rebuilt.assessed_target_count == 2
    assert rebuilt.review_suggested and rebuilt.targets[1].error_streak == 1


def test_mixed_topic_stream_keeps_real_targets_and_rejects_duplicate_evidence():
    first = replace(_new_fact("pop", 1, "correct"), shape="pop-order")
    topic_only = replace(
        _new_fact("pop", 2, "correct"), target_id=None, reviewed_family=None, shape="derive-top",
    )
    repeat = replace(
        topic_only, question_id="new-copy", attempt_id="copy", submission_id="zz",
    )
    ambiguous = replace(
        topic_only, target_id="empty", reviewed_family="other", result="incorrect",
    )
    topics = [("stack-order", ["pop", "empty"])]
    (mixed,) = project_course_mastery(
        first.scope, topics, [repeat, topic_only, first, topic_only],
    )
    assert mixed.level is Level.BASIC
    assert mixed.topic_evidence == (topic_only,)
    assert mixed.assessed_target_count == 1
    assert mixed.targets[0].evidence == (first,)
    assert mixed.targets[1].level is Level.UNASSESSED

    (safe,) = project_course_mastery(first.scope, topics, [first, ambiguous, topic_only])
    assert safe.level is Level.INITIAL
    assert not safe.topic_evidence
