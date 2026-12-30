"""Read the authorized activity stream, then group and page its visible facts."""

from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.course_step_store import one, query
from app.services.free_course_snapshots import SnapshotError
from app.services.learning_activity import SHAPES, SOURCES, verified_submission
from app.services.learning_positions import (
    ClassroomLocator,
    Designated,
    HandoutLocator,
    Material,
    learning_material,
    locator_valid,
)


@dataclass(frozen=True)
class Event:
    activity_id: str
    seq: int
    at: datetime
    course: str
    version: str
    kind: str
    detail: dict[str, Any]
    source: str = "position"


def range_start(as_of: datetime, zone: ZoneInfo, period: str) -> datetime | None:
    if period == "all":
        return None
    day = as_of.astimezone(zone).date() - timedelta(days=int(period) - 1)
    return datetime.combine(day, time.min, zone).astimezone(UTC)


def merge(events: list[Event], zone: ZoneInfo) -> list[dict[str, Any]]:
    """Input is already ordered by UTC time and the account's ingestion sequence."""
    rows: list[dict[str, Any]] = []
    previous = None
    for event in events:
        day = event.at.astimezone(zone).date().isoformat()
        if (
            previous and event.kind in ("classroom", "handout")
            and (previous.course, previous.version, previous.kind)
            == (event.course, event.version, event.kind)
            and rows[-1]["local_day"] == day
            and event.at - previous.at <= timedelta(minutes=30)
        ):
            row = rows[-1]
            row["atomic_count"] += 1
        else:
            row = {
                "local_day": day, "course_id": event.course, "course_version": event.version,
                "type": event.kind, "start_at": event.at.isoformat(), "atomic_count": 1,
                "completed_exercises": 0, "reviewed_mistakes": 0,
            }
            rows.append(row)
        row.update(event.detail, activity_id=event.activity_id, tail_at=event.at.isoformat(),
                   tail_seq=event.seq)
        previous = event
    return rows


def position_detail(row: RowMapping, material: Material) -> dict[str, Any]:
    locator = None
    if row["course_version"] == material.version:
        model = ClassroomLocator if row["kind"] == "classroom" else HandoutLocator
        position = model.model_validate(row["locator"])
        if locator_valid(material, position):
            locator = position.model_dump(exclude_none=True)
            if isinstance(position, ClassroomLocator):
                locator.update(scene_index=list(material.scenes).index(position.scene) + 1,
                               scene_count=len(material.scenes))
    return {"locator": locator}


def quiz_detail(row: RowMapping) -> dict[str, Any]:
    items = row["review"]["items"]
    counts = Counter(item["result"] for item in items)
    first = next((item for item in items if item["result"] == "incorrect"), items[0])
    return {
        "results": {k: counts[k] for k in ("correct", "incorrect", "self", "blank")},
        "completed_exercises": len(items) - counts["blank"],
        "locator": {"kind": "quiz_review", "submission_id": str(row["id"]),
                    "question_id": first["question"]["question_id"]},
    }


async def attempt_detail(db: AsyncSession, row: RowMapping, source: str) -> dict[str, Any]:
    attempt = str(row["id"])
    if source == "followup":
        target = await one(db, """
            SELECT m.variant_attempt_id,j.public_content,j.state,j.generation,j.published_generation
            FROM mistake_entries m LEFT JOIN followup_jobs j ON j.id=:job
            WHERE m.owner_id=:owner AND m.submission_id=:submission AND m.question_id=:question
              AND m.version=:version AND m.origin=:origin
        """, owner=row["owner_id"], submission=row["submission_id"], question=row["question_id"],
            version=row["version"], origin=row["origin"], job=row["job_id"])
        locator = None
        if target is not None:
            if row["origin"] == "variant" and (
                target["state"] != "submitted"
                or target["generation"] != target["published_generation"]
                or target["public_content"] != row["feedback"]["question"]
                or (row["ordinal"] == 1 and target["variant_attempt_id"] != row["id"])
            ):
                raise SnapshotError("UNAVAILABLE")
            locator = {
                "kind": "mistake_history", "submission_id": str(row["submission_id"]),
                "question_id": row["question_id"], "version": row["version"],
                "origin": row["origin"], "source": row["source"], "attempt_id": attempt,
            }
    else:
        locator = {"kind": "personalized", "exercise_id": str(row["job_id"]),
                   "attempt_id": attempt}
        if row["ordinal"] > 1:
            first = await one(db, """
                SELECT a.id FROM personalized_attempts a JOIN personalized_mistakes m
                  ON m.attempt_id=a.id AND m.owner_id=a.owner_id
                WHERE a.owner_id=:owner AND a.job_id=:job AND a.ordinal=1
            """, owner=row["owner_id"], job=row["job_id"])
            locator = ({"kind": "personalized_history", "first_attempt_id": str(first["id"]),
                        "attempt_id": attempt} if first else None)
    return {
        "results": {row["feedback"]["result"]: 1}, "completed_exercises": 1,
        "reviewed_mistakes": int(row["kind"] == "review"), "locator": locator,
    }


async def submission_detail(db: AsyncSession, index: RowMapping) -> dict[str, Any] | None:
    source = index["source"]
    table, _ = SOURCES[source]
    join, fields, course_ref = SHAPES[source]
    if source == "personalized":
        join += " AND j.state='submitted'"
        fields += ",j.scope->>'mode' AS mode"
    row = await one(db, f"""
        SELECT a.*,{fields} FROM {table} a {join}
        WHERE a.id=:id AND a.owner_id=:owner AND {course_ref}=:course
    """, id=index["source_id"], owner=index["owner_id"], course=index["course_id"])
    if row is None or any(row[k] != index[k] for k in ("course_version", "kind", "occurred_at")):
        return None
    if not await verified_submission(db, source, row):
        return None
    if source == "basic_quiz":
        return quiz_detail(row)
    detail = await attempt_detail(db, row, source)
    if source == "personalized":
        detail["mode"] = row["mode"]
    return detail


async def read_events(
    db: AsyncSession, owner: UUID, as_of: datetime, watermark: int, designated: Designated | None,
    *, materials: dict[UUID, Material | None] | None = None,
) -> list[Event]:
    result = await query(db, """
        SELECT * FROM learning_activity_index
        WHERE owner_id=:owner AND occurred_at<:as_of AND ingest_seq<=:watermark
          AND (source!='position' OR occurred_at>clock_timestamp()-interval '8760 hours')
        ORDER BY occurred_at,ingest_seq
    """, owner=owner, as_of=as_of, watermark=watermark)
    if materials is None:
        materials = {}
    events = []
    for row in result.mappings():
        course = row["course_id"]
        if course not in materials:
            try:
                materials[course] = await learning_material(
                    db, owner, course, designated, lock=False,
                )
            except SnapshotError:
                materials[course] = None
        material = materials[course]
        if material is None or material.shared != (row["shared_release_id"] is not None):
            continue
        try:
            detail = (position_detail(row, material) if row["source"] == "position"
                      else await submission_detail(db, row))
        except (SnapshotError, TypeError, KeyError, ValueError, AttributeError):
            continue
        if detail is None:
            continue
        if detail["locator"] is None:
            detail.update(locator=None, location_status="unavailable")
        detail["title"] = material.title
        detail["shared"] = material.shared
        events.append(Event(
            str(row["source_id"]), row["ingest_seq"], row["occurred_at"].astimezone(UTC),
            str(course), row["course_version"], row["kind"], detail, row["source"],
        ))
    return events
