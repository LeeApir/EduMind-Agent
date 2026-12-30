"""Exercise the local daily launcher without touching the demo database."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from asyncpg.exceptions import ObjectNotInPrerequisiteStateError
from fastapi.testclient import TestClient
from test_course_topics import user
from test_free_course_api import database_url, dbwork, migrate  # noqa: F401

from app.main import app
from scripts import run_daily_5218
from scripts.daily_5218_policy import (
    DailyPreference,
    PreferenceStore,
    PricingEvidence,
    Purpose,
    catalog_verdict,
    owner_usage,
    weekly_check_due,
)
from scripts.run_daily_5218 import make_app, validate_database


def test_daily_lifecycle(monkeypatch):
    owner = uuid4()
    url = database_url()
    config = {"database_url": url, "anchor_owner": str(uuid4())}
    validate_database(config, rehearsal=True)
    with pytest.raises(ValueError):
        validate_database(config, rehearsal=False)
    monkeypatch.setenv("EDUMIND_DATABASE_URL", url)
    monkeypatch.setenv("EDUMIND_PRODUCT_MODE", "dynamic")
    monkeypatch.setenv("EDUMIND_OM_GENERATION_DEV", "0")
    monkeypatch.setenv("EDUMIND_LOOPBACK_HTTP", "1")
    monkeypatch.setattr(app.router, "lifespan_context", app.router.lifespan_context)
    monkeypatch.setattr(app, "user_middleware", app.user_middleware.copy())
    monkeypatch.setattr(app, "middleware_stack", None)
    from app.core import provider_factory
    for name in ("build_default_provider_gateway", "build_server_provider_gateway"):
        monkeypatch.setattr(provider_factory, name, getattr(provider_factory, name))

    async def setup(sessions):
        async with sessions.begin() as db:
            db.add(user(owner))
        async with sessions() as db:
            result = await owner_usage(db, owner)
            assert result["settled_calls"] == result["unresolved"] == 0
            assert result["provider_invoice"] is None

    dbwork(setup)
    with TestClient(make_app(config, (b"[]", {}), web_port=5297, api_port=8207),
                    base_url="http://127.0.0.1:8207", client=("127.0.0.1", 1234)) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/api/local-editions").status_code == 200
        assert client.get("/api/runtime").json()["code"] == "DATABASE_UNAVAILABLE"
        assert client.get("/ready").status_code == 503
        config["anchor_owner"] = str(owner)
        assert client.get("/ready").json() == {"status": "ready", "generation": False, "shared": True}
        assert client.get("/api/runtime").json() == {"mode": "dynamic"}
        assert client.get("/api/runtime", headers={"X-Forwarded-For": "127.0.0.1"}).status_code == 403

        async def connections_closed(*_args):
            raise ObjectNotInPrerequisiteStateError("database is not accepting connections")

        with monkeypatch.context() as interrupted:
            interrupted.setattr(run_daily_5218, "checked_database", connections_closed)
            assert client.get("/api/runtime").status_code == 503
            assert client.get("/api/local-editions").status_code == 200
        assert client.get("/api/runtime").status_code == 200

    import subprocess
    import sys

    from fastapi import FastAPI
    from app import main

    for dispatch in (False, True, False, True):
        monkeypatch.setattr(main, "app", FastAPI())
        children = []

        def startup():
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
            children.append(child)
            return child

        with TestClient(make_app(config, None, web_port=5297, api_port=8207,
                                 start_worker=startup if dispatch else None),
                        base_url="http://127.0.0.1:8207", client=("127.0.0.1", 1234)) as browser:
            assert browser.get("/ready").json()["generation"] is dispatch
            assert bool(children) is dispatch
            if dispatch:
                children[0].terminate()
                children[0].wait(timeout=5)
                assert browser.get("/ready").json()["generation"] is False
                assert browser.post("/api/om-course-jobs").status_code == 409
                practice = "/api/courses/fixture/personalized-practice"
                variant = "/api/courses/fixture/basic-quiz/submissions/s/items/q/variant"
                for path in (practice, f"{practice}/q/continue", variant, variant.replace("variant", "explanation")):
                    assert browser.post(path).status_code == 409
                assert browser.post(f"{practice}/q/answer").status_code == 404
                assert browser.post(f"{variant}/answer").status_code == 404
        assert all(child.poll() is not None for child in children)


def test_private_preferences_restart_and_isolation(tmp_path):
    tmp_path.chmod(0o700)
    owner = uuid4()
    settings = PreferenceStore(tmp_path)
    assert settings.read(owner).paused
    assert settings.read(uuid4()) == DailyPreference()
    settings.update(owner, lambda old: old.model_copy(update={
        "routes": {Purpose.CLASSROOM: "fixed-route"},
        "monthly_budget_micros": 900,
        "reminder_micros": 700,
    }))
    restored = PreferenceStore(tmp_path).read(owner)
    assert restored.routes == {Purpose.CLASSROOM: "fixed-route"}
    assert restored.monthly_budget_micros == 900
    assert restored.reminder_micros == 700
    assert restored.paused
    assert PreferenceStore(tmp_path).read(uuid4()) == DailyPreference()


def test_catalog_comparisons_do_not_use_stale_or_incompatible_prices():
    now = datetime(2026, 12, 29, tzinfo=UTC)
    evidence = PricingEvidence(
        route="fixture", currency="CNY", unit="million_tokens", tier="standard",
        capability_digest="fixture", source="https://example.invalid/official",
        verified_at=now - timedelta(days=7), expires_at=now + timedelta(days=1),
        input_micros=100, output_micros=200,
    )
    assert weekly_check_due(evidence, now)
    assert catalog_verdict(evidence, None, now=now) == "retain"
    assert catalog_verdict(evidence, None, now=evidence.expires_at) == "paused"
    cheaper = evidence.model_copy(update={"input_micros": 99})
    assert catalog_verdict(evidence, cheaper, now=now) == "adopt"
    for change in ({"output_micros": 201}, {"capability_digest": "changed"}, {"unit": "request"}):
        assert catalog_verdict(evidence, evidence.model_copy(update=change), now=now) == "confirmation_required"


def test_rehearsal_cli_supervises_the_probe_worker(tmp_path):
    import json
    import os
    import shlex
    import socket
    import subprocess
    import sys
    import time
    from contextlib import contextmanager
    from pathlib import Path

    import httpx

    from app.core.credential_crypto import encode
    from app.services.course_output import INPUT_PROFILE, POLICY_VERSION

    root = Path(run_daily_5218.__file__).resolve().parents[1]
    entry = root / "scripts/run_daily_5218.py"
    web = "http://127.0.0.1:5297"
    api = "http://127.0.0.1:8207"
    for port in (5297, 8207):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", port))

    owner = uuid4()

    async def setup(sessions):
        async with sessions.begin() as db:
            db.add(user(owner))

    dbwork(setup)
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"database_url": database_url(), "anchor_owner": str(owner)}))
    config.chmod(0o600)
    fixture = tmp_path / "fixed-calls.log"
    runner = tmp_path / "python-with-fixture"
    runner.write_text("#!/bin/sh\n"
                      f"export PYTHONPATH={shlex.quote(str(tmp_path))}\n"
                      f'exec {shlex.quote(sys.executable)} "$@"\n')
    runner.chmod(0o700)
    # Inject only the fake provider in the CLI's actual worker process. The
    # supervisor still starts the repository entry point and enables its audit.
    (tmp_path / "sitecustomize.py").write_text(f"""
import os
import sys
from pathlib import Path

sys.executable = {str(runner)!r}
if "--account-worker" in sys.argv:
    assert "--rehearsal" in sys.argv
    sys.path.insert(0, {str(root / "backend")!r})
    from app.services import account_probe_worker
    from app.services.provider_gateway import TextResult, TokenUsage

    class Fixed:
        async def generate_text(self, request):
            assert request.messages[0].content == "Reply only with OK."
            with Path({str(fixture)!r}).open("a") as calls:
                print(os.getpid(), file=calls)
            return TextResult("OK", "fixture", TokenUsage(2, 1))

    def gateway(provider, model, secret):
        assert provider["data"]["base_url"] == "https://gateway.example.invalid/v1"
        assert model == "fixture" and secret == "fixture-only"
        return Fixed()

    account_probe_worker.probe_gateway = gateway
""")
    today = datetime.now(UTC).date().isoformat()
    env = {**os.environ, "EDUMIND_CREDENTIAL_ACTIVE_KEY_ID": "fixture",
           "EDUMIND_CREDENTIAL_KEYRING_JSON": json.dumps({"fixture": encode(b"x" * 32)}),
           "EDUMIND_ACCOUNT_OUTPUT_CAPABILITIES": json.dumps({
               "policy": POLICY_VERSION,
               "capabilities": [{
                   "route": {"route_id": "fixture", "config_version": "1", "provider": "openai_compatible",
                             "endpoint": "https://gateway.example.invalid/v1/responses",
                             "model": "fixture", "protocol": "responses"},
                   "version": "rehearsal-fixture", "evidence": "synthetic",
                   "verified_on": today, "expires_on": today, "input_profile": INPUT_PROFILE,
                   "input_window": 16000, "shared_context": 16000, "context_margin": 100,
                   "output_window": 4000, "output_parameter": "max_output_tokens",
                   "parameter_ceiling": 4000, "structured_modes": [],
               }],
           })}

    @contextmanager
    def launch(*flags):
        with (tmp_path / ("-".join(flags) + ".log")).open("w+") as log:
            process = subprocess.Popen([str(runner), "-B", str(entry), str(config), "--rehearsal", *flags],
                                       cwd=root, env=env, stdout=log, stderr=log)
            try:
                yield process
            finally:
                exited = process.poll()
                if exited is None:
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)
                        raise
                log.seek(0)
                assert exited is None, log.read()

    def await_http(process, browser, url, expected):
        deadline = time.monotonic() + 15
        while process.poll() is None and time.monotonic() < deadline:
            try:
                response = browser.get(url, timeout=1)
                if response.status_code == 200 and expected(response):
                    return
            except httpx.TransportError:
                pass
            time.sleep(0.1)
        pytest.fail(f"CLI did not reach expected state for {url}")

    with httpx.Client(trust_env=False, headers={"Origin": web}) as browser, launch("--web") as frontend:
        await_http(frontend, browser, web + "/", lambda response: 'id="app"' in response.text)
        with launch() as stopped:
            await_http(stopped, browser, api + "/ready", lambda r: r.json()["generation"] is False)
            assert browser.get(api + "/api/runtime", headers={"X-Forwarded-For": "127.0.0.1"}).status_code == 403
            guest = browser.post(web + "/api/auth/guest")
            assert guest.status_code == 201, guest.text
            browser.headers["X-CSRF-Token"] = guest.json()["csrf_token"]
            account = browser.post(web + "/api/auth/register", json={
                "identifier": uuid4().hex, "password": "rehearsal only password 48254",
            })
            assert account.status_code == 201, account.text
            browser.headers["X-CSRF-Token"] = account.json()["csrf_token"]
            provider = browser.post(web + "/api/settings/providers", json={
                "display_name": "Fixture", "provider_type": "openai_compatible",
                "base_url": "https://gateway.example.invalid/v1", "protocol": "responses",
                "timeout_ms": 10000, "secret": {"api_key": "fixture-only"},
            })
            assert provider.status_code == 201, provider.text
            path = f"{web}/api/settings/providers/{provider.json()['id']}/test"
            ident = str(uuid4())
            body = {"operation_id": ident, "consent": {
                "accepted": True, "config_version": 1, "model_id": "fixture", "data_categories": ["probe"],
            }}
            assert browser.post(path, json=body).status_code == 409
            assert not fixture.exists()
        with launch("--enable-account-dispatch") as active:
            await_http(active, browser, api + "/ready", lambda r: r.json()["generation"] is True)
            submitted = browser.post(path, json=body)
            assert submitted.status_code == 200 and submitted.json()["state"] == "unknown", submitted.text
            receipt_path = f"{path}/{ident}"
            await_http(active, browser, receipt_path, lambda r: r.json()["state"] == "succeeded")
            worker = int(fixture.read_text().strip())
            assert worker != active.pid
        with pytest.raises(ProcessLookupError):
            os.kill(worker, 0)
        with launch("--enable-account-dispatch") as restarted:
            await_http(restarted, browser, api + "/ready", lambda r: r.json()["generation"] is True)
            receipt = browser.get(receipt_path)
            assert browser.post(path, json=body).json() == receipt.json()
            assert receipt.json()["state"] == "succeeded"
            assert browser.get(web + "/api/settings/usage").json()["totals"]["total_calls"] == 1
            assert fixture.read_text().splitlines() == [str(worker)]
