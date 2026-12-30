"""Persistent reservation, dispatch and recovery for reviewed follow-up content."""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Literal, Protocol, TypeVar, cast
from uuid import UUID, uuid4, uuid5

from sqlalchemy import RowMapping
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.basic_quiz_repair import MAX_QUESTION_ATTEMPTS
from app.core.config import ConfigurationError
from app.services.course_mastery_review import comparison_inventory
from app.services.course_runtime import owner_dispatch_pool
from app.services.account_course_output import account_send
from app.services.account_dispatch_scope import AccountDispatchBinding
from app.services.account_practice_output import enabled, job_filter, practice_binding, practice_output
from app.services.course_step_settlement import (
    CapacityBusy,
    DispatchUnavailable,
    GrantUnavailable,
    Reservation,
    TerminalReceipt,
    commit_dispatch_intent,
    lock_capacity,
    reserve_dispatch,
    settle_dispatch,
)
from app.services.course_step_store import StepConflict, document_bytes, document_digest, one, query
from app.services.demo_practice_policy import demo_practice, practice_job_filter
from app.services.free_course_snapshots import SnapshotError
from app.services.generation_dispatch import account_output
from app.services.course_mastery_review import Ability
from app.services.profile_abilities import save_ability
from app.services.mastery_annotations import AnnotationKey, save_annotations
from app.services.practice_output import compact_retry, configured_practice, practice_budget
from app.services.provider_gateway import (
    OutputFailureReason,
    ProviderError,
    ProviderGateway,
    RejectionEvidence,
    StructuredRequest,
    StructuredResult,
    TokenUsage,
)
from app.services.quiz_followup_common import OriginalSource, SourceBinding, load_original_source
from app.services.quiz_followup_jobs import (
    Authorization,
    Kind,
    Step,
    authorization,
    check_budget,
    check_job_authorization,
    initial_step,
    stage_grant,
    stage_grant_id,
)

logger = logging.getLogger(__name__)
Sessions = async_sessionmaker[AsyncSession]
LEASE_SECONDS = 40
_R = TypeVar("_R")


class Rejected(ValueError):
    """A checked local validation or review failure. Raw model data stays private."""

    def __init__(self, *, retryable: bool, regenerate: bool = False, code: str | None = None):
        super().__init__("Follow-up content rejected.")
        self.retryable = retryable
        self.regenerate = regenerate
        self.code = code


@dataclass(frozen=True, slots=True)
class Publication:
    content: dict[str, Any]
    scoring_key: dict[str, Any] | None = None
    annotations: list[dict[str, Any]] = field(default_factory=list)
    primary_ability: Ability | None = None


class Handler(Protocol):
    """Feature-specific preparation and admission. Only the worker dispatches."""

    def request(
        self, source: OriginalSource, step: Step, checkpoint: dict[str, Any] | None
    ) -> StructuredRequest: ...

    def candidate(self, source: OriginalSource, value: Mapping[str, object]) -> dict[str, Any]: ...

    def publication(
        self, source: OriginalSource, checkpoint: dict[str, Any], value: Mapping[str, object]
    ) -> Publication: ...


@dataclass(frozen=True, slots=True)
class Claim:
    job: UUID
    generation: int
    kind: Kind
    step: Step
    revision: int
    source: OriginalSource
    checkpoint: dict[str, Any] | None
    reservation: Reservation
    request: StructuredRequest
    account: AccountDispatchBinding | None = None

    def key(self) -> dict[str, Any]:
        return dict(
            id=self.job,
            generation=self.generation,
            step=self.step,
            revision=self.revision,
            attempt=self.reservation.attempt,
        )


async def _transaction(sessions: Sessions, action: Callable[[AsyncSession], Awaitable[_R]]) -> _R:
    """Repeat database-only work after confirmed serialization or deadlock rollback."""
    for count in range(3):
        try:
            async with sessions.begin() as db:
                return await action(db)
        except DBAPIError as exc:
            if count == 2 or getattr(exc.orig, "sqlstate", None) not in {"40001", "40P01"}:
                raise
    raise AssertionError("Database retry bound exhausted")


async def _reload(db: AsyncSession, ref: RowMapping) -> OriginalSource:
    return await load_original_source(
        db,
        owner_id=ref["owner_id"],
        submission_id=ref["submission_id"],
        question_id=ref["question_id"],
        course_id=ref["course_id"],
        lock=True,
        binding=SourceBinding(
            course_id=str(ref["course_id"]),
            paper_id=str(ref["paper_id"]),
            course_version=ref["course_version"],
            version=ref["version"],
        ),
    )


async def _pools(
    db: AsyncSession, source: OriginalSource, policy: Authorization
) -> tuple[UUID, UUID, UUID, UUID]:
    owner = await owner_dispatch_pool(db, source.owner_id)
    course = policy.course_pool
    if course is None:
        course = uuid5(source.course_id, "edumind.quiz-followup.course-pool.v1")
        await query(
            db,
            """
            INSERT INTO om_run_pools(id,scope,capacity) VALUES (:id,'course',2)
            ON CONFLICT DO NOTHING
        """,
            id=course,
        )
    return policy.deployment_pool, policy.provider_pool, owner, course


async def _reserve(
    db: AsyncSession, job: RowMapping, handler: Handler,
    factory: Callable[[], ProviderGateway] | None = None,
) -> Claim:
    kind, step = cast(Kind, job["kind"]), cast(Step, job["step"])
    source = await _reload(db, job)
    policy = await authorization(db, source, kind, step, lock=True)
    await check_job_authorization(db, job["id"], kind, lock=True)
    checkpoint = job["candidate"]
    if checkpoint is not None and (
        not isinstance(checkpoint, dict) or document_digest(checkpoint) != job["checkpoint_digest"]
    ):
        raise SnapshotError("UNAVAILABLE")
    if (step == "review" and checkpoint is None) or (step == "explain" and checkpoint is not None):
        raise SnapshotError("UNAVAILABLE")
    if step == "variant" and checkpoint is not None and (
        checkpoint.get("attempt") != job["repair_revision"]
    ):
        raise SnapshotError("UNAVAILABLE")
    if kind == "variant" and step == "review" and checkpoint and checkpoint.get("mastery"):
        source = replace(source, mastery_comparison=await comparison_inventory(
            db, source.owner_id, source.course_id, source.course_version, [checkpoint],
        ))
    request = handler.request(source, step, checkpoint)
    if request.prompt.images or request.prompt.image_consent is not None:
        raise SnapshotError("NOT_READY")
    if job["generation"] > 1 and await one(db, """
        SELECT 1 FROM followup_dispatches
        WHERE job_id=:job AND generation=:generation AND step=:step
          AND reason_code='OUTPUT_TOKEN_LIMIT'
    """, job=job["id"], generation=job["generation"] - 1, step=step):
        request = compact_retry(request)
    pools = await _pools(db, source, policy)
    grant_id = stage_grant_id(job["id"], kind, step)
    if demo_practice.get() is None:
        await query(
            db,
            """
            INSERT INTO om_run_grants(id,expires_at,authorization_kind)
            VALUES (:id,'infinity','product') ON CONFLICT DO NOTHING
        """,
            id=grant_id,
        )
    grant = await stage_grant(db, grant_id, lock=True)
    attempt = uuid4()
    account = None
    if enabled() and demo_practice.get() is None:
        account = await practice_binding(db, source.owner_id, kind, job["id"])
        factory = await practice_output(db, account)
    request, size, tokens = practice_budget(
        factory, request, grant, policy.limits, attempt, step, LEASE_SECONDS,
    )
    reservation = Reservation(attempt, grant_id, pools, size, tokens)
    await reserve_dispatch(db, reservation)
    claim = Claim(
        job["id"], job["generation"], kind, step, job["repair_revision"],
        source, checkpoint, reservation, request, account,
    )
    await query(
        db,
        """
        INSERT INTO followup_dispatches
          (job_id,generation,step,repair_revision,attempt_id,lease_until)
        VALUES (:id,:generation,:step,:revision,:attempt,
          clock_timestamp()+(:seconds * interval '1 second'))
    """,
        **claim.key(),
        seconds=LEASE_SECONDS,
    )
    return claim


async def _live_claim(db: AsyncSession, claim: Claim) -> RowMapping | None:
    return await one(
        db,
        """
        SELECT j.*,s.course_id,s.course_version,s.paper_id
        FROM followup_jobs j
        JOIN followup_sources s USING (owner_id,submission_id,question_id,version)
        JOIN followup_dispatches d
              ON d.job_id=j.id AND d.generation=j.generation AND d.step=j.step
              AND d.repair_revision=j.repair_revision
        WHERE j.id=:id AND d.generation=:generation AND d.step=:step
          AND d.repair_revision=:revision AND d.attempt_id=:attempt
          AND j.state='running' AND d.lease_until>clock_timestamp()
        FOR UPDATE OF j
        """,
        **claim.key(),
    )


async def _lease_current(db: AsyncSession, claim: Claim) -> bool:
    return (
        await one(
            db,
            """
        SELECT 1 FROM followup_dispatches WHERE job_id=:id AND generation=:generation
          AND step=:step AND repair_revision=:revision
          AND attempt_id=:attempt AND lease_until>clock_timestamp()
        """,
            **claim.key(),
        )
        is not None
    )


async def _mark(
    db: AsyncSession,
    job: UUID,
    generation: int,
    step: Step,
    *,
    state: Literal["failed", "unknown"],
    code: str,
    retryable: bool = False,
    reset_to: Step | None = None,
) -> None:
    await query(
        db,
        """
        UPDATE followup_dispatches SET reason_code=:code
        WHERE job_id=:id AND generation=:generation AND step=:step
          AND repair_revision=(SELECT repair_revision FROM followup_jobs WHERE id=:id)
    """,
        id=job,
        generation=generation,
        step=step,
        code=code,
    )
    await query(
        db,
        """
        UPDATE followup_jobs SET state=:state,retryable=:retryable,
          step=coalesce(:initial,step),
          candidate=CASE WHEN :initial IS NOT NULL THEN NULL ELSE candidate END,
          checkpoint_digest=CASE WHEN :initial IS NOT NULL THEN NULL ELSE checkpoint_digest END,
          updated_at=clock_timestamp()
        WHERE id=:id AND generation=:generation AND step=:step
    """,
        id=job,
        generation=generation,
        step=step,
        state=state,
        retryable=retryable,
        initial=reset_to,
    )


_UNSENT = TerminalReceipt("cancelled_reservation", 0, 0, 0)
_NOT_ACCEPTED = TerminalReceipt("provider_not_accepted", 0, 0, 0)


async def _enter(db: AsyncSession, claim: Claim) -> bool:
    row = await _live_claim(db, claim)
    if row is None:
        return False
    try:
        source = await _reload(db, row)
        policy = await authorization(db, source, claim.kind, claim.step, lock=True)
        await check_job_authorization(db, claim.job, claim.kind, lock=True)
        if claim.account is not None:
            await practice_binding(db, source.owner_id, claim.kind, claim.job)
        grant, pools = await lock_capacity(db, claim.reservation.grant, claim.reservation.pools)
        if claim.reservation.pools[:2] != (policy.deployment_pool, policy.provider_pool) or (
            policy.course_pool and claim.reservation.pools[-1] != policy.course_pool
        ):
            raise SnapshotError("GENERATION_DISABLED")
        if any(pool["paused"] for pool in pools):
            raise SnapshotError("GENERATION_DISABLED")
        # The call is already included in reserved counters.
        check_budget(policy.limits, grant, calls=0)
        if not await _lease_current(db, claim):
            return False
    except (SnapshotError, DispatchUnavailable):
        await settle_dispatch(db, claim.reservation.attempt, _UNSENT)
        await _mark(
            db,
            claim.job,
            claim.generation,
            claim.step,
            state="failed",
            code="FOLLOWUP_AUTHORIZATION",
            retryable=True,
        )
        return False
    await commit_dispatch_intent(db, claim.reservation)
    return True


async def _unknown(db: AsyncSession, attempt: UUID) -> None:
    await query(
        db,
        """
        UPDATE om_run_settlements SET dispatch_state='unknown'
        WHERE attempt_id=:attempt AND dispatch_state='dispatching'
    """,
        attempt=attempt,
    )


async def recover(sessions: Sessions) -> None:
    """Recover only from durable lease and settlement evidence, never resend a live intent."""
    selection, params = practice_job_filter()
    selection = job_filter(selection)
    async with sessions.begin() as db:
        rows = (
            (
                await query(
                    db,
                    f"""
            SELECT j.*,s.course_id,s.course_version,s.paper_id,d.attempt_id,
                   r.dispatch_state,r.settled_at,r.calls
            FROM followup_jobs j
            JOIN followup_sources s USING(owner_id,submission_id,question_id,version)
            JOIN followup_dispatches d
              ON d.job_id=j.id AND d.generation=j.generation AND d.step=j.step
              AND d.repair_revision=j.repair_revision
            JOIN om_run_settlements r USING (attempt_id)
            WHERE ({selection}) AND (
                (j.state='running' AND d.lease_until<=clock_timestamp())
                OR (j.state='unknown' AND r.settled_at IS NOT NULL)
            )
            ORDER BY d.lease_until LIMIT 16 FOR UPDATE OF j SKIP LOCKED
        """,
                    **params,
                )
            )
            .mappings()
            .all()
        )
        for row in rows:
            state = row["dispatch_state"]
            if state == "reserved":
                await settle_dispatch(db, row["attempt_id"], _UNSENT)
            known = state == "reserved" or row["settled_at"] is not None
            if not known:
                await _unknown(db, row["attempt_id"])
            charged_variant = known and row["step"] == "variant" and row["calls"] == 1
            if charged_variant:
                try:
                    source = await _reload(db, row)
                    await authorization(db, source, "variant", "variant", lock=True)
                    await check_job_authorization(db, row["id"], "variant", lock=True)
                except (SnapshotError, GrantUnavailable):
                    await _mark(
                        db, row["id"], row["generation"], row["step"],
                        state="failed", code="FOLLOWUP_AUTHORIZATION",
                    )
                    continue
            await _mark(
                db,
                row["id"],
                row["generation"],
                row["step"],
                state="failed" if known else "unknown",
                code="INTERRUPTED" if known else "UNKNOWN_DISPATCH",
                retryable=known,
            )
            if charged_variant:
                # Keep the job stopped until an explicit, authorized continuation.
                await _save_variant_repair(db, row["id"], row["repair_revision"], "INTERRUPTED")


def _tokens(usage: TokenUsage | None) -> int | None:
    if usage is None or usage.input_tokens is None or usage.output_tokens is None:
        return None
    return usage.input_tokens + usage.output_tokens


async def _repair_variant(
    db: AsyncSession,
    claim: Claim,
    reason: str,
    previous_kind: object = None,
) -> None:
    # Keep the actual review and generation receipts. Advance only the private revision.
    exhausted = claim.revision == MAX_QUESTION_ATTEMPTS
    if exhausted:
        await _mark(
            db, claim.job, claim.generation, claim.step,
            state="failed", code=reason, reset_to="variant", retryable=True,
        )
    else:
        await query(
            db,
            "UPDATE followup_dispatches SET reason_code=:reason WHERE attempt_id=:attempt",
            attempt=claim.reservation.attempt,
            reason=reason,
        )
    await _save_variant_repair(db, claim.job, claim.revision, reason, previous_kind)


async def _save_variant_repair(
    db: AsyncSession, job: UUID, revision: int, reason: str, previous_kind: object = None
) -> None:
    exhausted = revision == MAX_QUESTION_ATTEMPTS
    checkpoint: dict[str, object] = {
        "attempt": 1 if exhausted else revision + 1, "reason": reason,
    }
    if isinstance(previous_kind, str) and previous_kind in {"single", "multiple", "judge", "fill"}:
        checkpoint["previous_kind"] = previous_kind
    await query(
        db,
        """
        UPDATE followup_jobs SET step='variant',repair_revision=:revision,
          candidate=CAST(:candidate AS jsonb),checkpoint_digest=:digest,
          updated_at=clock_timestamp() WHERE id=:id
        """,
        id=job,
        revision=revision if exhausted else revision + 1,
        candidate=document_bytes(checkpoint).decode(),
        digest=document_digest(checkpoint),
    )


async def _finalize(
    db: AsyncSession,
    claim: Claim,
    handler: Handler,
    result: StructuredResult | None,
    *,
    code: str,
    retryable: bool,
    receipt: TerminalReceipt,
) -> None:
    row = await _live_claim(db, claim)
    if row is None:
        # Accounting persists after lease, source, or job loss.
        await settle_dispatch(db, claim.reservation.attempt, receipt)
        return
    try:
        source = await _reload(db, row)
        policy = await authorization(db, source, claim.kind, claim.step, lock=True)
        await check_job_authorization(db, claim.job, claim.kind, lock=True)
        if claim.account is not None:
            await practice_binding(db, source.owner_id, claim.kind, claim.job)
    except (SnapshotError, GrantUnavailable):
        await settle_dispatch(db, claim.reservation.attempt, receipt)
        await _mark(
            db,
            claim.job,
            claim.generation,
            claim.step,
            state="failed",
            code="FOLLOWUP_AUTHORIZATION",
            retryable=claim.step != "variant" or receipt.calls == 0,
        )
        return
    await settle_dispatch(db, claim.reservation.attempt, receipt)
    try:
        grant = await stage_grant(db, claim.reservation.grant, lock=True)
        if grant is None:
            raise GrantUnavailable("FOLLOWUP_AUTHORIZATION")
        check_budget(policy.limits, grant, calls=0)
    except GrantUnavailable as exc:
        await _mark(
            db, claim.job, claim.generation, claim.step, state="failed",
            code=exc.code, retryable=False,
        )
        return
    try:
        if code == "USAGE_EXCEEDS_RESERVATION":
            await _mark(db, claim.job, claim.generation, claim.step, state="failed",
                        code=code, retryable=False)
        elif (
            result is None and claim.step == "variant"
            and receipt.calls and not receipt.http_refused
        ):
            if await _lease_current(db, claim):
                await _repair_variant(db, claim, code)
        elif result is None:
            await _mark(
                db,
                claim.job,
                claim.generation,
                claim.step,
                state="failed",
                code=code,
                retryable=retryable,
            )
        elif claim.step != "review":
            candidate = handler.candidate(source, result.value)
            if not await _lease_current(db, claim):
                return
            await query(
                db,
                """
                UPDATE followup_jobs SET step='review',candidate=CAST(:candidate AS jsonb),
                  checkpoint_digest=:digest,updated_at=clock_timestamp() WHERE id=:id
            """,
                id=claim.job,
                candidate=document_bytes(candidate).decode(),
                digest=document_digest(candidate),
            )
        else:
            assert claim.checkpoint is not None
            if row["checkpoint_digest"] != document_digest(claim.checkpoint):
                raise Rejected(retryable=False)

            inventory = claim.source.mastery_comparison
            if inventory is not None and inventory == await comparison_inventory(
                db, source.owner_id, source.course_id, source.course_version, [claim.checkpoint],
            ):
                source = replace(source, mastery_comparison=inventory)
            publication = handler.publication(source, claim.checkpoint, result.value)
            if await _lease_current(db, claim):
                await _publish(db, claim, publication)
    except Rejected as exc:
        if claim.kind == "variant" and (claim.step == "variant" or exc.regenerate):
            if await _lease_current(db, claim):
                rejected_candidate = claim.checkpoint if claim.step == "review" else (
                    result.value if result is not None else None
                )
                await _repair_variant(
                    db, claim, exc.code or (
                        "REVIEW_REJECTED" if claim.step == "review" else "INVALID_RESULT"
                    ),
                    rejected_candidate.get("kind") if rejected_candidate is not None else None,
                )
            return
        await _mark(
            db,
            claim.job,
            claim.generation,
            claim.step,
            state="failed",
            code=exc.code or ("REVIEW_REJECTED" if claim.step == "review" else "INVALID_RESULT"),
            retryable=exc.retryable,
            reset_to=initial_step(claim.kind) if exc.regenerate else None,
        )


async def _publish(db: AsyncSession, claim: Claim, publication: Publication) -> None:
    public = publication.content
    is_variant = claim.kind == "variant"
    if is_variant != (publication.scoring_key is not None):
        raise Rejected(retryable=False)
    if is_variant:
        if (
            set(public) - {"question_id", "version", "kind", "prompt", "options"}
            or public.get("kind") not in {"single", "multiple", "judge", "fill"}
            or not isinstance(public.get("question_id"), str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", public["question_id"])
            or public["question_id"] == claim.source.question_id
            or type(public.get("version")) is not int
            or public["version"] <= 0
            or not isinstance(public.get("prompt"), str)
            or not public["prompt"].strip()
        ):
            raise Rejected(retryable=False)
        options = public.get("options", [])
        if not isinstance(options, list) or (
            (public["kind"] == "fill" and "options" in public)
            or (public["kind"] != "fill" and not 2 <= len(options) <= 32)
            or (public["kind"] == "judge" and len(options) != 2)
            or any(not isinstance(o, dict) or set(o) != {"id", "label"} for o in options)
        ):
            raise Rejected(retryable=False)
    elif (
        set(public) != {"text"}
        or not isinstance(public["text"], str)
        or not public["text"].strip()
        or len(public["text"]) > 4000
    ):
        raise Rejected(retryable=False)
    await query(
        db,
        """
        UPDATE followup_jobs SET state='ready',public_content=CAST(:public AS jsonb),
          published_generation=:generation,published_question_id=:question,
          published_question_version=:version,scoring_key=CAST(:scoring AS jsonb),
          candidate=NULL,updated_at=clock_timestamp() WHERE id=:id
    """,
        id=claim.job,
        generation=claim.generation,
        public=document_bytes(public).decode(),
        question=public["question_id"] if is_variant else None,
        version=public["version"] if is_variant else None,
        scoring=document_bytes(publication.scoring_key).decode() if is_variant else None,
    )
    if publication.annotations or publication.primary_ability:
        assert publication.scoring_key is not None
        source = claim.source
        binding = AnnotationKey(source.owner_id, source.course_id, source.course_version,
                                "variant", claim.job, public["question_id"], public["version"])
        await save_annotations(db, binding, publication.scoring_key, publication.annotations)
        await save_ability(db, binding, public, publication.scoring_key, publication.primary_ability)


async def _run(
    sessions: Sessions,
    claim: Claim,
    handler: Handler,
    gateway_factory: Callable[[], ProviderGateway],
) -> None:
    if not await _transaction(sessions, lambda db: _enter(db, claim)):
        return
    result, retryable, code = None, False, "UNAVAILABLE"
    receipt: TerminalReceipt | None
    plan = claim.request.prompt.output_plan
    gateway = None
    try:
        if claim.account is None:
            gateway = gateway_factory()
        async with asyncio.timeout(LEASE_SECONDS):
            if claim.account is None:
                result = await gateway.generate_structured(claim.request, retry_safe=False)
            else:
                result = await account_send(sessions, claim.account, claim.source.course_id, claim.request)
        if plan:
            outcome = account_output(plan, claim.reservation, result)
            receipt = outcome.receipt
            if not outcome.publishable:
                result, code = None, outcome.reason
        else:
            receipt = TerminalReceipt(
                "provider_terminal", 1, claim.reservation.input_bytes, _tokens(result.usage)
            )
    except ProviderError as exc:
        code = exc.code.value
        if plan and (gateway is not None or claim.account is not None):
            outcome = account_output(plan, claim.reservation, exc)
            receipt, code = outcome.receipt, outcome.reason
            retryable = (
                receipt is not None and not receipt.http_refused and outcome.state == "returned"
            ) or exc.rejection in {RejectionEvidence.RATE_LIMIT, RejectionEvidence.TRANSIENT}
        elif (
            gateway is None
            or exc.output_failure_reason == OutputFailureReason.REQUEST_SCHEMA_INVALID
        ):
            receipt = _NOT_ACCEPTED
        elif exc.rejection is not None:
            receipt = _NOT_ACCEPTED
            retryable = exc.rejection in {RejectionEvidence.RATE_LIMIT, RejectionEvidence.TRANSIENT}
        elif exc.output_failure_reason is not None:
            receipt = TerminalReceipt(
                "provider_terminal", 1, claim.reservation.input_bytes, _tokens(exc.usage)
            )
            retryable = True
        else:
            receipt = None
    except ConfigurationError:
        receipt = _NOT_ACCEPTED
    except asyncio.CancelledError:
        # The durable intent remains held and the lease reader will classify it on restart.
        raise
    except Exception as exc:
        logger.warning("Follow-up outcome unknown (%s)", type(exc).__name__)
        receipt = None
    if receipt is None or (plan and receipt.tokens is None and not receipt.http_refused):
        async with sessions.begin() as db:
            row = await _live_claim(db, claim)
            if receipt is not None:
                await settle_dispatch(db, claim.reservation.attempt, receipt)
            if row is not None:
                await _unknown(db, claim.reservation.attempt)
                await _mark(
                    db,
                    claim.job,
                    claim.generation,
                    claim.step,
                    state="unknown",
                    code="UNKNOWN_DISPATCH",
                )
        return
    # Retry only this database transaction after a confirmed rollback, using the same receipt.
    await _transaction(
        sessions,
        lambda db: _finalize(
            db, claim, handler, result, code=code, retryable=retryable, receipt=receipt,
        ),
    )


async def dispatch_next(
    sessions: Sessions,
    *,
    handlers: Mapping[Kind, Handler],
    gateway_factory: Callable[[], ProviderGateway],
) -> bool:
    """One attempt per tick, following only requests committed by a student command."""
    await recover(sessions)
    selection, params = practice_job_filter()
    selection = job_filter(selection)
    async with sessions.begin() as db:
        job = await one(
            db,
            f"""
            SELECT j.*,s.course_id,s.course_version,s.paper_id
            FROM followup_jobs j
            JOIN followup_sources s USING(owner_id,submission_id,question_id,version)
            WHERE ({selection}) AND j.state='running' AND j.kind=ANY(CAST(:kinds AS text[]))
              AND NOT EXISTS (
                SELECT 1 FROM followup_dispatches d
                WHERE d.job_id=j.id AND d.generation=j.generation AND d.step=j.step
                  AND d.repair_revision=j.repair_revision
              )
            ORDER BY j.updated_at,j.id LIMIT 1 FOR UPDATE OF j SKIP LOCKED
            """,
            kinds=list(handlers),
            **params,
        )
        if job is None:
            return False
        handler = handlers[job["kind"]]
        try:
            async with db.begin_nested():
                claim = await _reserve(db, job, handler, gateway_factory)
        except CapacityBusy:
            await query(
                db,
                "UPDATE followup_jobs SET updated_at=clock_timestamp() WHERE id=:id",
                id=job["id"],
            )
            return False
        except (SnapshotError, DispatchUnavailable, Rejected) as exc:
            code = (
                "FOLLOWUP_LIMIT"
                if isinstance(exc, GrantUnavailable) and (exc.code == "FOLLOWUP_LIMIT")
                else "FOLLOWUP_AUTHORIZATION"
            )
            diagnostic = exc.code if isinstance(exc, GrantUnavailable) else code
            logger.info("Follow-up reservation rejected (%s)", diagnostic)
            await _mark(
                db,
                job["id"],
                job["generation"],
                job["step"],
                state="failed",
                code=code,
                retryable=code != "FOLLOWUP_LIMIT" and not isinstance(exc, Rejected),
            )
            return False
    await _run(sessions, claim, handler, gateway_factory)
    return True


async def worker(
    sessions: Sessions,
    *,
    handlers: Mapping[Kind, Handler],
    gateway_factory: Callable[[], ProviderGateway],
) -> None:
    """Integration attaches feature handlers and lifespan, with no import-time dispatch."""
    while True:
        try:
            if await dispatch_next(
                sessions, handlers=handlers, gateway_factory=configured_practice(gateway_factory)
            ):
                continue
        except (SQLAlchemyError, StepConflict):
            logger.warning("Follow-up dispatch paused after a database or settlement failure")
        await asyncio.sleep(1)
