"""Run backend/.venv/bin/python -B web/tests/e2e/generation_output.py OUTPUT_DIR.

Pass --continuation for original-course recovery. Add --faults-only to limit
that run to Retry-After, lost responses, new-course admission, and revocation.
Use --continuation --r2-first to resume R2 alone while R1 remains unresolved.
Use --continuation --legacy-unbound to verify pre-managed history is readable and stops safely.
Use --continuation --legacy-approved for per-branch approval and owner-confirmed recovery.
Combine --legacy-approved with --r2-first to exercise R2 while R1 stays unresolved.
"""

# The reusable fixtures live alongside the app, outside this script's import root.
# ruff: noqa: E402

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from contextlib import ExitStack
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from account_workspace import ROOT, open_account, server
from playwright.sync_api import expect, sync_playwright

sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "backend/tests")]
import basic_quiz
import personalized_mastery as personal
import quiz_followup_smoke as quiz
from app.services.course_step_store import one, query
from app.services.provider_gateway import (
    OutputFailureReason,
    ProviderError,
    ProviderErrorCode,
    ProviderGateway,
    StructuredResult,
    TextResult,
    TokenUsage,
)
from basic_quiz import button, practice, submit
from test_basic_quiz_generation import BANKER_QUIZ, PASS, STACK_QUIZ, item
from test_basic_quiz_worker import passing_item_audit
from test_course_generation_jobs import ReplayAdapter, configure_widget_repair
from test_course_topics import BANKER, STACK, candidate, draft
from test_quiz_followup_variant import APPROVED, BANKER_REVIEW
from test_quiz_followup_variant import BANKER as BANKER_VARIANT
from test_quiz_followup_variant import STACK as STACK_VARIANT
from test_quiz_followup_worker import POLICY

BASE = "http://127.0.0.1:5297"
API = "http://127.0.0.1:8207"
PREFIX = "edumind_catalog_p15_t020_fa_"
PROTOCOL = {"X-Course-Protocol": "2"}
WINDOW = 16384
MODEL = "isolated-output"
ORIGIN = "https://fixture.invalid/v1"
OUT = Path(sys.argv[1]).resolve()
basic_quiz.BASE = quiz.BASE = personal.BASE = BASE


def configuration():
    from app.services.course_output import INPUT_PROFILE, POLICY_VERSION

    today = datetime.now(UTC).date().isoformat()
    return json.dumps(
        {
            "policy": POLICY_VERSION,
            "capabilities": [
                {
                    "route": {
                        "route_id": "classroom",
                        "config_version": "1",
                        "provider": "fixture",
                        "endpoint": ORIGIN + "/responses",
                        "model": MODEL,
                        "protocol": "responses",
                    },
                    "version": "test",
                    "evidence": "synthetic",
                    "verified_on": today,
                    "expires_on": today,
                    "input_profile": INPUT_PROFILE,
                    "input_window": 200000,
                    "shared_context": 200000,
                    "context_margin": 100,
                    "output_window": WINDOW,
                    "output_parameter": "max_output_tokens",
                    "parameter_ceiling": 32768,
                    "structured_modes": ["json_schema"],
                }
            ],
        }
    )


def record(request, wire):
    prompt = getattr(request, "prompt", request)
    plan = prompt.output_plan
    assert plan is not None
    body = wire.output_wire(request).body
    assert body["max_output_tokens"] == prompt.max_output_tokens == WINDOW
    assert body["model"] == MODEL and "max_tokens" not in body
    with (OUT / "requests.jsonl").open("a") as log:
        print(
            json.dumps(
                {
                    "attempt": str(plan.attempt),
                    "step": plan.step,
                    "limit": prompt.max_output_tokens,
                    "bytes": plan.decision.input_bytes,
                    "tokens": plan.decision.request_tokens,
                    "compact": "Return a complete, shorter result." in prompt.messages[0].content,
                }
            ),
            file=log,
        )


async def wait_for_release(label, seconds=30):
    async with asyncio.timeout(seconds):
        while not (OUT / f"release-{label}").exists():
            await asyncio.sleep(0.05)


def cut():
    return ProviderError(
        ProviderErrorCode.INVALID_OUTPUT,
        output_failure_reason=OutputFailureReason.OUTPUT_TOKEN_LIMIT,
        usage=TokenUsage(30, WINDOW),
    )


class Fixed:
    def __init__(self):
        self.calls = Counter()
        self.title = ""
        self.order = 0
        self.simulation = ReplayAdapter()
        configure_widget_repair(self.simulation)

    async def generate_text(self, request):
        system, user = [m.content for m in request.messages]
        handout = "edumind.course-handout.v1" in system
        if system.startswith("# Scene Outline Generator"):
            self.title = next(
                t
                for t in (
                    "栈·暂停",
                    "栈·未知",
                    "栈·撤权",
                    "栈·额度",
                    "栈·续做",
                    "银行家算法",
                    "栈",
                )
                if t in user
            )
            self.order = 0
            count = 8 if "·" not in self.title else 2
            outlines = [
                dict(
                    id=f"outline-{i}",
                    type="slide",
                    title=f"{self.title} 第{i}幕",
                    description=self.title,
                    keyPoints=[self.title],
                )
                for i in range(1, count + 1)
            ]
            if self.title == "栈":
                outlines[-1].update(
                    type="interactive", widgetType="simulation", widgetOutline={"concept": "比较"}
                )
            value = dict(courseTitle=self.title, languageDirective="中文", outlines=outlines)
        elif handout:
            outlines = json.loads(user[user.index("{") :])["outlines"]
            lessons = BANKER if "银行家算法" in user else STACK
            if outlines[0]["title"] == "栈 第1幕":
                self.calls["handout", "栈"] += 1
                if self.calls["handout", "栈"] == 1:
                    raise cut()
                await wait_for_release("handout", 80)
            value = draft(lessons)
            value["core"][1]["outlineIds"] = [o["id"] for o in outlines[1:]]
        else:
            order = self.order + 1
            speech = (BANKER if self.title == "银行家算法" else STACK)[(order - 1) % 2][1]
            if "Content Generator" in system:
                key = self.title, order
                self.calls[key] += 1
                number = self.calls[key]
                if order == 2 and "·" in self.title:
                    if self.title == "栈·未知":
                        raise ProviderError(ProviderErrorCode.TIMEOUT)
                    if number == 1 and self.title != "栈·暂停":
                        (OUT / f"dispatch-{self.title}").touch()
                        await wait_for_release(self.title)
                    if self.title == "栈·暂停" or number == 1:
                        raise cut()
                if order == 8 and self.title == "栈":
                    if number == 1:
                        raise cut()
                    assert "Return a complete, shorter result." in system
                    await wait_for_release("simulation")
                    value = "<!--" + "栈顶位置" * 3000 + "-->" + self.simulation.simulation_html
                else:
                    text = f"<p>{speech}</p>"
                    if order == 8:
                        text += "<p>" + "资源分配与安全序列" * 580 + "</p>"
                    value = dict(
                        elements=[
                            dict(
                                type="text",
                                left=80,
                                top=50,
                                width=800,
                                height=300,
                                content=text,
                                defaultFontName="Arial",
                                defaultColor="#17233a",
                            )
                        ]
                    )
            else:
                assert "Action Generator" in system, system[:50]
                self.order += 1
                value = [dict(type="text", content=speech)]
        result = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        return TextResult(result, MODEL, TokenUsage(20, 9500 if len(result) > 4000 else 40))

    async def generate_structured(self, request):
        system, user = request.prompt.messages[:2]
        payload = json.loads(user.content)
        stage = request.stage
        banker = "银行家算法" in user.content or "剩余需求" in user.content
        if stage == "topics":
            lessons = BANKER if banker else STACK
            value = {
                "topics": [
                    candidate(*lesson, scene=payload["scenes"][i]["id"])
                    for i, lesson in enumerate(lessons)
                ]
            }
        elif stage == "questions":
            self.calls["questions", banker] += 1
            if payload["goal"] == "栈":
                if self.calls["questions", banker] == 1:
                    raise cut()
                await wait_for_release("quiz")
            value = BANKER_QUIZ if banker else STACK_QUIZ
        elif stage == "generate":
            prompt, answer, _, _ = personal.BANKER_CASE if banker else personal.STACK_CASES[0]
            value = item("fill", prompt, answer, "按题中给定的状态和操作顺序逐步判断。")
            value["topic_ids"] = [payload["target"]["id"]]
            value["dimensions"].update(payload["preferences"])
        elif stage == "explain":
            if payload["question"]["kind"] == "essay":
                raise ProviderError(ProviderErrorCode.TIMEOUT)
            value = {
                "text": "最大需求减去已分配量才是剩余需求。"
                if banker
                else "B 后入栈，所以先弹出 B。"
            }
        elif stage == "variant":
            value = BANKER_VARIANT if payload["original"]["kind"] == "fill" else STACK_VARIANT
        elif "quiz-variant-review-v1" in system.content:
            value = BANKER_REVIEW if payload["candidate"]["kind"] == "fill" else APPROVED
        elif stage == "review" and "items" in payload:
            value = passing_item_audit(request)
        else:
            assert stage == "review"
            value = PASS
        return StructuredResult(value, MODEL, TokenUsage(10, 4))


def serve():
    import uvicorn
    from app.core import provider_factory
    from app.core.config import ProviderSettings
    from app.core.provider_target import ProviderTargetGuard, TargetPolicy
    from app.main import app
    from test_free_course_api import database_url

    from scripts.live_demo_courses import loopback_audit

    assert database_url() == os.environ["EDUMIND_DATABASE_URL"]
    assert database_url().split("/")[-1].startswith(PREFIX)
    sys.addaudithook(loopback_audit)
    if "--continuation" in sys.argv:
        from course_continuation import ContinuationReplay

        fixed = ContinuationReplay(sys.modules[__name__])
    else:
        fixed = Fixed()

    legacy = "--legacy-unbound" in sys.argv
    if legacy and os.environ["EDUMIND_OM_CLASSROOM_CONTINUATION"] == "0":
        from app.api import course_generation_jobs as generation_api
        from app.services import course_generation_jobs as jobs
        from test_course_continuation_legacy import attach_legacy_fixture

        generation_api.attach_new_step_job = attach_legacy_fixture
        # Historical 4096 cap before the temporary simulation-specific change.
        jobs.step_output_limit = lambda *_: 4096

    def gateway(factory):
        wire = factory(
            ProviderSettings(ORIGIN, "synthetic", MODEL),
            ProviderTargetGuard(ORIGIN, TargetPolicy(), resolver=lambda *_: ()),
        )

        class Adapter:
            output_wire = wire.output_wire

            async def generate_text(self, request):
                if legacy and request.output_plan is None:
                    assert os.environ["EDUMIND_OM_CLASSROOM_CONTINUATION"] == "0"
                    assert request.max_output_tokens == 4096
                else:
                    record(request, wire)
                return await fixed.generate_text(request)

            async def generate_structured(self, request):
                record(request, wire)
                return await fixed.generate_structured(request)

        return ProviderGateway(Adapter())

    provider_factory.build_server_provider_gateway = gateway
    uvicorn.run(app, host="127.0.0.1", port=8207, access_log=False, proxy_headers=False)


def read(page, course, suffix=""):
    r = page.request.get(f"{BASE}/api/om-course-jobs/{course}{suffix}", headers=PROTOCOL)
    assert r.ok, r.text()
    return r.json()


def create(page, goal):
    page.goto(BASE, wait_until="networkidle")
    target = page.get_by_label("这次学习的目标")
    target.fill(goal)
    expect(target).to_have_value(goal)
    with page.expect_response(
        lambda r: r.url.endswith("/api/om-course-jobs") and r.request.method == "POST"
    ) as submitted:
        page.locator(".goal-composer").get_by_role("button", name="进入课堂", exact=True).click()
    assert submitted.value.status == 202, submitted.value.text()
    result = submitted.value.json()
    assert submitted.value.request.post_data_json["goal"] == result["goal"] == goal
    assert not result["auto_recovering"]
    course = result["course_id"]
    expect(page).to_have_url(f"{BASE}/courses/{course}/classroom")
    return course


def capture(page, name):
    page.screenshot(path=OUT / f"{name}.png")
    print("PASS", name, flush=True)


def practice_flow(page, course, banker):
    paper = page.get_by_role("region", name="课后练习")
    expect(paper.get_by_text(f"共 {4 if banker else 3} 道题")).to_be_visible()
    if banker:
        for i in (0, 1):
            paper.get_by_role("checkbox").nth(i).check()
        paper.get_by_role("radio").first.check()
    else:
        paper.get_by_role("radio").first.check()
    entry = paper.locator("input[type=text]")
    wrong_answer = "9" if banker else "1"
    entry.fill(wrong_answer)
    paper.locator("textarea").fill("工作向量变为 5" if banker else "先弹出 C，再弹出 B")
    expect(page.get_by_text("已自动保存")).to_be_visible()
    page.reload()
    expect(entry).to_have_value(wrong_answer)
    review = submit(page, course)
    wrong = 1 if banker else 0
    original = page.locator(".quiz-feedback").nth(wrong)
    assert review["items"][wrong]["result"] == "incorrect"
    button(original, "AI 讲解").click()
    expect(original.locator(".followup-text")).to_contain_text("剩余需求" if banker else "B 后入栈")
    button(original, "再练一题").click()
    modal = page.get_by_role("dialog", name="单题加练")
    if banker:
        modal.get_by_role("textbox").fill("99")
    else:
        modal.get_by_role("radio").nth(1).check()
    button(modal, "提交这一题").click()
    expect(modal).to_contain_text("答错了")
    button(modal, "返回原题").click()
    capture(page, f"review-{course}")
    if banker:
        essay = page.locator(".quiz-feedback").last
        button(essay, "AI 讲解").click()
        expect(essay.get_by_text("尚待核实", exact=False)).to_be_visible()
        expect(button(essay, "继续生成")).to_have_count(0)
        capture(page, "explanation-unknown")
    page.reload()
    button(page, "查看解析").click()
    expect(button(original, "查看加练反馈")).to_be_visible()
    button(original, "查看加练反馈").click()
    expect(modal).to_contain_text("答错了")
    button(modal, "返回原题").click()
    page.goto(BASE + "/mistakes")
    button(page, "开始练习").click()
    personal.choose_course(page, course)
    case = personal.BANKER_CASE if banker else personal.STACK_CASES[0]
    attempt = personal.one_answer(page, case, "correct" if banker else "incorrect")
    page.reload()
    assert (
        page.request.get(
            BASE + f"/api/courses/{course}/personalized-practice/" + attempt["exercise_id"]
        ).json()["state"]
        == "submitted"
    )
    return review


def exercise(browser):
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    page.set_default_timeout(30000)
    expect.set_options(timeout=20000)
    page.route(
        "**/*", lambda r: r.continue_() if r.request.url.startswith(BASE + "/") else r.abort()
    )
    page.goto(BASE, wait_until="networkidle")
    open_account(page, "注册", "Output" + uuid4().hex[:8], basic_quiz.PASSWORD)
    for title in (() if "--failures" in sys.argv else ("栈", "银行家算法")):
        page.set_viewport_size({"width": 390 if title == "银行家算法" else 1280, "height": 900})
        course = create(page, title)
        if title == "栈":
            expect(page.get_by_text("自动恢复中", exact=False)).to_be_visible(timeout=45000)
            page.reload()
            expect(page.get_by_text("自动恢复中", exact=False)).to_be_visible(timeout=45000)
            recovering = read(page, course, "/classroom")
            assert recovering["job"]["auto_recovering"]
            prefix = recovering["classroom"]["scenes"]
            assert len(prefix) == 7
            capture(page, "auto")
            (OUT / "release-simulation").touch()
        expect(page.locator(".progressive-header")).to_contain_text("课堂已就绪", timeout=60000)
        result = read(page, course, "/classroom")
        assert result["job"]["course_id"] == course and not result["job"]["auto_recovering"]
        scenes = result["classroom"]["scenes"]
        if title == "栈":
            assert scenes[:7] == prefix
        assert len(scenes) == 8 and all(
            any(a["type"] == "speech" for a in s["actions"]) for s in scenes
        )
        assert len(json.dumps(scenes[-1], ensure_ascii=False)) > 4000
        frame = page.frame_locator("iframe.course-classroom-player")
        for scene in scenes[1:]:
            button(page, "下一页").click()
            expect(frame.get_by_test_id("scene-title")).to_have_text(scene["title"])
        page.reload()
        expect(frame.get_by_test_id("scene-title")).to_have_text(scenes[-1]["title"])
        assert frame.owner.get_attribute("sandbox") == "allow-scripts"
        frame.get_by_test_id("start-playback").click()
        if title == "栈":
            widget = frame.frame_locator("iframe")
            assert widget.owner.get_attribute("sandbox") == "allow-scripts"
            control = widget.locator("#switches")
            expect(control).to_have_text("2")
            control.click()
            expect(control).to_have_text("3")
        capture(page, "simulation" if title == "栈" else "slide")
        page.goto(f"{BASE}/courses/{course}/reading")
        if title == "栈":
            expect(page.get_by_text("自动恢复中", exact=False)).to_be_visible()
            assert read(page, course, "/handout")["auto_recovering"]
            assert not read(page, course)["auto_recovering"]
            capture(page, "handout-auto")
            (OUT / "release-handout").touch()
        button(page, "三、小结与思考").click()
        expect(page.locator('[data-anchor="summary"]')).to_be_visible()
        capture(page, "handout-" + ("2" if title == "银行家算法" else "1"))
        page.reload()
        expect(button(page, "三、小结与思考")).to_be_visible()
        assert read(page, course, "/handout")["status"] == "ready"
        if title == "栈":
            practice(page, course)
            expect(page.get_by_text("自动恢复中", exact=False)).to_be_visible()
            page.reload()
            expect(page.get_by_text("自动恢复中", exact=False)).to_be_visible()
            capture(page, "quiz-auto")
            (OUT / "release-quiz").touch()
        quiz.await_paper(page, course)
        practice(page, course)
        review = practice_flow(page, course, title == "银行家算法")
        capture(page, "practice-" + ("2" if title == "银行家算法" else "1"))
        print("PASS course", title, course, review["submission_id"], flush=True)
    page.set_viewport_size({"width": 1280, "height": 900})
    failure_cases(page)


def failure_cases(page):
    for case in ("暂停", "续做", "撤权", "额度", "未知"):
        goal = "栈·" + case
        course = create(page, goal)
        path = f"{BASE}/api/om-course-jobs/{course}/resume"
        if case in {"续做", "撤权", "额度"}:

            async def change(sessions):
                async with sessions.begin() as db:
                    if case == "续做":
                        await query(
                            db,
                            """
                            UPDATE om_course_jobs
                          SET progress=progress || jsonb_build_object('automatic_retries', false)
                            WHERE course_id=:course
                        """,
                            course=course,
                        )
                    elif case == "撤权":
                        await query(
                            db,
                            """
                            UPDATE om_run_grants g SET revoked=true
                            FROM om_runtime_jobs r JOIN om_course_jobs j ON j.id=r.job_id
                            WHERE j.course_id=:course AND r.grant_id=g.id
                        """,
                            course=course,
                        )
                    else:
                        await query(
                            db,
                            """
                            UPDATE om_run_grants g SET authorization_kind='trial',
                              expires_at=clock_timestamp()+interval '1 hour',
                              call_limit=used_calls+reserved_calls,
                              byte_limit=1000000,token_limit=1000000
                            FROM om_runtime_jobs r JOIN om_course_jobs j ON j.id=r.job_id
                            WHERE j.course_id=:course AND r.grant_id=g.id
                        """,
                            course=course,
                        )

            expect(page.locator(".progressive-header")).to_contain_text("已完成 1 / 2 幕")
            deadline = time.monotonic() + 10
            while not (OUT / f"dispatch-{goal}").exists():
                assert time.monotonic() < deadline, f"No second scene dispatch for {goal}"
                time.sleep(.05)
            quiz.background_dbwork(change)
            (OUT / f"release-{goal}").touch()
        alert = page.locator(".generation-notice")
        expect(alert).to_be_visible()
        before = read(page, course, "/classroom")
        assert before["job"]["status"] == "failed" and not before["job"]["auto_recovering"]
        assert "OUTPUT_TRUNCATED" not in alert.inner_text()
        assert len(before["classroom"]["scenes"]) == 1
        assert before["job"]["progress"]["calls_used"] == (5 if case == "暂停" else 4)
        if case == "未知":
            expect(alert).to_contain_text("尚待核实")
            assert before["job"]["error_code"] == "UNKNOWN_RESULT"
        elif case != "续做":
            expect(alert).to_contain_text("当前无法续做")
        continuing = button(page, "继续生成")
        if case == "续做":
            expect(continuing).to_be_enabled()
            capture(page, "manual")
            with page.expect_response(
                lambda r: r.url == path and r.request.method == "POST"
            ) as sent:
                continuing.click()
            assert sent.value.status == 202, sent.value.text()
            headers = sent.value.request.all_headers()
            replay = page.request.post(path, headers={
                name: headers[name] for name in (
                    "origin", "idempotency-key", "x-csrf-token", "x-course-protocol",
                    "x-course-revision",
                )
            })
            assert replay.status == 200, replay.text()
            expect(page.locator(".progressive-header")).to_contain_text("课堂已就绪")
            after = read(page, course, "/classroom")
            assert after["job"]["course_id"] == course
            assert after["classroom"]["scenes"][:1] == before["classroom"]["scenes"]
            assert after["job"]["progress"]["calls_used"] == 6
        else:
            expect(continuing).to_have_count(0)
            button(page, "重新读取进度").click()
            page.reload()
            expect(alert).to_be_visible()
            after = read(page, course, "/classroom")
            assert after == before
            capture(page, "hold-" + case)
        if case == "未知":

            async def settle_late(sessions):
                from app.services.course_step_settlement import TerminalReceipt, settle_dispatch

                async with sessions.begin() as db:
                    row = await one(
                        db,
                        """
                        SELECT r.attempt_id, r.reserved_bytes FROM om_run_settlements r
                        JOIN om_run_attempts a ON a.settlement_ref=r.attempt_id
                        JOIN om_course_jobs j ON j.id=a.job_id
                        WHERE j.course_id=:course AND r.dispatch_state='unknown'
                    """,
                        course=course,
                    )
                    receipt = TerminalReceipt("provider_terminal", 1, row["reserved_bytes"], 40)
                    assert await settle_dispatch(db, row["attempt_id"], receipt)
                    assert not await settle_dispatch(db, row["attempt_id"], receipt)

            quiz.background_dbwork(settle_late)
            page.reload()
            expect(alert).to_contain_text("尚待核实")
            expect(continuing).to_have_count(0)
            assert read(page, course, "/classroom") == before


def verify_reservations(rejected_attempts=()):
    from uuid import UUID

    calls = [json.loads(line) for line in (OUT / "requests.jsonl").read_text().splitlines()]
    assert len({row["attempt"] for row in calls}) == len(calls)

    async def inspect(sessions):
        async with sessions() as db:
            rows = (
                (
                    await query(
                        db,
                        """
                SELECT attempt_id,reserved_bytes,reserved_tokens,dispatch_state,calls,input_bytes
                FROM om_run_settlements WHERE attempt_id=ANY(CAST(:ids AS uuid[]))
            """,
                        ids=[UUID(call["attempt"]) for call in calls],
                    )
                )
                .mappings()
                .all()
            )
            reservations = {str(row["attempt_id"]): row for row in rows}
            for call in calls:
                row = reservations[call["attempt"]]
                assert call["bytes"] == row["reserved_bytes"]
                assert call["tokens"] == row["reserved_tokens"]
                if call["attempt"] in rejected_attempts:
                    assert (row["dispatch_state"], row["calls"], row["input_bytes"]) == ("unsent", 0, 0)
                else:
                    assert row["dispatch_state"] in {"returned", "unknown"}
            assert len(reservations) == len(calls)
            print(
                "PASS reservation reconciliation",
                dict(Counter(c["step"] for c in calls)),
                flush=True,
            )

    quiz.background_dbwork(inspect)


def main():
    import asyncpg
    from sqlalchemy.engine import make_url

    from scripts.run_catalog_db_tests import test_environment

    for port in (5297, 8207):
        with socket.socket() as probe:
            assert probe.connect_ex(("127.0.0.1", port)) != 0, port
    OUT.mkdir(parents=True, exist_ok=True)
    assert not any(OUT.iterdir()), "Use an empty evidence directory."
    (OUT / "requests.jsonl").touch()
    dbname = PREFIX + uuid4().hex[:8]
    raw = test_environment(dbname)
    url = make_url(raw["EDUMIND_DATABASE_URL"])
    assert (url.host, url.port, url.database) == ("127.0.0.1", 15437, dbname)
    env = {
        k: raw[k]
        for k in (
            "PATH",
            "HOME",
            "TMPDIR",
            "LANG",
            "EDUMIND_DATABASE_URL",
            "EDUMIND_TEST_DATABASE_URL",
        )
        if k in raw
    }
    limit = {"calls": 3, "input_bytes": 160000, "tokens": 320000}
    env.update(
        EDUMIND_OM_SCHEDULER="step",
        EDUMIND_LOOPBACK_HTTP="1",
        EDUMIND_PRODUCT_MODE="dynamic",
        EDUMIND_OM_GENERATION_DEV="1",
        EDUMIND_QUIZ_FOLLOWUP_POLICY=json.dumps(POLICY),
        EDUMIND_PERSONALIZED_PRACTICE_POLICY=json.dumps({"generate": limit, "review": limit}),
        EDUMIND_COURSE_OUTPUT_CAPABILITIES=configuration(),
        EDUMIND_PUBLIC_ORIGIN=BASE,
        EDUMIND_API_PROXY_TARGET=API,
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONPATH=os.pathsep.join(
            str(p) for p in (ROOT, ROOT / "backend", ROOT / "backend/tests", ROOT / "web/tests/e2e")
        ),
    )
    os.environ.clear()
    os.environ.update(env)

    async def cleanup():
        conn = await asyncpg.connect(
            host=url.host,
            port=url.port,
            user=url.username,
            password=url.password,
            database="postgres",
        )
        try:
            await conn.execute(f'DROP DATABASE "{dbname}"')
        finally:
            await conn.close()

    try:
        subprocess.run(
            [sys.executable, "-B", "-m", "alembic", "upgrade", "head"],
            cwd=ROOT / "backend",
            env=env,
            check=True,
        )

        async def activate(sessions):
            from app.services.course_runtime import activate_dispatch

            async with sessions.begin() as db:
                await activate_dispatch(db, drained=True)

        quiz.background_dbwork(activate)
        vite = [
            "node",
            "node_modules/vite/bin/vite.js",
            "--host",
            "127.0.0.1",
            "--port",
            "5297",
            "--strictPort",
        ]
        api = [sys.executable, "-B", str(Path(__file__).resolve()), str(OUT), "--serve"]
        continuation = "--continuation" in sys.argv
        if continuation:
            api.append("--continuation")
        if {"--legacy-unbound", "--legacy-approved"}.intersection(sys.argv):
            api.append("--legacy-unbound")
        with (
            server(vite, ROOT / "web", env, BASE),
            ExitStack() as api_lifetime,
            sync_playwright() as playwright,
        ):
            def start_api(rollout=False, approvals=None):
                api_lifetime.close()
                api_env = {**env, "EDUMIND_OM_CLASSROOM_CONTINUATION": "1" if rollout else "0"}
                if approvals is not None:
                    from app.services.course_future_output import SETTING

                    api_env[SETTING] = approvals
                api_lifetime.enter_context(server(api, ROOT / "backend", api_env, API + "/health"))

            start_api()
            browser = playwright.chromium.launch()
            try:
                if continuation:
                    from course_continuation import Exercise

                    scenario = Exercise(sys.modules[__name__], browser, start_api)
                    scenario.run(
                        faults_only="--faults-only" in sys.argv,
                        r2_first="--r2-first" in sys.argv,
                        legacy_unbound="--legacy-unbound" in sys.argv,
                        legacy_approved="--legacy-approved" in sys.argv,
                    )
                    verify_reservations(scenario.rejected_attempts())
                else:
                    exercise(browser)
                    verify_reservations()
            finally:
                browser.close()
    finally:
        asyncio.run(cleanup())
        print("Removed isolated database", dbname, flush=True)


if __name__ == "__main__":
    serve() if "--serve" in sys.argv else main()
