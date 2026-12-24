"""Former one-shot sender, used by synthetic historical fixture tests."""

import asyncio
from collections.abc import Awaitable, Callable
from copy import deepcopy
from typing import Any

from app.agents.free_course_planning import (
    PlanningOutcome,
    build_request,
    request_digest,
    snapshot_input,
    validate_response,
)
from app.agents.learning_unit_generator import StructuredResourceGateway
from app.services.free_course_snapshots import SnapshotError, canonical, digest
from app.services.provider_gateway import ProviderError, ProviderErrorCode, StructuredRequest


async def plan_once(
    gateway: StructuredResourceGateway,
    inputs: dict[str, Any],
    *,
    authorize_send: Callable[[StructuredRequest], Awaitable[None]],
    timeout_seconds: float = 120,
) -> PlanningOutcome:
    """Mandatory outer reservation hook; T014 must supply durable attempts/budget protection."""
    snapshot = snapshot_input(inputs)
    if not 0 < timeout_seconds <= 120:
        raise SnapshotError("PLANNING_TIMEOUT_INVALID")
    request = build_request(snapshot)
    identity = digest("planning-input", snapshot=snapshot)
    call_digest = request_digest(request)
    await authorize_send(request)  # Failure means zero sends; never silently bypass this hook.
    if request_digest(request) != call_digest:
        raise SnapshotError("PLANNING_REQUEST_CHANGED")
    response = None
    try:
        async with asyncio.timeout(timeout_seconds):
            result = await gateway.generate_structured(request, retry_safe=False)
        raw = dict(result.value)
        # Keep bounded invalid structural candidates for private diagnosis, not public display.
        if len(canonical(raw)) <= 16384:
            response = deepcopy(raw)
        validated = validate_response(raw, snapshot)
        return PlanningOutcome(
            "needs_clarification" if validated["needs_clarification"] else "ready",
            None,
            identity,
            call_digest,
            validated,
        )
    except ProviderError as error:
        reason = (
            "SCHEMA_INVALID"
            if error.code == ProviderErrorCode.INVALID_OUTPUT
            else "OUTCOME_UNKNOWN"
            if error.code
            in {
                ProviderErrorCode.TIMEOUT,
                ProviderErrorCode.TEMPORARILY_UNAVAILABLE,
                ProviderErrorCode.RATE_LIMITED,
            }
            else "PROVIDER_REJECTED"
        )
    except TimeoutError:
        reason = "OUTCOME_UNKNOWN"
    except (SnapshotError, TypeError, ValueError):
        reason = "SCHEMA_INVALID"
    return PlanningOutcome("failed", reason, identity, call_digest, response)
