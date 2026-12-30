"""Verify the local launcher hook without binding a demo port or using real credentials."""

import ast
import asyncio
import json
import os
import socket
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from test_course_output import configure
from test_deepseek_responses import response

from app.core import provider_factory
from app.core.config import ProviderSettings
from app.core.provider_target import TargetPolicy
from app.services import deepseek_responses, demo_quiz_launch
from app.services.course_output import SETTING, require_course_output, require_practice_output
from app.services.demo_home import DemoHome
from app.services.generation_output_policy import OutputProtocol, OutputRoute
from app.services.practice_output import prepare_output
from app.services.provider_gateway import (
    ChatMessage,
    ProviderError,
    ProviderErrorCode,
    StructuredRequest,
    TextRequest,
)
from scripts.prepare_demo_quiz_5218 import render_launch, render_live


def test_companion_lifespan_and_write_gate(monkeypatch, tmp_path: Path):
    scope_path = tmp_path / "scope.json"
    scope_path.touch(mode=0o600)
    eligible, pending, later = (str(uuid4()) for _ in range(3))
    scope_path.write_text(json.dumps({
        "owner": str(uuid4()),
        "courses": {eligible: "c" * 64, pending: None, later: None},
    }))
    route = OutputRoute(
        "fixed", "1", "deepseek", "https://fixture.invalid/v1/responses", "fixed-model",
        OutputProtocol.RESPONSES,
    )
    monkeypatch.setattr(
        demo_quiz_launch, "require_practice_output",
        lambda: (SimpleNamespace(routes={route.protocol: route}), route.protocol),
    )
    monkeypatch.setattr(demo_quiz_launch, "configured_practice", lambda factory: factory)
    monkeypatch.setattr(demo_quiz_launch, "POLL_SECONDS", 0.005)
    monkeypatch.setenv("EDUMIND_PRODUCT_MODE", "dynamic")
    monkeypatch.setenv("EDUMIND_OM_GENERATION_DEV", "1")
    calls = []

    async def dispatch(sessions, *, gateway_factory, demo):
        calls.append((sessions, demo))
        return False

    monkeypatch.setattr(demo_quiz_launch, "dispatch_next", dispatch)
    app = FastAPI()

    @asynccontextmanager
    async def continuation_only(application):
        yield {"database_runtime": SimpleNamespace(factory="fixture")}

    def provider(**kwargs):
        raise AssertionError("Start and read must never build a provider")

    original = """app.router.lifespan_context=continuation_only
@app.middleware('http')
async def local_only(request, call_next):
    if request.method in ('POST','PUT'):
        allowed_write=False
        if not allowed_write:
            return JSONResponse({'code':'DEMO_CONTINUATION_ONLY'},409)
    return await call_next(request)
"""
    rendered = render_live(original, scope_path)
    assert "demo_quiz_scope=attach_demo_quiz" in rendered
    assert "and not demo_quiz_scope.permits_path(request)" in rendered
    app.router.lifespan_context = continuation_only
    scope = demo_quiz_launch.attach_demo_quiz(
        app, str(scope_path), provider, route.model, ContextVar("sending", default=False),
        ContextVar("worker_context", default=False),
    )

    @app.middleware("http")
    async def local_only(request, call_next):
        if request.method in ("POST", "PUT") and not scope.permits_path(request):
            return JSONResponse({"code": "DEMO_CONTINUATION_ONLY"}, 409)
        return await call_next(request)

    @app.api_route("/api/courses/{course}/basic-quiz/{action}", methods=["GET", "POST", "PUT"])
    async def mock_quiz():
        return {"hit": True}

    @app.post("/other")
    async def other():
        raise AssertionError("Unrelated writes must remain blocked")

    path = f"/api/courses/{eligible}/basic-quiz"
    with TestClient(app) as client:
        assert client.get(path + "/draft").status_code == 200
        assert client.put(path + "/draft").status_code == 200
        assert client.post(path + "/submissions").status_code == 200
        assert client.post(path.replace(eligible, pending) + "/prepare").status_code == 409
        assert client.put(path + "/prepare").status_code == 409
        assert client.post("/other").status_code == 409
        assert calls == []
        monkeypatch.setenv("EDUMIND_OM_GENERATION_DEV", "0")
        scope.enable_file.touch(mode=0o600)
        assert not scope.enabled()
        monkeypatch.setenv("EDUMIND_OM_GENERATION_DEV", "1")
        # Poll the real background worker without introducing external services.
        for _ in range(20):
            if calls:
                break
            client.portal.call(asyncio.sleep, 0.01)
        assert calls and calls[0] == ("fixture", scope)
        scope.enable_file.unlink()
        stopped = len(calls)
        client.portal.call(asyncio.sleep, 0.025)
        assert len(calls) == stopped


def test_predecessor_guard_tracks_checked_launcher(tmp_path):
    previous = tmp_path / "previous" / "launch.py"
    previous.parent.mkdir()
    source = """sys.path[:0]=[str(D),str(L)]
if switching:
 assert listener(8198)==pid and capture('ps','-p',str(pid),'-o','args=')""" + (
        ".endswith(str(Path('/older/launch2.py'))+' run')"
    ) + """
 assert sys.argv[1]=='switch'
 if idle:
  assert listener(8198)==pid
  os.kill(pid,signal.SIGTERM)
"""
    previous.write_text(source)
    output = tmp_path / "next"
    launch = render_launch(source, output, previous)
    assert f"sys.path[:0]=[{str(output)!r},str(D),str(L)]" in launch
    assert "/older/launch2.py" not in launch and launch.count("verify_predecessor()") == 3
    assert launch.index("verify_predecessor()", launch.index("if idle:")) < launch.index("os.kill")
    guard = next(node for node in ast.walk(ast.parse(launch)) if isinstance(node, ast.FunctionDef))
    process = {"pid": 42, "command": f"python -B {previous} run"}
    namespace = {
        "Path": Path, "pid": 42, "listener": lambda port: process["pid"],
        "capture": lambda *args: process["command"],
    }
    exec(compile(ast.Module(body=[guard], type_ignores=[]), "guard", "exec"), namespace)
    verify = namespace["verify_predecessor"]
    verify()
    for command in ["python -B /older/launch2.py run", f"python -B {previous} probe",
                    f"python -B /other{previous} run"]:
        process["command"] = command
        with pytest.raises(RuntimeError):
            verify()
    process["command"] = f"python -B {previous} run"
    process["pid"] = 43
    with pytest.raises(RuntimeError):
        verify()
    process["pid"] = 42
    previous.write_text(source + "# changed")
    with pytest.raises(RuntimeError):
        verify()
    with pytest.raises(ValueError):
        render_launch(source, output, previous)

    # T184 may use an original template with a separately pinned T182 predecessor.
    actual = sha256(previous.read_bytes()).hexdigest()
    next_launch = render_launch(source, output, previous, predecessor_digest=actual)
    assert actual in next_launch and "'home.enabled'" in next_launch
    with pytest.raises(ValueError, match="Predecessor source mismatch"):
        render_launch(source, output, previous, predecessor_digest="0" * 64)


def test_rendered_worker_dns_and_fixed_http(monkeypatch, tmp_path):
    worker_context = ContextVar("worker", default=False)
    sending = ContextVar("sending", default=False)
    host, ip = "api.deepseek.test", "8.8.8.8"
    model = "deepseek-flash"
    scope_path = tmp_path / "scope.json"
    scope_path.touch(mode=0o600)
    scope_path.write_text(json.dumps({
        "owner": str(uuid4()), "courses": {str(uuid4()): "a" * 64 for _ in range(3)},
    }))
    scope_path.with_suffix(".enabled").touch(mode=0o600)
    provider = provider_factory.build_default_provider_gateway
    configure(monkeypatch, None, model=model, structured_adapter=object())
    profile = json.loads(os.environ[SETTING])
    profile["capabilities"][0]["route"].update(
        provider="deepseek", endpoint=f"https://{host}/responses",
    )
    monkeypatch.setenv(SETTING, json.dumps(profile))
    monkeypatch.setenv("EDUMIND_PRODUCT_MODE", "dynamic")
    monkeypatch.setenv("EDUMIND_OM_GENERATION_DEV", "1")
    monkeypatch.setattr(provider_factory, "get_provider_settings",
                        lambda: ProviderSettings(f"https://{host}", "fixture-only", model))
    monkeypatch.setattr(provider_factory, "target_policy_from_environment", TargetPolicy)
    dns_events, sends = [], []

    def resolve(name, port, **kwargs):
        if not worker_context.get() or name != host or port != 443:
            raise PermissionError("DNS denied")
        dns_events.append(sending.get())
        return [(2, 1, 6, "", (ip, 443))]

    def respond(request):
        assert worker_context.get() and sending.get()
        assert str(request.url) == f"https://{ip}/responses"
        assert request.headers["Host"] == host
        sends.append(request.method)
        return httpx.Response(200, json=response('{"answer":"ok"}'))

    adapter = deepseek_responses.DeepSeekResponsesAdapter
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(deepseek_responses, "DeepSeekResponsesAdapter",
                        lambda *a, **kw: adapter(*a, transport=httpx.MockTransport(respond), **kw))
    grant = {
        "id": uuid4(), "current": True, "revoked": False, "authorization_kind": "trial",
        "call_limit": 3, "byte_limit": 50000, "token_limit": 50000,
        **{f"{prefix}_{unit}": 0 for prefix in ("reserved", "used")
           for unit in ("calls", "bytes", "tokens")},
    }
    active = {"owner_id": uuid4(), "course_id": uuid4(), "course_version": "a" * 64,
              "stage": "topics", "grant_id": grant["id"]}

    async def receipt(*args, **kwargs):
        return active

    async def authorized(*args, **kwargs):
        return grant

    monkeypatch.setattr(demo_quiz_launch, "one", receipt)
    monkeypatch.setattr(demo_quiz_launch, "authorized_stage", authorized)

    @asynccontextmanager
    async def transaction():
        yield object()

    @asynccontextmanager
    async def continuation_only(application):
        yield {"database_runtime": SimpleNamespace(factory=SimpleNamespace(begin=transaction))}

    async def exercise():
        finished = asyncio.Event()
        errors = []

        async def dispatch(sessions, *, gateway_factory, demo):
            try:
                assert worker_context.get() and not sending.get()
                request = StructuredRequest(
                    TextRequest(messages=(ChatMessage(role="user", content="fixture"),)),
                    {"type": "object", "properties": {"answer": {"type": "string"}},
                     "required": ["answer"], "additionalProperties": False},
                    stage="topics",
                )
                request = prepare_output(gateway_factory, request, grant, uuid4(), "topics", 30)
                gateway = gateway_factory()
                grant["revoked"] = True
                with pytest.raises(ProviderError):
                    await gateway.generate_structured(request)
                assert sends == [] and not sending.get()
                grant["revoked"] = False
                result = await gateway.generate_structured(request)
                assert result.value == {"answer": "ok"}
                assert not sending.get()
                demo.enable_file.unlink()
                with pytest.raises(ProviderError):
                    await gateway.generate_structured(request)
            except Exception as error:
                errors.append(error)
            finally:
                finished.set()
            return False

        monkeypatch.setattr(demo_quiz_launch, "dispatch_next", dispatch)
        app = FastAPI()
        source = render_live(
            "app.router.lifespan_context=continuation_only\n"
            "if False:\n        if not allowed_write:\n            pass\n", scope_path,
        )
        exec(compile(source, "fixture-live.py", "exec"), {
            "app": app, "continuation_only": continuation_only, "MODEL": model,
            "sending": sending, "worker_context": worker_context,
            "provider": provider,
        })
        scope = app.state.demo_quiz_scope
        without_schema = json.loads(os.environ[SETTING])
        without_schema["capabilities"][0]["structured_modes"] = []
        monkeypatch.setenv(SETTING, json.dumps(without_schema))
        assert not scope.enabled()
        monkeypatch.setenv(SETTING, json.dumps(profile))
        async with app.router.lifespan_context(app):
            await asyncio.wait_for(finished.wait(), 2)
        if errors:
            raise errors[0]
        assert not worker_context.get() and not sending.get()
        with pytest.raises(ProviderError) as denied:
            provider()
        assert denied.value.code == ProviderErrorCode.INVALID_TARGET

    asyncio.run(exercise())
    assert dns_events == [False, False, True]
    assert sends == ["POST"]

def test_home_permit_requires_independent_structured_evidence(monkeypatch, tmp_path):
    configure(monkeypatch, None, model="deepseek-flash", structured_adapter=object())
    structured = json.loads(os.environ[SETTING])
    structured["capabilities"][0]["route"]["provider"] = "deepseek"
    text = json.loads(json.dumps(structured))
    text["capabilities"][0]["structured_modes"] = []
    monkeypatch.setenv(SETTING, json.dumps(text))
    monkeypatch.setenv("EDUMIND_PRODUCT_MODE", "dynamic")
    monkeypatch.setenv("EDUMIND_OM_GENERATION_DEV", "1")
    monkeypatch.setenv("EDUMIND_OM_CLASSROOM_CONTINUATION", "1")
    monkeypatch.delenv("EDUMIND_COURSE_FUTURE_OUTPUT_APPROVALS", raising=False)
    owner = uuid4()
    path = tmp_path / "home.json"
    enabled = tmp_path / "enabled"
    for filename in ("home.json", "enabled", "scope.enabled", "home.enabled"):
        (tmp_path / filename).touch(mode=0o600)
    home = DemoHome(path, owner, enabled, "deepseek-flash")
    assert home.permit() is None
    original = require_course_output(OutputProtocol.RESPONSES)
    with pytest.raises(ProviderError):
        require_practice_output()
    monkeypatch.setenv("EDUMIND_DEMO_QUIZ_OUTPUT_CAPABILITIES", json.dumps(structured))
    profile, _ = require_practice_output()
    limit = {"call_limit": 10, "byte_limit": 500000, "token_limit": 500000}
    document = {
        "owner": str(owner),
        "approval_id": str(uuid4()),
        "course_limit": 1,
        "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        "output": profile.responses_approval,
        **dict.fromkeys(("classroom", "topics", "questions", "review"), limit),
    }
    path.write_text(json.dumps(document))
    assert home.permit() is not None
    assert require_course_output(OutputProtocol.RESPONSES).responses_approval == (
        original.responses_approval
    )
    changed = json.loads(json.dumps(structured))
    changed["capabilities"][0]["route"]["config_version"] = "different"
    monkeypatch.setenv("EDUMIND_DEMO_QUIZ_OUTPUT_CAPABILITIES", json.dumps(changed))
    assert home.permit() is None
    monkeypatch.setenv("EDUMIND_DEMO_QUIZ_OUTPUT_CAPABILITIES", json.dumps(structured))
    path.with_suffix(".enabled").unlink()
    assert home.permit() is None
