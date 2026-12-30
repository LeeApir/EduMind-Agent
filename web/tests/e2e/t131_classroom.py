"""Exercise the real stack and binary-search Vue pages using the fixed local development launcher."""

from contextlib import ExitStack, contextmanager
from pathlib import Path
import re
import json
import socket
import subprocess
import sys
import time
from urllib.request import urlopen
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from playwright.sync_api import expect

ENTRY = "http://127.0.0.1:5217/"
SENTENCE = "下标 2–4 都可以排除。right 移到 mid 的前一格，也就是 1。本轮用于比较的 mid 仍是 2。"


@contextmanager
def catalog_servers(root, env):
    """Run a disposable catalog-only API and Vite pair against the same local trial DB."""
    ports = (8297, 5297)
    for port in ports:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", port))
    settings = {**env, "EDUMIND_PRODUCT_MODE": "catalog_only",
                "EDUMIND_API_PROXY_TARGET": "http://127.0.0.1:8297"}
    commands = [
        ([sys.executable, "-c", "from scripts.live_demo_courses import serve_saved_courses; serve_saved_courses(8297)"], root),
        ([str(root / "web/node_modules/.bin/vite"), "--host", "127.0.0.1", "--port", "5297", "--strictPort"], root / "web"),
    ]
    with ExitStack() as stack:
        for command, cwd in commands:
            proc = stack.enter_context(subprocess.Popen(command, cwd=cwd, env=settings,
                                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
            stack.callback(proc.terminate)
        for _ in range(100):
            try:
                with urlopen("http://127.0.0.1:5297/api/runtime", timeout=1) as response:
                    if json.load(response)["mode"] == "catalog_only":
                        break
            except OSError:
                pass
            time.sleep(.1)
        else:
            raise RuntimeError("Temporary catalog-only endpoint did not become ready")
        yield


def verify_home_layout(page, *, catalog_only):
    heading = page.get_by_role("heading", name="今天想学点什么？")
    expect(heading).to_be_visible()
    expect(page.get_by_text("课程生成暂停，可继续学习已有课程。")).to_be_visible()
    goal = page.get_by_label("这次学习的目标")
    goal.fill("验证只保存学习目标")
    page.get_by_role("button", name="保存学习目标", exact=True).click()
    expect(page.get_by_role("status").filter(has_text="目标已保存在此标签页。")).to_be_visible()
    page.reload()
    expect(goal).to_have_value("验证只保存学习目标")
    expect(page.get_by_role("region", name="继续学习")).to_be_visible()
    expect(page.get_by_role("heading", name="课程", exact=True)).to_be_visible()
    expect(page.locator(".course-cards article")).to_have_count(0)
    page.get_by_role("button", name="打开测试课程目录").click()
    expect(page.get_by_role("heading", name="测试课程目录", exact=True)).to_be_visible()
    cards = page.get_by_role("list", name="测试课程").get_by_role("article")
    expect(cards.nth(0).get_by_role("heading")).to_have_text("栈与后进先出")
    expect(cards.nth(1).get_by_role("heading")).to_have_text("二分查找")
    expect(cards.nth(0).get_by_role("img")).to_be_visible()
    expect(cards.nth(1).get_by_role("img")).to_be_visible()
    expect(cards.filter(has_text="队列").first).to_be_visible()
    expect(cards.filter(has_text="空链表头插").first).to_be_visible()
    total = cards.count()
    assert cards.nth(0).bounding_box()["y"] == cards.nth(1).bounding_box()["y"]

    keyword = page.get_by_role("searchbox", name="测试课程关键词")
    keyword.fill("查找")
    expect(cards.first.get_by_role("heading")).to_have_text("二分查找")
    expect(cards.get_by_role("heading", name="栈与后进先出")).to_have_count(0)
    keyword.fill("")
    expect(cards).to_have_count(total)
    page.get_by_role("button", name="学习首页", exact=True).click()

    navigation = page.get_by_role("navigation", name="主导航")
    expect(navigation.get_by_role("button", name="原学习入口")).to_have_count(0)
    if not catalog_only:
        page.goto(urlsplit(page.url)._replace(path="/legacy", query="", fragment="").geturl())
        expect(page.get_by_role("heading", name="原学习记录", exact=True)).to_be_visible()
        expect(page.locator(".goal-form")).to_have_count(0)
        navigation.get_by_role("button", name="学习首页").click()
        expect(heading).to_be_visible()
    for label, path in (("图谱与路径", "graph"), ("画像与掌握度", "profile")):
        navigation.get_by_role("button", name=label).click()
        expect(page).to_have_url(re.compile(rf"/{path}$"))
        expect(page.get_by_role("heading", name=label, exact=True)).to_be_visible()
        navigation.get_by_role("button", name="学习首页").click()
        expect(heading).to_be_visible()

    page.get_by_role("button", name="查看学习记录").click()
    expect(page).to_have_url(re.compile(r"/history$"))
    expect(page.get_by_role("heading", name="学习记录", exact=True)).to_be_visible()
    page.get_by_role("button", name="EduMind 学习首页").click()
    page.get_by_role("button", name="打开测试课程目录").click()
    expect(page).to_have_url(re.compile(r"/catalog$"))
    expect(page.get_by_role("heading", name="测试课程目录", exact=True)).to_be_visible()
    navigation.get_by_role("button", name="学习首页").click()
    settings = page.get_by_role("navigation", name="设置", exact=True)
    expect(settings.get_by_role("button")).to_have_count(1)
    settings.get_by_role("button", name="模型设置").click()
    expect(page).to_have_url(re.compile(r"/settings/models$"))
    expect(page.get_by_role("heading", name="模型设置", exact=True)).to_be_visible()
    page.get_by_role("button", name="管理档位与数据去向").click()
    expect(page).to_have_url(re.compile(r"/settings/preferences$"))
    page.get_by_role("button", name="← 返回原页面").click()
    expect(heading).to_be_visible()


def expect_sidebar(page, *, expanded):
    sidebar = page.locator("#workspace-navigation")
    toggle = sidebar.locator(".workspace-sidebar-toggle")
    expect(toggle).to_have_attribute("aria-expanded", str(expanded).lower())
    expect(sidebar).to_have_css("width", "216px" if expanded else "64px")
    return toggle


def toggle_sidebar_both_ways(page):
    toggle = expect_sidebar(page, expanded=True)
    toggle.click()
    expect_sidebar(page, expanded=False)
    toggle.click()
    expect_sidebar(page, expanded=True)


def open_private_from_history(page, topic):
    summary = page.evaluate("""async topic => {
        const {item} = await (await fetch('/api/demo-courses/' + topic)).json();
        return (await fetch('/api/free-courses/' + item.course_id)).json();
    }""", topic)
    page.get_by_role("button", name="查看学习记录").click()
    history = page.get_by_role("region", name="课程记录列表")
    history.get_by_role("button", name=summary["original_goal"], exact=True).first.click()
    scene = summary["head"]["scenes"][0]
    page.get_by_role("button", name="读取此版本的" + scene["title"], exact=True).click()
    page.get_by_role("navigation", name="课程导航").get_by_role("button", name="课堂", exact=True).click()


def verify_stack(page, catalog_only):
    def button(name):
        return page.get_by_role("button", name=name, exact=True)

    def expect_sentence(sentence, frame):
        expect(page.locator(".bs-panel [data-frame]")).to_have_attribute("data-frame", frame)
        expect(page.locator(".bs-narration")).to_have_text("启智导师" + sentence)
        expect(button("暂停")).to_have_count(0)

    def resume_sentence(sentence, frame, title):
        button("← 我的学习").click()
        page.reload()
        recent = page.get_by_role("region", name="继续学习", exact=True)
        expect(recent.get_by_role("heading", name="栈", exact=True)).to_be_visible()
        expect(recent).to_contain_text(title)
        recent.get_by_role("button", name="继续学习", exact=True).click()
        expect_sentence(sentence, frame)
        expect(page.locator(".bs-panel .lift, .bs-panel .place")).to_have_count(0)
        page.clock.fast_forward(7500)
        expect_sentence(sentence, frame)

    open_private_from_history(page, "stack")
    expect_sidebar(page, expanded=False)
    plates = page.locator(".bs-panel figure")
    for first, second, third in [
        ("one-plate", "cover-plate", "uncover-plate"),
        ("plate-top", "plate-push", "plate-pop"),
    ]:
        expect(plates).to_have_attribute("data-plates", "1")
        expect(page.locator(".bs-narration")).to_have_attribute("data-cue", first)
        if first == "one-plate":
            button("开始讲解").click()
            page.clock.fast_forward(4200)
            button("暂停").click()
        else:
            button("下一步").click()
        expect(plates).to_have_attribute("data-plates", "2")
        expect(page.locator(".bs-narration")).to_have_attribute("data-cue", second)
        expect(plates.locator("g.place use")).to_be_visible()
        expect(plates.locator("g.place")).to_have_css("animation-name", re.compile("place"))
        button("下一步").click()
        expect(plates).to_have_attribute("data-plates", "1")
        expect(page.locator(".bs-narration")).to_have_attribute("data-cue", third)
        expect(plates.locator("g.lift use")).to_be_visible()
        expect(plates.locator("g.lift")).to_have_css("animation-name", re.compile("lift"))
        button("下一幕").click()

    expect(plates.get_by_role("img")).to_have_accessible_name("从底到顶 [3, 8]，栈顶 8")
    button("下一步").click()
    popped = "执行 pop()，把最上面的 8 取走。下方的 3 留在原位，成为新栈顶。"
    count = "取出的 8 已经交给 value。现在栈里只剩 3，count 从 2 变成了 1。"
    expect(plates.get_by_role("img")).to_have_accessible_name("从底到顶 [3]，栈顶 3，取出 8")
    expect_sentence(popped, "f3")
    resume_sentence(popped, "f3", "从栈顶取出 8")
    button("下一步").click()
    expect_sentence(count, "f3")
    button("查看这一步的代码").click()
    case = page.locator("#case-pop")
    expect(case).to_be_focused()
    expect(case.locator(".current[data-line='16']")).to_contain_text("--s->count;")
    expect(case.locator(".current[data-line='17']")).to_contain_text("*out = s->data[s->count];")
    expect(page.locator(".trace")).to_have_count(0)
    case.get_by_role("button", name="查看逐帧演示").click()
    button("重置").click()
    for index in range(5):
        expect(case.locator(".trace figure")).to_have_attribute("data-frame", f"f{index}")
        if index < 4:
            button("下一帧").click()
    button("返回课堂").click()
    expect_sentence(count, "f3")
    resume_sentence(count, "f3", "从栈顶取出 8")
    button("下一幕").click()
    button("下一步").click()
    resume_sentence("执行 push(5)，5 成为新的栈顶，原来的 3 仍在栈底。", "f4", "把 5 放入栈顶")
    button("下一步").click()
    resume_sentence("从栈底向上读，结果是 [3, 5]。现在可以换一组数练一练。", "f4", "把 5 放入栈顶")
    button("进入随堂练习 →").click()
    exercise = page.get_by_role("region", name="随堂练习", exact=True)
    expect(exercise.get_by_role("textbox")).to_have_count(4)
    if catalog_only:
        expect(exercise.get_by_role("button", name="提交本次作答")).to_be_disabled()
    button("← 我的学习").click()


def verify(p, guest_cookie, *, catalog_only=False):
    errors, writes = [], []
    entry = "http://127.0.0.1:5297/" if catalog_only else ENTRY
    with TemporaryDirectory(prefix="edumind-t131-browser-") as profile:
        def launch():
            ctx = p.chromium.launch_persistent_context(
                Path(profile), headless=True, viewport={"width": 1440, "height": 950},
            )
            page = ctx.pages[0]
            page.on("pageerror", lambda err: errors.append(str(err)))
            page.on("request", lambda req: writes.append((req.method, urlsplit(req.url).path))
                    if "/api/" in req.url and req.method != "GET" else None)
            return ctx, page

        def assert_f2(page, *, wait=False):
            frame = page.locator(".bs-panel [data-frame]")
            expect(frame).to_have_attribute("data-frame", "f2")
            expect(frame.locator("figcaption")).to_contain_text("[0,1]")
            expect(frame.locator(".bs-mid").nth(2)).to_have_text("mid = 2")
            expect(frame.locator(".bs-slot").nth(1)).to_contain_text("right = 1")
            cue = page.locator(".bs-narration")
            expect(cue).to_have_attribute("data-cue", "move-right")
            expect(cue).to_have_text("启智导师" + SENTENCE)
            expect(page.get_by_role("button", name="暂停", exact=True)).to_have_count(0)
            if wait:
                page.clock.fast_forward(6500)
                expect(cue).to_have_text("启智导师" + SENTENCE)
                expect(frame).to_have_attribute("data-frame", "f2")

        def resume(page):
            recent = page.get_by_role("region", name="继续学习", exact=True)
            expect(recent).to_contain_text("第 1 轮 · 排除右段")
            recent.get_by_role("button", name="继续学习", exact=True).click()
            assert_f2(page, wait=True)

        ctx, page = launch()
        try:
            ctx.add_cookies([{**guest_cookie, "url": entry}])
            page.goto(entry)
            page.clock.install()
            verify_home_layout(page, catalog_only=catalog_only)
            verify_stack(page, catalog_only)
            open_private_from_history(page, "binary-search")
            expect(page.locator(".bs-panel [data-frame]")).to_have_attribute("data-frame", "f0")
            page.get_by_role("button", name="下一步", exact=True).click(click_count=1)
            page.get_by_role("button", name="下一步", exact=True).press("Enter")
            assert_f2(page)
            page.get_by_role("button", name="查看这一步的代码").press("Enter")
            expect(page.locator("#case-shrink-right")).to_be_focused()
            line = page.locator(".current[data-line='13']")
            expect(line).to_contain_text("right = mid - 1;")
            expect(page.locator(".trace")).to_have_count(0)
            page.locator("#case-shrink-right").get_by_role("button", name="查看逐帧演示").click()
            for _ in range(3):
                page.get_by_role("button", name="下一帧").click()
            expect(page.locator(".trace [data-frame]")).to_have_attribute("data-frame", "f5")
            expect(page.locator(".trace pre")).to_contain_text("return mid;")
            page.get_by_role("button", name="返回课堂").press("Enter")
            assert_f2(page, wait=True)
            page.get_by_role("button", name="← 我的学习").click()
            page.reload()
            resume(page)
            page.get_by_role("button", name="← 我的学习").click()
            expect(page.get_by_role("region", name="继续学习", exact=True)).to_be_visible()
        finally:
            ctx.close()
        ctx, page = launch()
        try:
            page.goto(entry)
            page.clock.install()
            resume(page)
            page.set_viewport_size({"width": 390, "height": 844})
            expect(page.get_by_role("navigation", name="课堂场景")).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            menu = page.get_by_role("button", name="打开导航")
            menu.click()
            expect(page.get_by_role("navigation", name="主导航")).to_be_visible()
            expect(page.get_by_role("button", name="展开侧栏")).to_have_count(0)
            page.keyboard.press("Escape")
            expect(menu).to_be_focused()
            directory = page.get_by_role("button", name="场景目录", exact=True)
            directory.click()
            expect(page.locator("#binary-rounds")).to_be_hidden()
            directory.click()
            page.get_by_role("button", name="第 3 轮 · 找到目标").click()
            page.get_by_role("button", name="进入随堂练习 →").click()
            exercise = page.get_by_role("region", name="随堂练习", exact=True)
            expect(exercise.get_by_role("textbox")).to_have_count(4)
            if catalog_only:
                expect(exercise).to_contain_text("暂不能提交")
                expect(exercise.get_by_role("button", name="提交本次作答")).to_be_disabled()
            exercise.get_by_role("button", name="读取已有作答").click()
            history = exercise.get_by_role("combobox")
            history.select_option(index=1)
            feedback = exercise.get_by_role("region", name="本次作答反馈")
            expect(feedback).to_be_visible()
            feedback.get_by_role("button", name="回看对应讲解").first.click()
            page.get_by_role("button", name="返回随堂练习").click()
            expect(feedback).to_be_visible()
            page.get_by_role("button", name="← 我的学习").click()
            page.set_viewport_size({"width": 1440, "height": 950})
            open_private_from_history(page, "queue")
            expect(page.locator(".course-workspace .scene-content")).to_be_visible()
            expect_sidebar(page, expanded=False).click()
            toggle_sidebar_both_ways(page)
            expect(page.locator(".course-workspace .scene-content")).to_be_visible()
            assert not writes, writes
            assert not errors, errors
            print("PASS", entry, "original owner; plates 1/2/1 twice; pop L16/17; all five stack frames; distinct f3/f4 cues resume paused; binary f0/f2/L13/trace f5; exact paused cue after return,"
                  " reload and browser relaunch; four questions, owned feedback, legacy course; zero API writes.")
        finally:
            ctx.close()

    verify_public_demos(p, entry)
    verify_course_routes(p, entry, guest_cookie, catalog_only=catalog_only)


def verify_public_demos(p, entry):
    browser = p.chromium.launch(headless=True)
    try:
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(entry)
        expect(page.get_by_role("region", name="课程", exact=True).get_by_role("article")).to_have_count(0)
        page.get_by_role("button", name="测试课程目录", exact=True).click()
        section = page.get_by_role("list", name="测试课程")
        expect(section.get_by_role("article").first).to_be_visible()
        expect_sidebar(page, expanded=True)

        def get(path):
            return page.evaluate("""async path => {
                const response = await fetch('/api/' + path, { cache: 'no-store' });
                return { status: response.status, data: await response.json() };
            }""", path)

        private_list = get("free-courses?limit=20")
        assert private_list["status"] == 200 and private_list["data"]["items"] == [], private_list["status"]
        assert get("demo-courses/unknown")["status"] == 404
        items = get("demo-courses")["data"]["items"]
        assert len(items) > 4
        assert {item["topic"] for item in items} >= {"head", "stack", "queue", "binary-search"}
        assert len({item["course_id"] for item in items}) == len(items)
        # The archived binary draft and its outline were never successfully reviewed.
        assert all(not item["course_id"].startswith(("c563f3f1", "230e8974")) for item in items)
        expect(section.get_by_role("article")).to_have_count(len(items))
        first_topics = ["stack", "binary-search", "queue"]
        ordered_items = [next(item for item in items if item["topic"] == topic) for topic in first_topics]
        for item in ordered_items + [item for item in items if item["topic"] not in first_topics]:
            topic, title = item["topic"], item["title"]
            payload = get("demo-courses/" + topic)["data"]
            if "om_classroom" in payload:
                assert set(payload) == {"item", "om_classroom"}
                assert get("free-courses/" + item["course_id"])["status"] == 404
                card = section.locator(f'article[data-course-key="{topic}"]')
                if item["review"] == "teaching_failed":
                    expect(card).to_contain_text("教学验收未通过")
                card.get_by_role("button", name="进入课堂").click()
                expect(page).to_have_url(f'{entry}courses/{item["course_id"]}/classroom')
                frame = page.frame_locator("iframe.course-classroom-player")
                frame.get_by_test_id("start-playback").click()
                expect(frame.get_by_test_id("caption")).to_be_visible()
                page.reload()
                expect(frame.get_by_test_id("start-playback")).to_be_visible()
                page.get_by_role("button", name="返回测试课程目录").click()
                expect(card).to_be_visible()
                continue
            assert sorted(payload) == ["item", "scenes"]
            assert payload["scenes"]
            for entry_scene in payload["scenes"]:
                assert all(set(q) == {"question"} for q in entry_scene["questions"])
                assert all(block["kind"] in {"text", "code", "visualization"}
                           for block in entry_scene["scene"]["blocks"])
                assert "diagnostics" not in entry_scene["scene"]
            scene = payload["scenes"][0]["scene"]
            private = "free-courses/" + scene["course_id"]
            assert get(private)["status"] == 404
            url = f"{private}/versions/{scene['course_version']}/scenes/{scene['scene_id']}"
            assert get(url)["status"] == 404
            if topic == "stack":
                assert get(private + "/attempts/ff30e28a-e02a-4232-bacf-a6ee1617078d")["status"] == 404
                assert page.evaluate(
                    "async topic => (await fetch('/api/demo-courses/' + topic, {method:'POST'})).status",
                    topic,
                ) == 405

            card = section.locator(f'article[data-course-key="{topic}"]')
            card.get_by_role("button", name="进入课堂").click()
            expect(page.get_by_role("heading", name=title, exact=True, level=1)).to_be_visible()
            sidebar_toggle = expect_sidebar(page, expanded=topic != "stack")
            nav = page.get_by_role("navigation", name="主导航", exact=True)
            expect(nav.get_by_role("button", name="测试课程目录", exact=True)).to_have_attribute("aria-current", "page")
            home = page.get_by_role("button", name="← 我的学习", exact=True)
            if topic in {"stack", "binary-search"}:
                if topic == "stack":
                    home = page.get_by_role("button", name="EduMind 返回首页", exact=True)
                    expect(home).to_be_visible()
                    mark = sidebar_toggle.locator(".workspace-toggle-mark")
                    icon = sidebar_toggle.locator(".workspace-toggle-icon")
                    page.mouse.move(400, 400)
                    expect(mark).to_have_css("opacity", "1")
                    expect(icon).to_have_css("opacity", "0")
                    toggle_position = sidebar_toggle.bounding_box()
                    sidebar_toggle.hover()
                    expect(icon).to_have_css("transition-duration", "0.16s")
                    expect(icon).to_have_css("transition-delay", "0.06s")
                    expect(mark).to_have_css("opacity", "0")
                    expect(icon).to_have_css("opacity", "1")
                    assert sidebar_toggle.bounding_box() == toggle_position
                    page.mouse.move(400, 400)
                    expect(mark).to_have_css("opacity", "1")
                    expect(icon).to_have_css("opacity", "0")
                    page.emulate_media(reduced_motion="reduce")
                    sidebar_toggle.hover()
                    expect(icon).to_have_css("transition-duration", "0s")
                    expect(icon).to_have_css("opacity", "1")
                    page.mouse.move(400, 400)
                    expect(icon).to_have_css("opacity", "0")
                    page.emulate_media(reduced_motion="no-preference")
                    nav_target = nav.get_by_role("button", name="图谱与路径")
                    label = nav_target.locator(".workspace-nav-label")
                    expect(label).to_be_hidden()
                    nav_target.hover()
                    expect(label).to_be_visible()
                    # Confirm the tooltip is painted outside the icon rail.
                    assert label.evaluate("""el => {
                        const {left, top, width, height} = el.getBoundingClientRect();
                        el.style.pointerEvents = 'auto';
                        const hit = document.elementFromPoint(left + width / 2, top + height / 2);
                        el.style.removeProperty('pointer-events');
                        return left >= 60 && hit === el;
                    }""")
                    page.mouse.move(400, 400)
                    sidebar_toggle.focus()
                    page.keyboard.press("Tab")
                    expect(nav.get_by_role("button", name="学习首页", exact=True)).to_be_focused()
                    page.keyboard.press("Shift+Tab")
                    expect(sidebar_toggle).to_be_focused()
                    expect(icon).to_have_css("transition-delay", "0s")
                    expect(icon).to_have_css("opacity", "1")
                    expect(mark).to_have_css("opacity", "0")
                    page.keyboard.press("Tab")
                    page.keyboard.press("Tab")
                    expect(nav_target).to_be_focused()
                    expect(label).to_be_visible()
                    directory = page.get_by_role("navigation", name="课堂场景", exact=True)
                    expect(directory.locator(".bs-round-number")).to_have_text(["01", "02", "03", "04"])
                    expect(directory.locator("[aria-current=step]")).to_contain_text("从一摞盘子认识栈")
                    expect(directory).to_contain_text("学习目标")
                    expect(page.locator(".bs-narration")).to_be_in_viewport(ratio=1)
                    expect(page.get_by_role("button", name="开始讲解")).to_be_in_viewport(ratio=1)
                    page.get_by_role("button", name="从栈顶取出 8").click()
                for _ in range(2):
                    page.get_by_role("button", name="下一步", exact=True).click()
                cue = page.locator(".bs-narration").inner_text()
                panel = page.locator(".bs-panel")
                frame = panel.locator("[data-frame]").get_attribute("data-frame")
                if topic == "stack":
                    sidebar_toggle.press("Enter")
                expect_sidebar(page, expanded=True)
                expanded_width = panel.bounding_box()["width"]
                sidebar_toggle.click()
                expect_sidebar(page, expanded=False)
                assert panel.bounding_box()["width"] > expanded_width + 100
                expect(panel.locator("[data-frame]")).to_have_attribute("data-frame", frame)
                expect(page.locator(".bs-narration")).to_have_text(cue, use_inner_text=True)
                expect(page.get_by_role("button", name="开始讲解")).to_be_visible()
                page.get_by_role("button", name="查看这一步的代码").click()
                case = page.locator("#case-pop" if topic == "stack" else "#case-shrink-right")
                expect(case).to_be_focused()
                expect(page.locator(".current").first).to_be_visible()
                assert page.evaluate("window.scrollY") > 0
                case_top = case.bounding_box()["y"]
                expect_sidebar(page, expanded=False)
                sidebar_toggle.click()
                expect_sidebar(page, expanded=True)
                expect(page.locator(".current").first).to_be_in_viewport(ratio=1)
                if topic == "stack":
                    assert abs(case.bounding_box()["y"] - case_top) < 2
                    expect(case).to_be_in_viewport(ratio=1)
                    expect(case.locator(".current[data-line='26']")).to_contain_text("pop(&s, &value)")
                    expect(page.locator("#case-push [data-line='27']")).to_contain_text("push(&s, 5)")
                    expect(case.locator("details")).to_have_js_property("open", False)
                    expect(page.locator(".trace")).to_have_count(0)
                    case.get_by_role("button", name="查看逐帧演示").click()
                    case.get_by_role("button", name="下一帧").click()
                    expect(case.locator(".trace [data-frame]")).to_have_attribute("data-frame", "f4")
                    page.get_by_role("button", name="返回课堂").click()
                    expect(page.locator(".bs-narration")).to_have_text(cue, use_inner_text=True)
                    expect(page.get_by_role("button", name="开始讲解")).to_be_visible()
                    sidebar_toggle.click()
                    expect_sidebar(page, expanded=False)
                    home = nav.get_by_role("button", name="学习首页", exact=True)
                home.click()
                page.reload()
                expect_sidebar(page, expanded=topic != "stack")
                nav.get_by_role("button", name="测试课程目录", exact=True).click()
                card.get_by_role("button", name="进入课堂").click()
                expect(page.locator(".bs-narration")).to_have_text(cue, use_inner_text=True)
                expect(page.get_by_role("button", name="开始讲解")).to_be_visible()
                page.get_by_role("button", name="课后练习", exact=True).click()
                if topic == "stack":
                    expect_sidebar(page, expanded=False).click()
                    expect_sidebar(page, expanded=True)
            elif topic == "head":
                home = page.get_by_role("button", name="返回我的学习")
                expect(home).to_have_text("←")
                views = page.get_by_role("navigation", name="课程导航")
                expect(views.get_by_role("button")).to_have_text(["课堂", "课程讲义", "课后练习"])
                classroom = views.get_by_role("button", name="课堂", exact=True)
                canvas = page.get_by_role("region", name="课堂", exact=True)
                expect(classroom).to_have_attribute("aria-pressed", "true")
                expect(canvas).to_be_visible()
                player = canvas.frame_locator("iframe")
                expect(player.get_by_test_id("scene-title")).to_be_hidden()
                expect(player.get_by_text("从结构体与指针到链表", exact=True).last).to_be_visible()
                directory = player.get_by_role("button", name="场景", exact=True)
                expect(directory).to_have_text("")
                directory.click()
                expect(directory).to_have_attribute("aria-expanded", "true")
                directory.click()
                expect(player.get_by_test_id("counter")).to_have_text("1 / 8")
                expect(player.get_by_test_id("counter").locator("../div")).to_be_hidden()
                stage_box = canvas.locator("iframe").bounding_box()
                menu_box = directory.bounding_box()
                play_box = player.get_by_test_id("play-toggle").bounding_box()
                assert stage_box and menu_box and play_box
                assert stage_box["y"] < 90 and stage_box["y"] + stage_box["height"] <= page.viewport_size["height"]
                assert menu_box["x"] - stage_box["x"] < 24 and abs(menu_box["y"] - play_box["y"]) < 10
                start = player.get_by_role("button", name="播放课堂")
                accent = classroom.evaluate("el => getComputedStyle(el).color")
                expect(start).to_have_css("background-color", accent)
                expect(start).to_have_css("font-size", "0px")
                expect(start.locator("svg")).to_be_visible()
                sheet = player.locator('[data-scene-type="slide"] > .p-4')
                expect(player.get_by_test_id("start-overlay")).to_have_css("background-color", "rgba(0, 0, 0, 0)")
                viewport = sheet.locator(":scope > div").first
                expect(viewport).to_have_css("border-radius", "8px")
                expect(viewport).not_to_have_css("box-shadow", "none")
                paper_box = sheet.bounding_box()
                content_box = sheet.locator(".slide-element").first.bounding_box()
                assert paper_box and content_box
                assert abs(content_box["width"] / paper_box["width"] - .90) < .005
                start.press("Enter")
                expect(player.get_by_text("大家好，欢迎来到今天的 C 语言课。", exact=False).first).to_be_visible()
                player.get_by_role("button", name="暂停").click()
                player.get_by_role("button", name="下一页").click()
                expect(player.get_by_test_id("counter")).to_have_text("2 / 8")
                page.set_viewport_size({"width": 390, "height": 844})
                scene = player.get_by_test_id("scene")
                expect(scene).to_have_css("background-color", "rgb(255, 255, 255)")
                directory.click()
                entries = player.get_by_role("navigation", name="场景").get_by_role("button")
                for index in (3, 5):
                    entries.nth(index).click()
                    expect(entries.nth(index)).to_have_attribute("aria-current", "step")
                    expect(player.get_by_test_id("counter")).to_have_text(f"{index + 1} / 8")
                player.get_by_role("button", name="播放", exact=True).click()
                expect(directory).to_have_attribute("aria-expanded", "false")
                player.get_by_role("button", name="暂停").click()
                directory.click()
                scene.click(position={"x": 5, "y": 8})
                expect(directory).to_have_attribute("aria-expanded", "false")
                directory.click()
                page.get_by_role("heading", name=title, exact=True, level=1).click()
                expect(directory).to_have_attribute("aria-expanded", "false")
                page.set_viewport_size({"width": 1440, "height": 900})
                toggle_sidebar_both_ways(page)
                views.get_by_role("button", name="课程讲义", exact=True).click()
                reading = page.get_by_role("region", name="讲解详解", exact=True)
                expect(reading.locator(".lesson-sheet")).to_have_count(len(payload["scenes"]))
                expect(reading.locator(".scene-prose")).to_have_text([
                    block["markdown"] for entry_scene in payload["scenes"]
                    for block in entry_scene["scene"]["blocks"] if block["kind"] == "text"
                ])
                expect(reading.locator(".code-reading pre code")).to_have_text([
                    block["source"] for entry_scene in payload["scenes"]
                    for block in entry_scene["scene"]["blocks"] if block["kind"] == "code"
                ])
                expect(reading.locator(".head-replay-frame")).to_be_visible()
                expect(page.get_by_role("region", name="随堂练习", exact=True)).to_have_count(0)
                classroom.click()
                expect(player.get_by_role("button", name="播放课堂")).to_be_visible()
                views.get_by_role("button", name="课后练习", exact=True).click()
                expect(reading).to_have_count(0)
                expect(canvas).to_have_count(0)
                expect(page.get_by_role("region", name="随堂练习", exact=True).get_by_role("listitem")).to_have_text([
                    item["question"] for entry_scene in payload["scenes"] for item in entry_scene["questions"]
                ])
            else:
                toggle_sidebar_both_ways(page)
                if topic == "queue":
                    expect(page.locator(".head-replay-frame")).to_be_visible()
                views = page.get_by_role("navigation", name="课程导航")
                views.get_by_role("button", name="课程讲义", exact=True).click()
                expect(page.locator(".lesson-sheet")).to_have_count(len(payload["scenes"]))
                views.get_by_role("button", name="课后练习", exact=True).click()
            questions = page.get_by_role("region", name="随堂练习", exact=True)
            expect(questions.get_by_role("listitem")).to_have_count(
                sum(len(entry_scene["questions"]) for entry_scene in payload["scenes"])
            )
            expect(questions.get_by_role("button", name="提交本次作答")).to_have_count(0)
            home.click()
            nav.get_by_role("button", name="测试课程目录", exact=True).click()

        page.set_viewport_size({"width": 390, "height": 844})
        expect(page.locator(".workspace-sidebar-toggle")).to_be_hidden()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.get_by_role("button", name="打开导航").click()
        page.get_by_role("navigation", name="主导航").get_by_role("button", name="学习首页").click()
        expect(page.get_by_role("button", name="打开导航")).to_have_attribute("aria-expanded", "false")
        print(f"PASS {len(items)} shared courses, desktop sidebar persistence, wider stages with the same paused cue,"
              " reading position, sidebar labels, private API isolation, mobile home.")
    finally:
        browser.close()


def verify_course_routes(p, entry, guest_cookie, *, catalog_only):
    browser = p.chromium.launch(headless=True)
    head_id = "fe1ba62e-991e-4283-a25e-a6e9f4fec618"
    course_url = f"{entry}courses/{head_id}"
    try:
        visitor = browser.new_context(viewport={"width": 1440, "height": 900})
        page = visitor.new_page()
        page.goto(entry)
        expect(page).to_have_url(entry)
        page.get_by_role("button", name="测试课程目录", exact=True).click()
        page.locator('article[data-course-key="head"]').get_by_role("button", name="进入课堂").click()
        expect(page).to_have_url(course_url + "/classroom")
        views = page.get_by_role("navigation", name="课程导航")
        views.get_by_role("button", name="课程讲义", exact=True).click()
        reading_url = course_url + "/reading"
        reading = page.get_by_role("region", name="讲解详解", exact=True)
        expect(page).to_have_url(reading_url)
        expect(reading).to_be_visible()
        original = reading.locator(".scene-prose").first.inner_text()
        page.reload()
        expect(reading).to_be_visible()
        expect(reading.locator(".scene-prose").first).to_have_text(original)
        copied = visitor.new_page()
        copied.goto(reading_url)
        expect(copied.get_by_role("region", name="讲解详解", exact=True).locator(".scene-prose").first).to_have_text(original)
        page.go_back()
        expect(page).to_have_url(course_url + "/classroom")
        expect(views.get_by_role("button", name="课堂", exact=True)).to_have_attribute("aria-pressed", "true")
        page.go_back()
        expect(page).to_have_url(entry + "catalog")
        expect(page.get_by_role("heading", name="测试课程目录")).to_be_visible()
        page.go_forward()
        expect(page).to_have_url(course_url + "/classroom")
        page.go_forward()
        expect(page).to_have_url(reading_url)
        expect(reading).to_be_visible()

        practice_url = course_url + "/practice"
        copied.goto(practice_url)
        readonly = copied.get_by_role("region", name="随堂练习", exact=True)
        expect(readonly.get_by_role("listitem")).to_have_count(4)
        expect(readonly.get_by_role("textbox")).to_have_count(0)
        expect(readonly.get_by_role("button", name="读取已有作答记录")).to_have_count(0)
        owner = browser.new_context(viewport={"width": 1440, "height": 900})
        owner.add_cookies([{**guest_cookie, "url": entry}])
        private = owner.new_page()
        private.goto(practice_url + "?version=1")
        expect(private).to_have_url(practice_url)
        exercise = private.get_by_role("region", name="随堂练习", exact=True)
        expect(exercise.get_by_role("textbox")).to_have_count(4)
        expect(exercise).to_contain_text("课程 v2")
        submit = exercise.get_by_role("button", name="提交本次作答")
        answer = exercise.get_by_role("textbox").first
        if catalog_only:
            expect(answer).not_to_be_editable()
            expect(submit).to_be_disabled()
        else:
            answer.fill("NULL")
            expect(submit).to_be_enabled()
        exercise.get_by_role("button", name="读取已有作答").click()
        exercise.get_by_role("combobox").select_option(index=1)
        expect(exercise.get_by_role("region", name="本次作答反馈")).to_be_visible()
        stack_id = copied.evaluate("""async () =>
            (await (await fetch('/api/demo-courses/stack')).json()).item.course_id""")
        stack_url = f"{entry}courses/{stack_id}/classroom"
        copied.goto(stack_url)
        cue = copied.locator(".bs-narration")
        expect(cue).to_have_attribute("data-cue", "one-plate")
        copied.get_by_role("button", name="下一步", exact=True).click()
        expect(cue).to_have_attribute("data-cue", "cover-plate")
        expect(copied).to_have_url(stack_url)
        copied.goto(entry + "catalog")
        copied.locator('article[data-course-key="stack"]').get_by_role("button", name="进入课堂").click()
        expect(cue).to_have_attribute("data-cue", "cover-plate")
        copied.reload()
        expect(copied).to_have_url(stack_url)
        expect(cue).to_have_attribute("data-cue", "one-plate")
        copied.goto(entry + "courses/00000000-0000-4000-8000-000000000000")
        expect(copied.get_by_text("课程不存在，或当前身份无权访问。")).to_be_visible()
        print("PASS canonical head course URLs, refresh, new tab, back/forward and owner/visitor practice.")
    finally:
        browser.close()
