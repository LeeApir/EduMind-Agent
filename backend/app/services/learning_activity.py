"""Rebuild verified submission references and expire position-only details."""

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.services.basic_quiz_submissions import _checked_review
from app.services.course_step_store import one, query
from app.services.free_course_snapshots import SnapshotError
from app.services.personalized_answers import checked_feedback
from app.services.quiz_followup_common import load_original_source

Source = Literal["basic_quiz", "followup", "personalized"]
logger = logging.getLogger(__name__)

SOURCES = {
    "basic_quiz": ("basic_quiz_submissions", "basic_quiz_id"),
    "followup": ("followup_attempts", "followup_id"),
    "personalized": ("personalized_attempts", "personalized_id"),
}
SHAPES = {
    "basic_quiz": (
        "JOIN basic_quiz_papers p ON p.id=a.paper_id",
        "p.course_id,p.course_version,a.submitted_at AS occurred_at,'quiz' AS kind",
        "p.course_id",
    ),
    "followup": ("", "a.at AS occurred_at,'review' AS kind", "a.course_id"),
    "personalized": (
        "JOIN personalized_jobs j ON j.id=a.job_id",
        """a.submitted_at AS occurred_at,j.question AS frozen_question,
           CASE WHEN a.ordinal=1 THEN 'practice' ELSE 'review' END AS kind""",
        "a.course_id",
    ),
}


@dataclass(frozen=True)
class BackfillPage:
    last: UUID | None
    scanned: int
    inserted: int
    unverified: int


async def verified_submission(db: AsyncSession, source: Source, row: Any) -> bool:
    binding = dict(owner_id=row["owner_id"], course_id=row["course_id"])
    if source == "basic_quiz":
        review = _checked_review(row)
        items = review["items"]
        if not items:
            return False
        for item in items:
            original = await load_original_source(
                db, **binding, submission_id=row["id"],
                question_id=item["question"]["question_id"],
            )
            if original.feedback != item:
                return False
        return True
    if source == "followup":
        original = await load_original_source(
            db, **binding, submission_id=row["submission_id"], question_id=row["question_id"],
        )
        return (original.version, original.course_version, original.rule_version) == (
            row["version"], row["course_version"], row["rule_version"],
        )
    feedback = checked_feedback(row)
    return feedback["question"] == row["frozen_question"] and feedback["result"] in (
        "correct", "incorrect", "self",
    )


async def backfill_submission_page(
    db: AsyncSession, *, owner: UUID, source: Source, after: UUID | None = None, limit: int = 50,
) -> BackfillPage:
    """Run one bounded, retryable page in its own transaction. Use original UTC dates."""
    if not 1 <= limit <= 200:
        raise ValueError("Invalid activity backfill limit")
    table, source_fk = SOURCES[source]
    join, projection, course_ref = SHAPES[source]
    result = await query(db, f"""
        SELECT a.*,{projection},(
            u.kind='account' AND c.user_id=a.owner_id AND c.om_classroom IS NOT NULL
            AND NOT EXISTS (SELECT 1 FROM catalog_releases r WHERE r.id=c.id)
        ) AS eligible
        FROM {table} a {join}
        JOIN free_courses c ON c.id={course_ref}
        JOIN users u ON u.id=a.owner_id
        WHERE a.owner_id=:owner AND (CAST(:after AS uuid) IS NULL OR a.id>:after)
        ORDER BY a.id LIMIT :cap FOR SHARE OF a,c
    """, owner=owner, after=after, cap=limit)
    rows = result.mappings().all()
    inserted = unverified = 0
    for row in rows:
        try:
            verified = row["eligible"] and await verified_submission(db, source, row)
        except (SnapshotError, ValueError, TypeError, KeyError, AttributeError):
            verified = False
        if not verified:
            unverified += 1
            continue
        added = await one(db, f"""
            INSERT INTO learning_activity_index
              (owner_id,course_id,private_course_id,course_version,source,source_id,
               kind,occurred_at,ingest_seq,{source_fk})
            SELECT :owner,:course,:course,:version,:source,:id,:kind,:occurred,
                   learning_activity_next_seq(:owner),:id
            WHERE NOT EXISTS (
                SELECT 1 FROM learning_activity_index
                WHERE owner_id=:owner AND source=:source AND source_id=:id
            )
            ON CONFLICT (owner_id,source,source_id) DO NOTHING
            RETURNING source_id
        """, owner=owner, course=row["course_id"], version=row["course_version"],
            source=source, id=row["id"], kind=row["kind"], occurred=row["occurred_at"])
        inserted += added is not None
    return BackfillPage(rows[-1]["id"] if rows else None, len(rows), inserted, unverified)


async def prune_learning_activity(db: AsyncSession, limit: int = 500) -> dict[str, int]:
    """Expire ancillary data in bounded batches. The last position is independent."""
    if not 1 <= limit <= 2000:
        raise ValueError("Invalid activity retention limit")
    conditions = {
        "learning_activity_index": (
            "source='position' AND occurred_at<=clock_timestamp()-interval '8760 hours'"
        ),
        "learning_position_receipts": "expires_at<=clock_timestamp()",
        "learning_position_leases": """expires_at<=clock_timestamp() AND NOT EXISTS (
            SELECT 1 FROM learning_position_receipts r
            WHERE r.lease_id=learning_position_leases.lease_id
        )""",
    }
    removed = {}
    for table, condition in conditions.items():
        result = await query(db, f"""
            DELETE FROM {table} WHERE ctid IN (
                SELECT ctid FROM {table} WHERE {condition} LIMIT :cap FOR UPDATE SKIP LOCKED
            )
        """, cap=limit)
        removed[table] = result.rowcount
    return removed


async def retention_worker(sessions: async_sessionmaker[AsyncSession]) -> None:
    while True:
        try:
            async with sessions.begin() as db:
                removed = await prune_learning_activity(db)
        except (SQLAlchemyError, OSError):
            logger.warning("Learning activity retention will retry on the next interval")
            removed = {}
        await asyncio.sleep(1 if 500 in removed.values() else 3600)
