"""Aggregate verified atomic activity independently of current mastery and resume data."""

from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.course_mastery import project_mastery
from app.services.course_mastery_rules import Level
from app.services.course_step_store import one, query
from app.services.free_course_snapshots import SnapshotError
from app.services.learning_activity import SHAPES, SOURCES
from app.services.learning_history import Event, position_detail, range_start, read_events
from app.services.learning_positions import Designated, Material, learning_material

LEVELS = tuple(reversed(Level))


def distribution(topics: list[dict[str, Any]]) -> list[int] | None:
    if not topics:
        return None
    counts = Counter(topic["level"] for topic in topics)
    return [counts[level] for level in LEVELS]


def summarize(
    events: list[Event], courses: dict[str, dict[str, Any]], as_of: datetime,
    zone: ZoneInfo, period: str,
) -> dict[str, Any]:
    start = range_start(as_of, zone, period)
    if start is None and events:
        start = events[0].at
    daily: dict[date, Counter[str]] = defaultdict(Counter)
    exercises: Counter[str] = Counter()
    reviews = 0
    recent: dict[str, Event] = {}
    for event in events:
        recent[event.course] = event
        if start is not None and event.at < start:
            continue
        day = event.at.astimezone(zone).date()
        counts = daily[day]
        quantity = event.detail.get("completed_exercises", 0)
        if quantity:
            counts[event.course] += quantity
        exercises[event.course] += quantity
        reviews += event.detail.get("reviewed_mistakes", 0)

    days = []
    if start is not None:
        day = start.astimezone(zone).date()
        last = as_of.astimezone(zone).date()
        while day <= last:
            counts = daily.get(day, Counter())
            days.append({"day": day.isoformat(), "by_course": dict(counts),
                         "total": sum(counts.values())})
            day += timedelta(days=1)

    rows = []
    totals: Counter[int] = Counter()
    ordered = list(dict.fromkeys(event.course for event in reversed(events)))
    ordered.extend(course for course in courses if course not in recent)
    for course in ordered:
        info = courses[course]
        if info["distribution"]:
            totals.update(dict(enumerate(info["distribution"])))
        event = recent.get(course)
        latest = None
        if event:
            latest = {
                "activity_id": event.activity_id, "occurred_at": event.at.isoformat(),
                "course_version": event.version, "type": event.kind,
                "locator": event.detail.get("locator"),
            }
            if latest["locator"] is None:
                latest["location_status"] = "unavailable"
        rows.append({**info, "course_id": course, "completed_exercises": exercises[course],
                     "latest_activity": latest})
    return {
        "range": period, "time_zone": zone.key, "as_of": as_of.isoformat(),
        "range_start": start.isoformat() if start else None,
        "totals": {"study_days": len(daily), "active_courses": len(exercises),
                   "completed_exercises": sum(exercises.values()), "reviewed_mistakes": reviews},
        "days": days, "courses": rows,
        "current": {"level_order": list(LEVELS),
                    "distribution": [totals[i] for i in range(len(LEVELS))] if totals else None},
    }


async def coverage(
    db: AsyncSession, owner: UUID, as_of: datetime, courses: list[UUID], events: list[Event],
) -> str:
    # Only admitted private courses participate, including originals still awaiting backfill.
    if not courses:
        return "complete_for_enabled_sources"
    counts = Counter(event.source for event in events)
    for source, (table, _) in SOURCES.items():
        join, fields, course_ref = SHAPES[source]
        original = await one(db, f"""
            SELECT count(*) AS total FROM (
                SELECT {fields} FROM {table} a {join}
                WHERE a.owner_id=:owner AND {course_ref}=ANY(CAST(:courses AS uuid[]))
            ) originals WHERE occurred_at<:as_of
        """, owner=owner, courses=courses, as_of=as_of)
        assert original is not None
        if counts[source] != original["total"]:
            return "partial"
    return "complete_for_enabled_sources"


async def read_overview(
    db: AsyncSession, owner: UUID, as_of: datetime, watermark: int, zone: ZoneInfo,
    period: str, designated: Designated | None,
) -> dict[str, Any]:
    as_of = as_of.astimezone(UTC)
    materials: dict[UUID, Material | None] = {}
    events = await read_events(db, owner, as_of, watermark, designated, materials=materials)
    private = await query(db, """
        SELECT id FROM free_courses WHERE user_id=:owner AND om_classroom IS NOT NULL
        ORDER BY id
    """, owner=owner)
    for course in private.scalars():
        if course not in materials:
            try:
                materials[course] = await learning_material(
                    db, owner, course, designated, lock=False,
                )
            except SnapshotError:
                continue
    positions = await query(db, """
        SELECT * FROM learning_positions WHERE owner_id=:owner AND accepted_at<:as_of
        ORDER BY accepted_at DESC,kind
    """, owner=owner, as_of=as_of)
    latest = {}
    for row in positions.mappings():
        course = row["course_id"]
        if course not in materials:
            try:
                materials[course] = await learning_material(
                    db, owner, course, designated, lock=False,
                )
            except SnapshotError:
                materials[course] = None
        material = materials[course]
        if material is None or course in latest:
            continue
        locator = position_detail(row, material)["locator"]
        if locator is not None:
            latest[course] = {
                "locator": locator, "course_version": material.version,
                "accepted_at": row["accepted_at"].astimezone(UTC).isoformat(),
            }

    studied = {event.course for event in events}
    courses: dict[str, dict[str, Any]] = {}
    private_ids = []
    for course, material in materials.items():
        if material is None or (
            material.shared and str(course) not in studied and course not in latest
        ):
            continue
        levels = None
        if material.work is not None:
            private_ids.append(course)
            manifest = material.work.manifest
            if manifest and manifest.course_version == material.version and (
                len({topic.id for topic in manifest.topics}) == len(manifest.topics)
            ):
                mastery = await project_mastery(db, owner, material.work)
                levels = distribution(mastery["topics"])
        courses[str(course)] = {
            "title": material.title, "course_version": material.version,
            "distribution": levels, "action": "resume" if material.shared else "analysis",
            "latest_position": latest.get(course),
        }

    result = summarize(events, courses, as_of, zone, period)
    result["coverage"] = await coverage(db, owner, as_of, private_ids, events)
    return result
