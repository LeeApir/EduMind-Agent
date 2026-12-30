"""Bind practice requests to a verified server-side output profile before dispatch."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import RowMapping

from app.core.config import ConfigurationError
from app.services.course_output import INPUT_PROFILE, _count, require_practice_output
from app.services.course_step_settlement import GrantUnavailable, check_grant
from app.services.course_step_store import document_bytes
from app.services.generation_dispatch import freeze_generation
from app.services.generation_output_policy import (
    OutputAllowance,
    OutputBlocker,
    OutputCatalog,
    OutputUnavailable,
)
from app.services.provider_gateway import (
    P0_DEFAULT_MAX_OUTPUT_TOKENS,
    ProviderError,
    ProviderErrorCode,
    ProviderGateway,
    StructuredRequest,
)
from app.services.quiz_followup_jobs import Limits, check_budget


@dataclass(frozen=True)
class PracticeOutput:
    factory: Callable[[], ProviderGateway]
    catalog: OutputCatalog
    input_profile: str
    count_input: Callable[[Mapping[str, object]], int]
    deployment_cap: int | None = None

    def __call__(self) -> ProviderGateway:
        return self.factory()

    def freeze(
        self, gateway: ProviderGateway, request: StructuredRequest, allowance: OutputAllowance,
        attempt: UUID, step: str, seconds: int, *, cap: int | None = None,
    ) -> StructuredRequest:
        frozen, _ = freeze_generation(
            gateway, request, self.catalog, allowance, attempt=attempt, step=step,
            deadline=datetime.now(timezone.utc) + timedelta(seconds=seconds),
            input_profile=self.input_profile, count_input=self.count_input,
            deployment_cap=self.deployment_cap, stage_cap=cap,
        )
        assert isinstance(frozen, StructuredRequest)
        return frozen


def prepare_output(
    factory: Callable[[], ProviderGateway], request: StructuredRequest, grant: RowMapping,
    attempt: UUID, step: str, seconds: int, *,
    limits: tuple[int, int, int] | None = None,
) -> StructuredRequest:
    if not isinstance(factory, PracticeOutput):
        return request
    check_grant(grant, calls=1, prompt_bytes=1, tokens=1)

    def remaining(counter: str, field: str, index: int) -> int | None:
        maximum = grant[field]
        if limits is not None:
            maximum = limits[index] if maximum is None else min(maximum, limits[index])
        if maximum is None:
            return None
        return max(0, maximum - grant["used_" + counter] - grant["reserved_" + counter])

    allowance = OutputAllowance(
        True, False, remaining("calls", "call_limit", 0), remaining("bytes", "byte_limit", 1),
        remaining("tokens", "token_limit", 2), None,
    )
    try:
        return factory.freeze(factory(), request, allowance, attempt, step, seconds)
    except OutputUnavailable as exc:
        if exc.blocker == OutputBlocker.AUTHORIZATION_LIMIT:
            raise GrantUnavailable("FOLLOWUP_LIMIT" if limits else "TRIAL_TOKEN_LIMIT") from exc
        raise GrantUnavailable(exc.blocker.value) from exc
    except (ConfigurationError, ProviderError, ValueError) as exc:
        raise GrantUnavailable("CAPABILITY_UNAVAILABLE") from exc


def configured_practice(factory: Callable[..., ProviderGateway]) -> PracticeOutput:
    """Require a verified route before a production practice worker can reserve dispatch."""
    try:
        profile, protocol = require_practice_output()
    except ProviderError:
        def unavailable() -> ProviderGateway:
            raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True)

        return PracticeOutput(unavailable, OutputCatalog([]), INPUT_PROFILE, _count)
    return PracticeOutput(
        lambda: factory(output_routes={protocol: profile.routes[protocol]}),
        OutputCatalog([profile.capability(protocol)]), INPUT_PROFILE, _count,
        profile.deployment_cap,
    )


def practice_budget(
    factory: Callable[[], ProviderGateway] | None, request: StructuredRequest,
    grant: RowMapping | None, limits: Limits, attempt: UUID, step: str, seconds: int,
) -> tuple[StructuredRequest, int, int]:
    if grant is None:
        raise GrantUnavailable("FOLLOWUP_AUTHORIZATION")
    check_budget(limits, grant)
    if factory is not None:
        request = prepare_output(
            factory, request, grant, attempt, step, seconds,
            limits=(limits.calls, limits.input_bytes, limits.tokens),
        )
    if plan := request.prompt.output_plan:
        size, tokens = plan.decision.input_bytes, plan.decision.request_tokens
    else:
        size = len(document_bytes({
            "messages": [{"role": m.role, "content": m.content} for m in request.prompt.messages],
            "schema": request.json_schema,
        }))
        tokens = size + (request.prompt.max_output_tokens or P0_DEFAULT_MAX_OUTPUT_TOKENS)
    check_budget(limits, grant, size=size, tokens=tokens)
    return request, size, tokens

def compact_retry(request: StructuredRequest) -> StructuredRequest:
    first, *rest = request.prompt.messages
    hint = (" Use concise wording and omit optional elaboration. Keep every required field, "
            "source, reasoning step and safety check.")
    return replace(request, prompt=replace(request.prompt, messages=(
        replace(first, content=first.content + hint), *rest,
    )))
