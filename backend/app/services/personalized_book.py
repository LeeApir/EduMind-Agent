"""Project authorized mistake sources using the explicitly selected mixed view."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.course_step_store import query
from app.services.free_course_snapshots import SnapshotError
from app.services.mistake_book import MistakeFilters, read_book
from app.services.personalized_answers import mistake_summary
from app.services.personalized_scope import Designated, practice_material


async def read_mixed_book(
    db: AsyncSession, owner: UUID, filters: MistakeFilters, *, designated: Designated | None
) -> dict[str, Any]:
    records: list[tuple[datetime, str, dict[str, Any]]] = []
    await read_book(db, owner, filters, designated=designated, activity=records)
    rows = await query(db, """
        SELECT a.*,m.incorrect_count,m.consolidated,m.revision,m.last_activity_at
        FROM personalized_mistakes m
        JOIN personalized_attempts a ON a.id=m.attempt_id AND a.owner_id=m.owner_id
        JOIN personalized_jobs j ON j.id=a.job_id AND j.state='submitted'
        WHERE m.owner_id=:owner AND a.ordinal=1
    """, owner=owner)
    titles: dict[UUID, str | None] = {}
    for row in rows.mappings():
        course = row["course_id"]
        if course not in titles:
            try:
                work = await practice_material(db, owner, course, designated=designated)
                titles[course] = work.source.classroom["title"]
            except SnapshotError as exc:
                if exc.code not in ("NOT_FOUND", "CLASSROOM_MATERIAL_UNAVAILABLE"):
                    raise
                titles[course] = None
        title = titles[course]
        if title is None:
            continue
        entry = mistake_summary(row, row)
        if filters.matches(entry):
            records.append((row["last_activity_at"], title, entry))

    def sort_key(record: tuple[datetime, str, dict[str, Any]]) -> tuple[float, str, str, str, int]:
        time, _, entry = record
        source = entry.get("attempt_id") or entry["submission_id"]
        return (-time.timestamp(), entry["origin"], source, entry["question_id"], entry["version"])

    groups: dict[str, dict[str, Any]] = {}
    for _, title, entry in sorted(records, key=sort_key):
        course = entry["course_id"]
        groups.setdefault(course, {"course_id": course, "title": title, "entries": []})[
            "entries"
        ].append(entry)
    return {"view": "mixed", "groups": list(groups.values())}
