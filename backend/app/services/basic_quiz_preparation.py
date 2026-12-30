"""Durable preparation state and independent authorization for a course version."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.basic_quiz_repair import REPAIR_EXHAUSTED, RepairPlan
from app.core.product_mode import course_generation_enabled
from app.services.basic_quiz_schema import QuestionBatch
from app.services.basic_quiz_store import (
    read_candidate,
    read_paper,
    read_quiz_context,
    save_candidate,
)
from app.services.course_output import require_practice_output
from app.services.course_step_settlement import GrantUnavailable, check_grant
from app.services.course_step_store import one, query
from app.services.course_topics import TopicWork, read_topic_work
from app.services.free_course_snapshots import SnapshotError
from app.services.provider_gateway import ProviderError


async def preparation(
    db: AsyncSession, course: UUID, version: str, *, lock: bool = False
) -> RowMapping | None:
    return await one(
        db,
        "SELECT * FROM basic_quiz_preparations WHERE course_id=:course AND course_version=:version"
        + (" FOR UPDATE" if lock else ""),
        course=course,
        version=version,
    )


async def lock_quiz_grants(db: AsyncSession, course: UUID) -> None:
    await query(
        db,
        "SELECT pg_advisory_xact_lock(hashtextextended(:scope, 79))",
        scope=str(course),
    )


# A switched historical branch can have its own trial grant independently of
# the current runtime job binding. Either assignment forbids product funding.
_NO_TRIAL = """
    NOT EXISTS (
        SELECT 1 FROM basic_quiz_prepare_grants b JOIN om_run_grants g ON g.id=b.grant_id
        WHERE b.course_id=c.id AND g.authorization_kind='trial'
    )
    AND NOT EXISTS (
        SELECT 1 FROM om_run_branches b JOIN om_run_grants g ON g.id=b.grant_id
        WHERE b.job_id=j.id AND b.owner_id=c.user_id AND g.authorization_kind='trial'
    )
"""


async def _course_policy(db: AsyncSession, owner: UUID, course: UUID) -> RowMapping | None:
    return await one(
        db,
        f"""
        SELECT (r.grant_id IS NULL OR (g.authorization_kind='product' AND
                  NOT g.revoked AND g.expires_at>clock_timestamp())) AND ({_NO_TRIAL}) AS product,
               coalesce(g.revoked OR g.expires_at<=clock_timestamp(),false) AS disabled
        FROM free_courses c JOIN users u ON u.id=c.user_id AND u.kind='account'
        LEFT JOIN om_course_jobs j ON j.published_course_id=c.id AND j.user_id=c.user_id
        LEFT JOIN om_runtime_jobs r ON r.job_id=j.id AND r.owner_id=c.user_id
        LEFT JOIN om_run_grants g ON g.id=r.grant_id
        WHERE c.id=:course AND c.user_id=:owner AND c.om_classroom IS NOT NULL
        """,
        owner=owner,
        course=course,
    )


async def authorized_stage(
    db: AsyncSession,
    owner: UUID,
    course: UUID,
    version: str,
    stage: str,
    *,
    issue: bool = False,
    lock: bool = False,
) -> RowMapping | None:
    """Read an existing stage grant or issue the missing product grant under a scope lock."""
    if issue or lock:
        await lock_quiz_grants(db, course)
        await query(
            db,
            """
            SELECT g.id FROM om_run_grants g JOIN om_runtime_jobs r ON r.grant_id=g.id
            JOIN om_course_jobs j ON j.id=r.job_id
            WHERE j.published_course_id=:course AND r.owner_id=:owner
            FOR SHARE OF g,r
        """,
            course=course,
            owner=owner,
        )
    policy = await _course_policy(db, owner, course)
    if policy is None or policy["disabled"]:
        raise GrantUnavailable("TRIAL_AUTHORIZATION_UNAVAILABLE")
    grant = await quiz_grant(db, owner, course, version, stage, lock=issue or lock)
    if grant is not None and grant["authorization_kind"] == "trial":
        return grant
    if (
        not policy["product"]
        or not course_generation_enabled()
        or await one(
            db,
            """
        SELECT 1 FROM basic_quiz_prepare_grants b JOIN om_run_grants g ON g.id=b.grant_id
        WHERE b.course_id=:course AND b.course_version=:version
          AND (b.owner_id<>:owner OR g.revoked)
        LIMIT 1
        """,
            owner=owner,
            course=course,
            version=version,
        )
    ):
        raise GrantUnavailable("TRIAL_AUTHORIZATION_UNAVAILABLE")
    if grant is not None:
        return grant
    if not issue:
        return None  # Read-only permission to obtain the missing product grant.
    grant_id = uuid4()
    await query(
        db,
        """
        INSERT INTO om_run_grants(id,expires_at,authorization_kind)
        VALUES (:id,'infinity'::timestamptz,'product')
        """,
        id=grant_id,
    )
    await query(
        db,
        """
        INSERT INTO basic_quiz_prepare_grants(course_id,course_version,owner_id,stage,grant_id)
        VALUES (:course,:version,:owner,:stage,:id)
        """,
        course=course,
        version=version,
        owner=owner,
        stage=stage,
        id=grant_id,
    )
    return await quiz_grant(db, owner, course, version, stage, lock=True)


async def grant_quiz_stage(
    db: AsyncSession,
    owner: UUID,
    course: UUID,
    version: str,
    stage: str,
    *,
    expires_at: datetime,
    call_limit: int,
    byte_limit: int,
    token_limit: int,
) -> UUID:
    """Trusted operator entry point for one explicit, finite authorization."""
    work = await read_topic_work(db, owner, course)
    if work.source.version != version:
        raise SnapshotError("STALE_VERSION")
    await lock_quiz_grants(db, course)
    if await one(
        db,
        """
        SELECT 1 FROM basic_quiz_prepare_grants
        WHERE course_id=:course AND course_version=:version AND stage=:stage
        """,
        course=course,
        version=version,
        stage=stage,
    ):
        raise SnapshotError("QUIZ_GRANT_EXISTS")
    grant = uuid4()
    await query(
        db,
        """
        INSERT INTO om_run_grants (id, expires_at, call_limit, byte_limit, token_limit)
        VALUES (:grant, :expires_at, :call_limit, :byte_limit, :token_limit)
        """,
        grant=grant,
        expires_at=expires_at,
        call_limit=call_limit,
        byte_limit=byte_limit,
        token_limit=token_limit,
    )
    await query(
        db,
        """
        INSERT INTO basic_quiz_prepare_grants (course_id, course_version, owner_id, stage, grant_id)
        VALUES (:course,:version,:owner,:stage,:grant)
        """,
        course=course,
        version=version,
        owner=owner,
        stage=stage,
        grant=grant,
    )
    return grant


async def quiz_grant(
    db: AsyncSession, owner: UUID, course: UUID, version: str, stage: str, *, lock: bool = False
) -> RowMapping | None:
    return await one(
        db,
        """
        SELECT g.*, g.expires_at > clock_timestamp() AS current
        FROM basic_quiz_prepare_grants b JOIN om_run_grants g ON g.id=b.grant_id
        WHERE b.course_id=:course AND b.course_version=:version
          AND b.owner_id=:owner AND b.stage=:stage
        """
        + (" FOR UPDATE OF b, g" if lock else ""),
        course=course,
        version=version,
        owner=owner,
        stage=stage,
    )


async def can_prepare(
    db: AsyncSession, owner: UUID, course: UUID, version: str, stage: str
) -> bool:
    from app.services.account_course_output import bound_output, enabled, published_course_binding
    from app.services.provider_gateway import ProviderError

    if not await one(db, "SELECT singleton FROM om_runtime_control"):
        return False
    try:
        if enabled():
            binding = await published_course_binding(db, owner=owner, course=course, purpose="basic_quiz")
            await bound_output(db, binding)
        grant = await authorized_stage(db, owner, course, version, stage)
        if grant is not None:
            check_grant(grant, calls=1, prompt_bytes=1, tokens=1)
    except (GrantUnavailable, ProviderError):
        return False
    return True


async def _next_round(db: AsyncSession, row: RowMapping) -> QuestionBatch | None:
    if row["candidate_id"] is None or row["attempt_id"] is None:
        return None
    failure = await one(
        db,
        """
        SELECT f.reason FROM basic_quiz_build_failures f
        JOIN om_run_settlements r USING(attempt_id)
        WHERE f.attempt_id=:attempt AND f.course_id=:course AND f.course_version=:version
          AND r.settled_at IS NOT NULL
        """,
        attempt=row["attempt_id"],
        course=row["course_id"],
        version=row["course_version"],
    )
    if failure is None or failure["reason"] != REPAIR_EXHAUSTED:
        return None
    owner, course = row["owner_id"], row["course_id"]
    context = await read_quiz_context(db, owner, course)
    if context.version != row["course_version"] or await read_paper(db, owner, context):
        return None
    candidate = await read_candidate(db, owner, context, row["candidate_id"])
    return RepairPlan(candidate.batch, candidate.audit or candidate.previous_audit).next_round()


async def retry_stage(db: AsyncSession, row: RowMapping) -> str | None:
    if row["state"] != "failed":
        return None
    if row["retryable"]:
        return str(row["stage"])
    if row["attempt_id"] is not None:
        try:
            if await _next_round(db, row) is not None and await can_prepare(
                db, row["owner_id"], row["course_id"], row["course_version"], "review"
            ):
                return "questions"
        except SnapshotError:
            pass
        return None
    # Earlier workers recorded a missing grant as terminal even though no call was sent.
    failure = await one(
        db,
        """
        SELECT reason FROM basic_quiz_build_failures
        WHERE course_id=:course AND course_version=:version AND stage=:stage
        ORDER BY created_at DESC, attempt_id DESC LIMIT 1
    """,
        course=row["course_id"],
        version=row["course_version"],
        stage=row["stage"],
    )
    if failure is None:
        return None
    if failure["reason"] == "CAPABILITY_UNAVAILABLE":
        try:
            require_practice_output()
        except ProviderError:
            return None
        return str(row["stage"])
    if failure["reason"] == "TRIAL_AUTHORIZATION_UNAVAILABLE":
        return str(row["stage"])
    return None


async def enqueue_preparation(
    db: AsyncSession, owner: UUID, work: TopicWork, generation: int
) -> RowMapping:
    """CAS for a manual request. Authorization and replay precede it at the API layer."""
    course, version = work.source.course_id, work.source.version
    row = await preparation(db, course, version, lock=True)
    if row is not None:
        if row["owner_id"] != owner:
            raise SnapshotError("NOT_READY")
        if row["state"] == "unknown":
            raise SnapshotError("UNKNOWN_DISPATCH")
        if row["generation"] != generation:
            raise SnapshotError("STALE_GENERATION")
        resumed = await retry_stage(db, row)
        if resumed is None:
            raise SnapshotError("NOT_READY")
        stage = resumed
    else:
        if generation != 0:
            raise SnapshotError("STALE_GENERATION")
        stage = "questions" if work.manifest else "topics"
    if not await can_prepare(db, owner, course, version, stage):
        raise SnapshotError("NOT_READY")

    if row is None:
        # Use the version already resolved from the actual stored publication. Re-admission
        # can normalize the teaching content, so do not hash the normalized copy here.
        await query(
            db,
            """
            INSERT INTO basic_quiz_topic_manifests(course_id,course_version)
            VALUES (:course,:version) ON CONFLICT DO NOTHING
        """,
            course=course,
            version=version,
        )
        accepted = await one(
            db,
            """
            INSERT INTO basic_quiz_preparations
            (course_id,course_version,owner_id,generation,stage,state)
            VALUES (:course,:version,:owner,1,:stage,'preparing')
            ON CONFLICT DO NOTHING RETURNING *
            """,
            course=course,
            version=version,
            owner=owner,
            stage=stage,
        )
    else:
        candidate_id = row["candidate_id"]
        if not row["retryable"] and row["attempt_id"] is not None:
            batch = await _next_round(db, row)
            if batch is None:
                raise SnapshotError("NOT_READY")
            context = await read_quiz_context(db, owner, course)
            candidate_id = await save_candidate(db, owner, context, batch)
        accepted = await one(
            db,
            """
            UPDATE basic_quiz_preparations
            SET generation=generation+1, state='preparing', retryable=false,
              stage=:stage, candidate_id=:candidate, attempt_id=NULL, updated_at=clock_timestamp()
            WHERE course_id=:course AND course_version=:version RETURNING *
            """,
            course=course,
            version=version,
            stage=stage,
            candidate=candidate_id,
        )
    if accepted is None:
        raise SnapshotError("STALE_GENERATION")
    return accepted


async def queue_published(db: AsyncSession) -> None:
    """Consume only newly published classroom notifications, never backfill legacy courses."""
    await query(
        db,
        """
        INSERT INTO basic_quiz_preparations
            (course_id,course_version,owner_id,generation,stage,state)
        SELECT m.course_id,m.course_version,c.user_id,1,g.stage,'preparing'
        FROM basic_quiz_topic_manifests m JOIN free_courses c ON c.id=m.course_id
        JOIN users u ON u.id=c.user_id AND u.kind='account'
        JOIN basic_quiz_prepare_grants g ON g.course_id=m.course_id
          AND g.course_version=m.course_version AND g.owner_id=c.user_id
          AND g.stage=CASE WHEN m.manifest IS NULL THEN 'topics' ELSE 'questions' END
        JOIN om_run_grants a ON a.id=g.grant_id AND a.authorization_kind='trial'
          AND a.expires_at > clock_timestamp() AND NOT a.revoked
          AND a.used_calls+a.reserved_calls < a.call_limit
        WHERE m.auto_prepare AND EXISTS(SELECT 1 FROM om_runtime_control)
          AND NOT EXISTS (
            SELECT 1 FROM basic_quiz_papers p
            WHERE p.course_id=m.course_id AND p.course_version=m.course_version
          )
          AND NOT EXISTS (
            SELECT 1 FROM basic_quiz_preparations p
            WHERE p.course_id=m.course_id AND p.course_version=m.course_version
          )
        ON CONFLICT DO NOTHING
    """,
    )
    if course_generation_enabled():
        await queue_product_publications(db)


async def queue_product_publications(db: AsyncSession) -> None:
    """Enroll newly published product jobs. Actual grants are issued by the step worker."""
    from app.services.account_course_output import enabled

    await query(
        db,
        """
        INSERT INTO basic_quiz_preparations
          (course_id,course_version,owner_id,generation,stage,state)
        SELECT m.course_id,m.course_version,c.user_id,1,stage.name,'preparing'
        FROM basic_quiz_topic_manifests m JOIN free_courses c ON c.id=m.course_id
        JOIN users u ON u.id=c.user_id AND u.kind='account'
        JOIN om_course_jobs j ON j.published_course_id=c.id AND j.user_id=c.user_id
        JOIN om_runtime_jobs r ON r.job_id=j.id AND r.owner_id=c.user_id
        JOIN om_run_grants g ON g.id=r.grant_id
        CROSS JOIN LATERAL (
            SELECT CASE WHEN m.manifest IS NULL THEN 'topics' ELSE 'questions' END AS name
        ) stage
        WHERE m.product_auto_prepare AND EXISTS (SELECT 1 FROM om_runtime_control)
          AND (NOT :account_only OR j.progress->'account_course_dispatch' ? 'basic_quiz')
          AND g.authorization_kind='product' AND NOT g.revoked
          AND g.expires_at>clock_timestamp()
          AND NOT EXISTS (
            SELECT 1 FROM om_run_branches b JOIN om_run_grants a ON a.id=b.grant_id
            WHERE b.job_id=j.id AND b.owner_id=c.user_id AND a.authorization_kind='trial'
          )
          AND NOT EXISTS (
            SELECT 1 FROM basic_quiz_prepare_grants b JOIN om_run_grants a ON a.id=b.grant_id
            WHERE b.course_id=c.id AND (a.authorization_kind='trial'
                OR (b.course_version=m.course_version AND (a.revoked OR b.owner_id<>c.user_id)))
          )
          AND NOT EXISTS (
            SELECT 1 FROM basic_quiz_papers p
            WHERE p.course_id=m.course_id AND p.course_version=m.course_version
          )
          AND NOT EXISTS (
            SELECT 1 FROM basic_quiz_preparations p
            WHERE p.course_id=m.course_id AND p.course_version=m.course_version
          )
        ORDER BY c.created_at, c.id LIMIT 32
        ON CONFLICT DO NOTHING
        """, account_only=enabled(),
    )
