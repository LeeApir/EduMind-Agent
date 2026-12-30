"""Owner-scoped current-course analysis from the existing mastery projection."""

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.basic_quiz_preparation import preparation
from app.services.course_analysis_attempts import RelatedAttempt, read_redos
from app.services.course_analysis_quizzes import Quiz, checked_item, quiz_stats, read_quizzes
from app.services.course_mastery import project_mastery
from app.services.course_mastery_evidence import SourceAttempt, read_scoped_attempts
from app.services.course_mastery_rules import Level
from app.services.course_step_store import document_digest, one
from app.services.course_topics import CourseTopic, TopicManifest, TopicWork, read_topic_work
from app.services.free_course_snapshots import SnapshotError
from app.services.mastery_annotations import read_annotations
from app.services.personalized_scope import Designated


class AnalysisManifest(TopicManifest):
    # A stored empty list is an explicit empty result. The extractor still requires topics.
    topics: list[CourseTopic] = Field(max_length=32)


async def analysis_work(
    db: AsyncSession, owner: UUID, course: UUID, *, designated: Designated | None,
    include_handout: bool = False,
) -> TopicWork:
    if designated is not None and await designated(db, course) is not None:
        raise SnapshotError("NOT_FOUND")
    access = await one(db, """
        SELECT c.id FROM free_courses c JOIN users u ON u.id=c.user_id
        WHERE c.id=:course AND u.id=:owner AND u.kind='account'
          AND NOT EXISTS (SELECT 1 FROM catalog_releases r WHERE r.id=:course)
    """, course=course, owner=owner)
    if access is None:
        pending = await one(db, """
            SELECT 1 FROM om_course_jobs j JOIN users u ON u.id=j.user_id
            WHERE j.course_id=:course AND u.id=:owner AND u.kind='account'
              AND j.published_course_id IS NULL
              AND NOT EXISTS (SELECT 1 FROM catalog_releases r WHERE r.id=:course)
        """, course=course, owner=owner)
        raise SnapshotError("NOT_READY" if pending is not None else "NOT_FOUND")
    work = await read_topic_work(
        db, owner, course, manifest_schema=AnalysisManifest, include_handout=include_handout,
    )
    if work.manifest is not None:
        ids = {topic.id for topic in work.manifest.topics}
        if work.manifest.course_version != work.source.version or len(ids) != len(
            work.manifest.topics
        ):
            raise SnapshotError("UNAVAILABLE")
    else:
        pending = await preparation(db, course, work.source.version)
        if pending is not None and (
            pending["owner_id"] != owner or pending["state"] not in ("preparing", "unknown")
            or pending["stage"] != "topics"
        ):
            raise SnapshotError("UNAVAILABLE")
    return work


def _scope(work: TopicWork) -> dict[str, str]:
    return {"course_id": str(work.source.course_id), "course_version": work.source.version}


def _summary(topic: dict[str, Any]) -> dict[str, Any]:
    return {name: topic[name] for name in (
        "topic_id", "name", "level", "assessed_target_count", "target_count", "review_suggested",
    )}


async def read_analysis(db: AsyncSession, owner: UUID, work: TopicWork) -> dict[str, Any]:
    base = {**_scope(work), **await quiz_stats(db, owner, work)}
    if work.manifest is None:
        return {**base, "topics_state": "preparing", "distribution": None,
                "coverage": None, "topics": []}
    projection = await project_mastery(db, owner, work)
    topics = [_summary(topic) for topic in projection["topics"]]
    counts = Counter(topic["level"] for topic in topics)
    distribution = {
        "total": len(topics), **{str(level): counts[level] for level in reversed(Level)},
    }
    coverage = {name: sum(topic[name] for topic in topics) for name in (
        "assessed_target_count", "target_count",
    )}
    return {**base, "topics_state": "ready" if topics else "empty",
            "distribution": distribution, "coverage": coverage, "topics": topics}


def review_links(work: TopicWork, topic: CourseTopic) -> list[dict[str, Any]]:
    classroom = work.source.classroom
    version = work.source.version
    scenes = {scene["id"]: scene for scene in classroom["scenes"]}
    scene = next((
        scenes[ref.scene_id] for ref in topic.scenes if ref.scene_id in scenes and any(
            action["type"] == "speech" and ref.quote in action["text"]
            for action in scenes[ref.scene_id]["actions"]
        )
    ), None)
    handout = work.source.handout
    chapter = None
    if (
        scene is not None and handout is not None and work.manifest is not None
        and document_digest(handout.model_dump(mode="json")) == work.manifest.handout_digest
    ):
        chapter = next((
            n for n in topic.handout_sections
            if 1 <= n <= len(handout.core) and scene["outlineId"] in handout.core[n - 1].outlineIds
        ), None)
    scene_target = {"scene_id": scene["id"], "course_version": version} if scene else None
    targets = {
        "classroom": scene_target,
        "handout": (
            {**scene_target, "chapter": f"ch{chapter}"} if scene_target and chapter else None
        ),
        "targeted_practice": {"topic_id": topic.id, "course_version": version},
    }
    return [{"kind": kind, "state": "ready" if target else "unavailable", "target": target}
            for kind, target in targets.items()]


def _topic_links(attempt: SourceAttempt, topic: str) -> bool:
    links = attempt.feedback.get("topics")
    return isinstance(links, list) and any(
        isinstance(link, dict) and link.get("id") == topic for link in links
    )


async def _role(
    db: AsyncSession, attempt: SourceAttempt, topic: CourseTopic, counted: bool
) -> str:
    if counted:
        return "counted"
    if attempt.feedback["result"] in ("blank", "self"):
        return "non_objective"
    if attempt.hint_seen is True:
        return "assisted"
    marks = await read_annotations(db, attempt.key, attempt.scoring)
    if len(marks) == 1:
        mark = marks[0]
        if (
            mark.get("topic_id") == topic.id and mark.get("target_id") in topic.target_ids()
            and mark.get("novelty_check") == "equivalent" and mark.get("reviewed_family")
            and mark.get("review_version")
        ):
            return "equivalent"
    return "unverified"


@dataclass(frozen=True)
class TopicDetail:
    data: dict[str, Any]
    attempts: list[RelatedAttempt]


async def read_analysis_topic(
    db: AsyncSession, owner: UUID, work: TopicWork, topic_id: str,
) -> TopicDetail:
    topics = work.manifest.topics if work.manifest is not None else ()
    topic = next((topic for topic in topics if topic.id == topic_id), None)
    if topic is None:
        raise SnapshotError("NOT_FOUND")
    first_attempts = await read_scoped_attempts(db, owner, work)
    projection = await project_mastery(db, owner, work, attempts=first_attempts)
    projected = next(t for t in projection["topics"] if t["topic_id"] == topic_id)

    counted = counted_targets(projection, topic_id)
    targets = []
    for target in projected["targets"]:
        targets.append({k: v for k, v in target.items() if k != "evidence"})

    related = []
    for attempt in first_attempts:
        if attempt.feedback.get("result") not in ("correct", "incorrect", "self", "blank"):
            continue
        if not _topic_links(attempt, topic_id):
            continue
        key = (attempt.key.source, attempt.attempt_id)
        ids = counted.get(key, [])
        role = await _role(db, attempt, topic, key in counted)
        related.append(RelatedAttempt(
            attempt.key.source, attempt.attempt_id, (
                attempt.submission_id if attempt.key.source == "basic_quiz"
                else str(attempt.key.source_id)
            ),
            attempt.key.question_id, attempt.key.question_version,
            attempt.position, attempt.submitted_at, attempt.feedback["result"], role, tuple(ids),
        ))
    related.extend(await read_redos(db, owner, work, topic_id, first_attempts))
    return TopicDetail(
        {**_scope(work), "topic": _summary(projected), "targets": targets,
         "review_links": review_links(work, topic)},
        sorted(related, key=RelatedAttempt.order),
    )


def counted_targets(
    projection: dict[str, Any], topic_id: str | None = None,
) -> dict[tuple[str, str], list[str]]:
    counted: dict[tuple[str, str], list[str]] = defaultdict(list)
    for topic in projection["topics"]:
        if topic_id is not None and topic["topic_id"] != topic_id:
            continue
        for item in topic["topic_evidence"]:
            counted.setdefault((item["source"], item["attempt_id"]), [])
        for target in topic["targets"]:
            for item in target["evidence"]:
                counted[(item["source"], item["attempt_id"])].append(target["target_id"])
    return counted


async def _related(
    db: AsyncSession, work: TopicWork, attempt: SourceAttempt, ids: list[str] | None,
) -> RelatedAttempt:
    role = "unverified"
    if attempt.feedback["result"] in ("blank", "self"):
        role = "non_objective"
    elif work.manifest and attempt.key.course_version == work.source.version:
        for topic in work.manifest.topics:
            if _topic_links(attempt, topic.id):
                role = await _role(db, attempt, topic, ids is not None)
                break
    return RelatedAttempt(
        attempt.key.source, attempt.attempt_id, attempt.submission_id,
        attempt.key.question_id, attempt.key.question_version, attempt.position,
        attempt.submitted_at, attempt.feedback["result"], role, tuple(ids or ()),
        feedback=attempt.feedback,
    )


async def quiz_details(
    db: AsyncSession, owner: UUID, work: TopicWork, quiz: Quiz,
) -> list[RelatedAttempt]:
    if quiz.items is None:
        return []
    current = quiz.version == work.source.version
    attempts = await read_scoped_attempts(db, owner, work) if current else []
    projection = await project_mastery(db, owner, work, attempts=attempts) if current else {}
    counted = counted_targets(projection) if current else {}
    originals = {a.attempt_id: a for a in attempts if a.key.source == "basic_quiz"}
    result = []
    for position, item in enumerate(quiz.items, 1):
        question = item["question"]
        aid = f"{quiz.submission_id}:{question['question_id']}"
        if aid in originals:
            ids = counted.get(("basic_quiz", aid))
            result.append(await _related(db, work, originals[aid], ids))
        else:
            role = "non_objective" if item["result"] in ("blank", "self") else "unverified"
            result.append(RelatedAttempt(
                "basic_quiz", aid, str(quiz.submission_id), question["question_id"],
                question["version"], position, quiz.submitted_at, item["result"], role,
                feedback=item,
            ))
    return result


def _reference(work: TopicWork, source: str, aid: str, version: str) -> dict[str, str]:
    return {"course_id": str(work.source.course_id), "course_version": version,
            "source": source, "attempt_id": aid}


async def _other_attempt(
    db: AsyncSession, owner: UUID, work: TopicWork, version: str, source: str, aid: str,
) -> RelatedAttempt:
    current = version == work.source.version
    scoped = work if current else TopicWork(replace(work.source, version=version), None)
    attempts = await read_scoped_attempts(db, owner, scoped)
    if source == "redo":
        redos = await read_redos(db, owner, scoped, None, attempts)
        for redo in redos:
            if redo.attempt_id == aid:
                return redo
    else:
        for first in attempts:
            if first.key.source == source and first.attempt_id == aid:
                ids = None
                if current:
                    mastery = await project_mastery(db, owner, work, attempts=attempts)
                    ids = counted_targets(mastery).get((source, aid))
                return await _related(db, work, first, ids)
    raise SnapshotError("NOT_FOUND")


async def read_attempt(
    db: AsyncSession, owner: UUID, work: TopicWork, version: str, source: str, aid: str,
) -> dict[str, Any]:
    if source == "basic_quiz":
        sid, _, qid = aid.partition(":")
        quizzes = await read_quizzes(db, owner, work, submission=UUID(sid))
        if not quizzes or quizzes[0].version != version or not qid:
            raise SnapshotError("NOT_FOUND")
        items = await quiz_details(db, owner, work, quizzes[0])
        attempt = next((item for item in items if item.attempt_id == aid), None)
        if attempt is None:
            raise SnapshotError("NOT_FOUND")
    else:
        attempt = await _other_attempt(db, owner, work, version, source, aid)
    if attempt.feedback is None:
        raise SnapshotError("UNAVAILABLE")
    feedback = checked_item(attempt.feedback)
    current = work.source.version == version
    blank = attempt.result == "blank"
    links: list[dict[str, Any]] = []
    if current and work.manifest:
        for topic in work.manifest.topics:
            if any(link["id"] == topic.id for link in feedback["topics"]):
                for link in review_links(work, topic):
                    if link["kind"] == "targeted_practice" or any(
                        item["id"] == topic.id and link["target"] is not None
                        and item["scene"] == link["target"]["scene_id"]
                        and (link["kind"] != "handout"
                             or item["chapter"] == link["target"]["chapter"])
                        for item in feedback["topics"]
                    ):
                        links.append(link)
                    else:
                        links.append({"kind": link["kind"], "state": "unavailable", "target": None})

    origin = None
    quiz = None
    if source == "basic_quiz" and not blank:
        quiz = {"submission_id": attempt.source_submission, "question_id": attempt.question_id}
        if current and attempt.result == "incorrect":
            links.append({"kind": "variant", "state": "ready",
                          "target": _reference(work, source, aid, version)})
    elif attempt.parent is not None:
        parent = attempt.parent
        origin = _reference(work, parent.key.source, parent.attempt_id, version)
        if parent.key.source == "basic_quiz":
            quiz = {"submission_id": parent.submission_id, "question_id": parent.key.question_id}
    if source == "variant" or (attempt.parent and attempt.parent.key.source == "variant"):
        row = await one(db, """
            SELECT submission_id,question_id FROM followup_attempts
            WHERE id=:id AND owner_id=:owner AND course_id=:course AND course_version=:version
        """, id=UUID(aid), owner=owner, course=work.source.course_id, version=version)
        if row is None:
            raise SnapshotError("NOT_FOUND")
        quiz = {"submission_id": str(row["submission_id"]), "question_id": row["question_id"]}
        if source == "variant":
            origin = _reference(work, "basic_quiz",
                                f"{row['submission_id']}:{row['question_id']}", version)

    return {
        **attempt.public(work, version=version),
        "version_state": "current" if current else "historical",
        "detail_state": "question_only" if blank else "feedback", "question": feedback["question"],
        "origin_ref": origin, "original_quiz": quiz, "review_links": links,
        **({} if blank else {"feedback": feedback}),
    }
