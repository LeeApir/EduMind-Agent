"""Run from the repository root with the locked backend Python and test PostgreSQL.

backend/.venv/bin/python web/tests/e2e/basic_quiz.py
"""

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

from account_workspace import ROOT, open_account, server
from playwright.sync_api import expect, sync_playwright

BASE = "http://127.0.0.1:5296"
API = "http://127.0.0.1:8206"
PASSWORD = "isolated quiz browser password"


def serve_api():
    import uvicorn
    from app import main
    from app.core import provider_factory
    from scripts.live_demo_courses import loopback_audit

    def forbidden(*args, **kwargs):
        raise AssertionError("External providers forbidden")

    sys.addaudithook(loopback_audit)
    provider_factory.build_default_provider_gateway = forbidden
    provider_factory.build_server_provider_gateway = forbidden
    # Drive the real dispatcher explicitly to make each failure and retry observable.
    main.course_generation_enabled = lambda: False
    uvicorn.run(
        main.app, host="127.0.0.1", port=8206, access_log=False, proxy_headers=False
    )


def publish(owner, title, lessons, *, automatic, course=None):
    from app.models.course_generation_job import CourseGenerationJob
    from app.services.course_runtime import activate_dispatch, bind_dispatch_scope
    from app.services.course_step_store import JobScope, one
    from app.services.generated_classrooms import save_generated_classroom
    from test_course_topics import draft, material
    from test_free_course_api import dbwork

    course = course or uuid4()

    async def seed(sessions):
        classroom = material(course, title, lessons)
        async with sessions.begin() as db:
            if automatic:
                await activate_dispatch(db, drained=True)
            await save_generated_classroom(
                db, owner, course, title, classroom, prepare_quiz=automatic
            )
            progress = {
                "plan": {"outlines": classroom["outlines"]},
                "scenes_completed": len(classroom["scenes"]),
                "calls_used": 5,
                "call_limit": 25,
                "handout": {"status": "ready", "draft": draft(lessons)},
            }
            job = CourseGenerationJob(
                id=uuid4(),
                user_id=owner,
                course_id=course,
                idempotency_key=str(course),
                goal=title,
                state="queued",
                progress=progress,
            )
            db.add(job)
            await db.flush()
            if automatic:
                assert await bind_dispatch_scope(db, JobScope(owner, job.id))
            job.published_course_id = course
            job.state = "succeeded"
            assert (
                await one(
                    db,
                    "SELECT 1 FROM basic_quiz_prepare_grants WHERE course_id=:course",
                    course=course,
                )
                is None
            )

    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(dbwork, seed).result()
    return course


def dispatch(lessons, questions, *, refuse=False, steps=3):
    from test_basic_quiz_worker import FixedQuizGateway, dispatch as run_step
    from test_free_course_api import dbwork

    adapter = FixedQuizGateway(lessons=lessons, questions=questions)
    if refuse:
        adapter.refuse_stage = "questions"

    async def run(sessions):
        for _ in range(steps):
            if not await run_step(sessions, adapter):
                break

    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(dbwork, run).result()
    return adapter.stages


def button(page, name):
    return page.get_by_role("button", name=name, exact=True)


def practice(page, course):
    page.goto(f"{BASE}/courses/{course}/practice")


def submit(page, course):
    path = f"/api/courses/{course}/basic-quiz/submissions"
    with page.expect_response(lambda response: response.url.endswith(path)) as posted:
        button(page, "提交").click()
    response = posted.value
    assert response.status == 200
    expect(page.get_by_role("region", name="本次测验结果")).to_be_visible()
    request = response.request
    headers = request.all_headers()
    replay = page.request.post(
        BASE + path,
        data=request.post_data_json,
        headers={
            "Origin": BASE,
            "X-CSRF-Token": headers["x-csrf-token"],
            "Idempotency-Key": headers["idempotency-key"],
        },
    )
    assert replay.status == 200 and replay.json() == response.json()
    return response.json()


def exercise(browser):
    from test_basic_quiz_generation import BANKER_QUIZ, STACK_QUIZ
    from test_course_topics import BANKER, STACK

    page = browser.new_page()
    writes = []
    page.on(
        "request",
        lambda req: writes.append(req.url)
        if req.method == "POST" and req.url.endswith(("/prepare", "/submissions"))
        else None,
    )
    page.goto(BASE)
    open_account(page, "注册", "QuizLearner", PASSWORD)
    owner = UUID(page.request.get(BASE + "/api/auth/me").json()["id"])
    stack = publish(owner, "栈", STACK, automatic=True)
    assert dispatch(STACK, STACK_QUIZ, steps=1) == ["topics"]
    practice(page, stack)
    expect(page.get_by_text("正在准备试题。")).to_be_visible()
    expect(button(page, "准备基础测验")).to_have_count(0)
    assert not writes
    assert dispatch(STACK, STACK_QUIZ, refuse=True) == ["questions"]
    expect(
        page.get_by_text("测验生成中断，已保留进度，可以继续生成。", exact=True)
    ).to_be_visible()
    page.reload()
    continuation = button(page, "继续生成")
    prepare_path = f"/api/courses/{stack}/basic-quiz/prepare"
    with page.expect_response(
        lambda response: response.url.endswith(prepare_path)
    ) as posted:
        continuation.evaluate("(element) => { element.click(); element.click(); }")
    assert posted.value.status == 202
    assert posted.value.json()["generation"] == 2
    expect(page.get_by_text("正在准备试题。")).to_be_visible()
    expect(continuation).to_have_count(0)
    assert writes == [BASE + prepare_path]

    page.get_by_label("账号菜单：QuizLearner").click()
    button(page, "退出登录").click()
    open_account(page, "注册", "OtherLearner", PASSWORD)
    practice(page, stack)
    expect(page.get_by_text("课程不存在，或当前身份无权访问。")).to_be_visible()
    expect(continuation).to_have_count(0)
    page.get_by_label("账号菜单：OtherLearner").click()
    button(page, "退出登录").click()
    open_account(page, "登录", "QuizLearner", PASSWORD)
    practice(page, stack)
    expect(page.get_by_text("正在准备试题。")).to_be_visible()
    expect(continuation).to_have_count(0)
    assert dispatch(STACK, STACK_QUIZ, steps=1) == ["questions"]
    expect(page.get_by_text("正在检查试题。")).to_be_visible()
    assert dispatch(STACK, STACK_QUIZ) == ["review"]
    expect(page.get_by_text("共 3 道题")).to_be_visible()
    paper = page.get_by_role("region", name="课后练习")
    paper.get_by_role("radio").first.check()
    expect(page.get_by_text("已自动保存")).to_be_visible()
    page.reload()
    expect(paper.get_by_role("radio").first).to_be_checked()
    button(page, "课程讲义").click()
    expect(page.get_by_role("region", name="课程讲义")).to_be_visible()
    button(page, "课后练习").click()
    expect(paper.get_by_role("radio").first).to_be_checked()
    paper.locator("input[type=text]").fill("1")
    paper.locator("textarea").fill("先弹出 C，再弹出 B")
    result = submit(page, stack)
    assert [item["result"] for item in result["items"]] == [
        "incorrect",
        "correct",
        "self",
    ]
    expect(page.get_by_label("本次测验结果")).to_be_focused()
    answer_card = page.get_by_role("complementary", name="答题卡")
    expect(answer_card.get_by_role("button", name="第 1 题，答错")).to_be_visible()
    expect(answer_card.get_by_role("button", name="第 2 题，答对")).to_be_visible()
    expect(answer_card.get_by_role("button", name="第 3 题，待自评")).to_be_visible()
    expect(page.get_by_role("region", name="第 1 题解析")).to_be_visible()
    expect(page.get_by_role("region", name="第 3 题解析")).to_be_visible()
    expect(page.get_by_role("region", name="第 2 题解析")).to_have_count(0)
    expect(page.locator(".quiz-feedback-toggle").nth(1)).to_have_attribute(
        "aria-expanded", "false"
    )
    page.locator(".quiz-feedback-toggle").nth(1).press("Enter")
    expect(page.get_by_role("region", name="第 2 题解析")).to_be_visible()
    page.reload()
    expect(page.get_by_role("heading", name="基础知识测验复盘")).to_be_visible()
    button(page, "查看原题").click()
    expect(page.get_by_role("heading", name="01 · 单选题")).to_be_focused()
    first = page.get_by_role("region", name="第 1 题解析")
    button(first, "回顾课堂").click()
    expect(page.get_by_test_id("play-toggle")).to_be_enabled()
    page.get_by_test_id("play-toggle").click()
    expect(page.get_by_test_id("play-toggle")).to_have_attribute("data-mode", "playing")
    button(page, "课后练习").click()
    expect(page.get_by_role("heading", name="01 · 单选题")).to_be_focused()
    print(
        "Stack: automatic preparation, one continuation request, account switch and reopen, "
        "draft, submission, review and classroom return passed.",
        flush=True,
    )

    banker = publish(owner, "银行家算法", BANKER, automatic=False)
    practice(page, banker)
    button(page, "准备基础测验").click()
    expect(page.get_by_text("正在整理知识点。")).to_be_visible()
    assert dispatch(BANKER, BANKER_QUIZ) == ["topics", "questions", "review"]
    expect(page.get_by_text("共 4 道题")).to_be_visible()
    paper.get_by_role("checkbox").nth(0).check()
    paper.get_by_role("checkbox").nth(1).check()
    paper.locator("input[type=text]").fill("4")
    paper.get_by_role("radio").first.check()
    paper.locator("textarea").fill("归还资源后工作向量为 5")
    result = submit(page, banker)
    assert [item["result"] for item in result["items"]] == [
        "correct",
        "correct",
        "correct",
        "self",
    ]
    practice(page, banker)
    expect(page.get_by_role("heading", name="基础知识测验复盘")).to_be_visible()
    expect(page.get_by_text("回顾错题")).to_have_count(0)
    button(page, "查看解析").click()
    fourth = page.get_by_role("region", name="第 4 题解析")
    button(fourth, "查看讲义").click()
    expect(page.get_by_role("region", name="课程讲义")).to_be_visible()
    expect(page.locator('[data-anchor="topic-1"]')).to_contain_text("安全序列")
    button(page, "课后练习").click()
    expect(page.get_by_role("heading", name="04 · 简答题")).to_be_focused()
    print(
        "Banker: manual preparation, mixed answers, no mistakes, chapter and question return passed.",
        flush=True,
    )

    path = f"/api/courses/{banker}/basic-quiz"
    review = path + "/submissions/" + result["submission_id"]
    outsider = browser.new_page()
    outsider.goto(BASE)
    expect(button(outsider, "登录 / 注册").first).to_be_visible()
    expect(outsider.get_by_label("这次学习的目标")).to_be_visible()
    assert outsider.request.get(BASE + "/api/auth/me").json()["is_guest"]
    for action in ("访客", "登录"):
        if action == "登录":
            open_account(outsider, action, "OtherLearner", PASSWORD)
        for endpoint in (path, review):
            response = outsider.request.get(BASE + endpoint)
            assert response.status == 404, (action, response.status)
        practice(outsider, banker)
        expect(outsider.get_by_text("课程不存在，或当前身份无权访问。")).to_be_visible()
        expect(outsider.get_by_text("归还资源后工作向量为 5")).to_have_count(0)
        outsider.goto(BASE)
    page.get_by_label("账号菜单：QuizLearner").click()
    button(page, "退出登录").click()
    expect(button(page, "登录 / 注册").first).to_be_visible()
    open_account(page, "登录", "QuizLearner", PASSWORD)
    practice(page, banker)
    button(page, "查看解析").click()
    expect(
        page.locator(".quiz-questions textarea, .review-item").filter(
            has_text="归还资源后工作向量为 5"
        )
    ).to_have_count(1)
    assert writes == [
        BASE + prepare_path,
        f"{BASE}/api/courses/{stack}/basic-quiz/submissions",
        f"{BASE}/api/courses/{banker}/basic-quiz/prepare",
        f"{BASE}/api/courses/{banker}/basic-quiz/submissions",
    ]
    assert dispatch(BANKER, BANKER_QUIZ) == []
    print(
        "Guest and second account denied. Re-login restored the original submission.",
        flush=True,
    )


def run():
    from scripts.run_catalog_db_tests import test_environment

    env = test_environment("edumind_catalog_p15_t020_quiz_" + uuid4().hex[:8])
    env = {
        key: env[key]
        for key in (
            "PATH",
            "HOME",
            "TMPDIR",
            "LANG",
            "EDUMIND_DATABASE_URL",
            "EDUMIND_TEST_DATABASE_URL",
        )
        if key in env
    }
    env.update(
        EDUMIND_LOOPBACK_HTTP="1",
        EDUMIND_PRODUCT_MODE="dynamic",
        EDUMIND_OM_GENERATION_DEV="1",
        EDUMIND_PUBLIC_ORIGIN=BASE,
        EDUMIND_API_PROXY_TARGET=API,
        PYTHONPATH=os.pathsep.join(
            str(path) for path in (ROOT, ROOT / "backend", ROOT / "backend/tests")
        ),
    )
    os.environ.clear()
    os.environ.update(env)
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT / "backend",
        check=True,
    )
    api = [sys.executable, __file__, "--serve"]
    vite = [
        "node",
        "node_modules/vite/bin/vite.js",
        "--host",
        "127.0.0.1",
        "--port",
        "5296",
        "--strictPort",
    ]
    with (
        server(api, ROOT / "backend", env, API + "/health"),
        server(vite, ROOT / "web", env, BASE),
    ):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                exercise(browser)
            finally:
                browser.close()


if __name__ == "__main__":
    sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "backend/tests")]
    if sys.argv[1:] == ["--serve"]:
        from test_free_course_api import database_url

        assert database_url() == os.environ["EDUMIND_DATABASE_URL"]
        serve_api()
    else:
        run()
