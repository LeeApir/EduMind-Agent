"""Original OpenMAIC checkpoint replay through the product app and Chromium."""

import argparse
import asyncio
import hashlib
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import ProxyHandler, build_opener
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[3]
JOBS = "/api/om-course-jobs"
SIMULATION_GOAL = "通过互动仿真观察混沌摆如何随驱动振幅变化。"
SIMULATION_TITLE = "混沌摆：调整驱动振幅"
EXACT_SHA256 = {
    "01-outline.txt": "408e428d6fc047b0477fd861fb2c007d464a5d54dbec6b2663a419780ce21aa9",
    "checkpoints.json": "231a0e8ef5e3ca830691adff7c87cd003885a3a0ca938929e2d1a70cefb76068",
    "receipt.json": "047a4d718a771563695f3b392108f4b37664e79cca081548c4a9015c991b5fa8",
}
C_SOURCE = """#include <stdio.h>
#include <stdlib.h>

typedef struct Node { int data; struct Node *next; } Node;

int push_front(Node **head, int value) {
    Node *node = malloc(sizeof *node);
    if (!node) return 0;
    node->data = value;
    node->next = *head;
    *head = node;
    return 1;
}

void print_list(const Node *head) {
    for (; head; head = head->next) printf("%d -> ", head->data);
    puts("NULL");
}

void free_list(Node *head) {
    while (head) {
        Node *next = head->next;
        free(head);
        head = next;
    }
}

int main(void) {
    Node *head = NULL;
    if (!push_front(&head, 4) || !push_front(&head, 7)) {
        free_list(head);
        return EXIT_FAILURE;
    }
    print_list(head);
    free_list(head);
    return EXIT_SUCCESS;
}"""
EXPECTED = [
    ("scene-content", 4),
    ("scene-actions", 4),
    ("scene-content", 5),
    ("scene-actions", 5),
    ("scene-content", 6),
    ("scene-actions", 6),
]


def originals(source):
    data = {}
    for filename, checksum in EXACT_SHA256.items():
        raw = (source / filename).read_bytes()
        if hashlib.sha256(raw).hexdigest() != checksum:
            raise ValueError(f"Original fixture mismatch: {filename}")
        data[filename] = json.loads(raw)
    receipt = data["receipt.json"]
    progress = data["checkpoints.json"]
    raw_plan = data["01-outline.txt"]
    for draft, outline in zip(progress["plan"]["outlines"], raw_plan["outlines"], strict=True):
        assert draft == {key: outline[key] for key in ("id", "order", "title", "type")}
        if outline["type"] == "interactive":
            draft.update(
                widget_type=outline["widgetType"],
                widget_language=outline["widgetOutline"]["language"],
            )
    assert progress["plan"]["title"] == raw_plan["courseTitle"]
    assert progress["plan"]["language_directive"] == raw_plan["languageDirective"]
    assert progress["calls_used"] == 7 and progress["call_limit"] == 9
    assert progress["scene_order"] == 4 and len(progress["scenes"]) == 3
    progress["plan"].update(generation_outlines=raw_plan["outlines"], issues=[])
    # Keep the original quota in the frozen source and allow six fixed replies in this copy.
    progress["call_limit"] = 13
    return receipt, progress


def blob(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def verify_reopened_course(page, receipt, scenes, callbacks, rejected_calls=0, *, handouts=1):
    """Match the reloaded classroom and its shared ledger to the creation receipt."""
    cid = receipt["course_id"]
    assert page.url.endswith(f"/courses/{cid}/classroom")
    saved = page.evaluate(
        """async id => (await fetch('/api/om-course-jobs/' + id + '/classroom',
        {headers:{'X-Course-Protocol':'2'}})).json()""", cid
    )
    job = saved["job"]
    assert job["course_id"] == cid and job["job_id"] == receipt["job_id"]
    assert len(saved["classroom"]["scenes"]) == len(saved["classroom"]["outlines"]) == scenes
    assert [scene["order"] for scene in saved["classroom"]["scenes"]] == list(range(1, scenes + 1))
    expected = 1 + 2 * scenes + rejected_calls
    if job["scheduler_version"] == 2:
        assert job["policy"] == "step" and job["budget"] is None
        assert job["progress"]["calls_used"] == expected
        handout_calls = page.evaluate(
            """async id => (await fetch('/api/om-course-jobs/' + id + '/handout',
            {headers:{'X-Course-Protocol':'2'}})).json().then(h=>h.calls_used)""", cid
        )
    else:
        assert job["budget"]["classroom_calls"] == expected
        handout_calls = job["budget"]["handout_calls"]
    assert handout_calls == handouts and callbacks == expected + handout_calls
    print(f"PASS {cid}: {scenes} scenes, {callbacks} fixed callbacks, same job", flush=True)


def ready(url):
    opener = build_opener(ProxyHandler({}))
    until = time.monotonic() + 20
    while time.monotonic() < until:
        try:
            with opener.open(url, timeout=1) as response:
                if response.status == 200:
                    return
        except OSError:
            time.sleep(0.15)
    raise RuntimeError(f"Not ready: {url}")


def model_response(number, system, user, plan, previous):
    stage, order = EXPECTED[number]
    title = plan[order - 1]["title"]
    assert title in user
    if order == 4 and stage == "scene-content":
        assert system.startswith("# Code Playground Widget Generator")
        return "<!doctype html><html><body>Pointer exercise</body></html>"
    if order == 4:
        assert system.startswith("# Interactive Scene Action Generator")
        assert "assign-next" in user and "assign-head" in user
        assert previous[-1][-150:] in user
        result = [
            {"type": "action", "name": "widget_highlight", "params": {"target": "#assign-next"}},
            {"type": "text", "content": "先试一试把新节点接到旧表头。"},
        ]
    elif order == 5 and stage == "scene-content":
        assert system.startswith("# Slide Content Generator")
        result = {
            "elements": [
                {
                    "type": "text",
                    "left": 45,
                    "top": 20,
                    "width": 910,
                    "height": 52,
                    "content": "<p><strong>完整 C 示例与最终链表　7 → 4 → NULL</strong></p>",
                },
                {
                    "type": "code",
                    "left": 45,
                    "top": 82,
                    "width": 910,
                    "height": 438,
                    "language": "c",
                    "fileName": "head_insertion.c",
                    "fontSize": 15,
                    "lines": [
                        {"id": f"line-{index}", "content": line}
                        for index, line in enumerate(C_SOURCE.splitlines(), 1)
                    ],
                },
            ]
        }
    elif order == 5:
        assert system.startswith("# Slide Action Generator")
        assert "先试一试把新节点接到旧表头" in user
        result = [{"type": "text", "content": "这个完整程序插入两个节点，最后释放每个节点。"}]
    elif stage == "scene-content":
        assert system.startswith("# Quiz Content Generator")
        result = [
            {
                "id": "order",
                "type": "single",
                "question": "头插时应该先执行哪一行？",
                "options": ["node->next = head", "head = node"],
                "answer": ["A"],
                "points": 1,
            },
            {
                "id": "list",
                "type": "single",
                "question": "插入 4 和 7 后哪个是正确的链表？",
                "options": ["4 → 7 → NULL", "7 → 4 → NULL"],
                "answer": ["B"],
                "points": 1,
            },
            {
                "id": "why",
                "type": "short_answer",
                "question": "为什么不能先修改 head？",
                "analysis": "先修改 head 会丢失旧表头，随后把新节点的 next 指向自己。",
            },
        ]
    else:
        assert system.startswith("# Quiz Action Generator")
        assert "这个完整程序插入两个节点" in user
        result = [{"type": "text", "content": "完成这几题，检查你是否掌握了头插顺序。"}]
    return json.dumps(result, ensure_ascii=False)


async def seed(owner, source, database_url):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.models.course_generation_job import CourseGenerationJob

    receipt, progress = originals(source)
    engine = create_async_engine(database_url)
    try:
        async with async_sessionmaker(engine).begin() as db:
            db.add(
                CourseGenerationJob(
                    id=UUID(receipt["job_id"]),
                    user_id=UUID(owner),
                    course_id=UUID(receipt["course_id"]),
                    idempotency_key="frozen-om-head-insertion",
                    goal=receipt["goal"],
                    state="failed",
                    stage="scene-content",
                    failure_code="UNSUPPORTED_SCENE_TYPE",
                    progress=progress,
                )
            )
    finally:
        await engine.dispose()


def serve(args):
    import uvicorn

    from app.core import provider_factory
    from app.main import app
    from app.services.provider_gateway import ProviderGateway, TextResult

    _, progress = originals(args.source)
    previous = [a["text"] for a in progress["scenes"][-1]["actions"] if a["type"] == "speech"]
    transcript = args.output / "callbacks.jsonl"
    transcript.write_text("")
    sys.path.insert(0, str(ROOT / "backend/tests"))
    from test_course_generation_jobs import ReplayAdapter

    def native_simulation(system, user):
        if system.startswith("# Scene Outline Generator"):
            assert SIMULATION_GOAL in user
            return json.dumps({
                "courseTitle": "混沌摆",
                "languageDirective": "用中文讲解",
                "outlines": [{
                    "id": "pendulum", "title": SIMULATION_TITLE, "type": "interactive",
                    "widgetType": "simulation", "widgetOutline": {"concept": "混沌摆"},
                    "description": SIMULATION_GOAL, "keyPoints": ["调整振幅并启动绘图"],
                }],
            }, ensure_ascii=False)
        if system.startswith("# Simulation Widget Content Generator"):
            return args.simulation_html.read_bytes().decode("utf-8")
        assert system.startswith("# Interactive Scene Action Generator")
        assert "driveAmpSlider" in user and "plotCanvas" in user
        return json.dumps([{"type": "text", "content": "请调整旋钮，观察原课件的摆与相图。"}],
                          ensure_ascii=False)

    class FixedSuffix:
        def __init__(self):
            self.next = 0
            self.other = None
            self.simulation = False

        async def generate_text(self, request):
            system, user = (message.content for message in request.messages)
            if self.simulation or (
                args.simulation_html and system.startswith("# Scene Outline Generator")
                and SIMULATION_GOAL in user
            ):
                self.simulation = True
                return TextResult(native_simulation(system, user), "fixed-offline", None)
            if self.other is not None:
                return await self.other.generate_text(request)
            if system.startswith("# Scene Outline Generator"):
                adapter = ReplayAdapter()
                adapter.scene_types = (
                    ["slide"] if "（一幕）" in user else ["slide", "quiz", "slide", "slide"]
                )
                self.other = adapter
                return await adapter.generate_text(request)
            number = self.next
            response = model_response(
                number, system, user, progress["plan"]["generation_outlines"], previous
            )
            self.next += 1
            stage, order = EXPECTED[number]
            with transcript.open("a") as out:
                out.write(
                    json.dumps(
                        {
                            "stage": stage,
                            "order": order,
                            "prompt_bytes": len(system.encode()) + len(user.encode()),
                        }
                    )
                    + "\n"
                )
            return TextResult(response, "fixed-offline", None)

    provider_factory.build_default_provider_gateway = lambda: ProviderGateway(FixedSuffix())
    uvicorn.run(app, host="127.0.0.1", port=args.api_port)


def browser_native_simulation(page, base, read, args):
    from playwright.sync_api import expect

    page.goto(base)
    page.wait_for_load_state("networkidle")
    page.get_by_label("这次学习的目标").fill(SIMULATION_GOAL)
    with page.expect_response(
        lambda r: r.url.endswith(JOBS) and r.request.method == "POST"
    ) as submitted:
        page.get_by_role("button", name="生成我的课程", exact=True).click()
    assert submitted.value.status == 202
    course_id = submitted.value.json()["course_id"]
    expect(page.get_by_text("已完成 1 / 1 幕", exact=False)).to_be_visible()
    assert read(f"{JOBS}/{course_id}")[1]["progress"]["calls_used"] == 3
    status, saved = read(f"/api/free-courses/{course_id}")
    assert status == 200
    data = saved["om_classroom"]["scenes"][0]["content"]["data"]
    assert data["kind"] == "simulation_html"
    assert data["html"].encode() == args.simulation_html.read_bytes()

    classroom = f"{base}/courses/{course_id}/classroom"
    expect(page).to_have_url(classroom)
    frame = page.frame_locator("iframe.course-classroom-player")
    assert frame.owner.get_attribute("sandbox") == "allow-scripts"
    expect(frame.get_by_test_id("scene-title")).to_have_text(SIMULATION_TITLE)
    frame.get_by_test_id("start-playback").click()
    widget = frame.frame_locator("iframe")
    assert widget.owner.get_attribute("sandbox") == "allow-scripts"
    expect(widget.get_by_role("heading", name="Chaotic pendulum")).to_be_visible()
    assert widget.locator("#simulation-comparison, #widget-data").count() == 0
    expect(widget.locator("#driveAmpReadout")).to_have_text("0.50")
    widget.locator("#driveAmpSlider").press("End")
    expect(widget.locator("#driveAmpReadout")).to_have_text("2.00")
    canvas = widget.locator("#plotCanvas")
    initial_plot = canvas.evaluate("canvas => canvas.toDataURL()")
    start = widget.locator("#startButton")
    start.click()
    expect(start).to_have_value("Pause")
    widget.locator("body").evaluate("""initial => new Promise((resolve, reject) => {
        const deadline = performance.now() + 2000;
        function check() {
            if (document.querySelector('#plotCanvas').toDataURL() !== initial) resolve();
            else if (performance.now() >= deadline) reject(Error('The plot did not change'));
            else requestAnimationFrame(check);
        }
        requestAnimationFrame(check);
    })""", initial_plot)
    start.click()
    page.screenshot(path=args.output / "native-simulation.png")

    observed = []
    probe = f"{base}/widget-isolation-probe"
    page.route(probe, lambda route: (observed.append(route.request.url), route.abort()))
    assert widget.locator("body").evaluate("""async (body, url) => {
        const denies = action => {
            try { action(); return false; } catch (error) { return error.name === 'SecurityError'; }
        };
        const isolated = denies(() => parent.document.body) && denies(() => localStorage.length)
            && typeof RTCPeerConnection === 'undefined';
        const network = await fetch(url).then(() => true, () => false);
        return isolated && !network;
    }""", probe)
    assert not observed
    widget.locator("body").evaluate("""body => {
        window.addEventListener('message', event => {
            body.dataset.messageProbe = event.data.probe;
        });
        window.postMessage({widgetSceneId: 'wrong-source', probe: 'ignored'}, '*');
    }""")
    scene_id = saved["om_classroom"]["scenes"][0]["id"]
    widget.owner.evaluate("""(iframe, sceneId) => {
        iframe.contentWindow.postMessage({widgetSceneId: sceneId, probe: 'missing-instance'}, '*');
        iframe.contentWindow.postMessage({widgetSceneId: 'other-scene', probe: 'ignored'}, '*');
    }""", scene_id)
    page.wait_for_timeout(150)
    assert widget.locator("body").get_attribute("data-message-probe") is None
    with page.context.browser.new_context() as other:
        visitor = other.new_page()
        visitor.goto(base)
        statuses = visitor.evaluate("""async course => {
            let auth = await fetch('/api/auth/session');
            if (auth.status === 401) auth = await fetch('/api/auth/guest', {method: 'POST'});
            const courseResponse = await fetch('/api/free-courses/' + course);
            return [auth.ok, courseResponse.status];
        }""", course_id)
        assert statuses == [True, 404]
    page.reload()
    expect(page).to_have_url(classroom)
    frame.get_by_test_id("start-playback").click()
    expect(widget.locator("#driveAmpReadout")).to_have_text("0.50")
    widget.locator("#driveAmpSlider").press("ArrowRight")
    expect(widget.locator("#driveAmpReadout")).to_have_text("0.51")
    (args.output / "native-simulation.json").write_text(json.dumps({
        "course_id": course_id, "classroom": classroom,
        "fixture_sha256": hashlib.sha256(args.simulation_html.read_bytes()).hexdigest(), "calls": 3,
    }))
    print("PASS original HTML, private classroom, native slider and plot, isolation, and refresh.")


def browser(args, database_url):
    from playwright.sync_api import expect, sync_playwright

    base = f"http://127.0.0.1:{args.web_port}"
    receipt, initial = originals(args.source)
    cid = receipt["course_id"]
    outline = f"{base}/courses/{cid}/outline"
    classroom = f"{base}/courses/{cid}/classroom"
    with sync_playwright() as runtime, runtime.chromium.launch() as chrome:
        page = chrome.new_page(viewport={"width": 1440, "height": 960})
        page.set_default_timeout(12000)
        page.goto(base)
        page.wait_for_load_state("networkidle")
        owner = page.evaluate("""async () => {
          let response = await fetch('/api/auth/session');
          if (response.status === 401) response = await fetch('/api/auth/guest', {method: 'POST'});
          if (!response.ok) throw new Error(`Guest: ${response.status}`);
          return (await response.json()).user.id;
        }""")
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(lambda: asyncio.run(seed(owner, args.source, database_url))).result()

        def read(path):
            return page.evaluate(
                """async path => {
              const response = await fetch(path, {cache: 'no-store'});
              return [response.status, await response.json()];
            }""",
                path,
            )

        page.goto(outline)
        expect(page).to_have_url(classroom)
        expect(page.get_by_text("已完成 3 / 6 幕", exact=False)).to_be_visible()
        expect(page.get_by_role("alert")).to_contain_text("第 4 幕")
        page.screenshot(path=args.output / "before-resume.png")
        assert read(f"/api/free-courses/{cid}")[0] == 404
        prefix = read(f"{JOBS}/{cid}/classroom")[1]["classroom"]
        assert blob(prefix["scenes"]) == blob(initial["scenes"])
        frame = page.frame_locator("iframe.course-classroom-player")
        next_page = page.locator(".progressive-navigation").get_by_role("button", name="下一页")
        expect(frame.get_by_test_id("scene-title")).to_have_text(initial["scenes"][0]["title"])
        next_page.click()
        expect(frame.get_by_test_id("scene-title")).to_have_text(initial["scenes"][1]["title"])
        page.reload()
        expect(frame.get_by_test_id("scene-title")).to_have_text(initial["scenes"][1]["title"])
        page.get_by_role("button", name="返回我的学习").click()
        page.get_by_role("region", name="继续学习").get_by_role("button", name="再次打开").click()
        expect(page).to_have_url(classroom)
        expect(frame.get_by_test_id("scene-title")).to_have_text(initial["scenes"][1]["title"])
        with page.expect_response(lambda r: r.url.endswith(f"{JOBS}/{cid}/resume")) as resumed:
            page.get_by_role("button", name="继续生成", exact=True).click()
        assert resumed.value.status == 202
        queued = resumed.value.json()
        assert queued["course_id"] == cid and queued["job_id"] == receipt["job_id"]
        assert queued["progress"]["completed"] == 3 and queued["progress"]["calls_used"] == 7
        expect(page.locator(".progressive-header")).to_contain_text("课堂已就绪")
        expect(page.get_by_text("已完成 6 / 6 幕", exact=False)).to_be_visible()
        state = read(f"{JOBS}/{cid}")[1]
        assert (
            state["progress"]["calls_used"] == 13 and state["progress"]["usage_reported_calls"] == 7
        )
        calls = [
            json.loads(line) for line in (args.output / "callbacks.jsonl").read_text().splitlines()
        ]
        assert [(item["stage"], item["order"]) for item in calls] == EXPECTED
        prompt_bytes = sum(item["prompt_bytes"] for item in calls)
        assert initial["prompt_bytes"] + prompt_bytes <= initial["prompt_byte_limit"]
        print(f"Six fixed suffix requests used {prompt_bytes} prompt bytes.", flush=True)
        artifact = read(f"/api/free-courses/{cid}")[1]["om_classroom"]
        assert blob(artifact["scenes"][:3]) == blob(initial["scenes"])
        assert artifact["outlines"] == initial["plan"]["outlines"]
        assert [scene["outlineId"] for scene in artifact["scenes"]] == [
            f"scene_{i}" for i in range(1, 7)
        ]
        (args.output / "course.json").write_bytes(blob(artifact))
        (args.output / "status.json").write_bytes(blob(state))
        expect(page).to_have_url(classroom)
        expect(frame.get_by_test_id("scene-title")).to_have_text(initial["scenes"][1]["title"])
        expect(
            frame.get_by_test_id("scene").get_by_text("关键步骤：先改 next，再改 head", exact=True)
        ).to_be_visible()
        next_page.click()
        expect(
            frame.get_by_test_id("scene").get_by_text("代码演示：插入 4 和 7", exact=True)
        ).to_be_visible()
        page.get_by_role("button", name="全屏", exact=True).click()
        page.wait_for_function("document.fullscreenElement?.matches('.progressive-classroom')")
        next_page.click()
        frame.get_by_test_id("start-playback").click()
        widget = frame.frame_locator("iframe")
        expect(widget.locator("#chain")).to_have_text("head → NULL")
        set_next = widget.get_by_role("button", name="node->next = head", exact=True)
        set_head = widget.get_by_role("button", name="head = node", exact=True)
        set_next.click()
        set_head.click()
        expect(widget.locator("#chain")).to_have_text("head → 4 → NULL")
        set_head.click()
        set_next.click()
        expect(widget.get_by_role("status")).to_contain_text("形成自环")
        page.screenshot(path=args.output / "wrong-pointer-order.png")
        widget.get_by_role("button", name="重试本次插入", exact=True).click()
        set_next.click()
        set_head.click()
        expect(widget.locator("#chain")).to_have_text("head → 7 → 4 → NULL")
        page.screenshot(path=args.output / "right-pointer-order.png")
        assert page.evaluate("document.fullscreenElement?.matches('.progressive-classroom')")
        next_page.click()
        expect(frame.get_by_text("head_insertion.c", exact=True)).to_be_visible()
        code = next(
            element
            for element in artifact["scenes"][4]["content"]["canvas"]["elements"]
            if element["type"] == "code"
        )
        assert "\n".join(line["content"] for line in code["lines"]) == C_SOURCE
        pane = frame.locator(".base-element-code")
        expect(pane).to_contain_text("Node *node = malloc(sizeof *node);")
        expect(pane).to_contain_text("free_list(head);")
        expect(pane).to_contain_text("return EXIT_SUCCESS;")
        expect(pane.locator('span[style*="#D73A49"]').first).to_be_visible()
        visible_code = pane.get_by_text("EXIT_SUCCESS;", exact=False)
        visible_code.scroll_into_view_if_needed()
        expect(visible_code).to_be_in_viewport()
        page.screenshot(path=args.output / "complete-c.png")
        next_page.click()
        frame.get_by_test_id("start-playback").click()
        expect(frame.get_by_test_id("quiz-question")).to_have_count(3)
        frame.get_by_text("node->next = head", exact=True).click()
        frame.get_by_text("7 → 4 → NULL", exact=True).click()
        frame.locator("textarea").fill("如果先改 head，就找不到旧链，next 会指向自己。")
        frame.get_by_test_id("quiz-submit").click()
        expect(frame.get_by_test_id("quiz-score")).to_contain_text("2 / 2")
        expect(frame.get_by_test_id("quiz-reference")).to_contain_text("先修改 head 会丢失旧表头")
        expect(next_page).to_be_disabled()
        assert page.evaluate("document.fullscreenElement?.matches('.progressive-classroom')")
        page.screenshot(path=args.output / "quiz.png")
        page.get_by_role("button", name="退出全屏", exact=True).click()
        page.wait_for_function("!document.fullscreenElement")
        page.get_by_role("button", name="返回我的学习").click()
        page.get_by_role("region", name="继续学习").get_by_role("button", name="再次打开").click()
        expect(page).to_have_url(classroom)
        expect(frame.get_by_test_id("scene-title")).to_have_text(artifact["scenes"][-1]["title"])
        page.reload()
        expect(frame.get_by_test_id("scene-title")).to_have_text(artifact["scenes"][-1]["title"])
        page.screenshot(path=args.output / "reopened.png")
        print(
            "PASS six scenes, original course ID and first three scene objects, six suffix calls, "
            "pointer controls, complete C, quiz, and home reopen."
        )
        for length, suffix in [(1, "（一幕）"), (4, "（四幕）")]:
            page.goto(base)
            page.wait_for_load_state("networkidle")
            page.get_by_label("这次学习的目标").fill(
                "空表依次插入 4 和 7，解释两次指针赋值顺序" + suffix
            )
            with page.expect_response(
                lambda r: r.url.endswith(JOBS) and r.request.method == "POST"
            ) as pending:
                page.get_by_role("button", name="生成我的课程", exact=True).click()
            response = pending.value
            assert response.status == 202
            generated = response.json()["course_id"]
            expect(page.get_by_text(f"已完成 {length} / {length} 幕", exact=False)).to_be_visible()
            status = read(f"{JOBS}/{generated}")[1]
            assert status["progress"]["calls_used"] == 1 + 2 * length
            expect(page).to_have_url(f"{base}/courses/{generated}/classroom")
            expect(frame.get_by_text("7 → 4 → NULL", exact=True)).to_be_visible()
            for _ in range(length - 1):
                next_page.click()
            if length > 1:
                expect(
                    frame.get_by_text(f"第 {length} 幕：7 → 4 → NULL", exact=True)
                ).to_be_visible()
            expect(next_page).to_be_disabled()
        print("PASS one and four scenes through the same real app and Chromium.")
        if args.simulation_html:
            browser_native_simulation(page, base, read, args)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source", type=Path, required=True, help="Directory with frozen T069 inputs"
    )
    parser.add_argument(
        "--output", type=Path, required=True, help="Directory for replay and browser evidence"
    )
    parser.add_argument(
        "--database", default=f"edumind_catalog_p15_t020_om_offline_{uuid4().hex[:8]}"
    )
    parser.add_argument("--api-port", type=int, default=8398)
    parser.add_argument("--web-port", type=int, default=5298)
    parser.add_argument(
        "--simulation-html", type=Path, help="Original Daniel V. Schroeder Chaotic Pendulum HTML"
    )
    parser.add_argument("--serve", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    args.source = args.source.resolve()
    args.output = args.output.resolve()
    if args.simulation_html:
        args.simulation_html = args.simulation_html.resolve()
    if args.output.is_relative_to(args.source) or not args.database.startswith(
        "edumind_catalog_p15_t020_om_offline_"
    ):
        parser.error("Use a separate evidence directory and an isolated OM offline database.")
    if args.serve:
        assert not any(key.startswith("EDUMIND_PROVIDER") for key in os.environ)
        assert os.environ["EDUMIND_DATABASE_URL"] == os.environ["EDUMIND_TEST_DATABASE_URL"]
        assert os.environ["EDUMIND_DATABASE_URL"].rsplit("/", 1)[-1] == args.database
        serve(args)
        return
    originals(args.source)
    sys.path.insert(0, str(ROOT))
    from scripts import run_catalog_db_tests

    run_catalog_db_tests.CONTAINER = "edumind-phase1-t037-pg"
    settings = run_catalog_db_tests.test_environment(args.database)
    settings.update(
        EDUMIND_PRODUCT_MODE="dynamic",
        EDUMIND_OM_GENERATION_DEV="1",
        EDUMIND_OM_MAX_MODEL_CALLS="13",
        EDUMIND_OM_MAX_PROMPT_BYTES="262144",
        PYTHONPATH=str(ROOT / "backend"),
    )
    args.output.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT / "backend",
        env=settings,
        check=True,
        timeout=60,
    )
    config = args.output / "vite.mjs"
    api = f"http://127.0.0.1:{args.api_port}"
    proxy = {"preview": {"proxy": {"/api": {"target": api}}}}
    config.write_text(f"export default {json.dumps(proxy)};")
    processes = []
    try:
        with (args.output / "api.log").open("w") as log:
            processes.append(
                subprocess.Popen(
                    [
                        sys.executable,
                        __file__,
                        *sys.argv[1:],
                        "--database",
                        args.database,
                        "--serve",
                    ],
                    cwd=ROOT / "backend",
                    env=settings,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
            )
        processes.append(
            subprocess.Popen(
                [
                    "pnpm",
                    "exec",
                    "vite",
                    "preview",
                    "--config",
                    str(config),
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(args.web_port),
                    "--strictPort",
                ],
                cwd=ROOT / "web",
            )
        )
        ready(f"{api}/health")
        ready(f"http://127.0.0.1:{args.web_port}/")
        sys.path.insert(0, str(ROOT / "backend"))
        browser(args, settings["EDUMIND_TEST_DATABASE_URL"])
    finally:
        for process in processes:
            process.terminate()
        for process in processes:
            process.wait(timeout=10)


if __name__ == "__main__":
    main()
