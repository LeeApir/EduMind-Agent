"""Isolated two-course browser check for the mounted quiz and follow-up product.

Run with backend/.venv/bin/python web/tests/e2e/quiz_followup_smoke.py.
"""

import json
import os
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID, uuid4

from account_workspace import ROOT, open_account, server
import basic_quiz
from basic_quiz import PASSWORD, button, practice, publish, submit
from playwright.sync_api import expect, sync_playwright

BASE = "http://127.0.0.1:5298"
API = "http://127.0.0.1:8208"


def recovery_questions(goal, payload):
    from test_basic_quiz_generation import BANKER_QUIZ, STACK_QUIZ, item

    if "targets" in payload:
        (target,) = payload["targets"]
        position, revision = target["position"], target["revision"]
        if goal == "栈·手动续做":
            assert position == 1
            if revision < 4:
                return {"items": []}
            assert revision == 4 and target["attempt"] == 1
            question = STACK_QUIZ["questions"][0]
        else:
            assert position == 8 and revision in (2, 3)
            question = item(
                "fill",
                f"情境 {revision}。最大需求是 7，已经获配 2，进程还需几个资源？填整数。",
                "5",
                "7 减 2 等于 5。",
            )
        return {
            "items": [
                {"position": position, "revision": revision, "question": question}
            ]
        }

    if goal.startswith("银行家算法"):
        questions = BANKER_QUIZ["questions"] + [
            item(
                "fill",
                f"最大需求为 {n}，已分配 2。剩余需求是多少？填整数。",
                str(n - 2),
                f"{n} 减 2 等于 {n - 2}。",
            )
            for n in range(9, 13)
        ]
    elif goal == "栈·仅自评":
        questions = STACK_QUIZ["questions"][-1:]
    else:
        first = STACK_QUIZ["questions"][0]
        questions = (
            [{k: v for k, v in first.items() if k != "answer"}]
            if goal == "栈·手动续做"
            else [first]
        )
    return {"questions": questions}


def serve():
    import uvicorn
    from app.agents.basic_quiz_item_review import QUIZ_ITEM_REVIEW_POLICY
    from app.core import provider_factory
    from app.main import app
    from app.services.provider_gateway import (
        ProviderError,
        ProviderErrorCode,
        ProviderGateway,
        StructuredResult,
        TokenUsage,
    )
    from scripts.live_demo_courses import loopback_audit
    from test_basic_quiz_generation import BANKER_QUIZ, PASS, STACK_QUIZ
    from test_basic_quiz_worker import passing_item_audit
    from test_free_course_api import database_url
    from test_course_topics import BANKER, STACK, candidate
    from test_quiz_followup_variant import APPROVED, BANKER as BANKER_VARIANT
    from test_quiz_followup_variant import BANKER_REVIEW, STACK as STACK_VARIANT

    assert database_url() == os.environ["EDUMIND_DATABASE_URL"]
    analytics = "ANALYTICS_APPROVED_AT" in os.environ
    demo = "DEMO_PRACTICE_REPLAY" in os.environ
    prefix = "fa" if analytics or demo else "fb"
    assert database_url().split("/")[-1].startswith(f"edumind_catalog_p15_t020_{prefix}_")
    sys.addaudithook(loopback_audit)
    if demo and os.environ.get("DEMO_PRACTICE_STAGE") == "companion":
        from demo_practice_fixture import mount
        mount(app)
        uvicorn.run(app, host="127.0.0.1", port=8207, access_log=False, proxy_headers=False)
        return

    class Fixed:
        async def generate_structured(self, request):
            system, user = request.prompt.messages[:2]
            payload = json.loads(user.content)
            stage = request.stage
            if analytics and stage and stage.startswith("learning_profile_evaluation_"):
                from analytics_fixture import evaluate
                return StructuredResult(evaluate(payload), "fixed", TokenUsage(10, 4))
            if stage == "review" and system.content.startswith(QUIZ_ITEM_REVIEW_POLICY):
                goal = payload["references"]["goal"]
                audit = passing_item_audit(request)
                if goal == "栈·审核恢复" and not os.environ.get("RESUME_AUDIT"):
                    audit["items"] = []
                if goal.startswith("银行家算法·"):
                    last = audit["items"][-1]
                    assert last["address"]["position"] == 8
                    revision = last["address"]["revision"]
                    if revision > 1:
                        assert [
                            entry["address"]["position"]
                            for entry in payload["items"]
                            if entry["review_item"]
                        ] == [8]
                    if revision == 1 or goal == "银行家算法·保留七题":
                        last.update(verdict="reject", issues=["ambiguous"])
                print(f"fixed {goal} review", flush=True)
                return StructuredResult(audit, "fixed", TokenUsage(10, 4))
            if stage in ("topics", "questions"):
                goal = payload.get("references", payload)["goal"]
                banker = goal.startswith("银行家算法")
                print(f"fixed {goal} {stage}", flush=True)
                if stage == "questions" and "·" in goal:
                    if goal == "栈·未决":
                        raise ProviderError(ProviderErrorCode.TIMEOUT)
                    return StructuredResult(
                        recovery_questions(goal, payload), "fixed", TokenUsage(10, 4)
                    )
            elif stage == "variant":
                banker = payload["original"]["kind"] == "fill"
            elif stage == "review" and "quiz-variant-review-v1" in system.content:
                banker = payload["candidate"]["kind"] == "fill"
            else:
                banker = "剩余需求" in user.content or "工作向量" in user.content
            if stage == "explain" and payload["question"]["kind"] == "essay":
                raise ProviderError(ProviderErrorCode.TIMEOUT)
            lessons = BANKER if banker else STACK
            data = {
                "topics": {
                    "topics": [
                        candidate(*lesson, scene=f"scene-{i}")
                        for i, lesson in enumerate(lessons, 1)
                    ]
                },
                "questions": BANKER_QUIZ if banker else STACK_QUIZ,
                "explain": {
                    "text": "最大需求减去已分配量才是剩余需求。"
                    if banker
                    else "B 后入栈，所以先弹出 B。"
                },
                "variant": BANKER_VARIANT if banker else STACK_VARIANT,
                "review": (BANKER_REVIEW if banker else APPROVED)
                if "quiz-variant-review-v1" in system.content
                else PASS,
            }[stage]
            return StructuredResult(data, "fixed", TokenUsage(10, 4))

    def forbidden(*args, **kwargs):
        raise AssertionError("Only fixed responses are allowed.")

    provider_factory.build_server_provider_gateway = forbidden
    provider_factory.build_default_provider_gateway = lambda: ProviderGateway(Fixed())
    if analytics:
        from analytics_fixture import configure
        configure(app, ProviderGateway(Fixed()))
    uvicorn.run(app, host="127.0.0.1", port=8207 if analytics or demo else 8208,
                access_log=False, proxy_headers=False)


def await_paper(page, course, state="ready"):
    import time

    path = f"/api/courses/{course}/basic-quiz"
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        response = page.request.get(BASE + path)
        assert response.status == 200, response.text()
        result = response.json()
        if result["state"] == state:
            return result
        assert result["state"] in ("not_started", "preparing"), result
        time.sleep(0.2)
    raise AssertionError(f"{path}: expected {state}, got {result['state']}")


def double_click(control):
    control.evaluate("(button) => { button.click(); button.click(); }")


def background_dbwork(action):
    from test_free_course_api import dbwork

    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(dbwork, action).result()


def verify_backfill(page, review, submission_path):
    from app.services.course_step_store import one
    from app.services.mistake_entries import backfill_original_mistakes

    async def leave_historical_submission(sessions):
        async with sessions.begin() as db:
            removed = await one(
                db,
                """
                DELETE FROM mistake_entries WHERE submission_id=:submission AND origin='original'
                RETURNING question_id
                """,
                submission=UUID(review["submission_id"]),
            )
            assert removed is not None

    async def catch_up(sessions):
        async with sessions.begin() as db:
            assert (await backfill_original_mistakes(db)).inserted == 1
            assert (await backfill_original_mistakes(db)).inserted == 0

    background_dbwork(leave_historical_submission)
    assert page.request.get(BASE + "/api/mistakes").status == 503
    background_dbwork(catch_up)
    assert page.request.get(BASE + "/api/mistakes").status == 200
    assert page.request.get(BASE + submission_path).json() == review


def verify_ledger(courses):
    from app.services.course_step_store import one, query

    async def inspect(sessions):
        async with sessions() as db:
            for i, (course, review, _) in enumerate(courses):
                sid = UUID(review["submission_id"])
                preparation = (
                    await query(
                        db,
                        """
                    SELECT p.stage,g.authorization_kind,s.calls,s.tokens,g.used_calls
                    FROM basic_quiz_prepare_grants p JOIN om_run_grants g ON g.id=p.grant_id
                    JOIN om_run_settlements s ON s.grant_id=g.id
                    WHERE p.course_id=:course ORDER BY p.stage
                    """,
                        course=course,
                    )
                ).all()
                assert [tuple(row) for row in preparation] == [
                    (stage, "product", 1, 14, 1)
                    for stage in ("questions", "review", "topics")
                ], preparation
                rows = (
                    await query(
                        db,
                        """
                    SELECT j.kind,j.state,d.step,s.dispatch_state,s.calls,s.tokens,g.used_calls,
                           g.authorization_kind
                    FROM followup_jobs j JOIN followup_dispatches d ON d.job_id=j.id
                    JOIN om_run_settlements s ON s.attempt_id=d.attempt_id
                    JOIN om_run_grants g ON g.id=s.grant_id
                    WHERE j.submission_id=:sid ORDER BY j.kind,d.step,j.state
                    """,
                        sid=sid,
                    )
                ).all()
                expected = [
                    (
                        "explanation",
                        "ready",
                        "explain",
                        "returned",
                        1,
                        14,
                        1,
                        "product",
                    ),
                    ("explanation", "ready", "review", "returned", 1, 14, 1, "product"),
                    ("variant", "submitted", "review", "returned", 1, 14, 1, "product"),
                    (
                        "variant",
                        "submitted",
                        "variant",
                        "returned",
                        1,
                        14,
                        1,
                        "product",
                    ),
                ]
                if i:
                    expected.insert(
                        1,
                        (
                            "explanation",
                            "unknown",
                            "explain",
                            "unknown",
                            None,
                            None,
                            0,
                            "product",
                        ),
                    )
                assert [tuple(row) for row in rows] == expected, rows
                evidence = (
                    await query(
                        db,
                        """
                    SELECT source,result,first_independent FROM followup_attempts
                    WHERE submission_id=:sid ORDER BY source
                    """,
                        sid=sid,
                    )
                ).all()
                assert [tuple(row) for row in evidence] == [
                    ("redo", "incorrect", False),
                    ("variant", "incorrect", True),
                ], evidence
                original = await one(
                    db,
                    "SELECT review FROM basic_quiz_submissions WHERE id=:sid",
                    sid=sid,
                )
                assert original["review"] == review
                count = await one(
                    db,
                    """
                    SELECT count(*) AS total,count(*) FILTER (WHERE first_independent) AS independent
                    FROM basic_quiz_evidence WHERE submission_id=:sid
                    """,
                    sid=sid,
                )
                assert dict(count) == {"total": 2, "independent": 2}
            total = await one(db, "SELECT count(*) AS total FROM om_run_settlements")
            assert total["total"] == 15, total

    background_dbwork(inspect)
    print(
        "Verified stage grants, single charges, unresolved intent, zero extra dispatch and immutable originals",
        flush=True,
    )


def after_restart(page, courses):
    from test_mistake_book import revoked_course

    stack, stack_review, stack_source = courses[0]
    banker, banker_review, _ = courses[1]
    essay = banker_review["items"][-1]["question"]["question_id"]
    banker_path = (
        f"/api/courses/{banker}/basic-quiz/submissions/{banker_review['submission_id']}"
    )
    unknown = banker_path + f"/items/{essay}/explanation"
    page.set_viewport_size({"width": 1280, "height": 920})
    page.goto(BASE + "/mistakes")
    expect(page.get_by_label("账号菜单：FollowupLearner")).to_be_visible()
    assert page.request.get(BASE + unknown).json() == {
        "state": "unknown",
        "generation": 1,
    }
    assert (
        page.request.get(BASE + stack_source + "/variant").json()["state"]
        == "submitted"
    )
    csrf = page.request.get(BASE + "/api/auth/session").json()["csrf_token"]
    unresolved = page.request.post(
        BASE + unknown,
        data={
            "course_id": str(banker),
            "course_version": banker_review["course_version"],
            "paper_id": banker_review["paper_id"],
            "version": banker_review["items"][-1]["question"]["version"],
            "generation": 1,
        },
        headers={"Origin": BASE, "X-CSRF-Token": csrf, "Idempotency-Key": uuid4().hex},
    )
    assert unresolved.status == 409 and unresolved.json() == {
        "code": "UNKNOWN_DISPATCH"
    }
    expect(page.locator(".mistake-question")).to_have_count(6)
    with revoked_course(stack, run=background_dbwork):
        page.reload()
        expect(page.locator(".mistake-question")).to_have_count(3)
        assert page.request.get(BASE + stack_source + "/variant").status == 404
        wrong = stack_review["items"][0]["question"]["question_id"]
        assert (
            page.request.get(
                BASE + f"/api/mistakes/{stack_review['submission_id']}/{wrong}/original"
            ).status
            == 404
        )

    page.get_by_label("账号菜单：FollowupLearner").click()
    button(page, "退出登录").click()
    expect(page).to_have_url(BASE + "/")
    open_account(page, "注册", "OtherLearner", PASSWORD)
    page.goto(BASE + "/mistakes")
    expect(page.get_by_text("没有待巩固的错题")).to_be_visible()
    assert page.request.get(BASE + f"/api/courses/{stack}/basic-quiz").status == 404
    assert page.request.get(BASE + unknown).status == 404
    assert page.request.get(BASE + stack_source + "/variant").status == 404
    print(
        "API restart retained feedback and unknown results; revoked and other-account data were hidden",
        flush=True,
    )


def course_flow(page, owner, *, banker):
    from test_course_topics import BANKER, STACK

    title = "银行家算法" if banker else "栈"
    course_id = None
    if "ANALYTICS_APPROVED_AT" in os.environ:
        from analytics_fixture import course_id as fixture_course
        course_id = fixture_course(title)
    course = publish(owner, title, BANKER if banker else STACK, automatic=not banker, course=course_id)
    page.set_viewport_size({"width": 390 if banker else 1280, "height": 920})
    if banker:
        practice(page, course)
        button(page, "准备基础测验").click()
    await_paper(page, course)
    if course_id is not None:
        from analytics_fixture import prepare
        prepare(owner, course, banker)
    practice(page, course)
    paper = page.get_by_role("region", name="课后练习")
    expect(page.get_by_text(f"共 {4 if banker else 3} 道题")).to_be_visible()
    if banker:
        paper.get_by_role("checkbox").nth(0).check()
        paper.get_by_role("checkbox").nth(1).check()
        paper.locator("input[type=text]").fill("9")
        # Leave the true/false question blank to exercise zero-dispatch restrictions.
    else:
        paper.get_by_role("radio").first.check()
        paper.locator("input[type=text]").fill("1")
    paper.locator("textarea").fill("工作向量变为 5" if banker else "先弹出 C，再弹出 B")
    expect(page.get_by_text("已自动保存")).to_be_visible()
    page.reload()
    expect(paper.locator("input[type=text]")).to_have_value("9" if banker else "1")
    if banker:
        button(page, "提交").click()
        confirm = page.get_by_role("dialog")
        expect(confirm).to_be_visible()
        # The test helper also verifies receipt replay on the browser's normal submission path.
        with page.expect_response(lambda r: r.url.endswith("/submissions")) as posted:
            confirm.get_by_role("button", name="确认提交", exact=True).click()
        response = posted.value
        assert response.status == 200
        review = response.json()
    else:
        review = submit(page, course)
    if course_id is not None:
        from learning_analytics import inspect_first_evaluation
        inspect_first_evaluation(page, course, review)
    wrong_index = 1 if banker else 0
    assert [item["result"] for item in review["items"]] == (
        ["correct", "incorrect", "blank", "self"]
        if banker
        else ["incorrect", "correct", "self"]
    )
    wrong = review["items"][wrong_index]["question"]
    original = page.locator(".quiz-feedback").nth(wrong_index)
    essay = page.locator(".quiz-feedback").nth(len(review["items"]) - 1)
    submission_path = (
        f"/api/courses/{course}/basic-quiz/submissions/{review['submission_id']}"
    )
    source = submission_path + f"/items/{wrong['question_id']}"
    if not banker:
        verify_backfill(page, review, submission_path)
    expect(button(essay, "收藏到错题本")).to_be_visible()
    double_click(button(essay, "收藏到错题本"))
    expect(essay.get_by_text("已收藏到错题本")).to_be_visible()
    button(original, "AI 讲解").click()
    expect(original.locator(".followup-text")).to_contain_text(
        "剩余需求" if banker else "B 后入栈"
    )
    button(original, "再练一题").click()
    modal = page.get_by_role("dialog", name="单题加练")
    if banker:
        modal.get_by_role("textbox").fill("99")
    else:
        modal.get_by_role("radio").nth(1).check()
    double_click(button(modal, "提交这一题"))
    expect(modal).to_contain_text("答错了")
    button(modal, "返回原题").press("Enter")
    expect(button(original, "查看加练反馈")).to_be_focused()
    if banker:
        blank = page.locator(".quiz-feedback").nth(2)
        expect(button(blank, "AI 讲解")).to_be_disabled()
        button(essay, "AI 讲解").click()
        expect(essay.get_by_text("上次生成结果尚待核实。")).to_be_visible()
        expect(button(essay, "继续生成")).to_have_count(0)
        button(essay, "重新查看状态").click()
        expect(essay.get_by_text("上次生成结果尚待核实。")).to_be_visible()
    variant = page.request.get(BASE + source + "/variant").json()
    assert variant["state"] == "submitted"
    assert page.request.get(BASE + submission_path).json() == review

    page.goto(BASE + "/mistakes")
    page.get_by_role("group", name="筛选错题").get_by_role(
        "combobox"
    ).first.select_option(str(course))
    rows = page.locator(".mistake-question")
    expect(rows).to_have_count(3)
    original_row = rows.filter(has_text=wrong["prompt"])
    original_row.press("Enter")
    expect(button(page, "查看加练反馈")).to_be_visible()
    button(page, "查看加练反馈").press("Enter")
    expect(modal).to_contain_text(variant["feedback"]["question"]["prompt"])
    page.keyboard.press("Escape")
    expect(button(page, "查看加练反馈")).to_be_focused()
    button(page, "标记已巩固").click()
    expect(original_row).to_have_count(0)
    page.get_by_role("group", name="筛选错题").get_by_role(
        "combobox"
    ).last.select_option("true")
    expect(original_row).to_be_visible()
    original_row.click()
    button(page, "重新作答").click()
    expect(page.get_by_text("正确答案", exact=True)).to_have_count(0)
    if banker:
        page.get_by_role("textbox", name="本次作答").fill("9")
    else:
        page.get_by_role("radio", name="A", exact=True).check()
    double_click(button(page, "提交"))
    expect(original_row).to_have_count(0)
    page.get_by_role("group", name="筛选错题").get_by_role(
        "combobox"
    ).last.select_option("false")
    expect(original_row).to_contain_text("答错 2 次")
    page.reload()
    page.get_by_role("group", name="筛选错题").get_by_role(
        "combobox"
    ).first.select_option(str(course))
    original_row.click()
    button(page, "历次记录").click()
    assert page.locator(".mistake-history > li").count() == 2
    assert page.request.get(BASE + submission_path).json() == review
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    print(
        f"{title}: review, explanation, shared variant, bookmark, redo and filters passed",
        flush=True,
    )
    return course, review, source


def exercise(browser):
    page = browser.new_page()
    page.set_default_timeout(15000)
    errors = []
    writes = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda r: writes.append(r.url) if r.method == "POST" else None)
    page.goto(BASE)
    button(page, "错题本").click()
    expect(page.get_by_role("dialog")).to_contain_text("登录后查看错题本")
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog")).to_have_count(0)
    open_account(page, "注册", "FollowupLearner", PASSWORD)
    owner = UUID(page.request.get(BASE + "/api/auth/me").json()["id"])
    courses = [course_flow(page, owner, banker=banker) for banker in (False, True)]
    stack, _, stack_source = courses[0]
    assert not any(url.endswith(f"/{stack}/basic-quiz/prepare") for url in writes)
    for _, _, source in courses:
        for suffix in ("/explanation", "/variant", "/variant/answer"):
            assert writes.count(BASE + source + suffix) == 1, (source, suffix, writes)
    assert not errors, errors
    return page, courses


def recovery_cases(page):
    from test_course_topics import BANKER, STACK

    owner = UUID(page.request.get(BASE + "/api/auth/me").json()["id"])
    cases = {}
    for goal, expected in (
        ("银行家算法·局部修正", 8),
        ("银行家算法·保留七题", 7),
        ("栈·仅自评", 1),
        ("栈·手动续做", "failed"),
        ("栈·审核恢复", "failed"),
    ):
        lessons = BANKER if goal.startswith("银行家算法") else STACK
        course = publish(owner, goal, lessons, automatic=True)
        state = "ready" if isinstance(expected, int) else expected
        result = await_paper(page, course, state)
        cases[goal] = course, result
        practice(page, course)
        if state == "failed":
            assert "questions" not in result
            assert result["retryable"] and result["generation"] == 1
            expect(button(page, "继续生成")).to_be_visible()
            continue
        questions = result["questions"]
        assert len(questions) == expected
        assert all(
            not {"answer", "explanation", "dimensions"} & q.keys() for q in questions
        )
        expect(page.get_by_text(f"共 {expected} 道题")).to_be_visible()
        expect(page.locator(".quiz-index button")).to_have_count(expected)
        expect(button(page, "继续生成")).to_have_count(0)
        if expected in (7, 8):
            assert [q["prompt"] for q in questions[:7]] == [
                q["prompt"] for q in recovery_questions(goal, {})["questions"][:7]
            ]
        if expected == 8:
            assert questions[-1]["prompt"].startswith("情境 2")
        elif expected == 7:
            assert all("情境" not in q["prompt"] for q in questions)
        else:
            page.set_viewport_size({"width": 390, "height": 920})
            answer = page.get_by_role("region", name="课后练习").locator("textarea")
            answer.fill("先弹出 C，再弹出 B")
            expect(page.get_by_text("已自动保存")).to_be_visible()
            page.reload()
            expect(answer).to_have_value("先弹出 C，再弹出 B")
            expect(page.get_by_role("button", name="答题卡 1 / 1")).to_be_visible()
            review = submit(page, course)
            assert [item["result"] for item in review["items"]] == ["self"]
            page.reload()
            button(page, "查看解析").click()
            expect(page.get_by_text("参考答案", exact=True)).to_be_visible()
            expect(page.get_by_text("A 留在栈中")).to_be_visible()
            expect(page.get_by_text("待自评", exact=True).first).to_be_visible()
            page.goto(BASE + "/mistakes")
            expect(page.get_by_text("没有待巩固的错题")).to_be_visible()
        print(f"{goal}: {expected}", flush=True)
    return cases


def resume_cases(page, cases):
    writes = []
    page.on("request", lambda r: writes.append(r.url) if r.method == "POST" else None)
    for goal, (course, before) in cases.items():
        practice(page, course)
        state = "submitted" if goal == "栈·仅自评" else before["state"]
        current = await_paper(page, course, state)
        if state == "submitted":
            assert current["paper_id"] == before["paper_id"]
            assert [row["question"] for row in current["items"]] == before["questions"]
            button(page, "查看解析").click()
            expect(page.get_by_text("参考答案", exact=True)).to_be_visible()
            continue
        if state == "failed":
            assert current == before
            with page.expect_response(
                lambda r: r.url.endswith("/basic-quiz/prepare")
            ) as posted:
                double_click(button(page, "继续生成"))
            resumed = posted.value.json()
            assert resumed["generation"] == 2
            assert resumed["stage"] == (
                "review" if goal == "栈·审核恢复" else "questions"
            )
            ready = await_paper(page, course)
            assert len(ready["questions"]) == 1 and ready["generation"] == 2
            assert ready["questions"][0]["prompt"] == "A、B 依次入栈，哪个先出栈？"
            expect(page.get_by_text("共 1 道题")).to_be_visible()
            expect(button(page, "继续生成")).to_have_count(0)
            assert writes.count(f"{BASE}/api/courses/{course}/basic-quiz/prepare") == 1
            print(f"{goal}: resumed {resumed['stage']} once, published 1", flush=True)
        else:
            assert current["paper_id"] == before["paper_id"]
            assert current["questions"] == before["questions"]
            expect(
                page.get_by_text(f"共 {len(before['questions'])} 道题")
            ).to_be_visible()
            expect(button(page, "继续生成")).to_have_count(0)
    assert len([url for url in writes if url.endswith("/basic-quiz/prepare")]) == 2


def start_unknown(page):
    from test_course_topics import STACK

    # Unknown requests hold a provider slot. The earlier explanation already
    # occupies one of the two slots, so inject this timeout after both retries.
    owner = UUID(page.request.get(BASE + "/api/auth/me").json()["id"])
    course = publish(owner, "栈·未决", STACK, automatic=True)
    result = await_paper(page, course, "unknown")
    assert "questions" not in result
    return course, result


def check_unknown(page, course, before):
    writes = []
    page.on("request", lambda r: writes.append(r.url) if r.method == "POST" else None)
    practice(page, course)
    expect(page.get_by_text("上次生成结果尚待核实。")).to_be_visible()
    expect(button(page, "继续生成")).to_have_count(0)
    button(page, "重新读取进度").click()
    expect(page.get_by_text("上次生成结果尚待核实。")).to_be_visible()
    assert await_paper(page, course, "unknown") == before
    assert not any(url.endswith("/basic-quiz/prepare") for url in writes)


def verify_recovery_usage(cases):
    from app.services.course_step_store import query

    async def inspect(sessions):
        async with sessions() as db:
            for goal, (course, _) in cases.items():
                rows = (
                    await query(
                        db,
                        """
                    SELECT p.stage,s.dispatch_state,s.calls,s.tokens,g.used_calls,g.used_tokens,
                           g.reserved_calls,g.authorization_kind
                    FROM basic_quiz_prepare_grants p JOIN om_run_grants g ON g.id=p.grant_id
                    JOIN om_run_settlements s ON s.grant_id=g.id
                    WHERE p.course_id=:course ORDER BY p.stage
                """,
                        course=course,
                    )
                ).all()
                questions, reviews = {
                    "银行家算法·局部修正": (2, 2),
                    "银行家算法·保留七题": (3, 3),
                    "栈·仅自评": (1, 1),
                    "栈·手动续做": (4, 1),
                    "栈·审核恢复": (1, 2),
                    "栈·未决": (0, 0),
                }[goal]
                expected = []
                for stage, count in (
                    ("questions", questions),
                    ("review", reviews),
                    ("topics", 1),
                ):
                    expected.extend(
                        [(stage, "returned", 1, 14, count, 14 * count, 0, "product")]
                        * count
                    )
                if goal == "栈·未决":
                    expected.insert(
                        0, ("questions", "unknown", None, None, 0, 0, 1, "product")
                    )
                assert [tuple(row) for row in rows] == expected, (goal, rows)
                print(
                    f"{goal}: topics=1 questions={questions} review={reviews} settled",
                    flush=True,
                )

    background_dbwork(inspect)


def run(check=None, *, analytics=False, demo=False, profile_demo=False):
    global BASE, API
    from scripts.run_catalog_db_tests import test_environment

    if analytics or demo:
        BASE, API = "http://127.0.0.1:5297", "http://127.0.0.1:8207"
    for port in ((5297, 8207) if analytics or demo else (5298, 8208)):
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                raise RuntimeError(f"Isolated test port {port} is already listening")
    from test_quiz_followup_worker import POLICY

    prefix = "fa" if analytics or demo else "fb"
    env = test_environment(f"edumind_catalog_p15_t020_{prefix}_" + uuid4().hex[:8])
    env = {
        k: env[k]
        for k in (
            "PATH",
            "HOME",
            "TMPDIR",
            "LANG",
            "EDUMIND_DATABASE_URL",
            "EDUMIND_TEST_DATABASE_URL",
        )
        if k in env
    }
    env.update(
        EDUMIND_LOOPBACK_HTTP="1",
        EDUMIND_PRODUCT_MODE="dynamic",
        EDUMIND_OM_GENERATION_DEV="1",
        EDUMIND_QUIZ_FOLLOWUP_POLICY=json.dumps(POLICY),
        EDUMIND_PUBLIC_ORIGIN=BASE,
        EDUMIND_API_PROXY_TARGET=API,
        PYTHONPATH=os.pathsep.join(
            str(p) for p in (ROOT, ROOT / "backend", ROOT / "backend/tests")
        ),
        PYTHONDONTWRITEBYTECODE="1",
    )
    if analytics:
        from datetime import UTC, datetime
        env.update(ANALYTICS_APPROVED_AT=datetime.now(UTC).isoformat(),
                   ANALYTICS_STACK=str(uuid4()), ANALYTICS_BANKER=str(uuid4()))
    if demo:
        if profile_demo:
            env["DEMO_PROFILE_REPLAY"] = "1"
        sys.modules["quiz_followup_smoke"] = sys.modules[__name__]
        from tempfile import mkdtemp
        env["DEMO_PRACTICE_REPLAY"] = mkdtemp(prefix="edumind-fa-practice-")
        print("Demo practice replay evidence:", env["DEMO_PRACTICE_REPLAY"], flush=True)
    basic_quiz.BASE = BASE
    os.environ.clear()
    os.environ.update(env)
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT / "backend",
        check=True,
    )
    subprocess.run(
        [sys.executable, "-m", "scripts.backfill_mistakes"], cwd=ROOT, check=True
    )
    api = [sys.executable, str(Path(__file__).resolve()), "--serve"]
    vite = [
        "node",
        "node_modules/vite/bin/vite.js",
        "--host",
        "127.0.0.1",
        "--port",
        "5297" if analytics or demo else "5298",
        "--strictPort",
    ]
    with (
        server(vite, ROOT / "web", env, BASE),
        sync_playwright() as playwright,
    ):
        browser = playwright.chromium.launch()
        try:
            if demo:
                from demo_practice_fixture import exercise as demo_exercise, reopen, seed
                with server(api, ROOT / "backend", env, API + "/health"):
                    case = seed(browser)
                    if profile_demo:
                        from demo_profile_fixture import configure_history
                        configure_history(case)
                env["DEMO_PRACTICE_STAGE"] = "companion"
                with server(api, ROOT / "backend", env, API + "/health"):
                    if profile_demo:
                        from demo_profile_fixture import exercise_profile
                        exercise_profile(case)
                        return
                    evidence = demo_exercise(case)
                with server(api, ROOT / "backend", env, API + "/health"):
                    reopen(case, evidence)
                return
            with server(api, ROOT / "backend", env, API + "/health"):
                if check is not None:
                    check(browser)
                    return
                page, courses = exercise(browser)
                verify_ledger(courses)
            with server(api, ROOT / "backend", env, API + "/health"):
                after_restart(page, courses)
                verify_ledger(courses)
                cases = recovery_cases(page)
            env["RESUME_AUDIT"] = "1"
            with server(api, ROOT / "backend", env, API + "/health"):
                resume_cases(page, cases)
                cases["栈·未决"] = start_unknown(page)
            with server(api, ROOT / "backend", env, API + "/health"):
                check_unknown(page, *cases["栈·未决"])
                verify_recovery_usage(cases)
        finally:
            browser.close()


if __name__ == "__main__":
    sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "backend/tests")]
    if sys.argv[1:] == ["--serve"]:
        serve()
    else:
        run(demo=sys.argv[1:] in (["--demo-practice"], ["--demo-profile"]),
            profile_demo=sys.argv[1:] == ["--demo-profile"])
