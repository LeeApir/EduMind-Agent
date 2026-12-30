"""Provider-neutral generation contract for P0 business services."""

from __future__ import annotations

import asyncio
import math
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Awaitable, Callable, Literal, Protocol, TypeVar
from uuid import UUID

if TYPE_CHECKING:
    from app.services.generation_dispatch import FrozenOutput, OutputWire

MessageRole = Literal["system", "user", "assistant"]
_Result = TypeVar("_Result")
P0_DEFAULT_MAX_OUTPUT_TOKENS = 4096


class TaskProfile(StrEnum):
    """Internal task tiers; P0 may map every tier to the same server model."""

    FAST = "fast"
    DEFAULT = "default"
    QUALITY = "quality"
    REVIEW = "review"


@dataclass(frozen=True, slots=True)
class ChatMessage:
    role: MessageRole
    content: str


@dataclass(frozen=True, slots=True)
class InlineImage:
    """Caller-owned bytes only; no path, remote URI or implicit file read."""

    mime_type: str
    data: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class InlineImageConsent:
    """Internal explicit consent, resolved by server code for one exact operation."""

    connection_id: UUID
    config_version: int
    model_id: str
    operation_id: UUID
    manifest_sha256: str
    accepted: bool = False


@dataclass(frozen=True, slots=True)
class TextRequest:
    messages: tuple[ChatMessage, ...]
    task_profile: TaskProfile = TaskProfile.DEFAULT
    max_output_tokens: int | None = None
    temperature: float | None = None
    images: tuple[InlineImage, ...] = field(default=(), repr=False)
    image_consent: InlineImageConsent | None = field(default=None, repr=False)
    step_timeout: float | None = field(default=None, repr=False)
    output_plan: FrozenOutput | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class StructuredRequest:
    """Request JSON data conforming to json_schema, not vendor-specific modes."""

    prompt: TextRequest
    json_schema: Mapping[str, object]
    # Server-owned routing metadata; never parsed from model or sent as user data.
    stage: str | None = None
    # A task with per-item validation can validate just its envelope at the transport.
    # The provider still receives the full schema in json_schema.
    response_envelope_schema: Mapping[str, object] | None = None


@dataclass(frozen=True, slots=True)
class TokenUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class OutputTextCounts:
    """Content-free counts of assistant messages and output text blocks."""

    messages: int
    blocks: int

    def __post_init__(self) -> None:
        if any(type(value) is not int or value < 0 for value in (self.messages, self.blocks)):
            raise ValueError("Invalid output text counts.")


@dataclass(frozen=True, slots=True)
class TransportAudit:
    """Content-free exact body digests; excludes authorization headers and raw reasoning."""

    request_digest: str
    response_digest: str
    config_digest: str


@dataclass(frozen=True, slots=True)
class TextResult:
    text: str
    model_id: str
    usage: TokenUsage | None = None
    output_text_counts: OutputTextCounts | None = None
    transport_audit: TransportAudit | None = None


@dataclass(frozen=True, slots=True)
class StructuredResult:
    value: Mapping[str, object]
    model_id: str
    usage: TokenUsage | None = None
    output_text_counts: OutputTextCounts | None = None
    transport_audit: TransportAudit | None = None


@dataclass(frozen=True, slots=True)
class TextDelta:
    """A provider-neutral piece of text, not an application SSE event."""

    text: str


class ProviderErrorCode(StrEnum):
    CONFIGURATION_MISSING = "CONFIGURATION_MISSING"
    INVALID_TARGET = "INVALID_TARGET"
    AUTHENTICATION_FAILED = "AUTHENTICATION_FAILED"
    CAPABILITY_UNAVAILABLE = "CAPABILITY_UNAVAILABLE"
    RATE_LIMITED = "RATE_LIMITED"
    TEMPORARILY_UNAVAILABLE = "TEMPORARILY_UNAVAILABLE"
    TIMEOUT = "TIMEOUT"
    INVALID_OUTPUT = "INVALID_OUTPUT"


_SAFE_MESSAGES: dict[ProviderErrorCode, str] = {
    ProviderErrorCode.CONFIGURATION_MISSING: "Provider configuration is unavailable.",
    ProviderErrorCode.INVALID_TARGET: "Provider target is not permitted.",
    ProviderErrorCode.AUTHENTICATION_FAILED: "Provider authentication failed.",
    ProviderErrorCode.CAPABILITY_UNAVAILABLE: "Requested provider capability is unavailable.",
    ProviderErrorCode.RATE_LIMITED: "Provider rate limit reached.",
    ProviderErrorCode.TEMPORARILY_UNAVAILABLE: "Provider is temporarily unavailable.",
    ProviderErrorCode.TIMEOUT: "Provider request timed out.",
    ProviderErrorCode.INVALID_OUTPUT: "Provider output did not satisfy the requested format.",
}
_RETRYABLE_CODES = frozenset(
    {
        ProviderErrorCode.RATE_LIMITED,
        ProviderErrorCode.TEMPORARILY_UNAVAILABLE,
        ProviderErrorCode.TIMEOUT,
    }
)


class OutputFailureReason(StrEnum):
    """Content-free diagnostics; never carry vendor text or schema values."""

    EMPTY_TEXT = "EMPTY_TEXT"
    RESPONSE_INCOMPLETE = "RESPONSE_INCOMPLETE"
    OUTPUT_TOKEN_LIMIT = "OUTPUT_TOKEN_LIMIT"
    RESPONSE_JSON_INVALID = "RESPONSE_JSON_INVALID"
    STRUCTURED_JSON_INVALID = "STRUCTURED_JSON_INVALID"
    STRUCTURED_NOT_OBJECT = "STRUCTURED_NOT_OBJECT"
    STRUCTURED_SCHEMA_MISMATCH = "STRUCTURED_SCHEMA_MISMATCH"
    REQUEST_SCHEMA_INVALID = "REQUEST_SCHEMA_INVALID"


class JsonSyntaxReason(StrEnum):
    """Fixed syntax categories; no text, positions, paths, or generated values."""

    INVALID_ESCAPE = "INVALID_ESCAPE"
    UNESCAPED_CONTROL_CHARACTER = "UNESCAPED_CONTROL_CHARACTER"
    UNTERMINATED_STRING = "UNTERMINATED_STRING"
    EXPECTED_DELIMITER = "EXPECTED_DELIMITER"
    EXPECTED_PROPERTY_NAME = "EXPECTED_PROPERTY_NAME"
    EXPECTED_VALUE = "EXPECTED_VALUE"
    EXTRA_DATA = "EXTRA_DATA"
    OTHER = "OTHER"


class JsonExtraDataKind(StrEnum):
    """Shape of rejected trailing data, never its contents or parser position."""

    JSON_VALUE_SUFFIX = "JSON_VALUE_SUFFIX"
    JSON_LIKE_SUFFIX = "JSON_LIKE_SUFFIX"
    MARKDOWN_FENCE_SUFFIX = "MARKDOWN_FENCE_SUFFIX"
    OTHER_SUFFIX = "OTHER_SUFFIX"


class RejectionEvidence(StrEnum):
    """Explicit adapter evidence of a terminal refusal, never inferred from 429 alone."""

    RATE_LIMIT = "PROVIDER_RATE_LIMITED"
    BALANCE = "PROVIDER_BALANCE_INSUFFICIENT"
    TRANSIENT = "PROVIDER_NOT_ACCEPTED"


class ProviderError(RuntimeError):
    """Stable safe error; adapters must never include raw vendor messages or keys."""

    def __init__(
        self,
        code: ProviderErrorCode,
        *,
        retry_after_seconds: float | None = None,
        rejection: RejectionEvidence | None = None,
        output_failure_reason: OutputFailureReason | None = None,
        schema_keyword: str | None = None,
        json_syntax_reason: JsonSyntaxReason | None = None,
        usage: TokenUsage | None = None,
        output_text_counts: OutputTextCounts | None = None,
        json_extra_data_kind: JsonExtraDataKind | None = None,
        unsent: bool = False,
        http_refusal: bool = False,
        response_too_large: bool = False,
    ) -> None:
        super().__init__(_SAFE_MESSAGES[code])
        self.code = code
        self.unsent = unsent
        # A final HTTP refusal proves the request ended, without proving nonacceptance.
        self.http_refusal = http_refusal
        self.response_too_large = response_too_large
        self.rejection = rejection
        self.retry_after_seconds = retry_after_seconds
        if output_failure_reason is not None and (
            code is not ProviderErrorCode.INVALID_OUTPUT
            or not isinstance(output_failure_reason, OutputFailureReason)
        ):
            raise ValueError("Invalid output diagnostic.")
        self.output_failure_reason = output_failure_reason
        if schema_keyword is not None and (
            output_failure_reason is not OutputFailureReason.STRUCTURED_SCHEMA_MISMATCH
            or schema_keyword
            not in {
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
                "other",
            }
        ):
            raise ValueError("Invalid schema diagnostic.")
        self.schema_keyword = schema_keyword
        if json_syntax_reason is not None and (
            output_failure_reason is not OutputFailureReason.STRUCTURED_JSON_INVALID
            or not isinstance(json_syntax_reason, JsonSyntaxReason)
        ):
            raise ValueError("Invalid JSON syntax diagnostic.")
        self.json_syntax_reason = json_syntax_reason
        if json_extra_data_kind is not None and (
            json_syntax_reason is not JsonSyntaxReason.EXTRA_DATA
            or not isinstance(json_extra_data_kind, JsonExtraDataKind)
        ):
            raise ValueError("Invalid JSON extra data diagnostic.")
        self.json_extra_data_kind = json_extra_data_kind
        if usage is not None and (
            not isinstance(usage, TokenUsage)
            or any(
                value is not None
                and (isinstance(value, bool) or not isinstance(value, int) or value < 0)
                for value in (usage.input_tokens, usage.output_tokens)
            )
        ):
            raise ValueError("Invalid token usage diagnostic.")
        self.usage = usage
        if output_text_counts is not None and not isinstance(output_text_counts, OutputTextCounts):
            raise ValueError("Invalid output text counts.")
        self.output_text_counts = output_text_counts

    @property
    def retryable(self) -> bool:
        return self.code in _RETRYABLE_CODES


class ProviderAdapter(Protocol):
    """Single-attempt adapter boundary implemented by the configured P0 provider."""

    async def generate_text(self, request: TextRequest) -> TextResult: ...

    async def generate_structured(self, request: StructuredRequest) -> StructuredResult: ...

    def stream_text(self, request: TextRequest) -> AsyncIterator[TextDelta]: ...


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Bounded retry budget; explicit caller safety opt-in is still required."""

    max_attempts: int = 3
    base_delay_seconds: float = 0.25
    max_delay_seconds: float = 2.0

    def __post_init__(self) -> None:
        if (
            not 1 <= self.max_attempts <= 3
            or not math.isfinite(self.base_delay_seconds)
            or not math.isfinite(self.max_delay_seconds)
            or self.base_delay_seconds < 0
            or self.max_delay_seconds < self.base_delay_seconds
            or self.max_delay_seconds > 5
        ):
            raise ValueError("Invalid Provider retry policy.")


class ProviderGateway:
    """Business-facing facade; explicit safe retries never switch providers."""

    def __init__(
        self,
        adapter: ProviderAdapter,
        *,
        retry_policy: RetryPolicy | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._adapter = adapter
        self._retry_policy = retry_policy or RetryPolicy()
        self._sleep = sleep

    async def _retry_call(
        self, operation: Callable[[], Awaitable[_Result]], *, retry_safe: bool
    ) -> _Result:
        for attempt in range(self._retry_policy.max_attempts):
            try:
                return await operation()
            except ProviderError as error:
                if (
                    not retry_safe
                    or not error.retryable
                    or attempt + 1 >= self._retry_policy.max_attempts
                ):
                    raise
                delay = error.retry_after_seconds
                if delay is None:
                    delay = min(
                        self._retry_policy.base_delay_seconds * (2**attempt),
                        self._retry_policy.max_delay_seconds,
                    )
                if (
                    not math.isfinite(delay)
                    or delay < 0
                    or delay > self._retry_policy.max_delay_seconds
                ):
                    raise
                await self._sleep(delay)
        raise AssertionError("unreachable retry state")

    def output_wire(self, request: TextRequest | StructuredRequest) -> OutputWire:
        builder = getattr(self._adapter, "output_wire", None)
        if builder is None:
            raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True)
        return builder(request)

    async def _generate_frozen(
        self, request: TextRequest | StructuredRequest, plan: FrozenOutput,
        operation: Callable[[], Awaitable[_Result]],
    ) -> _Result:
        plan.check_request(request)
        plan.check_wire(self.output_wire(request))
        try:
            async with asyncio.timeout(plan.remaining()):
                return await operation()
        except TimeoutError:
            raise ProviderError(ProviderErrorCode.TIMEOUT) from None

    async def generate_text(self, request: TextRequest, *, retry_safe: bool = False) -> TextResult:
        self._check_images(request)
        if request.output_plan is not None:
            return await self._generate_frozen(
                request, request.output_plan, lambda: self._adapter.generate_text(request),
            )
        return await self._retry_call(
            lambda: self._adapter.generate_text(request),
            retry_safe=retry_safe and not request.images,
        )

    async def generate_structured(
        self, request: StructuredRequest, *, retry_safe: bool = False
    ) -> StructuredResult:
        self._check_images(request.prompt)
        if request.prompt.output_plan is not None:
            return await self._generate_frozen(
                request, request.prompt.output_plan,
                lambda: self._adapter.generate_structured(request),
            )
        return await self._retry_call(
            lambda: self._adapter.generate_structured(request),
            retry_safe=retry_safe and not request.prompt.images,
        )

    async def stream_text(self, request: TextRequest) -> AsyncIterator[TextDelta]:
        self._check_images(request)
        if request.output_plan is not None:
            raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True)
        stream = self._adapter.stream_text(request)
        try:
            async for delta in stream:
                yield delta
        finally:
            close = getattr(stream, "aclose", None)
            if close is not None:
                await close()

    def _check_images(self, request: TextRequest) -> None:
        if (request.images or request.image_consent is not None) and getattr(
            self._adapter, "supports_inline_images", False
        ) is not True:
            raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE)
