"""Fixed vocational outline and HTML responses, reused by the classroom harness."""

import json
from uuid import uuid4

from playwright.sync_api import expect

import native_games

from app.services.provider_gateway import (
    ProviderError,
    ProviderErrorCode,
    RejectionEvidence,
    TextResult,
    TokenUsage,
)

EXAMPLES = [
    (
        "订单复核",
        ["订单单据", "包装标签"],
        ["核对订单数量", "确认包装数量"],
        "订单数量 3，包装数量 2",
        "数量未核对，不能发货",
        "复核一致，可以发货",
    ),
    (
        "打印机排障",
        ["状态检测工具", "清洁布"],
        ["读取设备状态", "确认排障结果"],
        "打印机报错：进纸异常",
        "工具错误，设备仍异常",
        "故障已解除，可以试打",
    ),
]


def plan(index):
    title, tools, steps, _, error, success = EXAMPLES[index]
    return dict(
        procedureType="inspection",
        task=title,
        tools=tools,
        steps=steps,
        successCriteria=[success],
        errorConsequences=[error],
    )


def document(index):
    title, tools, steps, initial, error, success = EXAMPLES[index]
    config = dict(
        type="procedural-skill",
        task=title,
        description=title,
        tools=tools,
        steps=[
            dict(
                id=f"step-{i + 1}",
                title=step,
                description=step,
                tools=tools,
                successCriteria=[success],
            )
            for i, step in enumerate(steps)
        ],
        successCriteria=[success],
        errorConsequences=[error],
    )
    return f"""<!doctype html><html><head><style>
    body{{background:#f4f7fb;color:#20354e;font:22px system-ui;padding:22px}}
    button,select{{font:inherit;margin:8px;padding:8px}}
    </style></head><body>
    <h1 id="task">{title}</h1><p id="state-panel">{initial}</p>
    <label for="tool">选择工具</label><select id="tool">
    <option value="">请选择</option><option value="right">{tools[0]}</option>
    <option value="wrong">{tools[1]}</option></select>
    <button id="step-1-control">{steps[0]}</button>
    <button id="step-2-control">{steps[1]}</button>
    <p id="feedback-panel">请先观察状态</p><p id="progress-display">0/2</p>
    <p id="success-criteria">待完成</p><button id="reset-btn">复位</button>
    <output id="clock">0</output>
    <script type="application/json" id="widget-config">
    {json.dumps(config, ensure_ascii=False)}
    </script>
    <script>
    const find = id => document.getElementById(id);
    let completed = 0, elapsed = 0, timer;
    function render() {{
      find('progress-display').textContent = completed + '/2';
      find('success-criteria').textContent = completed === 2 ? {json.dumps(success)} : '待完成';
    }}
    function resetState() {{
      completed = 0; elapsed = 0; clearInterval(timer);
      find('clock').textContent = '0'; find('tool').value = '';
      find('state-panel').textContent = {json.dumps(initial)};
      find('feedback-panel').textContent = '请先观察状态'; render();
    }}
    function tick() {{
      clearInterval(timer); timer = setInterval(() => find('clock').textContent = ++elapsed, 100);
    }}
    find('step-1-control').onclick = () => {{
      tick();
      if (find('tool').value !== 'right') {{
        completed = 0; find('feedback-panel').textContent = {json.dumps(error)};
        find('state-panel').textContent = '需重新检查'; render(); return;
      }}
      completed = 1; find('state-panel').textContent = '检查通过';
      find('feedback-panel').textContent = '已核对，执行下一步'; render();
    }};
    find('step-2-control').onclick = () => {{
      if (completed !== 1) {{ find('feedback-panel').textContent = {json.dumps(error)}; return; }}
      completed = 2; find('state-panel').textContent = '正常';
      find('feedback-panel').textContent = {json.dumps(success)}; clearInterval(timer); render();
    }};
    find('reset-btn').onclick = resetState;
    resetState();
    window.addEventListener('message', event => {{
      if (event.data.type === 'HIGHLIGHT_ELEMENT') {{
        document.querySelector(event.data.target).style.outline = '3px solid purple';
      }}
    }});
    </script></body></html>"""


class SkillAdapter:
    def __init__(self):
        self.index = 0
        self.length = 11
        self.fail_handout = False
        self.invalid = False
        self.unsuitable = False
        self.refusals = 0
        self.calls = []

    async def generate_structured(self, request):
        from test_basic_quiz_generation import item
        from library_generation import ClassroomQuiz

        title = EXAMPLES[self.index][0]
        quote = title
        if request.stage == "topics":
            quote = json.loads(request.prompt.messages[1].content)["scenes"][0]["narration"][0]
        fixture = ClassroomQuiz(
            lessons=[(title, quote)],
            questions={"questions": [item("essay", f"请说明{title}的操作步骤。", "先核对状态，再执行操作。", "逐步核实操作结果。")]},
        )
        return await fixture.generate_structured(request)

    async def generate_text(self, request):
        system, user = [m.content for m in request.messages]
        title = EXAMPLES[self.index][0]
        if "edumind.course-handout.v1" in system:
            data = json.loads(user[user.index("{") :])
            value = dict(
                version="edumind.course-handout.v1",
                summary=title,
                reading=[],
                core=[
                    dict(
                        title=title,
                        paragraphs=["先读取可见状态，再核对。"],
                        outlineIds=[o["id"] for o in data["outlines"]],
                    )
                ],
                cases=[
                    dict(
                        outlineId=data["outlines"][min(1, len(data["outlines"]) - 1)]["id"],
                        question="如何完成操作？",
                    )
                ],
                reflection=dict(question="如何操作？", hint="核对反馈", analysis="纠正后再完成"),
            )
            if self.fail_handout:
                value = {}
        elif system.startswith(("# Task Engine Outline Generator", "# Scene Outline Generator")):
            practice = not self.unsuitable and (
                system.startswith("# Task Engine Outline Generator")
                or "EduMind procedural practice is available." in user
            )
            count = self.length if practice else 1
            outlines = [
                dict(
                    id=f"scene-{order}",
                    type="slide",
                    title=f"环节 {order}",
                    description=title,
                    keyPoints=[title],
                )
                for order in range(1, count + 1)
            ]
            if practice:
                for scene in outlines[1:6]:
                    scene.update(
                        type="interactive",
                        widgetType="procedural-skill",
                        widgetOutline=plan(self.index),
                    )
                _, game_type, challenge = native_games.EXAMPLES[0]
                outlines[6].update(
                    type="interactive",
                    widgetType="game",
                    widgetOutline=dict(gameType=game_type, challenge=challenge),
                    description=challenge,
                    keyPoints=[challenge],
                )
            value = dict(courseTitle=title, languageDirective="中文", outlines=outlines)
        elif system.startswith("# Procedural Skill Widget Content Generator"):
            assert title in user
            if self.refusals:
                self.refusals -= 1
                self.calls.append(system.splitlines()[0])
                raise ProviderError(ProviderErrorCode.RATE_LIMITED, rejection=RejectionEvidence.RATE_LIMIT)
            value = document(self.index)
            if self.invalid:
                self.invalid = False
                value = value.replace('id="step-1-control"', 'id="missing-control"')
        elif system.startswith("# Educational Game Widget Generator"):
            value = native_games.document(0)
        elif system.startswith("# Interactive Scene Action Generator") and "objective" in user and "state-panel" not in user:
            value = [
                dict(type="action", name="widget_highlight", params=dict(target="#objective")),
                dict(type="text", content="按数值从小到大排列。"),
            ]
        elif system.startswith("# Interactive Scene Action Generator"):
            assert "state-panel" in user
            value = [
                dict(type="action", name="widget_highlight", params=dict(target="#state-panel")),
                dict(type="text", content="根据状态选择工具，纠正错误后完成操作。"),
            ]
        elif system.startswith("# Slide Content Generator"):
            value = dict(
                elements=[
                    dict(
                        type="text",
                        left=80,
                        top=50,
                        width=800,
                        height=100,
                        content=f"<p>{title}</p>",
                        defaultFontName="Arial",
                        defaultColor="#17233a",
                    )
                ]
            )
        else:
            assert system.startswith("# Slide Action Generator"), system[:80]
            value = [dict(type="text", content=title)]
        self.calls.append(system.splitlines()[0])
        return TextResult(
            value if isinstance(value, str) else json.dumps(value), "fixed", TokenUsage(12, 7)
        )


def replay(page, args, adapter, base):
    requests = []
    page.on("request", lambda request: requests.append(request.url))
    page.route(
        "**/*",
        lambda route: route.continue_()
        if route.request.url.startswith(base + "/")
        else route.abort(),
    )
    frame = page.frame_locator(".progressive-stage iframe")
    widget = frame.frame_locator("iframe")

    def button(name):
        return page.get_by_role("button", name=name, exact=True)

    def read(cid):
        return page.evaluate(
            "async id => (await (await fetch('/api/om-course-jobs/'+id+'/classroom')).json())", cid
        )

    def create(goal, skill=True):
        page.goto(base)
        page.wait_for_load_state("networkidle")
        expect(page.get_by_role("checkbox", name="操作练习")).to_have_count(0)
        if not args.step and skill:
            issued = page.evaluate(
                """async ({goal, key}) => {
                    const {csrf_token} = await (await fetch('/api/auth/session')).json();
                    const response = await fetch('/api/om-course-jobs', {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json',
                            'X-CSRF-Token': csrf_token, 'Idempotency-Key': key},
                        body: JSON.stringify({goal, task_engine_mode:true}),
                    });
                    return {status: response.status, job: await response.json()};
                }""",
                {"goal": goal, "key": str(uuid4())},
            )
            assert issued["status"] == 202, issued
            result = issued["job"]
            assert result["task_engine_mode"] is True
            page.goto(f"{base}/courses/{result['course_id']}/classroom")
            return result["course_id"]
        page.get_by_label("这次学习的目标").fill(goal)
        with page.expect_response(
            lambda r: r.url.endswith("/om-course-jobs") and r.request.method == "POST"
        ) as created:
            page.locator(".goal-composer").get_by_role("button", name="进入课堂", exact=True).click()
        cid = created.value.json()["course_id"]
        assert created.value.request.post_data_json == {"goal": goal}
        assert created.value.json()["task_engine_mode"] is False
        return cid

    def finish_course(cid, saved):
        button("返回课堂").click()
        scenes = saved["classroom"]["scenes"]
        for scene in scenes[2:]:
            button("下一页").click()
            expect(frame.get_by_test_id("scene-title")).to_have_text(scene["title"])
            if scene["type"] == "interactive" and scene["content"]["widgetType"] == "game":
                assert scene["content"]["data"]["html"] == native_games.document(0)
                page.locator(".progressive-navigation [data-testid=play-toggle]").click()
                for label in ["开始游戏", "交换前两项", "交换后两项", "检查顺序"]:
                    widget.get_by_role("button", name=label).click()
                expect(widget.locator("#feedback")).to_have_text("升序达成")
        expect(button("下一页")).to_be_disabled()
        page.reload()
        expect(frame.get_by_test_id("scene-title")).to_have_text(scenes[-1]["title"])
        button("返回我的学习").click()
        page.locator(f'.course-card[data-course-id="{cid}"]').click()
        expect(page).to_have_url(f"{base}/courses/{cid}/classroom")
        expect(frame.get_by_test_id("scene-title")).to_have_text(scenes[-1]["title"])
        final = read(cid)
        assert final["job"]["job_id"] == saved["job"]["job_id"]
        assert final["classroom"] == saved["classroom"]
        assert final["job"]["budget"] == saved["job"]["budget"]
        page.screenshot(path=args.output / f"last-{len(scenes)}.png")

    for index, (title, tools, steps, initial, error, success) in enumerate(EXAMPLES):
        adapter.index = index
        adapter.length = (7 + 7 * index) if args.step else (11 + index)
        before = len(adapter.calls)
        refusals = 3 if args.step and index == 0 else 0
        adapter.refusals = refusals
        cid = create(title)
        if refusals:
            expect(page.locator(".generation-notice")).to_contain_text("生成服务正忙", timeout=20000)
            failed = read(cid)
            assert len(failed["classroom"]["scenes"]) == 1
            page.reload()
            button("继续生成").click()
        expect(page.locator(".progressive-header")).to_contain_text("课堂已就绪", timeout=60000)
        saved = read(cid)
        assert len(saved["classroom"]["scenes"]) == adapter.length
        if refusals:
            assert saved["job"]["job_id"] == failed["job"]["job_id"]
            assert saved["classroom"]["scenes"][:1] == failed["classroom"]["scenes"]
        if args.step:
            assert saved["job"]["budget"] is None and saved["job"]["policy"] == "step"
            assert saved["job"]["progress"]["calls_used"] == 1 + 2 * adapter.length + refusals
        else:
            assert saved["job"]["budget"]["classroom_calls"] == 1 + 2 * adapter.length
        assert saved["classroom"]["scenes"][1]["content"]["data"]["html"] == document(index)
        button("下一页").click()
        expect(widget.locator("#progress-display")).to_have_text("0/2")
        page.locator(".progressive-navigation [data-testid=play-toggle]").click()
        widget.get_by_role("button", name=steps[1]).click()
        expect(widget.locator("#feedback-panel")).to_have_text(error)
        widget.locator("#tool").select_option("wrong")
        widget.get_by_role("button", name=steps[0]).click()
        expect(widget.locator("#feedback-panel")).to_have_text(error)
        expect(widget.locator("#progress-display")).to_have_text("0/2")
        widget.locator("#tool").select_option("right")
        widget.get_by_role("button", name=steps[0]).click()
        expect(widget.locator("#progress-display")).to_have_text("1/2")
        widget.get_by_role("button", name=steps[1]).click()
        expect(widget.locator("#success-criteria")).to_have_text(success)
        expect(widget.locator("#progress-display")).to_have_text("2/2")
        page.screenshot(path=args.output / f"skill-{index}.png")
        widget.get_by_role("button", name="复位").click()
        expect(widget.locator("#state-panel")).to_have_text(initial)
        expect(widget.locator("#tool")).to_have_value("")
        expect(widget.locator("#progress-display")).to_have_text("0/2")
        widget.get_by_role("button", name=steps[0]).click()
        expect(widget.locator("#clock")).not_to_have_text("0")
        old = widget.locator("#clock").element_handle().owner_frame()
        button("下一页").click()
        assert old.is_detached()
        button("上一页").click()
        expect(widget.locator("#clock")).to_have_text("0")
        page.reload()
        expect(widget.locator("#progress-display")).to_have_text("0/2")
        button("课程讲义").click()
        if args.step:
            expect(page.get_by_role("button", name="二、详细案例")).to_be_visible(timeout=15000)
        elif index == 0:
            expect(page.get_by_role("button", name="二、详细案例")).to_be_visible(timeout=15000)
            assert read(cid)["job"]["budget"]["handout_calls"] == 1
        else:
            expect(page.get_by_text("当前无法重试讲义", exact=False).last).to_be_visible(timeout=15000)
            assert read(cid)["job"]["budget"]["handout_calls"] == 0
        snapshot = read(cid)
        finish_course(cid, snapshot)
        if args.step:
            from om_course_checkpoint import verify_reopened_course

            verify_reopened_course(
                page, snapshot["job"], adapter.length, len(adapter.calls) - before,
                rejected_calls=refusals,
            )
        else:
            assert len(adapter.calls) - before == sum(
                snapshot["job"]["budget"][key] for key in ("classroom_calls", "handout_calls")
            )
        print(
            f"PASS {title}: {adapter.length} scenes, error correction, "
            "reset, game, last scene and same-ID reopen",
            flush=True,
        )

    if args.step:
        assert all(url.startswith(base + "/") for url in requests)
        return

    for count in (13, 14):
        adapter.length = count
        cid = create(f"操作练习验证 {count}幕")
        expect(page.locator(".generation-notice")).to_contain_text("本次生成无法完成整份大纲", timeout=15000)
        expect(page.locator(".generation-notice")).to_contain_text("目前还没有可学习的课堂内容")
        expect(button("继续生成")).to_have_count(0)
        expect(page.locator("body")).not_to_contain_text("额度")
        result = read(cid)
        budget = result["job"]["budget"]
        assert len(result["classroom"]["outlines"]) == count
        assert not result["classroom"]["scenes"]
        assert budget["classroom_minimum_calls"] == 2 * count
        assert budget["remaining_calls"] == 24
        assert budget["classroom_calls"] == 1
        print(
            f"PASS {count} scenes: {2 * count + 1} classroom calls required, "
            "full outline retained, no content dispatch",
            flush=True,
        )

    adapter.length = 10
    adapter.invalid = adapter.fail_handout = True
    cid = create("排障失败续做")
    expect(page.locator(".generation-notice")).to_contain_text("互动课件配置无效")
    failed = read(cid)
    assert len(failed["classroom"]["scenes"]) == 1
    button("继续生成").click()
    expect(page.locator(".progressive-header")).to_contain_text("课堂已就绪", timeout=60000)
    complete = read(cid)
    assert complete["classroom"]["scenes"][:1] == failed["classroom"]["scenes"]
    assert complete["job"]["task_engine_mode"] is True
    assert complete["job"]["job_id"] == failed["job"]["job_id"]
    assert complete["job"]["budget"]["classroom_calls"] == 22
    button("下一页").click()
    expect(widget.locator("#progress-display")).to_have_text("0/2")
    button("课程讲义").click()
    expect(button("重试讲义")).to_be_visible(timeout=15000)
    expect(page.locator("body")).not_to_contain_text("额度")
    assert read(cid)["job"]["budget"]["handout_calls"] == 1
    adapter.fail_handout = False
    button("重试讲义").click()
    expect(page.get_by_role("button", name="二、详细案例")).to_be_visible(timeout=15000)
    retried = read(cid)
    assert retried["job"]["budget"]["handout_calls"] == 2
    assert retried["job"]["budget"]["classroom_calls"] == 22
    assert retried["classroom"] == complete["classroom"]
    finish_course(cid, retried)
    adapter.unsuitable = True
    cid = create("只讲概念")
    expect(page.locator(".generation-notice")).to_contain_text("未生成操作练习幕")
    assert read(cid)["job"]["progress"]["completed"] == 0
    adapter.unsuitable = False
    cid = create("普通课程", skill=False)
    expect(page.locator(".progressive-header")).to_contain_text("课堂已就绪", timeout=20000)
    assert read(cid)["classroom"]["scenes"][0]["type"] == "slide"
    assert all(url.startswith(base + "/") for url in requests)
    print(
        "PASS skill correction and same-ID resume, unsuitable goal, default ordinary mode",
        flush=True,
    )
