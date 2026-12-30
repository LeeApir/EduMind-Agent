"""Read-only course advice from authorized frozen submissions and mastery evidence."""

from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.course_analysis import review_links
from app.services.course_analysis_quizzes import checked_item, read_quizzes
from app.services.course_mastery import project_mastery
from app.services.course_mastery_evidence import read_scoped_attempts
from app.services.course_topics import TopicWork
from app.services.free_course_snapshots import SnapshotError
from app.services.mastery_annotations import read_annotations

AttemptKey = tuple[str, str]


@dataclass(frozen=True, slots=True)
class AttemptRef:
    course_id: UUID
    course_version: str
    source: str
    attempt_id: str

    @property
    def key(self) -> AttemptKey:
        return self.source, self.attempt_id

    def public(self) -> dict[str, str]:
        return {"course_id": str(self.course_id), "course_version": self.course_version,
                "source": self.source, "attempt_id": self.attempt_id}


@dataclass(frozen=True, slots=True)
class AdviceFact:
    ref: AttemptRef
    at: datetime
    position: int
    feedback: Mapping[str, Any]
    review_only: bool = False

    def order(self) -> tuple[datetime, AttemptKey]:
        return self.at, self.ref.key


@dataclass(frozen=True, slots=True)
class TargetEvidence:
    topic_id: str
    target_id: str
    name: str
    level: str
    attempts: tuple[tuple[AttemptKey, str], ...]
    can_review_material: bool = False
    # Only independently scored and frozen omission observations can populate this.
    step_omissions: tuple[tuple[AttemptKey, str], ...] = ()


@dataclass(frozen=True, slots=True)
class ReviewedClaim:
    kind: str
    refs: tuple[AttemptRef, ...]


@dataclass(frozen=True, slots=True)
class ReviewedEvaluation:
    id: str
    owner: UUID
    course: UUID
    version: str
    snapshot_ref: str
    claims: tuple[ReviewedClaim, ...]


@dataclass(frozen=True, slots=True)
class EvaluationRead:
    current_snapshot_ref: str
    result: ReviewedEvaluation | None


# The adapter must return a current fact snapshot and an already approved result
# from ADR0081's read boundary, never an in-progress or unreviewed candidate.
EvaluationReader = Callable[[AsyncSession, UUID, TopicWork], Awaitable[EvaluationRead | None]]


def answer_text(feedback: Mapping[str, Any], value: Any) -> str:
    labels = {option["id"]: option["label"] for option in feedback["question"].get("options", [])}
    values = value if isinstance(value, list) else [value]
    return "、".join(labels.get(item, item) for item in values if isinstance(item, str))


def _evaluation_id(
    reading: EvaluationRead | None, owner: UUID, work: TopicWork,
    kind: str, refs: tuple[AttemptRef, ...],
) -> str | None:
    result = reading.result if reading else None
    if (
        reading is None or result is None or not refs or not reading.current_snapshot_ref
        or (result.owner, result.course, result.version, result.snapshot_ref)
        != (owner, work.source.course_id, work.source.version, reading.current_snapshot_ref)
    ):
        return None
    return result.id if any(
        claim.kind == kind and len(claim.refs) == len(refs) and set(claim.refs) == set(refs)
        for claim in result.claims
    ) else None


def _consecutive_errors(
    target: TargetEvidence, facts: dict[AttemptKey, AdviceFact],
) -> tuple[AdviceFact, ...]:
    errors: list[AdviceFact] = []
    seen: set[AttemptKey] = set()
    for key, result in reversed(target.attempts):
        if result == "correct" or key not in facts:
            break
        if result == "incorrect" and key not in seen:
            errors.append(facts[key])
            seen.add(key)
        if len(errors) == 2:
            return tuple(errors)
    return ()


def select_advice(
    owner: UUID, work: TopicWork, facts: Iterable[AdviceFact], targets: Iterable[TargetEvidence],
    evaluation: EvaluationRead | None = None, *, practice_available: bool = True,
) -> dict[str, Any]:
    scope = work.source
    by_key = {
        fact.ref.key: fact for fact in facts
        if (fact.ref.course_id, fact.ref.course_version) == (scope.course_id, scope.version)
        and not fact.review_only
        and fact.ref.source in ("basic_quiz", "variant", "personalized")
        and fact.feedback.get("result") in ("correct", "incorrect")
    }
    ordered = sorted(by_key.values(), key=AdviceFact.order, reverse=True)
    repeated = [(target, _consecutive_errors(target, by_key)) for target in targets]
    repeated = [(target, group) for target, group in repeated if group]
    repeated.sort(key=lambda entry: (entry[0].topic_id, entry[0].target_id))
    pair = max(repeated, key=lambda entry: entry[1][0].order(), default=None)
    wrong = next((fact for fact in ordered if fact.feedback["result"] == "incorrect"), None)
    if pair:
        target, relevant = pair
        observations = dict(target.step_omissions)
        step = observations.get(relevant[0].ref.key)
        same_step = step is not None and step == observations.get(relevant[1].ref.key)
        summary = (f"两道「{target.name}」题都遗漏了{step}。" if same_step
                   else f"两次在「{target.name}」的同一考查目标上答错。")
        if same_step and target.can_review_material:
            next_step = {"kind": "review_topic", "topic_id": target.topic_id,
                         "label": "打开知识点详情，回看对应步骤。"}
        elif practice_available:
            next_step = {"kind": "targeted_practice", "topic_id": target.topic_id,
                         "label": "打开知识点详情，做一道专项题，写下中间判断依据。"}
        else:
            next_step = {"kind": "open_original", "label": "查看最近一道原题，核对判断依据。"}
        claim = "repeated_step_omission" if same_step else "repeated_error"
    elif wrong is not None:
        relevant = (wrong,)
        feedback = wrong.feedback
        learner_answer = answer_text(feedback, feedback.get("response"))
        reference = answer_text(feedback, feedback.get("reference"))
        summary = (f"第 {wrong.position:02d} 题答错。"
                   f"你的作答是「{learner_answer}」，参考答案是「{reference}」。")
        explanation = str(feedback.get("explanation") or "").strip()
        if explanation:
            summary += f" 判断依据：{explanation}"
        next_step = {"kind": "open_original", "label": "查看这道原题及解析。"}
        claim = "single_error"
    elif ordered:
        relevant = (ordered[0],)
        summary = f"第 {relevant[0].position:02d} 题答对。其他知识点仍以可核实的作答为准。"
        next_step = {"kind": "open_original", "label": "查看这道原题的判断依据。"}
        claim = "bounded_strength"
    else:
        relevant = ()
        summary = "待评估。完成有客观评分的题目后，可在这里查看本课复习建议。"
        next_step = None
        claim = "unassessed"

    refs = tuple(fact.ref for fact in relevant)
    evaluation_id = _evaluation_id(evaluation, owner, work, claim, refs)
    return {"basis": "reviewed_evaluation" if evaluation_id else "verified_facts",
            "evaluation_id": evaluation_id, "summary": summary, "next_step": next_step,
            "refs": [ref.public() for ref in refs]}


async def read_advice_facts(
    db: AsyncSession, owner: UUID, work: TopicWork,
) -> tuple[tuple[AdviceFact, ...], tuple[TargetEvidence, ...]]:
    source = work.source
    attempts = await read_scoped_attempts(db, owner, work)
    mastery = await project_mastery(db, owner, work, attempts=attempts)
    facts = {}

    def remember(
        kind: str, attempt_id: str, at: datetime, position: int, feedback: dict,
        *, review_only: bool = False,
    ) -> None:
        if feedback["result"] in ("correct", "incorrect"):
            ref = AttemptRef(source.course_id, source.version, kind, attempt_id)
            facts.setdefault(ref.key, AdviceFact(ref, at, position, feedback, review_only))

    counted = {
        (item["source"], item["attempt_id"]) for topic in mastery["topics"]
        for target in topic["targets"] for item in target["evidence"]
    }
    for attempt in attempts:
        if attempt.feedback.get("result") not in ("correct", "incorrect"):
            continue
        review_only = attempt.hint_seen is True
        if not review_only and (attempt.key.source, attempt.attempt_id) not in counted:
            marks = await read_annotations(db, attempt.key, attempt.scoring)
            review_only = bool(marks) and all(
                mark.get("novelty_check") == "equivalent" and mark.get("review_version")
                for mark in marks
            )
        remember(attempt.key.source, attempt.attempt_id, attempt.submitted_at, attempt.position,
                 checked_item(attempt.feedback), review_only=review_only)
    # ADR0079 also allows verified original feedback when target attribution is missing.
    try:
        quizzes = await read_quizzes(db, owner, work, current_only=True)
    except SnapshotError as error:
        if error.code != "UNAVAILABLE":
            raise
        # Keep the independently verified attempts if an imported review is damaged.
        quizzes = []
    for quiz in quizzes:
        for position, feedback in enumerate(quiz.items or (), 1):
            aid = f"{quiz.submission_id}:{feedback['question']['question_id']}"
            remember("basic_quiz", aid, quiz.submitted_at, position, feedback)

    topics = {topic.id: topic for topic in work.manifest.topics} if work.manifest else {}
    targets = []
    for topic in mastery["topics"]:
        key = topic["topic_id"]
        material = any(
            link["kind"] in ("classroom", "handout") and link["state"] == "ready"
            for link in review_links(work, topics[key])
        )
        for target in topic["targets"]:
            ordered = tuple(((item["source"], item["attempt_id"]), item["result"])
                            for item in target["evidence"])
            targets.append(TargetEvidence(key, target["target_id"], topic["name"],
                                          target["level"], ordered, material))
    return tuple(facts.values()), tuple(targets)
