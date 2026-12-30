"""Fixed HTTP and PG settlement checks for ADR0084's shared dispatch."""

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
from test_course_step_store import seed_capacity
from test_deepseek_responses import response as responses_payload
from test_free_course_api import dbwork
from test_provider_connection_gateway import Harness, allowed, pg_context, request_for
from test_provider_connection_gateway import result as chat_payload

from app.core.config import ProviderSettings
from app.core.provider_factory import build_connection_provider_gateway
from app.core.provider_target import ProviderTargetGuard, TargetPolicy
from app.services.course_step_settlement import (
    commit_dispatch_intent,
    reserve_dispatch,
    settle_dispatch,
)
from app.services.course_step_store import one, query
from app.services.deepseek_beta_tools import DeepSeekBetaToolsAdapter
from app.services.deepseek_responses import DeepSeekResponsesAdapter
from app.services.generation_dispatch import account_output, freeze_generation
from app.services.generation_output_policy import (
    OutputAllowance,
    OutputCapability,
    OutputCatalog,
    OutputProtocol,
    OutputRoute,
    OutputUnavailable,
    ReasoningMode,
)
from app.services.openai_compatible import OpenAICompatibleAdapter
from app.services.provider_gateway import (
    ChatMessage,
    ProviderError,
    ProviderErrorCode,
    ProviderGateway,
    StructuredRequest,
    TextRequest,
    TextResult,
    TokenUsage,
)

ALLOWANCE = OutputAllowance(True, False, 1, 8192, 100000, None)
PROMPT = TextRequest((ChatMessage("user", "Private synthetic prompt 字"),))
SCHEMA = {
    "type": "object", "properties": {"answer": {"type": "string"}},
    "required": ["answer"], "additionalProperties": False,
}
BASE = "https://api.deepseek.com"
PROTOCOLS = {
    OutputProtocol.RESPONSES: ("/responses", "max_output_tokens", "json_schema"),
    OutputProtocol.CHAT: ("/v1/chat/completions", "max_completion_tokens", "json_schema"),
    OutputProtocol.BETA_TOOLS: ("/beta/chat/completions", "max_tokens", "tool_schema"),
}


class FixedChat(Harness):
    provider_type = "openai-compatible"
    output_base_url = BASE + "/v1"

    @asynccontextmanager
    async def send(self, body, *, stream=False, output_plan=None):
        if output_plan is not None:
            assert output_plan.decision.capability.route.route_id == str(
                self.request.route.connection_id
            )
        try:
            async with super().send(body, stream=stream) as response:
                yield response
        except httpx.TimeoutException:
            raise ProviderError(ProviderErrorCode.TIMEOUT) from None


def fixture(protocol, outcome="success", *, window=44000):
    endpoint, parameter, mode = PROTOCOLS[protocol]
    request = request_for()
    request = replace(request, capabilities=replace(
        request.capabilities, output_token_parameter="max_completion_tokens",
        thinking_enabled=False,
    ))
    is_chat = protocol is OutputProtocol.CHAT
    route = OutputRoute(
        str(request.route.connection_id) if is_chat else "fixture", "1",
        "openai-compatible" if is_chat else "fixture", BASE + endpoint,
        request.route.model_id, protocol,
    )
    today = datetime.now(timezone.utc).date()
    cap = OutputCapability(
        route, "1", "synthetic-http", today, today, "fixed-count", 96000, 96000, 100,
        window, parameter, max(window, 32768), (ReasoningMode("none"),),
        structured_modes=frozenset({mode}), response_aliases=frozenset({"fixture-alias"}),
    )
    calls = []

    def handler(wire):
        calls.append(wire)
        assert wire.url.path == endpoint
        if outcome == "timeout":
            raise httpx.ReadTimeout("Private vendor error")
        if outcome == "oversize":
            return httpx.Response(200, content=b"x" * (2 * 1024 * 1024 + 1))
        if outcome == "malformed":
            return httpx.Response(200, content=b"invalid outer JSON")
        if outcome == "rejected":
            return httpx.Response(429, json={"error": {"code": "rate_limit_exceeded"}})
        if outcome == "auth":
            return httpx.Response(401)
        if outcome == "unclassified":
            return httpx.Response(429, json={"error": {"code": "unverified_vendor_code"}})
        model = "fixture-alias" if outcome != "wrong_model" else "different-route"
        text = "invalid inner JSON" if outcome == "format" else '{"answer":"ok"}'
        if protocol is OutputProtocol.RESPONSES:
            body = responses_payload(text)
            body["model"] = model
            if outcome == "length":
                body.update(status="incomplete", incomplete_details={"reason": "max_output_tokens"})
        elif protocol is OutputProtocol.CHAT:
            body = chat_payload(text, model=model)
            if outcome == "length":
                body["choices"][0]["finish_reason"] = "length"
        else:
            finish = "length" if outcome == "length" else "tool_calls"
            body = {
                "model": model,
                "choices": [{
                    "finish_reason": finish,
                    "message": {"role": "assistant", "tool_calls": [{
                        "type": "function",
                        "function": {"name": "edumind_result", "arguments": text},
                    }]},
                }],
                "usage": {"prompt_tokens": 4, "completion_tokens": 9},
            }
        if outcome == "missing_usage":
            body.pop("usage", None)
        return httpx.Response(200, json=body)

    config = ProviderSettings(BASE, "fixture-secret", route.model)
    guard = ProviderTargetGuard(BASE, TargetPolicy(), resolver=lambda h, p: ("8.8.8.8",))
    transport = httpx.MockTransport(handler)
    if protocol is OutputProtocol.RESPONSES:
        adapter = DeepSeekResponsesAdapter(config, guard, transport=transport, output_route=route)
    elif is_chat:
        adapter = OpenAICompatibleAdapter(FixedChat(handler, request))
    else:
        adapter = DeepSeekBetaToolsAdapter(config, guard, transport=transport, beta_route=route)
    return ProviderGateway(adapter), OutputCatalog([cap]), calls


def freeze(gateway, catalog, *, request=None, **options):
    if request is None:
        request = StructuredRequest(PROMPT, SCHEMA, stage="review")
    settings = {
        "attempt": uuid4(), "step": "review",
        "deadline": datetime.now(timezone.utc) + timedelta(seconds=30),
        "input_profile": "fixed-count", "count_input": lambda _body: 100,
    }
    return freeze_generation(gateway, request, catalog, ALLOWANCE, **(settings | options))


@pytest.mark.parametrize(
    ("protocol", "cap", "sent"),
    [
        (OutputProtocol.RESPONSES, None, 44000),
        (OutputProtocol.CHAT, None, 44000),
        (OutputProtocol.BETA_TOOLS, 768, 768),
    ],
)
def test_wire_reservation_and_accounting_are_bound(protocol, cap, sent):
    gateway, catalog, calls = fixture(protocol)
    request, plan = freeze(gateway, catalog, stage_cap=cap)
    reservation = plan.reservation(uuid4(), tuple(uuid4() for _ in range(4)))
    result = asyncio.run(gateway.generate_structured(request, retry_safe=True))
    assert len(calls) == 1
    assert json.loads(calls[0].content)[PROTOCOLS[protocol][1]] == sent
    assert reservation.max_tokens == 100 + sent
    assert reservation.input_bytes == len(calls[0].content)
    accounting = account_output(plan, reservation, result)
    assert accounting.publishable and accounting.receipt.calls == 1
    assert accounting.receipt.tokens == (
        result.usage.input_tokens + result.usage.output_tokens
    )
    diagnostics = plan.diagnostic(accounting)
    assert diagnostics["output_limit"] == sent and diagnostics["outcome"] == "COMPLETE"
    assert diagnostics["reported_input_tokens"] == result.usage.input_tokens
    message = json.dumps(diagnostics)
    assert "Private synthetic prompt" not in message and "fixture-secret" not in message


@pytest.mark.parametrize("protocol", tuple(OutputProtocol))
def test_explicit_length_is_counted_once_with_trusted_usage(protocol):
    gateway, catalog, calls = fixture(protocol, "length")
    request, plan = freeze(gateway, catalog)
    with pytest.raises(ProviderError) as caught:
        asyncio.run(gateway.generate_structured(request, retry_safe=True))
    reservation = plan.reservation(uuid4(), tuple(uuid4() for _ in range(4)))
    accounting = account_output(plan, reservation, caught.value)
    assert len(calls) == 1
    assert accounting.state == "returned" and accounting.reason == "OUTPUT_TOKEN_LIMIT"
    assert accounting.receipt.tokens > 0 and not accounting.publishable


@pytest.mark.parametrize(
    ("outcome", "state", "reason"),
    [
        ("timeout", "unknown", "TIMEOUT"),
        ("oversize", "unknown", "RESPONSE_TOO_LARGE"),
        ("malformed", "unknown", "RESPONSE_JSON_INVALID"),
        ("format", "returned", "STRUCTURED_JSON_INVALID"),
        ("wrong_model", "unknown", "INVALID_OUTPUT"),
        ("rejected", "unsent", "PROVIDER_RATE_LIMITED"),
        ("auth", "returned", "AUTHENTICATION_FAILED"),
        ("unclassified", "returned", "RATE_LIMITED"),
    ],
)
@pytest.mark.parametrize("protocol", tuple(OutputProtocol))
def test_failure_types_do_not_cause_a_second_send(protocol, outcome, state, reason):
    gateway, catalog, calls = fixture(protocol, outcome)
    request, plan = freeze(gateway, catalog)
    reservation = plan.reservation(uuid4(), tuple(uuid4() for _ in range(4)))
    with pytest.raises(ProviderError) as caught:
        asyncio.run(gateway.generate_structured(request, retry_safe=True))
    outcome = account_output(plan, reservation, caught.value)
    assert len(calls) == 1 and not outcome.publishable
    assert (outcome.state, outcome.reason) == (state, reason)
    if state == "unknown":
        assert outcome.receipt is None
    elif state == "unsent":
        assert outcome.receipt.calls == 0
    elif outcome.receipt.http_refused:
        assert outcome.receipt.calls == 1
        assert outcome.receipt.input_bytes == reservation.input_bytes
        assert outcome.receipt.tokens is None
    else:
        assert reason == "STRUCTURED_JSON_INVALID"

    if reason in {"AUTHENTICATION_FAILED", "RATE_LIMITED"}:
        generic = account_output(plan, reservation, ProviderError(caught.value.code))
        assert generic.state == "unknown" and generic.receipt is None


def test_mutation_and_wrong_beta_subtransport_stop_before_http():
    gateway, catalog, calls = fixture(OutputProtocol.BETA_TOOLS)
    request, plan = freeze(gateway, catalog)
    different_schema = {"type": "object"}
    tampered = (
        replace(request, prompt=replace(request.prompt, messages=(ChatMessage("user", "new"),))),
        replace(request, prompt=replace(request.prompt, max_output_tokens=None)),
        replace(request, json_schema=different_schema),
        replace(request, response_envelope_schema=different_schema),
    )
    for altered in tampered:
        with pytest.raises(ProviderError) as caught:
            asyncio.run(gateway.generate_structured(altered))
        assert caught.value.unsent
    with pytest.raises(ProviderError):
        asyncio.run(gateway.generate_text(request.prompt))
    other, _, other_calls = fixture(OutputProtocol.RESPONSES)
    with pytest.raises(ProviderError):
        asyncio.run(other.generate_structured(request))
    assert not calls and not other_calls
    assert plan.decision.capability.route.protocol is OutputProtocol.BETA_TOOLS


def test_context_and_legacy_limits_remain_distinct():
    gateway, catalog, calls = fixture(OutputProtocol.CHAT, window=2048)
    with pytest.raises(OutputUnavailable, match="CONTEXT_LIMIT"):
        freeze(gateway, catalog, count_input=lambda _body: 95999)
    with pytest.raises(ProviderError):
        asyncio.run(gateway.generate_text(replace(PROMPT, max_output_tokens=33000)))
    assert not calls
    request, plan = freeze(gateway, catalog)
    asyncio.run(gateway.generate_structured(request))
    assert plan.decision.output_tokens == 2048
    assert json.loads(calls[0].content)["max_completion_tokens"] == 2048
    _, limited = freeze(gateway, catalog, request=replace(PROMPT, max_output_tokens=384))
    assert limited.decision.output_tokens == 384


def test_specialized_reservation_keeps_full_envelope():
    gateway, catalog, calls = fixture(OutputProtocol.RESPONSES, "missing_usage")
    request, plan = freeze(gateway, catalog, stage_cap=768, count_input=lambda _body: 3000)
    reservation = plan.reservation(uuid4(), tuple(uuid4() for _ in range(4)), stage_tokens=10000)
    outcome = account_output(plan, reservation, asyncio.run(gateway.generate_structured(request)))
    assert json.loads(calls[0].content)["max_output_tokens"] == 768
    assert plan.decision.request_tokens == 3768 and reservation.max_tokens == 10000
    assert outcome.receipt.tokens is None and outcome.state == "returned"
    diagnostics = plan.diagnostic(outcome)
    assert diagnostics["reported_input_tokens"] is None
    assert diagnostics["reported_output_tokens"] is None


@pytest.mark.parametrize("response", ["missing_usage", "auth", "unclassified"])
def test_pg_return_without_usage_holds_tokens_and_duplicate_receipt_is_once(response):
    async def scenario(sessions):
        gateway, catalog, calls = fixture(OutputProtocol.RESPONSES, response)
        request, plan = freeze(gateway, catalog, stage_cap=200)
        async with sessions.begin() as db:
            grant, pools = await seed_capacity(db)
            await query(db, "UPDATE om_run_grants SET token_limit=1000 WHERE id=:id", id=grant)
            reservation = plan.reservation(grant, pools)
            await reserve_dispatch(db, reservation)
            await commit_dispatch_intent(db, reservation)

        if response == "missing_usage":
            outcome = await gateway.generate_structured(request)
        else:
            with pytest.raises(ProviderError) as caught:
                await gateway.generate_structured(request)
            outcome = caught.value
        partial = account_output(plan, reservation, outcome)
        async with sessions.begin() as db:
            assert await settle_dispatch(db, plan.attempt, partial.receipt)
            assert not await settle_dispatch(db, plan.attempt, partial.receipt)
            held = await one(db, "SELECT * FROM om_run_grants WHERE id=:id", id=grant)
            assert held["used_calls"] == 1 and held["reserved_tokens"] == 300
            row = await one(
                db, "SELECT * FROM om_run_settlements WHERE attempt_id=:id", id=plan.attempt,
            )
            assert row["tokens"] is None and row["settled_at"] is None
            assert row["dispatch_state"] == "returned" and row["released_at"] is not None
            assert row["end_evidence"] == partial.receipt.evidence
            assert partial.receipt.http_refused == (response != "missing_usage")
            assert not await one(
                db, "SELECT attempt_id FROM om_run_slots WHERE attempt_id=:id", id=plan.attempt,
            )

        known = account_output(
            plan, reservation,
            TextResult("", plan.decision.capability.route.model, TokenUsage(75, 9)),
        )
        async with sessions.begin() as db:
            assert await settle_dispatch(db, plan.attempt, known.receipt)
            assert not await settle_dispatch(db, plan.attempt, known.receipt)
            settled = await one(db, "SELECT * FROM om_run_grants WHERE id=:id", id=grant)
            assert settled["used_calls"] == 1 and settled["reserved_tokens"] == 0
            assert settled["used_tokens"] == 84
        assert len(calls) == 1

    dbwork(scenario)


def test_reported_overrun_is_counted_and_cannot_be_published():
    gateway, catalog, _ = fixture(OutputProtocol.CHAT)
    _, plan = freeze(gateway, catalog, stage_cap=200)
    reservation = plan.reservation(uuid4(), tuple(uuid4() for _ in range(4)))
    result = TextResult("unused", plan.decision.capability.route.model, TokenUsage(99, 201))
    accounting = account_output(plan, reservation, result)
    assert accounting.receipt.tokens == 300
    assert accounting.reason == "USAGE_EXCEEDS_RESERVATION" and not accounting.publishable


def test_pg_chat_route_checks_real_connection_and_preserves_wire_bound(monkeypatch):
    monkeypatch.setenv("EDUMIND_PRODUCT_MODE", "dynamic")

    async def scenario():
        async with pg_context() as (store, owner, connection_id):
            selection = request_for(owner, connection_id)
            route = OutputRoute(
                str(connection_id), "1", "openai-compatible",
                "https://chosen.test/v1/chat/completions", selection.route.model_id,
                OutputProtocol.CHAT,
            )
            today = datetime.now(timezone.utc).date()
            capability = OutputCapability(
                route, "1", "fixed-pg", today, today, "fixed-count", 80000, 80000, 100,
                44000, "max_tokens", 44000, (ReasoningMode("default"),),
                structured_modes=frozenset({"json_schema"}),
            )
            calls = []

            def respond(wire):
                calls.append(json.loads(wire.content))
                assert wire.headers["Host"] == "chosen.test"
                return httpx.Response(200, json=chat_payload('{"answer":"ok"}'))

            async with build_connection_provider_gateway(
                store, selection, allowed, transport=httpx.MockTransport(respond),
            ) as gateway:
                frozen, plan = freeze(gateway, OutputCatalog([capability]))
                result = await gateway.generate_structured(frozen)
                assert result.value == {"answer": "ok"}
                assert plan.decision.output_tokens == 44000
                assert [body["max_tokens"] for body in calls] == [44000]

    asyncio.run(scenario())
