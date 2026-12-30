"""Production factory and workers with local HTTP responses for both sub-transports."""

import json
from datetime import UTC, datetime
from functools import partial
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient
from test_basic_quiz_generation import PASS, STACK_QUIZ, item
from test_basic_quiz_worker import grant, manual, publication, status
from test_course_generation_jobs import account, setup, submit  # noqa: F401
from test_course_runtime import PROTOCOL, drain_classroom, owner_scope, runtime  # noqa: F401
from test_course_topics import STACK, candidate, draft
from test_deepseek_responses import response
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_quiz_followup_variant import APPROVED
from test_quiz_followup_variant import STACK as STACK_VARIANT

from app.agents.basic_quiz_item_review import QUIZ_ITEM_REVIEW_POLICY
from app.core import provider_factory
from app.core.provider_factory import build_default_provider_gateway
from app.core.provider_target import ProviderTargetGuard
from app.main import app
from app.services.basic_quiz_store import read_paper, read_quiz_context
from app.services.basic_quiz_worker import dispatch_next as dispatch_quiz
from app.services.course_output import INPUT_PROFILE, POLICY_VERSION, SETTING, load_course_output
from app.services.course_runtime import dispatch_next
from app.services.course_step_store import one, query
from app.services.course_topics import read_topic_work
from app.services.practice_output import configured_practice

BASE = "https://api.deepseek.com"
MODEL = "deepseek-flash"


def set_capabilities(monkeypatch, protocols):
    today = datetime.now(UTC).date().isoformat()
    entries = []
    for protocol, endpoint, parameter, mode, limit in (
        ("responses", "/responses", "max_output_tokens", "json_schema", 15000),
        ("beta_tools", "/beta/chat/completions", "max_tokens", "tool_schema", 9000),
    ):
        if protocol not in protocols:
            continue
        entries.append(
            {
                "route": {
                    "route_id": protocol,
                    "config_version": "1",
                    "provider": "fixture",
                    "endpoint": BASE + endpoint,
                    "protocol": protocol,
                    "model": MODEL,
                },
                "version": "local-fixture",
                "evidence": "synthetic",
                "verified_on": today,
                "expires_on": today,
                "input_profile": INPUT_PROFILE,
                "input_window": 160000,
                "shared_context": 160000,
                "context_margin": 100,
                "output_window": limit,
                "output_parameter": parameter,
                "parameter_ceiling": 32768,
                "structured_modes": [mode],
            }
        )
    if not entries:
        monkeypatch.delenv(SETTING, raising=False)
    else:
        monkeypatch.setenv(SETTING, json.dumps({"policy": POLICY_VERSION, "capabilities": entries}))


def http_fixture(monkeypatch):
    calls = []
    monkeypatch.setenv("EDUMIND_PROVIDER_BASE_URL", BASE)
    monkeypatch.setenv("EDUMIND_PROVIDER_MODEL", MODEL)
    monkeypatch.setenv("EDUMIND_PROVIDER_API_KEY", "local-http-fixture-only")
    monkeypatch.setenv("EDUMIND_PROVIDER_STRUCTURED_TRANSPORT", "beta_tools")
    monkeypatch.setenv("EDUMIND_OM_SCHEDULER", "step")
    monkeypatch.setattr(
        provider_factory,
        "ProviderTargetGuard",
        partial(
            ProviderTargetGuard,
            resolver=lambda *_: ("8.8.8.8",),
        ),
    )
    # The real factory and adapters compose, serialize, parse and validate. The
    # transport intercepts the final HTTP exchange before any socket can open.
    monkeypatch.setattr(
        provider_factory, "build_default_provider_gateway", build_default_provider_gateway
    )
    actual_client = httpx.AsyncClient

    def respond(req):
        body = json.loads(req.content)
        path = req.url.path
        calls.append((path, body, len(req.content)))
        assert req.headers["host"] == "api.deepseek.com"
        if path == "/responses":
            assert body["max_output_tokens"] == 15000
            assert "tools" not in body and "max_tokens" not in body
            system = body["input"][0]["content"]
            if system.startswith("# Scene Outline"):
                value = {
                    "courseTitle": "栈",
                    "languageDirective": "中文",
                    "outlines": [
                        {
                            "id": f"outline-{i}",
                            "type": "slide",
                            "title": name,
                            "description": speech,
                            "keyPoints": [name],
                        }
                        for i, (name, speech) in enumerate(STACK, 1)
                    ],
                }
            elif system.startswith("# Slide Content"):
                value = {
                    "elements": [
                        {
                            "type": "text",
                            "left": 50,
                            "top": 50,
                            "width": 800,
                            "height": 80,
                            "content": "<p>最后入栈的元素最先出栈。</p>",
                            "defaultFontName": "Arial",
                            "defaultColor": "#333333",
                        }
                    ]
                }
            elif system.startswith("# Slide Action"):
                value = [{"type": "text", "content": speech} for _, speech in STACK]
            else:
                assert "edumind.course-handout.v1" in system
                value = draft(STACK)
            return httpx.Response(200, json=response(json.dumps(value, ensure_ascii=False)))

        assert path == "/beta/chat/completions" and body["max_tokens"] == 9000
        assert "max_output_tokens" not in body and "text" not in body
        assert body["tools"][0]["function"]["strict"]
        system = body["messages"][0]["content"]
        material = json.loads(body["messages"][-1]["content"])
        if "quiz-explanation-review-v1" in system:
            value = PASS
        elif "quiz-variant-review-v1" in system:
            value = APPROVED
        elif "question" in material and "goals" in material:
            value = {"text": "B 最后入栈，所以 B 先出栈。"}
        elif "original" in material:
            value = STACK_VARIANT
        elif "target" in material:
            value = item("fill", "先入栈 A、B，再弹出一次。栈顶是哪一项？填字母。",
                         "A", "弹出 B 后，栈顶是 A。")
            value["topic_ids"] = [material["target"]["id"]]
        elif "scenes" in material:
            value = {
                "topics": [
                    candidate(*lesson, scene=scene["id"])
                    for lesson, scene in zip(STACK, material["scenes"], strict=True)
                ]
            }
        elif "items" in material:
            value = {
                "review_version": QUIZ_ITEM_REVIEW_POLICY,
                "material_version": material["material_version"],
                "batch_digest": material["batch_digest"],
                "combination": "checked",
                "relationships": [],
                "items": [
                    {"address": i["address"], "verdict": "pass", "issues": []}
                    for i in material["items"]
                    if i["review_item"]
                ],
            }
        else:
            value = STACK_QUIZ
        return httpx.Response(
            200,
            json={
                "model": MODEL,
                "usage": {"prompt_tokens": 8, "completion_tokens": 9},
                "choices": [
                    {
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "type": "function",
                                    "function": {
                                        "name": "edumind_result",
                                        "arguments": json.dumps(value, ensure_ascii=False),
                                    },
                                }
                            ],
                        },
                    }
                ],
            },
        )

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: actual_client(
            **(kw | {"transport": httpx.MockTransport(respond)}),
        ),
    )
    return calls


@pytest.mark.parametrize(
    "routes", [("responses", "beta_tools"), ("responses",), ("beta_tools",), ()]
)
def test_course_and_quiz_use_only_their_registered_transport(runtime, monkeypatch, routes):  # noqa: F811
    calls = http_fixture(monkeypatch)
    set_capabilities(monkeypatch, routes)
    client = TestClient(app, base_url="https://testserver")
    headers = {**account(client), **PROTOCOL}
    created = submit(client, headers, "栈")
    if "responses" in routes:
        assert created.status_code == 202, created.text
        scope = owner_scope(client, created.json())
    else:
        assert created.status_code == 409
        assert created.json()["code"] == "PROVIDER_CAPABILITY_UNAVAILABLE"

    async def exercise(sessions):
        if "responses" in routes:
            await drain_classroom(sessions)
            assert await dispatch_next(sessions, "handout")
            ident = created.json()["course_id"]
            assert (
                client.get(f"/api/om-course-jobs/{ident}/handout", headers=PROTOCOL).json()[
                    "status"
                ]
                == "ready"
            )
            async with sessions() as db:
                owner, course = scope.owner, UUID(ident)
                version = (await read_topic_work(db, owner, course)).source.version
        else:
            owner, course, version = await publication(sessions, automatic=False)
            for stage in ("topics", "questions", "review"):
                await grant(sessions, owner, course, version, stage)
            await manual(sessions, owner, course, 0)

        for _ in range(4):
            if not await dispatch_quiz(
                sessions,
                gateway_factory=configured_practice(
                    provider_factory.build_default_provider_gateway
                ),
            ):
                break
        row = await status(sessions, course, version)
        async with sessions() as db:
            if "beta_tools" in routes:
                assert row["state"] == "ready"
                paper = await read_paper(db, owner, await read_quiz_context(db, owner, course))
                assert paper and len(paper.questions) == 3
            else:
                assert row["state"] == "failed" and row["attempt_id"] is None
                failure = await one(
                    db,
                    """
                    SELECT reason FROM basic_quiz_build_failures WHERE course_id=:course
                """,
                    course=course,
                )
                assert failure["reason"] == "CAPABILITY_UNAVAILABLE"
                assert not await one(
                    db,
                    """
                    SELECT r.attempt_id FROM om_run_settlements r
                    JOIN basic_quiz_prepare_grants g ON g.grant_id=r.grant_id
                    WHERE g.course_id=:course
                """,
                    course=course,
                )
            if "beta_tools" in routes:
                rows = await query(db, """
                    SELECT r.reserved_bytes, r.reserved_tokens
                    FROM om_run_settlements r
                    JOIN basic_quiz_prepare_grants g ON g.grant_id=r.grant_id
                    WHERE g.course_id=:course
                """, course=course)
                expected = sorted(
                    (size, 9000 + len(json.dumps(
                        {**body, "max_tokens": 32768}, ensure_ascii=False, separators=(",", ":"),
                    ).encode()))
                    for path, body, size in calls if path == "/beta/chat/completions"
                )
                assert sorted(rows.all()) == expected

        if routes == ("responses",):
            assert await manual(sessions, owner, course, 1) == "NOT_READY"
            set_capabilities(monkeypatch, ("responses", "beta_tools"))
            assert (await manual(sessions, owner, course, 1))["generation"] == 2
            for _ in range(3):
                assert await dispatch_quiz(sessions, gateway_factory=configured_practice(
                    provider_factory.build_default_provider_gateway,
                ))
            assert (await status(sessions, course, version))["state"] == "ready"

    dbwork(exercise)
    assert [path for path, _, _ in calls].count("/responses") == (6 if "responses" in routes else 0)
    assert [path for path, _, _ in calls].count("/beta/chat/completions") == (
        3 if routes else 0
    )


def test_beta_registration_does_not_move_a_saved_responses_binding(monkeypatch):
    set_capabilities(monkeypatch, ("responses",))
    before = load_course_output()
    set_capabilities(monkeypatch, ("responses", "beta_tools"))
    after = load_course_output()
    assert before and after and before.binding == after.binding
