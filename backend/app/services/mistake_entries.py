"""Project verified quiz mistakes without changing the original attempts."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.course_step_store import one, query
from app.services.free_course_snapshots import SnapshotError
from app.services.quiz_followup_common import (
    Attempt,
    OriginalSource,
    freeze_source,
    load_original_source,
)


@dataclass(frozen=True, slots=True)
class BackfillResult:
    submissions: int
    mistakes: int
    inserted: int


class BackfillError(ValueError):
    def __init__(self, submission_id: UUID, code: str) -> None:
        super().__init__(f"Submission {submission_id}: {code}")


async def _insert_automatic(
    db: AsyncSession,
    *,
    source: OriginalSource,
    at: datetime,
    variant: UUID | None = None,
) -> bool:
    origin = "original" if variant is None else "variant"
    scope = {**source.key(), "origin": origin}
    inserted = await one(
        db,
        """
        INSERT INTO mistake_entries
          (owner_id,submission_id,question_id,version,origin,course_id,course_version,
           collection,variant_attempt_id,incorrect_count,last_activity_at)
        VALUES (:owner,:submission,:question,:version,:origin,:course,:course_version,
                'automatic',:variant,1,:at)
        ON CONFLICT (owner_id,submission_id,question_id,version,origin) DO NOTHING
        RETURNING 1
        """,
        **scope,
        course=source.course_id,
        course_version=source.course_version,
        variant=variant,
        at=at,
    )
    if inserted is not None:
        return True
    previous = await one(
        db,
        """
        SELECT course_id,course_version,collection,variant_attempt_id,revision,
               consolidated,incorrect_count,last_activity_at
        FROM mistake_entries
        WHERE owner_id=:owner AND submission_id=:submission AND question_id=:question
          AND version=:version AND origin=:origin
        """,
        **scope,
    )
    if (
        previous is None
        or previous["course_id"] != source.course_id
        or previous["course_version"] != source.course_version
        or previous["collection"] != "automatic"
        or previous["variant_attempt_id"] != variant
        or previous["last_activity_at"] < at
        or (
            previous["revision"] == 1
            and (
                previous["last_activity_at"] != at
                or previous["incorrect_count"] != 1
                or previous["consolidated"]
            )
        )
    ):
        raise SnapshotError("UNAVAILABLE")
    return False


async def record_original_mistake(db: AsyncSession, *, source: OriginalSource) -> bool:
    """Freeze the checked source and index an original wrong answer once."""
    if source.feedback["result"] != "incorrect":
        return False
    await freeze_source(db, source=source)
    return await _insert_automatic(db, source=source, at=source.submitted_at)


async def record_variant_mistake(
    session: AsyncSession, *, source: OriginalSource, attempt: Attempt
) -> bool:
    """Index a first variant attempt after append_attempt, in the caller's transaction."""
    row = await one(
        session,
        """
        SELECT origin,source,ordinal,feedback,result,at,first_independent
        FROM followup_attempts
        WHERE id=:id AND owner_id=:owner AND submission_id=:submission
          AND question_id=:question AND version=:version
        """,
        **source.key(),
        id=attempt.id,
    )
    if (
        row is None
        or row["origin"] != attempt.origin
        or row["source"] != attempt.source
        or row["ordinal"] != attempt.ordinal
        or row["feedback"] != attempt.feedback
        or row["at"] != attempt.at
        or row["first_independent"] != attempt.first_independent
        or attempt.origin != "variant"
        or attempt.source != "variant"
        or attempt.ordinal != 1
        or source.feedback["result"] != "incorrect"
    ):
        raise SnapshotError("UNAVAILABLE")
    if row["result"] != "incorrect":
        return False
    return await _insert_automatic(session, source=source, variant=attempt.id, at=attempt.at)


async def backfill_original_mistakes(db: AsyncSession, *, batch_size: int = 100) -> BackfillResult:
    """Scan and reconcile a stable cohort. The caller rolls back the whole run on any error."""
    if not 1 <= batch_size <= 1000:
        raise ValueError("batch_size must be between 1 and 1000")
    upper = await one(db, "SELECT id FROM basic_quiz_submissions ORDER BY id DESC LIMIT 1")
    cursor = None
    submissions = mistakes = inserted = 0
    while upper is not None:
        batch = (
            (
                await query(
                    db,
                    """
                SELECT s.id,s.owner_id,p.course_id,p.questions,
                  (SELECT count(*) FROM basic_quiz_evidence e WHERE e.submission_id=s.id)
                    AS evidence_count
                FROM basic_quiz_submissions s JOIN basic_quiz_papers p ON p.id=s.paper_id
                WHERE s.id<=:upper AND (CAST(:cursor AS uuid) IS NULL OR s.id>:cursor)
                ORDER BY s.id LIMIT :batch_size
                """,
                    cursor=cursor,
                    upper=upper["id"],
                    batch_size=batch_size,
                )
            )
            .mappings()
            .all()
        )
        if not batch:
            break
        for row in batch:
            cursor = row["id"]
            try:
                questions = row["questions"]
                if not isinstance(questions, list) or not questions:
                    raise SnapshotError("UNAVAILABLE")
                sources = [
                    await load_original_source(
                        db,
                        owner_id=row["owner_id"],
                        submission_id=cursor,
                        question_id=question["question_id"],
                        course_id=row["course_id"],
                        lock=True,
                    )
                    for question in questions
                ]
                if (
                    sum(s.feedback["result"] in ("correct", "incorrect") for s in sources)
                    != row["evidence_count"]
                ):
                    raise SnapshotError("UNAVAILABLE")
                for source in sources:
                    if source.feedback["result"] == "incorrect":
                        mistakes += 1
                        inserted += await record_original_mistake(db, source=source)
            except SnapshotError as exc:
                raise BackfillError(cursor, exc.code) from None
            except (KeyError, TypeError, AttributeError):
                raise BackfillError(cursor, "UNAVAILABLE") from None
            submissions += 1

    # Live submissions may commit behind the cursor. Both halves of each live write must
    # be visible together. Compare exact original keys in one statement before enabling reads.
    mismatch = await one(
        db,
        """
        WITH expected AS (
            SELECT s.owner_id,s.id AS submission_id,item#>>'{question,question_id}' AS question_id,
                   item#>>'{question,version}' AS version
            FROM basic_quiz_submissions s
            CROSS JOIN LATERAL jsonb_array_elements(s.review->'items') item
            WHERE item->>'result'='incorrect'
        ), indexed AS (
            SELECT owner_id,submission_id,question_id,version::text AS version
            FROM mistake_entries WHERE origin='original' AND collection='automatic'
        )
        SELECT coalesce(e.submission_id,i.submission_id) AS id,
               CASE WHEN e.submission_id IS NULL THEN 'UNEXPECTED_ORIGINAL_MISTAKE'
                    ELSE 'MISSING_ORIGINAL_MISTAKE' END AS code
        FROM expected e FULL JOIN indexed i USING (owner_id,submission_id,question_id,version)
        WHERE e.submission_id IS NULL OR i.submission_id IS NULL
        ORDER BY id LIMIT 1
        """,
    )
    if mismatch is not None:
        raise BackfillError(mismatch["id"], mismatch["code"])
    return BackfillResult(submissions, mistakes, inserted)
