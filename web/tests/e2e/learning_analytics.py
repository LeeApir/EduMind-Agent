"""Run the mounted Vue, registered API and isolated PostgreSQL analytics workflow."""

import sys
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

from account_workspace import ROOT, capture, open_account, rename
from playwright.sync_api import expect
from quiz_followup_smoke import BASE, background_dbwork, button, course_flow, run

OVERVIEW = "/api/learning-analysis/overview"
HISTORY = "/api/learning-analysis/history"


def read(page, path):
    response = page.request.get(BASE + path)
    assert response.ok, response.text()
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def activity(page, course, lesson):
    page.goto(f"{BASE}/courses/{course}/{lesson}")
    endpoint = f"/api/courses/{course}/learning-position"
    with page.expect_response(lambda r: r.url.endswith(endpoint) and r.request.method == "POST") as save:
        if lesson == "classroom":
            player = page.frame_locator("iframe.course-classroom-player")
            player.get_by_test_id("start-playback").click()
        else:
            button(page, "三、小结与思考").press("Enter")
    assert save.value.ok, save.value.text()
    return save.value.json()


def inspect_course(page, course, review):
    report = f"/courses/{course}/analysis"
    expect(page).to_have_url(BASE + report)
    expect(page.locator(".course-analysis")).to_be_visible()
    detail = page.request.get(BASE + f"/api{report}/quizzes?submission_id={review['submission_id']}")
    assert detail.ok
    assert detail.json()["items"][0]["counts"]["answered_count"] == 3
    launcher = page.get_by_role("button", name="查看详情", exact=False).first
    launcher.press("Enter")
    drawer = page.locator("dialog.analysis-drawer")
    expect(drawer).to_be_visible()
    page.go_back()
    expect(drawer).to_have_count(0)
    expect(launcher).to_be_focused()


def revoke(course):
    from test_mistake_book import revoked_course

    return revoked_course(course, run=background_dbwork)


def inspect_history_withdrawal(page, stack, banker):
    page.goto(BASE + "/learning-analysis/overview")
    navigation = page.get_by_role("navigation", name="学习分析页面")
    overview_tab = navigation.get_by_role("button", name="学习概览")
    history_tab = navigation.get_by_role("button", name="学习记录")
    overview = page.get_by_role("region", name="学习概览")
    panel = page.get_by_role("region", name="学习记录")
    period = overview.get_by_label("时间范围")
    completed = overview.locator(".metrics div").filter(has_text="完成练习").locator("dd")

    def course_reviews(course, title):
        history_tab.press("Enter")
        panel.get_by_label("课程", exact=True).select_option(str(course))
        panel.get_by_label("活动类型").select_option("review")
        records = panel.get_by_role("button", name=f"查看记录 · {title}", exact=False)
        expect(records).to_have_count(2)
        return records.first

    def reopen_overview(expected_count, expected_titles):
        # Hold the real browser request to verify the previous projection is never shown while loading.
        pattern = f"**{OVERVIEW}?range=30&*"
        held = []

        def hold_request(route):
            held.append(route)

        page.route(pattern, hold_request)
        try:
            with page.expect_request(pattern):
                overview_tab.press("Enter")
            expect(overview.get_by_text("正在读取学习概览。")).to_be_visible()
            expect(overview.locator(".overview-body")).to_have_count(0)
            expect(period).to_have_value("30")
            assert len(held) == 1
            with page.expect_response(pattern) as refreshed:
                held.pop().continue_()
            assert refreshed.value.ok, refreshed.value.text()
            projection = refreshed.value.json()
            assert projection["totals"]["completed_exercises"] == expected_count
            assert [row["title"] for row in projection["courses"]] == expected_titles
            expect(completed).to_have_text(f"{expected_count} 道")
            expect(overview.locator(".course-row h3")).to_have_text(expected_titles)
            expect(overview.locator(".course-action")).to_have_count(len(expected_titles))
            expect(overview_tab).to_be_focused()
            return projection
        finally:
            page.unroute(pattern, hold_request)

    period.select_option("30")
    expect(completed).to_have_text("10 道")
    expect(overview.locator(".course-row h3")).to_have_count(2)
    record = course_reviews(banker, "银行家算法")
    record.press("Enter")
    expect(page.get_by_role("heading", name="原题反馈")).to_be_visible()
    with revoke(banker):
        assert page.request.get(BASE + f"/api/courses/{banker}/analysis").status == 404
        page.go_back()
        expect(panel.get_by_label("课程", exact=True)).to_have_value("")
        expect(panel.get_by_label("课程", exact=True)).to_be_focused()
        expect(panel.get_by_label("活动类型")).to_have_value("review")
        expect(panel).not_to_contain_text("银行家算法")
        expect(panel.get_by_role("button", name="查看记录 · 栈", exact=False)).to_have_count(2)
        assert read(page, HISTORY + f"?course_id={banker}&type=review")["days"] == []
        remaining = reopen_overview(5, ["栈"])
        assert remaining["current"]["distribution"] == remaining["courses"][0]["distribution"]

        record = course_reviews(stack, "栈")
        with revoke(stack):
            with page.expect_response(
                lambda result: f"/api/courses/{stack}/analysis/attempts/" in result.url and result.status == 404,
            ):
                record.press("Enter")
            expect(panel.get_by_label("课程", exact=True)).to_have_value("")
            expect(panel.get_by_label("活动类型")).to_have_value("review")
            expect(panel).not_to_contain_text("栈")
            expect(panel.get_by_role("heading", name="没有符合条件的学习记录")).to_be_visible()
            assert read(page, HISTORY + f"?course_id={stack}&type=review")["days"] == []
            empty = reopen_overview(0, [])
            assert not any(empty["totals"].values())
            assert empty["current"]["distribution"] is None
            assert all(not day["by_course"] for day in empty["days"])
            expect(overview.locator(".mastery-ring")).to_have_count(0)
            expect(overview.get_by_text("暂无可查看的课程学习记录。")).to_be_visible()
    print("PASS history withdraws on Back and 404; overview tab revalidates 10 → 5 → 0 without stale output.", flush=True)


def inspect_shared_course(page):
    from app.services.catalog_package import validate_package
    from app.services.catalog_publication import publish_catalog, revoke_catalog
    from app.services.course_step_store import query
    from catalog_fixtures import approval_fixture, package_fixture

    async def publish(sessions):
        async with sessions.begin() as db:
            package = package_fixture()
            package.manifest["package_id"] = "analytics-" + uuid4().hex[:20]
            package = validate_package(package.payload())
            release = await publish_catalog(
                db, package, approval=approval_fixture(package), trusted_digest=package.digest,
            )
            return str(release.id)

    release = background_dbwork(publish)
    assert release not in {row["course_id"] for row in read(page, OVERVIEW)["courses"]}
    page.goto(BASE + "/catalog")
    expect(page.get_by_label("课程范围与排序")).to_contain_text("共享课程")
    page.locator(".course-card").filter(has_text="链表插入").click()
    node = page.locator(".catalog-lesson-heading h2")
    expect(node).to_have_text("链表插入")
    endpoint = f"/api/courses/{release}/learning-position"
    with page.expect_response(lambda r: r.url.endswith(endpoint) and r.request.method == "POST") as save:
        button(page, "代码").click()
    assert save.value.ok, save.value.text()
    position = save.value.json()
    assert position["locator"]["anchor"] == "linked-list-insertion"
    page.goto(BASE + "/learning-analysis/overview")
    shared = next(row for row in read(page, OVERVIEW)["courses"] if row["course_id"] == release)
    assert shared["action"] == "resume" and shared["distribution"] is None
    button(page, f"继续学习 · {shared['title']}").click()
    expect(node).to_have_text("链表插入")
    assert f"release={release}" in page.url and "anchor=linked-list-insertion" in page.url
    page.reload()
    expect(node).to_have_text("链表插入")
    restored = read(page, endpoint + "?kind=handout")
    assert restored["position_revision"] == position["position_revision"]
    resume = page.url

    async def age_detail(sessions):
        async with sessions.begin() as db:
            await query(db, """
                UPDATE learning_activity_index SET occurred_at=clock_timestamp()-interval '8761 hours'
                WHERE shared_release_id=:release
            """, release=UUID(release))

    background_dbwork(age_detail)
    overview = read(page, OVERVIEW)
    assert next(row for row in overview["courses"] if row["course_id"] == release)["latest_position"][
        "locator"
    ] == position["locator"]
    assert overview["totals"]["active_courses"] == 2

    async def withdraw(sessions):
        async with sessions.begin() as db:
            await revoke_catalog(db, UUID(release))

    background_dbwork(withdraw)
    page.goto(resume)
    expect(page.get_by_role("alert")).to_contain_text("目前无法打开这门共享课程")
    assert release not in {row["course_id"] for row in read(page, OVERVIEW)["courses"]}
    print("PASS approved shared course observation, direct resume, non-writing refresh and withdrawal.", flush=True)


def inspect_review_advice(page, courses):
    stack, stack_review, _ = courses[0]
    banker, banker_review, _ = courses[1]
    wrong = banker_review["items"][1]
    assert wrong["result"] == "incorrect"
    answer = wrong["question"]
    reference = f"{banker_review['submission_id']}:{answer['question_id']}"
    summaries = {
        banker: f"第 02 题答错。{wrong['explanation']}",
        stack: "待评估。当前没有支持本课建议的可核实作答。",
    }
    mode = "waiting"
    evaluation_stage = "generating"
    held = []
    writes = []

    def observe(request):
        if request.resource_type in ("fetch", "xhr") and request.method != "GET":
            writes.append(request.url)

    def response_for(course, version):
        return {
            "course_id": str(course), "course_version": version, "extensions": [],
            "advice": {
                "basis": "verified_facts", "evaluation_id": None, "summary": summaries[course],
                "refs": [{"course_id": str(banker), "course_version": version,
                          "source": "basic_quiz", "attempt_id": reference}] if course == banker else [],
                "next_step": {"kind": "open_original", "label": "查看这道原题及解析。"}
                if course == banker else None,
            },
        }

    def evaluation_status(route):
        course = UUID(urlsplit(route.request.url).path.split("/")[3])
        review = banker_review if course == banker else stack_review
        route.fulfill(json={"course_id": str(course), "course_version": review["course_version"],
                            "evaluation": {"state": evaluation_stage if course == banker
                                           else "waiting_for_evidence"}})

    def recommendation(route):
        url = urlsplit(route.request.url)
        course = UUID(url.path.split("/")[3])
        version = parse_qs(url.query)["course_version"][0]
        expected = banker_review if course == banker else stack_review
        assert version == expected["course_version"]
        if course == banker and mode == "waiting":
            held.append((route, version))
        elif course == banker and mode == "failure":
            route.fulfill(status=503, json={"code": "UNAVAILABLE"})
        else:
            route.fulfill(json=response_for(course, version))

    pattern = "**/analysis/recommendations?*"
    status_pattern = "**/learning-profile"
    page.route(pattern, recommendation)
    page.route(status_pattern, evaluation_status)
    page.on("request", observe)
    try:
        page.goto(f"{BASE}/courses/{banker}/analysis")
        section = page.get_by_role("region", name="复习建议")
        expect(section.get_by_text("正在读取本课建议。")).to_be_visible()
        expect(page.locator(".distribution")).to_be_visible()
        assert len(held) == 1
        route, version = held.pop()
        mode = "ready"
        route.fulfill(json=response_for(banker, version))
        expect(section.get_by_text(summaries[banker])).to_be_visible()
        expect(section.get_by_text("AI 评价正在生成。")).to_be_visible()
        assert section.evaluate("(el) => el.previousElementSibling.classList.contains('distribution')"
                                " && el.nextElementSibling.classList.contains('knowledge')")
        expect(section.locator("ul button")).to_have_count(1)
        assert not any(text in section.inner_text() for text in ("阅读讲义", "回看课堂", "反复"))
        original = section.get_by_role("button", name="查看原题 · 基础测验第 02 题")
        original.press("Enter")
        drawer = page.locator("dialog.analysis-drawer")
        expect(drawer.get_by_role("heading", name="原题反馈")).to_be_visible()
        expect(drawer.get_by_role("heading", name="第 02 题 · " + answer["prompt"])).to_be_visible()
        expect(drawer.get_by_text(wrong["explanation"], exact=True)).to_be_visible()
        assert "record_attempt=" in page.url and answer["question_id"] in page.url
        page.go_back()
        expect(drawer).to_have_count(0)
        expect(original).to_be_focused()
        page.set_viewport_size({"width": 390, "height": 850})
        expect(section).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

        mode = "failure"
        evaluation_stage = "failed"
        page.reload()
        expect(section.get_by_text("本课建议暂不可用。", exact=False)).to_be_visible()
        expect(page.locator(".knowledge")).to_be_visible()
        expect(page.get_by_text("测验记录", exact=True)).to_be_visible()
        mode = "ready"
        button(section, "重新读取建议").click()
        expect(original).to_be_visible()
        expect(section.get_by_text("AI 评价暂不可用。")).to_be_visible()
        page.goto(f"{BASE}/courses/{stack}/analysis")
        expect(section.get_by_text(summaries[stack])).to_be_visible()
        expect(section.locator("ul button")).to_have_count(0)
        expect(section).not_to_contain_text(summaries[banker])
        assert not writes, writes
    finally:
        page.remove_listener("request", observe)
        page.unroute(pattern, recommendation)
        page.unroute(status_pattern, evaluation_status)
    print("PASS advice order, exact original, keyboard Back, evaluation status, fallback and zero writes.", flush=True)


def inspect_extensions(page, stack, banker, reviews):
    source_path = f"/courses/{banker}/analysis"
    source_version = reviews[1]["course_version"]
    stack_version = reviews[0]["course_version"]
    scope = f"/api/courses/{banker}/analysis"
    topic = "银行家算法的程序实现"
    key = "banker-implementation"
    goal = "用 C 实现银行家算法，验证试分配失败后的回滚"
    choice = "open_existing"
    checks = []
    posts = []
    new_course = str(uuid4())
    job = {"job_id": str(uuid4()), "course_id": new_course, "goal": goal,
           "status": "queued", "stage": None, "error_code": None}
    private = {"kind": "private", "course_id": str(stack), "course_version": stack_version}

    def recommendations(route):
        route.fulfill(json={
            "course_id": str(banker), "course_version": source_version, "advice": None,
            "extensions": [{"extension_key": key, "title": topic}],
        })

    def extensions(route):
        checks.append(choice)
        assert parse_qs(urlsplit(route.request.url).query)["course_version"] == [source_version]
        if choice == "failure":
            route.fulfill(status=503, json={"code": "UNAVAILABLE"})
            return
        body = {"extension_key": key, "title": topic, "kind": choice,
                "relation": "把试分配转换为代码。", "outcome": "实现并测试一次不安全请求的回滚。"}
        if choice in ("open_existing", "resume_existing"):
            body["target"] = private
        if choice == "resume_existing":
            body["position"] = {"kind": "classroom", "scene": "scene-2"}
        if choice == "propose_generation":
            body["goal"] = goal
        route.fulfill(json=body)

    def submit(route):
        if route.request.method != "POST":
            route.continue_()
            return
        posts.append((route.request.post_data_json, route.request.headers["idempotency-key"]))
        # Simulate an unconfirmed transport outcome. Both retries must keep the original command key.
        if len(posts) == 1:
            route.fulfill(status=503, json={"code": "UNAVAILABLE"})
        else:
            route.fulfill(status=202, json=job)

    rules = [
        (f"**{scope}/recommendations?*", recommendations),
        (f"**{scope}/extensions/{key}?*", extensions),
        ("**/api/om-course-jobs", submit),
        (f"**/api/om-course-jobs/{new_course}/classroom",
         lambda route: route.fulfill(json={"job": job, "classroom": None})),
    ]
    for pattern, handler in rules:
        page.route(pattern, handler)
    try:
        page.set_viewport_size({"width": 1280, "height": 650})
        page.goto(BASE + source_path)
        launcher = page.get_by_role("button", name=f"了解课程 · {topic}")
        launcher.evaluate("(element) => element.scrollIntoView({block: 'center'})")
        scroll = page.evaluate("scrollY")
        assert scroll > 0
        dialog = page.get_by_role("dialog", name=topic)
        launcher.press("Enter")
        expect(dialog.get_by_text("把试分配转换为代码。")).to_be_visible()
        expect(dialog.get_by_text("实现并测试一次不安全请求的回滚。")).to_be_visible()
        expect(button(dialog, "进入课堂")).to_be_visible()
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)
        expect(launcher).to_be_focused()
        assert page.evaluate("scrollY") == scroll
        assert checks == ["open_existing"] and not posts

        launcher.click()
        button(dialog, "关闭").click()
        expect(launcher).to_be_focused()
        launcher.click()
        button(dialog, "进入课堂").click()
        expect(page.locator("iframe.course-classroom-player")).to_be_visible()
        assert f"/courses/{stack}/classroom" in page.url and "scene=scene-1" in page.url
        expect(page.get_by_test_id("counter")).to_contain_text("1 /")
        page.go_back()
        expect(launcher).to_be_focused()

        choice = "resume_existing"
        launcher.press("Enter")
        expect(dialog.get_by_text("可恢复上次观看位置", exact=False)).to_be_visible()
        button(dialog, "继续学习").click()
        expect(page.locator("iframe.course-classroom-player")).to_be_visible()
        assert f"/courses/{stack}/classroom" in page.url and "scene=scene-2" in page.url
        expect(page.get_by_test_id("counter")).to_contain_text("2 /")
        page.go_back()
        expect(launcher).to_be_focused()

        launcher.press("Enter")
        expect(button(dialog, "继续学习")).to_be_visible()
        choice = "propose_generation"
        button(dialog, "继续学习").click()
        expect(dialog.get_by_text("课程选项已更新，请重新选择。")).to_be_visible()
        expect(page).to_have_url(BASE + source_path)
        expect(button(dialog, "生成课程")).to_be_visible()
        assert not posts
        button(dialog, "生成课程").click()
        proposal = page.get_by_role("region", name="拓展学习目标")
        expect(proposal).to_be_visible()
        expect(page.get_by_label("这次学习的目标")).to_have_value(goal)
        assert not posts
        button(proposal, "取消并返回课程分析").press("Enter")
        expect(launcher).to_be_focused()
        assert page.evaluate("scrollY") == scroll

        launcher.press("Enter")
        button(dialog, "生成课程").click()
        expect(proposal).to_be_visible()
        page.reload()
        expect(page.get_by_text("拓展目标已失效，请返回课程分析重新选择。")).to_be_visible()
        expect(page.get_by_label("这次学习的目标")).to_have_count(0)
        assert not posts
        page.go_back()
        expect(launcher).to_be_visible()

        page.set_viewport_size({"width": 390, "height": 740})
        choice = "failure"
        launcher.press("Enter")
        expect(dialog.get_by_text("暂时无法核对课程，请重新读取。")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        expect(button(dialog, "生成课程")).to_have_count(0)
        choice = "propose_generation"
        button(dialog, "重新读取").click()
        button(dialog, "生成课程").click()
        expect(proposal).to_be_visible()
        submit_button = button(page.locator(".goal-composer"), "进入课堂")
        expect(submit_button).to_be_enabled()

        choice = "open_existing"
        submit_button.click()
        expect(dialog.get_by_text("已有课程 · 从头开始")).to_be_visible()
        assert not posts
        button(dialog, "取消").click()
        choice = "failure"
        submit_button.click()
        expect(page.get_by_role("alert").filter(has_text="无法核对拓展课程")).to_be_visible()
        assert not posts
        choice = "propose_generation"
        before = len(checks)
        submit_button.evaluate("(button) => { button.click(); button.click(); }")
        expect(page.get_by_role("alert").filter(has_text="暂时无法确认提交")).to_be_visible()
        assert len(checks) == before + 1
        assert len(posts) == 1 and posts[0][0] == {"goal": goal}
        submit_button.click()
        expect(page).to_have_url(f"{BASE}/courses/{new_course}/classroom")
        expect(page.get_by_role("heading", name=goal)).to_be_visible()
        assert len(posts) == 2 and posts[0] == posts[1]
    finally:
        for pattern, handler in rules:
            page.unroute(pattern, handler)
    print("PASS extensions first scene, resume, withdrawal, explicit submit, idempotency and return.", flush=True)


async def evaluation_ledger(sessions):
    from app.services.course_step_store import query

    async with sessions() as db:
        rows = await query(db, """
            SELECT j.course_id,j.trigger_seq,j.state,d.stage,s.calls,s.tokens
            FROM profile_evaluation_jobs j JOIN profile_evaluation_dispatches d ON d.job_id=j.id
            JOIN om_run_settlements s USING(attempt_id)
            ORDER BY j.course_id,j.trigger_seq,d.stage
        """)
        return [tuple(row) for row in rows]


def inspect_profile(page, courses):
    stack, banker = (item[0] for item in courses)
    before = background_dbwork(evaluation_ledger)
    assert len(before) == 4 and all(
        row[1:3] == (1, "completed") and row[-2:] == (1, 14) for row in before
    ), before
    assert {row[0] for row in before} == {stack, banker}
    page.set_viewport_size({"width": 1280, "height": 850})
    page.goto(BASE + "/learning-analysis/overview")
    tabs = page.get_by_role("navigation", name="学习分析页面")
    profile_tab = button(tabs, "学习画像")
    overview_tab = button(tabs, "学习概览")
    period = page.get_by_role("region", name="学习概览").get_by_label("时间范围")
    period.select_option("30")
    profile_tab.press("Enter")
    panel = page.get_by_role("region", name="学习画像")
    picker = panel.get_by_role("combobox", name="课程")
    expect(picker).to_be_visible()
    for course, review, _ in courses:
        picker.select_option(str(course))
        evaluation = panel.get_by_role("region", name="AI 学习评价")
        expect(evaluation.get_by_text("本次评价", exact=False)).to_be_visible()
        original = evaluation.get_by_role("button").first
        original.press("Enter")
        dialog = page.get_by_role("dialog")
        expect(dialog.get_by_role("heading", name="原题反馈")).to_be_visible()
        wrong = next(item for item in review["items"] if item["result"] == "incorrect")
        expect(dialog.get_by_text(wrong["explanation"], exact=True)).to_be_visible()
        page.keyboard.press("Escape")
        expect(original).to_be_focused()
        expect(panel.locator("svg circle")).to_have_count(1)
        expect(panel.get_by_text("0 / 1 答对")).to_be_visible()
        profile = read(page, f"/api/courses/{course}/learning-profile")
        assert profile["evaluation"]["state"] == "ready"
        assert profile["behaviors"]["redo"]["count"] == 1
        assert profile["evaluation"]["result"]["summary"][0]["refs"][0]["attempt_id"] == (
            review["submission_id"] + ":" + wrong["question"]["question_id"]
        )
    overview_tab.press("Enter")
    expect(period).to_have_value("30")
    profile_tab.press("Enter")
    expect(picker).to_have_value(str(banker))
    page.set_viewport_size({"width": 390, "height": 840})
    expect(panel.locator("svg circle")).to_have_count(1)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    evaluation.get_by_role("link", name="查看错题", exact=False).press("Enter")
    filters = page.get_by_role("group", name="筛选错题")
    expect(filters.get_by_role("combobox").first).to_have_value(str(banker))
    expect(page.locator(".mistake-course-title")).to_have_text(["银行家算法"])
    page.go_back()
    expect(picker).to_have_value(str(banker))
    page.reload()
    expect(panel.locator("svg circle")).to_have_count(1)
    assert background_dbwork(evaluation_ledger) == before
    page.set_viewport_size({"width": 1280, "height": 850})
    failed = f"**/courses/{stack}/learning-profile"
    page.route(failed, lambda route: route.fulfill(status=503, json={}))
    picker.select_option(str(stack))
    expect(panel.get_by_text("学习画像读取失败")).to_be_visible()
    expect(evaluation).to_have_count(0)
    page.unroute(failed)
    picker.select_option(str(banker))
    expect(evaluation.get_by_text("本次评价", exact=False)).to_be_visible()
    page.goto(f"{BASE}/courses/{banker}/analysis")
    launcher = button(page, "了解课程 · 栈与状态回退")
    launcher.press("Enter")
    dialog = page.get_by_role("dialog", name="栈与状态回退")
    expect(button(dialog, "进入课堂")).to_be_visible()
    page.keyboard.press("Escape")
    expect(launcher).to_be_focused()
    page.goto(f"{BASE}/courses/{stack}/analysis")
    launcher = button(page, "了解课程 · 数组栈与链式栈")
    launcher.press("Enter")
    dialog = page.get_by_role("dialog", name="数组栈与链式栈")
    button(dialog, "生成课程").click()
    expect(page.get_by_label("这次学习的目标")).to_have_value("比较数组栈与链式栈的实现")
    button(page, "取消并返回课程分析").press("Enter")
    expect(launcher).to_be_focused()
    assert background_dbwork(evaluation_ledger) == before
    print("PASS profile 503 clears previous evaluation and switching courses restores it.", flush=True)
    print("PASS mounted profile, two reviewed evaluations, exact links, course filter, "
          "tab state, narrow viewport and extension confirmation. Four billed steps.", flush=True)


def inspect_first_evaluation(page, course, review):
    import time

    path = f"/api/courses/{course}"
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        evaluation = read(page, path + "/learning-profile")["evaluation"]
        if evaluation["state"] == "ready":
            break
        assert evaluation["state"] in ("not_generated", "generating"), evaluation
        time.sleep(0.2)
    assert evaluation["state"] == "ready", evaluation
    advice = read(page, path + "/analysis/recommendations?course_version=" + review["course_version"])
    assert advice["advice"]["basis"] == "reviewed_evaluation", advice
    assert advice["advice"]["evaluation_id"] == evaluation["result"]["id"]
    print("PASS first submission shared evaluation and advice.", flush=True)


def inspect_updates(page, owner, stack):
    import time

    from app.services.course_step_store import one
    from app.services.course_topics import read_topic_work
    from test_learning_evaluation import practice

    async def add(sessions, count):
        async with sessions.begin() as db:
            work = await read_topic_work(db, owner, stack)
            scope = (owner, stack, work.source.version, None, work.manifest.topics[0])
            for _ in range(count):
                await practice(db, scope)

    async def pending(sessions):
        async with sessions() as db:
            row = await one(db, '''
                SELECT count(*) AS n FROM profile_evaluation_events
                WHERE course_id=:course AND processed_at IS NULL
            ''', course=stack)
            return row["n"]

    path = f"/api/courses/{stack}/learning-profile"
    before = background_dbwork(evaluation_ledger)
    initial = read(page, path)["evaluation"]["result"]["id"]
    for count in (4, 1):
        background_dbwork(lambda sessions: add(sessions, count))
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if not background_dbwork(pending):
                result = read(page, path)["evaluation"]
                if result["state"] == "ready":
                    break
            time.sleep(0.2)
        else:
            raise AssertionError("Evaluation did not settle")
        ledger = background_dbwork(evaluation_ledger)
        if count == 4:
            assert ledger == before and result["is_stale"] and result["result"]["id"] == initial
        else:
            assert not result["is_stale"] and result["result"]["id"] != initial
            assert len(ledger) == 6 and [r for r in ledger if r[1] == 1] == before
            assert all(r[:3] == (stack, 2, "completed") and r[-2:] == (1, 14)
                       for r in ledger if r[1] == 2)
    print("PASS four added attempts preserve the old evaluation; fifth adds two settlements.", flush=True)


def inspect_profile_withdrawal(page, stack, banker):
    page.goto(BASE + "/learning-analysis/profile")
    panel = page.get_by_role("region", name="学习画像")
    picker = panel.get_by_role("combobox", name="课程")
    evaluation = panel.get_by_role("region", name="AI 学习评价")
    quiz = button(panel, "查看本次测验原题")
    original = evaluation.get_by_role("button").first
    ledger = background_dbwork(evaluation_ledger)
    writes = []

    def track(request):
        if "/api/" in request.url and request.method != "GET":
            writes.append((request.method, request.url))

    page.on("request", track)
    try:
        tabs = page.get_by_role("navigation", name="学习分析页面")
        for launcher, suffix in ((original, "/attempts/"), (quiz, "/quizzes")):
            # Re-enter after the fixture restores access between the two probes.
            button(tabs, "学习概览").click()
            button(tabs, "学习画像").click()
            picker.select_option(str(banker))
            expect(launcher).to_be_visible()
            # Pause only the recheck so the blank state is observable after the real 404.
            held = []
            overview_url = f"**{OVERVIEW}?range=7&*"

            def hold(route):
                held.append(route)

            with revoke(banker):
                page.route(overview_url, hold)
                try:
                    with page.expect_response(
                        lambda r: f"/courses/{banker}/analysis{suffix}" in r.url and r.status == 404
                    ), page.expect_request(overview_url):
                        launcher.press("Enter")
                    expect(panel.get_by_text("正在读取学习画像。")).to_be_visible()
                    expect(panel.locator(".profile-metrics")).to_have_count(0)
                    expect(panel.locator("svg")).to_have_count(0)
                    expect(evaluation).to_have_count(0)
                    expect(quiz).to_have_count(0)
                    expect(panel.locator("select")).to_have_count(0)
                    expect(page.locator("dialog.analysis-drawer")).to_have_count(0)
                    assert len(held) == 1
                    held.pop().continue_()
                finally:
                    page.unroute(overview_url, hold)
                expect(picker).to_have_value(str(stack))
                expect(picker.locator(f'option[value="{banker}"]')).to_have_count(0)
                expect(panel.locator("svg circle")).to_have_count(1)
                expect(evaluation.get_by_text("本次评价", exact=False)).to_be_visible()
                launcher.press("Enter")
                if suffix == "/quizzes":
                    expect(page.locator("dialog.analysis-drawer .attempts")).to_be_visible()
                else:
                    expect(page.get_by_role("heading", name="原题反馈")).to_be_visible()
                page.keyboard.press("Escape")
                expect(launcher).to_be_focused()
                assert page.url == BASE + "/learning-analysis/profile"
                print(f"PASS {suffix} 404 clears the revoked profile before recheck; stack opens normally.",
                      flush=True)
        assert not writes, writes
        assert background_dbwork(evaluation_ledger) == ledger
    finally:
        page.remove_listener("request", track)


def inspect_touch_library(page, course):
    context = page.context.browser.new_context(
        storage_state=page.context.storage_state(), viewport={"width": 390, "height": 820}, has_touch=True,
    )
    touch = context.new_page()
    try:
        touch.goto(BASE)
        expect(touch.locator(".course-card")).to_have_count(20)
        expect(touch.locator("svg.workspace-brand-mark")).to_be_visible()
        capture(touch, "touch")
        touch.get_by_label("课程范围与排序").tap()
        button(touch, "按名称").tap()
        expect(touch.get_by_label("课程范围与排序")).to_contain_text("按名称")
        touch.get_by_label("筛选状态").select_option("failed")
        button(touch, "搜索").tap()
        touch.get_by_label("搜索课程", exact=True).fill("同名未完成")
        expect(touch.locator(".course-card")).to_have_count(2)
        capture(touch, "touch-search")
        button(touch, "取消").tap()
        touch.get_by_label("筛选状态").select_option("all")
        expect(touch.locator(".course-card")).to_have_count(20)
        touch.evaluate("window.scrollTo(0,document.body.scrollHeight)")
        expect(touch.locator(".learning-home--docked")).to_be_visible()
        expect(touch.locator(".course-card")).to_have_count(25)
        touch.evaluate("window.scrollTo(0,0)")
        expect(touch.locator(".learning-home--docked")).to_have_count(0)

        def sidebar():
            button(touch, "展开侧栏").tap()
            expect(touch.get_by_role("navigation", name="主导航")).to_be_visible()
            button(touch, "收起侧栏").tap()
            expect(button(touch, "展开侧栏")).to_be_visible()
            assert touch.evaluate("document.documentElement.scrollWidth <= innerWidth")

        sidebar()
        touch.locator(f'[data-course-id="{course}"]').tap()
        expect(touch.locator("iframe.course-classroom-player")).to_be_visible()
        sidebar()
        button(touch, "展开侧栏").tap()
        button(touch.get_by_role("navigation", name="主导航"), "学习分析").tap()
        expect(touch.locator(".metrics")).to_be_visible()
        sidebar()
        print("PASS touch home dock, classroom and overview sidebar.", flush=True)
    finally:
        context.close()


def inspect_library(page, owner, courses):
    from test_course_library import seed_job

    stack, review, _ = courses[0]
    cid = str(stack)
    api = f"/api/courses/{cid}"
    library = "/api/course-library"
    detail = f"{library}/courses/{cid}"

    async def job_progress(sessions):
        from app.services.course_step_store import one
        async with sessions() as db:
            return await one(db, """
                SELECT id,course_id,state,progress,published_course_id FROM om_course_jobs
                WHERE course_id=:course AND user_id=:owner
            """, course=stack, owner=owner)

    def records():
        card = read(page, detail)
        return {
            "id": card["course_id"], "version": card["course_version"],
            "job": background_dbwork(job_progress),
            "progress": card["classroom"], "position": card["position"],
            "original": read(page, api + "/basic-quiz/submissions/" + review["submission_id"]),
            "mistakes": read(page, "/api/mistakes"),
            "mastery": read(page, api + "/mastery"),
            "profile": read(page, api + "/learning-profile"),
        }

    async def seed(sessions):
        async with sessions.begin() as db:
            return [str((await seed_job(db, owner, "同名未完成" if n < 2 else f"分页课 {n}", state="failed")).course_id)
                    for n in range(23)]

    jobs = background_dbwork(seed)
    inspect_touch_library(page, stack)
    page.goto(BASE)
    expect(page.locator(".course-card")).to_have_count(20)
    goal = page.get_by_label("这次学习的目标")
    goal.fill("保留输入与选区")
    goal.evaluate("e => e.setSelectionRange(1, 4)")
    page.evaluate("window.scrollTo(0,document.body.scrollHeight)")
    expect(page.locator(".learning-home--docked")).to_be_visible()
    expect(page.locator(".course-card")).to_have_count(25)
    assert goal.evaluate("e => [e.selectionStart, e.selectionEnd]") == [1, 4]
    assert set(page.locator(".course-card").evaluate_all("els => els.map(e => e.dataset.courseId)")) == {
        *jobs, *(str(entry[0]) for entry in courses),
    }
    page.evaluate("window.scrollTo(0,0)")
    expect(page.locator(".learning-home--docked")).to_have_count(0)
    expect(goal).to_have_value("保留输入与选区")
    mark = page.locator("svg.workspace-brand-mark")
    expect(mark).to_be_visible()
    capture(page, "desktop")
    button(page, "展开侧栏").press("Enter")
    button(page, "收起侧栏").press("Enter")
    order = page.get_by_label("课程范围与排序")
    order.press("Enter")
    button(page, "按名称").press("Escape")
    expect(order).to_be_focused()
    expect(page.locator(".searchbox")).to_have_count(0)
    button(page, "搜索").press("Enter")
    search = page.get_by_label("搜索课程", exact=True)
    search.fill("同名未完成")
    expect(page.locator(".course-card")).to_have_count(2)
    assert set(page.locator(".course-card").evaluate_all("els => els.map(e => e.dataset.courseId)")) == set(jobs[:2])
    search.fill("栈")
    expect(page.locator(".course-card")).to_have_count(1)
    card = page.locator(f'[data-key="{cid}"]')
    card.locator(".course-card").click()
    expect(page.locator("iframe.course-classroom-player")).to_be_visible()
    assert cid in page.url
    page.go_back()
    expect(card.locator(".course-card")).to_be_focused()
    expect(search).to_have_value("栈")
    search.fill("")
    expect(page.locator(".course-card")).to_have_count(20)
    before = records()
    assert before["job"]["published_course_id"] == stack
    assert before["original"] == review and before["id"] == cid
    assert any(group["course_id"] == cid and group["entries"] for group in before["mistakes"]["groups"])
    assert before["profile"]["course_id"] == cid
    dialog = page.get_by_role("dialog")
    button(page, "新建文件夹").click()
    dialog.get_by_label("文件夹名称").fill("数据结构")
    button(dialog, "编程").click()
    button(dialog, "创建").click()
    folder = page.locator(".folder-card")
    expect(folder).to_contain_text("0 门课程")
    card.locator(".toggle").click()
    button(card, "重命名").click()
    dialog.get_by_label("课程名称").fill("我的栈课")
    button(dialog, "保存").click()
    expect(card.locator("strong")).to_have_text("我的栈课")
    card.locator(".course-card").drag_to(folder)
    expect(folder).to_contain_text("1 门课程")
    folder.click()
    expect(page.locator(".course-card")).to_have_count(1)
    expect(card.locator("strong")).to_have_text("我的栈课")
    button(page, "返回全部课程").click()
    page.locator(".organize").first.locator(".toggle").click()
    button(page, "删除文件夹").click()
    button(dialog, "删除文件夹").click()
    expect(page.locator(".feedback")).to_contain_text("课程已保留")
    page.reload()
    expect(card.locator("strong")).to_have_text("我的栈课")
    expect(folder).to_have_count(0)
    assert read(page, detail)["folder_id"] is None
    after = records()
    assert before == after, [key for key in before if before[key] != after[key]]
    card.locator(".course-card").press("Enter")
    heading = page.locator(".progressive-header h1")
    expect(heading).to_have_text("我的栈课")
    expect(page.locator("iframe.course-classroom-player")).to_be_visible()
    capture(page, "reopened")
    page.goto(BASE + f"/courses/{cid}/classroom")
    expect(heading).to_have_text("我的栈课")
    page.reload()
    expect(heading).to_have_text("我的栈课")
    capture(page, "refresh")
    assert rename(page, cid, None) == "栈"
    page.reload()
    expect(heading).to_have_text("栈")
    capture(page, "restored")
    assert records() == before
    page.goto(BASE)
    expect(card.locator("strong")).to_have_text("栈")
    print("PASS 25 IDs, same-name search, dock, exact Back, folder CRUD, unchanged", list(before), flush=True)


def exercise(browser):
    page = browser.new_page(viewport={"width": 1280, "height": 850})
    page.set_default_timeout(15000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(BASE)
    button(page, "学习分析").click()
    expect(page.get_by_role("dialog")).to_contain_text("登录")
    page.keyboard.press("Escape")
    open_account(page, "注册", "AnalyticsLearner", "isolated analytics password")
    owner = UUID(page.request.get(BASE + "/api/auth/me").json()["id"])
    assert not any(read(page, OVERVIEW)["totals"].values())
    assert read(page, HISTORY)["days"] == []
    courses = [course_flow(page, owner, banker=banker) for banker in (False, True)]
    stack, banker = (entry[0] for entry in courses)
    if "--profile" in sys.argv:
        inspect_profile(page, courses)
    inspect_review_advice(page, courses)
    page.set_viewport_size({"width": 1280, "height": 850})
    classroom = activity(page, stack, "classroom")
    handout = activity(page, banker, "reading")
    assert classroom["locator"]["scene"] == "scene-1"
    assert handout["locator"]["anchor"] == "summary"
    with page.expect_response(lambda r: r.url.endswith(f"/api/courses/{banker}/analysis")):
        page.get_by_role("navigation", name="课程导航").get_by_role("button", name="学习分析").click()
    inspect_course(page, banker, courses[1][1])
    inspect_extensions(page, stack, banker, [entry[1] for entry in courses])
    page.set_viewport_size({"width": 1280, "height": 850})

    page.goto(BASE + "/learning-analysis")
    expect(page).to_have_url(BASE + "/learning-analysis/overview")
    overview = read(page, OVERVIEW)
    history = read(page, HISTORY)
    rows = [item for group in history["days"] for item in group["items"]]
    assert overview["totals"]["active_courses"] == 2
    assert overview["totals"]["completed_exercises"] == 10
    assert overview["totals"]["reviewed_mistakes"] == 4
    assert sum(row["completed_exercises"] for row in rows) == 10
    assert sum(row["reviewed_mistakes"] for row in rows) == 4
    assert all(row["completed_exercises"] == 5 for row in overview["courses"])
    expect(page.locator(".metrics")).to_contain_text("10 道")
    course_action = button(page, "查看课程分析 · 栈")
    course_action.evaluate("(element) => element.scrollIntoView({block: 'center'})")
    scroll_before = page.evaluate("window.scrollY")
    assert scroll_before > 0
    course_action.press("Enter")
    inspect_course(page, stack, courses[0][1])
    page.go_back()
    expect(course_action).to_be_focused()
    assert abs(page.evaluate("window.scrollY") - scroll_before) <= 1
    print("PASS overview Back restored the keyboard launcher without changing scroll.", flush=True)

    page.get_by_role("navigation", name="学习分析页面").get_by_role("button", name="学习记录").click()
    panel = page.get_by_role("region", name="学习记录")
    expect(panel).to_be_visible()
    panel.get_by_label("课程", exact=True).select_option(str(stack))
    panel.get_by_label("活动类型").select_option("classroom")
    panel.get_by_role("button", name="继续学习", exact=False).press("Enter")
    expect(page.locator("iframe.course-classroom-player")).to_be_visible()
    assert "scene=scene-1" in page.url
    page.go_back()
    panel.get_by_label("课程", exact=True).select_option(str(banker))
    panel.get_by_label("活动类型").select_option("handout")
    link = panel.get_by_role("button", name="继续阅读", exact=False)
    link.press("Enter")
    expect(page.locator('[data-anchor="summary"]')).to_be_focused()
    page.reload()
    expect(page.locator('[data-anchor="summary"]')).to_be_focused()
    page.go_back()
    panel = page.get_by_role("region", name="学习记录")
    # A full refresh starts a fresh workspace. Set the filters, then verify in-app back.
    panel.get_by_label("课程", exact=True).select_option(str(banker))
    panel.get_by_label("活动类型").select_option("review")
    target = panel.get_by_role("button", name="查看记录", exact=False).first
    target.press("Enter")
    expect(page.get_by_role("heading", name="原题反馈")).to_be_visible()
    assert "record_source=" in page.url and "record_attempt=" in page.url
    page.go_back()
    expect(target).to_be_focused()
    expect(panel.get_by_label("课程", exact=True)).to_have_value(str(banker))
    expect(panel.get_by_label("活动类型")).to_have_value("review")
    panel.get_by_label("活动类型").select_option("quiz")
    panel.get_by_role("button", name="查看解析", exact=False).press("Enter")
    expect(page.get_by_role("heading", name="基础知识测验 · 原卷")).to_be_visible()
    assert "question=" in page.url
    assert courses[1][1]["submission_id"] in page.url
    page.go_back()
    old_entry = panel.get_by_role("link", name="查看原有记录")
    old_entry.press("Enter")
    expect(page.get_by_role("heading", name="查看原有记录")).to_be_visible()
    page.go_back()
    expect(old_entry).to_be_focused()
    expect(panel.get_by_label("活动类型")).to_have_value("quiz")

    page.set_viewport_size({"width": 390, "height": 840})
    page.goto(BASE + "/learning-analysis/overview")
    expect(page.locator(".metrics")).to_be_visible()
    day = page.locator(".trend-day[tabindex='0']")
    day.focus()
    expect(page.get_by_role("tooltip")).to_contain_text("银行家算法")
    page.keyboard.press("Escape")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    print("PASS private two-course counts, replay links, browser back, keyboard and narrow viewport.", flush=True)
    page.set_viewport_size({"width": 1280, "height": 850})
    inspect_shared_course(page)
    if "--library" in sys.argv:
        inspect_library(page, owner, courses)
    inspect_history_withdrawal(page, stack, banker)
    if "--profile" in sys.argv:
        inspect_updates(page, owner, stack)
        inspect_profile_withdrawal(page, stack, banker)
    page.goto(BASE + "/learning-analysis/history")
    expect(page.get_by_role("region", name="学习记录")).to_be_visible()
    page.get_by_label("账号菜单：AnalyticsLearner").click()
    button(page, "退出登录").click()
    expect(page.get_by_role("region", name="学习记录")).to_have_count(0)
    open_account(page, "注册", "AnalyticsSecond", "isolated analytics password")
    page.goto(BASE + "/learning-analysis/overview")
    expect(page.get_by_text("暂无可查看的课程学习记录。")).to_be_visible()
    assert read(page, HISTORY)["days"] == []
    assert page.request.get(BASE + f"/api/courses/{stack}/analysis").status == 404
    assert page.request.get(BASE + f"/api/courses/{stack}/learning-profile").status == 404
    assert not errors, errors
    print("PASS learner withdrawal, same-browser account switch and empty analytics.", flush=True)


if __name__ == "__main__":
    sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "backend/tests")]
    if "--profile" in sys.argv:
        BASE = "http://127.0.0.1:5297"
        run(exercise, analytics=True)
    else:
        run(exercise)
