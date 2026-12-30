"""Managed classroom and handout output policy with fixed model replies."""

import json
from dataclasses import replace
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_course_generation_jobs import (  # noqa: F401
    account,
    configure_widget_repair,
    setup,
    submit,
)
from test_course_runtime import PROTOCOL, drain_classroom, owner_scope, runtime  # noqa: F401
from test_free_course_api import dbwork, migrate  # noqa: F401

from app.core.config import ProviderSettings
from app.core.provider_target import ProviderTargetGuard, TargetPolicy
from app.main import app
from app.models.course_generation_job import CourseGenerationJob
from app.services.course_output import INPUT_PROFILE, SETTING
from app.services.course_runtime import dispatch_next
from app.services.course_step_store import one, query
from app.services.deepseek_responses import DeepSeekResponsesAdapter
from app.services.generation_output_policy import POLICY_VERSION, OutputProtocol
from app.services.provider_gateway import ProviderGateway, TokenUsage

BASE = "https://fixture.invalid/v1"


def configure(
    monkeypatch, adapter, *, model="fixture-course", window=14000, version="1",
    structured_adapter=None,
):
    today = datetime.now(timezone.utc).date().isoformat()
    monkeypatch.setenv("EDUMIND_OM_SCHEDULER", "step")
    if structured_adapter is not None:
        monkeypatch.setenv("EDUMIND_PROVIDER_STRUCTURED_TRANSPORT", "responses_json_schema")
    monkeypatch.setenv(SETTING, json.dumps({
        "policy": POLICY_VERSION,
        "capabilities": [{
            "route": {
                "route_id": "course", "config_version": version, "provider": "fixture",
                "endpoint": BASE + "/responses", "model": model, "protocol": "responses",
            },
            "version": "fixture-v1", "evidence": "synthetic",
            "verified_on": today, "expires_on": today, "input_profile": INPUT_PROFILE,
            "input_window": 160000, "shared_context": 160000, "context_margin": 100,
            "output_window": window, "output_parameter": "max_output_tokens",
            "parameter_ceiling": 32768,
            "structured_modes": ["json_schema"] if structured_adapter is not None else [],
        }],
    }))
    return bind_fixed_gateway(
        monkeypatch, adapter, content_output_tokens=9500 if window > 9500 else None,
        structured_adapter=structured_adapter,
    )


def bind_fixed_gateway(
    monkeypatch, adapter, *, content_output_tokens=None, structured_adapter=None,
):
    captured = []

    def build(*, output_routes=None):
        if output_routes is None:
            return ProviderGateway(adapter)
        route = output_routes[OutputProtocol.RESPONSES]
        settings = ProviderSettings(BASE, "fixture-secret", route.model)
        guard = ProviderTargetGuard(BASE, TargetPolicy(), resolver=lambda _h, _p: ())
        wire = DeepSeekResponsesAdapter(settings, guard, output_route=route)

        class Fixed:
            output_wire = wire.output_wire

            async def generate_text(self, request):
                assert request.output_plan is not None
                captured.append((request, wire.output_wire(request)))
                result = await adapter.generate_text(request)
                usage = result.usage
                if (
                    usage is not None and content_output_tokens is not None
                    and "Content Generator" in request.messages[0].content
                ):
                    usage = TokenUsage(usage.input_tokens, content_output_tokens)
                return replace(result, model_id=route.model, usage=usage)

            async def generate_structured(self, request):
                assert structured_adapter is not None and request.prompt.output_plan is not None
                wire.output_wire(request)
                result = await structured_adapter.generate_structured(request)
                return replace(result, model_id=route.model)

        return ProviderGateway(Fixed())

    monkeypatch.setattr("app.core.provider_factory.build_default_provider_gateway", build)
    return captured


@pytest.mark.parametrize(("model", "window"), [("fixture-large", 14000), ("fixture-small", 2600)])
def test_pg_managed_classroom_and_handout_share_route_policy(
    runtime, monkeypatch, model, window,  # noqa: F811
):
    adapter, _ = runtime
    adapter.scene_types = ["slide", "interactive", "quiz"]
    configure_widget_repair(adapter)
    adapter.failure = ""
    captured = configure(monkeypatch, adapter, model=model, window=window)
    monkeypatch.setenv("EDUMIND_OM_CONTENT_PREFETCH", "1")
    client = TestClient(app, base_url="https://testserver")
    headers = {**account(client), **PROTOCOL}
    created = submit(client, headers)
    assert created.status_code == 202, created.text
    scope = owner_scope(client, created.json())

    async def exercise(sessions):
        # Each turn rebuilds the production runner and resumes from PG.
        assert await dispatch_next(sessions, "classroom")
        assert await drain_classroom(sessions)
        assert await dispatch_next(sessions, "handout")
        async with sessions() as db:
            row = await db.get(CourseGenerationJob, scope.job)
            assert row.state == "succeeded" and row.progress["handout"]["status"] == "ready"
            for request, wire in captured:
                plan = request.output_plan
                receipt = await one(
                    db, "SELECT * FROM om_run_settlements WHERE attempt_id=:id", id=plan.attempt,
                )
                assert receipt["reserved_tokens"] == plan.decision.request_tokens
                assert receipt["reserved_bytes"] == plan.decision.input_bytes
                assert request.max_output_tokens == wire.body["max_output_tokens"] == window
                assert plan.decision.capability.route.model == model

    dbwork(exercise)
    assert len(captured) == 8
    assert {request.output_plan.step for request, _ in captured} == {
        "outline", "content", "actions", "handout",
    }
    assert len(adapter.simulation_prompts) == 1
    assert submit(client, headers).json()["course_id"] == created.json()["course_id"]


def test_pg_managed_route_change_stops_before_reserving(runtime, monkeypatch):  # noqa: F811
    adapter, _ = runtime
    captured = configure(monkeypatch, adapter)
    client = TestClient(app, base_url="https://testserver")
    headers = {**account(client), "Idempotency-Key": str(uuid4()), **PROTOCOL}
    created = submit(client, headers)
    assert created.status_code == 202, created.text
    scope = owner_scope(client, created.json())
    configure(monkeypatch, adapter, model="different-model", version="2")

    async def exercise(sessions):
        assert await dispatch_next(sessions, "classroom")
        async with sessions() as db:
            row = await db.get(CourseGenerationJob, scope.job)
            assert row.state == "failed" and row.failure_code == "PROVIDER_CAPABILITY_UNAVAILABLE"
            attempts = await query(
                db, "SELECT id FROM om_run_attempts WHERE job_id=:job", job=scope.job,
            )
            assert attempts.all() == []

    dbwork(exercise)
    assert not captured and not adapter.calls


@pytest.mark.parametrize("invalid", [None, "", "broken", '{"policy":"generation-output-v1"}'])
def test_pg_new_step_requires_verified_capability(runtime, monkeypatch, invalid):  # noqa: F811
    adapter, builds = runtime
    if invalid is None:
        monkeypatch.delenv(SETTING, raising=False)
    else:
        monkeypatch.setenv(SETTING, invalid)
    monkeypatch.setenv("EDUMIND_OM_SCHEDULER", "step")
    client = TestClient(app, base_url="https://testserver")
    headers = {**account(client), **PROTOCOL}
    rejected = submit(client, headers)
    assert rejected.status_code == 409
    assert rejected.json()["code"] == "PROVIDER_CAPABILITY_UNAVAILABLE"

    async def exercise(sessions):
        owner = client.get("/api/auth/session").json()["user"]["id"]
        async with sessions() as db:
            assert not await one(db, "SELECT id FROM om_course_jobs WHERE user_id=:id", id=owner)
    dbwork(exercise)
    assert not adapter.calls and not builds


@pytest.mark.parametrize("protocol", ["responses", "chat"])
def test_account_classroom_and_handout_use_frozen_route(runtime, monkeypatch, protocol):
    from test_basic_quiz_worker import FixedQuizGateway
    from test_course_topics import STACK

    from app.core.credential_crypto import encode
    from app.services.basic_quiz_worker import dispatch_next as dispatch_quiz
    from app.services.course_topics import read_topic_work
    from app.services import account_course_output

    adapter, _ = runtime
    endpoint = BASE + ("/responses" if protocol == "responses" else "/chat/completions")
    adapter.failure = ""
    configure_widget_repair(adapter)
    adapter.scene_types = ["slide", "slide"]
    quiz = FixedQuizGateway()
    narration = iter(text for _, text in STACK)
    monkeypatch.setenv("EDUMIND_OM_SCHEDULER", "step")
    monkeypatch.setenv("EDUMIND_ACCOUNT_DAILY_DISPATCH", "1")
    monkeypatch.setenv("EDUMIND_CREDENTIAL_ACTIVE_KEY_ID", "fixture")
    monkeypatch.setenv("EDUMIND_CREDENTIAL_KEYRING_JSON", '{"fixture":"' + encode(b"x" * 32) + '"}')
    today = datetime.now(timezone.utc).date().isoformat()
    capabilities = []
    for name, modes in (("lesson-model", ["json_schema"]), ("handout-model", []),
                        ("quiz-model", ["json_schema"])):
        capabilities.append({
            "route": {"route_id": name, "config_version": "1", "provider": "openai_compatible",
                      "endpoint": endpoint, "model": name, "protocol": protocol},
            "version": "fixture-" + name, "evidence": "synthetic",
            "verified_on": today, "expires_on": today, "input_profile": INPUT_PROFILE,
            "input_window": 160000, "shared_context": 160000, "context_margin": 100,
            "output_window": 14000, "output_parameter": "max_output_tokens" if protocol == "responses" else "max_tokens",
            "parameter_ceiling": 32768, "structured_modes": modes,
        })
    monkeypatch.setenv("EDUMIND_ACCOUNT_OUTPUT_CAPABILITIES", json.dumps({
        "policy": POLICY_VERSION, "capabilities": capabilities,
    }))
    actual = account_course_output.responses_gateway
    sent = []

    def factory(profile, base_url, key):
        if key == "wire-only":
            return actual(profile, base_url, key)
        assert key == "account-fixture-only" and base_url == BASE
        route = profile.routes[OutputProtocol(protocol)]

        class Fixed:
            output_wire = actual(profile, base_url, "wire-only").output_wire

            async def generate_text(self, request):
                assert request.output_plan.decision.capability.route == route
                sent.append(route.model)
                result = await adapter.generate_text(request)
                if request.output_plan.step == "actions":
                    actions = json.loads(result.text)
                    for item in actions:
                        if item["type"] == "text":
                            item["content"] = next(narration)
                    result = replace(result, text=json.dumps(actions, ensure_ascii=False))
                return replace(result, model_id=route.model, usage=TokenUsage(40, 20))

            async def generate_structured(self, request):
                assert request.prompt.output_plan.decision.capability.route == route
                sent.append(route.model)
                result = await quiz.generate_structured(request)
                return replace(result, model_id=route.model)

        return ProviderGateway(Fixed())

    monkeypatch.setattr(account_course_output, "responses_gateway", factory)
    from app.core.database import database_lifespan

    # Exercise only the selected turns, without racing the app's normal background workers.
    monkeypatch.setattr(app.router, "lifespan_context", database_lifespan)
    with TestClient(app, base_url="https://testserver") as browser:
        headers = {**account(browser), **PROTOCOL}
        initial = submit(browser, headers)
        assert initial.status_code == 409, initial.text
        providers = "/api/settings/providers"
        created_provider = browser.post(providers, headers=headers, json={
            "display_name": "Fixed", "provider_type": "openai_compatible", "base_url": BASE,
            "protocol": "responses" if protocol == "responses" else "chat_completions", "timeout_ms": 10000, "secret": {"api_key": "account-fixture-only"},
        })
        assert created_provider.status_code == 201, created_provider.text
        provider_id = created_provider.json()["id"]
        models = []
        for model in ("lesson-model", "handout-model", "quiz-model"):
            result = browser.post("/api/settings/models", headers=headers, json={
                "provider_id": provider_id, "model_id": model, "display_name": model,
            })
            assert result.status_code == 201, result.text
            models.append(result.json()["id"])
        routing = browser.get("/api/settings/model-routing")
        overrides = dict.fromkeys(routing.json()["overrides"])
        overrides["handout"] = models[1]
        overrides["basic_quiz"] = models[2]
        changed = browser.put("/api/settings/model-routing",
                              headers={**headers, "If-Match": routing.headers["etag"]},
                              json={"default_model_id": models[0], "overrides": overrides})
        assert changed.status_code == 200, changed.text
        scopes = browser.get("/api/settings/dispatch-scopes?purposes=classroom,handout,basic_quiz").json()["scopes"]
        assert [scope["state"] for scope in scopes] == ["available", "available", "available"]
        grant = browser.post("/api/settings/dispatch-permissions", headers=headers, json={
            "accepted": True, "scope_ids": [scope["scope_id"] for scope in scopes],
        })
        assert grant.status_code == 201, grant.text
        created = submit(browser, headers)
        assert created.status_code == 202, created.text
        scope = owner_scope(browser, created.json())

        async def exercise(sessions):
            for _ in range(20):
                classroom = await dispatch_next(sessions, "classroom")
                handout = await dispatch_next(sessions, "handout")
                if not classroom and not handout:
                    break
            async with sessions() as db:
                row = await db.get(CourseGenerationJob, scope.job)
                assert row.state == "succeeded", row.failure_code
                assert row.progress["handout"]["status"] == "ready"
                course = row.course_id
                source = (await read_topic_work(db, scope.owner, course)).source
                scene_ids = [scene["id"] for scene in source.classroom["scenes"]]
                assert len(scene_ids) == 2

            original = quiz.generate_structured

            async def quiz_response(request):
                response = await original(request)
                if request.stage == "topics":
                    for candidate, ident in zip(response.value["topics"], scene_ids, strict=True):
                        candidate["scenes"][0]["scene_id"] = ident
                return response

            quiz.generate_structured = quiz_response

            def unavailable():
                pytest.fail("Account quiz must not use the deployment default provider")

            for _ in range(3):
                if not await dispatch_quiz(sessions, gateway_factory=unavailable):
                    async with sessions() as db:
                        failures = (await query(db, """
                            SELECT stage,reason FROM basic_quiz_build_failures WHERE course_id=:course
                        """, course=course)).all()
                    pytest.fail(f"Quiz stopped after {quiz.stages!r}: {failures!r}")
            async with sessions() as db:
                paper = await one(db, "SELECT id FROM basic_quiz_papers WHERE course_id=:course",
                                  course=course)
                assert paper is not None

        dbwork(exercise)
        assert set(sent) == {"lesson-model", "handout-model", "quiz-model"}
        usage = browser.get("/api/settings/usage").json()
        assert usage["totals"]["total_calls"] == len(sent)
        assert {item["model_id"] for item in usage["models"]} == set(sent)
        assert {item["purpose"] for item in usage["courses"]} == {"classroom", "handout", "basic_quiz"}
        assert submit(browser, headers).status_code == 200
        assert browser.get("/api/settings/usage").json()["totals"] == usage["totals"]

        # An old paused v2 job with a trial grant is never picked up automatically.
        monkeypatch.setenv("EDUMIND_ACCOUNT_DAILY_DISPATCH", "0")
        configure(monkeypatch, adapter)
        old = submit(browser, {**headers, "Idempotency-Key": str(uuid4())})
        assert old.status_code == 202
        old_scope = owner_scope(browser, old.json())

        async def pause_old(sessions):
            from app.services.course_protocol import DemoJobs

            selected = DemoJobs(old_scope.owner, [old_scope.job], None)
            for _ in range(3):
                assert await dispatch_next(sessions, "classroom", demo=selected)
            async with sessions.begin() as db:
                row = await db.get(CourseGenerationJob, old_scope.job)
                assert row.prefix_count == 1
                row.state = "failed"
                row.failure_code = "INTERRUPTED"
                row.progress = {**row.progress, "resume_blocker": None, "request_pending": False,
                                "handout": {"status": "failed", "error": "INTERRUPTED", "retry_allowed": True}}
                row.progress.pop("generation_output_binding")
                await query(db, """
                    UPDATE om_run_branches SET state='paused' WHERE job_id=:job
                """, job=old_scope.job)
                await query(db, """
                    UPDATE om_run_grants SET authorization_kind='trial',call_limit=3,
                        byte_limit=500000,token_limit=600000,expires_at=now()-interval '1 day'
                    WHERE id=(SELECT grant_id FROM om_runtime_jobs WHERE job_id=:job)
                """, job=old_scope.job)
                ledger = (await query(db, """
                    SELECT r.attempt_id,r.grant_id,r.receipt_digest,r.calls,r.tokens
                    FROM om_run_settlements r JOIN om_run_attempts a ON a.id=r.attempt_id
                    WHERE a.job_id=:job ORDER BY r.attempt_id
                """, job=old_scope.job)).all()
                assert len(ledger) == 3
                return row.class_rev, ledger

        revision, ledger = dbwork(pause_old)
        old_url = "/api/om-course-jobs/" + old.json()["course_id"]
        prefix = browser.get(old_url + "/classroom", headers=PROTOCOL).json()["classroom"]["scenes"]
        assert len(prefix) == 1
        narration = iter([STACK[1][1]])
        monkeypatch.setenv("EDUMIND_ACCOUNT_DAILY_DISPATCH", "1")
        old_path = "/api/om-course-jobs/" + old.json()["course_id"] + "/resume"
        command_headers = {**headers, "X-Course-Revision": str(revision), "Idempotency-Key": str(uuid4())}
        assert browser.post(old_path, headers=command_headers).status_code == 409
        command = {"account_permission_id": grant.json()["id"]}
        before = browser.get(old_url, headers=PROTOCOL).json()
        assert before["continuation"]["reason"] == "authorization_required"
        assert not before["resume_available"]
        def card_for(course):
            listing = browser.get("/api/course-library", params={"scope": "personal"})
            assert listing.status_code == 200, listing.text
            return next(card for card in listing.json()["items"] if card["course_id"] == course)

        def check_projection(eligible):
            card = card_for(old.json()["course_id"])
            status = browser.get(old_url, headers=PROTOCOL).json()
            handout = browser.get(old_url + "/handout", headers=PROTOCOL).json()
            assert ("resume_generation" in card["actions"]) is eligible
            assert card["resume_reason"] == (None if eligible else "not_safe")
            assert (status["continuation"]["reason"] == "authorization_required") is eligible
            assert not status["resume_available"] and not handout["retry_available"]
            assert (handout["retry_blocker"] == "TRIAL_AUTHORIZATION_UNAVAILABLE") is eligible

        check_projection(True)

        async def revoke_old(sessions, revoked):
            async with sessions.begin() as db:
                await query(db, "UPDATE om_run_grants SET revoked=:revoked WHERE id=:grant",
                            revoked=revoked, grant=ledger[0].grant_id)

        dbwork(lambda sessions: revoke_old(sessions, True))
        check_projection(False)
        assert browser.post(old_path, headers=command_headers, json=command).status_code == 409
        dbwork(lambda sessions: revoke_old(sessions, False))
        check_projection(True)

        async def change_legacy_expiry(sessions, expired):
            async with sessions.begin() as db:
                await query(db, """
                    UPDATE om_run_grants SET expires_at=now()+(:days * interval '1 day')
                    WHERE id=:grant
                """, days=-1 if expired else 1, grant=ledger[0].grant_id)

        dbwork(lambda sessions: change_legacy_expiry(sessions, False))
        check_projection(False)
        assert browser.post(old_path, headers=command_headers).status_code == 409
        assert browser.post(old_path, headers=command_headers, json=command).status_code == 409
        dbwork(lambda sessions: change_legacy_expiry(sessions, True))
        check_projection(True)
        with TestClient(app, base_url="https://testserver") as foreign:
            foreign_headers = {**account(foreign), **PROTOCOL, "X-Course-Revision": str(revision)}
            assert foreign.post(old_path, headers=foreign_headers, json=command).status_code == 404
        assert browser.post(old_path, headers=command_headers,
                            json={"account_permission_id": str(uuid4())}).status_code == 409
        resumed = browser.post(old_path, headers=command_headers, json=command)
        assert resumed.status_code == 202, resumed.text
        assert resumed.json()["course_id"] == old.json()["course_id"]
        assert browser.post(old_path, headers=command_headers, json=command).status_code == 200
        assert browser.post(old_path, headers=command_headers).status_code == 409

        async def finish_old(sessions):
            assert await drain_classroom(sessions)
            async with sessions() as db:
                row = await db.get(CourseGenerationJob, old_scope.job)
                assert row.state == "succeeded", row.failure_code
                assert row.published_course_id == row.course_id
                for entry in ledger:
                    result = await one(db, """
                        SELECT attempt_id,grant_id,receipt_digest,calls,tokens
                        FROM om_run_settlements WHERE attempt_id=:attempt
                    """, attempt=entry.attempt_id)
                    assert tuple(result.values()) == tuple(entry)

        dbwork(finish_old)
        refreshed = browser.get(old_url + "/classroom", headers=PROTOCOL).json()
        assert refreshed["job"]["status"] == "succeeded"
        assert refreshed["classroom"]["scenes"][:1] == prefix
        assert len(refreshed["classroom"]["scenes"]) == 2
        handout = browser.get(old_url + "/handout", headers=PROTOCOL).json()
        assert handout["status"] == "failed"
        assert not handout["retry_available"] and handout["retry_blocker"] == "TRIAL_AUTHORIZATION_UNAVAILABLE"
        retry_headers = {**headers, "X-Course-Revision": str(handout["revision"]),
                         "Idempotency-Key": str(uuid4())}
        retry = browser.post(old_url + "/handout/retry", headers=retry_headers, json=command)
        assert retry.status_code == 202, retry.text
        assert browser.post(old_url + "/handout/retry", headers=retry_headers, json=command).status_code == 200

        async def finish_handout(sessions):
            assert await dispatch_next(sessions, "handout")

        dbwork(finish_handout)
        assert browser.get(old_url + "/handout", headers=PROTOCOL).json()["status"] == "ready"
        usage = browser.get("/api/settings/usage").json()
        assert usage["totals"]["total_calls"] == len(sent)
        assert usage["totals"]["total_tokens"] == 60 * (len(sent) - 3) + 60

        # A genuinely lost legacy request retains its original attempt and blocks rebinding.
        monkeypatch.setenv("EDUMIND_ACCOUNT_DAILY_DISPATCH", "0")
        lost_adapter = type(adapter)()
        lost_adapter.failure = "timeout"
        configure(monkeypatch, lost_adapter)
        lost = submit(browser, {**headers, "Idempotency-Key": str(uuid4())})
        assert lost.status_code == 202
        lost_scope = owner_scope(browser, lost.json())

        async def lose_request(sessions):
            from app.services.course_protocol import DemoJobs

            selected = DemoJobs(lost_scope.owner, [lost_scope.job], None)
            for _ in range(2):
                assert await dispatch_next(sessions, "classroom", demo=selected)
            async with sessions() as db:
                row = await db.get(CourseGenerationJob, lost_scope.job)
                assert row.failure_code == "UNKNOWN_RESULT"
                receipt = await one(db, """
                    SELECT r.attempt_id,r.grant_id,r.dispatch_state,r.settled_at
                    FROM om_run_settlements r JOIN om_run_attempts a ON a.id=r.attempt_id
                    WHERE a.job_id=:job AND r.dispatch_state='unknown'
                """, job=lost_scope.job)
                assert receipt is not None and receipt["settled_at"] is None
                return row.class_rev, tuple(receipt.values())

        lost_revision, unresolved = dbwork(lose_request)
        monkeypatch.setenv("EDUMIND_ACCOUNT_DAILY_DISPATCH", "1")
        lost_url = "/api/om-course-jobs/" + lost.json()["course_id"] + "/resume"
        lost_headers = {**headers, "X-Course-Revision": str(lost_revision), "Idempotency-Key": str(uuid4())}
        assert browser.post(lost_url, headers=lost_headers, json=command).status_code == 409
        assert not browser.get(lost_url.removesuffix("/resume"), headers=PROTOCOL).json()["resume_available"]
        assert "resume_generation" not in card_for(lost.json()["course_id"])["actions"]

        async def check_loss(sessions):
            async with sessions() as db:
                current = await one(db, """
                    SELECT attempt_id,grant_id,dispatch_state,settled_at
                    FROM om_run_settlements WHERE attempt_id=:attempt
                """, attempt=unresolved[0])
                assert tuple(current.values()) == unresolved

        dbwork(check_loss)
        for _ in range(3):
            extra = submit(browser, {**headers, "Idempotency-Key": str(uuid4())})
            assert extra.status_code == 202
        repeat_scope = browser.get("/api/settings/dispatch-scopes?purposes=classroom").json()["scopes"]
        repeated = browser.post("/api/settings/dispatch-permissions", headers=headers, json={
            "accepted": True, "scope_ids": [scope["scope_id"] for scope in repeat_scope],
        })
        assert repeated.status_code == 201, repeated.text
        permission_path = "/api/settings/dispatch-permissions/" + repeated.json()["id"]
        assert browser.delete(permission_path + "/purposes/classroom",
                              headers={**headers, "If-Match": repeated.headers["etag"]}).status_code == 204
        routing = browser.get("/api/settings/model-routing").json()["effective"]
        assert routing["classroom"]["state"] == "authorization_required"
        assert routing["handout"]["state"] == routing["basic_quiz"]["state"] == "authorized"
        assert submit(browser, {**headers, "Idempotency-Key": str(uuid4())}).status_code == 409
        assert browser.post(old_path, headers={**command_headers, "Idempotency-Key": str(uuid4())},
                            json=command).status_code == 409

        async def after_revocation(sessions):
            while await dispatch_next(sessions, "classroom"):
                pass

        dbwork(after_revocation)
        dbwork(check_loss)
        assert browser.get("/api/settings/usage").json()["totals"] == usage["totals"]


def test_account_resume_openapi_matches_runtime():
    from pathlib import Path

    contract = json.loads((Path(__file__).resolve().parents[2] / "docs/api/openapi.yaml").read_text())
    runtime = app.openapi()
    for operation in ("resume", "handout/retry"):
        path = "/api/om-course-jobs/{course_id}/" + operation
        schema = contract["paths"][path]["post"]["requestBody"]["content"]["application/json"]["schema"]
        ref = runtime["paths"][path]["post"]["requestBody"]["content"]["application/json"]["schema"]
        actual = runtime["components"]["schemas"][ref["anyOf"][0]["$ref"].split("/")[-1]]
        assert schema["properties"].keys() == actual["properties"].keys()
        assert schema["additionalProperties"] is actual["additionalProperties"] is False
        assert actual["properties"]["account_permission_id"]["anyOf"][0]["format"] == "uuid"
