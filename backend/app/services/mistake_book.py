"""Read authorized mistake summaries and histories from frozen quiz sources."""

from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import UUID

from pydantic import Field, model_validator
from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.basic_quiz_drafts import Answer
from app.services.basic_quiz_schema import QuestionKind, TopicID
from app.services.course_step_store import one, query
from app.services.course_topics import StrictModel
from app.services.free_course_snapshots import SnapshotError
from app.services.quiz_followup_common import (
    Origin,
    OriginalSource,
    SourceBinding,
    append_attempt,
    load_original_source,
)

_ROW = """
    SELECT m.*,a.feedback AS variant_feedback
    FROM mistake_entries m
    LEFT JOIN followup_attempts a ON a.id=m.variant_attempt_id AND a.owner_id=m.owner_id
"""
_SCOPE = """
    m.owner_id=:owner AND m.submission_id=:submission AND m.question_id=:question
    AND m.version=:version AND m.origin=:origin
"""


class MistakeFilters(StrictModel):
    course_id: TopicID | None = None
    course_version: TopicID | None = None
    topic_id: TopicID | None = None
    kind: QuestionKind | None = None
    difficulty: Literal["基础理解", "常规应用", "深入推理"] | None = None
    consolidated: bool | None = None

    @model_validator(mode="after")
    def validate_topic_scope(self) -> "MistakeFilters":
        if self.topic_id is not None and (self.course_id is None or self.course_version is None):
            raise ValueError("A topic requires a course and version.")
        return self

    def matches(self, entry: dict[str, Any]) -> bool:
        return all(
            entry[name] == value
            for name, value in self.model_dump(exclude_none=True).items()
            if name != "topic_id"
        ) and (self.topic_id is None or any(t["id"] == self.topic_id for t in entry["topics"]))


async def get_mistake(
    db: AsyncSession,
    source: OriginalSource,
    origin: Origin,
    *,
    lock: Literal["share", "update"] | None = None,
) -> RowMapping:
    clause = {None: "", "share": " FOR SHARE OF m", "update": " FOR UPDATE OF m"}[lock]
    row = await one(
        db,
        _ROW + " WHERE " + _SCOPE + clause,
        **source.key(),
        origin=origin,
    )
    if row is None:
        raise SnapshotError("NOT_FOUND")
    return row


def _entry_feedback(source: OriginalSource, row: RowMapping) -> dict[str, Any]:
    if (
        row["owner_id"] != source.owner_id
        or row["course_id"] != source.course_id
        or row["course_version"] != source.course_version
        or row["submission_id"] != source.submission_id
        or row["question_id"] != source.question_id
        or row["version"] != source.version
    ):
        raise SnapshotError("UNAVAILABLE")
    if row["origin"] == "variant":
        if source.feedback["result"] != "incorrect" or not isinstance(
            row["variant_feedback"], dict
        ):
            raise SnapshotError("UNAVAILABLE")
        return row["variant_feedback"]
    expected = "self" if row["collection"] == "bookmark" else "incorrect"
    if source.feedback["result"] != expected:
        raise SnapshotError("UNAVAILABLE")
    return source.feedback


def entry_summary(source: OriginalSource, row: RowMapping) -> dict[str, Any]:
    feedback = _entry_feedback(source, row)
    try:
        return {
            **source.binding().model_dump(),
            "submission_id": str(source.submission_id),
            "question_id": source.question_id,
            "origin": row["origin"],
            "prompt": feedback["question"]["prompt"],
            "kind": feedback["question"]["kind"],
            "difficulty": feedback["dimensions"]["difficulty"],
            "topics": [{"id": t["id"], "name": t["name"]} for t in feedback["topics"]],
            "incorrect_count": row["incorrect_count"],
            "consolidated": row["consolidated"],
            "revision": row["revision"],
        }
    except (KeyError, TypeError):
        raise SnapshotError("UNAVAILABLE") from None


async def read_book(
    db: AsyncSession,
    owner: UUID,
    filters: MistakeFilters,
    *,
    designated: Callable[[AsyncSession, UUID], Awaitable[str | None]] | None,
    activity: list[tuple[datetime, str, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    # A pre-0068 submission can exist before the explicit backfill. Never present
    # a partial book as an empty one, or index historical records on a GET.
    missing = await query(
        db,
        """
        SELECT DISTINCT p.course_id FROM basic_quiz_evidence e
        JOIN basic_quiz_submissions s ON s.id=e.submission_id AND s.owner_id=e.owner_id
        JOIN basic_quiz_papers p ON p.id=s.paper_id
        JOIN free_courses c ON c.id=p.course_id AND c.user_id=e.owner_id
        WHERE e.owner_id=:owner AND NOT e.correct AND c.om_classroom IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM catalog_releases r WHERE r.id=c.id)
          AND NOT EXISTS (
            SELECT 1 FROM mistake_entries m WHERE m.owner_id=e.owner_id
              AND m.submission_id=e.submission_id AND m.question_id=e.question_id
              AND m.version=e.version AND m.origin='original' AND m.collection='automatic'
          )
        """,
        owner=owner,
    )
    for course_id in missing.scalars():
        if designated is None or await designated(db, course_id) is None:
            raise SnapshotError("UNAVAILABLE")
    rows = (
        await query(
            db,
            """
            SELECT m.*,a.feedback AS variant_feedback,
                   coalesce(nullif(c.om_classroom->>'title',''),c.original_goal) AS title
            FROM mistake_entries m
            JOIN free_courses c ON c.id=m.course_id AND c.user_id=m.owner_id
            LEFT JOIN followup_attempts a ON a.id=m.variant_attempt_id AND a.owner_id=m.owner_id
            WHERE m.owner_id=:owner AND c.om_classroom IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM catalog_releases r WHERE r.id=c.id)
            ORDER BY m.last_activity_at DESC,m.course_id,m.submission_id,m.question_id,
                     m.version,m.origin
            """,
            owner=owner,
        )
    ).mappings()
    groups: dict[UUID, dict[str, Any]] = {}
    course_access: dict[UUID, bool] = {}
    for row in rows:
        course = row["course_id"]
        if course not in course_access:
            course_access[course] = designated is None or await designated(db, course) is None
        if not course_access[course]:
            continue
        try:
            source = await load_original_source(
                db,
                owner_id=owner,
                course_id=course,
                submission_id=row["submission_id"],
                question_id=row["question_id"],
            )
        except SnapshotError as exc:
            if exc.code == "NOT_FOUND":
                continue
            raise
        entry = entry_summary(source, row)
        if filters.matches(entry):
            if activity is not None:
                activity.append((row["last_activity_at"], row["title"], entry))
            groups.setdefault(
                course, {"course_id": str(course), "title": row["title"], "entries": []}
            )["entries"].append(entry)
    return {"groups": list(groups.values())}


def _public_question(feedback: dict[str, Any]) -> dict[str, Any]:
    try:
        raw = feedback["question"]
        question = {key: raw[key] for key in ("question_id", "version", "kind", "prompt")}
        if raw["kind"] in ("single", "multiple", "judge"):
            question["options"] = [
                {key: option[key] for key in ("id", "label")} for option in raw["options"]
            ]
        return question
    except (KeyError, TypeError):
        raise SnapshotError("UNAVAILABLE") from None


def _public_feedback(feedback: dict[str, Any]) -> dict[str, Any]:
    try:
        return {
            "question": _public_question(feedback),
            **{key: feedback[key] for key in ("response", "result", "reference", "explanation")},
            "topics": [
                {key: topic[key] for key in ("id", "name", "scene", "chapter")}
                for topic in feedback["topics"]
            ],
            "dimensions": {
                key: feedback["dimensions"][key]
                for key in ("difficulty", "importance", "novelty", "breadth")
            },
        }
    except (KeyError, TypeError):
        raise SnapshotError("UNAVAILABLE") from None


async def read_history(
    db: AsyncSession,
    source: OriginalSource,
    origin: Origin,
) -> dict[str, Any]:
    entry = await get_mistake(db, source, origin, lock="share")
    summary = entry_summary(source, entry)
    rows = (
        await query(
            db,
            """
            SELECT id,source,ordinal,feedback,at
            FROM followup_attempts
            WHERE owner_id=:owner AND submission_id=:submission AND question_id=:question
              AND version=:version AND origin=:origin
            ORDER BY ordinal
            """,
            **source.key(),
            origin=origin,
        )
    ).mappings()
    previous = source.submitted_at
    history = []
    if origin == "original":
        history.append(
            {
                "source": "after_class",
                "at": previous.astimezone(timezone.utc).isoformat(),
                "feedback": _public_feedback(source.feedback),
            }
        )
    for ordinal, row in enumerate(rows, 1):
        first_variant = ordinal == 1 and origin == "variant"
        if (
            row["ordinal"] != ordinal
            or row["at"] < previous
            or (
                first_variant
                and (row["source"] != "variant" or row["id"] != entry["variant_attempt_id"])
            )
            or (not first_variant and row["source"] != "redo")
        ):
            raise SnapshotError("UNAVAILABLE")
        previous = row["at"]
        history.append(
            {
                "source": row["source"],
                "at": previous.astimezone(timezone.utc).isoformat(),
                "feedback": _public_feedback(row["feedback"]),
            }
        )
    if not history:
        raise SnapshotError("UNAVAILABLE")
    return {"entry": summary, "attempts": history}


async def bookmark_essay(db: AsyncSession, source: OriginalSource) -> dict[str, Any]:
    """Create a bookmark within run_command's source lock and receipt transaction."""
    await query(
        db,
        """
        INSERT INTO mistake_entries
          (owner_id,submission_id,question_id,version,origin,course_id,course_version,
           collection,incorrect_count,last_activity_at)
        VALUES (:owner,:submission,:question,:version,'original',:course,:course_version,
                'bookmark',0,greatest(clock_timestamp(),:at))
        ON CONFLICT (owner_id,submission_id,question_id,version,origin) DO NOTHING
        """,
        **source.key(),
        course=source.course_id,
        course_version=source.course_version,
        at=source.submitted_at,
    )
    return entry_summary(source, await get_mistake(db, source, "original"))


class RevisionCommand(SourceBinding):
    revision: int = Field(ge=1)


class Redo(RevisionCommand):
    answer: Answer


class Mark(RevisionCommand):
    consolidated: bool


async def read_redo(db: AsyncSession, source: OriginalSource, origin: Origin) -> dict[str, Any]:
    entry = await get_mistake(db, source, origin)
    # The history remains readable after a version change, while redo is for the current version.
    current = await load_original_source(
        db,
        owner_id=source.owner_id,
        submission_id=source.submission_id,
        question_id=source.question_id,
        course_id=source.course_id,
        binding=source.binding(),
    )
    return {
        "revision": entry["revision"],
        "question": _public_question(_entry_feedback(current, entry)),
    }


async def redo_mistake(
    db: AsyncSession, source: OriginalSource, origin: Origin, command: Redo
) -> dict[str, Any]:
    entry = await get_mistake(db, source, origin, lock="update")
    if entry["revision"] != command.revision:
        raise SnapshotError("REVISION_CONFLICT")
    question = _public_question(_entry_feedback(source, entry))
    if command.answer.question_id != question["question_id"]:
        raise SnapshotError("INVALID_INPUT")
    if command.answer.version != question["version"]:
        raise SnapshotError("STALE_VERSION")
    attempt = await append_attempt(
        db, source=source, origin=origin, answer=command.answer, kind="redo"
    )
    wrong = attempt.feedback["result"] == "incorrect"
    await query(
        db,
        f"""
        UPDATE mistake_entries m
        SET revision=revision+1, incorrect_count=incorrect_count+:increment,
            consolidated=consolidated AND NOT :wrong,
            last_activity_at=greatest(last_activity_at,:at)
        WHERE {_SCOPE}
        """,
        **source.key(),
        origin=origin,
        increment=int(wrong),
        wrong=wrong,
        at=attempt.at,
    )
    return await read_history(db, source, origin)


async def mark_mistake(
    db: AsyncSession, source: OriginalSource, origin: Origin, command: Mark
) -> dict[str, Any]:
    entry = await get_mistake(db, source, origin, lock="update")
    if entry["revision"] != command.revision:
        raise SnapshotError("REVISION_CONFLICT")
    _entry_feedback(source, entry)
    if entry["consolidated"] != command.consolidated:
        await query(
            db,
            f"""
            UPDATE mistake_entries m
            SET consolidated=:consolidated, revision=revision+1,
                last_activity_at=greatest(last_activity_at,clock_timestamp())
            WHERE {_SCOPE}
            """,
            **source.key(),
            origin=origin,
            consolidated=command.consolidated,
        )
        entry = await get_mistake(db, source, origin)
    return entry_summary(source, entry)
