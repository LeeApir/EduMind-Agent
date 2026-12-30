"""Consume complete-classroom notices using the shared OM reservation ledger."""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any, Literal
from uuid import UUID, uuid4

from sqlalchemy import RowMapping
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.basic_quiz_item_review import (
    QUIZ_ITEM_REVIEW_POLICY,
    AuditedQuizCandidate,
    ItemReviewPlan,
)
from app.agents.basic_quiz_repair import REPAIR_EXHAUSTED, PendingQuizReview, RepairPlan
from app.agents.review_schema import ReviewSchemaError
from app.core import provider_factory
from app.core.config import ConfigurationError
from app.core.product_mode import course_generation_enabled
from app.services.basic_quiz_generation import question_request, quiz_references
from app.services.basic_quiz_preparation import (
    authorized_stage,
    preparation,
    queue_published,
    quiz_grant,
)
from app.services.basic_quiz_schema import (
    QuizBuildError,
    QuizStage,
    ValidQuestion,
    parse_question_batch,
)
from app.services.basic_quiz_store import (
    QuizCandidate,
    QuizContext,
    _publish_reviewed,
    lock_quiz_context,
    read_candidate,
    read_quiz_context,
    save_candidate,
)
from app.services.course_mastery_review import comparison_inventory
from app.services.course_runtime import active_control, owner_dispatch_pool
from app.services.account_course_output import (
    account_send, bound_output, enabled as daily_dispatch_enabled, published_course_binding, wire_gateway,
)
from app.core.credential_crypto import CredentialFailure
from app.services.account_dispatch_scope import AccountDispatchBinding, recheck_binding
from app.services.course_output import INPUT_PROFILE, _count
from app.services.course_step_settlement import (
    CapacityBusy,
    DispatchUnavailable,
    GrantUnavailable,
    Reservation,
    TerminalReceipt,
    check_grant,
    commit_dispatch_intent,
    reserve_dispatch,
    settle_dispatch,
)
from app.services.course_step_store import document_bytes, one, query
from app.services.course_topics import (
    TopicSource,
    _ground_topics,
    read_topic_work,
    save_topics,
    topic_request,
)
from app.services.demo_quiz_scope import DemoQuizScope
from app.services.free_course_snapshots import SnapshotError
from app.services.generation_dispatch import account_output
from app.services.practice_output import configured_practice, prepare_output
from app.services.provider_gateway import (
    P0_DEFAULT_MAX_OUTPUT_TOKENS,
    OutputFailureReason,
    ProviderError,
    ProviderGateway,
    RejectionEvidence,
    StructuredRequest,
    TokenUsage,
)

logger = logging.getLogger(__name__)
Sessions = async_sessionmaker[AsyncSession]
ATTEMPT_SECONDS = 40
POLL_SECONDS = 1
TERMINAL_OUTPUT_FAILURES = set(OutputFailureReason) - {OutputFailureReason.REQUEST_SCHEMA_INVALID}
QUIZ_BUDGET_LIMITS = {"TRIAL_CALL_LIMIT", "TRIAL_INPUT_LIMIT", "TRIAL_TOKEN_LIMIT"}


@dataclass(frozen=True, slots=True)
class Work:
    owner: UUID
    course: UUID
    version: str
    generation: int
    stage: QuizStage
    reservation: Reservation
    request: StructuredRequest
    source: TopicSource | None = None
    context: QuizContext | None = None
    candidate: QuizCandidate | None = None
    prior_limits: int = 0
    account_binding: AccountDispatchBinding | None = None

    def key(self) -> dict[str, Any]:
        return {"course": self.course, "version": self.version, "attempt": self.reservation.attempt}


async def _pools(db: AsyncSession, row: RowMapping) -> tuple[UUID, UUID, UUID, UUID]:
    control = await active_control(db)
    if control is None:
        raise GrantUnavailable("TRIAL_AUTHORIZATION_UNAVAILABLE")
    owner = await owner_dispatch_pool(db, row["owner_id"])
    runtime = await one(
        db,
        """
        SELECT r.course_pool FROM om_runtime_jobs r JOIN om_course_jobs j ON j.id=r.job_id
        WHERE r.owner_id=:owner AND j.published_course_id=:course
    """,
        owner=row["owner_id"],
        course=row["course_id"],
    )
    course = runtime["course_pool"] if runtime is not None else row["course_pool"]
    if course is None:
        course = uuid4()
        await query(
            db, "INSERT INTO om_run_pools(id,scope,capacity) VALUES (:id,'course',2)", id=course
        )
        await query(
            db,
            """
            UPDATE basic_quiz_preparations SET course_pool=:pool
            WHERE course_id=:course AND course_version=:version
        """,
            pool=course,
            course=row["course_id"],
            version=row["course_version"],
        )
    return control["deployment_pool"], control["provider_pool"], owner, course


async def _make_request(
    db: AsyncSession, row: RowMapping
) -> tuple[StructuredRequest, TopicSource | None, QuizContext | None, QuizCandidate | None]:
    owner, course, version = row["owner_id"], row["course_id"], row["course_version"]
    if row["stage"] == "topics":
        topic_work = await read_topic_work(db, owner, course)
        if topic_work.source.version != version:
            raise SnapshotError("STALE_VERSION")
        return topic_request(topic_work.source), topic_work.source, None, None
    context = await read_quiz_context(db, owner, course)
    if context.version != version:
        raise SnapshotError("STALE_VERSION")
    if row["candidate_id"] is None:
        return question_request(context), None, context, None
    candidate = await read_candidate(db, owner, context, row["candidate_id"])
    references = quiz_references(context)
    if row["stage"] == "questions":
        repair = RepairPlan(candidate.batch, candidate.audit or candidate.previous_audit)
        if not repair.targets():
            raise SnapshotError("QUIZ_ITEM_REPAIR_EXHAUSTED")
        return repair.request(references), None, context, candidate
    if any(
        isinstance(item, ValidQuestion) and item.question.mastery for item in candidate.batch.items
    ):
        references["mastery_comparison"] = await comparison_inventory(
            db, owner, course, version,
            [item.question.model_dump(mode="json") for item in candidate.batch.items
             if isinstance(item, ValidQuestion)],
        )
    review = ItemReviewPlan(candidate.batch, context.version, candidate.previous_audit)
    return review.request(references), None, context, candidate


async def _reserve(
    db: AsyncSession, row: RowMapping, factory: Callable[[], ProviderGateway],
    demo: DemoQuizScope | None = None,
) -> Work:
    owner, course, version = row["owner_id"], row["course_id"], row["course_version"]
    stage: QuizStage = row["stage"]
    if demo is not None and not await demo.can_prepare(
        db, owner, course, version, stage, lock=True,
    ):
        raise GrantUnavailable("TRIAL_AUTHORIZATION_UNAVAILABLE")
    grant = await authorized_stage(
        db, owner, course, version, stage, issue=demo is None, lock=demo is not None,
    )
    if grant is None or (demo is not None and grant["authorization_kind"] != "trial"):
        raise GrantUnavailable("TRIAL_AUTHORIZATION_UNAVAILABLE")
    request, source, context, candidate = await _make_request(db, row)
    # A consumed initial attempt survives worker restart. Manual continuation
    # starts a new generation, never a new grant.
    prior_limits = 0
    if candidate is None:
        counts = await one(db, """
            SELECT count(*) AS total, count(*) FILTER (WHERE reason=:reason) AS current
            FROM basic_quiz_build_failures f JOIN om_run_settlements r USING (attempt_id)
            WHERE course_id=:course AND course_version=:version AND stage=:stage
              AND reason LIKE 'OUTPUT_TOKEN_LIMIT:%' AND r.calls=1 AND r.settled_at IS NOT NULL
        """, course=course, version=version, stage=stage,
            reason=f"OUTPUT_TOKEN_LIMIT:{row['generation']}")
        assert counts is not None
        prior_limits = counts["current"]
        if counts["total"]:
            instruction = " Be concise. Preserve grounding, required fields and safety checks."
            if stage == "questions":
                instruction += (" Return just one complete item." if prior_limits >= 2
                                else " Prefer at most three complete items.")
            first, *rest = request.prompt.messages
            request = replace(request, prompt=replace(request.prompt, messages=(
                replace(first, content=first.content + instruction), *rest,
            )))
    attempt = uuid4()
    binding = None
    if daily_dispatch_enabled() and demo is None:
        from app.services.practice_output import PracticeOutput

        if grant["authorization_kind"] != "product":
            raise GrantUnavailable("TRIAL_AUTHORIZATION_UNAVAILABLE")
        try:
            binding = await published_course_binding(db, owner=owner, course=course, purpose="basic_quiz")
            profile = await bound_output(db, binding)
            route = next(iter(profile.routes.values()))
            factory = PracticeOutput(lambda: wire_gateway(profile, route.endpoint),
                                     profile.catalog, INPUT_PROFILE, _count, profile.deployment_cap)
        except ProviderError:
            raise GrantUnavailable("CAPABILITY_UNAVAILABLE") from None
    request = prepare_output(factory, request, grant, attempt, stage, ATTEMPT_SECONDS)
    pools = await _pools(db, row)
    if plan := request.prompt.output_plan:
        reservation = plan.reservation(grant["id"], pools)
    else:
        size = len(document_bytes({
            "messages": [{"role": m.role, "content": m.content} for m in request.prompt.messages],
            "schema": request.json_schema,
        }))
        tokens = size + (request.prompt.max_output_tokens or P0_DEFAULT_MAX_OUTPUT_TOKENS)
        reservation = Reservation(attempt, grant["id"], pools, size, tokens)
    await reserve_dispatch(db, reservation)
    await commit_dispatch_intent(db, reservation)
    await query(
        db,
        """
        UPDATE basic_quiz_preparations
        SET attempt_id=:attempt, deadline_at=clock_timestamp()+(:seconds * interval '1 second'),
          updated_at=clock_timestamp()
        WHERE course_id=:course AND course_version=:version
    """,
        attempt=reservation.attempt,
        course=course,
        version=version,
        seconds=ATTEMPT_SECONDS,
    )
    return Work(
        owner,
        course,
        version,
        row["generation"],
        stage,
        reservation,
        request,
        source,
        context,
        candidate,
        prior_limits,
        binding,
    )


async def _diagnose(db: AsyncSession, work: Work, code: str, number: int | None = None) -> None:
    await query(
        db,
        """
        INSERT INTO basic_quiz_build_failures(
          attempt_id,stage,course_id,course_version,reason,question_number)
        VALUES (:attempt,:stage,:course,:version,:code,:number)
        ON CONFLICT DO NOTHING
    """,
        **work.key(),
        stage=work.stage,
        code=code,
        number=number,
    )


async def _mark_failed(
    db: AsyncSession, work: Work, code: str, *, retryable: bool, number: int | None = None
) -> None:
    await _diagnose(db, work, code, number)
    await query(
        db,
        """
        UPDATE basic_quiz_preparations SET state='failed', retryable=:retryable,
          deadline_at=NULL, updated_at=clock_timestamp()
        WHERE course_id=:course AND course_version=:version AND attempt_id=:attempt
    """,
        **work.key(),
        retryable=retryable,
    )


async def _mark_unknown(db: AsyncSession, attempt: UUID) -> None:
    await query(
        db,
        """
        UPDATE om_run_settlements SET dispatch_state='unknown'
        WHERE attempt_id=:attempt AND dispatch_state='dispatching'
    """,
        attempt=attempt,
    )
    await query(
        db,
        """
        INSERT INTO basic_quiz_build_failures(attempt_id,stage,course_id,course_version,reason)
        SELECT attempt_id,stage,course_id,course_version,'UNKNOWN_DISPATCH'
        FROM basic_quiz_preparations WHERE attempt_id=:attempt AND state='preparing'
        ON CONFLICT DO NOTHING
    """,
        attempt=attempt,
    )
    await query(
        db,
        """
        UPDATE basic_quiz_preparations SET state='unknown', deadline_at=NULL,
          updated_at=clock_timestamp()
        WHERE attempt_id=:attempt AND state='preparing'
    """,
        attempt=attempt,
    )


def preparation_scope(demo):
    if demo is not None:
        return demo.selection(), demo.sql_params()
    if daily_dispatch_enabled():
        return """AND EXISTS (
            SELECT 1 FROM om_course_jobs j WHERE j.user_id=p.owner_id
              AND j.published_course_id=p.course_id
              AND j.progress->'account_course_dispatch' ? 'basic_quiz'
        )""", {}
    return "", {}


async def recover_preparations(db: AsyncSession, demo: DemoQuizScope | None = None) -> None:
    scope, params = preparation_scope(demo)
    expired = (
        (
            await query(
                db,
                f"""
        SELECT attempt_id FROM basic_quiz_preparations p
        WHERE state='preparing' AND deadline_at<=clock_timestamp() {scope}
        ORDER BY deadline_at LIMIT 16 FOR UPDATE SKIP LOCKED
    """,
                **params,
            )
        )
        .scalars()
        .all()
    )
    for attempt in expired:
        await _mark_unknown(db, attempt)
    # A charged repair consumed an attempt even if the result missed its lease.
    # Reconcile only the durable checkpoint, never the late payload.
    rows = await query(
        db,
        f"""
        SELECT p.*,r.grant_id FROM basic_quiz_preparations p
        JOIN om_run_settlements r ON p.attempt_id=r.attempt_id
        WHERE p.state='unknown' AND p.stage='questions' AND p.candidate_id IS NOT NULL
          AND r.settled_at IS NOT NULL AND r.dispatch_state='returned' AND r.calls=1
        {scope}
        ORDER BY p.updated_at LIMIT 16 FOR UPDATE OF p SKIP LOCKED
        """,
        **params,
    )
    for row in rows.mappings().all():
        try:
            async with db.begin_nested():
                await _recover_repair(db, row)
        except (GrantUnavailable, SnapshotError):
            await query(
                db,
                """
                UPDATE basic_quiz_preparations SET state='failed',retryable=false,
                  updated_at=clock_timestamp() WHERE attempt_id=:attempt
                """,
                attempt=row["attempt_id"],
            )
    # Other confirmed outcomes may resume their original step on explicit request.
    await query(
        db,
        f"""
        UPDATE basic_quiz_preparations p
        SET state='failed',retryable=true,updated_at=clock_timestamp()
        FROM om_run_settlements r WHERE p.attempt_id=r.attempt_id AND p.state='unknown'
          AND r.settled_at IS NOT NULL AND r.dispatch_state IN ('unsent','returned')
          AND NOT (p.stage='questions' AND p.candidate_id IS NOT NULL AND r.calls=1)
          {scope}
    """,
        **params,
    )


async def _recover_repair(db: AsyncSession, row: RowMapping) -> None:
    owner, course, version = row["owner_id"], row["course_id"], row["course_version"]
    grant = await authorized_stage(db, owner, course, version, "questions", lock=True)
    if grant is None or grant["id"] != row["grant_id"]:
        raise GrantUnavailable("TRIAL_AUTHORIZATION_UNAVAILABLE")
    check_grant(grant)
    context = await read_quiz_context(db, owner, course)
    if context.version != version:
        raise SnapshotError("STALE_COURSE_VERSION")
    prior = await read_candidate(db, owner, context, row["candidate_id"])
    audit = prior.audit or prior.previous_audit
    plan = RepairPlan(prior.batch, audit)
    if not plan.targets():
        raise SnapshotError("QUIZ_CANDIDATE_UNAVAILABLE")
    batch = plan.interrupted_batch()
    candidate = await save_candidate(
        db, owner, context, PendingQuizReview(batch=batch, previous_audit=audit)
    )
    attempt = row["attempt_id"]
    if await _publish_available(db, owner, context, candidate):
        await _advance(
            db, {"course": course, "version": version, "attempt": attempt},
            "review", "ready", candidate,
        )
        return
    retryable = bool(RepairPlan(batch, audit).targets())
    await query(
        db,
        """
        UPDATE basic_quiz_preparations SET state='failed',retryable=:retryable,
          candidate_id=:candidate,updated_at=clock_timestamp() WHERE attempt_id=:attempt
        """,
        attempt=attempt,
        candidate=candidate,
        retryable=retryable,
    )
    if not retryable:
        await query(
            db,
            """
            UPDATE basic_quiz_build_failures SET reason=:reason
            WHERE attempt_id=:attempt AND stage='questions' AND reason='UNKNOWN_DISPATCH'
            """,
            reason=REPAIR_EXHAUSTED,
            attempt=attempt,
        )

def _usage(usage: TokenUsage | None) -> int | None:
    if usage is None or usage.input_tokens is None or usage.output_tokens is None:
        return None
    return usage.input_tokens + usage.output_tokens


def _terminal(work: Work, usage: TokenUsage | None) -> TerminalReceipt:
    return TerminalReceipt("provider_terminal", 1, work.reservation.input_bytes, _usage(usage))


async def _advance(
    db: AsyncSession,
    key: dict[str, Any],
    stage: QuizStage,
    state: Literal["preparing", "ready"],
    candidate: UUID | None,
) -> None:
    await query(
        db,
        """
        UPDATE basic_quiz_preparations SET stage=:stage,state=:state,candidate_id=:candidate,
          attempt_id=NULL,deadline_at=NULL,updated_at=clock_timestamp()
        WHERE course_id=:course AND course_version=:version
          AND attempt_id IS NOT DISTINCT FROM CAST(:attempt AS uuid)
        """,
        **key,
        stage=stage,
        state=state,
        candidate=candidate,
    )


async def _publish_available(
    db: AsyncSession, owner: UUID, context: QuizContext, candidate_id: UUID
) -> bool:
    candidate = await read_candidate(db, owner, context, candidate_id)
    if not candidate.approved_questions(context.version):
        return False
    # In a generation-stage finish the review grant may have changed since the last audit.
    grant = await authorized_stage(
        db, owner, context.course_id, context.version, "review", lock=True
    )
    check_grant(grant)
    await _publish_reviewed(
        db, owner, context, candidate.id, candidate.digest, QUIZ_ITEM_REVIEW_POLICY
    )
    return True


async def _finish_round(db: AsyncSession, work: Work, candidate: UUID) -> None:
    assert work.context is not None
    if await _publish_available(db, work.owner, work.context, candidate):
        await _advance(db, work.key(), "review", "ready", candidate)
        return

    await query(
        db,
        """
        UPDATE basic_quiz_preparations SET candidate_id=:candidate
        WHERE course_id=:course AND course_version=:version AND attempt_id=:attempt
        """,
        **work.key(),
        candidate=candidate,
    )
    await _mark_failed(db, work, REPAIR_EXHAUSTED, retryable=False)


async def _repair_questions(
    db: AsyncSession, work: Work, value: object, *, truncated: bool = False
) -> tuple[QuizStage, UUID] | None:
    assert work.context is not None
    prior = work.candidate
    if prior is None:
        batch = parse_question_batch(value, work.context.topics)
        if work.prior_limits:
            batch = batch.model_copy(update={"items": [
                item.model_copy(update={"revision": 1 + work.prior_limits}) for item in batch.items
            ]})
        candidate = await save_candidate(db, work.owner, work.context, batch)
        if not RepairPlan(batch, None).targets() and not any(
            isinstance(item, ValidQuestion) for item in batch.items
        ):
            await _finish_round(db, work, candidate)
            return None
        return ("review" if any(isinstance(item, ValidQuestion) for item in batch.items)
                else "questions"), candidate
    previous_audit = prior.audit or prior.previous_audit
    known = {topic.id for topic in work.context.topics.topics if topic.scenes}
    repair = RepairPlan(prior.batch, previous_audit)
    if truncated:
        batch, changed = repair.interrupted_batch(truncated=True), False
    else:
        batch, changed = repair.apply(value, known)
    pending = PendingQuizReview(batch=batch, previous_audit=previous_audit)
    candidate = await save_candidate(db, work.owner, work.context, pending)
    if changed or (previous_audit is None and any(
        isinstance(item, ValidQuestion) for item in batch.items
    )):
        return "review", candidate
    if RepairPlan(batch, previous_audit).targets():
        return "questions", candidate
    await _finish_round(db, work, candidate)
    return None


async def _complete(
    db: AsyncSession, work: Work, value: object, *, truncated: bool = False
) -> None:
    if work.stage == "topics":
        assert work.source is not None
        manifest = _ground_topics(work.source, value)
        await save_topics(db, work.owner, work.source, manifest)
        await _advance(db, work.key(), "questions", "preparing", None)
    elif work.stage == "questions":
        transition = await _repair_questions(db, work, value, truncated=truncated)
        if transition is not None:
            stage, candidate = transition
            await _advance(db, work.key(), stage, "preparing", candidate)
    else:
        assert work.context is not None and work.candidate is not None
        batch = work.candidate.batch
        plan = ItemReviewPlan(batch, work.context.version, work.candidate.previous_audit)
        audit = plan.validate(value)
        checkpoint = AuditedQuizCandidate(batch=batch, audit=audit)
        candidate = await save_candidate(db, work.owner, work.context, checkpoint)
        if RepairPlan(batch, audit).targets():
            await _advance(db, work.key(), "questions", "preparing", candidate)
        else:
            await _finish_round(db, work, candidate)


async def _run(
    sessions: Sessions, work: Work, gateway_factory: Callable[[], ProviderGateway]
) -> None:
    result, code, retryable = None, None, False
    plan = work.request.prompt.output_plan
    gateway = None
    try:
        if work.account_binding is None:
            gateway = gateway_factory()
        async with asyncio.timeout(ATTEMPT_SECONDS):
            if work.account_binding is not None:
                result = await account_send(sessions, work.account_binding, work.course, work.request)
            else:
                assert gateway is not None
                result = await gateway.generate_structured(work.request, retry_safe=False)
        if plan:
            outcome = account_output(plan, work.reservation, result)
            receipt = outcome.receipt
            if not outcome.publishable:
                result, code = None, outcome.reason
        else:
            receipt = _terminal(work, result.usage)
    except ProviderError as exc:
        code = exc.code.value
        if plan and (gateway is not None or work.account_binding is not None):
            outcome = account_output(plan, work.reservation, exc)
            receipt, code = outcome.receipt, outcome.reason
            retryable = (
                receipt is not None and not receipt.http_refused
                and outcome.state == "returned" and code != "USAGE_EXCEEDS_RESERVATION"
            ) or exc.rejection in {RejectionEvidence.RATE_LIMIT, RejectionEvidence.TRANSIENT}
        elif (
            gateway is None
            or exc.output_failure_reason == OutputFailureReason.REQUEST_SCHEMA_INVALID
        ):
            receipt = TerminalReceipt("provider_not_accepted", 0, 0, 0)
        elif exc.rejection is not None:
            receipt = TerminalReceipt("provider_not_accepted", 0, 0, 0)
            retryable = exc.rejection in {RejectionEvidence.RATE_LIMIT, RejectionEvidence.TRANSIENT}
        elif exc.output_failure_reason in TERMINAL_OUTPUT_FAILURES:
            receipt = _terminal(work, exc.usage)
            retryable = True
        else:
            receipt = None
    except ConfigurationError:
        code = "PROVIDER_CONFIGURATION"
        retryable = True
        receipt = TerminalReceipt("provider_not_accepted", 0, 0, 0)
    except TimeoutError:
        receipt = None
    except asyncio.CancelledError:
        async with sessions.begin() as db:
            await _mark_unknown(db, work.reservation.attempt)
        raise
    except Exception as exc:
        logger.warning("Quiz dispatch outcome unknown (%s)", type(exc).__name__)
        receipt = None
    if receipt is None:
        async with sessions.begin() as db:
            await _mark_unknown(db, work.reservation.attempt)
        return

    # Keep accounting and the corresponding business outcome atomic. Lock the preparation
    # and authorization in the same order as reservation. An expired lease only settles.
    async with sessions.begin() as db:
        row = await one(
            db,
            """
            SELECT * FROM basic_quiz_preparations
            WHERE course_id=:course AND course_version=:version AND attempt_id=:attempt
              AND generation=:generation AND state='preparing' AND deadline_at>clock_timestamp()
            FOR UPDATE
        """,
            **work.key(),
            generation=work.generation,
        )
        if row is None:
            await settle_dispatch(db, work.reservation.attempt, receipt)
            return
        if plan and receipt.tokens is None and not receipt.http_refused:
            await settle_dispatch(db, work.reservation.attempt, receipt)
            await _mark_unknown(db, work.reservation.attempt)
            return
        charged_repair = (
            receipt.calls == 1 and not receipt.http_refused
            and work.stage == "questions" and work.candidate is not None
        )
        try:
            grant = await authorized_stage(
                db, work.owner, work.course, work.version, work.stage, lock=True
            )
            if grant is None or grant["id"] != work.reservation.grant:
                raise GrantUnavailable("TRIAL_AUTHORIZATION_UNAVAILABLE")
        except GrantUnavailable as exc:
            await settle_dispatch(db, work.reservation.attempt, receipt)
            await _mark_failed(
                db, work, exc.code, retryable=not charged_repair and not course_generation_enabled()
            )
            return
        await settle_dispatch(db, work.reservation.attempt, receipt)
        if work.account_binding is not None:
            try:
                await recheck_binding(db, work.account_binding)
            except CredentialFailure:
                await _mark_failed(db, work, "CAPABILITY_UNAVAILABLE", retryable=False)
                return
        try:
            check_grant(await quiz_grant(db, work.owner, work.course, work.version, work.stage))
        except GrantUnavailable as exc:
            await _mark_failed(db, work, exc.code, retryable=False)
            return
        truncated = code == OutputFailureReason.OUTPUT_TOKEN_LIMIT
        if truncated and work.candidate is None:
            code = f"OUTPUT_TOKEN_LIMIT:{work.generation}"
            if work.stage == "questions" and work.prior_limits < 2:
                await _diagnose(db, work, code)
                await _advance(db, work.key(), "questions", "preparing", None)
                return
        if code == "USAGE_EXCEEDS_RESERVATION":
            await _mark_failed(db, work, code, retryable=False)
            return
        if result is None and not charged_repair:
            await _mark_failed(db, work, code or "INVALID_OUTPUT", retryable=retryable)
            return
        try:
            if work.candidate is not None:
                assert work.context is not None
                if row["candidate_id"] != work.candidate.id:
                    raise SnapshotError("QUIZ_CANDIDATE_CHANGED")
                await lock_quiz_context(db, work.owner, work.context)
                current = await read_candidate(db, work.owner, work.context, work.candidate.id)
                if current.digest != work.candidate.digest:
                    raise SnapshotError("QUIZ_CANDIDATE_CHANGED")
            if truncated:
                await _complete(db, work, None, truncated=True)
            else:
                await _complete(db, work, result.value if result is not None else None)
        except QuizBuildError as exc:
            await _mark_failed(
                db, work, exc.code, retryable=work.stage != "review", number=exc.question_number
            )
        except ReviewSchemaError:
            await _mark_failed(db, work, "INVALID_QUIZ_REVIEW_OUTPUT", retryable=True)
        except GrantUnavailable as exc:
            await _mark_failed(db, work, exc.code, retryable=False)
        except SnapshotError as exc:
            await _mark_failed(
                db,
                work,
                exc.code,
                retryable=work.stage == "topics"
                and (exc.code in {"INVALID_COURSE_TOPICS", "NO_GROUNDED_CORE_TOPIC"}),
            )


async def _finish_at_budget_limit(db: AsyncSession, row: RowMapping) -> bool:
    candidate = row["candidate_id"]
    if candidate is None:
        return False
    owner, course, version = row["owner_id"], row["course_id"], row["course_version"]
    try:
        grant = await authorized_stage(db, owner, course, version, row["stage"], lock=True)
        check_grant(grant)
        context = await read_quiz_context(db, owner, course)
        if context.version != version:
            return False
        if not await _publish_available(db, owner, context, candidate):
            return False
    except (GrantUnavailable, SnapshotError):
        return False
    await _advance(
        db, {"course": course, "version": version, "attempt": None}, "review", "ready", candidate
    )
    return True


async def dispatch_next(
    sessions: Sessions, *, gateway_factory: Callable[[], ProviderGateway],
    demo: DemoQuizScope | None = None,
) -> bool:
    if demo is not None and (not course_generation_enabled() or not demo.enabled()):
        return False
    scope, params = preparation_scope(demo)
    async with sessions.begin() as db:
        await recover_preparations(db, demo)
        if demo is None:
            if daily_dispatch_enabled():
                from app.services.basic_quiz_preparation import queue_product_publications

                await queue_product_publications(db)
            else:
                await queue_published(db)
        due = (
            (
                await query(
                    db,
                    f"""
            SELECT course_id,course_version FROM basic_quiz_preparations p
            WHERE state='preparing' AND attempt_id IS NULL {scope}
            ORDER BY updated_at LIMIT 16
        """,
                    **params,
                )
            )
            .mappings()
            .all()
        )
    for item in due:
        async with sessions.begin() as db:
            row = await preparation(db, item["course_id"], item["course_version"], lock=True)
            if row is None or row["state"] != "preparing" or row["attempt_id"] is not None:
                continue
            try:
                async with db.begin_nested():
                    work = await _reserve(db, row, gateway_factory, demo)
            except CapacityBusy:
                continue
            except (DispatchUnavailable, SnapshotError, QuizBuildError) as exc:
                reason = (
                    exc.code
                    if isinstance(exc, (GrantUnavailable, SnapshotError, QuizBuildError))
                    else "CAPACITY_UNAVAILABLE"
                )
                await query(
                    db,
                    """
                    INSERT INTO basic_quiz_build_failures
                      (attempt_id, stage, course_id, course_version, reason)
                    VALUES (:attempt,:stage,:course,:version,:reason)
                    """,
                    attempt=uuid4(),
                    stage=row["stage"],
                    course=row["course_id"],
                    version=row["course_version"],
                    reason=reason,
                )
                if reason in QUIZ_BUDGET_LIMITS and await _finish_at_budget_limit(db, row):
                    return True
                await query(
                    db,
                    """
                    UPDATE basic_quiz_preparations SET state='failed',retryable=false,
                      updated_at=clock_timestamp()
                    WHERE course_id=:course AND course_version=:version
                """,
                    course=row["course_id"],
                    version=row["course_version"],
                )
                continue
        await _run(sessions, work, gateway_factory)
        return True
    return False


async def basic_quiz_worker(sessions: Sessions) -> None:
    while True:
        try:
            if course_generation_enabled() and await dispatch_next(
                sessions,
                gateway_factory=configured_practice(provider_factory.build_default_provider_gateway),
            ):
                continue
        except (SQLAlchemyError, SnapshotError, DispatchUnavailable) as exc:
            logger.warning("Basic quiz preparation stopped (%s)", type(exc).__name__)
        await asyncio.sleep(POLL_SECONDS)
