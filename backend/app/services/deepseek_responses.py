"""DeepSeek Responses API adapter for the server-configured P0 model."""

import hashlib
import ipaddress
import json
import math
from collections.abc import AsyncIterator, Mapping
from dataclasses import replace
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from jsonschema.exceptions import SchemaError, ValidationError  # type: ignore[import-untyped]

from app.core.config import ProviderSettings
from app.core.provider_target import ApprovedTarget, ProviderTargetGuard, TargetValidationError
from app.services.generation_dispatch import FrozenOutput, OutputWire, output_endpoint
from app.services.generation_output_policy import OutputProtocol, OutputRoute
from app.services.provider_gateway import (
    P0_DEFAULT_MAX_OUTPUT_TOKENS,
    JsonExtraDataKind,
    JsonSyntaxReason,
    OutputFailureReason,
    OutputTextCounts,
    ProviderError,
    ProviderErrorCode,
    RejectionEvidence,
    StructuredRequest,
    StructuredResult,
    TextDelta,
    TextRequest,
    TextResult,
    TokenUsage,
    TransportAudit,
)

_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_MAX_SSE_FRAME_BYTES = 1024 * 1024
_TIMEOUT = httpx.Timeout(connect=5.0, read=60.0, write=10.0, pool=5.0)


def _json_syntax_reason(cause: ValueError | UnicodeError) -> JsonSyntaxReason:
    if not isinstance(cause, json.JSONDecodeError):
        return JsonSyntaxReason.OTHER
    # Map only CPython's fixed parser messages, never forward cause.doc/msg/pos.
    for prefix, reason in (
        ("Invalid \\escape", JsonSyntaxReason.INVALID_ESCAPE),
        ("Invalid \\uXXXX escape", JsonSyntaxReason.INVALID_ESCAPE),
        ("Invalid control character", JsonSyntaxReason.UNESCAPED_CONTROL_CHARACTER),
        ("Unterminated string", JsonSyntaxReason.UNTERMINATED_STRING),
        ("Expecting ',' delimiter", JsonSyntaxReason.EXPECTED_DELIMITER),
        ("Expecting ':' delimiter", JsonSyntaxReason.EXPECTED_DELIMITER),
        ("Expecting property name", JsonSyntaxReason.EXPECTED_PROPERTY_NAME),
        ("Expecting value", JsonSyntaxReason.EXPECTED_VALUE),
        ("Extra data", JsonSyntaxReason.EXTRA_DATA),
    ):
        if cause.msg.startswith(prefix):
            return reason
    return JsonSyntaxReason.OTHER


def _json_extra_data_kind(cause: ValueError | UnicodeError) -> JsonExtraDataKind | None:
    """Inspect a rejected suffix only; never recover or publish a partial JSON value."""
    if not isinstance(cause, json.JSONDecodeError) or cause.msg != "Extra data":
        return None
    suffix = cause.doc[cause.pos :].strip()
    if suffix.startswith("```"):
        return JsonExtraDataKind.MARKDOWN_FENCE_SUFFIX
    try:
        json.loads(suffix)
    except (ValueError, RecursionError):
        return (
            JsonExtraDataKind.JSON_LIKE_SUFFIX
            if suffix.startswith(("{", "["))
            else JsonExtraDataKind.OTHER_SUFFIX
        )
    return JsonExtraDataKind.JSON_VALUE_SUFFIX


_IGNORED_STREAM_EVENTS = frozenset(
    {
        "response.created",
        "response.in_progress",
        "response.output_item.added",
        "response.output_item.done",
        "response.content_part.added",
        "response.content_part.done",
        "response.reasoning_text.delta",
        "response.reasoning_text.done",
        "response.output_text.done",
        "response.function_call_arguments.delta",
        "response.function_call_arguments.done",
        "response.custom_tool_call_input.delta",
        "response.custom_tool_call_input.done",
    }
)


def _retry_after_seconds(raw: str | None) -> float | None:
    if raw is None:
        return None
    try:
        seconds = float(raw)
    except ValueError:
        try:
            date = parsedate_to_datetime(raw)
        except (TypeError, ValueError):
            return None
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        seconds = max(0.0, (date - datetime.now(timezone.utc)).total_seconds())
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


async def _check_stream_status(response: httpx.Response) -> None:
    evidence = None
    if response.status_code == 429:
        # Only explicit machine codes are evidence. Do not store vendor messages.
        raw = bytearray()
        try:
            async for chunk in response.aiter_bytes():
                if len(raw) + len(chunk) > 8192:
                    break
                raw.extend(chunk)
            else:
                payload = json.loads(raw)
                reason = payload.get("error", {}).get("code")
                if reason in ("insufficient_quota", "insufficient_balance"):
                    evidence = RejectionEvidence.BALANCE
                elif reason == "rate_limit_exceeded":
                    evidence = RejectionEvidence.RATE_LIMIT
        except (ValueError, AttributeError, RecursionError, httpx.HTTPError):
            pass
    _check_status(response, evidence)


def _check_status(response: httpx.Response, evidence: RejectionEvidence | None = None) -> None:
    status = response.status_code
    if status in {401, 403}:
        raise ProviderError(ProviderErrorCode.AUTHENTICATION_FAILED, http_refusal=True)
    if response.is_redirect:
        raise ProviderError(ProviderErrorCode.INVALID_TARGET)
    if status == 429:
        raise ProviderError(
            ProviderErrorCode.RATE_LIMITED,
            rejection=evidence,
            http_refusal=True,
            retry_after_seconds=_retry_after_seconds(response.headers.get("Retry-After")),
        )
    if status in {408, 504}:
        raise ProviderError(ProviderErrorCode.TIMEOUT)
    if 400 <= status < 500 or status == 501:
        raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE)
    if not response.is_success:
        raise ProviderError(ProviderErrorCode.TEMPORARILY_UNAVAILABLE)


def _wire_target(target: ApprovedTarget) -> tuple[str, str]:
    parsed = urlsplit(target.url)
    address = ipaddress.ip_address(target.connect_ip)
    ip_host = f"[{address}]" if address.version == 6 else str(address)
    endpoint = urlunsplit(
        (
            parsed.scheme,
            f"{ip_host}:{target.port}",
            parsed.path.rstrip("/") + "/responses",
            "",
            "",
        )
    )
    original = ipaddress.ip_address(target.hostname) if ":" in target.hostname else None
    host = f"[{original}]" if original is not None else target.hostname
    default_port = 443 if parsed.scheme == "https" else 80
    host_header = host if target.port == default_port else f"{host}:{target.port}"
    return endpoint, host_header


def _request_body(request: TextRequest, *, reasoning_effort: str = "none") -> dict[str, object]:
    if reasoning_effort not in {"none", "low", "high", "max"}:
        raise ProviderError(ProviderErrorCode.CONFIGURATION_MISSING)
    body: dict[str, object] = {
        "input": [
            {"role": message.role, "content": message.content} for message in request.messages
        ],
        "stream": False,
        # Server composition must explicitly opt in; existing P0 defaults stay non-thinking.
        "reasoning": {"effort": reasoning_effort},
        "max_output_tokens": (
            request.max_output_tokens
            if request.max_output_tokens is not None
            else P0_DEFAULT_MAX_OUTPUT_TOKENS
        ),
    }
    if request.temperature is not None:
        body["temperature"] = request.temperature
    return body


def _reject_external_schema_refs(value: object) -> None:
    """Prevent local result validation from resolving an external schema."""
    if isinstance(value, dict):
        for key, child in value.items():
            if key in {"$id", "$dynamicRef", "$recursiveRef"} or (
                key == "$ref" and (not isinstance(child, str) or not child.startswith("#/"))
            ):
                raise ProviderError(ProviderErrorCode.INVALID_OUTPUT)
            _reject_external_schema_refs(child)
    elif isinstance(value, list):
        for child in value:
            _reject_external_schema_refs(child)


def _usage(payload: Mapping[str, object]) -> TokenUsage | None:
    raw = payload.get("usage")
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ProviderError(ProviderErrorCode.INVALID_OUTPUT)

    def count(name: str) -> int | None:
        value = raw.get(name)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ProviderError(ProviderErrorCode.INVALID_OUTPUT)
        return int(value)

    return TokenUsage(input_tokens=count("input_tokens"), output_tokens=count("output_tokens"))


def _result(payload: object) -> TextResult:
    if not isinstance(payload, dict):
        raise ProviderError(ProviderErrorCode.INVALID_OUTPUT)
    if payload.get("status") != "completed":
        if payload.get("status") == "incomplete":
            details = payload.get("incomplete_details")
            token_limit = isinstance(details, dict) and details.get("reason") == "max_output_tokens"
            raise ProviderError(
                ProviderErrorCode.INVALID_OUTPUT,
                output_failure_reason=(
                    OutputFailureReason.OUTPUT_TOKEN_LIMIT
                    if token_limit
                    else OutputFailureReason.RESPONSE_INCOMPLETE
                ),
                usage=_usage(payload),
            )
        raise ProviderError(ProviderErrorCode.INVALID_OUTPUT)
    model = payload.get("model")
    output = payload.get("output")
    if not isinstance(model, str) or not model or not isinstance(output, list):
        raise ProviderError(ProviderErrorCode.INVALID_OUTPUT)

    parts: list[str] = []
    message_count = 0
    for item in output:
        if not isinstance(item, dict):
            raise ProviderError(ProviderErrorCode.INVALID_OUTPUT)
        if item.get("type") != "message":
            continue
        if item.get("status") != "completed" or item.get("role") != "assistant":
            raise ProviderError(ProviderErrorCode.INVALID_OUTPUT)
        message_count += 1
        content = item.get("content")
        if not isinstance(content, list):
            raise ProviderError(ProviderErrorCode.INVALID_OUTPUT)
        for part in content:
            if not isinstance(part, dict):
                raise ProviderError(ProviderErrorCode.INVALID_OUTPUT)
            if part.get("type") != "output_text" or not isinstance(part.get("text"), str):
                raise ProviderError(ProviderErrorCode.INVALID_OUTPUT)
            parts.append(part["text"])
    text = "".join(parts)
    if not text:
        raise ProviderError(
            ProviderErrorCode.INVALID_OUTPUT,
            output_failure_reason=OutputFailureReason.EMPTY_TEXT,
            usage=_usage(payload),
        )
    return TextResult(
        text=text,
        model_id=model,
        usage=_usage(payload),
        output_text_counts=OutputTextCounts(message_count, len(parts)),
    )


async def _sse_data(chunks: AsyncIterator[bytes]) -> AsyncIterator[str]:
    """Assemble UTF-8 SSE data fields across arbitrary byte boundaries."""
    line = bytearray()
    data_lines: list[str] = []
    frame_size = 0
    after_cr = False
    async for chunk in chunks:
        for byte in chunk:
            if byte == 10 and after_cr:
                after_cr = False
                continue
            if byte in (10, 13):
                after_cr = byte == 13
                try:
                    text = line.decode("utf-8")
                except UnicodeError:
                    raise ProviderError(ProviderErrorCode.INVALID_OUTPUT) from None
                line.clear()
                if not text:
                    if data_lines:
                        yield "\n".join(data_lines)
                        data_lines.clear()
                        frame_size = 0
                elif not text.startswith(":"):
                    field, separator, value = text.partition(":")
                    if field == "data":
                        data_lines.append(
                            value[1:] if separator and value.startswith(" ") else value
                        )
                        frame_size += len(text.encode("utf-8"))
                        if frame_size > _MAX_SSE_FRAME_BYTES:
                            raise ProviderError(ProviderErrorCode.INVALID_OUTPUT)
                continue
            after_cr = False
            line.append(byte)
            if len(line) + frame_size > _MAX_SSE_FRAME_BYTES:
                raise ProviderError(ProviderErrorCode.INVALID_OUTPUT)
    if line or data_lines:
        raise ProviderError(ProviderErrorCode.INVALID_OUTPUT)


def _stream_event(data: str) -> tuple[str | None, ProviderErrorCode | None, bool]:
    try:
        payload = json.loads(data)
    except (UnicodeError, ValueError):
        raise ProviderError(ProviderErrorCode.INVALID_OUTPUT) from None
    if not isinstance(payload, dict) or not isinstance(payload.get("type"), str):
        raise ProviderError(ProviderErrorCode.INVALID_OUTPUT)
    event_type = payload["type"]
    if event_type == "response.output_text.delta":
        delta = payload.get("delta")
        if not isinstance(delta, str):
            raise ProviderError(ProviderErrorCode.INVALID_OUTPUT)
        return delta or None, None, False
    if event_type == "response.completed":
        response = payload.get("response")
        if not isinstance(response, dict) or response.get("status") != "completed":
            raise ProviderError(ProviderErrorCode.INVALID_OUTPUT)
        return None, None, True
    if event_type == "response.incomplete":
        return None, ProviderErrorCode.INVALID_OUTPUT, True
    if event_type == "response.failed":
        return None, ProviderErrorCode.TEMPORARILY_UNAVAILABLE, True
    if event_type in _IGNORED_STREAM_EVENTS:
        return None, None, False
    raise ProviderError(ProviderErrorCode.INVALID_OUTPUT)


class DeepSeekResponsesAdapter:
    """One-attempt DeepSeek adapter with pinned IP and semantic Responses SSE."""

    def __init__(
        self,
        settings: ProviderSettings,
        guard: ProviderTargetGuard,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        reasoning_effort: str = "none",
        output_route: OutputRoute | None = None,
    ) -> None:
        if reasoning_effort not in {"none", "low", "high", "max"}:
            raise ProviderError(ProviderErrorCode.CONFIGURATION_MISSING)
        self._settings = settings
        self._guard = guard
        self._transport = transport
        self._reasoning_effort = reasoning_effort
        self._output_route = output_route

    def _target(self) -> tuple[ApprovedTarget, str, dict[str, str]]:
        try:
            target = self._guard.approve_base()
        except TargetValidationError:
            raise ProviderError(ProviderErrorCode.INVALID_TARGET) from None
        url, host_header = _wire_target(target)
        return (
            target,
            url,
            {
                "Authorization": f"Bearer {self._settings.api_key}",
                "Host": host_header,
            },
        )

    def _output_wire(self, body: dict[str, object], base_url: str) -> OutputWire:
        route = self._output_route
        if (
            route is None or route.protocol is not OutputProtocol.RESPONSES
            or route.endpoint != output_endpoint(base_url, "/responses")
            or route.model != self._settings.model
        ):
            raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True)
        return OutputWire(
            route, "max_output_tokens", self._reasoning_effort,
            "json_schema" if "text" in body else None, {**body, "model": self._settings.model},
        )

    def output_wire(self, request: TextRequest | StructuredRequest) -> OutputWire:
        if isinstance(request, StructuredRequest):
            body = self._structured_body(request)
        else:
            body = _request_body(request, reasoning_effort=self._reasoning_effort)
        return self._output_wire(body, self._guard.base_url)

    async def _response(
        self, body: dict[str, object], remaining: float | None = None,
        plan: FrozenOutput | None = None,
    ) -> TextResult:
        timeout = (
            _TIMEOUT
            if remaining is None
            else httpx.Timeout(min(10.0, remaining), read=min(60.0, remaining))
        )
        target, url, headers = self._target()
        body["model"] = self._settings.model
        if plan is not None:
            plan.check_wire(self._output_wire(body, target.url))
        headers["Accept"] = "application/json"
        try:
            async with httpx.AsyncClient(
                transport=self._transport,
                trust_env=False,
                follow_redirects=False,
                timeout=timeout,
            ) as client:
                request = client.build_request("POST", url, headers=headers, json=body)
                request.extensions["sni_hostname"] = target.hostname
                response = await client.send(request, stream=True, follow_redirects=False)
                try:
                    await _check_stream_status(response)
                    chunks: list[bytes] = []
                    size = 0
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > _MAX_RESPONSE_BYTES:
                            raise ProviderError(
                                ProviderErrorCode.INVALID_OUTPUT, response_too_large=True,
                            )
                        chunks.append(chunk)
                finally:
                    await response.aclose()
        except ProviderError:
            raise
        except (httpx.ConnectTimeout, httpx.PoolTimeout):
            known_unsent = plan is not None and plan.step in {"outline", "content", "actions"}
            raise ProviderError(ProviderErrorCode.TIMEOUT, unsent=known_unsent) from None
        except httpx.TimeoutException:
            raise ProviderError(ProviderErrorCode.TIMEOUT) from None
        except httpx.RequestError:
            raise ProviderError(ProviderErrorCode.TEMPORARILY_UNAVAILABLE) from None
        try:
            payload: Any = json.loads(b"".join(chunks))
        except (UnicodeError, ValueError):
            raise ProviderError(
                ProviderErrorCode.INVALID_OUTPUT,
                output_failure_reason=OutputFailureReason.RESPONSE_JSON_INVALID,
            ) from None
        config = {
            "provider": "deepseek_responses",
            "host": target.hostname,
            "model": body["model"],
            "reasoning": body.get("reasoning"),
            "temperature": body.get("temperature"),
            "max_output_tokens": body.get("max_output_tokens"),
        }
        audit = TransportAudit(
            hashlib.sha256(request.content).hexdigest(),
            hashlib.sha256(b"".join(chunks)).hexdigest(),
            hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest(),
        )
        if plan is not None:
            plan.validate_model(payload.get("model") if isinstance(payload, dict) else None)
        return replace(_result(payload), transport_audit=audit)

    async def generate_text(self, request: TextRequest) -> TextResult:
        return await self._response(
            _request_body(request, reasoning_effort=self._reasoning_effort),
            request.step_timeout, request.output_plan,
        )

    def _structured_body(self, request: StructuredRequest) -> dict[str, object]:
        try:
            schema = dict(request.json_schema)
            _reject_external_schema_refs(schema)
            Draft202012Validator.check_schema(schema)
            envelope = request.response_envelope_schema
            if envelope is not None:
                _reject_external_schema_refs(envelope)
                Draft202012Validator.check_schema(envelope)
        except ProviderError:
            raise
        except (TypeError, ValueError, SchemaError):
            raise ProviderError(
                ProviderErrorCode.INVALID_OUTPUT,
                output_failure_reason=OutputFailureReason.REQUEST_SCHEMA_INVALID,
            ) from None
        body = _request_body(request.prompt, reasoning_effort=self._reasoning_effort)
        if request.prompt.temperature is None:
            body["temperature"] = 0.0
        body["text"] = {
            "format": {
                "type": "json_schema",
                "name": "edumind_result",
                "schema": schema,
            }
        }
        return body

    async def generate_structured(self, request: StructuredRequest) -> StructuredResult:
        body = self._structured_body(request)
        schema = dict(request.json_schema)
        envelope = request.response_envelope_schema
        plan = request.prompt.output_plan
        remaining = request.prompt.step_timeout if plan is not None else None
        result = await self._response(body, remaining, plan)
        try:
            value = json.loads(result.text)
        except (UnicodeError, ValueError) as cause:
            raise ProviderError(
                ProviderErrorCode.INVALID_OUTPUT,
                output_failure_reason=OutputFailureReason.STRUCTURED_JSON_INVALID,
                json_syntax_reason=_json_syntax_reason(cause),
                json_extra_data_kind=_json_extra_data_kind(cause),
                usage=result.usage,
                output_text_counts=result.output_text_counts,
            ) from None
        if not isinstance(value, dict):
            raise ProviderError(
                ProviderErrorCode.INVALID_OUTPUT,
                output_failure_reason=OutputFailureReason.STRUCTURED_NOT_OBJECT,
                usage=result.usage,
                output_text_counts=result.output_text_counts,
            )
        try:
            Draft202012Validator(envelope if envelope is not None else schema).validate(value)
        except (ValidationError, SchemaError) as cause:
            keyword = getattr(cause, "validator", None)
            safe_keyword = (
                keyword
                if keyword
                in {
                    "type",
                    "required",
                    "additionalProperties",
                    "const",
                    "enum",
                    "minLength",
                    "maxLength",
                    "minItems",
                    "maxItems",
                    "uniqueItems",
                    "pattern",
                }
                else "other"
            )
            raise ProviderError(
                ProviderErrorCode.INVALID_OUTPUT,
                output_failure_reason=OutputFailureReason.STRUCTURED_SCHEMA_MISMATCH,
                schema_keyword=safe_keyword,
                usage=result.usage,
                output_text_counts=result.output_text_counts,
            ) from None
        return StructuredResult(
            value=value,
            model_id=result.model_id,
            usage=result.usage,
            output_text_counts=result.output_text_counts,
            transport_audit=result.transport_audit,
        )

    async def stream_text(self, request: TextRequest) -> AsyncIterator[TextDelta]:
        if request.output_plan is not None:
            raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True)
        target, url, headers = self._target()
        body = _request_body(request, reasoning_effort=self._reasoning_effort)
        body["model"] = self._settings.model
        body["stream"] = True
        headers["Accept"] = "text/event-stream"
        try:
            async with httpx.AsyncClient(
                transport=self._transport,
                trust_env=False,
                follow_redirects=False,
                timeout=_TIMEOUT,
            ) as client:
                wire_request = client.build_request("POST", url, headers=headers, json=body)
                wire_request.extensions["sni_hostname"] = target.hostname
                response = await client.send(wire_request, stream=True, follow_redirects=False)
                try:
                    await _check_stream_status(response)
                    saw_text = False
                    terminal = False
                    async for data in _sse_data(response.aiter_bytes()):
                        delta, error_code, finished = _stream_event(data)
                        if error_code is not None:
                            raise ProviderError(error_code)
                        if delta:
                            saw_text = True
                            yield TextDelta(text=delta)
                        if finished:
                            terminal = True
                            break
                    if not terminal:
                        raise ProviderError(ProviderErrorCode.TEMPORARILY_UNAVAILABLE)
                    if not saw_text:
                        raise ProviderError(ProviderErrorCode.INVALID_OUTPUT)
                finally:
                    await response.aclose()
        except ProviderError:
            raise
        except httpx.TimeoutException:
            raise ProviderError(ProviderErrorCode.TIMEOUT) from None
        except httpx.RequestError:
            raise ProviderError(ProviderErrorCode.TEMPORARILY_UNAVAILABLE) from None
