"""Durable submission-driven scheduling for the approved profile evaluation purpose."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.services.course_analysis import analysis_work
from app.services.course_analysis_quizzes import read_quizzes
from app.services.course_mastery_review import Ability
from app.services.course_step_settlement import (
    CapacityBusy,
    DispatchUnavailable,
    Reservation,
    TerminalReceipt,
    commit_dispatch_intent,
    settle_dispatch,
)
from app.services.course_step_store import document_bytes, document_digest, one, query
from app.services.free_course_snapshots import SnapshotError
from app.services.demo_evaluation_policy import demo_evaluation, owner_filter
from app.services.learning_evaluation_policy import (
    DailyEvaluationPolicy, EvaluationPolicy,
    Stage,
    authorization,
    check_stage,
    reserve_stage,
)
from app.services.learning_profile import IndependentAttempt, project_profile_facts
from app.services.personalized_scope import Designated

Sessions = async_sessionmaker[AsyncSession]
ACTIVE = "('queued','reserved','dispatching','unknown','awaiting_review')"
NO_SEND = TerminalReceipt("cancelled_reservation", 0, 0, 0)


@dataclass(frozen=True, slots=True)
class EvaluationClaim:
    job_id: UUID
    stage: Stage
    reservation: Reservation
    provider: str
    model: str


def _scope(row: RowMapping) -> dict[str, Any]:
    return {name: row[name] for name in ("owner_id", "course_id", "course_version")}


def _entry(item: IndependentAttempt) -> dict[str, Any]:
    basis = item.basis
    return {
        "source": basis.source, "attempt_id": basis.attempt_id,
        "digest": document_digest([
            item.source_digest, basis.result, item.primary_ability,
            [[a.topic_id, a.target_id, a.result, a.reviewed_family] for a in item.attributions],
            basis.submitted_at.isoformat(), basis.position,
        ]),
    }


def _key(source: str, attempt_id: str) -> str:
    return document_digest([source, attempt_id])


def _event_owns(row: RowMapping, basis: dict[str, Any]) -> bool:
    if basis["source"] != row["source"]:
        return False
    source_id = str(row["source_id"])
    if row["source"] == "basic_quiz":
        return basis["attempt_id"].partition(":")[0] == source_id
    return basis["attempt_id"] == source_id


async def _facts(
    db: AsyncSession, row: RowMapping, designated: Designated | None,
    *, before: datetime | None = None,
) -> tuple[UUID | None, list[IndependentAttempt]]:
    owner, course, version = (row[key] for key in ("owner_id", "course_id", "course_version"))
    # Serialize with ownership changes through dispatch intent, not through provider execution.
    current = await one(db, """
        SELECT id FROM free_courses WHERE id=:course AND user_id=:owner FOR SHARE
    """, course=course, owner=owner)
    if current is None:
        raise SnapshotError("NOT_FOUND")
    work = await analysis_work(db, owner, course, designated=designated)
    if work.source.version != version:
        raise SnapshotError("STALE_VERSION")
    quizzes = await read_quizzes(db, owner, work, current_only=True)
    first = min(
        (quiz for quiz in quizzes if before is None or quiz.submitted_at <= before),
        key=lambda quiz: (quiz.submitted_at, quiz.submission_id), default=None,
    )
    if first is None:
        return None, []
    profile = await project_profile_facts(db, owner, work)
    return first.submission_id, [
        item for item in profile.independent if before is None or item.basis.submitted_at <= before
    ]


async def _admitted(
    db: AsyncSession, job: RowMapping, policy: EvaluationPolicy | DailyEvaluationPolicy | None,
    designated: Designated | None,
) -> list[IndependentAttempt]:
    await authorization(db, job, policy)
    return await verified_snapshot(db, job, designated)


async def verified_snapshot(
    db: AsyncSession, job: RowMapping, designated: Designated | None,
) -> list[IndependentAttempt]:
    if not job["snapshot"]:
        raise SnapshotError("UNAVAILABLE")
    if document_digest([str(job["first_quiz_id"]), job["snapshot"]]) != job["snapshot_digest"]:
        raise SnapshotError("UNAVAILABLE")
    first, facts = await _facts(db, job, designated)
    known = {_key(i.basis.source, i.basis.attempt_id): i for i in facts}
    if first != job["first_quiz_id"]:
        raise SnapshotError("NOT_FOUND")
    selected = []
    for entry in job["snapshot"]:
        item = known.get(_key(entry["source"], entry["attempt_id"]))
        if item is None or _entry(item) != {k: v for k, v in entry.items() if k != "number"}:
            raise SnapshotError("UNAVAILABLE")
        selected.append(item)
    return selected


async def _state(db: AsyncSession, job_id: UUID, state: str, *, charged: bool = False) -> None:
    await query(db, """
        UPDATE profile_evaluation_jobs SET state=:state,charged=(charged OR :charged),
            body=CASE WHEN :state IN ('cancelled','failed') THEN NULL ELSE body END,
            snapshot=CASE WHEN :state IN ('cancelled','failed')
                          THEN NULL ELSE snapshot END,
            updated_at=clock_timestamp() WHERE id=:job
    """, job=job_id, state=state, charged=charged)


async def _job_for_claim(db: AsyncSession, claim: EvaluationClaim) -> RowMapping | None:
    return await one(db, """
        SELECT j.*,d.lease_until>clock_timestamp() AS within_lease
        FROM profile_evaluation_jobs j JOIN profile_evaluation_dispatches d ON d.job_id=j.id
        WHERE j.id=:id AND d.attempt_id=:attempt AND j.stage=d.stage AND d.active
          AND d.stage=:stage
        FOR UPDATE OF j
    """, id=claim.job_id, attempt=claim.reservation.attempt, stage=claim.stage)


async def _deactivate(db: AsyncSession, attempt: UUID) -> None:
    await query(db, """
        UPDATE profile_evaluation_dispatches SET active=false WHERE attempt_id=:attempt
    """, attempt=attempt)


async def _consume(db: AsyncSession, seq: int) -> None:
    await query(db, """
        UPDATE profile_evaluation_events SET processed_at=clock_timestamp() WHERE seq=:seq
    """, seq=seq)


async def _reserve(
    db: AsyncSession, job: RowMapping, policy: EvaluationPolicy | DailyEvaluationPolicy, stage: Stage,
) -> EvaluationClaim:
    reservation = await reserve_stage(db, job, policy, stage)
    await query(db, """
        UPDATE profile_evaluation_jobs SET stage=:stage,state='reserved',
          updated_at=clock_timestamp() WHERE id=:job
    """, job=job["id"], stage=stage)
    return EvaluationClaim(job["id"], stage, reservation, policy.provider, policy.model)


def _select_inputs(
    facts: list[IndependentAttempt], fresh_keys: set[str],
) -> dict[str, int]:
    # Rank current additions first, then unresolved errors, then the most recent facts.
    # The ranking is frozen by the snapshot and identical for both stages.
    eligible = []
    seen = set()
    pending = set()
    for item in reversed(facts):
        for mark in item.attributions:
            target = (mark.topic_id, mark.target_id)
            if target not in seen and mark.result == "incorrect":
                pending.add(target)
            seen.add(target)
    for item in reversed(facts):
        if item.basis.result not in ("correct", "incorrect"):
            continue
        key = _key(item.basis.source, item.basis.attempt_id)
        needs_review = any((a.topic_id, a.target_id) in pending for a in item.attributions)
        priority = 0 if key in fresh_keys else 1 if needs_review else 2
        eligible.append((priority, item))
    selected = sorted(eligible, key=lambda pair: pair[0])[:12]
    selected.sort(key=lambda pair: (
        pair[1].basis.submitted_at, pair[1].attributions[0].submission_id,
        pair[1].basis.position, pair[1].basis.attempt_id,
    ))
    return {
        _key(item.basis.source, item.basis.attempt_id): number
        for number, (_, item) in enumerate(selected, start=1)
    }


async def _schedule(
    db: AsyncSession, event: RowMapping, policy: EvaluationPolicy | DailyEvaluationPolicy, designated: Designated | None,
    *, historical: bool = False,
) -> EvaluationClaim | UUID | None:
    scope = _scope(event)
    if not historical and (event["occurred_at"] < policy.approved_at or event["recorded_at"] < policy.approved_at):
        return None
    demo = demo_evaluation.get()
    if not historical and demo is not None and event["occurred_at"] < demo.binding()[0].activated_at:
        return None
    await authorization(db, event, policy)
    first, facts = await _facts(db, event, designated, before=None if historical else event["occurred_at"])
    if first is None:
        return None

    prior = await one(db, """
        SELECT coalesce(max(trigger_seq),0) AS seq,coalesce(bool_or(charged),false) AS charged
        FROM profile_evaluation_jobs WHERE owner_id=:owner_id AND course_id=:course_id
          AND course_version=:course_version
    """, **scope)
    assert prior is not None
    if historical and prior["seq"]:
        return None
    covered = (await query(db, """
        SELECT c.attempt_key FROM profile_evaluation_covered c
        JOIN profile_evaluation_jobs j ON j.id=c.job_id
        WHERE j.owner_id=:owner_id AND j.course_id=:course_id
          AND j.course_version=:course_version AND j.charged
    """, **scope)).scalars().all()
    keys = set(covered)
    entries = [_entry(item) for item in facts]
    fresh = [
        entry for entry in entries if _key(entry["source"], entry["attempt_id"]) not in keys
    ]
    if (
        len(fresh) < (5 if prior["charged"] else 1)
        or (not historical and not any(_event_owns(event, entry) for entry in fresh))
    ):
        return None

    fresh_keys = {_key(entry["source"], entry["attempt_id"]) for entry in fresh}
    selected = _select_inputs(facts, fresh_keys)
    if not selected:
        return None
    for entry in entries:
        entry["number"] = selected.get(_key(entry["source"], entry["attempt_id"]))

    job = await one(db, """
        INSERT INTO profile_evaluation_jobs (
            id,owner_id,course_id,course_version,consent_id,first_quiz_id,trigger_seq,
            source_event_seq,snapshot,snapshot_digest,state
        ) VALUES (
            :id,:owner_id,:course_id,:course_version,:consent,:quiz,:seq,:event,
            CAST(:snapshot AS jsonb),:digest,'queued'
        ) RETURNING *
    """, **scope, id=uuid4(), consent=event["consent_id"], quiz=first, seq=prior["seq"] + 1,
        event=event["seq"], snapshot=document_bytes(entries).decode(),
        digest=document_digest([str(first), entries]))
    assert job is not None
    await query(db, """
        INSERT INTO profile_evaluation_covered(job_id,attempt_key)
        SELECT :job,key FROM unnest(CAST(:keys AS text[])) AS key
    """, job=job["id"], keys=list(fresh_keys))
    return job["id"] if historical else await _reserve(db, job, policy, "draft")


async def queue_historical_initial(
    db: AsyncSession, owner: UUID, course: UUID, version: str, policy: EvaluationPolicy | DailyEvaluationPolicy,
    *, designated: Designated | None = None,
) -> UUID | None:
    """Explicit one-course initial evaluation; call only from the approved operator entry."""
    demo = demo_evaluation.get()
    if demo is None:
        raise SnapshotError("GENERATION_DISABLED")
    permit, _ = demo.binding()
    if not demo.historical(course, version):
        raise SnapshotError("GENERATION_DISABLED")
    scope = dict(owner_id=owner, course_id=course, course_version=version)
    await query(db, "SELECT pg_advisory_xact_lock(hashtextextended(:scope, 9703))",
                scope=document_digest([str(value) for value in scope.values()]))
    if await one(db, """
        SELECT 1 FROM profile_evaluation_jobs
        WHERE owner_id=:owner_id AND course_id=:course_id AND course_version=:course_version
    """, **scope):
        return None
    first, facts = await _facts(db, scope, designated)
    if first is None or not facts:
        return None
    await authorization(db, {**scope, "consent_id": permit.consent}, policy)
    await query(db, """
        INSERT INTO profile_evaluation_events (
            owner_id,course_id,course_version,consent_id,source,source_id,quiz_id,
            occurred_at,processed_at
        ) SELECT :owner_id,:course_id,:course_version,:consent,'basic_quiz',s.id,s.id,
                 s.submitted_at,clock_timestamp()
          FROM basic_quiz_submissions s WHERE s.id=:first AND s.owner_id=:owner_id
        ON CONFLICT DO NOTHING
    """, **scope, consent=permit.consent, first=first)
    event = await one(db, """
        SELECT * FROM profile_evaluation_events
        WHERE source='basic_quiz' AND source_id=:first AND owner_id=:owner_id
    """, first=first, owner_id=owner)
    if event is None:
        return None
    result = await _schedule(
        db, {**event, "consent_id": permit.consent}, policy, designated, historical=True,
    )
    assert result is None or isinstance(result, UUID)
    return result


async def reserve_next_evaluation(
    sessions: Sessions, policy: EvaluationPolicy | DailyEvaluationPolicy | None, *, designated: Designated | None = None,
) -> EvaluationClaim | None:
    owned, params = owner_filter("j")
    event_owned, event_params = owner_filter("e")
    if isinstance(policy, DailyEvaluationPolicy):
        owned += " AND j.owner_id=:daily_owner AND j.consent_id=:daily_consent"
        event_owned += " AND e.owner_id=:daily_owner AND e.consent_id=:daily_consent"
        scope_params = {"daily_owner": policy.account.owner, "daily_consent": policy.account.permission}
        params = {**params, **scope_params}
        event_params = {**event_params, **scope_params}
    else:
        owned += " AND NOT EXISTS (SELECT 1 FROM profile_evaluation_consents c WHERE c.id=j.consent_id AND c.account_dispatch)"
        event_owned += " AND NOT EXISTS (SELECT 1 FROM profile_evaluation_consents c WHERE c.id=e.consent_id AND c.account_dispatch)"
    async with sessions.begin() as db:
        resumed = await one(db, f"""
            SELECT * FROM profile_evaluation_jobs j WHERE ({owned}) AND state='queued' AND stage='draft'
            ORDER BY updated_at,id LIMIT 1 FOR UPDATE SKIP LOCKED
        """, **params)
        if resumed is not None:
            try:
                async with db.begin_nested():
                    await _admitted(db, resumed, policy, designated)
                    assert policy is not None
                    return await _reserve(db, resumed, policy, "draft")
            except CapacityBusy:
                return None
            except (SnapshotError, DispatchUnavailable):
                await _state(db, resumed["id"], "cancelled")
        event = await one(db, f"""
            SELECT e.* FROM profile_evaluation_events e
            WHERE ({event_owned}) AND e.processed_at IS NULL AND NOT EXISTS (
                SELECT 1 FROM profile_evaluation_jobs j
                WHERE (j.owner_id,j.course_id,j.course_version)
                    = (e.owner_id,e.course_id,e.course_version) AND j.state IN {ACTIVE}
            ) AND NOT EXISTS (
                SELECT 1 FROM profile_evaluation_events older
                WHERE older.processed_at IS NULL AND older.seq<e.seq
                  AND (NOT :daily OR older.consent_id=e.consent_id)
                  AND (older.owner_id,older.course_id,older.course_version)
                    = (e.owner_id,e.course_id,e.course_version)
            )
            ORDER BY e.seq LIMIT 1 FOR UPDATE OF e SKIP LOCKED
        """, daily=isinstance(policy, DailyEvaluationPolicy), **event_params)
        if event is None:
            return None
        scope = _scope(event)
        lock = await one(db, """
            SELECT pg_try_advisory_xact_lock(hashtextextended(:scope, 9703)) AS admitted
        """, scope=document_digest([str(value) for value in scope.values()]))
        if lock is None or not lock["admitted"]:
            return None
        if await one(db, f"""
            SELECT 1 FROM profile_evaluation_jobs WHERE owner_id=:owner_id
              AND course_id=:course_id AND course_version=:course_version AND state IN {ACTIVE}
        """, **scope):
            return None
        try:
            async with db.begin_nested():
                claim = await _schedule(db, event, policy, designated) if policy else None
        except CapacityBusy:
            return None
        except (SnapshotError, DispatchUnavailable):
            claim = None
        await _consume(db, event["seq"])
        return claim


async def reserve_evaluation_review(
    sessions: Sessions, job_id: UUID, policy: EvaluationPolicy | DailyEvaluationPolicy | None, *,
    designated: Designated | None = None,
) -> EvaluationClaim | None:
    """T098 calls this only after independently persisting a valid draft checkpoint."""
    async with sessions.begin() as db:
        job = await one(db, """
            SELECT * FROM profile_evaluation_jobs WHERE id=:job
              AND (state='awaiting_review' OR (state='queued' AND stage='review'))
            FOR UPDATE
        """, job=job_id)
        if job is None:
            return None
        try:
            async with db.begin_nested():
                await _admitted(db, job, policy, designated)
                assert policy is not None
                return await _reserve(db, job, policy, "review")
        except CapacityBusy:
            return None
        except (SnapshotError, DispatchUnavailable):
            await _state(db, job_id, "cancelled")
            return None


@dataclass(frozen=True, slots=True)
class EvaluationInput:
    number: int
    correct: bool
    primary_ability: Ability | None


async def enter_evaluation(
    sessions: Sessions, claim: EvaluationClaim, policy: EvaluationPolicy | DailyEvaluationPolicy | None, *,
    designated: Designated | None = None,
) -> tuple[EvaluationInput, ...] | None:
    """Recheck exact evidence and authorization before permitting one external call."""
    async with sessions.begin() as db:
        job = await _job_for_claim(db, claim)
        if job is None or job["state"] != "reserved" or not job["within_lease"]:
            return None
        try:
            if policy is None or (claim.provider, claim.model) != (policy.provider, policy.model):
                raise SnapshotError("UNAVAILABLE")
            await check_stage(db, claim.reservation)
            facts = await _admitted(db, job, policy, designated)
        except (SnapshotError, DispatchUnavailable):
            await settle_dispatch(db, claim.reservation.attempt, NO_SEND)
            await _deactivate(db, claim.reservation.attempt)
            await _state(db, claim.job_id, "cancelled")
            return None
        eligible = [
            (entry["number"], item)
            for entry, item in zip(job["snapshot"], facts, strict=True)
            if entry["number"] is not None
        ]
        if not eligible:
            await settle_dispatch(db, claim.reservation.attempt, NO_SEND)
            await _deactivate(db, claim.reservation.attempt)
            await _state(db, claim.job_id, "cancelled")
            return None
        await commit_dispatch_intent(db, claim.reservation)
        await _state(db, claim.job_id, "dispatching")
        return tuple(
            EvaluationInput(number, item.basis.result == "correct", item.primary_ability)
            for number, item in sorted(eligible)
        )


async def finish_evaluation(
    sessions: Sessions, claim: EvaluationClaim, receipt: TerminalReceipt,
    policy: EvaluationPolicy | DailyEvaluationPolicy | None, *, accepted: bool,
    save: Callable[[AsyncSession, RowMapping], Awaitable[None]] | None = None,
    designated: Designated | None = None,
) -> None:
    """Settle independently, then fence the caller's validated checkpoint atomically."""
    checkpoint_error = None
    async with sessions.begin() as db:
        job = await _job_for_claim(db, claim)
        await settle_dispatch(db, claim.reservation.attempt, receipt)
        if job is None or job["state"] not in ("dispatching", "unknown"):
            return
        if receipt.tokens is None and not receipt.http_refused:
            await _state(db, claim.job_id, "unknown", charged=receipt.calls == 1)
            return
        await _deactivate(db, claim.reservation.attempt)
        state = "failed" if receipt.calls or job["charged"] else "cancelled"
        if accepted and receipt.calls == 1 and not receipt.http_refused and save is not None:
            try:
                async with db.begin_nested():
                    await _admitted(db, job, policy, designated)
                    await save(db, job)
            except (SnapshotError, DispatchUnavailable):
                state = "cancelled"
            except Exception as error:
                checkpoint_error = error
            else:
                state = "awaiting_review" if claim.stage == "draft" else "completed"
        await _state(db, claim.job_id, state, charged=receipt.calls == 1)
    if checkpoint_error is not None:
        raise checkpoint_error


async def recover_evaluation(sessions: Sessions, *, account_only: bool = False) -> int:
    """Recover abandoned leases and reconcile finished ledger entries without resending."""
    owned, params = owner_filter("j")
    scope = "EXISTS" if account_only else "NOT EXISTS"
    owned += f""" AND {scope} (
        SELECT 1 FROM profile_evaluation_consents c WHERE c.id=j.consent_id AND c.account_dispatch
    )"""
    async with sessions.begin() as db:
        rows = await query(db, f"""
            SELECT j.id,j.state,d.attempt_id,s.dispatch_state,s.settled_at,s.calls
            FROM profile_evaluation_jobs j JOIN profile_evaluation_dispatches d ON d.job_id=j.id
                AND d.stage=j.stage AND d.active
            JOIN om_run_settlements s USING (attempt_id)
            WHERE ({owned}) AND j.state IN ('reserved','dispatching','unknown') AND (
                d.lease_until<=clock_timestamp() OR j.state='unknown'
            ) AND (j.state<>'unknown' OR s.settled_at IS NOT NULL)
            ORDER BY d.lease_until LIMIT 32 FOR UPDATE OF j SKIP LOCKED
        """, **params)
        recovered = rows.mappings().all()
        for row in recovered:
            attempt = row["attempt_id"]
            if row["dispatch_state"] == "reserved":
                await settle_dispatch(db, attempt, NO_SEND)
                await _deactivate(db, attempt)
                await _state(db, row["id"], "queued")
            elif row["settled_at"] is not None:
                await _deactivate(db, attempt)
                await _state(db, row["id"], "failed" if row["calls"] else "cancelled",
                             charged=row["calls"] == 1)
            else:
                await query(db, """
                    UPDATE om_run_settlements SET dispatch_state='unknown'
                    WHERE attempt_id=:attempt AND dispatch_state='dispatching'
                """, attempt=attempt)
                await _state(db, row["id"], "unknown", charged=row["dispatch_state"] == "returned")
        return len(recovered)


async def prune_evaluation(
    sessions: Sessions, policy: EvaluationPolicy | DailyEvaluationPolicy | None, *,
    designated: Designated | None = None,
) -> None:
    """Purge expired signals and withdraw payloads without erasing pending liability."""
    owned, params = owner_filter("j")
    events, event_params = owner_filter("e")
    async with sessions.begin() as db:
        rows = await query(db, f"""
            SELECT j.*,d.attempt_id,s.dispatch_state
            FROM profile_evaluation_jobs j LEFT JOIN profile_evaluation_dispatches d
                ON d.job_id=j.id AND d.stage=j.stage AND d.active
            LEFT JOIN om_run_settlements s USING (attempt_id)
            WHERE ({owned}) AND (j.state IN {ACTIVE} OR j.state='completed') AND j.snapshot IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM profile_evaluation_consents c WHERE c.id=j.consent_id AND c.account_dispatch)
            ORDER BY j.checked_at NULLS FIRST,j.id LIMIT 16 FOR UPDATE OF j SKIP LOCKED
        """, **params)
        for job in rows.mappings().all():
            await query(db, """
                UPDATE profile_evaluation_jobs SET checked_at=clock_timestamp() WHERE id=:id
            """, id=job["id"])
            if job["state"] == "completed":
                # Publication retention is independent of dispatch expiry or a
                # temporary source failure. The read path re-verifies every source.
                await query(db, """
                    UPDATE profile_evaluation_jobs j SET snapshot=NULL,body=NULL
                    FROM profile_evaluation_consents c
                    WHERE j.id=:id AND c.id=j.consent_id AND c.owner_id=j.owner_id
                      AND c.revoked_at IS NOT NULL
                """, id=job["id"])
                continue
            try:
                await _admitted(db, job, policy, designated)
            except (SnapshotError, DispatchUnavailable):
                attempt = job["attempt_id"]
                if job["state"] in ("dispatching", "unknown"):
                    await query(db, """
                        UPDATE profile_evaluation_jobs SET snapshot=NULL,body=NULL WHERE id=:id
                    """, id=job["id"])
                    continue
                if attempt is not None and job["dispatch_state"] == "reserved":
                    await settle_dispatch(db, attempt, NO_SEND)
                    await _deactivate(db, attempt)
                await _state(db, job["id"], "cancelled")

        detached = await query(db, """
            SELECT d.attempt_id,s.dispatch_state
            FROM profile_evaluation_dispatches d JOIN om_run_settlements s USING (attempt_id)
            WHERE d.job_id IS NULL AND d.active AND d.lease_until<=clock_timestamp()
            ORDER BY d.lease_until LIMIT 16 FOR UPDATE OF d SKIP LOCKED
        """)
        for row in detached.mappings().all():
            attempt = row["attempt_id"]
            if row["dispatch_state"] == "reserved":
                await settle_dispatch(db, attempt, NO_SEND)
            elif row["dispatch_state"] == "dispatching":
                await query(db, """
                    UPDATE om_run_settlements SET dispatch_state='unknown'
                    WHERE attempt_id=:attempt AND dispatch_state='dispatching'
                """, attempt=attempt)
            await _deactivate(db, attempt)

        await query(db, f"""
            DELETE FROM profile_evaluation_events WHERE seq IN (
                SELECT e.seq FROM profile_evaluation_events e
                JOIN profile_evaluation_consents c ON c.id=e.consent_id
                WHERE ({events}) AND NOT c.account_dispatch AND (e.processed_at < clock_timestamp()-interval '24 hours'
                   OR c.revoked_at IS NOT NULL OR c.expires_at<=clock_timestamp())
                ORDER BY e.seq LIMIT 200 FOR UPDATE OF e SKIP LOCKED
            )
        """, **event_params)
