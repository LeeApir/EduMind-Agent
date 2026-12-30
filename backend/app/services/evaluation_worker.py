"""One evaluation step per tick, using only an explicitly bound gateway."""

import asyncio
from dataclasses import asdict, dataclass

from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.course_mastery_rules import CourseScope
from app.services.course_step_settlement import TerminalReceipt
from app.services.course_step_store import document_bytes, document_digest, one, query
from app.services.evaluation_result import VERSION, Audit, Draft, render, validate_draft
from app.services.generation_dispatch import account_output
from app.services.demo_evaluation_policy import owner_filter
from app.services.generation_output_policy import OutputAllowance
from app.services.learning_evaluation import (
    EvaluationClaim,
    EvaluationInput,
    Sessions,
    _admitted,
    enter_evaluation,
    finish_evaluation,
    recover_evaluation,
    reserve_evaluation_review,
    reserve_next_evaluation,
)
from app.services.learning_evaluation_policy import DailyEvaluationPolicy, EvaluationPolicy
from app.services.account_course_output import account_send
from app.services.learning_profile import LearningProfileFacts
from app.services.personalized_scope import Designated
from app.services.practice_output import PracticeOutput
from app.services.provider_gateway import (
    ChatMessage,
    ProviderError, ProviderErrorCode,
    ProviderGateway,
    StructuredRequest,
    TextRequest,
    TokenUsage,
)


@dataclass(frozen=True)
class EvaluationGateway:
    provider: str
    model: str
    gateway: ProviderGateway
    output: PracticeOutput | None = None


def request_for(
    claim: EvaluationClaim, inputs: tuple[EvaluationInput, ...], draft: Draft | None,
) -> StructuredRequest:
    data = {"items": [asdict(item) for item in inputs]}
    instructions = (
        "Use only the numbered results. Select one or two summary claims. "
        "Use bounded_strength for one correct answer and single_error for one wrong answer. "
        "Use strengths for correct answers and next_steps for incorrect answers. "
        "Leave unsupported sections empty. Never infer a missing step or a general ability."
    )
    if draft is not None:
        data["draft"] = draft.model_dump()
        data["digest"] = document_digest(data["draft"])
        instructions = (
            "Independently check every claim against the numbered results. "
            "Return passed=false for unsupported claims or wrong references. Echo the digest."
        )
    schema = (Audit if draft is not None else Draft).model_json_schema()
    content = document_bytes(data).decode()
    messages = (ChatMessage("system", f"{VERSION}: {instructions}"), ChatMessage("user", content))
    size = len(document_bytes({
        "messages": [asdict(m) for m in messages], "schema": schema,
    }))
    available = claim.reservation.max_tokens - size
    if size > claim.reservation.input_bytes or available <= 0:
        raise ValueError("Evaluation request limit")
    return StructuredRequest(
        TextRequest(messages, max_output_tokens=min(available, 768), step_timeout=30),
        schema, stage="learning_profile_evaluation_" + claim.stage,
    )


def _receipt(claim: EvaluationClaim, usage: TokenUsage | None) -> TerminalReceipt:
    tokens = None
    if usage and usage.input_tokens is not None and usage.output_tokens is not None:
        tokens = usage.input_tokens + usage.output_tokens
    return TerminalReceipt("provider_terminal", 1, claim.reservation.input_bytes, tokens)


async def _unknown(sessions: Sessions, claim: EvaluationClaim, *, account_only: bool) -> bool:
    async with sessions.begin() as db:
        await query(db, """
            UPDATE profile_evaluation_dispatches SET lease_until=clock_timestamp()
            WHERE attempt_id=:attempt AND active
        """, attempt=claim.reservation.attempt)
    await recover_evaluation(sessions, account_only=account_only)
    return True


async def dispatch_evaluation(
    sessions: Sessions, policy: EvaluationPolicy | DailyEvaluationPolicy | None, gateway: EvaluationGateway | None,
    *, designated: Designated | None = None,
) -> bool:
    """Resume review first. A missing or mismatched binding cannot dispatch."""
    await recover_evaluation(sessions, account_only=isinstance(policy, DailyEvaluationPolicy))
    if not policy or not gateway or (gateway.provider, gateway.model) != (
        policy.provider, policy.model,
    ):
        return False
    owned, params = owner_filter("j")
    daily = isinstance(policy, DailyEvaluationPolicy)
    if daily:
        owned += " AND j.owner_id=:daily_owner AND j.consent_id=:daily_consent"
        params = {**params, "daily_owner": policy.account.owner, "daily_consent": policy.account.permission}
    else:
        owned += " AND NOT EXISTS (SELECT 1 FROM profile_evaluation_consents c WHERE c.id=j.consent_id AND c.account_dispatch)"
    async with sessions() as db:
        pending = await one(db, f"""
            SELECT id FROM profile_evaluation_jobs j
            WHERE ({owned}) AND (state='awaiting_review' OR (state='queued' AND stage='review'))
            ORDER BY updated_at,id LIMIT 1
        """, **params)
    if pending:
        claim = await reserve_evaluation_review(
            sessions, pending["id"], policy, designated=designated,
        )
    else:
        claim = await reserve_next_evaluation(sessions, policy, designated=designated)
    if claim is None:
        return False
    inputs = await enter_evaluation(sessions, claim, policy, designated=designated)
    if inputs is None:
        return True
    draft = None
    try:
        if claim.stage == "review":
            async with sessions() as db:
                row = await one(db, """
                    SELECT body,format_version FROM profile_evaluation_jobs
                    WHERE id=:id AND state='dispatching'
                """, id=claim.job_id)
            if row is None or row["format_version"] != VERSION:
                raise ValueError("Invalid checkpoint")
            draft = Draft.model_validate(row["body"])
            validate_draft(draft, inputs)
        request = request_for(claim, inputs, draft)
        if gateway.output:
            # The full approved stage remains reserved, including the cost envelope.
            stage = getattr(policy, claim.stage)
            allowance = OutputAllowance(
                True, False, 1, claim.reservation.input_bytes, claim.reservation.max_tokens,
                None if daily else stage.cost_micros,
            )
            request = gateway.output.freeze(
                gateway.gateway, request, allowance, claim.reservation.attempt,
                claim.stage, 30, cap=768,
            )
            plan = request.prompt.output_plan
            if not plan or (
                plan.decision.capability.route.model != claim.model
                or plan.decision.capability.route.provider != claim.provider
            ):
                raise ValueError("Evaluation route mismatch")
    except (ValueError, TypeError, ProviderError):
        await finish_evaluation(sessions, claim, TerminalReceipt(
            "provider_not_accepted", 0, 0, 0,
        ), policy, accepted=False)
        return True

    plan = request.prompt.output_plan
    try:
        async with asyncio.timeout(30):
            if daily:
                async with sessions() as db:
                    work = await one(db, "SELECT course_id FROM profile_evaluation_jobs WHERE id=:id",
                                     id=claim.job_id)
                if work is None:
                    raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True)
                reply = await account_send(sessions, policy.account, work["course_id"], request)
            else:
                reply = await gateway.gateway.generate_structured(request, retry_safe=False)
        if plan:
            outcome = account_output(plan, claim.reservation, reply)
            receipt = outcome.receipt
            if receipt is None:
                return await _unknown(sessions, claim, account_only=daily)
            if not outcome.publishable:
                await finish_evaluation(sessions, claim, receipt, policy, accepted=False)
                return True
        else:
            receipt = _receipt(claim, reply.usage)
    except ProviderError as error:
        if plan:
            receipt = account_output(plan, claim.reservation, error).receipt
            if receipt is None:
                return await _unknown(sessions, claim, account_only=daily)
        elif error.rejection:
            receipt = TerminalReceipt("provider_not_accepted", 0, 0, 0)
        elif error.output_failure_reason:
            receipt = _receipt(claim, error.usage)
        else:
            return await _unknown(sessions, claim, account_only=daily)
        await finish_evaluation(sessions, claim, receipt, policy, accepted=False)
        return True
    except TimeoutError:
        return await _unknown(sessions, claim, account_only=daily)

    accepted = False
    try:
        if reply.model_id != claim.model or (
            receipt.tokens is not None and receipt.tokens > claim.reservation.max_tokens
        ):
            raise ValueError("Unexpected provider result")
        if draft is None:
            draft = Draft.model_validate(reply.value)
            validate_draft(draft, inputs)
            accepted = True
        else:
            audit = Audit.model_validate(reply.value)
            accepted = audit.passed and audit.digest == document_digest(draft.model_dump())
    except (ValueError, TypeError):
        accepted = False

    async def save(db: AsyncSession, job: RowMapping) -> None:
        assert draft is not None
        records = await _admitted(db, job, policy, designated)
        scope = CourseScope(str(job["owner_id"]), str(job["course_id"]), job["course_version"])
        try:
            render(job, LearningProfileFacts(scope, tuple(records), ()), draft)
        except (KeyError, ValueError, TypeError):
            raise InvalidClaims from None
        await query(db, """
            UPDATE profile_evaluation_jobs SET body=CAST(:body AS jsonb),format_version=:version
            WHERE id=:id
        """, id=job["id"], body=document_bytes(draft.model_dump()).decode(), version=VERSION)
        if claim.stage == "review":
            await query(db, """
                UPDATE profile_evaluation_jobs SET body=NULL,snapshot=NULL
                WHERE id IN (
                    SELECT id FROM profile_evaluation_jobs
                    WHERE owner_id=:owner AND course_id=:course AND state='completed'
                      AND body IS NOT NULL ORDER BY updated_at DESC,id OFFSET 1
                )
            """, owner=job["owner_id"], course=job["course_id"])

    try:
        await finish_evaluation(
            sessions, claim, receipt, policy, accepted=accepted, save=save, designated=designated,
        )
    except InvalidClaims:
        pass
    return True


class InvalidClaims(ValueError):
    """The selected evidence cannot support the returned claim."""
