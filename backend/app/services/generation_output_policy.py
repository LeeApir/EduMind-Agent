"""Server-owned model capability snapshots and one-attempt output limits."""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from urllib.parse import urlsplit, urlunsplit

POLICY_VERSION = "generation-output-v1"
LEGACY_PARAMETER_MAX = 32768
_MICROS_RATE_UNIT = 1_000_000
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,159}")


class OutputBlocker(StrEnum):
    CAPABILITY_UNAVAILABLE = "CAPABILITY_UNAVAILABLE"
    CONTEXT_LIMIT = "CONTEXT_LIMIT"
    OUTPUT_LIMIT = "OUTPUT_LIMIT"
    NOT_AUTHORIZED = "NOT_AUTHORIZED"
    AWAITING_SETTLEMENT = "AWAITING_SETTLEMENT"
    AUTHORIZATION_LIMIT = "AUTHORIZATION_LIMIT"


class OutputUnavailable(ValueError):
    def __init__(self, blocker: OutputBlocker) -> None:
        super().__init__(blocker.value)
        self.blocker = blocker


class OutputProtocol(StrEnum):
    RESPONSES = "responses"
    CHAT = "chat"
    BETA_TOOLS = "beta_tools"


_OUTPUT_PARAMETERS = {
    OutputProtocol.RESPONSES: frozenset({"max_output_tokens"}),
    OutputProtocol.CHAT: frozenset({"max_tokens", "max_completion_tokens"}),
    OutputProtocol.BETA_TOOLS: frozenset({"max_tokens"}),
}
_STRUCTURED_MODES = {
    OutputProtocol.RESPONSES: frozenset({"json_schema"}),
    OutputProtocol.CHAT: frozenset({"json_schema", "json_object", "text_json"}),
    OutputProtocol.BETA_TOOLS: frozenset({"tool_schema"}),
}


def _identifier(value: str) -> None:
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise ValueError("Invalid generation identifier")


def _integer(value: int, *, minimum: int = 0) -> None:
    if type(value) is not int or not minimum <= value <= 2**63 - 1:
        raise ValueError("Invalid generation limit")


def canonical_output_endpoint(endpoint: str) -> str:
    """Exact HTTP route identity. It never replaces the network target guard."""
    try:
        if any(ord(c) <= 32 or ord(c) >= 127 or c == "\\" for c in endpoint):
            raise ValueError
        parsed = urlsplit(endpoint)
        if (
            parsed.scheme not in {"https", "http"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or "?" in endpoint
            or "#" in endpoint
            or not parsed.path.startswith("/")
        ):
            raise ValueError
        port = parsed.port
        if port == 0:
            raise ValueError
        host = parsed.hostname.lower().rstrip(".")
        if not host or "%" in host:
            raise ValueError
        authority = f"[{host}]" if ":" in host else host
        if port is not None and port != (443 if parsed.scheme == "https" else 80):
            authority += f":{port}"
        return urlunsplit((parsed.scheme, authority, parsed.path, "", ""))
    except (TypeError, ValueError):
        raise ValueError("Invalid generation endpoint") from None


@dataclass(frozen=True, slots=True)
class OutputRoute:
    # The server owns the route ID and bumps config_version if its credential/group changes.
    route_id: str
    config_version: str
    provider: str
    endpoint: str
    model: str
    protocol: OutputProtocol

    def __post_init__(self) -> None:
        for value in (self.route_id, self.config_version, self.provider, self.model):
            _identifier(value)
        if not isinstance(self.protocol, OutputProtocol):
            raise ValueError("Invalid generation protocol")
        object.__setattr__(self, "endpoint", canonical_output_endpoint(self.endpoint))


@dataclass(frozen=True, slots=True)
class ReasoningMode:
    name: str
    # Zero means disabled or included in the wire output parameter. A separate
    # bound also consumes context and must be enforced by the selected adapter.
    separate_tokens: int = 0

    def __post_init__(self) -> None:
        _identifier(self.name)
        _integer(self.separate_tokens)


@dataclass(frozen=True, slots=True)
class TokenPrice:
    version: str
    input_micros_per_million: int
    output_micros_per_million: int
    # A separately bounded reasoning mode needs an explicitly verified rate.
    separate_reasoning_micros_per_million: int | None = None

    def __post_init__(self) -> None:
        _identifier(self.version)
        _integer(self.input_micros_per_million)
        _integer(self.output_micros_per_million)
        if self.separate_reasoning_micros_per_million is not None:
            _integer(self.separate_reasoning_micros_per_million)


@dataclass(frozen=True, slots=True)
class OutputCapability:
    route: OutputRoute
    version: str
    evidence: str
    verified_on: date
    expires_on: date
    input_profile: str
    input_window: int
    # None is an explicit verified independent input/output window.
    shared_context: int | None
    context_margin: int
    output_window: int
    output_parameter: str
    parameter_ceiling: int
    reasoning: tuple[ReasoningMode, ...]
    structured_modes: frozenset[str] = frozenset()
    response_aliases: frozenset[str] = frozenset()
    streaming: bool = False
    vision: bool = False
    price: TokenPrice | None = None

    def __post_init__(self) -> None:
        for value in (self.version, self.evidence, self.input_profile):
            _identifier(value)
        for value in (self.input_window, self.output_window, self.parameter_ceiling):
            _integer(value, minimum=1)
        _integer(self.context_margin)
        if self.shared_context is not None:
            _integer(self.shared_context, minimum=1)
        if (
            not isinstance(self.route, OutputRoute)
            or type(self.verified_on) is not date
            or type(self.expires_on) is not date
            or self.verified_on > self.expires_on
            or self.output_parameter not in _OUTPUT_PARAMETERS[self.route.protocol]
            or type(self.structured_modes) is not frozenset
            or not self.structured_modes <= _STRUCTURED_MODES[self.route.protocol]
            or type(self.response_aliases) is not frozenset
            or type(self.reasoning) is not tuple
            or not self.reasoning
            or not all(isinstance(mode, ReasoningMode) for mode in self.reasoning)
            or len({mode.name for mode in self.reasoning}) != len(self.reasoning)
            or self.route.model in self.response_aliases
            or type(self.streaming) is not bool
            or type(self.vision) is not bool
            or (self.price is not None and not isinstance(self.price, TokenPrice))
        ):
            raise ValueError("Invalid generation capability")
        for alias in self.response_aliases:
            _identifier(alias)

    def accepts_model(self, response_model: str) -> bool:
        return response_model == self.route.model or response_model in self.response_aliases


class OutputCatalog:
    """Explicit allowlist from server configuration, with no inferred model defaults."""

    def __init__(self, entries: Iterable[OutputCapability]) -> None:
        self._entries: dict[OutputRoute, OutputCapability] = {}
        for entry in entries:
            if entry.route in self._entries:
                raise ValueError("Conflicting generation capability")
            self._entries[entry.route] = entry

    def matching_channel(self, *, provider: str, endpoint: str, model: str,
                         protocol: OutputProtocol, today: date) -> OutputCapability:
        """Use evidence for the exact channel; UUID and credential consent bind separately."""
        matches = [cap for route, cap in self._entries.items()
                   if (route.provider, route.endpoint, route.model, route.protocol)
                   == (provider, endpoint, model, protocol) and cap.verified_on <= today <= cap.expires_on]
        if len(matches) != 1:
            raise OutputUnavailable(OutputBlocker.CAPABILITY_UNAVAILABLE)
        return matches[0]

    def lookup(self, route: OutputRoute, *, today: date) -> OutputCapability:
        entry = self._entries.get(route)
        if entry is None or not entry.verified_on <= today <= entry.expires_on:
            raise OutputUnavailable(OutputBlocker.CAPABILITY_UNAVAILABLE)
        return entry


@dataclass(frozen=True, slots=True)
class OutputAllowance:
    """Remaining balances after other reservations, as resolved by the owning worker."""

    authorized: bool
    awaiting_settlement: bool
    calls: int | None
    input_bytes: int | None
    total_tokens: int | None
    cost_micros: int | None

    def __post_init__(self) -> None:
        if type(self.authorized) is not bool or type(self.awaiting_settlement) is not bool:
            raise ValueError("Invalid generation authorization")
        # None must be supplied explicitly for an already authorized unmetered dimension.
        for value in (self.calls, self.input_bytes, self.total_tokens, self.cost_micros):
            if value is not None:
                _integer(value)


@dataclass(frozen=True, slots=True)
class OutputDecision:
    capability: OutputCapability
    reasoning: ReasoningMode
    structured_mode: str | None
    input_tokens: int
    input_bytes: int
    upper_limit: int
    output_tokens: int
    cost_micros: int | None
    limiting_sources: tuple[str, ...]

    @property
    def request_tokens(self) -> int:
        return self.input_tokens + self.reasoning.separate_tokens + self.output_tokens


def _price_allowance(
    price: TokenPrice | None, input_tokens: int, separate_tokens: int, funds: int | None,
) -> tuple[int | None, int | None, int | None]:
    if price is None or (separate_tokens and price.separate_reasoning_micros_per_million is None):
        if funds is not None:
            raise OutputUnavailable(OutputBlocker.CAPABILITY_UNAVAILABLE)
        return None, None, None
    unit = price.output_micros_per_million
    fixed = input_tokens * price.input_micros_per_million + (
        separate_tokens * (price.separate_reasoning_micros_per_million or 0)
    )
    if funds is None:
        return None, fixed, unit
    remaining = funds * _MICROS_RATE_UNIT - fixed
    if remaining < 0:
        raise OutputUnavailable(OutputBlocker.AUTHORIZATION_LIMIT)
    return (remaining // unit if unit else None), fixed, unit


def resolve_output(
    capability: OutputCapability,
    allowance: OutputAllowance,
    *,
    input_profile: str,
    input_tokens: int,
    input_bytes: int,
    reasoning_mode: str,
    structured_mode: str | None = None,
    streaming: bool = False,
    images: bool = False,
    adapter_ceiling: int = LEGACY_PARAMETER_MAX,
    deployment_cap: int | None = None,
    stage_cap: int | None = None,
    requested: int | None = None,
    minimum: int = 1,
) -> OutputDecision:
    """Compute U and L for a measured request with already resolved authority."""
    _integer(input_tokens)
    _integer(input_bytes, minimum=1)
    _integer(adapter_ceiling, minimum=1)
    _integer(minimum, minimum=1)
    for cap in (deployment_cap, stage_cap, requested):
        if cap is not None:
            _integer(cap, minimum=1)
    if not allowance.authorized:
        raise OutputUnavailable(OutputBlocker.NOT_AUTHORIZED)
    if allowance.awaiting_settlement:
        raise OutputUnavailable(OutputBlocker.AWAITING_SETTLEMENT)
    if allowance.calls == 0 or (
        allowance.input_bytes is not None and input_bytes > allowance.input_bytes
    ):
        raise OutputUnavailable(OutputBlocker.AUTHORIZATION_LIMIT)

    reasoning = next((mode for mode in capability.reasoning if mode.name == reasoning_mode), None)
    if (
        reasoning is None
        or input_profile != capability.input_profile
        or (structured_mode is not None and structured_mode not in capability.structured_modes)
        or (streaming and not capability.streaming)
        or (images and not capability.vision)
    ):
        raise OutputUnavailable(OutputBlocker.CAPABILITY_UNAVAILABLE)

    extra = reasoning.separate_tokens
    if input_tokens + capability.context_margin > capability.input_window:
        raise OutputUnavailable(OutputBlocker.CONTEXT_LIMIT)
    caps = {
        "model_output": capability.output_window - extra,
        "protocol": min(capability.parameter_ceiling, adapter_ceiling),
    }
    if capability.shared_context is not None:
        caps["context"] = (
            capability.shared_context - input_tokens - capability.context_margin - extra
        )
    if deployment_cap is not None:
        caps["deployment"] = deployment_cap
    if stage_cap is not None:
        caps["stage"] = stage_cap
    if allowance.total_tokens is not None:
        caps["token_allowance"] = allowance.total_tokens - input_tokens - extra
    affordable, fixed, unit = _price_allowance(
        capability.price, input_tokens, extra, allowance.cost_micros,
    )
    if affordable is not None:
        caps["cost_allowance"] = affordable

    upper = min(caps.values())
    limiting = tuple(source for source, limit in caps.items() if limit == upper)
    output = min(upper, requested) if requested is not None else upper
    if output < minimum:
        blocker = OutputBlocker.OUTPUT_LIMIT
        if "context" in limiting:
            blocker = OutputBlocker.CONTEXT_LIMIT
        elif set(limiting) & {"token_allowance", "cost_allowance"}:
            blocker = OutputBlocker.AUTHORIZATION_LIMIT
        raise OutputUnavailable(blocker)
    if output < upper:
        limiting = ("requested",)
    cost = None
    if fixed is not None and unit is not None:
        cost = (fixed + output * unit + _MICROS_RATE_UNIT - 1) // _MICROS_RATE_UNIT
    return OutputDecision(
        capability, reasoning, structured_mode, input_tokens, input_bytes, upper, output, cost,
        limiting,
    )
