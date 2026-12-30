"""Exercise the rendered practice gate with real Vue and fixed HTTP responses."""

import json
import os
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import httpx
from fastapi.responses import JSONResponse
from playwright.sync_api import expect

from account_workspace import open_account
from basic_quiz import PASSWORD, button, practice, publish, submit
from quiz_followup_smoke import await_paper, background_dbwork

BASE = 'http://127.0.0.1:5297'
from scripts.prepare_demo_quiz_5218 import render_practice

PROMPT = "最大需求 8，已分配 3。还需几个资源？填整数。"


def directory():
    path = Path(os.environ["DEMO_PRACTICE_REPLAY"])
    assert path.name.startswith("edumind-fa-practice-") and not path.stat().st_mode & 0o077
    return path


def configure():
    from app.services.course_output import INPUT_PROFILE, POLICY_VERSION, SETTING, require_practice_output

    today = datetime.now(UTC).date().isoformat()
    capability = {
        "route": {
            "route_id": "demo-replay", "config_version": "1", "provider": "deepseek",
            "endpoint": "https://api.deepseek.com/responses", "model": "deepseek-flash",
            "protocol": "responses",
        },
        "version": "replay", "evidence": "synthetic-local",
        "verified_on": today, "expires_on": today, "input_profile": INPUT_PROFILE,
        "input_window": 262144, "shared_context": 1000000, "context_margin": 8192,
        "output_window": 32768, "output_parameter": "max_output_tokens",
        "parameter_ceiling": 32768, "structured_modes": ["json_schema"],
    }
    os.environ[SETTING] = json.dumps({
        "policy": POLICY_VERSION, "capabilities": [{**capability, "structured_modes": []}],
    })
    os.environ["EDUMIND_DEMO_QUIZ_OUTPUT_CAPABILITIES"] = json.dumps({
        "policy": POLICY_VERSION, "capabilities": [capability],
    })
    os.environ["EDUMIND_PROVIDER_STRUCTURED_TRANSPORT"] = "responses_json_schema"
    os.environ["EDUMIND_OM_SCHEDULER"] = "step"
    os.environ["EDUMIND_OM_CLASSROOM_CONTINUATION"] = "1"
    return require_practice_output()[0]


def mount(app):
    from app.core.config import ProviderSettings
    from app.core.database import database_lifespan
    from app.core.provider_target import ProviderTargetGuard, TargetPolicy
    from app.services.deepseek_responses import DeepSeekResponsesAdapter
    from app.services.demo_home import DemoHome
    from app.services import demo_practice_policy
    from app.services.demo_practice_policy import demo_practice
    from app.services.demo_evaluation_policy import demo_evaluation
    from app.services.demo_quiz_scope import DemoQuizScope
    from app.services.provider_gateway import ProviderGateway
    from test_basic_quiz_generation import PASS, item
    from test_deepseek_responses import response
    from test_quiz_followup_variant import APPROVED, STACK

    path = directory()
    configure()
    demo_practice_policy.DEADLINE = datetime.now(UTC) + timedelta(days=1)
    permit = json.loads((path / "practice.json").read_text())
    owner = UUID(permit["owner"])
    authorization = path / "enabled"
    sending = ContextVar("fixture_sending", default=False)
    worker_context = ContextVar("fixture_worker", default=False)
    host, ip = "api.deepseek.com", "8.8.8.8"

    def resolve(name, port):
        assert worker_context.get() and (name, port) == (host, 443)
        return (ip,)

    def fixed(wire):
        assert worker_context.get() and sending.get() and (demo_practice.get() or demo_evaluation.get()) is not None
        assert str(wire.url) == f"https://{ip}/responses" and wire.headers["host"] == host
        data = json.loads(wire.content)
        assert data["max_output_tokens"] <= 32768 and data["text"]["format"]["type"] == "json_schema"
        def message_text(message):
            content = message["content"]
            return content if isinstance(content, str) else content[0]["text"]

        system, user = (message_text(row) for row in data["input"][:2])
        inputs = json.loads(user)
        if "DEMO_PROFILE_REPLAY" in os.environ and demo_evaluation.get() is not None:
            from demo_profile_fixture import fixed_evaluation
            label, value = fixed_evaluation(inputs)
        elif system.startswith("quiz-explanation"):
            if system.startswith("quiz-explanation-review"):
                label, value = "explanation-review", PASS
            else:
                label, value = "explanation-generate", {"text": "B 后入栈，所以先弹出 B。"}
            assert "response" in inputs
        elif "quiz-variant-review" in system:
            label, value = "variant-review", APPROVED
        elif system.startswith("quiz-variant"):
            label, value = "variant-generate", STACK
        elif "items" in inputs and "batch_digest" in inputs:
            label = "personalized-review"
            value = {
                "review_version": "basic-quiz-item-review-v1",
                "material_version": inputs["material_version"], "batch_digest": inputs["batch_digest"],
                "combination": "checked", "relationships": [],
                "items": [{"address": inputs["items"][0]["address"], "verdict": "pass", "issues": []}],
            }
        else:
            label = "personalized-generate"
            value = item("fill", PROMPT, "5", "需求减去已分配，即 8 - 3。")
            value["topic_ids"] = [inputs["target"]["id"]]
        if not label.startswith("explanation"):
            assert not ({"student_answer", "response", "owner_id"} & inputs.keys())
        with (path / "dispatch.log").open("a") as log:
            log.write(f"{label} {len(wire.content)}\n")
        return httpx.Response(200, json=response(json.dumps(value, ensure_ascii=False)))

    def provider(*, output_routes):
        route, = output_routes.values()
        assert worker_context.get() and not sending.get()
        settings = ProviderSettings(f"https://{host}", "synthetic-not-a-key", route.model)
        guard = ProviderTargetGuard(settings.base_url, TargetPolicy(), resolver=resolve)
        return ProviderGateway(DeepSeekResponsesAdapter(
            settings, guard, transport=httpx.MockTransport(fixed), output_route=route,
        ))

    @asynccontextmanager
    async def scoped(application):
        async with database_lifespan(application) as state:
            state["database_runtime"].session_factory()
            yield state

    app.router.lifespan_context = scoped
    # Render the same attach call and write gate as the live launcher. Keep
    # the predecessor synthetic and preserve the normal app's HTTP routes.
    template = """
app.state.demo_home=home
@app.middleware('http')
async def local_only(request, call_next):
    if request.method=='GET' and request.url.path=='/api/runtime':
        return JSONResponse({'mode':'dynamic','om_generation_available':await home.available(request,creating=True)})
    if request.method not in {'GET','HEAD','OPTIONS'}:
        allowed_write=request.method=='POST' and request.url.path in {
            '/api/auth/guest','/api/auth/login','/api/auth/logout',
        }
        if (not allowed_write and not demo_quiz_scope.permits_path(request)
                and not await demo_quiz_scope.permits_home_path(request)):
            return JSONResponse({'code':'DEMO_CONTINUATION_ONLY'},409)
    return await call_next(request)
"""
    home = DemoHome(path / "home.json", owner, authorization, "deepseek-flash")
    assert home.permit() is not None
    scope = replace(DemoQuizScope.load(path / "scope.json"), home=home)
    namespace = {
        "app": app, "home": home, "authorization": authorization, "provider": provider,
        "worker_context": worker_context, "sending": sending, "JSONResponse": JSONResponse,
        "demo_quiz_scope": scope,
    }
    rendered = render_practice(template, path / "scope.json")
    exec(compile(rendered, "<isolated rendered practice launcher>", "exec"), namespace)
    if "DEMO_PROFILE_REPLAY" in os.environ:
        from app.services.demo_evaluation_launch import attach_demo_evaluation
        attach_demo_evaluation(app, str(path / "evaluation.json"), owner, authorization,
                               provider, sending, worker_context)


def write_private(path, value):
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as out:
        json.dump(value, out)


def seed(browser):
    from app.services.course_step_store import JobScope, one, query
    from app.agents.review_agent import ReviewAgent
    from app.services.basic_quiz_generation import generate_questions, review_and_publish
    from app.services.basic_quiz_store import read_quiz_context
    from app.services.course_runtime import activate_dispatch, bind_dispatch_scope
    from app.services.course_topics import extract_topics, read_topic_work, save_topics
    from app.services.provider_gateway import ProviderGateway
    from test_basic_quiz_generation import PASS, STACK_QUIZ, ReplayAdapter
    from test_course_topics import BANKER, STACK, FixedAdapter, candidate

    path = directory()
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    page.set_default_timeout(15000)
    page.goto(BASE)
    open_account(page, "注册", "PracticeOwner", PASSWORD)
    other = browser.new_page()
    other.goto(BASE)
    open_account(other, "注册", "PracticeOther", PASSWORD)
    owner = UUID(page.request.get(BASE + "/api/auth/me").json()["id"])
    stack = publish(owner, "栈", STACK, automatic=False)
    banker = publish(owner, "银行家算法", BANKER, automatic=False)
    async def seed_paper(sessions):
        async with sessions.begin() as db:
            await activate_dispatch(db, drained=True)
            source = (await read_topic_work(db, owner, stack)).source
            topics = [candidate(*lesson, scene=f"scene-{i}") for i, lesson in enumerate(STACK, 1)]
            manifest = await extract_topics(source, ProviderGateway(FixedAdapter(topics)))
            await save_topics(db, owner, source, manifest)
            context = await read_quiz_context(db, owner, stack)
        candidate_id = await generate_questions(
            sessions, owner, context, uuid4(), ProviderGateway(ReplayAdapter("questions", STACK_QUIZ)),
        )
        await review_and_publish(
            sessions, owner, context, candidate_id, uuid4(),
            ReviewAgent(ProviderGateway(ReplayAdapter("review", PASS))),
        )

    background_dbwork(seed_paper)
    await_paper(page, stack)
    practice(page, stack)
    paper = page.get_by_role("region", name="课后练习")
    paper.get_by_role("radio").first.check()
    paper.locator("input[type=text]").fill("1")
    paper.locator("textarea").fill("先弹出 C，再弹出 B。")
    review = submit(page, stack)
    assert review["items"][0]["result"] == "incorrect"
    approval_id = uuid4()

    async def trial_sources(sessions):
        parents = {}
        async with sessions.begin() as db:
            for course in (stack, banker):
                job = await one(db, "SELECT id FROM om_course_jobs WHERE published_course_id=:id",
                                id=course)
                ident = uuid4()
                await query(db, """
                    INSERT INTO om_run_grants(id,expires_at,call_limit,byte_limit,token_limit)
                    VALUES (:id,:expiry,100,25000000,28000000)
                """, id=ident, expiry=datetime.now(UTC) + timedelta(hours=-1 if course == stack else 2))
                await bind_dispatch_scope(db, JobScope(owner, job["id"]), grant=ident)
                if course == banker:
                    await query(db, """
                        UPDATE om_course_jobs SET progress=progress || jsonb_build_object(
                            'demo_home_approval', CAST(:approval AS text)) WHERE id=:id
                    """, approval=str(approval_id), id=job["id"])
                parents[course] = ident
            for _ in range(2):
                course = uuid4()
                await query(db, """
                    INSERT INTO om_course_jobs(id,user_id,course_id,idempotency_key,goal,state,failure_code,progress)
                    VALUES (:id,:owner,:id,:key,'prior demo','failed','UNAVAILABLE',
                            jsonb_build_object('demo_home_approval', CAST(:approval AS text)))
                """, id=course, owner=owner, key=str(course), approval=str(approval_id))
        return parents

    parents = background_dbwork(trial_sources)
    profile = configure()
    expiry = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    permit = dict(owner=str(owner), expires_at=expiry, output=profile.responses_approval)
    write_private(path / "practice.json", permit)
    write_private(path / "scope.json", {
        "owner": str(owner), "courses": {str(uuid4()): None for _ in range(3)},
    })
    limit = dict(call_limit=3, byte_limit=761856, token_limit=860160)
    write_private(path / "home.json", {
        **permit, "approval_id": str(approval_id), "course_limit": 3, "classroom": limit,
        "topics": limit, "questions": limit, "review": limit,
    })
    for name in ("enabled", "scope.enabled", "home.enabled", "practice.enabled"):
        (path / name).touch(mode=0o600)
    return page, other, stack, banker, review, parents


def exercise(case):
    page, other, stack, banker, review, _ = case
    assert page.request.get(BASE + "/api/runtime").json()["om_generation_available"] is False
    assert other.request.get(BASE + "/api/runtime").json()["om_generation_available"] is False
    original = review["items"][0]["question"]["question_id"]
    source = f"/api/courses/{stack}/basic-quiz/submissions/{review['submission_id']}/items/{original}"
    explanation = source + "/explanation"
    assert other.request.get(BASE + explanation).status == 404
    assert not (directory() / "dispatch.log").exists()
    practice(page, stack)
    button(page, "查看解析").click()
    first = page.locator(".quiz-feedback").first
    button(first, "AI 讲解").click()
    expect(first.locator(".followup-text")).to_have_text("B 后入栈，所以先弹出 B。")
    button(first, "收起讲解").click()
    button(first, "AI 讲解").click()
    expect(first.locator(".followup-text")).to_be_visible()
    button(first, "再练一题").click()
    modal = page.get_by_role("dialog", name="单题加练")
    modal.get_by_role("radio").nth(1).check()
    button(modal, "提交这一题").click()
    expect(modal).to_contain_text("答错了")
    button(modal, "返回原题").click()
    assert page.request.get(BASE + source + "/variant").json()["state"] == "submitted"

    page.set_viewport_size({"width": 390, "height": 920})
    page.goto(BASE + "/mistakes")
    original_row = page.locator(".mistake-question").filter(has_text=review["items"][0]["question"]["prompt"])
    original_row.press("Enter")
    button(page, "查看加练反馈").press("Enter")
    expect(page.get_by_role("dialog", name="单题加练")).to_contain_text("答错了")
    page.keyboard.press("Escape")
    practice_tab = page.get_by_role("tab", name="个性化练习", exact=True)
    if practice_tab.is_visible():
        practice_tab.click()
    else:
        button(page, "开始练习").click()
    page.get_by_label("练习课程").select_option(str(banker))
    assert page.request.get(BASE + f"/api/courses/{banker}/basic-quiz").json()["state"] != "ready"
    with page.expect_response(lambda r: r.url.endswith("/personalized-practice")
                              and r.request.method == "POST") as started:
        button(page, "生成一道题").click()
    assert started.value.status == 202, started.value.text()
    exercise_id = started.value.json()["exercise_id"]
    exercise_path = f"/api/courses/{banker}/personalized-practice/{exercise_id}"
    expect(page.get_by_role("heading", name=PROMPT, exact=True)).to_be_visible()
    page.get_by_role("textbox", name="本次作答").fill("4")
    button(page, "提交答案").click()
    expect(page.get_by_role("heading", name="练习反馈 · 错误")).to_be_visible()
    assert page.request.get(BASE + exercise_path).json()["feedback"]["result"] == "incorrect"
    assert other.request.get(BASE + exercise_path).status == 404
    return explanation, exercise_path


def reopen(case, evidence):
    from app.services.course_step_store import one, query

    page, _, stack, banker, review, parents = case
    explanation, exercise = evidence
    path = directory()
    dispatches = (path / "dispatch.log").read_text().splitlines()
    assert [line.split()[0] for line in dispatches] == [
        "explanation-generate", "explanation-review", "variant-generate", "variant-review",
        "personalized-generate", "personalized-review",
    ]
    assert all(0 < int(line.split()[1]) <= 253952 for line in dispatches)
    assert page.request.get(BASE + explanation).json()["state"] == "ready"
    assert page.request.get(BASE + exercise).json()["state"] == "submitted"

    async def ledger(sessions):
        async with sessions() as db:
            finite = await one(db, """
                SELECT count(*) AS stages,sum(used_calls) AS calls
                FROM om_run_grants WHERE authorization_kind='trial' AND call_limit=3
                  AND byte_limit=761856 AND token_limit=860160
            """)
            assert tuple(finite.values()) == (6, 6)
            for ident in parents.values():
                row = await one(db, "SELECT used_calls FROM om_run_grants WHERE id=:id", id=ident)
                assert row["used_calls"] == 0

    background_dbwork(ledger)
    essay = review["items"][-1]["question"]["question_id"]
    unopened = explanation.rsplit("/", 2)[0] + f"/{essay}/explanation"
    assert page.request.get(BASE + unopened).json()["state"] == "idle"

    async def revoke(sessions):
        async with sessions.begin() as db:
            await query(db, "UPDATE om_run_grants SET revoked=true WHERE id=:id", id=parents[stack])

    background_dbwork(revoke)
    assert page.request.get(BASE + unopened).json() == {"code": "GENERATION_DISABLED"}
    bank_entry = f"{BASE}/api/courses/{banker}/personalized-practice"
    assert page.request.get(bank_entry).json()["generation_available"] is True
    permit_file = path / "practice.json"
    permit = json.loads(permit_file.read_text())
    permit["expires_at"] = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    permit_file.write_text(json.dumps(permit))
    assert page.request.get(bank_entry).json()["generation_available"] is False
    (path / "practice.enabled").unlink()
    practice(page, stack)
    button(page, "查看解析").click()
    button(page.locator(".quiz-feedback").first, "AI 讲解").click()
    expect(page.locator(".followup-text")).to_be_visible()
    assert (path / "dispatch.log").read_text().splitlines() == dispatches
    print("Demo replay: full home cap, original review, retained variant, no-paper practice,"
          " other account denied, six isolated deliveries, restart, revocation, expiry and stopped reads.", flush=True)
