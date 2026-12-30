"""Resolve practice against a current, owned classroom without requiring a quiz."""

from collections.abc import Awaitable, Callable
from typing import Any, Literal
from uuid import UUID

from pydantic import model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.basic_quiz_schema import Dimensions, TopicID
from app.services.catalog_publication import approved_release
from app.services.course_topics import CourseTopic, StrictModel, Text, TopicWork, read_topic_work
from app.services.free_course_snapshots import SnapshotError

Mode = Literal["smart", "weak", "challenge", "custom"]
MODES = ("smart", "weak", "challenge", "custom")
Designated = Callable[[AsyncSession, UUID], Awaitable[str | None]]
ReviewTarget = tuple[str, str]
ReviewSignals = Callable[[AsyncSession, UUID, UUID, str], Awaitable[set[ReviewTarget]]]


class Preferences(StrictModel):
    difficulty: Literal["基础理解", "常规应用", "深入推理"] | None = None
    importance: Literal["拓展", "重点", "核心"] | None = None
    novelty: Literal["课堂同类题", "条件变式", "新情境迁移"] | None = None
    breadth: Literal["单知识点", "多知识点结合", "综合应用"] | None = None

    def differences(self, actual: Dimensions) -> list[str]:
        return [
            field for field, value in self.model_dump(exclude_none=True).items()
            if getattr(actual, field) != value
        ]


class StartPractice(StrictModel):
    course_version: TopicID
    mode: Mode
    topic_id: TopicID | None = None
    preferences: Preferences | None = None
    accept_course_basics: bool = False

    @model_validator(mode="after")
    def check_mode(self) -> "StartPractice":
        if self.mode != "custom" and self.preferences is not None:
            raise ValueError("Preferences belong to custom practice.")
        if self.mode != "weak" and self.accept_course_basics:
            raise ValueError("Only weak mode needs a fallback confirmation.")
        return self


class PracticeScope(StrictModel):
    mode: Mode
    topic_id: str | None
    preferences: Preferences | None
    basis: Literal["classroom", "manifest", "review_signal", "confirmed_basics"]
    goal: str
    primary: CourseTopic
    topics: list[CourseTopic]
    target_id: Text | None = None

    @model_validator(mode="after")
    def check_target(self) -> "PracticeScope":
        if self.target_id is not None and self.target_id not in self.primary.target_ids():
            raise ValueError("The frozen target must belong to the primary topic.")
        return self


async def practice_material(
    db: AsyncSession, owner: UUID, course: UUID, *, designated: Designated | None = None
) -> TopicWork:
    if await approved_release(db, course) or (designated and await designated(db, course)):
        raise SnapshotError("NOT_FOUND")
    return await read_topic_work(db, owner, course)


def available_topics(work: TopicWork) -> list[CourseTopic]:
    return list(work.manifest.topics) if work.manifest else []


def _classroom_topics(work: TopicWork) -> list[CourseTopic]:
    classroom = work.source.classroom
    names = {item["id"]: item["title"] for item in classroom["outlines"]}
    topics: list[CourseTopic] = []
    for scene in classroom["scenes"]:
        name = names.get(scene["outlineId"])
        quote = next((
            action["text"].strip()[:250] for action in scene["actions"]
            if action["type"] == "speech" and len(action["text"].strip()) >= 4
        ), None)
        if isinstance(name, str) and name.strip() and quote:
            topics.append(CourseTopic.model_validate({
                "id": f"scene-topic-{len(topics) + 1}", "name": name[:500],
                "summary": quote, "assessment_goal": name[:500], "importance": "核心",
                "scenes": [{"scene_id": scene["id"], "quote": quote}], "handout_sections": [],
            }))
    return topics


async def select_scope(
    db: AsyncSession, owner: UUID, course: UUID, work: TopicWork, request: StartPractice,
    *, signals: ReviewSignals | None = None,
) -> PracticeScope:
    if work.source.course_id != course or request.course_version != work.source.version:
        raise SnapshotError("STALE_VERSION")
    supplied = available_topics(work)
    selectable = {topic.id for topic in supplied}
    if request.topic_id is not None and request.topic_id not in selectable:
        raise SnapshotError("INVALID_INPUT")
    topics = supplied or _classroom_topics(work)
    if not topics:
        raise SnapshotError("NOT_READY")
    possible = [topic for topic in topics if request.topic_id is None
                or topic.id == request.topic_id]
    signaled: set[ReviewTarget] = set()
    if signals is not None and supplied and request.mode in {"smart", "weak"}:
        signaled = await signals(db, owner, course, work.source.version)
    targets: dict[str, str] = {}
    for topic in possible:
        for target in topic.target_ids():
            if (topic.id, target) in signaled:
                targets[topic.id] = target
                break
    basis: Literal["classroom", "manifest", "review_signal", "confirmed_basics"] = (
        "manifest" if supplied else "classroom"
    )
    if targets:
        possible = [topic for topic in possible if topic.id in targets]
        basis = "review_signal"
    elif request.mode == "weak":
        if not request.accept_course_basics:
            raise SnapshotError("NOT_READY")
        basis = "confirmed_basics"
    priority = {"核心": 0, "重点": 1, "拓展": 2}
    primary = min(possible, key=lambda topic: priority[topic.importance])
    return PracticeScope(
        mode=request.mode, topic_id=request.topic_id, preferences=request.preferences,
        basis=basis, goal=work.source.goal, primary=primary, topics=topics,
        target_id=targets.get(primary.id),
    )


def scope_prompt(scope: PracticeScope) -> dict[str, Any]:
    target = scope.primary.model_dump()
    if scope.target_id is not None:
        target["assessment_goal"] = scope.target_id
        target.pop("assessment_goals", None)
    return {
        "mode": scope.mode, "goal": scope.goal, "target": target,
        **({"target_id": scope.target_id} if scope.target_id is not None else {}),
        "materials": [topic.model_dump() for topic in scope.topics if topic.id != scope.primary.id],
        "preferences": scope.preferences.model_dump(exclude_none=True) if scope.preferences else {},
        "basis": scope.basis,
    }
