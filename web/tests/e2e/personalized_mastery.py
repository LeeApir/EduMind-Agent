"""Real Vue, API and PostgreSQL with a loopback-only fixed practice gateway."""

import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from uuid import UUID, uuid4

import basic_quiz
from account_workspace import ROOT, open_account, server
from basic_quiz import PASSWORD, button, practice, publish
from playwright.sync_api import expect, sync_playwright
from quiz_followup_smoke import API, BASE, await_paper, background_dbwork, double_click

STACK_CASES = (
    ("依次压入 1、2。第一个弹出什么？填整数。", "2", "1", "initial-push"),
    (
        "空栈容量为 2。依次压入 A、B、C，第三次压入失败。弹空时首先弹出哪个？填大写字母。",
        "B",
        "C",
        "failed-push",
    ),
    (
        "向 S1 压入 A、B。将 S1 逐项弹出并压入空栈 S2。S2 首先弹出哪个？填大写字母。",
        "A",
        "A",
        "stack-transfer",
    ),
    ("依次压入 3、4。第一个弹出什么？填整数。", "4", "4", "initial-push"),
    (
        "空栈按 A、B、C 的顺序压入，可在任意两次压入之间弹出。能否得到 C、A、B？填能或不能。",
        "不能",
        "不能",
        "feasible-permutation",
    ),
    (
        "A、B、C 自底到顶，依次弹出两项存到变量，再按取出顺序压回。最先弹出哪个？填大写字母。",
        "B",
        "B",
        "restore-variables",
    ),
    (
        "栈底至栈顶是 A、B、A、C。逐项弹出，弹出第一个 A 后立刻停止。此时栈顶是谁？"
        "填大写字母。",
        "B",
        "A",
        "stop-at-first-match",
    ),
    (
        "递归调用的调用栈底到顶为 main、f、g。g 返回后 f 调用 h，h 又调用 k。"
        "接下来连续两次返回后，栈顶是哪个函数？填函数名。",
        "f",
        "main",
        "recursive-return",
    ),
    (
        "两个栈模拟队列。S1 从底到顶是 A、B，S2 为空。首次出队先全部搬到 S2，再弹出 A。"
        "随后 C 入 S1。下一次出队是谁？填大写字母。",
        "B",
        "B",
        "queue-drain-priority",
    ),
    (
        "已执行操作 A、B、C，依次压在撤销栈。撤销两次，将它们逐项压入重做栈。"
        "重做一次，从重做栈弹出哪项？填大写字母。",
        "B",
        "B",
        "undo-redo",
    ),
    (
        "空栈先尝试弹出，再压入 A，再弹出。最后一次弹出什么？填大写字母。",
        "A",
        "A",
        None,
    ),
    ("简述栈的后进先出原则。", "最后压入的元素先弹出。", "最后进来的先出去", None),
)
SELF_CASE = STACK_CASES[-1]
LONG_HISTORY_CASES = (SELF_CASE,) * 12 + (
    (
        "容量为三的空栈先压入 A，再清空，再压 B。最终栈顶是什么？填大写字母。",
        "B",
        "A",
        "clear-stack",
    ),
    (
        "在空栈上依次压入 A、B、C，但每压一项立即弹出。三轮结束后栈中有几个元素？填整数。",
        "0",
        "1",
        "round-empty",
    ),
    (
        "A、B、C 按此顺序入栈，可以在任意时刻合法出栈。有多少种出栈顺序？填整数。",
        "5",
        "4",
        "count-permutations",
    ),
)
BANKER_CASE = (
    "Work=(1,1)，P0 Need=(1,2)、Allocation=(2,0)，"
    "P1 Need=(1,0)、Allocation=(0,1)。最先能完成的是哪个进程？填 P0 或 P1。",
    "P1",
    "P1",
    "componentwise-work",
)


def serve():
    import uvicorn
    from app.core import provider_factory
    from app.main import app
    from app.services.course_mastery_review import question_shape
    from app.services.provider_gateway import (
        ProviderGateway,
        StructuredResult,
        TokenUsage,
    )
    from scripts.live_demo_courses import loopback_audit
    from test_basic_quiz_generation import BANKER_QUIZ, item
    from test_basic_quiz_worker import passing_item_audit
    from test_free_course_api import database_url

    assert database_url() == os.environ["EDUMIND_DATABASE_URL"]
    assert database_url().split("/")[-1].startswith("edumind_catalog_p15_t020_fb_")
    sys.addaudithook(loopback_audit)

    class Fixed:
        stack_index = 0

        async def generate_structured(self, request):
            payload = json.loads(request.prompt.messages[-1].content)
            if request.stage == "generate":
                target = payload["target"]
                banker = payload["goal"] == "银行家算法"
                index = self.stack_index
                prompt, answer, _, family = (
                    BANKER_CASE if banker else (STACK_CASES + LONG_HISTORY_CASES)[index]
                )
                if not banker:
                    self.stack_index += 1
                result = item(
                    "essay" if prompt == SELF_CASE[0] else "fill",
                    prompt,
                    answer,
                    "按题中给定的状态和操作顺序逐步判断。",
                    topic=1,
                )
                result["topic_ids"] = [target["id"]]
                result["dimensions"].update(payload["preferences"])
                if family:
                    result["mastery"] = {
                        "topic_id": target["id"],
                        "target_id": target["assessment_goal"],
                        "decision_structure": family,
                        "primary_ability": "process_tracking",
                    }
                print(
                    "fixed generate",
                    payload["goal"],
                    target["id"],
                    payload["preferences"],
                    prompt,
                    flush=True,
                )
            elif request.stage == "questions":
                result = BANKER_QUIZ
                print("fixed basic questions", payload["goal"], flush=True)
            else:
                assert request.stage == "review", request.stage
                result = passing_item_audit(request)
                candidate = payload["items"][0]["question"]
                mark = candidate.get("mastery")
                if mark:
                    inventory = payload["references"]["mastery_comparison"]
                    result["items"][0]["mastery"] = {
                        **mark,
                        "comparisons": {
                            entry["key"]: (
                                "equivalent"
                                if question_shape(entry["question"])
                                == question_shape(candidate)
                                else "distinct"
                            )
                            for entry in inventory
                            if mark["topic_id"] in entry["topic_ids"]
                        },
                    }
                print("fixed review", candidate["prompt"], flush=True)
            return StructuredResult(result, "fixed", TokenUsage(10, 4))

    adapter = Fixed()

    def forbidden(*args, **kwargs):
        raise AssertionError("Only fixed responses are allowed.")

    provider_factory.build_server_provider_gateway = forbidden
    provider_factory.build_default_provider_gateway = lambda: ProviderGateway(adapter)
    uvicorn.run(app, host="127.0.0.1", port=8208, access_log=False, proxy_headers=False)


def seed(page):
    from app.services.course_runtime import activate_dispatch
    from app.services.course_topics import _ground_topics, read_topic_work, save_topics
    from test_course_topics import BANKER, STACK, candidate

    owner = UUID(page.request.get(BASE + "/api/auth/me").json()["id"])
    stack = publish(owner, "栈", STACK, automatic=False)
    banker = publish(owner, "银行家算法", BANKER, automatic=False)

    async def prepare_material(sessions):
        async with sessions.begin() as db:
            await activate_dispatch(db, drained=True)
            for course, lessons in ((stack, STACK), (banker, BANKER)):
                work = await read_topic_work(db, owner, course)
                topics = [
                    candidate(*lesson, scene=f"scene-{i}")
                    for i, lesson in enumerate(lessons, 1)
                ]
                if course == stack:
                    topics[0]["assessment_goals"] = ["辨认出栈约束", "解释空栈状态"]
                manifest = _ground_topics(work.source, {"topics": topics})
                await save_topics(db, owner, work.source, manifest)

    background_dbwork(prepare_material)
    return stack, banker


def read(page, path, status=200):
    response = page.request.get(BASE + path)
    assert response.status == status, (path, response.status, response.text())
    return response.json()


def choose_course(page, course):
    page.get_by_label("练习课程").select_option(str(course))
    expect(button(page, "生成一道题")).to_be_enabled()


def one_answer(page, case, result):
    prompt, _, answer, _ = case
    double_click(button(page, "生成一道题"))
    expect(page.get_by_role("heading", name=prompt, exact=True)).to_be_visible()
    page.get_by_role("textbox", name="本次作答").fill(answer)
    with page.expect_response(lambda r: r.url.endswith("/answer")) as saved:
        double_click(button(page, "提交答案"))
    response = saved.value
    assert response.ok, response.text()
    record = response.json()
    assert (
        record["feedback"]["response"] == answer
        and record["feedback"]["result"] == result
    )
    expect(
        page.get_by_role(
            "heading",
            name={
                "correct": "练习反馈 · 正确",
                "incorrect": "练习反馈 · 错误",
                "self": "练习反馈 · 自评",
            }[result],
        )
    ).to_be_visible()
    return record


def mastery(page, course, topic, level, assessed, total, size, review):
    snapshot = read(page, f"/api/courses/{course}/mastery")
    node = next(entry for entry in snapshot["topics"] if entry["topic_id"] == topic)
    assert (
        node["level"],
        node["assessed_target_count"],
        node["target_count"],
        node["evidence_count"],
        node["review_suggested"],
    ) == (level, assessed, total, size, review), node
    return node


def legacy_mistake(page, course):
    practice(page, course)
    button(page, "准备基础测验").click()
    await_paper(page, course)
    practice(page, course)
    # Intentionally leave every other item blank.
    page.get_by_role("checkbox").last.check()
    button(page, "提交").click()
    button(page.get_by_role("dialog"), "确认提交").click()
    expect(page.get_by_role("region", name="本次测验结果")).to_be_visible()


def exercise(browser):
    page = browser.new_page(viewport={"width": 1280, "height": 850})
    page.set_default_timeout(20000)
    page.goto(BASE)
    open_account(page, "注册", "MasteryLearner", PASSWORD)
    stack, banker = seed(page)
    for course in (stack, banker):
        assert read(page, f"/api/courses/{course}/basic-quiz")["state"] != "ready"
    page.goto(BASE + "/mistakes")
    button(page, "开始练习").click()
    choose_course(page, stack)
    topic = page.get_by_label("练习知识点（选填）")
    topic.select_option("topic-1")
    choose_course(page, banker)
    expect(topic).to_have_value("")
    topic.select_option("topic-2")
    topic.select_option("")
    expect(topic).to_have_value("")
    topic.select_option("topic-2")
    page.get_by_role("radio", name="自定义练习").check()
    preferences = page.get_by_role("group", name="出题偏好（选填）").get_by_role(
        "combobox"
    )
    for index, value in enumerate(("常规应用", "核心", "条件变式", "单知识点")):
        preferences.nth(index).select_option(value)
    banker_answer = one_answer(page, BANKER_CASE, "correct")
    for value in ("常规应用", "核心", "条件变式", "单知识点"):
        expect(
            page.locator(".practice-feedback dd").get_by_text(value, exact=True)
        ).to_be_visible()
    node = mastery(page, banker, "topic-2", "initial", 1, 1, 1, False)
    assert (
        node["targets"][0]["evidence"][0]["attempt_id"] == banker_answer["attempt_id"]
    )

    page.set_viewport_size({"width": 390, "height": 850})
    choose_course(page, stack)
    expected = [
        ("incorrect", "unassessed", 0, 1, True),
        ("incorrect", "not_mastered", 1, 2, True),
        ("correct", "initial", 1, 3, False),
        ("correct", "initial", 1, 3, False),
        ("correct", "basic", 1, 4, False),
        ("correct", "proficient", 1, 5, False),
        ("incorrect", "proficient", 1, 6, True),
        ("incorrect", "basic", 1, 7, True),
        ("correct", "basic", 1, 8, False),
        ("correct", "proficient", 1, 9, False),
        ("correct", "proficient", 1, 9, False),
        ("self", "proficient", 1, 9, False),
    ]
    answers = []
    for index, (case, expectations) in enumerate(
        zip(STACK_CASES, expected, strict=True)
    ):
        result, level, assessed, count, review = expectations
        if index == 1:
            page.get_by_role("radio", name="薄弱点练习").check()
        elif index == 2:
            page.get_by_role("radio", name="挑战练习").check()
        answer = one_answer(page, case, result)
        answers.append(answer)
        node = mastery(page, stack, "topic-1", level, assessed, 3, count, review)
        seen = [basis["attempt_id"] for basis in node["targets"][0]["evidence"]]
        assert (answer["attempt_id"] in seen) == (index in (0, 1, 2, 4, 5, 6, 7, 8, 9))
        if index < len(expected) - 1:
            button(page, "返回选题").click()
        print(
            "stack visible grade", index + 1, level, assessed, count, review, flush=True
        )

    summary = page.get_by_role("region", name="本课知识点掌握度")
    expect(summary.get_by_text("栈的进出顺序 · 熟练掌握", exact=True)).to_be_visible()
    expect(summary.get_by_text("已评 1/3 · 9 次有效作答")).to_be_visible()
    summary.locator("summary").first.press("Enter")
    expect(summary.get_by_text("辨认出栈约束 · 待评估")).to_be_visible()
    expect(summary.get_by_text(STACK_CASES[0][0] + " · 答错")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    page.reload()
    button(page, "开始练习").click()
    page.get_by_role(
        "button", name="栈 · 栈的进出顺序 · 挑战练习 · 自评", exact=False
    ).click()
    expect(page.get_by_role("heading", name="练习反馈 · 自评")).to_be_visible()
    expect(page.get_by_text("参考答案", exact=True)).to_be_visible()

    for index, case in enumerate(LONG_HISTORY_CASES, start=13):
        button(page, "返回选题").click()
        answer = one_answer(page, case, "self" if index <= 24 else "incorrect")
        answers.append(answer)
        level = "proficient" if index <= 25 else "basic"
        count = 9 + max(0, index - 24)
        node = mastery(page, stack, "topic-1", level, 1, 3, count, index >= 25)
        basis_ids = {basis["attempt_id"] for basis in node["targets"][0]["evidence"]}
        assert (answer["attempt_id"] in basis_ids) == (index >= 25)
        print("long history", index, level, count, flush=True)

    legacy_mistake(page, banker)
    legacy = read(page, "/api/mistakes")
    mixed = read(page, "/api/mistakes?view=mixed")
    assert set(legacy) == {"groups"} and mixed["view"] == "mixed"
    old = [e for group in legacy["groups"] for e in group["entries"]]
    new = [e for group in mixed["groups"] for e in group["entries"]]
    assert len(old) == 1 and old[0] in new and old[0]["origin"] == "original"
    assert {e["attempt_id"] for e in new if e["origin"] == "personalized"} == {
        item["attempt_id"]
        for item in answers
        if item["feedback"]["result"] == "incorrect"
    }
    personal = f"/api/mistakes/personalized/{answers[0]['attempt_id']}"
    assert read(page, personal)["entry"]["attempt_id"] == answers[0]["attempt_id"]
    assert (
        read(page, personal + "/redo")["question"] == answers[0]["feedback"]["question"]
    )
    read(page, f"/api/mistakes/personalized/{old[0]['submission_id']}", 404)
    return page, stack, banker, personal, answers


def after_restart(page, stack, banker, personal, answers):
    before = mastery(page, stack, "topic-1", "basic", 1, 3, 12, True)
    assert before["targets"][0]["evidence"][0]["attempt_id"] == answers[0]["attempt_id"]
    mastery(page, banker, "topic-2", "initial", 1, 1, 1, False)
    page.goto(BASE + "/mistakes")
    page.get_by_role("group", name="筛选错题").get_by_role(
        "combobox"
    ).first.select_option(str(stack))
    row = page.locator(".mistake-question").filter(has_text=STACK_CASES[0][0])
    row.click()
    button(page, "重新作答").click()
    page.get_by_role("textbox", name="本次作答").fill("2")
    button(page, "提交").click()
    expect(row.locator("..").get_by_text("正确", exact=True)).to_be_visible()
    assert mastery(page, stack, "topic-1", "basic", 1, 3, 12, True) == before
    assert read(page, personal)["attempts"][-1]["source"] == "redo"
    page.set_viewport_size({"width": 1280, "height": 850})
    page.get_by_label("账号菜单：MasteryLearner").click()
    button(page, "退出登录").click()
    expect(page).to_have_url(BASE + "/")
    open_account(page, "注册", "MasteryOther", PASSWORD)
    read(page, personal, 404)
    read(page, f"/api/courses/{stack}/mastery", 404)
    assert read(page, "/api/mistakes?view=mixed") == {"view": "mixed", "groups": []}


def verify_storage(stack, banker):
    from app.services.course_step_store import query

    async def inspect(sessions):
        async with sessions() as db:
            rows = (
                await query(
                    db,
                    """
                SELECT a.ordinal,a.hint_seen,a.feedback->>'result' AS result,
                       m.attributions->0->>'novelty_check' AS novelty
                FROM personalized_attempts a
                LEFT JOIN mastery_question_annotations m
                  ON m.source='personalized' AND m.source_id=a.job_id
                WHERE a.course_id=:course ORDER BY a.submitted_at
            """,
                    course=stack,
                )
            ).all()
            assert [tuple(row) for row in rows] == [
                (1, False, "incorrect", "distinct"),
                (1, False, "incorrect", "distinct"),
                (1, False, "correct", "distinct"),
                (1, None, "correct", "equivalent"),
                (1, False, "correct", "distinct"),
                (1, False, "correct", "distinct"),
                (1, False, "incorrect", "distinct"),
                (1, False, "incorrect", "distinct"),
                (1, False, "correct", "distinct"),
                (1, False, "correct", "distinct"),
                (1, None, "correct", None),
                (1, None, "self", None),
                *[(1, None, "self", None)] * 12,
                *[(1, False, "incorrect", "distinct")] * 3,
                (2, True, "correct", "distinct"),
            ], rows
            ledger = (
                await query(
                    db,
                    """
                SELECT j.course_id,d.step,count(*),sum(r.calls),sum(r.tokens)
                FROM personalized_dispatches d JOIN personalized_jobs j ON j.id=d.job_id
                JOIN om_run_settlements r ON r.attempt_id=d.attempt_id
                GROUP BY j.course_id,d.step
            """,
                )
            ).all()
            assert set(map(tuple, ledger)) == {
                (course, step, count, count, 14 * count)
                for course, count in (
                    (stack, len(STACK_CASES) + len(LONG_HISTORY_CASES)),
                    (banker, 1),
                )
                for step in ("generate", "review")
            }, ledger

    background_dbwork(inspect)
    print(
        "immutable attempts, independent/unknown/assisted provenance and 56 settled calls passed",
        flush=True,
    )


def run():
    from scripts.run_catalog_db_tests import test_environment

    for port in (5298, 8208):
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                raise RuntimeError(f"Isolated test port {port} is already listening")
    raw = test_environment("edumind_catalog_p15_t020_fb_m76_" + uuid4().hex[:6])
    env = {
        key: raw[key]
        for key in (
            "PATH",
            "HOME",
            "TMPDIR",
            "LANG",
            "EDUMIND_DATABASE_URL",
            "EDUMIND_TEST_DATABASE_URL",
        )
        if key in raw
    }
    limit = {"calls": 3, "input_bytes": 160_000, "tokens": 320_000}
    env.update(
        EDUMIND_LOOPBACK_HTTP="1",
        EDUMIND_PRODUCT_MODE="dynamic",
        EDUMIND_OM_GENERATION_DEV="1",
        EDUMIND_PERSONALIZED_PRACTICE_POLICY=json.dumps(
            {"generate": limit, "review": limit}
        ),
        EDUMIND_PUBLIC_ORIGIN=BASE,
        EDUMIND_API_PROXY_TARGET=API,
        PYTHONPATH=os.pathsep.join(
            str(p) for p in (ROOT, ROOT / "backend", ROOT / "backend/tests")
        ),
        PYTHONDONTWRITEBYTECODE="1",
    )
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
        "5298",
        "--strictPort",
    ]
    with server(vite, ROOT / "web", env, BASE), sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            with server(api, ROOT / "backend", env, API + "/health"):
                page, stack, banker, personal, answers = exercise(browser)
            with server(api, ROOT / "backend", env, API + "/health"):
                after_restart(page, stack, banker, personal, answers)
                verify_storage(stack, banker)
        finally:
            browser.close()


if __name__ == "__main__":
    sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "backend/tests")]
    if sys.argv[1:] == ["--serve"]:
        serve()
    else:
        run()
