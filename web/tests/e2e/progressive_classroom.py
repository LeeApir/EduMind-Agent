"""Real product classroom with gated, fixed Provider replies and isolated PostgreSQL."""

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

from om_course_checkpoint import ready, verify_reopened_course

ROOT = Path(__file__).resolve().parents[3]


def replay_checkpoint(page, args, adapter, base, source):
    """Copy the original prefix into the isolated DB; optionally construct a
    separate sufficient-budget scenario with hypothetical earlier dispatches."""
    from app.core.database import create_database_engine
    from app.models.course_generation_job import CourseGenerationJob
    from playwright.sync_api import expect
    from sqlalchemy.ext.asyncio import async_sessionmaker

    page.goto(base)
    page.wait_for_load_state("networkidle")
    owner = UUID(page.evaluate("""async () => {
        const r = await fetch('/api/auth/session');
        if (!r.ok) throw Error('missing session');
        return (await r.json()).user.id;
    }"""))
    csrf = page.evaluate("async () => (await (await fetch('/api/auth/session')).json()).csrf_token")
    progress = deepcopy(source["progress"])
    prefix = deepcopy(progress["scenes"])
    completed = len(prefix)
    minimum_calls = 2 * (len(progress["plan"]["outlines"]) - completed)
    inject_failure = args.checkpoint_mode == "repair"
    if args.checkpoint_mode != "historical":
        # Both synthetic ledgers keep the original cap. Count the failed pair
        # up front for sufficient mode or dispatch it during the repair run.
        progress["calls_used"] = 1 + 2 * completed + (0 if inject_failure else 2)
        for key in ("input_tokens", "output_tokens", "usage_reported_calls", "resume_keys",
                    "repair_code", "repair_diagnostic", "diagnostic"):
            progress.pop(key, None)
        progress["request_pending"] = False

    async def seed():
        engine = create_database_engine()
        try:
            async with async_sessionmaker(engine, expire_on_commit=False).begin() as db:
                db.add(CourseGenerationJob(
                    id=UUID(source["id"]), course_id=UUID(source["course_id"]), user_id=owner,
                    idempotency_key="fixed-checkpoint-copy", goal=source["goal"],
                    state="failed", stage=source["stage"], failure_code=source["failure_code"],
                    progress=progress,
                ))
        finally:
            await engine.dispose()

    with ThreadPoolExecutor(1) as pool:
        pool.submit(lambda: asyncio.run(seed())).result()

    course_id = source["course_id"]
    path = f"/api/om-course-jobs/{course_id}"
    classroom = f"{base}/courses/{course_id}/classroom"
    page.goto(classroom)

    def read(suffix=""):
        return page.evaluate("async path => (await (await fetch(path)).json())", path + suffix)

    initial = read("/classroom")
    budget = initial["job"]["budget"]
    assert budget["classroom_minimum_calls"] == minimum_calls
    assert budget["classroom_calls"] == progress["calls_used"]
    assert budget["handout_calls"] == progress["handout"]["calls"]
    assert budget["remaining_calls"] == (
        budget["call_limit"] - budget["classroom_calls"] - budget["handout_calls"]
    )
    assert initial["classroom"]["scenes"] == prefix
    original_handout = read("/handout")
    notice = page.locator(".generation-notice")
    expect(notice).to_contain_text(f"可以先学习已完成的前 {completed} 幕")
    expect(notice).not_to_contain_text(re.compile("额度|字节|次请求|共享请求|CALL_BUDGET|ARTIFACT_REJECTED"))
    reread = page.get_by_role("button", name="重新读取进度", exact=True)
    progress_url = "**" + path + "/classroom"
    expect(page.locator(".generation-notice")).to_contain_text("原因未知")
    resume = page.get_by_role("button", name="继续生成", exact=True)
    frame = page.frame_locator("iframe.course-classroom-player")
    page.get_by_role("button", name="场景", exact=True).click()
    directory = page.get_by_role("navigation", name="场景目录")
    expect(directory.get_by_role("button")).to_have_count(len(progress["plan"]["outlines"]))
    # Inspect a saved table (if any) and compare every displayed cell to its
    # original admitted artifact before attempting continuation.
    for i, scene in enumerate(prefix):
        if not directory.is_visible():
            page.get_by_role("button", name="场景", exact=True).click()
        directory.get_by_role("button").nth(i).click()
        expect(frame.get_by_test_id("scene-title")).to_have_text(scene["title"])
        if scene["type"] != "slide":
            continue
        tables = [item for item in scene["content"]["canvas"]["elements"] if item["type"] == "table"]
        if not tables:
            continue
        elements = frame.locator(".base-element-table table")
        expect(elements).to_have_count(len(tables))
        expected = [[[cell["text"] for cell in row] for row in table["data"]] for table in tables]
        assert elements.evaluate_all("ts=>ts.map(t=>Array.from(t.rows,r=>Array.from(r.cells,c=>c.innerText)))") == expected
        page.screenshot(path=args.output / "saved-table.png")
    if not directory.is_visible():
        page.get_by_role("button", name="场景", exact=True).click()
    directory.get_by_role("button").nth(completed - 1).click()
    expect(frame.get_by_test_id("scene-title")).to_have_text(prefix[-1]["title"])
    page.reload()
    expect(frame.get_by_test_id("scene-title")).to_have_text(prefix[-1]["title"])
    page.get_by_role("button", name="下一页", exact=True).click()
    expect(page.locator(".preparing-scene")).to_contain_text("生成失败")
    page.screenshot(path=args.output / "checkpoint-budget.png")
    assert not adapter.calls
    if args.checkpoint_mode == "historical":
        assert not initial["job"]["resume_available"]
        assert budget["remaining_calls"] < minimum_calls
        expect(resume).to_have_count(0)
        expect(notice).to_contain_text("当前无法续做")
        legacy = deepcopy(initial)
        for field in ("budget", "resume_blocker"):
            del legacy["job"][field]
        page.route(progress_url, lambda route: route.fulfill(json=legacy))
        page.reload()
        expect(notice).to_contain_text("当前无法续做")
        expect(notice).to_contain_text(f"已完成的前 {completed} 幕")
        expect(resume).to_have_count(0)
        reread.click()
        expect(page.get_by_text("已读取最新进度。")).to_be_visible()
        expect(resume).to_have_count(0)
        page.screenshot(path=args.output / "legacy.png")
        page.unroute(progress_url)
        assert initial["job"]["resume_blocker"] == "CALL_BUDGET"
        assert original_handout["retry_available"] is False
        page.get_by_role("button", name="课程讲义").click()
        expect(page.get_by_text("当前无法重试讲义", exact=False)).to_be_visible()
        page.screenshot(path=args.output / "handout-budget.png")
        for suffix in ("/resume", "/handout/retry"):
            code = page.evaluate("""async ([path, csrf]) => (await fetch(path, {
                method:'POST',headers:{'X-CSRF-Token':csrf,'Idempotency-Key':'blocked-test'}
            })).status""", [path + suffix, csrf])
            assert code == 409
        assert read("/classroom") == initial and not adapter.calls
        print("PASS original copied counters, readable prefix, insufficient budget and zero dispatch.", flush=True)
        return

    if inject_failure:
        resume.click()
        expect(page.get_by_role("alert").filter(has_text="表格行缺少单元格")).to_be_visible()
        failed = read("/classroom")
        assert failed["job"]["diagnostic"]["reason"] == "TABLE_MISSING_COLUMNS"
        assert failed["job"]["budget"]["classroom_calls"] == progress["calls_used"] + 2
        assert failed["job"]["job_id"] == source["id"]
        assert failed["classroom"] == initial["classroom"]
        assert read("/handout") == original_handout and len(adapter.calls) == 2
        page.screenshot(path=args.output / "constructed-failure.png")
        page.reload()
        expect(page.locator(".preparing-scene")).to_contain_text("生成失败")
        print("PASS constructed missing cell rejected, prefix and handout unchanged.", flush=True)

    assert initial["job"]["resume_available"]
    expect(resume).to_be_enabled()
    posts = []
    if not inject_failure:
        for reject, message in [(True, "当前未能继续生成"), (False, "无法确认是否已提交")]:
            page.route("**" + path + "/resume", lambda route: (
                route.fulfill(status=409, json={"code": "OM_RESUME_UNAVAILABLE"})
                if reject else route.abort()
            ), times=1)
            resume.click()
            expect(notice).to_contain_text(message)
            expect(resume).to_have_count(0)
            reread.click()
            expect(page.get_by_text("已读取最新进度。")).to_be_visible()
            expect(resume).to_be_enabled()
            assert not adapter.calls and read("/classroom") == initial
        page.on("request", lambda req: posts.append(req) if req.url.endswith("/resume") else None)
        stale = deepcopy(initial)
        del stale["job"]["resume_available"]
        held = []
        page.route(progress_url, lambda route: held.append(route), times=1)
        with page.expect_request(progress_url):
            reread.click()
        resume.click()
        expect(page.get_by_role("button", name="正在继续生成…")).to_be_disabled()
        held.pop().fulfill(json=stale)
        expect(page.get_by_text("进度已变化或无法确认，本次没有提交。")).to_be_visible()
        expect(resume).to_have_count(0)
        assert not posts and not adapter.calls
        reread.click()
        expect(resume).to_be_enabled()
        page.route(progress_url, lambda route: held.append(route), times=1)
        with page.expect_request("**" + path + "/classroom"):
            reread.click()
        expect(page.get_by_role("button", name="正在读取进度…")).to_be_disabled()
        resume.click()
        busy = page.get_by_role("button", name="正在继续生成…")
        expect(busy).to_be_disabled()
        busy.evaluate("button => button.click()")
        assert not posts and not adapter.calls
    with page.expect_response(lambda r: r.url.endswith("/resume") and r.request.method == "POST") as receipt:
        if inject_failure:
            resume.click()
        else:
            held[0].continue_()
    if not inject_failure:
        assert len(posts) == 1
    assert receipt.value.status == 202
    key = receipt.value.request.headers["idempotency-key"]
    assert page.evaluate("""async ([path, csrf, key]) => (await fetch(path, {
        method:'POST', headers:{'X-CSRF-Token':csrf,'Idempotency-Key':key}
    })).status""", [path + "/resume", csrf, key]) == 200
    expect(page.locator(".progressive-header")).to_contain_text("课堂已就绪")
    final = read("/classroom")
    assert final["job"]["course_id"] == course_id and final["job"]["job_id"] == source["id"]
    assert final["classroom"]["scenes"][:completed] == prefix
    assert final["classroom"]["outlines"] == progress["plan"]["outlines"]
    assert len(adapter.calls) == minimum_calls + (2 if inject_failure else 0)
    assert final["job"]["budget"]["classroom_calls"] == progress["calls_used"] + len(adapter.calls)
    assert final["job"]["diagnostic"] is None
    expect(frame.get_by_test_id("scene-title")).to_have_text(progress["plan"]["outlines"][completed]["title"])
    assert read("/handout") == original_handout
    page.get_by_role("button", name="下一页", exact=True).click()
    expect(frame.get_by_test_id("quiz-question")).to_have_count(1)
    frame.get_by_test_id("start-playback").click()
    frame.locator("input[type=radio]").first.check()
    frame.get_by_test_id("quiz-submit").click()
    expect(frame.get_by_test_id("quiz-score")).to_contain_text("1 / 1")
    page.screenshot(path=args.output / "last-scene.png")
    page.reload()
    expect(frame.get_by_test_id("scene-title")).to_have_text(progress["plan"]["outlines"][-1]["title"])
    print("PASS sufficient synthetic checkpoint, exact suffix requests, same ID through last scene and refresh.", flush=True)


def replay_widget_repair(page, args, adapter, url):
    from playwright.sync_api import expect
    from test_course_generation_jobs import COMPARISON_VALUES, GOAL

    page.goto(url)
    page.get_by_label("这次学习的目标").fill(GOAL + "（比较条件与仿真操作）")
    with page.expect_response(lambda r: r.url.endswith("/api/om-course-jobs") and r.request.method == "POST") as created:
        page.locator(".goal-composer").get_by_role("button", name="进入课堂", exact=True).click()
    course_id = created.value.json()["course_id"]
    classroom = f"{url}/courses/{course_id}/classroom"
    expect(page).to_have_url(classroom)
    frame = page.frame_locator("iframe.course-classroom-player")
    table = frame.locator(".base-element-table table")

    def read():
        return page.evaluate("""async id => (await (await fetch(
            '/api/om-course-jobs/' + id + '/classroom')).json())""", course_id)

    def check_table():
        expect(table).to_be_visible()
        assert table.locator("td").all_inner_texts() == COMPARISON_VALUES
        expect(table.locator("img, script")).to_have_count(0)

    alert = page.get_by_role("alert").filter(has_text="第 2 幕")
    expect(alert).to_contain_text("教师演示找不到对应的画面内容")
    expect(alert).not_to_contain_text(re.compile("widget_highlight|字段|target|INVALID_ACTION"))
    initial = read()
    diagnostic = initial["job"]["diagnostic"]
    assert (diagnostic["action"], diagnostic["action_type"], diagnostic["field"]) == (
        1, "widget_highlight", "target"
    )
    check_table()
    page.screenshot(path=args.output / "target-failure.png")
    page.reload()
    expect(alert).to_contain_text("教师演示找不到对应的画面内容")
    check_table()
    page.get_by_role("button", name="返回我的学习").click()
    expect(page.locator(f'.course-card[data-course-id="{course_id}"]')).to_contain_text("生成失败")
    page.locator(f'.course-card[data-course-id="{course_id}"]').click()
    expect(page).to_have_url(classroom)
    expect(alert).to_contain_text("教师演示找不到对应的画面内容")
    assert len(adapter.calls) == 5

    for next_failure, reason in [("widget-state", "INVALID_ACTION_TARGET"), ("", "INVALID_ACTION_STATE")]:
        count = len(adapter.calls)
        adapter.failure, adapter.call_offset = next_failure, 3 - count
        page.get_by_role("button", name="继续生成", exact=True).click()
        if next_failure:
            expect(alert).to_contain_text("教师演示无法切换到指定状态")
            expect(alert).not_to_contain_text(re.compile("widget_setState|字段|state|INVALID_ACTION"))
            diagnostic = read()["job"]["diagnostic"]
            assert (diagnostic["action"], diagnostic["action_type"], diagnostic["field"]) == (
                2, "widget_setState", "state"
            )
            page.reload()
            expect(alert).to_contain_text("教师演示无法切换到指定状态")
            page.screenshot(path=args.output / "state-failure.png")
        else:
            expect(page.locator(".progressive-header")).to_contain_text("课堂已就绪")
        payload = read()
        assert payload["job"]["job_id"] == initial["job"]["job_id"]
        assert payload["classroom"]["scenes"][:1] == initial["classroom"]["scenes"]
        assert "REJECTED_PRIVATE" not in json.dumps(payload)
        prompts = adapter.scene_prompts[count:]
        assert reason in prompts[1][1]
        assert all("Repair this scene" not in user for i, (_, user) in enumerate(prompts) if i != 1)
        assert all("REJECTED_PRIVATE" not in user for _, user in prompts)
        check_table()

    page.reload()
    check_table()
    page.screenshot(path=args.output / "comparison-reopened.png")
    page.get_by_role("button", name="下一页", exact=True).click()
    frame.get_by_test_id("start-playback").click()
    widget = frame.frame_locator("iframe")
    control = widget.locator("#switches")
    expect(control).to_have_text("3")
    control.click()
    expect(control).to_have_text("4")
    page.get_by_role("button", name="下一页", exact=True).click()
    expect(frame.get_by_test_id("scene-title")).to_have_text("第 3 幕")
    assert len(adapter.calls) == 11 and len(adapter.handout_calls) == 1
    print("PASS table literals and decimal notation, safe HTML, target/state diagnostics, same-ID repair, student simulation and reload.", flush=True)


def replay_long_course(page, args, adapter, url):
    from playwright.sync_api import expect

    def button(name):
        return page.get_by_role("button", name=name, exact=True)

    page.goto(url)
    expect(page.get_by_role("checkbox", name="操作练习")).to_have_count(0)
    expect(page.get_by_text("当前服务未开放", exact=True)).to_have_count(0)
    page.get_by_label("这次学习的目标").fill("用二十幕学习任务排队与恢复顺序。")
    with page.expect_response(lambda r: r.url.endswith("/om-course-jobs")
                              and r.request.method == "POST") as created:
        page.locator(".goal-composer").get_by_role("button", name="进入课堂", exact=True).click()
    receipt = created.value.json()
    assert receipt["task_engine_mode"] is False
    assert receipt["scheduler_version"] == 2 and receipt["progress"]["call_limit"] is None
    header = page.locator(".progressive-header")
    expect(header).to_contain_text("已完成 1 / 20 幕", timeout=25000)
    page.reload()
    frame = page.frame_locator("iframe.course-classroom-player")
    expect(frame.get_by_text("任务进度 01", exact=True)).to_be_visible()
    adapter.gates[0].set()
    expect(header).to_contain_text("课堂已就绪", timeout=90000)
    for number in range(2, 21):
        button("下一页").click()
        expect(frame.get_by_text(f"任务进度 {number:02}", exact=True)).to_be_visible()
    expect(button("下一页")).to_be_disabled()
    button("课程讲义").click()
    expect(button("重试讲义")).to_be_enabled(timeout=15000)
    adapter.handout_failure = False
    button("重试讲义").click()
    expect(page.get_by_role("button", name="二、详细案例")).to_be_visible(timeout=15000)
    button("返回课堂").click()
    expect(page.get_by_test_id("counter")).to_have_text("20 / 20")
    page.reload()
    expect(frame.get_by_text("任务进度 20", exact=True)).to_be_visible()
    button("返回我的学习").click()
    page.locator(f'.course-card[data-course-id="{receipt["course_id"]}"]').click()
    expect(frame.get_by_text("任务进度 20", exact=True)).to_be_visible()
    verify_reopened_course(
        page, receipt, 20, sum(adapter.visits.values()) + len(adapter.handout_calls), handouts=2
    )
    page.screenshot(path=args.output / "last-20.png")


def run(args):
    sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "backend/tests")]
    from scripts import run_catalog_db_tests

    settings = run_catalog_db_tests.test_environment(
        args.database or f"edumind_catalog_p15_t020_fb_{uuid4().hex[:8]}"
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
    library = getattr(args, "library", False)
    if args.step:
        os.environ.update(
            EDUMIND_LOOPBACK_HTTP="1", EDUMIND_PUBLIC_ORIGIN=f"http://127.0.0.1:{args.web_port}",
        )
    if args.skills or args.long_course:
        os.environ["EDUMIND_OM_ENABLE_PROCEDURAL_SKILL"] = "1"
    os.chdir(ROOT / "backend")
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True)
    import uvicorn
    from playwright.sync_api import expect, sync_playwright
    from test_course_generation_jobs import GOAL, ReplayAdapter, configure_widget_repair
    from test_generated_classrooms import matrix_elements
    from app.main import app
    from app.core import provider_factory
    from app.services.provider_gateway import ProviderGateway, TextResult, TokenUsage

    if args.step:
        from app.core.database import create_database_engine
        from app.services.course_runtime import activate_dispatch
        from sqlalchemy.ext.asyncio import async_sessionmaker

        async def activate():
            engine = create_database_engine()
            try:
                async with async_sessionmaker(engine).begin() as db:
                    await activate_dispatch(db, drained=True)
            finally:
                await engine.dispose()

        asyncio.run(activate())

    first_line = "初始条件为进程模式。"
    teacher_line = "现在切换到线程，共享量为 64 KB，八个任务对应的示意总量为 2400 ns。"
    config_data = {
        "type": "simulation", "concept": "切换开销",
        "variables": [
            {"name": "shared", "label": "共享量", "min": 0, "max": 64,
             "default": 4, "unit": "KB"},
            {"name": "mode", "label": "模式", "default": "process", "options": [
                {"value": "process", "label": "进程"}, {"value": "thread", "label": "线程"},
            ]},
        ],
    }

    paragraphs = [r"正则表达式 \d+", 'C 示例 printf("Hello")。']

    class GatedAdapter(ReplayAdapter):
        def __init__(self):
            super().__init__()
            self.scene_types = ["slide", "slide", "interactive", "slide", "quiz"]
            self.simulation_html = (
                '<!doctype html><html><body><button id="switches">调整切换次数</button>'
                '<output id="count">0</output><input id="frequency" type="range" min="0" max="10" value="5">'
                '<script type="application/json" id="widget-config">'
                + json.dumps(config_data, ensure_ascii=False)
                + '</script><output id="conditions"></output><output id="total"></output>'
                '<script>let count=0;'
                'const values={shared:4, mode:"process"};'
                'function show(){document.querySelector("#conditions").textContent='
                'values.shared+" KB "+values.mode;document.querySelector("#total").textContent='
                '8*(values.mode==="thread"?300:1200)+" ns"}show();'
                'window.addEventListener("message",e=>{if(e.data.type==="SET_WIDGET_STATE"){'
                'Object.assign(values,e.data.state);show()}});'
                'document.getElementById("switches").onclick=()=>'
                'document.getElementById("count").textContent=++count;</script></body></html>'
            )
            self.replay_attempt = 0
            self.gates = [threading.Event() for _ in range(11)]

        async def generate_text(self, request):
            if "edumind.course-handout.v1" in request.messages[0].content:
                answer = await super().generate_text(request)
                if "interactive" not in self.scene_types:
                    self.replay_attempt += 1
                    draft = json.loads(answer.text)
                    draft["core"][0]["paragraphs"] = paragraphs
                    raw = json.dumps(draft, ensure_ascii=False)
                    if self.replay_attempt == 1:
                        text = raw.replace(r"\\d+", r"\d+")
                    elif self.replay_attempt == 2:
                        text = "初稿：" + answer.text + "\n另一份：\n```json\n" + raw + "\n```"
                    else:
                        text = "讲义如下：\n```json\n" + raw[:-1] + ",}\n```"
                    return replace(answer, text=text)
                draft = json.loads(answer.text)
                draft["cases"].append({"outlineId": draft["core"][0]["outlineIds"][2],
                                       "question": "演示用了哪些参数？"})
                return replace(answer, text=json.dumps(draft))
            gate = self.gates[len(self.calls)]
            while not gate.is_set():
                await asyncio.sleep(0.02)
            answer = await super().generate_text(request)
            if self.scene_types == ["slide", "slide", "interactive", "slide", "quiz"]:
                if args.element_compatibility and request.messages[0].content.startswith("# Slide Content Generator"):
                    data = json.loads(answer.text)
                    order = (len(self.calls)) // 2
                    if order == 4:
                        data["elements"].extend(matrix_elements())
                    elif order == 2:
                        data["elements"].extend([
                            {"id": "chart", "type": "chart", "left": 50, "top": 130,
                             "width": 460, "height": 300, "chartType": "bar",
                             "data": {"labels": ["A", "B", "C"], "legends": ["Available"],
                                      "series": [[3, 3, 2]]}, "themeColors": ["#354ab7"]},
                            {"id": "shape", "type": "shape", "left": 550, "top": 130,
                             "width": 160, "height": 70, "fill": "#dbeafe", "path": "M0 0H200V100H0Z",
                             "viewBox": [200, 100], "text": {"content": "<p>资源</p>",
                                                             "defaultFontName": "Arial", "defaultColor": "#123"}},
                            {"id": "line", "type": "line", "left": 550, "top": 230, "width": 3,
                             "start": [0, 0], "end": [100, 0], "color": "#333", "style": "solid",
                             "points": ["", "arrow"]},
                            {"id": "formula", "type": "latex", "left": 550, "top": 260, "width": 300,
                             "height": 60, "latex": "7-0=7", "color": "#123"},
                            {"id": "code", "type": "code", "left": 550, "top": 340, "width": 330,
                             "height": 90, "language": "c", "lines": [{"id": "l1", "content": "int need = 7;"}]},
                            {"id": "image", "type": "image", "left": 900, "top": 160, "width": 30,
                             "height": 30, "fixedRatio": True,
                             "src": "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"},
                        ])
                    return replace(answer, text=json.dumps(data, ensure_ascii=False))
                if args.element_compatibility and len(self.calls) == 9:
                    user = request.messages[1].content
                    target = re.search(r'- id: "([^"]+)", type: "table"', user)
                    assert target
                    data = json.loads(answer.text)
                    data[0]["params"]["elementId"] = target.group(1)
                    return replace(answer, text=json.dumps(data))
            if request.messages[0].content.startswith("# Interactive Scene Action Generator"):
                def change(**state):
                    return {"type": "action", "name": "widget_setState",
                            "params": {"state": state}}
                return replace(answer, text=json.dumps([
                    {"type": "text", "content": first_line}, change(shared=64),
                    change(mode="thread"), {"type": "text", "content": teacher_line},
                    change(shared=4, mode="process"), {"type": "text", "content": "演示结束。"},
                ]))
            return answer

    source = json.loads(args.checkpoint_source.read_text()) if args.checkpoint_source else None

    class CheckpointAdapter:
        def __init__(self):
            self.calls = []
            self.responses = json.loads(args.checkpoint_suffix.read_text()) if args.checkpoint_suffix else []

        async def generate_text(self, request):
            n = len(self.calls)
            repair = args.checkpoint_mode == "repair"
            item = self.responses[n - 2 if repair and n >= 2 else n]
            system, user = request.messages
            assert system.content.startswith(item["system_prefix"])
            if repair and n == 2:
                assert "TABLE_MISSING_COLUMNS" in user.content
            else:
                assert "Repair this scene" not in user.content
            response = deepcopy(item["response"])
            if repair and n == 0:
                response["elements"][0]["data"][1].pop()
            if item.get("target_first"):
                target = re.search(r'- id: "([^"]+)", type: "table"', user.content)
                assert target
                response[0]["params"]["elementId"] = target.group(1)
            self.calls.append(item["system_prefix"])
            return TextResult(json.dumps(response, ensure_ascii=False), "fixed", TokenUsage(13, 7))

    if args.long_course:
        from test_course_prefetch import OrderedReplay

        adapter = OrderedReplay(20)
        adapter.handout_failure = True
        adapter.gates = [threading.Event()]

        async def wait_for_first_read(stage, order, payload):
            if (stage, order) == ("content", 2):
                while not adapter.gates[0].is_set():
                    await asyncio.sleep(0.02)
            return payload

        adapter.on_request = wait_for_first_read
    elif library:
        from library_generation import LibraryAdapter
        from native_skills import SkillAdapter
        from scripts.live_demo_courses import loopback_audit
        sys.addaudithook(loopback_audit)
        adapter = SkillAdapter() if args.skills else LibraryAdapter()
    elif args.skills:
        import native_skills
        adapter = native_skills.SkillAdapter()
    elif args.three:
        import native_three
        adapter = native_three.ThreeAdapter()
    elif args.games:
        import native_games
        adapter = native_games.GameAdapter()
    elif args.code_labs:
        import code_labs
        adapter = code_labs.CodeAdapter()
    elif args.diagrams:
        import native_diagrams
        adapter = native_diagrams.DiagramAdapter()
    elif args.widget_repair:
        adapter = ReplayAdapter()
        configure_widget_repair(adapter)
    else:
        adapter = CheckpointAdapter() if source else GatedAdapter()
    if args.step and (args.diagrams or args.games):
        adapter.invalid = False
    if args.step:
        from pytest import MonkeyPatch
        from test_course_output import configure

        configure(MonkeyPatch(), adapter, window=9000)
    else:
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
        with sync_playwright() as playwright, playwright.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"] if args.three else []) as browser:
            page = browser.new_page(viewport={"width": 1440, "height": 940})
            page.set_default_timeout(10000)
            if args.step and not library:
                from account_workspace import open_account

                page.goto(url)
                open_account(page, "注册", "Step" + uuid4().hex[:8], "isolated step fixture")
                page.add_init_script("""(() => {
                    const original = window.fetch.bind(window);
                    window.fetch = (input, init = {}) => {
                        if (typeof input !== 'string' || !input.startsWith('/api/om-course-jobs')) {
                            return original(input, init);
                        }
                        if (input === '/api/om-course-jobs' && init.method === 'POST') {
                            return original(input, init);
                        }
                        const headers = new Headers(init.headers);
                        headers.set('X-Course-Protocol', '2');
                        return original(input, {...init, headers});
                    };
                })()""")
            if library:
                from library_generation import verify
                verify(page, args, adapter, url)
                return
            if args.skills:
                native_skills.replay(page, args, adapter, url)
                return
            if args.long_course:
                replay_long_course(page, args, adapter, url)
                return
            if args.three:
                native_three.replay(page, args, adapter, url)
                return
            if args.games:
                native_games.replay(page, args, adapter, url)
                return
            if args.code_labs:
                code_labs.replay(page, args, adapter, url)
                return
            if args.diagrams:
                native_diagrams.replay(page, args, adapter, url)
                return
            if args.widget_repair:
                replay_widget_repair(page, args, adapter, url)
                return
            if source:
                replay_checkpoint(page, args, adapter, url, source)
                return
            page.goto(url)
            expect(page.get_by_role("checkbox", name="操作练习")).to_have_count(0)
            expect(page.get_by_text("当前服务未开放", exact=True)).to_have_count(0)
            page.get_by_label("这次学习的目标").fill(GOAL)
            with page.expect_response(lambda r: r.url.endswith("/api/om-course-jobs") and r.request.method == "POST") as created:
                page.locator(".goal-composer").get_by_role("button", name="进入课堂", exact=True).click()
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
            toolbar = page.locator(".progressive-navigation")
            play = toolbar.get_by_test_id("play-toggle")
            captions = toolbar.get_by_test_id("captions-toggle")
            previous_page = toolbar.get_by_test_id("previous")
            next_page = toolbar.get_by_test_id("next")
            fullscreen_button = toolbar.get_by_role("button", name="全屏", exact=True)
            expect(play).to_be_disabled()
            fullscreen_button.click()
            page.wait_for_function("document.fullscreenElement?.matches('.progressive-classroom')")
            page.evaluate("document.fullscreenElement.dataset.instance = 'classroom'")

            def check_fullscreen():
                assert page.evaluate("document.fullscreenElement?.dataset.instance") == "classroom"
                expect(toolbar.get_by_role("button", name="退出全屏")).to_be_visible()
                controls = toolbar.locator("button")
                expect(controls).to_have_count(6)
                boxes = [button.bounding_box() for button in controls.all()]
                assert all(box and box["y"] + box["height"] <= page.viewport_size["height"] for box in boxes)
                assert max(box["y"] + box["height"] / 2 for box in boxes) - min(
                    box["y"] + box["height"] / 2 for box in boxes
                ) <= 1

            for gate in adapter.gates[1:3]:
                gate.set()
            expect(page.get_by_text("已完成 1 / 5 幕", exact=False)).to_be_visible()
            frame = page.frame_locator("iframe.course-classroom-player")
            expect(frame.get_by_text("7 → 4 → NULL", exact=True)).to_be_visible()
            expect(frame.locator("footer")).to_be_hidden()
            expect(frame.get_by_role("button", name="全屏", exact=True)).to_have_count(0)
            check_fullscreen()
            play.click()
            expect(play).to_have_attribute("data-mode", "playing")
            page.screenshot(path=args.output / "first-scene.png")
            assert len(adapter.calls) == 3
            print("PASS direct classroom, pending outline, all planned scenes, first scene playing before completion.", flush=True)
            # Observe the same document and natural speech while the next scene arrives.
            frame.locator("body").evaluate("node => node.dataset.instance = 'first'")
            for gate in adapter.gates[3:5]:
                gate.set()
            expect(page.get_by_text("已完成 2 / 5 幕", exact=False)).to_be_visible()
            expect(frame.locator("body")).to_have_attribute("data-instance", "first")
            expect(play).to_have_attribute("data-mode", "playing")
            play.click()
            expect(play).to_have_attribute("data-mode", "paused")
            captions.click()
            expect(captions).to_have_attribute("aria-pressed", "false")
            for gate in adapter.gates[5:7]:
                gate.set()
            expect(page.get_by_text("已完成 3 / 5 幕", exact=False)).to_be_visible()
            expect(frame.locator("body")).to_have_attribute("data-instance", "first")
            expect(play).to_have_attribute("data-mode", "paused")
            check_fullscreen()
            page.screenshot(path=args.output / "paused-append.png")
            play.click()
            expect(frame.get_by_test_id("scene-title")).to_have_text("第 2 幕", timeout=15000)
            expect(play).to_have_attribute("data-mode", "playing")
            if args.element_compatibility:
                play.click()
                expect(play).to_have_attribute("data-mode", "paused")
                expect(frame.locator(".base-element-chart [data-chart-state=ready] svg").first).to_be_visible()
                chart = frame.locator(".base-element-chart svg")
                texts = chart.locator("text").all_text_contents()
                assert texts[-6:] == ["A", "B", "C", "3", "3", "2"], texts
                for kind in ("shape", "line", "latex", "image"):
                    expect(frame.locator(".base-element-" + kind)).to_be_visible()
                expect(frame.locator(".base-element-code")).to_contain_text("int need = 7;")
                expect(frame.get_by_text("资源", exact=True)).to_be_visible()
                page.screenshot(path=args.output / "chart-and-elements.png")
                play.click()
            expect(captions).to_have_attribute("aria-pressed", "false")
            expect(frame.get_by_test_id("caption-bar")).to_have_count(0)
            captions.click()
            expect(captions).to_have_attribute("aria-pressed", "true")
            check_fullscreen()
            expect(frame.get_by_test_id("scene-title")).to_have_text("第 3 幕", timeout=15000)
            check_fullscreen()
            widget = frame.frame_locator("iframe")
            widget.locator("#switches").click()
            expect(widget.locator("#count")).to_have_text("1")
            for gate in adapter.gates[7:9]:
                gate.set()
            expect(page.get_by_text("已完成 4 / 5 幕", exact=False)).to_be_visible()
            expect(widget.locator("#count")).to_have_text("1")
            widget.locator("#switches").click()
            expect(widget.locator("#count")).to_have_text("2")
            widget.locator("#frequency").press("ArrowRight")
            expect(widget.locator("#frequency")).to_have_value("6")
            expect(frame.get_by_test_id("scene-title")).to_have_text("第 3 幕")
            toolbar.get_by_role("button", name="场景", exact=True).click()
            expect(directory.get_by_role("button")).to_have_count(5)
            expect(directory.get_by_role("button").nth(2)).to_have_attribute("aria-current", "step")
            page.screenshot(path=args.output / "fullscreen-directory.png")
            widget.locator("#switches").click()
            expect(directory).to_have_count(0)
            expect(widget.locator("#count")).to_have_text("3")
            page.screenshot(path=args.output / "simulation-append.png")
            # A key focused on the slide player is handled by the outer
            # classroom, while range-input keys stay in the simulation.
            frame.locator("main").click(position={"x": 4, "y": 4})
            page.keyboard.press("ArrowRight")
            expect(frame.get_by_test_id("scene-title")).to_have_text("第 4 幕")
            check_fullscreen()
            previous_page.click()
            expect(frame.get_by_test_id("scene-title")).to_have_text("第 3 幕")
            next_page.click()
            expect(frame.get_by_test_id("scene-title")).to_have_text("第 4 幕")
            page.keyboard.press("ArrowLeft")
            expect(frame.get_by_test_id("scene-title")).to_have_text("第 3 幕")
            toolbar.get_by_role("button", name="场景", exact=True).click()
            directory.get_by_role("button").nth(3).click()
            expect(frame.get_by_test_id("scene-title")).to_have_text("第 4 幕")
            expect(directory).to_be_visible()
            if args.element_compatibility:
                def check_matrix():
                    tables = frame.locator(".base-element-table table")
                    expect(tables).to_have_count(4)
                    expected = [[[str(c["text"]) for c in row] for row in element["data"]]
                                for element in matrix_elements()]
                    assert tables.evaluate_all("tables => tables.map(t => Array.from(t.rows, r => Array.from(r.cells,c=>c.innerText)))") == expected
                    page.screenshot(path=args.output / "matrix.png")
                    print("PASS matrix cell values and row order.", flush=True)
                check_matrix()
                projection = page.evaluate("""async id => (await fetch(
                    '/api/om-course-jobs/' + id + '/classroom')).json()""", course_id)
                scene = projection["classroom"]["scenes"][3]
                target = scene["actions"][0]["elementId"]
                assert next(e for e in scene["content"]["canvas"]["elements"] if e["id"] == target)["type"] == "table"
            # Close the directory without changing the scene.
            toolbar.get_by_role("button", name="场景", exact=True).click()
            frame.get_by_test_id("start-playback").click()
            expect(page.get_by_role("heading", name="第 5 幕", exact=True)).to_be_visible(timeout=15000)
            expect(page.locator(".preparing-scene")).to_contain_text("生成中")
            check_fullscreen()
            page.screenshot(path=args.output / "waiting-frontier.png")
            for gate in adapter.gates[9:]:
                gate.set()
            expect(page.get_by_text("已完成 5 / 5 幕", exact=False)).to_be_visible()
            expect(frame.get_by_test_id("scene-title")).to_have_text("第 5 幕")
            expect(frame.get_by_test_id("quiz-question")).to_have_count(1)
            expect(next_page).to_be_disabled()
            frame.get_by_text("next", exact=True).click()
            frame.get_by_test_id("quiz-submit").click()
            expect(frame.get_by_test_id("quiz-score")).to_contain_text("1 / 1")
            check_fullscreen()
            previous_page.click()
            expect(frame.get_by_test_id("scene-title")).to_have_text("第 4 幕")
            next_page.click()
            expect(frame.get_by_test_id("scene-title")).to_have_text("第 5 幕")
            check_fullscreen()
            toolbar.get_by_role("button", name="退出全屏").click()
            page.wait_for_function("!document.fullscreenElement")
            expect(frame.get_by_test_id("scene-title")).to_have_text("第 5 幕")
            page.screenshot(path=args.output / "ordinary-single-toolbar.png")
            assert len(adapter.calls) == 11
            expect(page).to_have_url(classroom_url)
            print("PASS single toolbar, continuous fullscreen across auto transitions and pending scenes, playback/captions, append, native range keyboard, directory, manual simulation/quiz navigation and fullscreen exit.", flush=True)

            previous_page.click()
            expect(frame.get_by_test_id("scene-title")).to_have_text("第 4 幕")
            play.click()
            caption = frame.get_by_test_id("caption")
            expect(caption).to_be_visible()
            sentence = caption.inner_text()
            page.get_by_role("button", name="课程讲义").click()
            expect(play).to_have_attribute("data-mode", "paused")
            page.get_by_role("button", name="二、详细案例").click()
            page.get_by_role("button", name="查看第 1 幕", exact=False).click()
            preview = page.get_by_role("dialog").frame_locator("iframe")
            expect(preview.get_by_test_id("scene-title")).to_contain_text("先接旧链")
            page.get_by_role("button", name="返回讲义").click()
            page.screenshot(path=args.output / "case.png")
            page.reload()
            expect(page.get_by_role("button", name="二、详细案例")).to_have_attribute(
                "aria-current", "location")
            page.get_by_role("button", name="返回课堂").click()
            expect(frame.get_by_test_id("scene-title")).to_have_text("第 4 幕")
            expect(play).to_have_attribute("data-mode", "paused")
            expect(caption).to_have_text(sentence)
            assert len(adapter.handout_calls) == 1 and len(adapter.calls) == 11
            print("PASS independent preview, reading reload and paused speech restore.", flush=True)

            previous_page.click()
            expect(frame.get_by_test_id("scene-title")).to_have_text("第 3 幕")
            if play.get_attribute("data-mode") != "playing":
                play.click()
            expect(caption).to_have_text(teacher_line, timeout=15000)
            page.wait_for_timeout(650)
            play.click()

            def check_simulation():
                expect(play).to_have_attribute("data-mode", "paused")
                expect(caption).to_have_text(teacher_line)
                expect(widget.locator("#conditions")).to_have_text("64 KB thread")
                expect(widget.locator("#total")).to_have_text("2400 ns")
                return page.evaluate("""() => {
                    const key = Object.keys(localStorage).find(k => k.endsWith(
                        ':speech:head-insertion-3'));
                    return JSON.parse(localStorage.getItem(key));
                }""")

            bookmark = check_simulation()
            assert widget.locator("body").evaluate("""async () => {
                const denied = await fetch('/widget-probe').then(() => false, () => true);
                let worker = false;
                try {
                    const w = new Worker(URL.createObjectURL(new Blob(['postMessage(1)'])));
                    worker = await new Promise(resolve => {
                        w.onmessage = () => resolve(true);
                        w.onerror = () => resolve(false);
                        setTimeout(() => resolve(false), 300);
                    });
                    w.terminate();
                } catch {}
                return denied && !worker && origin === 'null' && !window.RTCPeerConnection;
            }""")
            old_instance = widget.owner.get_attribute("data-instance")
            assert old_instance
            assert bookmark["elapsed"] >= 500
            page.get_by_role("button", name="课程讲义").click()
            page.get_by_role("button", name="二、详细案例").click()
            example = page.locator('[data-anchor="case-head-insertion-3"]')
            expect(example).to_contain_text("初始条件：共享量 4 KB，模式 进程")
            expect(example).to_contain_text("教师演示 1：共享量 64 KB，模式 进程")
            expect(example).to_contain_text("教师演示 2：共享量 64 KB，模式 线程")
            expect(example).to_contain_text("没有可核对的结构化计算结果")
            expect(example).not_to_contain_text("2400 ns")
            page.screenshot(path=args.output / "native-case.png")
            page.add_init_script("""window.addEventListener('message', e => {
                if(e.data?.type==='edumind:speech') (window.lines ??= []).push(e.data.id);
            })""")
            page.reload()
            expect(page.locator(".handout")).to_be_visible()
            page.get_by_role("button", name="返回课堂").click()
            for step in ("reload", "reopen"):
                if step == "reopen":
                    page.goto(url)
                    page.goto(classroom_url)
                assert check_simulation() == bookmark
                page.wait_for_function("window.lines?.length > 0")
                assert widget.owner.get_attribute("data-instance") != old_instance
                widget.owner.evaluate("""(frame, instance) => {
                    frame.contentWindow.postMessage({instance,sequence:2,
                        type:'SET_WIDGET_STATE',state:{shared:4,mode:'process'},
                        widgetSceneId:JSON.parse(document.getElementById(
                            'openmaic-classroom').textContent).scenes[0].id}, '*');
                }""", old_instance)
                page.wait_for_timeout(100)
                check_simulation()
                assert set(page.evaluate("window.lines")) == {bookmark["id"]}
                page.screenshot(path=args.output / f"native-{step}.png")
            if args.element_compatibility:
                next_page.click()
                expect(frame.get_by_test_id("scene-title")).to_have_text("第 4 幕")
                page.reload()
                check_matrix()
            assert len(adapter.handout_calls) == 1 and len(adapter.calls) == 11
            print("PASS native teacher steps, caption, paused offset, parameters and total after reload and reopen.", flush=True)
            if args.step:
                verify_reopened_course(page, created.value.json(), 5, len(adapter.calls) + 1)
                return

            # Induce a genuine rejected scene on a new job, rather than only
            # seeding an already-failed checkpoint.
            adapter.calls.clear()
            adapter.scene_types = ["slide", "slide", "quiz"]
            adapter.fail_at = 2
            adapter.failure = "missing-columns"
            page.get_by_role("button", name="返回我的学习").click()
            page.get_by_label("这次学习的目标").fill(GOAL + "（失败续做）")
            with page.expect_response(lambda r: r.url.endswith("/api/om-course-jobs") and r.request.method == "POST") as failed_created:
                page.locator(".goal-composer").get_by_role("button", name="进入课堂", exact=True).click()
            failed_id = failed_created.value.json()["course_id"]
            failed_url = f"{url}/courses/{failed_id}/classroom"
            expect(page).to_have_url(failed_url)
            expect(page.get_by_role("alert").filter(has_text="第 2 幕")).to_be_visible()
            expect(page.get_by_text("已完成 1 / 3 幕", exact=False)).to_be_visible()

            def read_job():
                return page.evaluate("""async id=>{
                    const r=await fetch('/api/om-course-jobs/'+id+'/classroom');
                    if(!r.ok) throw Error('read failed');
                    return r.json();
                }""", failed_id)

            failed = read_job()
            assert failed["job"]["error_code"] == "ARTIFACT_REJECTED"
            assert failed["job"]["diagnostic"]["reason"] == "TABLE_MISSING_COLUMNS"
            expect(page.get_by_role("alert").filter(has_text="表格行缺少单元格")).to_be_visible()
            assert len(adapter.calls) == failed["job"]["progress"]["calls_used"] == 5
            expect(frame.get_by_text("7 → 4 → NULL", exact=True)).to_be_visible()
            page.get_by_role("button", name="下一页", exact=True).click()
            expect(page.locator(".preparing-scene")).to_contain_text("生成失败")
            page.reload()
            expect(page.locator(".preparing-scene")).to_contain_text("第 2 幕")
            page.get_by_role("button", name="返回我的学习").click()
            records = page.locator(f'.course-card[data-course-id="{failed_id}"]')
            expect(records).to_contain_text("生成失败")
            expect(records).not_to_contain_text(re.compile("额度|字节|ARTIFACT_REJECTED|TABLE_MISSING_COLUMNS"))
            page.locator(f'.course-card[data-course-id="{failed_id}"]').click()
            expect(page).to_have_url(failed_url)
            expect(page.locator(".generation-notice")).to_contain_text("表格行缺少单元格")
            expect(page.locator(".preparing-scene")).to_contain_text("第 2 幕")
            page.screenshot(path=args.output / "failed-reopened.png")

            adapter.failure = ""
            repair_start = len(adapter.scene_prompts)
            adapter.call_offset = -2
            with page.expect_response(lambda r: r.url.endswith("/"+failed_id+"/resume")) as continued:
                page.get_by_role("button", name="继续生成", exact=True).click()
            assert continued.value.status == 202
            headers = continued.value.request.headers
            # Replay the exact resume receipt; a repeated request must not enqueue
            # another execution, even if the worker has finished in the meantime.
            replay = page.evaluate("""async ({id, key, csrf})=>{
                const r=await fetch('/api/om-course-jobs/'+id+'/resume', {
                    method:'POST',headers:{'Idempotency-Key':key,'X-CSRF-Token':csrf}
                });
                return r.status;
            }""", {"id": failed_id, "key": headers["idempotency-key"], "csrf": headers["x-csrf-token"]})
            assert replay == 200
            expect(page.locator(".progressive-header")).to_contain_text("课堂已就绪")
            result = read_job()
            assert result["job"]["job_id"] == failed["job"]["job_id"]
            assert result["classroom"]["scenes"][:1] == failed["classroom"]["scenes"]
            assert result["job"]["progress"]["calls_used"] == len(adapter.calls) == 9
            repaired = adapter.scene_prompts[repair_start:]
            assert "TABLE_MISSING_COLUMNS" in repaired[0][1]
            assert all("Repair this scene" not in user for _, user in repaired[1:])
            assert result["job"]["diagnostic"] is None
            expect(frame.get_by_test_id("scene-title")).to_have_text("第 2 幕")
            page.reload()
            expect(frame.get_by_test_id("scene-title")).to_have_text("第 2 幕")
            other = browser.new_page()
            try:
                other.goto(url)
                other.wait_for_load_state("networkidle")
                other.goto(failed_url)
                expect(other.get_by_role("alert")).to_contain_text("无权访问")
            finally:
                other.close()
            print("PASS actual middle-scene failure, same-ID resume and repeated receipt, position restore, owner isolation.", flush=True)
            page.get_by_role("button", name="课程讲义").click()
            retry = page.get_by_role("button", name="重试讲义")

            def saved_handout():
                return page.evaluate("""async id => (await fetch(
                    '/api/om-course-jobs/' + id + '/handout')).json()""", failed_id)

            for count, (code, message) in enumerate([
                ("JSON_REPAIR", "讲义格式有误"),
                ("JSON_PARSE", "没有识别出可读取的讲义"),
            ], start=1):
                expect(page.get_by_text(message, exact=False)).to_be_visible()
                page.reload()
                expect(page.get_by_text(message, exact=False)).to_be_visible()
                expect(page.locator(".handout article")).to_have_count(0)
                saved = saved_handout()
                assert saved["status"] == "failed" and saved["error"] == code
                expect(page.locator("body")).not_to_contain_text(re.compile(f"额度|字节|{code}"))
                assert saved["draft"] is None
                assert saved["calls_used"] == adapter.replay_attempt == count
                page.screenshot(path=args.output / f"{code}.png")
                retry.click()
            expect(page.locator(".handout article")).to_contain_text(paragraphs[0])
            page.reload()
            for paragraph in paragraphs:
                expect(page.locator(".handout article")).to_contain_text(paragraph)
            saved = saved_handout()
            assert saved["status"] == "ready" and saved["course_id"] == failed_id
            assert saved["draft"]["core"][0]["paragraphs"] == paragraphs
            assert saved["calls_used"] == adapter.replay_attempt == 3
            assert len(adapter.calls) == 9
            print("PASS persisted rejection, manual retries and lossless handout.", flush=True)
    finally:
        for gate in getattr(adapter, "gates", []):
            gate.set()
        server.should_exit = True
        thread.join(8)
        web.terminate()
        web.wait(timeout=8)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint-source", type=Path)
    parser.add_argument("--checkpoint-suffix", type=Path)
    parser.add_argument("--checkpoint-mode", choices=["historical", "sufficient", "repair"], default="historical")
    parser.add_argument("--element-compatibility", action="store_true")
    parser.add_argument("--library", action="store_true")
    parser.add_argument("--skills", action="store_true")
    parser.add_argument("--three", action="store_true")
    parser.add_argument("--games", action="store_true")
    parser.add_argument("--code-labs", action="store_true")
    parser.add_argument("--diagrams", action="store_true")
    parser.add_argument("--widget-repair", action="store_true")
    parser.add_argument("--step", action="store_true", help="Replay on the managed step scheduler")
    parser.add_argument("--long-course", action="store_true", help="Replay the 20-scene step course")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--database", help="Name of the isolated catalog test database")
    parser.add_argument("--api-port", type=int, default=8430)
    parser.add_argument("--web-port", type=int, default=5330)
    args = parser.parse_args()
    if args.library and (not args.step or any((args.games, args.diagrams, args.long_course,
                                            args.code_labs, args.three, args.widget_repair))):
        parser.error("--library requires --step and its own fixed adapter")
    if args.step and (args.checkpoint_source or args.widget_repair):
        parser.error("Use the separate history and per-step repair tests for these legacy fixtures.")
    if args.long_course and not args.step:
        parser.error("--long-course requires --step")
    args.output = args.output.resolve()
    run(args)
