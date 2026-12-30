import json
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_basic_quiz_api import browsers  # noqa: F401
from test_basic_quiz_product import product_publication
from test_course_topics import STACK, FixedAdapter, candidate
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_practice_output import Replay

from app.api.personalized_practice import router
from app.core.provider_factory import build_default_provider_gateway
from app.services import course_mastery
from app.services.course_step_settlement import TerminalReceipt, settle_dispatch
from app.services.course_step_store import one, query
from app.services.course_topics import extract_topics, read_topic_work, save_topics
from app.services.personalized_jobs import POLICY_ENV, grant_id
from app.services.personalized_worker import dispatch_practice
from app.services.practice_output import configured_practice
from app.services.provider_gateway import (
    ProviderError,
    ProviderErrorCode,
    ProviderGateway,
    StructuredResult,
    TokenUsage,
)


class Fixed:
    def __init__(self, mode, *, topic_id="scene-topic-1"):
        self.mode = mode
        self.topic_id = topic_id
        self.steps = []

    async def generate_structured(self, request):
        self.steps.append(request.stage)
        payload = json.loads(request.prompt.messages[-1].content)
        if request.stage == "generate":
            if self.mode == "unknown":
                raise ProviderError(ProviderErrorCode.TIMEOUT)
            assert payload["target"]["id"] == self.topic_id
            value = {
                "kind": "fill", "prompt": "先入栈 A 再入栈 B，先弹出哪个？答一个字母。",
                "options": [], "answer": "B", "explanation": "后进先出。",
                "topic_ids": [payload["target"]["id"]],
                "dimensions": {"difficulty": "基础理解", "importance": "核心",
                               "novelty": "课堂同类题", "breadth": "单知识点"},
            }
        elif self.mode == "malformed_review":
            value = {}
        else:
            value = {
                "review_version": "basic-quiz-item-review-v1",
                "material_version": payload["material_version"],
                "batch_digest": payload["batch_digest"],
                "combination": "checked", "relationships": [],
                "items": [{"address": payload["items"][0]["address"], "verdict": "pass",
                           "issues": []}],
            }
        return StructuredResult(value, "fixed", TokenUsage(5, 3))


@pytest.mark.parametrize("mode", [
    "success", "malformed_review", "unknown", "revoked", "budget", "limited", "unconfigured",
])
def test_personalized_generation_fixed_gateway(browsers, monkeypatch, mode):  # noqa: F811
    owner, browser, other, _ = browsers
    limits = {"calls": 2, "input_bytes": 100_000, "tokens": 200_000}
    policy = {"generate": {**limits, "calls": 2}, "review": limits}
    if mode == "budget":
        policy["generate"]["tokens"] = 1
    monkeypatch.setenv(POLICY_ENV, json.dumps(policy))

    async def seed(sessions):
        return await product_publication(sessions, owner, automatic=False)

    course, version, parent = dbwork(seed)
    app = FastAPI()
    app.include_router(router)
    start = f"/api/courses/{course}/personalized-practice"
    headers = {**browser.headers, "Idempotency-Key": uuid4().hex}
    with TestClient(app, base_url="https://testserver", cookies=browser.cookies) as client:
        req = {"course_version": version, "mode": "smart"}
        assert client.get(start).json()["topics"] == []
        created = client.post(start, json=req, headers=headers)
        assert created.status_code == 202, created.text
        assert client.post(start, json=req, headers=headers).json() == created.json()
        assert client.post(start, json=req, headers={
            **headers, "Idempotency-Key": uuid4().hex,
        }).status_code == 409
        ident = created.json()["exercise_id"]
        path = f"{start}/{ident}"
        with TestClient(app, base_url="https://testserver", cookies=other.cookies) as foreign:
            assert foreign.get(path).status_code == 404
        adapter = Fixed(mode)
        replay = Replay(adapter, ["generate"] if mode == "limited" else [], window=1200)

        async def tick(sessions):
            return await dispatch_practice(sessions, replay.policy)

        async def change(sessions):
            async with sessions.begin() as db:
                if mode == "revoked":
                    await query(db, "UPDATE om_run_grants SET revoked=true WHERE id=:id", id=parent)
                if mode == "unknown":
                    attempt = await one(db, """
                        SELECT d.attempt_id FROM personalized_dispatches d
                        JOIN personalized_jobs j ON d.job_id=j.id WHERE j.course_id=:course
                    """, course=course)
                    await settle_dispatch(db, attempt["attempt_id"],
                                          TerminalReceipt("provider_not_accepted", 0, 0, 0))

        assert not client.get(path).json().get("auto_recovering")
        if mode == "unconfigured":
            monkeypatch.delenv("EDUMIND_COURSE_OUTPUT_CAPABILITIES", raising=False)

            def forbidden(**_):
                pytest.fail("An unverified practice route must not build a gateway")

            async def reject(sessions):
                assert await dispatch_practice(sessions, configured_practice(forbidden))
                async with sessions() as db:
                    assert not await one(db, """
                        SELECT attempt_id FROM personalized_dispatches WHERE job_id=:id
                    """, id=UUID(ident))

            dbwork(reject)
            failed = client.get(path).json()
            assert failed["state"] == "failed" and not failed["retryable"]
            assert failed["reason"] == "unavailable" and not adapter.steps

            from test_managed_practice_routes import http_fixture, set_capabilities

            calls = http_fixture(monkeypatch)
            set_capabilities(monkeypatch, ("beta_tools",))
            assert client.get(path).json()["retryable"]
            resumed = client.post(path + "/continue", headers=headers, json={
                "course_version": version, "generation": 1,
            })
            assert resumed.status_code == 202, resumed.text

            async def beta(sessions):
                for _ in range(2):
                    assert await dispatch_practice(sessions, configured_practice(
                        build_default_provider_gateway,
                    ))

            dbwork(beta)
            assert client.get(path).json()["state"] == "ready"
            assert [path for path, _, _ in calls] == ["/beta/chat/completions"] * 2
            return
        assert dbwork(tick)
        if mode == "limited":
            assert client.get(path).json()["auto_recovering"]
            assert client.get(start).json()["active"]["auto_recovering"]
            assert len(replay.sent) == 1
            assert dbwork(tick)
            assert [r.stage for r in replay.sent] == ["generate", "generate"]
            assert replay.sent[0].prompt.messages != replay.sent[1].prompt.messages
            assert all(r.prompt.max_output_tokens == 1200 for r in replay.sent)
        if mode == "budget":
            assert not replay.sent
            assert not adapter.steps and client.get(path).json()["state"] == "failed"
            return
        if mode == "unknown":
            assert not dbwork(tick)
            assert client.get(path).json()["state"] == "unknown"
            assert not client.get(path).json().get("auto_recovering")
            resume = {"course_version": version, "generation": 1}
            assert client.post(path + "/continue", json=resume,
                               headers=headers).json()["code"] == "UNKNOWN_DISPATCH"
            dbwork(change)
            assert not dbwork(tick)
            assert client.get(path).json()["retryable"] is True
            return
        if mode == "revoked":
            dbwork(change)
            assert dbwork(tick)
            assert adapter.steps == ["generate"] and client.get(path).json()["state"] == "failed"
            return
        assert dbwork(tick)
        if mode == "malformed_review":
            assert client.get(path).json()["retryable"] is True
            continued = client.post(path + "/continue", json={
                "course_version": version, "generation": 1,
            }, headers=headers)
            assert continued.status_code == 202, continued.text
            adapter.mode = "success"
            assert dbwork(tick)
            assert adapter.steps == ["generate", "review", "review"]
        else:
            assert adapter.steps == ["generate", "review"]
        if mode == "limited":
            async def verify(sessions):
                async with sessions() as db:
                    for step, expected in (("generate", (2, 1238)), ("review", (1, 8))):
                        row = await one(db, """
                            SELECT used_calls,used_tokens FROM om_run_grants WHERE id=:id
                        """, id=grant_id(UUID(ident), step))
                        assert tuple(row.values()) == expected

            dbwork(verify)
        ready = client.get(path).json()
        assert ready["state"] == "ready"
        assert set(ready["question"]) == {"question_id", "version", "kind", "prompt"}
        assert not dbwork(tick)


@pytest.mark.parametrize("weak_index", [0, 1])
def test_frozen_weak_goal_survives_generation_and_review_retries(
    browsers, monkeypatch, weak_index  # noqa: F811
):
    owner, browser, _, _ = browsers
    limits = {"calls": 4, "input_bytes": 150_000, "tokens": 250_000}
    monkeypatch.setenv(POLICY_ENV, json.dumps({"generate": limits, "review": limits}))
    goals = ["判断出栈序列合法性", "分析栈溢出后的结果"]

    async def seed(sessions):
        course, version, _ = await product_publication(sessions, owner, automatic=False)
        async with sessions.begin() as db:
            work = await read_topic_work(db, owner, course)
            topic = {**candidate(*STACK[0]), "assessment_goals": goals}
            manifest = await extract_topics(work.source, ProviderGateway(FixedAdapter([topic])))
            await save_topics(db, owner, work.source, manifest)
            return course, version, manifest.topics[0]

    course, version, topic = dbwork(seed)
    selected = goals[weak_index]
    weak = None

    async def read_projection(db, projected_owner, projected_course):
        assert (projected_owner, projected_course) == (owner, course)
        return {
            "course_version": version,
            "topics": [{
                "topic_id": topic.id,
                "review_suggested": weak is not None,
                "targets": [
                    {"target_id": goal, "review_suggested": goal == weak,
                     "evidence": ["private-student-history"]}
                    for goal in topic.target_ids()
                ],
            }],
        }

    monkeypatch.setattr(course_mastery, "read_course_mastery", read_projection)
    requested_prompts = []
    phase = iter(["wrong_goal", "reject", "on_goal", "malformed", "approve"])

    class Gateway:
        async def generate_structured(self, request):
            action = next(phase)
            payload = json.loads(request.prompt.messages[-1].content)
            references = payload if request.stage == "generate" else payload["references"]
            requested_prompts.append(request.stage)
            assert references["target_id"] == selected
            assert references["target"]["assessment_goal"] == selected
            assert "assessment_goals" not in references["target"]
            assert all("private-student-history" not in msg.content
                       for msg in request.prompt.messages)
            if request.stage == "generate":
                if action == "wrong_goal":
                    assert payload["attempt"] == 1
                    question = "先压入 A 再压入 B。第一次弹出的是哪个？填一个字母。"
                    answer = "B"
                else:
                    assert action == "on_goal"
                    assert (payload["attempt"], payload["failure"]) == (2, "unsupported")
                    question, answer = (
                        ("依次压入 A、B、C。能否按 C、A、B 弹出？填能或不能。", "不能")
                        if weak_index == 0 else
                        ("容量为 1 的空栈压入 A 后再尝试压入 B，是否溢出？答是或否。", "是")
                    )
                value = {
                    "kind": "fill", "prompt": question, "options": [], "answer": answer,
                    "explanation": "按题目给出的栈操作逐步判断。",
                    "topic_ids": [topic.id],
                    "dimensions": {"difficulty": "基础理解", "importance": "核心",
                                   "novelty": "课堂同类题", "breadth": "单知识点"},
                }
                if weak_index == 1:
                    value["mastery"] = {
                        "topic_id": topic.id,
                        "target_id": topic.assessment_goal,
                        "decision_structure": "fixture structure",
                    }
            elif action == "malformed":
                value = {}
            else:
                item = payload["items"][0]
                assert "Use unsupported to reject" in request.prompt.messages[0].content
                assert (item["address"]["revision"] == 1) == (action == "reject")
                audit = {
                    "address": item["address"],
                    "verdict": "reject" if action == "reject" else "pass",
                    "issues": ["unsupported"] if action == "reject" else [],
                }
                if weak_index == 1:
                    audit["mastery"] = item["question"]["mastery"]
                value = {
                    "review_version": "basic-quiz-item-review-v1",
                    "material_version": payload["material_version"],
                    "batch_digest": payload["batch_digest"],
                    "combination": "checked", "relationships": [], "items": [audit],
                }
            return StructuredResult(value, "fixed", TokenUsage(5, 3))

    app = FastAPI()
    app.include_router(router)
    app.state.personalized_review_signals = course_mastery.personalized_review_signals
    start = f"/api/courses/{course}/personalized-practice"
    headers = {**browser.headers, "Idempotency-Key": uuid4().hex}
    body = {"course_version": version, "mode": "weak", "topic_id": topic.id}

    async def tick(sessions):
        return await dispatch_practice(sessions, lambda: ProviderGateway(Gateway()))

    with TestClient(app, base_url="https://testserver", cookies=browser.cookies) as client:
        missing = client.post(start, json=body, headers=headers)
        assert missing.status_code == 409 and missing.json()["code"] == "NOT_READY"
        assert not dbwork(tick)
        weak = selected
        created = client.post(start, json=body, headers=headers)
        assert created.status_code == 202, created.text
        ident = created.json()["exercise_id"]
        path = f"{start}/{ident}"
        weak = goals[1 - weak_index]
        for _ in range(4):
            assert dbwork(tick)
            assert "question" not in client.get(path).json()
        saved = client.get(path).json()
        assert saved["state"] == "failed" and saved["retryable"]
        resumed = client.post(path + "/continue", json={
            "course_version": version, "generation": saved["generation"],
        }, headers=headers)
        assert resumed.status_code == 202, resumed.text
        assert dbwork(tick)
        ready = client.get(path).json()
        assert ready["state"] == "ready"
        assert "target_id" not in ready and "mastery" not in ready["question"]
        assert requested_prompts == ["generate", "review", "generate", "review", "review"]

    async def check_storage(sessions):
        async with sessions.begin() as db:
            job = await one(db, """
                SELECT j.scope, m.attributions FROM personalized_jobs j
                LEFT JOIN mastery_question_annotations m
                    ON m.source='personalized' AND m.source_id=j.id
                WHERE j.id=CAST(:id AS uuid)
            """, id=ident)
            assert job["scope"]["target_id"] == selected
            assert job["attributions"] is None

    dbwork(check_storage)
