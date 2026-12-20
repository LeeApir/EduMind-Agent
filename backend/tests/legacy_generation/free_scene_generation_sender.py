"""Former one-shot sender, used by synthetic historical fixture tests."""

import asyncio
from collections.abc import Awaitable, Callable
from copy import deepcopy
from typing import Any

from app.agents.free_course_planning import request_digest
from app.agents.free_scene_generation import (
    SceneOutcome,
    build_request,
    snapshot_input,
    validate_response,
)
from app.agents.learning_unit_generator import StructuredResourceGateway
from app.services.free_course_snapshots import SnapshotError, canonical, digest
from app.services.provider_gateway import ProviderError, ProviderErrorCode, StructuredRequest


async def generate_once(
    gateway: StructuredResourceGateway,
    inputs: dict[str, Any],
    *,
    authorize_send: Callable[[StructuredRequest], Awaitable[None]],
    timeout_seconds: float = 120,
) -> SceneOutcome:
    snapshot = snapshot_input(inputs)
    if not 0 < timeout_seconds <= 120:
        raise SnapshotError("SCENE_TIMEOUT_INVALID")
    request = build_request(snapshot)
    identity = digest("scene-generation-input", snapshot=snapshot)
    call_digest = request_digest(request)
    await authorize_send(request)  # Mandatory outer durable attempt/token/cost reservation in T014.
    if request_digest(request) != call_digest:
        raise SnapshotError("SCENE_REQUEST_CHANGED")
    response = None
    usage = None
    try:
        async with asyncio.timeout(timeout_seconds):
            result = await gateway.generate_structured(request, retry_safe=False)
        if result.usage is not None:
            usage = dict(
                input_tokens=result.usage.input_tokens, output_tokens=result.usage.output_tokens
            )
        raw = dict(result.value)
        if len(canonical(raw)) <= 65536:
            response = deepcopy(raw)
        value = validate_response(raw, snapshot)
        return SceneOutcome("candidate", None, identity, call_digest, value, usage)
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
    return SceneOutcome("failed", reason, identity, call_digest, response, usage)
