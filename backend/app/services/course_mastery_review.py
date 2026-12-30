"""Optional reviewed attributions bound to the frozen question and its scoring key."""

import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal
from uuid import UUID

from pydantic import Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.course_step_store import document_bytes, document_digest, query
from app.services.course_topics import StrictModel, Text, TopicManifest

_INVENTORY_LIMIT = 24
_INVENTORY_BYTES = 16_000
_NUMBERS = re.compile(r"\d+(?:[.,]\d+)*")
_SPACE = re.compile(r"\s+")
MARKING_INSTRUCTIONS = (
    "For mastery only, propose the grounded topic_id, its exact assessment_goal, the "
    "primary_ability, and the decision structure of the objectively scored whole answer. "
    "The reviewer must compare each supplied mastery_comparison item under that goal. "
    "For each item use comparison entries whose candidate_keys contain that item's address "
    "digest (mastery_candidate_key for a single variant). A digest in unavailable_candidates "
    "must receive no marking. In mastery, comparisons maps "
    "each of those keys to distinct "
    "or equivalent. Use equivalent for the same decision structure, including changes "
    "of names, numbers or option order. Use distinct only for a verified change in the "
    "inputs, branches, steps or judgment. If evidence is missing, return no marking. "
    "Optionally report decision_steps as the complete set of indispensable kinds of decision "
    "in the actual worked solution. Omit it if a category is uncertain or multiple methods "
    "would give different sets; format, vocabulary and difficulty cannot change the set. "
    "The reviewer must independently confirm the complete proposed set or omit the marking "
    "when comparisons were scoped using that set. Never use steps as a topic label or family name. "
    "Never infer attribution from a topic tag or from an unscored part of the reasoning. "
    "Mark only independent objective grading. Mastery marking is optional and cannot reject "
    "a valid question. Independently of mastery, the optional top-level primary_ability "
    "field identifies the single dominant capability required by the objectively scored "
    "whole answer. The reviewer independently confirms the proposed primary_ability "
    "or omits it when uncertain or conflicting. Do not infer from difficulty or format."
)


DecisionStep = Literal[
    "compare_inequality",
    "apply_order_constraint",
    "update_state",
    "branch_on_condition",
    "combine_interacting_states",
    "search_valid_sequence",
    "check_invariant",
    "find_counterexample",
    "count_discrete_outcomes",
    "trace_call_return",
    "identify_failed_step",
    "invert_transition",
    "compute_arithmetic",
]

Ability = Literal[
    "concept_understanding",
    "logical_reasoning",
    "error_diagnosis",
    "process_tracking",
    "integrated_application",
    "knowledge_transfer",
]


class MasteryMark(StrictModel):
    topic_id: Text
    target_id: Text
    decision_structure: Text
    decision_steps: list[DecisionStep] = Field(
        default_factory=list, max_length=13, exclude_if=lambda steps: not steps
    )
    primary_ability: Ability | None = None
    comparisons: dict[str, Literal["distinct", "equivalent"]] = Field(
        default_factory=dict, max_length=_INVENTORY_LIMIT
    )


def optional_marking(value: object) -> MasteryMark | None:
    try:
        return MasteryMark.model_validate(value)
    except ValidationError:
        return None


def question_shape(question: Mapping[str, Any]) -> tuple[str, str, tuple[str, ...]]:
    def text(value: str) -> str:
        return _NUMBERS.sub("#", _SPACE.sub("", value.casefold()))

    return (
        question["kind"],
        text(question["prompt"]),
        tuple(
            sorted(
                text(option["label"] if isinstance(option, dict) else option)
                for option in question.get("options", [])
            )
        ),
    )


def _reviewed_path(mark: MasteryMark) -> tuple[str, ...]:
    return tuple(sorted(set(mark.decision_steps)))


async def comparison_inventory(
    db: AsyncSession,
    owner: UUID,
    course: UUID,
    version: str,
    candidates: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]] | None:
    """Select complete, bounded comparisons for these exact candidates.

    All relevant frozen sources are examined locally. Only positively verified
    unrelated goals or different indispensable steps can avoid a model comparison.
    Unknown histories compete for the bounded review budget rather than being dropped.
    """
    subjects = [
        (document_digest(question), question_shape(question), proposal)
        for question in candidates
        if question.get("kind") != "essay"
        and (proposal := optional_marking(question.get("mastery"))) is not None
        and question.get("topic_ids") == [proposal.topic_id]
    ]
    if not subjects:
        return []
    rows = (
        await query(
            db,
            """
        WITH history AS (
          SELECT 'basic_quiz' AS source, p.id, q.item AS question,
                 k.items->(q.n::int - 1) AS scoring
          FROM basic_quiz_papers p
          JOIN basic_quiz_scoring_keys k ON k.paper_id=p.id
          CROSS JOIN LATERAL jsonb_array_elements(p.questions) WITH ORDINALITY AS q(item,n)
          WHERE p.course_id=:course AND p.course_version=:version
          UNION ALL
          SELECT 'variant', j.id, j.public_content, j.scoring_key
          FROM followup_jobs j
          JOIN followup_sources s USING (owner_id,submission_id,question_id,version)
          WHERE s.owner_id=:owner AND s.course_id=:course AND s.course_version=:version
            AND j.kind='variant' AND j.state IN ('ready','submitted')
          UNION ALL
          SELECT 'personalized', id, question, scoring_key FROM personalized_jobs
          WHERE owner_id=:owner AND course_id=:course AND course_version=:version
            AND question IS NOT NULL
        )
        SELECT h.*, a.scoring_digest, a.attributions
        FROM history h LEFT JOIN mastery_question_annotations a
          ON a.owner_id=:owner AND a.course_id=:course AND a.course_version=:version
          AND a.source=h.source AND a.source_id=h.id AND a.question_id=h.question->>'question_id'
          AND a.question_version::text=h.question->>'version'
        WHERE h.question->>'kind' IS DISTINCT FROM 'essay'
          AND (
            CASE WHEN jsonb_typeof(h.scoring->'topic_ids') = 'array' THEN
              jsonb_array_length(h.scoring->'topic_ids') = 0
              OR h.scoring->'topic_ids' ?| CAST(:topics AS text[])
            ELSE true END
          )
        ORDER BY h.source,h.id,h.question
        """,
            owner=owner,
            course=course,
            version=version,
            topics=sorted({mark.topic_id for _, _, mark in subjects}),
        )
    ).all()
    # One representative per verified family, plus any form matching this
    # candidate directly. No date / recency cutoff is applied to exact matches.
    by_candidate: dict[str, dict[str, tuple[bool, dict[str, Any]]]] = {
        key: {} for key, _, _ in subjects
    }
    unavailable: set[str] = set()
    for source, ident, question, scoring, scoring_digest, annotations in rows:
        if not isinstance(question, dict) or not isinstance(scoring, dict):
            return None
        topics = scoring.get("topic_ids")
        if topics is None:
            topics = [t["id"] for t in scoring.get("topics", [])]
        if not topics:
            return None
        if any(not isinstance(topic, str) for topic in topics):
            return None
        marks = (
            [
                a
                for a in annotations
                if isinstance(a, dict)
                and a.get("part_id") == "whole"
                and a.get("novelty_check") in ("distinct", "equivalent")
                and a.get("reviewed_family")
                and a.get("topic_id")
                and a.get("target_id")
                and a.get("review_version")
            ]
            if annotations and scoring_digest == document_digest(scoring)
            else []
        )
        key = document_digest([source, str(ident), question, scoring])
        try:
            shape = question_shape(question)
        except (KeyError, TypeError, AttributeError):
            return None
        for candidate_key, candidate_shape, proposed in subjects:
            if candidate_key in unavailable or proposed.topic_id not in topics:
                continue
            same_shape = shape == candidate_shape
            matches = [a for a in marks if a.get("topic_id") == proposed.topic_id]
            mark = matches[0] if len(matches) == 1 else None
            family = None
            if mark is not None:
                if mark.get("target_id") != proposed.target_id:
                    continue
                family = mark["reviewed_family"]
                steps = mark.get("decision_steps")
                if (
                    not same_shape
                    and mark["novelty_check"] == "distinct"
                    and isinstance(steps, list)
                    and steps
                    and proposed.decision_steps
                    and tuple(steps) != _reviewed_path(proposed)
                    and family != _family(proposed)
                ):
                    # Both paths must have been asserted in full and the new
                    # path must be independently confirmed below.
                    continue
            groups = by_candidate[candidate_key]
            group = family or key
            existing = groups.get(group)
            if existing is not None and (existing[0] or not same_shape):
                continue
            groups[group] = (
                same_shape,
                {
                    "key": key,
                    "question": question,
                    "scoring": {
                        "reference": scoring.get("reference"),
                        "explanation": scoring.get("explanation"),
                    },
                    "topic_ids": topics,
                    "families": {proposed.topic_id: family} if family is not None else {},
                },
            )
            if len(groups) > _INVENTORY_LIMIT:
                unavailable.add(candidate_key)
                groups.clear()
    if len(unavailable) == len(by_candidate):
        return None
    selected: dict[str, dict[str, Any]] = {}
    for candidate_key, groups in by_candidate.items():
        for _, entry in groups.values():
            merged = selected.setdefault(entry["key"], {**entry, "candidate_keys": []})
            merged["families"].update(entry["families"])
            merged["candidate_keys"].append(candidate_key)
    result = list(selected.values())
    if unavailable:
        result.append(
            {
                "candidate_keys": [],
                "topic_ids": [],
                "unavailable_candidates": sorted(unavailable),
            }
        )
    return result if len(document_bytes(result)) <= _INVENTORY_BYTES else None


def _family(mark: MasteryMark) -> str:
    structure = _SPACE.sub(" ", mark.decision_structure.casefold())
    return "mastery-" + document_digest([mark.topic_id, mark.target_id, structure])


def checked_marking(
    value: object,
    *,
    proposed: object,
    question: Mapping[str, Any],
    topic_ids: Sequence[str],
    manifest: TopicManifest,
    inventory: Sequence[Mapping[str, Any]] | None,
    review_version: str,
) -> list[dict[str, Any]]:
    """Drop unreliable metadata without affecting admission or grading."""
    if inventory is None or question["kind"] == "essay" or len(topic_ids) != 1:
        return []
    try:
        mark = MasteryMark.model_validate(value)
        original = MasteryMark.model_validate(proposed)
    except ValidationError:
        return []
    target = next((t for t in manifest.topics if t.id == mark.topic_id and t.scenes), None)
    if (
        target is None
        or mark.topic_id != topic_ids[0]
        or mark.target_id not in target.target_ids()
        or (mark.topic_id, mark.target_id) != (original.topic_id, original.target_id)
        or _reviewed_path(mark) != _reviewed_path(original)
    ):
        return []
    key = document_digest(question)
    if any(key in item.get("unavailable_candidates", ()) for item in inventory):
        return []
    relevant = [item for item in inventory if key in item["candidate_keys"]]
    if mark.comparisons.keys() != {item["key"] for item in relevant}:
        return []
    equivalent = [
        item
        for item in relevant
        if mark.comparisons[item["key"]] == "equivalent"
        or question_shape(question) == question_shape(item["question"])
    ]
    family = _family(mark)
    if equivalent:
        families = {item["families"].get(mark.topic_id) or item["key"] for item in equivalent}
        if len(families) != 1:
            return []
        family = families.pop()
    elif any(item["families"].get(mark.topic_id) == family for item in relevant):
        # A reviewer proposing both the same canonical structure and a different path is uncertain.
        return []
    return [
        {
            "part_id": "whole",
            "topic_id": mark.topic_id,
            "target_id": mark.target_id,
            "reviewed_family": family,
            "novelty_check": "equivalent" if equivalent else "distinct",
            "review_version": review_version,
            "primary_ability": mark.primary_ability,
            "scoring_ref": document_digest(question),
            "comparison_keys": sorted(mark.comparisons),
            "decision_steps": list(_reviewed_path(mark)),
        }
    ]


def uncovered_core_targets(
    manifest: TopicManifest, markings: Sequence[Sequence[Mapping[str, Any]]]
) -> tuple[str, ...]:
    covered = {
        (mark.get("topic_id"), mark.get("target_id")) for question in markings for mark in question
    }
    return tuple(
        topic.id
        for topic in manifest.topics
        if topic.importance == "核心"
        and any((topic.id, target) not in covered for target in topic.target_ids())
    )
