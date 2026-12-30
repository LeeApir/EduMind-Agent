"""Freeze an adapter's actual generation body and reuse its bounds for accounting."""

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

from app.services.course_step_settlement import Reservation, TerminalReceipt
from app.services.generation_output_policy import (
    POLICY_VERSION,
    OutputAllowance,
    OutputBlocker,
    OutputCatalog,
    OutputDecision,
    OutputRoute,
    OutputUnavailable,
    canonical_output_endpoint,
    resolve_output,
)
from app.services.provider_gateway import (
    OutputFailureReason,
    ProviderError,
    ProviderErrorCode,
    ProviderGateway,
    StructuredRequest,
    StructuredResult,
    TextRequest,
    TextResult,
    TokenUsage,
)
from app.services.provider_protocol import MAX_REQUEST_BYTES

GenerationRequest = TextRequest | StructuredRequest
GenerationResult = TextResult | StructuredResult


def output_endpoint(base_url: str, suffix: str) -> str:
    parsed = urlsplit(base_url)
    url = urlunsplit(parsed._replace(path=parsed.path.rstrip("/") + suffix))
    return canonical_output_endpoint(url)


@dataclass(frozen=True, slots=True)
class OutputWire:
    route: OutputRoute
    parameter: str
    reasoning: str
    structured_mode: str | None
    body: Mapping[str, object] = field(repr=False)


@dataclass(frozen=True, slots=True)
class FrozenOutput:
    attempt: UUID
    step: str
    decision: OutputDecision
    wire_digest: str = field(repr=False)
    validation_digest: str = field(repr=False)
    deadline: datetime

    def remaining(self) -> float:
        seconds = (self.deadline - datetime.now(timezone.utc)).total_seconds()
        if seconds <= 0:
            raise ProviderError(ProviderErrorCode.TIMEOUT, unsent=True)
        return seconds

    def reservation(
        self, grant: UUID, pools: tuple[UUID, UUID, UUID, UUID], *,
        stage_tokens: int | None = None, stage_bytes: int | None = None,
    ) -> Reservation:
        """Optional larger envelopes are for independently resolved whole-stage policies."""
        limits = (stage_tokens, stage_bytes)
        floors = (self.decision.request_tokens, self.decision.input_bytes)
        if any(
            limit is not None and (type(limit) is not int or limit < floor)
            for limit, floor in zip(limits, floors, strict=True)
        ):
            raise ValueError("Reservation does not cover the frozen request")
        return Reservation(
            self.attempt, grant, pools, stage_bytes or self.decision.input_bytes,
            stage_tokens or self.decision.request_tokens,
        )

    def validate_model(self, model: object) -> None:
        if not isinstance(model, str) or not self.decision.capability.accepts_model(model):
            raise ProviderError(ProviderErrorCode.INVALID_OUTPUT)

    def check_wire(self, wire: OutputWire) -> None:
        self.remaining()
        decision = self.decision
        capability = decision.capability
        today = datetime.now(timezone.utc).date()
        if (
            capability.route != wire.route
            or not capability.verified_on <= today <= capability.expires_on
            or capability.output_parameter != wire.parameter
            or decision.reasoning.name != wire.reasoning
            or decision.reasoning.separate_tokens != 0
            or decision.structured_mode != wire.structured_mode
            or wire.body.get("model") != wire.route.model
            or wire.body.get("stream") is not False
            or type(wire.body.get(wire.parameter)) is not int
            or wire.body[wire.parameter] != decision.output_tokens
            or _digest(_encode(wire.body)) != self.wire_digest
        ):
            raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True)

    def check_request(self, request: GenerationRequest) -> None:
        if _validation_digest(request) != self.validation_digest:
            raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True)

    def diagnostic(
        self, accounting: "OutputAccounting",
    ) -> dict[str, str | int | None]:
        usage = accounting.usage
        return {
            "attempt": str(self.attempt),
            "step": self.step,
            "provider": self.decision.capability.route.provider,
            "model": self.decision.capability.route.model,
            "protocol": self.decision.capability.route.protocol.value,
            "capability_version": self.decision.capability.version,
            "policy_version": POLICY_VERSION,
            "output_limit": self.decision.output_tokens,
            "input_bound": self.decision.input_tokens,
            "limit_sources": ",".join(self.decision.limiting_sources),
            "dispatch_state": accounting.state,
            "outcome": accounting.reason,
            "reported_input_tokens": usage.input_tokens if usage else None,
            "reported_output_tokens": usage.output_tokens if usage else None,
        }


def _encode(body: Mapping[str, object]) -> bytes:
    try:
        encoded = json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        raw = encoded.encode()
        if len(raw) <= MAX_REQUEST_BYTES:
            return raw
    except (TypeError, ValueError, RecursionError):
        pass
    raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True)


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _validation_digest(request: GenerationRequest) -> str:
    # Local validation may intentionally use a different envelope. Bind it as
    # well as the provider body so it cannot be weakened after reservation.
    if isinstance(request, StructuredRequest):
        return _digest(_encode({
            "schema": request.json_schema, "envelope": request.response_envelope_schema,
            "stage": request.stage,
        }))
    return _digest(b"text")


def _prompt(request: GenerationRequest) -> TextRequest:
    return request.prompt if isinstance(request, StructuredRequest) else request


def _replace_prompt(
    request: GenerationRequest, *, max_output_tokens: int, output_plan: FrozenOutput | None = None,
) -> GenerationRequest:
    prompt = replace(_prompt(request), max_output_tokens=max_output_tokens, output_plan=output_plan)
    return replace(request, prompt=prompt) if isinstance(request, StructuredRequest) else prompt


def freeze_generation(
    gateway: ProviderGateway,
    request: GenerationRequest,
    catalog: OutputCatalog,
    allowance: OutputAllowance,
    *,
    attempt: UUID,
    step: str,
    deadline: datetime,
    input_profile: str,
    count_input: Callable[[Mapping[str, object]], int],
    deployment_cap: int | None = None,
    stage_cap: int | None = None,
    requested: int | None = None,
    minimum: int = 1,
) -> tuple[GenerationRequest, FrozenOutput]:
    """Prepare a non-streaming request before DB reservation, with no model I/O."""
    now = datetime.now(timezone.utc)
    if deadline.tzinfo is None or deadline <= now:
        raise ProviderError(ProviderErrorCode.TIMEOUT, unsent=True)
    if not 1 <= len(step) <= 100 or not all(
        c.isascii() and (c.isalnum() or c in "_-") for c in step
    ):
        raise ValueError("Invalid generation step")
    prompt = _prompt(request)
    if prompt.output_plan is not None or prompt.images or prompt.image_consent is not None:
        raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True)

    wire = gateway.output_wire(_replace_prompt(request, max_output_tokens=1))
    cap = catalog.lookup(wire.route, today=now.date())
    if cap.output_parameter != wire.parameter:
        raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True)
    # Prefix accounting uses the exact adapter serializer. Measure the output
    # parameter at its supported width, then check the final body fits that bound.
    upper_body = {**wire.body, wire.parameter: cap.parameter_ceiling}
    upper_bytes = len(_encode(upper_body))
    input_bound = count_input(upper_body)
    request_caps = [cap for cap in (requested, prompt.max_output_tokens) if cap is not None]
    decision = resolve_output(
        cap, allowance, input_profile=input_profile, input_tokens=input_bound,
        input_bytes=len(_encode(wire.body)), reasoning_mode=wire.reasoning,
        structured_mode=wire.structured_mode,
        adapter_ceiling=cap.parameter_ceiling, deployment_cap=deployment_cap, stage_cap=stage_cap,
        requested=min(request_caps) if request_caps else None, minimum=minimum,
    )
    final_wire = replace(wire, body={**wire.body, wire.parameter: decision.output_tokens})
    final_bytes = _encode(final_wire.body)
    final_count = count_input(final_wire.body)
    if (
        type(final_count) is not int or not 0 <= final_count <= input_bound
        or len(final_bytes) > upper_bytes
    ):
        raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True)
    if allowance.input_bytes is not None and len(final_bytes) > allowance.input_bytes:
        raise OutputUnavailable(OutputBlocker.AUTHORIZATION_LIMIT)
    decision = replace(decision, input_bytes=len(final_bytes))
    plan = FrozenOutput(
        attempt, step, decision, _digest(final_bytes), _validation_digest(request), deadline,
    )
    plan.check_wire(final_wire)
    frozen_request = _replace_prompt(
        request, max_output_tokens=decision.output_tokens, output_plan=plan,
    )
    return frozen_request, plan


# Only a fully observed terminal response may release the execution slot. A
# malformed outer envelope or stopped read cannot prove execution ended.
_TERMINAL_OUTPUT = frozenset({
    OutputFailureReason.EMPTY_TEXT,
    OutputFailureReason.RESPONSE_INCOMPLETE,
    OutputFailureReason.OUTPUT_TOKEN_LIMIT,
    OutputFailureReason.STRUCTURED_JSON_INVALID,
    OutputFailureReason.STRUCTURED_NOT_OBJECT,
    OutputFailureReason.STRUCTURED_SCHEMA_MISMATCH,
})


@dataclass(frozen=True, slots=True)
class OutputAccounting:
    state: Literal["returned", "unsent", "unknown"]
    reason: str
    receipt: TerminalReceipt | None
    usage: TokenUsage | None
    publishable: bool = False


def account_output(
    plan: FrozenOutput, reservation: Reservation, outcome: GenerationResult | ProviderError,
) -> OutputAccounting:
    if reservation.attempt != plan.attempt or (
        reservation.max_tokens < plan.decision.request_tokens
        or reservation.input_bytes < plan.decision.input_bytes
    ):
        raise ValueError("Settlement does not cover the frozen request")
    error = outcome if isinstance(outcome, ProviderError) else None
    if error is not None and (error.unsent or error.rejection is not None):
        reason = error.rejection.value if error.rejection else error.code.value
        receipt = TerminalReceipt("provider_not_accepted", 0, 0, 0)
        return OutputAccounting("unsent", reason, receipt, None)
    if error is not None and error.http_refusal:
        receipt = TerminalReceipt("provider_http_refusal", 1, reservation.input_bytes, None)
        return OutputAccounting("returned", error.code.value, receipt, None)
    if error is not None and error.output_failure_reason not in _TERMINAL_OUTPUT:
        reason = "RESPONSE_TOO_LARGE" if error.response_too_large else (
            error.output_failure_reason.value if error.output_failure_reason else error.code.value
        )
        return OutputAccounting("unknown", reason, None, None)

    usage = outcome.usage
    input_tokens = usage.input_tokens if usage else None
    output_tokens = usage.output_tokens if usage else None
    tokens = None
    if input_tokens is not None and output_tokens is not None:
        tokens = input_tokens + output_tokens
    receipt = TerminalReceipt("provider_terminal", 1, reservation.input_bytes, tokens)
    decision = plan.decision
    overspent = (
        (input_tokens is not None and input_tokens > decision.input_tokens)
        or (
            output_tokens is not None
            and output_tokens > decision.output_tokens + decision.reasoning.separate_tokens
        )
    )
    if overspent:
        return OutputAccounting("returned", "USAGE_EXCEEDS_RESERVATION", receipt, usage)
    if error is not None:
        assert error.output_failure_reason is not None
        return OutputAccounting("returned", error.output_failure_reason.value, receipt, usage)
    return OutputAccounting("returned", "COMPLETE", receipt, usage, publishable=True)
