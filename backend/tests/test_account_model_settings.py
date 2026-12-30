"""Exercise account-local envelopes through the authenticated HTTP entry point."""

from uuid import UUID, uuid4

import pytest
from test_account_isolation import register
from test_accounts import client, credentials, guest
from test_free_course_api import database_url, dbwork, migrate  # noqa: F401

from app.core.credential_crypto import CredentialFailure, encode
from app.services import account_model_settings as store

SETTINGS = "/api/settings"


def test_credentials_routing_and_relogin(monkeypatch):
    monkeypatch.setenv("EDUMIND_DATABASE_URL", database_url())
    monkeypatch.setenv("EDUMIND_CREDENTIAL_ACTIVE_KEY_ID", "fixture")
    monkeypatch.setenv("EDUMIND_CREDENTIAL_KEYRING_JSON", '{"fixture":"' + encode(b"x" * 32) + '"}')
    import json
    from datetime import UTC, datetime

    from app.services import account_dispatch_scope
    from app.services.course_output import INPUT_PROFILE
    from app.services.generation_output_policy import POLICY_VERSION

    today = datetime.now(UTC).date().isoformat()
    monkeypatch.setenv("EDUMIND_ACCOUNT_OUTPUT_CAPABILITIES", json.dumps({
        "policy": POLICY_VERSION,
        "capabilities": [{
            "route": {"route_id": "static-not-a-provider-uuid", "config_version": "1",
                      "provider": "openai_compatible", "endpoint": "https://gateway.example.invalid/v1/responses",
                      "model": "fixed-text", "protocol": "responses"},
            "version": "fixture-v1", "evidence": "synthetic",
            "verified_on": today, "expires_on": today, "input_profile": INPUT_PROFILE,
            "input_window": 16000, "shared_context": 16000, "context_margin": 100,
            "output_window": 4000, "output_parameter": "max_output_tokens",
            "parameter_ceiling": 4000, "structured_modes": ["json_schema"],
        }, {
            "route": {"route_id": "static-text-route", "config_version": "1",
                      "provider": "openai_compatible", "endpoint": "https://gateway.example.invalid/v1/responses",
                      "model": "text-only", "protocol": "responses"},
            "version": "fixture-text", "evidence": "synthetic",
            "verified_on": today, "expires_on": today, "input_profile": INPUT_PROFILE,
            "input_window": 16000, "shared_context": 16000, "context_margin": 100,
            "output_window": 4000, "output_parameter": "max_output_tokens",
            "parameter_ceiling": 4000, "structured_modes": [],
        }],
    }))
    auth = credentials(uuid4().hex)
    with client() as first, client() as other:
        uid = UUID(guest(first))
        signed_up = first.post("/api/auth/register", json=auth)
        assert signed_up.status_code == 201
        first.headers["X-CSRF-Token"] = signed_up.json()["csrf_token"]
        register(other)
        provider = first.post(SETTINGS + "/providers", json={
            "display_name": "Fixture", "provider_type": "openai_compatible",
            "base_url": "https://Gateway.example.invalid:443/v1/", "protocol": "responses",
            "timeout_ms": 10000, "secret": {"api_key": "fixture-key"},
        })
        assert provider.status_code == 201, provider.text
        assert provider.headers["etag"] == '"provider-1"'
        assert "fixture-key" not in provider.text
        assert provider.json()["base_url"] == "https://gateway.example.invalid/v1"
        pid = UUID(provider.json()["id"])
        path = f"{SETTINGS}/providers/{pid}"
        assert other.get(path).status_code == 404
        assert other.patch(path, json={"secret": None}).status_code == 404
        assert first.patch(path, json={"secret": None}).status_code == 428

        async def inspect(sessions):
            async with sessions() as db:
                row = await store.get(db, uid, "provider", pid)
                assert b"fixture-key" not in row["envelope"]
                assert store.unseal(uid, row) == {"api_key": "fixture-key"}
                forged = {**row, "data": {**row["data"], "base_url": "https://other.invalid"}}
                with pytest.raises(CredentialFailure):
                    store.unseal(uid, forged)

        dbwork(inspect)
        model = first.post(SETTINGS + "/models", json={
            "provider_id": str(pid), "model_id": "fixed-text",
            "display_name": "Fixed", "capability_preferences": {"structured_output": True},
        })
        assert model.status_code == 201, model.text
        assert model.json()["effective_capabilities"] == []
        mid = model.json()["id"]
        assert first.delete(path, headers={"If-Match": '"provider-1"'}).status_code == 409
        route = first.get(SETTINGS + "/model-routing")
        overrides = dict.fromkeys(route.json()["overrides"])
        assigned = first.put(SETTINGS + "/model-routing",
                             headers={"If-Match": route.headers["etag"]},
                             json={"default_model_id": mid, "overrides": overrides})
        assert assigned.status_code == 200, assigned.text
        assert len(assigned.json()["effective"]) == 7
        assert all(row["inherited"] and row["resolved_model_id"] == mid
                   for row in assigned.json()["effective"].values())
        assert first.delete(f"{SETTINGS}/models/{mid}",
                            headers={"If-Match": '"model-1"'}).status_code == 409
        text_model = first.post(SETTINGS + "/models", json={
            "provider_id": str(pid), "model_id": "text-only", "display_name": "Text",
        })
        assert text_model.status_code == 201
        overrides["handout"] = text_model.json()["id"]
        override_result = first.put(
            SETTINGS + "/model-routing", headers={"If-Match": assigned.headers["etag"]},
            json={"default_model_id": mid, "overrides": overrides},
        )
        assert override_result.status_code == 200
        handout = first.get(SETTINGS + "/dispatch-scopes?purposes=handout").json()["scopes"][0]
        assert handout["state"] == "available" and handout["capability_version"] == "fixture-text"
        scope_path = SETTINGS + "/dispatch-scopes?purposes=explanation"
        scopes = first.get(scope_path).json()["scopes"]
        permission = first.post(SETTINGS + "/dispatch-permissions",
                                json={"accepted": True, "scope_ids": [scopes[0]["scope_id"]]})
        assert permission.status_code == 201, permission.text
        permission_path = f'{SETTINGS}/dispatch-permissions/{permission.json()["id"]}'
        assert other.get(permission_path).status_code == 404
        assert first.get(permission_path).json()["state"] == "active"
        pending_scope = first.get(scope_path).json()["scopes"][0]["scope_id"]
        assert first.post("/api/auth/logout").status_code == 204
        assert first.get(path).status_code == 401

    async def freeze_after_logout(sessions):
        async with sessions.begin() as db:
            return await account_dispatch_scope.freeze_binding(
                db, uid, "explanation", UUID(permission.json()["id"])
            )

    frozen = dbwork(freeze_after_logout)
    with client() as next_session:
        guest(next_session)
        logged_in = next_session.post("/api/auth/login", json=auth)
        assert logged_in.status_code == 200
        next_session.headers["X-CSRF-Token"] = logged_in.json()["csrf_token"]
        got = next_session.get(path)
        assert got.json()["credential_state"] == "configured"
        assert "no-store" in got.headers["cache-control"]
        moved = next_session.patch(path, headers={"If-Match": got.headers["etag"]},
                                   json={"base_url": "https://new.example.invalid/v1"})
        assert moved.status_code == 200, moved.text
        stale = next_session.post(SETTINGS + "/dispatch-permissions",
                                  json={"accepted": True, "scope_ids": [pending_scope]})
        async def no_old_dispatch(sessions):
            async with sessions.begin() as db:
                with pytest.raises(CredentialFailure, match="unavailable"):
                    await account_dispatch_scope.recheck_binding(db, frozen)

        dbwork(no_old_dispatch)
        assert stale.status_code == 409 and stale.json()["code"] == "SCOPE_STALE"
        assert next_session.get(permission_path).json()["state"] == "stale"
        assert next_session.delete(permission_path, headers={"If-Match": '"permission-1"'}).status_code == 204
        assert moved.json()["credential_state"] == "missing"
        assert next_session.patch(path, headers={"If-Match": got.headers["etag"]},
                                  json={"display_name": "stale"}).status_code == 412
        replaced = next_session.patch(path, headers={"If-Match": moved.headers["etag"]},
                                      json={"secret": {"api_key": "replacement"}})
        assert replaced.json()["credential_state"] == "configured"
        revoked = next_session.patch(path, headers={"If-Match": replaced.headers["etag"]},
                                     json={"secret": None})
        assert revoked.json()["credential_state"] == "missing"


def test_probe_receipts_usage_and_stop(monkeypatch):
    from app.services import account_probe_worker
    from app.services.provider_gateway import TextResult, TokenUsage

    calls = []
    monkeypatch.setenv("EDUMIND_DATABASE_URL", database_url())
    monkeypatch.setenv("EDUMIND_PRODUCT_MODE", "dynamic")
    monkeypatch.setenv("EDUMIND_CREDENTIAL_ACTIVE_KEY_ID", "fixture")
    monkeypatch.setenv("EDUMIND_CREDENTIAL_KEYRING_JSON", '{"fixture":"' + encode(b"x" * 32) + '"}')

    class FixedGateway:
        async def generate_text(self, request):
            calls.append(request)
            if len(calls) == 2:
                raise TimeoutError
            return TextResult("OK", "fixture", TokenUsage(11, 2))

    monkeypatch.setattr(account_probe_worker, "probe_gateway", lambda *args: FixedGateway())
    with client() as browser, client() as other:
        register(browser)
        register(other)
        retired = browser.post("/api/providers/connections", json={"secret": "discard"})
        assert retired.status_code == 410
        assert browser.post("/api/providers/connections", headers={"Origin": "null"}).status_code == 403
        response = browser.post(SETTINGS + "/providers", json={
            "display_name": "Fixture", "provider_type": "deepseek",
            "base_url": "https://api.deepseek.com/v1", "protocol": "responses",
            "timeout_ms": 10000, "secret": {"api_key": "fixture-key"},
        })
        assert response.status_code == 201
        path = f'{SETTINGS}/providers/{response.json()["id"]}/test'
        body = {"operation_id": str(uuid4()), "consent": {
            "accepted": True, "config_version": 1, "model_id": "fixture", "data_categories": ["probe"],
        }}
        assert browser.post(path, json=body).status_code == 409
        monkeypatch.setenv("EDUMIND_ACCOUNT_WORKER_READY", "1")
        submitted = browser.post(path, json=body)
        assert submitted.status_code == 200, submitted.text
        assert submitted.json()["state"] == "unknown" and not calls
        assert dbwork(account_probe_worker.dispatch_probe)
        submitted = browser.get(path + "/" + body["operation_id"])
        assert submitted.json()["state"] == "succeeded"
        assert submitted.json()["capabilities_verified"] == ["text"]
        assert browser.post(path, json=body).json() == submitted.json()
        unknown = {**body, "operation_id": str(uuid4())}
        assert browser.post(path, json=unknown).json()["state"] == "unknown"
        assert dbwork(account_probe_worker.dispatch_probe)
        assert not dbwork(account_probe_worker.dispatch_probe)
        receipt_path = path + "/" + unknown["operation_id"]
        assert other.get(receipt_path).status_code == 404
        assert browser.get(receipt_path).json()["state"] == "unknown"
        assert browser.post(path, json=unknown).json()["state"] == "unknown"
        blocked = browser.post(path, json={**body, "operation_id": str(uuid4())})
        assert blocked.status_code == 409 and blocked.json()["code"] == "PROBE_UNRESOLVED"
        assert len(calls) == 2
        assert calls[0].messages[0].content == "Reply only with OK."
        usage = browser.get(SETTINGS + "/usage").json()
        assert usage["totals"]["total_calls"] == usage["unpriced_calls"] == 2
        assert usage["totals"]["total_tokens"] == 13
        assert usage["totals"]["estimated_calls"] == 0
        assert usage["models"][0]["model_id"] == "fixture"
        assert usage["estimates"] == [] and usage["courses"] == []
        assert other.get(SETTINGS + "/usage").json()["totals"]["total_calls"] == 0
        budget = browser.get(SETTINGS + "/budget")
        paused = browser.patch(SETTINGS + "/budget", headers={"If-Match": budget.headers["etag"]},
                               json={"paused": True, "limits": [{"currency": "CNY", "reminder_amount_micros": 20}]})
        assert paused.status_code == 200
        assert browser.post(path, json={**body, "operation_id": str(uuid4())}).status_code == 409
        assert len(calls) == 2

def test_optional_local_estimate_is_channel_exact_and_fail_open(monkeypatch):
    from app.services.local_model_estimates import estimate

    conf = {"provider_type": "deepseek", "base_url": "https://api.deepseek.com/v1", "protocol": "responses"}
    monkeypatch.setenv("EDUMIND_LOCAL_MODEL_PRICES", """[{
        "provider_type":"deepseek","base_url":"https://api.deepseek.com/v1","protocol":"responses",
        "model_id":"fixture","currency":"CNY","input_micros_per_million":1000000,
        "output_micros_per_million":2000000
    }]""")
    assert estimate(provider=conf, model="fixture", prompt_tokens=11, completion_tokens=2) == ("CNY", 15)
    for channel, name in (({**conf, "base_url": "https://proxy.invalid/v1"}, "fixture"),
                          (conf, "different")):
        assert estimate(provider=channel, model=name, prompt_tokens=11, completion_tokens=2) == (None, None)
    monkeypatch.setenv("EDUMIND_LOCAL_MODEL_PRICES", "invalid")
    assert estimate(provider=conf, model="fixture", prompt_tokens=11, completion_tokens=2) == (None, None)


def test_responses_probe_uses_pinned_target_and_fixed_body(monkeypatch):
    import asyncio
    import json

    import httpx

    from app.services import account_probe_worker
    from app.core.provider_target import ProviderTargetGuard, TargetPolicy
    from app.services.deepseek_responses import DeepSeekResponsesAdapter
    from app.services.provider_probe import PROBE_PROMPT

    requests = []

    def response(request):
        requests.append(request)
        assert request.url.host == "8.8.8.8"
        assert request.headers["host"] == "gateway.example.invalid"
        assert request.extensions["sni_hostname"] == "gateway.example.invalid"
        assert request.url.path == "/v1/responses"
        assert request.headers["authorization"] == "Bearer fixture-only"
        body = json.loads(request.content)
        assert body["model"] == "model-fixture" and body["max_output_tokens"] == 8
        assert "Reply only with OK." in request.content.decode()
        return httpx.Response(200, json={"status": "completed", "model": "model-fixture",
            "output": [{"type": "message", "status": "completed", "role": "assistant",
                        "content": [{"type": "output_text", "text": "OK"}]}]})

    def adapter(settings, guard):
        fixed = ProviderTargetGuard(guard.base_url, TargetPolicy("cloud"),
                                    resolver=lambda *_args: ("8.8.8.8",))
        return DeepSeekResponsesAdapter(settings, fixed, transport=httpx.MockTransport(response))

    monkeypatch.setattr(account_probe_worker, "target_policy_from_environment", lambda: TargetPolicy("cloud"))
    monkeypatch.setattr(account_probe_worker, "DeepSeekResponsesAdapter", adapter)
    gateway = account_probe_worker.probe_gateway({"data": {"base_url": "https://gateway.example.invalid/v1"}},
                                                   "model-fixture", "fixture-only")
    assert asyncio.run(gateway.generate_text(PROBE_PROMPT)).text == "OK"
    assert len(requests) == 1

def test_chat_probe_uses_pinned_openai_adapter(monkeypatch):
    import asyncio
    import json

    import httpx

    from app.services import account_probe_worker
    from app.core.provider_target import ProviderTargetGuard, TargetPolicy
    from app.services.account_chat_probe import AccountChatProbe
    from app.services.provider_probe import PROBE_PROMPT

    seen = []

    def respond(request):
        seen.append(request)
        assert request.url.host == "8.8.8.8"
        assert request.url.path == "/v1/chat/completions"
        assert request.headers["host"] == "gateway.example.invalid"
        assert request.extensions["sni_hostname"] == "gateway.example.invalid"
        assert request.headers["authorization"] == "Bearer fixture-only"
        body = json.loads(request.content)
        assert body["model"] == "fixture" and body["max_tokens"] == 8 and body["stream"] is False
        assert body["messages"] == [{"role": "user", "content": "Reply only with OK."}]
        return httpx.Response(200, json={"model": "fixture", "choices": [
            {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "OK"}}
        ]})

    def operation(settings, guard):
        fixed = ProviderTargetGuard(guard.base_url, TargetPolicy("cloud"), resolver=lambda *_: ("8.8.8.8",))
        return AccountChatProbe(settings, fixed, transport=httpx.MockTransport(respond))

    monkeypatch.setattr(account_probe_worker, "target_policy_from_environment", lambda: TargetPolicy("cloud"))
    monkeypatch.setattr(account_probe_worker, "AccountChatProbe", operation)
    gateway = account_probe_worker.probe_gateway(
        {"data": {"base_url": "https://gateway.example.invalid/v1", "protocol": "chat_completions"}},
        "fixture", "fixture-only",
    )
    assert asyncio.run(gateway.generate_text(PROBE_PROMPT)).text == "OK"
    assert len(seen) == 1


def test_probe_consumed_by_separate_process(monkeypatch):
    import subprocess
    import sys

    monkeypatch.setenv("EDUMIND_DATABASE_URL", database_url())
    monkeypatch.setenv("EDUMIND_PRODUCT_MODE", "dynamic")
    monkeypatch.setenv("EDUMIND_ACCOUNT_WORKER_READY", "1")
    monkeypatch.setenv("EDUMIND_CREDENTIAL_ACTIVE_KEY_ID", "fixture")
    monkeypatch.setenv("EDUMIND_CREDENTIAL_KEYRING_JSON", '{"fixture":"' + encode(b"x" * 32) + '"}')
    child = """
import asyncio
import sys

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.database import create_database_engine
from app.services import account_probe_worker as worker
from app.services.provider_gateway import TextResult, TokenUsage
from scripts.live_demo_courses import loopback_audit

sys.addaudithook(loopback_audit)


class Fixed:
    async def generate_text(self, request):
        assert request.messages[0].content == 'Reply only with OK.'
        return TextResult('OK', 'fixture', TokenUsage(9, 1))


def fixed(row, model, key):
    assert sys.argv[1] == 'pending'
    assert model == 'fixture' and key == 'fixture-key'
    return Fixed()


async def run():
    worker.probe_gateway = fixed
    engine = create_database_engine()
    try:
        ran = await worker.dispatch_probe(async_sessionmaker(engine, expire_on_commit=False))
        assert ran is (sys.argv[1] != 'empty')
    finally:
        await engine.dispose()


asyncio.run(run())
"""
    with client() as browser:
        register(browser)
        created = browser.post(SETTINGS + "/providers", json={
            "display_name": "Fixture", "provider_type": "openai_compatible",
            "base_url": "https://fixture.invalid/v1", "protocol": "responses",
            "timeout_ms": 10000, "secret": {"api_key": "fixture-key"},
        })
        assert created.status_code == 201
        path = f'{SETTINGS}/providers/{created.json()["id"]}/test'
        body = {"operation_id": str(uuid4()), "consent": {
            "accepted": True, "config_version": 1, "model_id": "fixture", "data_categories": ["probe"],
        }}
        result = browser.post(path, json=body)
        assert result.status_code == 200 and result.json()["state"] == "unknown"
        readback = path + "/" + body["operation_id"]
        assert browser.get(readback).json()["state"] == "unknown"
        subprocess.run([sys.executable, "-c", child, "pending"], check=True, timeout=15)
        assert browser.get(readback).json()["state"] == "succeeded"
        assert browser.post(path, json=body).json()["state"] == "succeeded"
        subprocess.run([sys.executable, "-c", child, "empty"], check=True, timeout=15)
        assert browser.get(SETTINGS + "/usage").json()["totals"]["total_calls"] == 1

        second = {**body, "operation_id": str(uuid4())}
        assert browser.post(path, json=second).status_code == 200
        provider_path = path.removesuffix("/test")
        version = browser.get(provider_path).headers["etag"]
        assert browser.patch(provider_path, headers={"If-Match": version},
                             json={"secret": None}).status_code == 200
        subprocess.run([sys.executable, "-c", child, "revoked"], check=True, timeout=15)
        assert browser.get(path + "/" + second["operation_id"]).json()["state"] == "failed"
        assert browser.get(SETTINGS + "/usage").json()["totals"]["total_calls"] == 1
