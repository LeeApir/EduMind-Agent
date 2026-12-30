"""Exercise the real Vue session boundary against temporary PostgreSQL and loopback services."""

import asyncio
import json
from hashlib import sha256
from tempfile import TemporaryDirectory
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen
from uuid import UUID, uuid4

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[3]
WEB_PORT, API_PORT = (5298, 8208) if "--library" in sys.argv else (5288, 8199)
BASE = f"http://127.0.0.1:{WEB_PORT}"
API = f"http://127.0.0.1:{API_PORT}"


@contextmanager
def server(command, cwd, env, url):
    process = subprocess.Popen(command, cwd=cwd, env=env)
    try:
        deadline = time.monotonic() + 30
        while True:
            if process.poll() is not None or time.monotonic() >= deadline:
                raise RuntimeError(f"Isolated server failed to start at {url}")
            try:
                with urlopen(url, timeout=1):
                    break
            except (URLError, TimeoutError):
                time.sleep(0.2)
        yield
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def open_account(page, action, name, password, remember=False):
    page.get_by_role("button", name="登录 / 注册", exact=True).first.click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_role("button", name="登录", exact=True).first).to_have_attribute("aria-pressed", "true")
    if action == "注册":
        dialog.get_by_role("button", name="注册", exact=True).click()
    dialog.get_by_label("用户名或邮箱").fill(name)
    dialog.get_by_label("密码", exact=True).fill(password)
    if action == "注册":
        expect(dialog).to_contain_text("注册后保留当前访客的学习进度和作答记录。")
        dialog.get_by_label("确认密码", exact=True).fill(password)
    if remember:
        dialog.get_by_label("保持登录").check()
    submit = "创建账号" if action == "注册" else "登录"
    dialog.locator("form").get_by_role("button", name=submit, exact=True).click()
    expect(dialog).to_have_count(0)
    expect(page.get_by_label(f"账号菜单：{name}")).to_be_visible()


# The analytics runner clears the environment before starting isolated services.
SCREENSHOTS = os.environ.get("LIBRARY_SCREENSHOTS")


def capture(page, name):
    if SCREENSHOTS:
        page.screenshot(path=Path(SCREENSHOTS) / f"{name}.png")


def rename(page, course, name):
    url = f"{BASE}/api/course-library/courses/{course}"
    revision = page.request.get(url).json()["revision"]
    csrf = page.request.get(BASE + "/api/auth/session").json()["csrf_token"]
    response = page.request.patch(
        url, data={"revision": revision, "display_title": name},
        headers={"Origin": BASE, "X-CSRF-Token": csrf},
    )
    assert response.ok, response.text()
    return response.json()["display_title"]


def check_legacy_cards(page, owner):
    from test_course_library import cover_fixture
    from test_generated_classrooms import save, widget_artifact

    left, right, widget = uuid4(), uuid4(), uuid4()
    with ThreadPoolExecutor() as pool:
        for cid, label, x, color in [(left, "Process", 25, "#0000ff"), (right, "Thread", 520, "#ffaa00")]:
            slide = cover_fixture(cid, label=label, left=x, color=color)
            pool.submit(save, owner, cid, "概述", slide).result()
        pool.submit(save, owner, widget, "互动", widget_artifact(widget, "互动")).result()

    def card(cid):
        return page.locator(f'[data-course-id="{cid}"]')

    page.goto(BASE)
    expect(card(widget).locator(".cover")).to_contain_text("EduMind")
    expect(card(widget).locator("img")).to_have_count(0)
    for cid, x, rgb in [(left, 18, [0, 0, 255]), (right, 176, [255, 170, 0])]:
        expect(card(cid).locator("strong")).to_have_text("概述")
        image = card(cid).locator("img")
        expect(image).to_be_visible()
        # Sample the decoded card, including the text band above each rectangle.
        assert image.evaluate("""(img, [x, rgb]) => {
            const canvas = document.createElement('canvas');
            canvas.width = img.naturalWidth;
            canvas.height = img.naturalHeight;
            const ctx = canvas.getContext('2d');
            ctx.drawImage(img, 0, 0);
            const matches = (pixels, i) => rgb.every((v, j) => pixels[i + j] === v);
            const text = ctx.getImageData(x - 10, 16, 100, 32).data;
            return matches(ctx.getImageData(x, 75, 1, 1).data, 0)
                && text.some((_, i) => i % 4 === 0 && matches(text, i));
        }""", [x, rgb])
    capture(page, "same-title")
    original = page.request.get(f"{BASE}/api/free-courses/{left}").json()["om_classroom"]
    assert rename(page, left, "进程概述") == "进程概述"
    pattern = f"**/api/course-library/covers/personal/{left}?*"
    page.route(pattern, lambda route: route.fulfill(content_type="image/png", body=b"broken"))
    try:
        with page.expect_response(lambda r: f"/covers/personal/{left}?" in r.url) as broken:
            page.reload(wait_until="networkidle")
        assert broken.value.body() == b"broken"
        expect(card(left).locator(".cover")).to_contain_text("EduMind")
        expect(card(left).locator("img")).to_have_count(0)
        expect(card(right).locator("img")).to_be_visible()
        expect(card(right).locator("strong")).to_have_text("概述")
        capture(page, "fallback")
    finally:
        page.unroute(pattern)
    card(left).click()
    heading = page.locator(".generated-course-header h1")
    expect(heading).to_have_text("进程概述")
    page.reload()
    expect(heading).to_have_text("进程概述")
    assert page.request.get(f"{BASE}/api/free-courses/{left}").json()["om_classroom"] == original
    page.goto(f"{BASE}/courses/{right}/classroom")
    expect(heading).to_have_text("概述")
    assert rename(page, left, None) == "概述"
    page.goto(f"{BASE}/courses/{left}/classroom")
    expect(heading).to_have_text("概述")
    print("PASS legacy twin IDs, decoded text and shape colors, fallback and original material", flush=True)


def run():
    sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "backend/tests")]
    from scripts.run_catalog_db_tests import test_environment

    env = test_environment("edumind_catalog_p15_t020_fb_" + uuid4().hex[:8])
    env.update(
        EDUMIND_LOOPBACK_HTTP="1",
        EDUMIND_PRODUCT_MODE="catalog_only",
        EDUMIND_PUBLIC_ORIGIN=BASE,
        EDUMIND_API_PROXY_TARGET=API,
    )
    os.environ["EDUMIND_TEST_DATABASE_URL"] = env["EDUMIND_TEST_DATABASE_URL"]
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT / "backend", env=env, check=True,
    )
    from test_account_isolation import publish
    from test_generated_classrooms import artifact, save

    asyncio.run(publish())
    api = [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
           "--port", str(API_PORT), "--no-proxy-headers", "--no-access-log"]
    vite = ["pnpm", "dev", "--host", "127.0.0.1", "--port", str(WEB_PORT), "--strictPort"]
    password = "account browser fixture only"
    alice, bob = "Alice" + uuid4().hex[:8], "Bob" + uuid4().hex[:8]
    title = "账号 A 的隔离课堂"
    course = uuid4()
    with server(vite, ROOT / "web", env, BASE), sync_playwright() as playwright:
        with server(api, ROOT / "backend", env, API + "/api/runtime"):
            browser = playwright.chromium.launch()
            context = browser.new_context()
            page = context.new_page()
            page.on("pageerror", lambda error: print("Vue error", error, flush=True))
            dispatched = []
            page.on("request", lambda request: dispatched.append(request.url)
                    if request.method == "POST" and "/api/om-course-jobs" in request.url else None)
            page.goto(BASE, wait_until="networkidle")
            guest = page.request.get(BASE + "/api/auth/session").json()["user"]["id"]
            page.get_by_label("这次学习的目标").fill("理解银行家算法中的安全状态")
            page.locator(".goal-composer").get_by_role("button", name="进入课堂").click()
            expect(page.get_by_role("dialog")).to_be_visible()
            page.screenshot(path="/tmp/edumind-t007-login.png")
            page.keyboard.press("Escape")
            expect(page.get_by_role("dialog")).to_have_count(0)
            expect(page.get_by_label("这次学习的目标")).to_have_value("理解银行家算法中的安全状态")
            expect(page.get_by_label("课程范围与排序")).to_contain_text("共享课程")
            page.locator(".course-card").first.click()
            expect(page).to_have_url(re.compile(BASE + r"/catalog\?release="))
            page.get_by_role("button", name="练习", exact=True).click()
            answer = page.locator(".quiz-question input").first
            answer.fill("访客作答")
            page.get_by_role("button", name="AI 讲解").click()
            expect(page.get_by_role("dialog")).to_be_visible()
            page.keyboard.press("Escape")
            expect(answer).to_have_value("访客作答")
            page.go_back()
            open_account(page, "注册", alice, password, remember=True)
            assert page.request.get(BASE + "/api/auth/me").json()["id"] == guest
            assert not dispatched
            with ThreadPoolExecutor() as pool:
                pool.submit(save, UUID(guest), course, title, artifact(course, title)).result()
            page.goto(f"{BASE}/courses/{course}/classroom")
            expect(page.get_by_role("heading", name=title)).to_be_visible()
            page.reload()
            expect(page.get_by_role("heading", name=title)).to_be_visible()
            if "--library" in sys.argv:
                title = rename(page, course, "甲的个人标题")
                assert title == "甲的个人标题"
                cover = page.request.get(f"{BASE}/api/course-library/courses/{course}").json()["cover"]
                image_url = f"{BASE}/api/course-library/covers/personal/{course}?key={cover['key']}"
                assert page.request.get(image_url).status == 200
                page.reload()
                expect(page.locator(".generated-course-header h1")).to_have_text(title)
            storage = context.storage_state()
            assert any(cookie["expires"] > time.time() for cookie in storage["cookies"])
            browser.close()

        with server(api, ROOT / "backend", env, API + "/api/runtime"):
            browser = playwright.chromium.launch()
            context = browser.new_context(storage_state=storage)
            page = context.new_page()
            page.on("pageerror", lambda error: print("Vue error", error, flush=True))
            page.goto(f"{BASE}/courses/{course}/classroom")
            expect(page.get_by_role("heading", name=title)).to_be_visible()
            other_tab = context.new_page()
            other_tab.goto(f"{BASE}/courses/{course}/classroom")
            expect(other_tab.get_by_role("heading", name=title)).to_be_visible()
            page.route("**/api/auth/logout", lambda route: route.fulfill(status=503, json={}))
            page.get_by_label(f"账号菜单：{alice}").click()
            page.get_by_role("button", name="退出登录").click()
            expect(page.get_by_text("退出登录未能确认，请重试。")).to_be_visible()
            expect(page.get_by_role("heading", name=title)).to_have_count(0)
            page.unroute("**/api/auth/logout")
            page.get_by_role("button", name="重试", exact=True).click()
            expect(page.get_by_role("button", name="登录 / 注册", exact=True)).to_be_visible()
            expect(other_tab.get_by_role("heading", name=title)).to_have_count(0)
            open_account(page, "注册", bob, password)
            assert page.request.get(f"{BASE}/api/free-courses/{course}").status == 404
            if "--library" in sys.argv:
                assert page.request.get(image_url).status == 404
            page.get_by_label("课程范围与排序").click()
            page.get_by_role("button", name="共享课程", exact=True).click()
            page.locator(".course-card").first.click()
            expect(page).to_have_url(re.compile(BASE + r"/catalog\?release="))
            page.go_back()
            expect(page).to_have_url(BASE + "/")
            expect(page.get_by_role("heading", name=title)).to_have_count(0)
            expect(page.get_by_label(f"账号菜单：{bob}")).to_be_visible()
            page.get_by_label(f"账号菜单：{bob}").click()
            page.get_by_role("button", name="退出登录").click()
            expect(page.get_by_label("这次学习的目标")).to_be_visible()
            open_account(page, "登录", alice, password)
            page.goto(f"{BASE}/courses/{course}/classroom")
            expect(page.get_by_role("heading", name=title)).to_be_visible()
            browser.close()
        with TemporaryDirectory() as tmp:
            from scripts import generated_course_catalog as files

            files.DIRECTORY = Path(tmp)
            sample = uuid4()
            classroom = artifact(sample, "专属测试课堂")
            files.register(sample, {"title": classroom["courseTitle"],
                                    "language_directive": "中文", "scene": classroom["scene"]}, "pending")
            digest = sha256((Path(tmp) / f"{sample}.json").read_bytes()).hexdigest()
            (Path(tmp) / "manifest.json").write_text(json.dumps({str(sample): digest}))
            env.update(EDUMIND_TEST_CATALOG_USER_ID=guest, PYTHONPATH=str(ROOT))
            command = """from pathlib import Path
import sys, uvicorn
from app.main import app
from scripts import generated_course_catalog, live_demo_courses
generated_course_catalog.DIRECTORY = Path(sys.argv[1])
live_demo_courses.mount_test_catalog(app)
uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[2]), proxy_headers=False, access_log=False)"""
            with server([sys.executable, "-c", command, tmp, str(API_PORT)], ROOT / "backend", env, API + "/api/runtime"):
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page.goto(BASE, wait_until="networkidle")
                page.get_by_role("button", name="登录 / 注册", exact=True).click()
                expect(page.get_by_role("dialog")).to_be_visible()
                page.keyboard.press("Escape")
                open_account(page, "登录", alice, password)
                expect(page.get_by_role("button", name="测试课程目录", exact=True)).to_have_count(0)
                page.get_by_label(f"账号菜单：{alice}").click()
                page.get_by_role("button", name="测试课程目录", exact=True).click()
                expect(page.get_by_text("专属测试课堂", exact=True)).to_be_visible()
                expect(page.locator(".test-course-card .organize")).to_have_count(0)
                page.locator(".test-course-card button").click()
                expect(page.get_by_role("heading", name="专属测试课堂")).to_be_visible()
                page.get_by_role("button", name="返回测试课程目录").click()
                page.get_by_role("button", name="返回学习首页").click()
                page.goto(f"{BASE}/courses/{sample}/classroom")
                expect(page.get_by_role("heading", name="专属测试课堂")).to_be_visible()
                page.goto(BASE)
                expect(page.locator(".course-card")).to_have_count(1)
                expect(page.locator(".course-card")).to_contain_text(title)
                page.evaluate("""() => {
                    const read = window.fetch;
                    window.fetch = async (...args) => {
                        const result = await read(...args);
                        if (String(args[0]).includes('/api/course-library?scope=personal&sort=name')) {
                            window.fetch = read;
                            const bytes = await result.text();
                            await new Promise(resolve => { window.resumeList = resolve; });
                            return new Response(bytes, {status: result.status, headers: result.headers});
                        }
                        return result;
                    };
                }""")
                page.get_by_label("课程范围与排序").click()
                page.get_by_role("button", name="按名称", exact=True).click()
                page.wait_for_function("typeof window.resumeList === 'function'")
                page.get_by_label(f"账号菜单：{alice}").click()
                page.get_by_role("button", name="退出登录").click()
                expect(page.get_by_label("这次学习的目标")).to_be_visible()
                open_account(page, "登录", bob, password)
                expect(page.get_by_text("还没有个人课程。")).to_be_visible()
                other = UUID(page.request.get(BASE + "/api/auth/me").json()["id"])
                cid = uuid4()
                with ThreadPoolExecutor() as pool:
                    pool.submit(save, other, cid, "乙的课", artifact(cid, "乙的课")).result()
                page.get_by_label("课程范围与排序").click()
                page.get_by_role("button", name="按名称", exact=True).click()
                expect(page.locator(".course-card")).to_contain_text("乙的课")
                page.evaluate("window.resumeList()")
                page.evaluate("new Promise(resolve => requestAnimationFrame(resolve))")
                expect(page.locator(".course-card")).to_have_count(1)
                expect(page.locator(".course-card")).to_contain_text("乙的课")
                assert page.request.get(f"{BASE}/api/course-library/courses/{course}").status == 404
                if "--library" in sys.argv:
                    check_legacy_cards(page, other)
                page.goto(BASE + "/history")
                expect(page.get_by_role("heading", name="查看原有记录")).to_be_visible()
                page.get_by_label(f"账号菜单：{bob}").click()
                expect(page.get_by_role("button", name="测试课程目录", exact=True)).to_have_count(0)
                page.goto(f"{BASE}/courses/{sample}/classroom")
                expect(page.get_by_text("课程不存在，或当前身份无权访问。")).to_be_visible()
                browser.close()
    print("Vue identity, registration, persisted login, restart, logout retry and cross-tab isolation passed")


if __name__ == "__main__":
    run()
