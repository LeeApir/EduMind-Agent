"""Real product classroom with gated, fixed Provider replies and isolated PostgreSQL."""

import argparse
import asyncio
import os
import subprocess
import sys
import threading
from pathlib import Path
from uuid import uuid4

from om_course_checkpoint import ready

ROOT = Path(__file__).resolve().parents[3]


def run(args):
    sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "backend/tests")]
    from scripts import run_catalog_db_tests

    run_catalog_db_tests.CONTAINER = "edumind-phase1-t037-pg"
    settings = run_catalog_db_tests.test_environment(
        f"edumind_catalog_p15_t020_live_{uuid4().hex[:8]}"
    )
    for name in list(os.environ):
        if name.startswith("EDUMIND_"):
            del os.environ[name]
    os.environ.update(
        EDUMIND_DATABASE_URL=settings["EDUMIND_DATABASE_URL"],
        EDUMIND_TEST_DATABASE_URL=settings["EDUMIND_TEST_DATABASE_URL"],
        EDUMIND_PRODUCT_MODE="dynamic",
        EDUMIND_OM_GENERATION_DEV="1",
    )
    os.chdir(ROOT / "backend")
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True)
    import uvicorn
    from playwright.sync_api import expect, sync_playwright
    from test_course_generation_jobs import GOAL, ReplayAdapter
    from app.main import app
    from app.core import provider_factory
    from app.services.provider_gateway import ProviderGateway

    class GatedAdapter(ReplayAdapter):
        def __init__(self):
            super().__init__()
            self.scene_types = ["slide", "slide", "interactive", "slide", "quiz"]
            self.simulation_html = (
                '<!doctype html><html><body><button id="switches">调整切换次数</button>'
                '<output id="count">0</output><script>let count=0;'
                'document.getElementById("switches").onclick=()=>'
                'document.getElementById("count").textContent=++count;</script></body></html>'
            )
            self.gates = [threading.Event() for _ in range(11)]

        async def generate_text(self, request):
            gate = self.gates[len(self.calls)]
            while not gate.is_set():
                await asyncio.sleep(0.02)
            return await super().generate_text(request)

    adapter = GatedAdapter()
    provider_factory.build_default_provider_gateway = lambda: ProviderGateway(adapter)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=args.api_port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    args.output.mkdir(parents=True, exist_ok=True)
    config = args.output / "vite.mjs"
    config.write_text(
        f'export default {{preview: {{proxy: {{"/api": {{target:"http://127.0.0.1:{args.api_port}"}}}}}}}};'
    )
    web = subprocess.Popen(
        ["pnpm", "exec", "vite", "preview", "--config", str(config), "--host",
         "127.0.0.1", "--port", str(args.web_port), "--strictPort"], cwd=ROOT / "web"
    )
    url = f"http://127.0.0.1:{args.web_port}"
    try:
        ready(f"http://127.0.0.1:{args.api_port}/health")
        ready(url)
        with sync_playwright() as playwright, playwright.chromium.launch() as browser:
            page = browser.new_page(viewport={"width": 1440, "height": 940})
            page.set_default_timeout(10000)
            page.goto(url)
            page.get_by_label("这次学习的目标").fill(GOAL)
            with page.expect_response(lambda r: r.url.endswith("/api/om-course-jobs") and r.request.method == "POST") as created:
                page.get_by_role("button", name="生成我的课程", exact=True).click()
            course_id = created.value.json()["course_id"]
            classroom_url = f"{url}/courses/{course_id}/classroom"
            expect(page).to_have_url(classroom_url)
            expect(page.get_by_text("正在规划课程大纲", exact=True).first).to_be_visible()
            page.screenshot(path=args.output / "before-outline.png")
            adapter.gates[0].set()
            expect(page.get_by_text("已完成 0 / 5 幕", exact=False)).to_be_visible()
            page.get_by_role("button", name="场景", exact=True).click()
            directory = page.get_by_role("navigation", name="场景目录")
            expect(directory.get_by_role("button")).to_have_count(5)
            expect(directory.get_by_role("button").nth(0)).to_contain_text("生成中")
            expect(directory.get_by_role("button").nth(1)).to_contain_text("等待生成")
            directory.get_by_role("button").nth(1).click()
            expect(page.get_by_role("heading", name="第 2 幕")).to_be_visible()
            expect(directory).to_be_visible()
            directory.get_by_role("button").nth(0).click()
            page.locator(".preparing-scene").click()
            expect(directory).to_have_count(0)
            page.screenshot(path=args.output / "before-first-scene.png")
            for gate in adapter.gates[1:3]:
                gate.set()
            expect(page.get_by_text("已完成 1 / 5 幕", exact=False)).to_be_visible()
            frame = page.frame_locator("iframe.course-classroom-player")
            expect(frame.get_by_text("7 → 4 → NULL", exact=True)).to_be_visible()
            frame.get_by_test_id("start-playback").click()
            expect(frame.get_by_test_id("play-toggle")).to_have_attribute("data-mode", "playing")
            page.screenshot(path=args.output / "first-scene.png")
            assert len(adapter.calls) == 3
            print("PASS direct classroom, pending outline, all planned scenes, first scene playing before completion.", flush=True)
            # Observe the same document and natural speech while the next scene arrives.
            frame.locator("body").evaluate("node => node.dataset.instance = 'first'")
            for gate in adapter.gates[3:5]:
                gate.set()
            expect(page.get_by_text("已完成 2 / 5 幕", exact=False)).to_be_visible()
            expect(frame.locator("body")).to_have_attribute("data-instance", "first")
            expect(frame.get_by_test_id("play-toggle")).to_have_attribute("data-mode", "playing")
            frame.get_by_test_id("play-toggle").click()
            expect(frame.get_by_test_id("play-toggle")).to_have_attribute("data-mode", "paused")
            for gate in adapter.gates[5:7]:
                gate.set()
            expect(page.get_by_text("已完成 3 / 5 幕", exact=False)).to_be_visible()
            expect(frame.locator("body")).to_have_attribute("data-instance", "first")
            expect(frame.get_by_test_id("play-toggle")).to_have_attribute("data-mode", "paused")
            page.screenshot(path=args.output / "paused-append.png")
            frame.get_by_test_id("play-toggle").click()
            expect(frame.get_by_test_id("scene-title")).to_have_text("第 2 幕", timeout=15000)
            expect(frame.get_by_test_id("play-toggle")).to_have_attribute("data-mode", "playing")
            expect(frame.get_by_test_id("scene-title")).to_have_text("第 3 幕", timeout=15000)
            widget = frame.frame_locator("iframe")
            widget.locator("#switches").click()
            expect(widget.locator("#count")).to_have_text("1")
            for gate in adapter.gates[7:9]:
                gate.set()
            expect(page.get_by_text("已完成 4 / 5 幕", exact=False)).to_be_visible()
            expect(widget.locator("#count")).to_have_text("1")
            widget.locator("#switches").click()
            expect(widget.locator("#count")).to_have_text("2")
            page.screenshot(path=args.output / "simulation-append.png")
            page.get_by_role("button", name="下一页", exact=True).click()
            expect(frame.get_by_test_id("scene-title")).to_have_text("第 4 幕")
            frame.get_by_test_id("start-playback").click()
            expect(page.get_by_role("heading", name="第 5 幕", exact=True)).to_be_visible(timeout=15000)
            expect(page.locator(".preparing-scene")).to_contain_text("生成中")
            page.screenshot(path=args.output / "waiting-frontier.png")
            for gate in adapter.gates[9:]:
                gate.set()
            expect(page.get_by_text("已完成 5 / 5 幕", exact=False)).to_be_visible()
            expect(frame.get_by_test_id("scene-title")).to_have_text("第 5 幕")
            expect(frame.get_by_test_id("quiz-question")).to_have_count(1)
            expect(page.get_by_role("button", name="下一页", exact=True)).to_be_disabled()
            assert len(adapter.calls) == 11
            expect(page).to_have_url(classroom_url)
            print("PASS playing and paused append, original widget state, automatic frontier wait, last scene with no reset.", flush=True)
    finally:
        for gate in adapter.gates:
            gate.set()
        server.should_exit = True
        thread.join(8)
        web.terminate()
        web.wait(timeout=8)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--api-port", type=int, default=8430)
    parser.add_argument("--web-port", type=int, default=5330)
    args = parser.parse_args()
    args.output = args.output.resolve()
    run(args)
