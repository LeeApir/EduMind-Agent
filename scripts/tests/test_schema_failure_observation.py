"""Mock actual adapter failures; no key, DNS or real Provider request."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [
    str(ROOT / "scripts"),
    str(ROOT / "backend"),
    str(ROOT / "scripts/tests"),
]
from acceptance_support.schema_failure_observation import schema_location  # noqa: E402
from acceptance_support.om_diagnostic import valid_review  # noqa: E402
from app.services.provider_gateway import (  # noqa: E402
    ProviderError,
    ProviderErrorCode,
    OutputFailureReason,
)  # noqa: E402

SECRET = "SYNTHETIC_PRIVATE_KEY_AND_STUDENT_TEXT"


def payload(value):
    return {
        "model": "deepseek-flash",
        "status": "completed",
        "output": [
            {
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": json.dumps(value)}],
            }
        ],
        "usage": {"input_tokens": 90, "output_tokens": 6000},
    }


def schema_error():
    return ProviderError(
        ProviderErrorCode.INVALID_OUTPUT,
        output_failure_reason=OutputFailureReason.STRUCTURED_SCHEMA_MISMATCH,
    )


def test_absent_partial_or_unrelated_capture_is_not_reconstructed():
    assert schema_location(schema_error())["status"] == "INCOMPLETE_CAPTURE"
    audit = SimpleNamespace(
        capture_complete=False, decoded=lambda: pytest.fail("must not decode partial")
    )
    assert (
        schema_location(schema_error(), audit=audit)["status"] == "INCOMPLETE_CAPTURE"
    )
    assert (
        schema_location(Exception(SECRET), audit=audit)["status"]
        == "NOT_SCHEMA_FAILURE"
    )


def wire_schema():
    from app.agents.hybrid_resource_review import review_output_schema

    return {
        "text": {
            "format": {"schema": review_output_schema(scope="unit", anchor_ids=["a1"])}
        }
    }


def replay(value, body=None):
    envelope = payload(value)
    audit = SimpleNamespace(
        capture_complete=True, decoded=lambda: json.dumps(envelope).encode()
    )
    return schema_location(
        schema_error(),
        audit=audit,
        request_wire=json.dumps(body or wire_schema()).encode(),
    )


def test_bounds_many_extra_fields_and_secret_names():
    v = valid_review("unit")
    v.update({SECRET + str(i): SECRET for i in range(40)})
    result = replay(v)
    assert result["unexpected"]["count"] == 40 and result["unexpected"]["truncated"]
    assert len(result["unexpected"]["fields"]) == 16
    assert SECRET not in json.dumps(result)


def test_array_index_and_invalid_field_value_never_serialized():
    v = valid_review("unit")
    v["coverage"]["checked"][1] = SECRET
    loc = replay(v)
    assert loc["instance_path"]["segments"] == ["coverage", "checked", 1]
    assert SECRET not in json.dumps(loc)


def test_external_schema_ref_rejected_and_no_error_text_leaks():
    body = wire_schema()
    body["text"]["format"]["schema"] = {"$ref": "https://127.0.0.1/" + SECRET}
    loc = replay({}, body)
    assert loc["status"] == "REPLAY_UNAVAILABLE" and SECRET not in json.dumps(loc)


def test_replay_mismatch_not_faked_into_a_known_field():
    assert replay(valid_review("unit"))["status"] == "REPLAY_NO_SCHEMA_ERROR"
    audit = SimpleNamespace(
        capture_complete=True, decoded=lambda: (_ for _ in ()).throw(ValueError(SECRET))
    )
    loc = schema_location(
        schema_error(), audit=audit, request_wire=json.dumps(wire_schema()).encode()
    )
    assert loc["status"] == "REPLAY_UNAVAILABLE" and SECRET not in json.dumps(loc)
