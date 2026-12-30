"""Server-configured output limits for managed courses and their handouts."""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timezone
from os import getenv
from uuid import UUID

from app.services.course_step_settlement import check_grant
from app.services.course_step_store import document_digest
from app.services.generation_dispatch import FrozenOutput, freeze_generation
from app.services.generation_output_policy import (
    POLICY_VERSION,
    OutputAllowance,
    OutputCapability,
    OutputCatalog,
    OutputProtocol,
    OutputRoute,
    OutputUnavailable,
    ReasoningMode,
)
from app.services.provider_gateway import (
    ProviderError,
    ProviderErrorCode,
    ProviderGateway,
    TextRequest,
)

SETTING = "EDUMIND_COURSE_OUTPUT_CAPABILITIES"
INPUT_PROFILE = "utf8-wire-byte-upper-v1"


@dataclass(frozen=True)
class CourseOutput:
    catalog: OutputCatalog
    routes: dict[OutputProtocol, OutputRoute]
    binding: str
    deployment_cap: int | None = None
    responses_approval: str = ""

    def capability(self, protocol: OutputProtocol) -> OutputCapability:
        route = self.routes.get(protocol)
        if route is None:
            raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True)
        try:
            return self.catalog.lookup(route, today=datetime.now(timezone.utc).date())
        except OutputUnavailable:
            raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True) from None

    def max_output(self) -> int:
        cap = self.capability(next(iter(self.routes)))
        return min(cap.output_window, cap.parameter_ceiling,
                   self.deployment_cap or cap.output_window)

    def freeze(
        self, gateway: ProviderGateway, request: TextRequest, grant: Mapping, *,
        attempt: UUID, step: str, deadline: datetime,
    ) -> tuple[TextRequest, FrozenOutput]:
        check_grant(grant, calls=1, prompt_bytes=1, tokens=1)

        def remaining(counter: str, limit_name: str) -> int | None:
            limit = grant[limit_name]
            if limit is None:  # check_grant has already verified the product authorization.
                return None
            return limit - grant[f"used_{counter}"] - grant[f"reserved_{counter}"]

        allowance = OutputAllowance(
            True, False, remaining("calls", "call_limit"), remaining("bytes", "byte_limit"),
            remaining("tokens", "token_limit"), None,
        )
        frozen, plan = freeze_generation(
            gateway, request, self.catalog, allowance, attempt=attempt, step=step,
            deadline=deadline, input_profile=INPUT_PROFILE, count_input=_count,
            deployment_cap=self.deployment_cap,
        )
        assert isinstance(frozen, TextRequest)
        return frozen, plan


def _count(body: Mapping[str, object]) -> int:
    # This profile may only be registered where evidence bounds tokenization
    # by the entire serialized UTF-8 body as an input-token bound. Context margin is separate.
    wire = json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return len(wire.encode())


def load_course_output(setting: str = SETTING, *, account_catalog: bool = False) -> CourseOutput | None:
    """The setting is a server-only, evidence-backed deployment configuration."""
    raw = getenv(setting)
    if raw in (None, ""):
        return None
    try:
        if len(raw) > 65536:
            raise ValueError
        data = json.loads(raw)
        if (
            set(data) - {"policy", "capabilities", "deployment_cap"}
            or data["policy"] != POLICY_VERSION
        ):
            raise ValueError
        entries = []
        routes = {}
        for item in data["capabilities"]:
            route_data = item["route"]
            protocol = OutputProtocol(route_data["protocol"])
            route = OutputRoute(**{**route_data, "protocol": protocol})
            allowed = (OutputProtocol.RESPONSES, OutputProtocol.CHAT) if account_catalog else (
                OutputProtocol.RESPONSES, OutputProtocol.BETA_TOOLS
            )
            if protocol not in allowed:
                raise ValueError
            if not account_catalog:
                if protocol in routes:
                    raise ValueError
                routes[route.protocol] = route
            if (
                item.get("input_profile") != INPUT_PROFILE or "reasoning" in item
                or type(item.get("parameter_ceiling")) is not int
                or item["parameter_ceiling"] > 32768
            ):
                raise ValueError
            entries.append(OutputCapability(**{
                **item,
                "route": route,
                "verified_on": date.fromisoformat(item["verified_on"]),
                "expires_on": date.fromisoformat(item["expires_on"]),
                "reasoning": (ReasoningMode("none"),),
                "structured_modes": frozenset(item.get("structured_modes", [])),
                "response_aliases": frozenset(item.get("response_aliases", [])),
            }))
        if not entries:
            raise ValueError
        cap = data.get("deployment_cap")
        if cap is not None and (type(cap) is not int or not 1 <= cap <= 2**63 - 1):
            raise ValueError
        # Preserve the original Responses binding for existing managed courses.
        # A separately configured structured route never changes this identity.
        response = routes.get(OutputProtocol.RESPONSES)
        binding = document_digest([
            POLICY_VERSION,
            [(str(response.protocol), response.route_id, response.config_version,
              response.provider, response.endpoint, response.model)] if response else [],
        ])
        responses = [item for item in data["capabilities"]
                     if item["route"]["protocol"] == OutputProtocol.RESPONSES]
        return CourseOutput(OutputCatalog(entries), routes, binding, cap,
                            document_digest([POLICY_VERSION, responses, cap]))
    except (TypeError, AttributeError, KeyError, ValueError, RecursionError):
        raise ProviderError(ProviderErrorCode.CONFIGURATION_MISSING, unsent=True) from None


def require_course_output(protocol: OutputProtocol) -> CourseOutput:
    profile = load_course_output()
    if profile is None:
        raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True)
    profile.capability(protocol)
    return profile


def require_practice_output() -> tuple[CourseOutput, OutputProtocol]:
    transport = getenv("EDUMIND_PROVIDER_STRUCTURED_TRANSPORT", "responses_json_schema")
    selected = {
        "responses_json_schema": (OutputProtocol.RESPONSES, "json_schema"),
        "beta_tools": (OutputProtocol.BETA_TOOLS, "tool_schema"),
    }.get(transport)
    if selected is None:
        raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True)
    protocol, mode = selected
    profile = require_course_output(protocol)
    if getenv("EDUMIND_DEMO_QUIZ_OUTPUT_CAPABILITIES") is not None:
        # Local companion keeps original text capability and approval digests intact.
        # Practice may use independently verified structured evidence on the same route.
        verified = load_course_output("EDUMIND_DEMO_QUIZ_OUTPUT_CAPABILITIES")
        if (
            protocol != OutputProtocol.RESPONSES or not verified
            or verified.routes != profile.routes
        ):
            raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True)
        profile = verified
    if mode not in profile.capability(protocol).structured_modes:
        raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True)
    return profile, protocol


def approved_course_output(progress: dict, *, required: bool = False) -> CourseOutput | None:
    binding = progress.get("generation_output_binding")
    if binding is None:
        if required:
            raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True)
        return None
    output = require_course_output(OutputProtocol.RESPONSES)
    if output.binding != binding:
        raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True)
    return output
