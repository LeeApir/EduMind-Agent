"""ADR0084 output decisions using only synthetic route evidence."""

from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from app.services.generation_output_policy import (
    OutputAllowance,
    OutputBlocker,
    OutputCapability,
    OutputCatalog,
    OutputProtocol,
    OutputRoute,
    OutputUnavailable,
    ReasoningMode,
    TokenPrice,
    resolve_output,
)

TODAY = date(2026, 12, 28)
ROUTE_A = OutputRoute(
    "fixture-a", "1", "fixture", "https://a.invalid/v1/responses", "model-a",
    OutputProtocol.RESPONSES,
)
ROUTE_B = OutputRoute(
    "fixture-b", "2", "fixture", "https://b.invalid/v1/chat/completions", "model-b",
    OutputProtocol.CHAT,
)
A = OutputCapability(
    ROUTE_A, "1", "fixture-a-v1", TODAY, TODAY, "fixture-tokenizer",
    64000, 64000, 1024, 24576, "max_output_tokens", 32768, (ReasoningMode("none"),),
    structured_modes=frozenset({"json_schema"}),
    response_aliases=frozenset({"model-a-receipt"}),
)
B = replace(
    A, route=ROUTE_B, evidence="fixture-b-v1", input_window=16000, shared_context=16000,
    context_margin=512, output_window=8192, output_parameter="max_completion_tokens",
    response_aliases=frozenset(),
)
AUTHORIZED = OutputAllowance(True, False, 1, 50000, None, None)


def plan(capability=A, allowance=AUTHORIZED, **patch):
    args = {
        "input_profile": "fixture-tokenizer",
        "input_tokens": 4800,
        "input_bytes": 6000,
        "reasoning_mode": "none",
    }
    return resolve_output(capability, allowance, **(args | patch))


def test_catalog_matches_only_the_exact_server_route():
    catalog = OutputCatalog([A, B])
    assert catalog.lookup(ROUTE_A, today=TODAY) is A
    assert catalog.lookup(ROUTE_B, today=TODAY) is B
    assert catalog.lookup(
        replace(ROUTE_A, endpoint="https://A.invalid:443/v1/responses"), today=TODAY,
    ) is A
    assert A.accepts_model("model-a-receipt") and not B.accepts_model("model-a-receipt")
    for route in (
        replace(ROUTE_A, model="model-a-receipt"),
        replace(ROUTE_A, model="model-a-new"),
        replace(ROUTE_A, config_version="2"),
        replace(ROUTE_A, provider="other"),
        replace(ROUTE_A, route_id="another-account"),
        replace(ROUTE_A, endpoint=ROUTE_B.endpoint),
        replace(ROUTE_A, protocol=OutputProtocol.CHAT),
    ):
        with pytest.raises(OutputUnavailable, match="CAPABILITY_UNAVAILABLE"):
            catalog.lookup(route, today=TODAY)
    with pytest.raises(OutputUnavailable, match="CAPABILITY_UNAVAILABLE"):
        catalog.lookup(ROUTE_A, today=date(2026, 12, 29))
    with pytest.raises(ValueError, match="Conflicting"):
        OutputCatalog([A, replace(A, version="2")])


@pytest.mark.parametrize(
    "changes",
    [
        {"output_window": True},
        {"input_window": -1},
        {"output_parameter": "max_tokens"},
        {"shared_context": 0},
        {"context_margin": -1},
        {"expires_on": date(2026, 12, 27)},
        {"structured_modes": frozenset({"json_object"})},
        {"reasoning": (ReasoningMode("none"), ReasoningMode("none"))},
    ],
)
def test_invalid_capability_configuration_is_refused(changes):
    with pytest.raises(ValueError):
        replace(A, **changes)


def test_exact_specialized_caps_and_context_limit():
    result = plan(A, replace(AUTHORIZED, total_tokens=24800), stage_cap=20000)
    assert result.upper_limit == result.output_tokens == 20000
    assert result.request_tokens == 24800
    assert result.limiting_sources == ("stage", "token_allowance")
    assert plan(B, input_tokens=10800, stage_cap=8000).output_tokens == 4688
    assert plan(B, input_tokens=10800, stage_cap=3000).request_tokens == 13800
    assert plan(A, input_tokens=3000, stage_cap=768).request_tokens == 3768
    assert plan(B, requested=900, minimum=800).limiting_sources == ("requested",)
    assert plan(B, deployment_cap=1000).limiting_sources == ("deployment",)
    independent = replace(B, shared_context=None, context_margin=0)
    assert plan(independent, input_tokens=15999).output_tokens == 8192
    with pytest.raises(OutputUnavailable, match="CONTEXT_LIMIT"):
        plan(B, input_tokens=15600)
    with pytest.raises(OutputUnavailable, match="OUTPUT_LIMIT"):
        plan(B, requested=200, minimum=512)


def test_explicit_parameter_evidence_does_not_relax_other_routes():
    high = replace(A, output_window=48000, parameter_ceiling=46000)
    assert plan(high).output_tokens == 32768
    assert plan(high, adapter_ceiling=45000).output_tokens == 45000
    assert plan(A, adapter_ceiling=45000).output_tokens == 24576
    assert plan(B, adapter_ceiling=45000).output_tokens == 8192


def test_reasoning_budget_and_price_arithmetic():
    capability = replace(
        A, reasoning=(ReasoningMode("included"), ReasoningMode("separate", 200)),
        price=TokenPrice("fixture-price", 2_000_000, 3_000_000, 1_000_000),
    )
    allowance = replace(AUTHORIZED, total_tokens=4000, cost_micros=7200)
    result = plan(capability, allowance, input_tokens=2000, reasoning_mode="separate")
    assert (result.output_tokens, result.request_tokens, result.cost_micros) == (1000, 3200, 7200)
    assert result.limiting_sources == ("cost_allowance",)
    shared = plan(capability, input_tokens=62000, reasoning_mode="separate")
    assert (shared.output_tokens, shared.request_tokens) == (776, 62976)
    included = plan(capability, input_tokens=62000, reasoning_mode="included")
    assert (included.output_tokens, included.request_tokens) == (976, 62976)
    with pytest.raises(OutputUnavailable, match="CAPABILITY_UNAVAILABLE"):
        plan(capability, reasoning_mode="unknown")
    with pytest.raises(OutputUnavailable, match="CAPABILITY_UNAVAILABLE"):
        plan(replace(capability, price=None), allowance, reasoning_mode="separate")


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"authorized": False}, OutputBlocker.NOT_AUTHORIZED),
        ({"awaiting_settlement": True}, OutputBlocker.AWAITING_SETTLEMENT),
        ({"calls": 0}, OutputBlocker.AUTHORIZATION_LIMIT),
        ({"input_bytes": 5999}, OutputBlocker.AUTHORIZATION_LIMIT),
        ({"total_tokens": 4800}, OutputBlocker.AUTHORIZATION_LIMIT),
    ],
)
def test_denials_are_distinct(changes, expected):
    with pytest.raises(OutputUnavailable) as error:
        plan(allowance=replace(AUTHORIZED, **changes))
    assert error.value.blocker is expected


@pytest.mark.parametrize(
    "changes", [{"input_profile": "unknown"}, {"images": True},
                {"streaming": True}, {"structured_mode": "text_json"}],
)
def test_missing_protocol_features_fail_closed(changes):
    with pytest.raises(OutputUnavailable, match="CAPABILITY_UNAVAILABLE"):
        plan(**changes)


def test_fixed_examples_obey_shared_hard_bounds():
    import json

    fixture = Path(__file__).resolve().parents[2] / "docs/api/generation-output.examples.json"
    source = json.loads(fixture.read_text())
    assert len(source["cases"]) == 36
    for case in source["cases"]:
        window = case.get("input", {}).get("window", source["defaults"]["window"])
        output, context, authorized, protocol = window
        if output is None or context is None:
            with pytest.raises(OutputUnavailable, match="CAPABILITY_UNAVAILABLE"):
                OutputCatalog([]).lookup(ROUTE_A, today=TODAY)
            continue
        capability = replace(A, output_window=output, shared_context=4800 + 1024 + context)
        allowance = replace(AUTHORIZED, total_tokens=4800 + authorized)
        bound = min(window)
        if bound > 0:
            assert plan(capability, allowance, adapter_ceiling=protocol).output_tokens == bound
        else:
            with pytest.raises(OutputUnavailable):
                plan(capability, allowance, adapter_ceiling=protocol)
