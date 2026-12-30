"""Pinned Chat Completions transport for the account-owned fixed text probe."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from types import SimpleNamespace

import httpx

from app.core.config import ProviderSettings
from app.core.provider_target import ProviderTargetGuard, TargetValidationError
from app.services.provider_connection_dispatch import HTTP_TIMEOUT, wire_target
from app.services.provider_gateway import ProviderError, ProviderErrorCode


@dataclass
class AccountChatProbe:
    settings: ProviderSettings = field(repr=False)
    guard: ProviderTargetGuard
    transport: httpx.AsyncBaseTransport | None = field(default=None, repr=False)
    capability: object | None = None
    provider_type = "openai-compatible"
    _used: bool = field(default=False, init=False)

    @property
    def output_base_url(self):
        return self.guard.base_url

    @property
    def request(self):
        if self.capability is not None:
            cap = self.capability
            return SimpleNamespace(
                purpose="generation",
                route=SimpleNamespace(connection_id=cap.route.route_id, config_version=cap.route.config_version,
                                      model_id=self.settings.model),
                capabilities=SimpleNamespace(output_token_parameter=cap.output_parameter, thinking_enabled=False,
                                             structured_output="json_schema" in cap.structured_modes,
                                             structured_transport="json_schema", schema_profile="full-v1"),
            )
        return SimpleNamespace(
            route=SimpleNamespace(model_id=self.settings.model),
            capabilities=SimpleNamespace(output_token_parameter="max_tokens", thinking_enabled=None),
        )

    def _check(self):
        # Lifetime and current binding are checked by the account route before it
        # starts the single gateway call while holding the account write lock.
        return None

    @asynccontextmanager
    async def send(self, body, *, output_plan=None):
        if self._used:
            raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True)
        self._used = True
        if self.capability is not None:
            if output_plan is None or output_plan.decision.capability != self.capability:
                raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True)
            output_plan.remaining()
        try:
            target = await asyncio.to_thread(self.guard.approve_base)
        except TargetValidationError:
            raise ProviderError(ProviderErrorCode.INVALID_TARGET, unsent=True) from None
        endpoint, host = wire_target(target)
        try:
            async with httpx.AsyncClient(
                transport=self.transport, trust_env=False, follow_redirects=False, timeout=HTTP_TIMEOUT
            ) as client:
                request = client.build_request(
                    "POST", endpoint, json=body,
                    headers={"Host": host, "Authorization": f"Bearer {self.settings.api_key}",
                             "Accept": "application/json"},
                )
                request.extensions["sni_hostname"] = target.hostname
                try:
                    response = await client.send(request, stream=True, follow_redirects=False)
                    try:
                        yield response
                    finally:
                        await response.aclose()
                finally:
                    request.headers.pop("Authorization", None)
        except httpx.TimeoutException:
            raise ProviderError(ProviderErrorCode.TIMEOUT) from None
        except httpx.RequestError:
            raise ProviderError(ProviderErrorCode.TEMPORARILY_UNAVAILABLE) from None
