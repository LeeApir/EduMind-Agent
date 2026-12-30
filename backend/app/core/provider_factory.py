"""Server-only composition root for configured Provider Gateway calls."""

from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from os import getenv

import httpx

from app.core.config import ConfigurationError, ProviderSettings, get_provider_settings
from app.core.product_mode import catalog_only
from app.core.provider_target import (
    ApprovedTarget,
    ProviderTargetGuard,
    TargetValidationError,
    target_policy_from_environment,
)
from app.core.temporary_credentials import TemporaryCredentialRegistry
from app.services.generation_output_policy import OutputProtocol, OutputRoute
from app.services.provider_connection_dispatch import (
    AttemptAuthorizer,
    ConnectionOperation,
    DispatchRequest,
)
from app.services.provider_connections import ProviderConnectionStore
from app.services.provider_gateway import (
    ProviderAdapter,
    ProviderError,
    ProviderErrorCode,
    ProviderGateway,
)


def build_server_provider_gateway(
    adapter_factory: Callable[[ProviderSettings, ProviderTargetGuard], ProviderAdapter],
) -> ProviderGateway:
    """Reject unsafe targets before handing credentials to a network adapter."""
    if catalog_only():
        raise ProviderError(ProviderErrorCode.CONFIGURATION_MISSING)
    try:
        settings = get_provider_settings()
    except ConfigurationError:
        raise ProviderError(ProviderErrorCode.CONFIGURATION_MISSING) from None
    try:
        guard = ProviderTargetGuard(settings.base_url, target_policy_from_environment())
        guard.approve_base()
    except TargetValidationError:
        raise ProviderError(ProviderErrorCode.INVALID_TARGET) from None
    return ProviderGateway(adapter_factory(settings, guard))


def build_default_provider_gateway(
    *, output_routes: Mapping[OutputProtocol, OutputRoute] | None = None,
) -> ProviderGateway:
    """Compose the one configured P0 network adapter behind the neutral Gateway."""
    if output_routes is None:
        return build_server_provider_gateway(configured_provider_adapter)
    return build_server_provider_gateway(
        lambda settings, guard: configured_provider_adapter(
            settings, guard, output_routes=output_routes,
        ),
    )


def configured_provider_adapter(
    settings: ProviderSettings,
    guard: ProviderTargetGuard,
    *,
    reasoning_effort: str = "none",
    output_routes: Mapping[OutputProtocol, OutputRoute] | None = None,
) -> ProviderAdapter:
    from app.services.deepseek_responses import DeepSeekResponsesAdapter

    mode = getenv("EDUMIND_PROVIDER_STRUCTURED_TRANSPORT", "responses_json_schema")
    routes = output_routes or {}
    if mode == "responses_json_schema":
        return DeepSeekResponsesAdapter(
            settings, guard, reasoning_effort=reasoning_effort,
            output_route=routes.get(OutputProtocol.RESPONSES),
        )
    if mode == "beta_tools":
        if reasoning_effort != "none":
            raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE)
        from app.services.deepseek_beta_tools import DeepSeekBetaToolsAdapter

        return DeepSeekBetaToolsAdapter(
            settings, guard, responses_route=routes.get(OutputProtocol.RESPONSES),
            beta_route=routes.get(OutputProtocol.BETA_TOOLS),
        )
    raise ProviderError(ProviderErrorCode.CONFIGURATION_MISSING)


@asynccontextmanager
async def build_connection_provider_gateway(
    store: ProviderConnectionStore,
    request: DispatchRequest,
    authorize_attempt: AttemptAuthorizer,
    *,
    registry: TemporaryCredentialRegistry | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    target_observer: Callable[[ApprovedTarget], None] | None = None,
) -> AsyncIterator[ProviderGateway]:
    """Only an explicitly selected and budget-authorized route gets credentials."""
    from app.services.anthropic import AnthropicAdapter
    from app.services.gemini import GeminiAdapter
    from app.services.ollama import OllamaAdapter
    from app.services.openai_compatible import OpenAICompatibleAdapter
    from app.services.spark import SparkAdapter

    operation = ConnectionOperation(
        store, request, authorize_attempt, transport=transport, target_observer=target_observer
    )
    async with operation.activate(registry):
        adapter: ProviderAdapter
        if operation.provider_type == "anthropic":
            adapter = AnthropicAdapter(operation)
        elif operation.provider_type == "gemini":
            adapter = GeminiAdapter(operation)
        elif operation.provider_type == "spark":
            adapter = SparkAdapter(operation)
        elif operation.provider_type == "ollama":
            adapter = OllamaAdapter(operation)
        else:
            adapter = OpenAICompatibleAdapter(operation)
        yield ProviderGateway(adapter)
