"""Shared diagnostic regressions with synthetic input; no historical runner or package."""

import asyncio
import gzip
import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "backend")]

from acceptance_support.failure_observation import CompletionStream, observe_failure  # noqa: E402
from app.services.provider_gateway import (  # noqa: E402
    OutputFailureReason,
    ProviderError,
    ProviderErrorCode,
    TokenUsage,
)

SECRET = "SYNTHETIC_PRIVATE_KEY"
BODY_SECRET = "SYNTHETIC_VENDOR_AND_LEARNER_TEXT"


def audit(*, raw=b"", complete=False, decoded=None, sent=1, status=200):
    return SimpleNamespace(
        payload=raw,
        capture_complete=complete,
        sent=sent,
        status=status,
        decoded=decoded or (lambda: raw),
    )


def safe(error, **kwargs):
    result = observe_failure(error, **kwargs)
    encoded = json.dumps(result)
    assert SECRET not in encoded and BODY_SECRET not in encoded
    assert result["dispatch_is_server_receipt_proof"] is False
    return result


def test_unknown_exception_and_untrusted_fields_never_serialize_text():
    result = safe(
        RuntimeError(BODY_SECRET + SECRET),
        audit=audit(sent=0, status=None),
        stage=BODY_SECRET,
    )
    assert result["output_failure_reason"] is None and result["stage"] is None
    assert result["input_tokens"] is None


@pytest.mark.parametrize(
    "reason",
    [
        OutputFailureReason.OUTPUT_TOKEN_LIMIT,
        OutputFailureReason.STRUCTURED_JSON_INVALID,
        OutputFailureReason.STRUCTURED_SCHEMA_MISMATCH,
    ],
)
def test_attached_failure_reason_and_usage_are_preserved(reason):
    result = safe(
        ProviderError(
            ProviderErrorCode.INVALID_OUTPUT,
            output_failure_reason=reason,
            usage=TokenUsage(90, 2049),
        ),
        audit=audit(),
        stage="provider",
    )
    assert result["output_failure_reason"] == reason.value
    assert (result["input_tokens"], result["output_tokens_including_reasoning"]) == (
        90,
        2049,
    )
    assert result["usage_sources"] == dict(
        input_tokens="provider_error", output_tokens="provider_error"
    )
    assert result["transport_dispatch_count"] == 1


@pytest.mark.parametrize(
    "error,stage,sent,status",
    [
        (httpx.ConnectError(BODY_SECRET), "provider", 1, None),
        (TimeoutError(BODY_SECRET), "provider", 1, None),
        (asyncio.CancelledError(), "provider", 1, None),
        (OSError(BODY_SECRET), "target_resolution", 0, None),
        (RuntimeError(SECRET), "credentials", 0, None),
    ],
)
def test_unknown_usage_is_not_fake_zero(error, stage, sent, status):
    result = safe(error, audit=audit(sent=sent, status=status), stage=stage)
    assert result["transport_dispatch_count"] == sent
    assert result["http_status"] is None
    assert (
        result["input_tokens"] is None
        and result["output_tokens_including_reasoning"] is None
    )
    if isinstance(error, asyncio.CancelledError):
        assert result["error_category"] == "cancellation"


@pytest.mark.parametrize(
    "invalid_usage", [None, {}, {"input_tokens": True, "output_tokens": BODY_SECRET}]
)
def test_untrusted_envelope_fields_are_not_exported(invalid_usage):
    raw = json.dumps(dict(status={"secret": SECRET}, usage=invalid_usage)).encode()
    result = safe(RuntimeError(BODY_SECRET), audit=audit(raw=raw, complete=True))
    assert result["response_status"] is None
    assert (
        result["input_tokens"] is None
        and result["output_tokens_including_reasoning"] is None
    )


def test_partial_capture_is_not_hashed_as_a_complete_response():
    raw = (BODY_SECRET + "partial").encode()
    result = safe(
        httpx.ReadError(BODY_SECRET),
        audit=audit(
            raw=raw, decoded=lambda: pytest.fail("must not decode partial response")
        ),
    )
    assert result["response_capture_complete"] is False
    assert result["captured_wire_sha256"] == hashlib.sha256(raw).hexdigest()
    assert result["decoded_response_sha256"] is None
    assert result["input_tokens"] is None


@pytest.mark.parametrize("compressed", [False, True])
def test_complete_envelope_recovers_usage_and_preserves_wire_and_decoded_hashes(
    compressed,
):
    raw = json.dumps(
        dict(
            status="completed", output=[], usage=dict(input_tokens=90, output_tokens=30)
        )
    ).encode()
    packed = gzip.compress(raw) if compressed else raw
    result = safe(
        ProviderError(ProviderErrorCode.INVALID_OUTPUT),
        audit=audit(
            raw=packed,
            complete=True,
            decoded=lambda: gzip.decompress(packed) if compressed else packed,
        ),
    )
    assert result["output_failure_reason"] is None
    assert result["usage_sources"] == dict(
        input_tokens="decoded_envelope", output_tokens="decoded_envelope"
    )
    assert (result["input_tokens"], result["output_tokens_including_reasoning"]) == (
        90,
        30,
    )
    assert result["captured_wire_sha256"] == hashlib.sha256(packed).hexdigest()
    assert result["decoded_response_sha256"] == hashlib.sha256(raw).hexdigest()
    assert result["response_capture_complete"] is True


@pytest.mark.parametrize("mode", ["complete", "read_error", "cancel", "close"])
def test_stream_completion_requires_exhaustion(mode):
    state = audit()

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"partial"
            if mode == "read_error":
                raise httpx.ReadError(BODY_SECRET)
            if mode == "cancel":
                raise asyncio.CancelledError()

        async def aclose(self):
            pass

    async def run():
        stream = CompletionStream(Stream(), state)
        if mode == "close":
            await stream.aclose()
            return
        if mode in {"read_error", "cancel"}:
            with pytest.raises(
                httpx.ReadError if mode == "read_error" else asyncio.CancelledError
            ):
                _ = [part async for part in stream]
        else:
            assert [part async for part in stream] == [b"partial"]
        await stream.aclose()

    asyncio.run(run())
    assert state.capture_complete is (mode == "complete")
