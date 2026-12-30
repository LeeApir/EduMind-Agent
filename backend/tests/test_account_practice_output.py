"""Exercise daily practice with real settings, queue handlers and isolated PostgreSQL."""

import asyncio
import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from test_basic_quiz_answers import key, paper  # noqa: F401
from test_basic_quiz_api import browsers  # noqa: F401
from test_basic_quiz_generation import PASS
from test_course_generation_jobs import submit
from test_course_output import BASE
from test_course_runtime import PROTOCOL
from test_evaluation_worker import Fixed as Evaluation
from test_free_course_api import database_url, dbwork, migrate  # noqa: F401
from test_learning_evaluation import seed
from test_personalized_generation import Fixed as Personalized
from test_quiz_followup_explanation import item_path, start
from test_quiz_followup_variant import APPROVED, STACK, review_for, url_for

from app.core.credential_crypto import CredentialFailure, encode
from app.services import account_course_output, account_dispatch_scope
from app.services.course_output import INPUT_PROFILE, POLICY_VERSION
from app.services.course_runtime import activate_dispatch, bind_dispatch_scope, dispatch_next
from app.services.course_step_store import JobScope, one, query
from app.services.provider_gateway import ProviderGateway, StructuredResult, TokenUsage


def grant_practice(browser, monkeypatch, *,
                   purposes=("explanation", "variant", "personalized", "evaluation")):
    model = "fixture-v1"
    today = datetime.now(UTC).date().isoformat()
    monkeypatch.setenv("EDUMIND_ACCOUNT_DAILY_DISPATCH", "1")
    monkeypatch.setenv("EDUMIND_CREDENTIAL_ACTIVE_KEY_ID", "fixture")
    monkeypatch.setenv("EDUMIND_CREDENTIAL_KEYRING_JSON", json.dumps({"fixture": encode(b"x" * 32)}))
    monkeypatch.setenv("EDUMIND_ACCOUNT_OUTPUT_CAPABILITIES", json.dumps({
        "policy": POLICY_VERSION,
        "capabilities": [{
            "route": {"route_id": model, "config_version": "1", "provider": "openai_compatible",
                      "endpoint": BASE + "/responses", "model": model, "protocol": "responses"},
            "version": "practice-fixture", "evidence": "synthetic", "verified_on": today,
            "expires_on": today, "input_profile": INPUT_PROFILE, "input_window": 160000,
            "shared_context": 160000, "context_margin": 100, "output_window": 14000,
            "output_parameter": "max_output_tokens", "parameter_ceiling": 32768,
            "structured_modes": ["json_schema"],
        }],
    }))
    provider = browser.post("/api/settings/providers", json={
        "display_name": "Fixed", "provider_type": "openai_compatible", "base_url": BASE,
        "protocol": "responses", "timeout_ms": 10000, "secret": {"api_key": "fixture-practice"},
    })
    assert provider.status_code == 201, provider.text
    saved = browser.post("/api/settings/models", json={
        "provider_id": provider.json()["id"], "model_id": model, "display_name": model,
    })
    assert saved.status_code == 201, saved.text
    routing = browser.get("/api/settings/model-routing")
    updated = browser.put("/api/settings/model-routing", headers={"If-Match": routing.headers["etag"]},
                          json={"default_model_id": saved.json()["id"], "overrides": routing.json()["overrides"]})
    assert updated.status_code == 200, updated.text
    return confirm_purposes(browser, purposes)


def confirm_purposes(browser, purposes):
    scopes = browser.get("/api/settings/dispatch-scopes", params={"purposes": ",".join(purposes)})
    assert scopes.status_code == 200, scopes.text
    options = scopes.json()["scopes"]
    assert {option["purpose"] for option in options} == set(purposes)
    assert all(option["state"] == "available" for option in options)
    grant = browser.post("/api/settings/dispatch-permissions", json={
        "accepted": True, "scope_ids": [option["scope_id"] for option in options],
    })
    assert grant.status_code == 201, grant.text
    return grant


def fixed_worker(owner):
    from scripts.live_demo_courses import loopback_audit
    from scripts.run_daily_5218 import dispatch_process

    sys.addaudithook(loopback_audit)
    actual = account_course_output.responses_gateway
    evaluation = Evaluation()
    personalized = Personalized("success", topic_id="topic-1")

    def factory(profile, base_url, credential):
        wire = actual(profile, base_url, "wire-only")
        if credential == "wire-only":
            return wire
        assert credential == "fixture-practice" and base_url == BASE

        class Fixed:
            output_wire = wire.output_wire

            async def generate_structured(self, request):
                assert request.prompt.output_plan.decision.capability.route.model == "fixture-v1"
                stage = request.stage
                instructions = request.prompt.messages[0].content
                if stage.startswith("learning_profile_evaluation_"):
                    return await evaluation.generate_structured(request)
                if stage == "explain":
                    value = {"text": "B 最后入栈，后进先出，所以应该先弹出 B。"}
                elif "quiz-explanation-review-v1" in instructions:
                    value = PASS
                elif stage == "variant":
                    value = STACK
                elif "novelty" in request.json_schema.get("properties", {}):
                    value = APPROVED
                else:
                    return replace(await personalized.generate_structured(request), model_id="fixture-v1")
                return StructuredResult(value, "fixture-v1", TokenUsage(10, 4))

        return ProviderGateway(Fixed())

    account_course_output.responses_gateway = factory
    asyncio.run(dispatch_process({"database_url": database_url(), "anchor_owner": owner}, os.getppid()))


@contextmanager
def worker_process(owner):
    root = Path(__file__).resolve().parents[2]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join((str(root), str(root / "backend")))}
    with subprocess.Popen(
        [sys.executable, "-B", str(Path(__file__).resolve()), str(owner)],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    ) as child:
        try:
            yield child
        finally:
            if child.poll() is None:
                child.terminate()
            try:
                log, _ = child.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                log, _ = child.communicate(timeout=5)
            assert child.returncode == -15, log


def wait_for(child, predicate):
    end = time.monotonic() + 12
    while time.monotonic() < end and child.poll() is None:
        if predicate():
            return
        time.sleep(0.1)
    assert predicate(), "Independent worker did not reach the expected state"


async def expired_trial(sessions, owner, course):
    async with sessions.begin() as db:
        job, grant = uuid4(), uuid4()
        await query(db, """
            INSERT INTO om_course_jobs(id,user_id,course_id,published_course_id,
                                       idempotency_key,goal,state,progress)
            VALUES (:job,:owner,:course,:course,:key,'fixture','succeeded','{}')
        """, job=job, owner=owner, course=course, key=str(job))
        await query(db, """
            INSERT INTO om_run_grants(id,expires_at,call_limit,byte_limit,token_limit)
            VALUES (:id,clock_timestamp()-interval '1 hour',1,100,100)
        """, id=grant)
        await bind_dispatch_scope(db, JobScope(owner, job), grant=grant)


@pytest.mark.parametrize("trial", [False, True])
def test_daily_account_practice_uses_one_frozen_route(paper, monkeypatch, trial):  # noqa: F811
    first, other, _, _, _, binding, questions = paper
    owner, course, _, _, _ = dbwork(lambda sessions: seed(sessions, paper, None, consent=False))
    if trial:
        dbwork(lambda sessions: expired_trial(sessions, owner, course))
    grant = grant_practice(first, monkeypatch)
    submission, _ = review_for(paper, both_wrong=True)
    explanation_path = item_path(submission, questions[0])
    variant_path = url_for(submission, questions[0]["question_id"])
    practice_path = f"/api/courses/{course}/personalized-practice"
    profile_path = f"/api/courses/{course}/learning-profile"
    assert first.get(explanation_path).json()["state"] == "idle"
    assert other.get(explanation_path).status_code == 404

    for path in (explanation_path, variant_path):
        idem = key()
        accepted = start(first, path, binding, questions[0], headers=idem)
        assert accepted.status_code == 202, accepted.text
        assert start(first, path, binding, questions[0], headers=idem).json() == accepted.json()
    accepted = first.post(practice_path, json={"mode": "smart", "course_version": binding["course_version"]},
                          headers=key())
    assert accepted.status_code == 202, accepted.text
    exercise = practice_path + "/" + accepted.json()["exercise_id"]
    assert first.get("/api/settings/usage").json()["totals"]["total_calls"] == 0

    with worker_process(owner) as child:
        for path in (explanation_path, variant_path, exercise):
            wait_for(child, lambda: first.get(path).json().get("state") == "ready")
        wait_for(child, lambda: first.get(profile_path).json().get("evaluation", {}).get("state") == "ready")

    usage = first.get("/api/settings/usage").json()
    actual_usage = {row["purpose"]: row["total_calls"] for row in usage["courses"]
                    if row["course_id"] == str(course)}
    assert actual_usage == dict.fromkeys(("explanation", "variant", "personalized", "evaluation"), 2)
    assert usage["estimates"] == [] and usage["unpriced_calls"] == 8
    assert other.get("/api/settings/usage").json()["totals"]["total_calls"] == 0

    second_explanation = item_path(submission, questions[1])
    accepted = start(first, second_explanation, binding, questions[1])
    assert accepted.status_code == 202, accepted.text
    permission_path = "/api/settings/dispatch-permissions/" + grant.json()["id"]
    stopped = first.delete(permission_path + "/purposes/evaluation",
                           headers={"If-Match": grant.headers["etag"]})
    assert stopped.status_code == 204, stopped.text
    assert first.get(profile_path).json()["evaluation"]["state"] == "ready"
    revoked = first.delete(permission_path, headers={"If-Match": stopped.headers["etag"]})
    assert revoked.status_code == 204, revoked.text
    with worker_process(owner) as restarted:
        wait_for(restarted, lambda: first.get(second_explanation).json().get("state") == "failed")
        assert not first.get(second_explanation).json()["retryable"]
        assert first.get(profile_path).json()["evaluation"]["state"] == "ready"
    assert first.get("/api/settings/usage").json()["totals"]["total_calls"] == 8


def test_offline_submission_does_not_queue_an_evaluation(paper, monkeypatch):  # noqa: F811
    first, *_ = paper
    owner, course, _, _, _ = dbwork(lambda sessions: seed(sessions, paper, None, consent=False))
    grant_practice(first, monkeypatch)
    monkeypatch.setenv("EDUMIND_ACCOUNT_DAILY_DISPATCH", "0")
    _, review = review_for(paper, both_wrong=True)
    assert review["state"] == "submitted"
    monkeypatch.setenv("EDUMIND_ACCOUNT_DAILY_DISPATCH", "1")

    async def pending(sessions):
        async with sessions() as db:
            return await one(db, "SELECT 1 FROM profile_evaluation_events WHERE owner_id=:owner", owner=owner)

    assert dbwork(pending) is None
    assert first.get(f"/api/courses/{course}/learning-profile").json()["evaluation"]["state"] == "not_generated"


def test_disable_one_purpose_preserves_other_frozen_grants(browsers, monkeypatch):  # noqa: F811
    owner, first, other, _ = browsers
    purposes = account_dispatch_scope.PURPOSES
    grant = grant_practice(first, monkeypatch, purposes=purposes)
    ident = UUID(grant.json()["id"])
    path = f"/api/settings/dispatch-permissions/{ident}"
    disabled_path = path + "/purposes/evaluation"
    assert grant.json()["purposes"] == list(purposes)
    assert first.get("/api/settings/dispatch-permissions").json()["items"] == [grant.json()]
    assert first.get(path).json() == grant.json()

    async def original_bindings(sessions):
        async with sessions.begin() as db:
            return [await account_dispatch_scope.freeze_binding(db, owner, purpose, ident) for purpose in purposes]

    frozen = dbwork(original_bindings)
    revision = grant.headers["etag"]
    assert first.delete(disabled_path).status_code == 428
    assert other.delete(disabled_path, headers={"If-Match": revision}).status_code == 404
    assert first.delete(disabled_path, headers={"If-Match": revision, "Origin": "null"}).status_code == 403
    stopped = first.delete(disabled_path, headers={"If-Match": revision})
    assert stopped.status_code == 204, stopped.text
    updated = stopped.headers["etag"]
    assert revision != updated
    assert first.delete(path + "/purposes/variant", headers={"If-Match": revision}).status_code == 412
    assert first.delete(path, headers={"If-Match": revision}).status_code == 412
    assert first.delete(disabled_path, headers={"If-Match": updated}).headers["etag"] == updated

    detail = first.get(path)
    assert detail.headers["etag"] == updated
    assert detail.json() == {**grant.json(), "disabled_purposes": ["evaluation"]}
    assert first.get("/api/settings/dispatch-permissions").json()["items"] == [detail.json()]
    effective = first.get("/api/settings/model-routing").json()["effective"]
    assert effective["evaluation"]["state"] == "authorization_required"
    assert all(effective[purpose]["state"] == "authorized" for purpose in purposes if purpose != "evaluation")

    async def check_frozen(sessions):
        async with sessions.begin() as db:
            for binding in frozen:
                if binding.purpose == "evaluation":
                    with pytest.raises(CredentialFailure):
                        await account_dispatch_scope.recheck_binding(db, binding)
                else:
                    assert (await account_dispatch_scope.recheck_binding(db, binding))["purpose"] == binding.purpose
            consent = await one(db, """
                SELECT expires_at<=clock_timestamp() AS expired,revoked_at
                FROM profile_evaluation_consents WHERE id=:id AND owner_id=:owner
            """, id=ident, owner=owner)
            assert tuple(consent.values()) == (True, None)

    dbwork(check_frozen)
    assert first.delete(path, headers={"If-Match": updated}).status_code == 204
    assert first.get(path).json()["disabled_purposes"] == list(purposes)
    assert first.get(path).json()["state"] == "revoked"
    assert first.get("/api/settings/usage").json()["totals"]["total_calls"] == 0


def test_overlapping_permissions_close_the_account_purpose(browsers, monkeypatch):  # noqa: F811
    owner, browser, _, _ = browsers
    purposes = account_dispatch_scope.PURPOSES
    prefix = "/api/settings/dispatch-permissions"
    first = grant_practice(browser, monkeypatch, purposes=purposes)
    first_path = f"{prefix}/{first.json()['id']}"

    async def activate(sessions):
        async with sessions.begin() as db:
            await activate_dispatch(db, drained=True)

    dbwork(activate)
    monkeypatch.setenv("EDUMIND_OM_SCHEDULER", "step")
    provider = browser.get("/api/settings/providers").json()["items"][0]["id"]
    setting = "EDUMIND_ACCOUNT_OUTPUT_CAPABILITIES"
    evidence = json.loads(os.environ[setting])
    original = evidence["capabilities"][0]
    evidence["capabilities"].append({
        **original, "route": {**original["route"], "route_id": "other", "model": "fixture-v2"},
    })
    monkeypatch.setenv(setting, json.dumps(evidence))
    model = browser.post("/api/settings/models", json={
        "provider_id": provider, "model_id": "fixture-v2", "display_name": "Other model",
    })
    assert model.status_code == 201, model.text

    def change_handout(ident):
        path = "/api/settings/model-routing"
        before = browser.get(path)
        routing = before.json()
        result = browser.put(path, headers={"If-Match": before.headers["etag"]}, json={
            "default_model_id": routing["default_model_id"],
            "overrides": {**routing["overrides"], "handout": ident},
        })
        assert result.status_code == 200, result.text
        return {key: value["state"] for key, value in result.json()["effective"].items()}

    other_model = model.json()["id"]
    states = change_handout(other_model)
    assert states == {**dict.fromkeys(purposes, "authorized"), "handout": "authorization_required"}
    assert browser.get(first_path).json()["stale_purposes"] == ["handout"]

    # Restore the former model: the first grant's epoch is still stale.
    assert change_handout(None)["handout"] == "authorization_required"
    change_handout(other_model)
    second = confirm_purposes(browser, purposes)
    second_path = f"{prefix}/{second.json()['id']}"
    details = {row["id"]: row for row in browser.get(prefix).json()["items"]}
    assert details[first.json()["id"]]["stale_purposes"] == ["handout"]
    assert details[second.json()["id"]]["stale_purposes"] == []
    stale_close = browser.delete(first_path + "/purposes/classroom",
                                 headers={"If-Match": first.headers["etag"]})
    assert stale_close.status_code == 412, stale_close.text

    async def freeze_classroom(sessions):
        async with sessions.begin() as db:
            return [await account_dispatch_scope.freeze_binding(db, owner, "classroom", UUID(grant.json()["id"]))
                    for grant in (first, second)]

    frozen = dbwork(freeze_classroom)
    queued = submit(browser, {**PROTOCOL, **key()})
    assert queued.status_code == 202, queued.text
    closed = browser.delete(second_path + "/purposes/classroom", headers={"If-Match": second.headers["etag"]})
    assert closed.status_code == 204, closed.text
    for path in (first_path, second_path):
        assert browser.get(path).json()["disabled_purposes"] == ["classroom"]
    assert browser.get(first_path).json()["stale_purposes"] == ["handout"]
    effective = browser.get("/api/settings/model-routing").json()["effective"]
    assert {key: value["state"] for key, value in effective.items()} == {
        **dict.fromkeys(purposes, "authorized"), "classroom": "authorization_required",
    }
    assert submit(browser, {**PROTOCOL, **key()}).status_code == 409

    def unexpected_send(*args):
        pytest.fail("A withdrawn classroom cannot send a provider request")

    monkeypatch.setattr(account_course_output, "responses_gateway", unexpected_send)

    async def check_after_close(sessions):
        async with sessions.begin() as db:
            for binding in frozen:
                with pytest.raises(CredentialFailure):
                    await account_dispatch_scope.recheck_binding(db, binding)
            assert await account_course_output.select_binding(db, owner, "classroom") is None
            for purpose in set(purposes) - {"classroom"}:
                assert await account_course_output.select_binding(db, owner, purpose)
        await dispatch_next(sessions, "classroom")

    dbwork(check_after_close)
    assert browser.get("/api/settings/usage").json()["totals"]["total_calls"] == 0

    reapproved = confirm_purposes(browser, ("classroom",))
    assert reapproved.json()["disabled_purposes"] == []
    old_retry = browser.delete(second_path + "/purposes/classroom", headers={"If-Match": closed.headers["etag"]})
    assert old_retry.status_code == 204
    assert browser.get("/api/settings/model-routing").json()["effective"]["classroom"]["state"] == "authorized"
    assert submit(browser, {**PROTOCOL, **key()}).status_code == 202


if __name__ == "__main__":
    fixed_worker(sys.argv[1])
