"""Exercise the real T131 Vue page using the fixed local development launcher."""

from contextlib import ExitStack, contextmanager
from pathlib import Path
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
        ([sys.executable, "-c", "from scripts.head_course_goal import serve; serve(8297, live_reuse=True)"], root),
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
            page.get_by_role("button", name="进入课堂", exact=True).click()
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
            old = page.locator(".course-cards article").filter(has_text="栈").first
            old.get_by_role("button").click()
            expect(page.locator(".course-workspace .scene-content")).to_be_visible()
            assert not writes, writes
            assert not errors, errors
            print("PASS", entry, "original owner; f0/f2/L13/trace f5; exact paused cue after return,"
                  " reload and browser relaunch; four questions, owned feedback, legacy course; zero API writes.")
        finally:
            ctx.close()
