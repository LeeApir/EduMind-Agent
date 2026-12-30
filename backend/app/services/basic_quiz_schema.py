"""Closed candidate shape and deterministic admission for ADR0073 quiz questions."""

import re
import unicodedata
from collections.abc import Set
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, ValidationError, field_validator

from app.services.course_mastery_review import Ability, MasteryMark, optional_marking
from app.services.course_topics import StrictModel, TopicManifest

QuizStage = Literal["topics", "questions", "review"]
QuizText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
TopicID = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,80}$")]
OptionNumber = Annotated[int, Field(ge=1, le=32)]
QuestionKind = Literal["single", "multiple", "judge", "fill", "essay"]
ChoiceAnswer = Annotated[list[OptionNumber], Field(min_length=1, max_length=32)]

_ANSWER_MARKER = re.compile(
    r"(?:正确答案|参考答案|参考解|答案|参考解析|解析|"
    r"\b(?:correct answer|answer key|answer|solution))"
    r"\s*[:：]",
    re.IGNORECASE,
)



class QuizBuildError(ValueError):
    def __init__(self, stage: QuizStage, code: str, question_number: int | None = None):
        super().__init__(code)
        self.stage = stage
        self.code = code
        self.question_number = question_number


class Dimensions(StrictModel):
    difficulty: Literal["基础理解", "常规应用", "深入推理"]
    importance: Literal["拓展", "重点", "核心"]
    novelty: Literal["课堂同类题", "条件变式", "新情境迁移"]
    breadth: Literal["单知识点", "多知识点结合", "综合应用"]


class CandidateQuestion(StrictModel):
    kind: QuestionKind
    prompt: QuizText
    options: list[QuizText] = Field(max_length=32)
    answer: ChoiceAnswer | QuizText
    explanation: QuizText
    topic_ids: list[TopicID] = Field(min_length=1, max_length=32)
    dimensions: Dimensions
    mastery: MasteryMark | None = Field(default=None, exclude_if=lambda value: value is None)

    primary_ability: Ability | None = Field(default=None, exclude_if=lambda value: value is None)

    @field_validator("primary_ability", mode="before")
    @classmethod
    def tolerate_unknown_ability(cls, value: object) -> object:
        from typing import get_args
        return value if isinstance(value, str) and value in get_args(Ability) else None

    @field_validator("mastery", mode="before")
    @classmethod
    def tolerate_unverified_marking(cls, value: object) -> MasteryMark | None:
        return optional_marking(value)


MAX_QUESTIONS = 32


class QuestionSet(StrictModel):
    questions: list[CandidateQuestion] = Field(min_length=1, max_length=MAX_QUESTIONS)


class QuestionEnvelope(StrictModel):
    questions: list[object] = Field(min_length=1, max_length=MAX_QUESTIONS)


QuestionIssue = Literal[
    "MISSING_ANSWER",
    "INVALID_QUESTION_OUTPUT",
    "ANSWER_DOMAIN",
    "DUPLICATE_OPTIONS",
    "INVALID_TOPIC_REFERENCE",
    "INVALID_BREADTH",
    "ANSWER_DISCLOSURE",
    "DUPLICATE_QUESTION",
    "INVALID_REPAIR_OUTPUT",
    "REPAIR_INTERRUPTED",
    "OUTPUT_TOKEN_LIMIT",
    "REPAIR_TARGET_CHANGED",
    "REVIEW_REJECTED",
    "REVIEW_UNSUPPORTED",
    "REVIEW_NOT_INDEPENDENT",
    "REVIEW_AMBIGUOUS",
    "REVIEW_INCORRECT_ANSWER",
    "REVIEW_INVALID_EXPLANATION",
    "REVIEW_INACCURATE_DIMENSIONS",
    "REVIEW_ANSWER_DISCLOSURE",
    "REVIEW_DUPLICATE",
    "REVIEW_UNSAFE",
    "REVIEW_DEPENDS_ON",
    "REVIEW_REVEALS_ANSWER",
]


class QuestionPosition(StrictModel):
    position: int = Field(ge=1, le=MAX_QUESTIONS)
    revision: int = Field(ge=1)


class ValidQuestion(QuestionPosition):
    question: CandidateQuestion


class InvalidQuestion(QuestionPosition):
    reason: QuestionIssue
    topic_ids: list[TopicID] = Field(
        default_factory=list, max_length=32, exclude_if=lambda ids: not ids
    )


class QuestionBatch(StrictModel):
    version: Literal[1] = 1
    # Absolute revisions never repeat, even when a student's new round resets its allowance.
    round_base: int = Field(default=0, ge=0, exclude_if=lambda value: value == 0)
    items: list[ValidQuestion | InvalidQuestion] = Field(min_length=1, max_length=MAX_QUESTIONS)

    def admitted(self) -> QuestionSet:
        questions = []
        for item in self.items:
            if isinstance(item, InvalidQuestion):
                raise QuizBuildError("questions", item.reason, item.position)
            questions.append(item.question)
        return QuestionSet(questions=questions)


def _text_key(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _check_answer_domain(question: CandidateQuestion, number: int) -> None:
    answer = question.answer
    options = {_text_key(label) for label in question.options}
    if len(options) != len(question.options):
        raise QuizBuildError("questions", "DUPLICATE_OPTIONS", number)
    if question.kind in ("essay", "fill"):
        if options or not isinstance(answer, str):
            raise QuizBuildError("questions", "ANSWER_DOMAIN", number)
        return
    if (
        len(options) < 2
        or not isinstance(answer, list)
        or len(set(answer)) != len(answer)
        or any(index > len(options) for index in answer)
        or (question.kind in ("single", "judge") and len(answer) != 1)
    ):
        raise QuizBuildError("questions", "ANSWER_DOMAIN", number)
    if question.kind == "judge" and options not in (
        {"正确", "错误"},
        {"对", "错"},
        {"true", "false"},
    ):
        raise QuizBuildError("questions", "ANSWER_DOMAIN", number)


def admit_question(value: object, known_topics: Set[str], *, number: int) -> CandidateQuestion:
    try:
        question = CandidateQuestion.model_validate(value)
    except ValidationError as exc:
        errors = exc.errors(include_input=False, include_context=False, include_url=False)
        code = (
            "MISSING_ANSWER"
            if any(
                error["loc"][:1] == ("answer",)
                and error["type"] in {"missing", "string_too_short", "too_short"}
                for error in errors
            )
            else "INVALID_QUESTION_OUTPUT"
        )
        raise QuizBuildError("questions", code, number) from None

    _check_answer_domain(question, number)
    links = set(question.topic_ids)
    if not links <= known_topics or len(links) != len(question.topic_ids):
        raise QuizBuildError("questions", "INVALID_TOPIC_REFERENCE", number)
    breadth = question.dimensions.breadth
    if (breadth == "单知识点" and len(links) != 1) or (
        breadth == "多知识点结合" and len(links) < 2
    ):
        raise QuizBuildError("questions", "INVALID_BREADTH", number)
    if any(_ANSWER_MARKER.search(_text_key(text)) for text in [question.prompt, *question.options]):
        raise QuizBuildError("questions", "ANSWER_DISCLOSURE", number)
    return question


def grounded_topic_ids(value: object, known: Set[str]) -> list[str]:
    links = value.get("topic_ids") if isinstance(value, dict) else None
    if not isinstance(links, list) or not 1 <= len(links) <= MAX_QUESTIONS:
        return []
    if any(not isinstance(link, str) or link not in known for link in links):
        return []
    return list(dict.fromkeys(links))


def parse_question_batch(value: object, manifest: TopicManifest) -> QuestionBatch:
    """Keep the server-assigned positions; discard rejected question bodies."""
    try:
        envelope = QuestionEnvelope.model_validate(value)
    except ValidationError:
        raise QuizBuildError("questions", "INVALID_QUESTION_OUTPUT") from None
    known = {topic.id for topic in manifest.topics if topic.scenes}
    prompts: set[str] = set()
    items: list[ValidQuestion | InvalidQuestion] = []
    for position, value in enumerate(envelope.questions, 1):
        try:
            question = admit_question(value, known, number=position)
        except QuizBuildError as exc:
            items.append(
                InvalidQuestion.model_validate({
                    "position": position, "revision": 1, "reason": exc.code,
                    "topic_ids": grounded_topic_ids(value, known),
                })
            )
            continue
        prompt = _text_key(question.prompt)
        if prompt in prompts:
            items.append(
                InvalidQuestion(
                    position=position, revision=1, reason="DUPLICATE_QUESTION",
                    topic_ids=question.topic_ids,
                )
            )
            continue
        prompts.add(prompt)
        items.append(ValidQuestion(position=position, revision=1, question=question))
    return QuestionBatch(items=items)


def admit_question_set(value: object, manifest: TopicManifest) -> QuestionSet:
    """Strict admission for the legacy all-or-nothing publication path."""
    return parse_question_batch(value, manifest).admitted()
