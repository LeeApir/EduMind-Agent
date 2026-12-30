"""Fixed model responses for the shared progressive classroom harness."""

import json

from playwright.sync_api import expect

from app.services.provider_gateway import TextResult, TokenUsage

EXAMPLES = [
    ("操作系统资源分配图", "进程 P", "资源 R", "请求", 750, 150),
    ("生物分类树", "脊椎动物", "哺乳动物", "包含", 250, 390),
    ("水循环故障演示", "蒸发", "降水", "凝结", 750, 150),
]


def document(example):
    title, first, second, label, x, y = example
    setup = "" if example != EXAMPLES[2] else (
        "document.getElementById('next-step').addEventListener('click',()=>{});"
    )
    config = {
        "nodes": [{"id": "a", "label": first}, {"id": "b", "label": second}],
        "edges": [{"from": "a", "to": "b", "label": label}],
        "revealOrder": ["a", "b"],
    }
    return f"""<!doctype html><html><body style="background:#163450;color:white;font:26px system-ui">
    <script type="application/json" id="widget-config">{json.dumps(config)}</script>
    <style>h1{{margin:0}}svg{{display:block}}button{{font:inherit;margin-right:20px}}</style>
    <h1>{title}</h1><svg width="1100" height="500">
    <line id="edge-a-b" stroke="orange" stroke-width="5" x1="250" y1="150" x2="{x}" y2="{y}"/>
    <text fill="white" x="{(250 + x) // 2 + 15}" y="{(150 + y) // 2 - 15}">{label}</text>
    <g id="node-a" transform="translate(250 150)"><circle r="90" fill="white"/>
    <text text-anchor="middle">{first}</text></g>
    <g id="node-b" transform="translate({x} {y})"><circle r="90" fill="white"/>
    <text text-anchor="middle">{second}</text></g></svg>
    <details id="note" open><summary>节点说明</summary></details>
    <button id="next">展示</button><button id="reset">重置</button><output id="info"></output>
    <script>
    {setup}
    const b=document.querySelector('#node-b'), edge=document.querySelector('line');
    function reveal(on){{b.style.visibility=edge.style.visibility=on?'visible':'hidden'}}
    reset.onclick=()=>{{reveal(false);info.textContent=''}};
    next.onclick=()=>{{
      const open = b.style.visibility==='hidden';
      const state = {{panel:{{open:document.getElementById('note').open}}}};
      if(open && state.panel.open) reveal(true);
    }};
    b.onclick=()=>info.textContent='{first}{label}{second}';
    reset.click();
    window.addEventListener('message',({{data:d}})=>{{
      if(d.type==='REVEAL_ELEMENT' && d.target==='#node-b'){{
        reveal(true); b.dataset.revealed='yes';
      }}
      if(d.type==='SET_WIDGET_STATE'){{reveal(d.state.b); b.dataset.state=String(d.state.b)}}
      if(d.type==='HIGHLIGHT_ELEMENT')document.querySelector(d.target).style.opacity='.7';
      if(d.type==='ANNOTATE_ELEMENT')info.textContent=d.content;
    }});
    </script></body></html>"""


class DiagramAdapter:
    def __init__(self):
        self.index = 0
        self.calls = []
        self.handouts = 0
        self.invalid = True
        self.require_correction = True

    async def generate_text(self, request):
        system, user = [m.content for m in request.messages]
        example = EXAMPLES[self.index]
        title, first, second, *_ = example
        if "edumind.course-handout.v1" in system:
            self.handouts += 1
            data = json.loads(user[user.index("{"):])
            value = dict(
                version="edumind.course-handout.v1",
                summary=title,
                reading=[],
                core=[
                    dict(
                        title=title,
                        paragraphs=[first],
                        outlineIds=[item["id"] for item in data["outlines"]],
                    )
                ],
                cases=[],
                reflection=dict(question="为什么", hint="看图", analysis=second),
            )
        elif system.startswith("# Scene Outline Generator"):
            assert title in user and "EduMind playback capabilities" in user
            value = dict(
                courseTitle=title,
                languageDirective="中文",
                outlines=[
                    dict(
                        id="one",
                        type="interactive",
                        widgetType="diagram",
                        widgetOutline=dict(
                            diagramType="system" if not self.index else "hierarchy"
                        ),
                        description=title,
                        title=title,
                        keyPoints=[first, second],
                    ),
                    dict(
                        id="two",
                        type="quiz",
                        title="检查理解",
                        description=title,
                        keyPoints=[second],
                    ),
                ],
            )
        elif system.startswith("# Interactive Diagram Generator"):
            assert title in user
            value = document(example)
            if self.invalid:
                self.invalid = False
                value = value.replace('"to": "b"', '"to": "missing"')
            elif not self.index and self.require_correction:
                assert "INVALID_WIDGET" in user
        elif system.startswith("# Interactive Scene Action Generator"):
            assert "node-b" in user
            value = [
                dict(
                    type="action",
                    name="widget_highlight",
                    params=dict(target="#node-a"),
                ),
                dict(
                    type="action", name="widget_reveal", params=dict(target="#node-b")
                ),
                dict(
                    type="action",
                    name="widget_setState",
                    params=dict(state={"b": True}),
                ),
                dict(
                    type="action",
                    name="widget_annotation",
                    params=dict(target="#node-b", content=second),
                ),
                dict(type="text", content=f"观察{first}和{second}之间的关系。"),
            ]
        elif system.startswith("# Quiz Content Generator"):
            value = [
                dict(
                    id="q",
                    type="single",
                    question=title,
                    options=[first, second],
                    answer=["A"],
                    analysis=first,
                    points=1,
                )
            ]
        else:
            assert system.startswith("# Quiz Action Generator")
            value = [dict(type="text", content="请检查理解。")]
        if "edumind.course-handout.v1" not in system:
            self.calls.append(system.splitlines()[0])
        return TextResult(
            value if isinstance(value, str) else json.dumps(value),
            "fixed",
            TokenUsage(15, 8),
        )


def replay(page, args, adapter, url):
    adapter.require_correction = not args.step
    rejected = int(not args.step)
    page.add_init_script("""window.addEventListener('message', e => {
        if (e.data?.type === 'edumind:widget-error') window.lastWidgetError = e;
    })""")
    for index, example in enumerate(EXAMPLES):
        adapter.index = index
        title, first, second, label, x, y = example
        page.goto(url)
        page.wait_for_load_state("networkidle")
        page.get_by_label("这次学习的目标").fill("学习" + title)

        def button(name):
            return page.get_by_role("button", name=name, exact=True)

        with page.expect_response(
            lambda r: r.url.endswith("/om-course-jobs") and r.request.method == "POST"
        ) as created:
            page.locator(".goal-composer").get_by_role("button", name="进入课堂", exact=True).click()
        cid = created.value.json()["course_id"]
        classroom = f"{url}/courses/{cid}/classroom"
        expect(page).to_have_url(classroom)
        if not index and not args.step:
            expect(page.get_by_role("alert").first).to_contain_text("互动课件配置无效")
            assert len(adapter.calls) == 2
            page.reload()
            button("继续生成").click()
        expect(page.locator(".progressive-header")).to_contain_text("课堂已就绪", timeout=25000)
        result = page.evaluate(
            """async id=>(await fetch('/api/om-course-jobs/'+id+'/classroom')).json()""",
            cid,
        )
        data = result["classroom"]["scenes"][0]["content"]["data"]
        assert data["kind"] == "widget_html" and data["html"] == document(example)
        assert result["job"]["progress"]["calls_used"] == 5 + (rejected if not index else 0)
        frame = page.frame_locator(".progressive-stage iframe.course-classroom-player")
        widget = frame.frame_locator("iframe")
        play = page.locator(".progressive-navigation [data-testid=play-toggle]")
        alert = page.locator(".progressive-stage [role=alert]")
        if index == 2:
            expect(alert).to_contain_text("本幕互动课件运行出错")
            expect(play).to_be_disabled()
            expect(alert).not_to_contain_text("next-step")
            page.screenshot(path=args.output / "widget-failure.png")
            page.evaluate("window.lastWidgetError = null")
            button("重新加载课件").click()
            page.wait_for_function("!!window.lastWidgetError")
            expect(alert).to_be_visible()
            button("下一页").click()
            expect(frame.get_by_test_id("scene-title")).to_have_text("检查理解")
            page.evaluate("""() => {
                const {source, data} = window.lastWidgetError;
                if (Object.keys(data).sort().join() !== 'token,type') throw Error('payload');
                window.dispatchEvent(new MessageEvent('message', {source, data}));
            }""")
            expect(alert).to_have_count(0)
            expect(frame.get_by_test_id("scene-title")).to_have_text("检查理解")
            assert len(adapter.calls) == 15 + rejected
            print("PASS initialization failure, local retry and navigation", flush=True)
            continue
        if play.get_attribute("data-mode") == "idle":
            play.click()
        expect(widget.locator("#info")).to_have_text(second)
        expect(widget.locator("#node-a")).to_have_css("opacity", "0.7")
        expect(widget.locator("#node-b")).to_have_attribute(
            "transform", f"translate({x} {y})"
        )
        expect(widget.locator("#node-b")).to_have_attribute("data-revealed", "yes")
        expect(widget.locator("#node-b")).to_have_attribute("data-state", "true")
        caption = frame.get_by_test_id("caption")
        speech = f"观察{first}和{second}之间的关系。"
        expect(caption).to_have_text(speech)
        page.wait_for_function(
            """id => Object.keys(localStorage).some(key =>
                key.includes(id) && key.includes(':speech:') &&
                JSON.parse(localStorage[key])?.elapsed >= 500)""",
            arg=cid,
        )
        play.click()
        expect(play).to_have_attribute("data-mode", "paused")
        instance = widget.owner.get_attribute("data-instance")
        assert instance
        page.reload()
        expect(caption).to_have_text(speech)
        expect(play).to_have_attribute("data-mode", "paused")
        expect(widget.locator("#node-b")).to_be_visible()
        expect(widget.locator("#node-b")).to_have_attribute("data-revealed", "yes")
        expect(widget.locator("#node-b")).to_have_attribute("data-state", "true")
        expect(widget.locator("#info")).to_be_empty()
        assert widget.owner.get_attribute("data-instance") != instance
        widget.locator("body").evaluate("""(_, old) => {
            parent.postMessage({type:'edumind:widget-error',instance:old},'*');
        }""", instance)
        page.context.set_offline(True)
        if not index:
            widget.locator("body").evaluate("""() => {
                setTimeout(() => { throw new Error('private-details') }, 0)
            }""")
            expect(alert).to_be_visible()
            expect(alert).not_to_contain_text("private-details")
            button("重新加载课件").click()
            expect(caption).to_have_text(speech)
            expect(widget.locator("#node-b")).to_be_visible()
        widget.locator("#reset").click()
        expect(widget.locator("#node-b")).to_be_hidden()
        widget.locator("summary").click()
        widget.locator("#next").click()
        expect(widget.locator("#node-b")).to_be_hidden()
        widget.locator("summary").click()
        widget.locator("#next").click()
        edge = widget.locator("#edge-a-b")
        expect(edge).to_have_css("visibility", "visible")
        expect(edge).to_have_attribute("x2", str(x))
        expect(edge).to_have_attribute("y2", str(y))
        assert edge.evaluate("line => line.getTotalLength()") > 0
        widget.locator("#node-b").click()
        expect(widget.locator("#info")).to_have_text(first + label + second)
        page.screenshot(path=args.output / f"diagram-{index}.png")
        page.context.set_offline(False)
        button("下一页").click()
        expect(frame.get_by_test_id("scene-title")).to_have_text("检查理解")
        button("上一页").click()
        expect(widget.locator("#node-a")).to_have_text(first)
        button("返回我的学习").click()
        page.locator(f'.course-card[data-course-id="{cid}"]').click()
        expect(page).to_have_url(classroom)
        expect(widget.locator("#node-a")).to_have_text(first)
        page.reload()
        expect(widget.locator("#node-b text")).to_have_text(second)
        assert len(adapter.calls) == 5 * (index + 1) + rejected
        assert adapter.handouts == index + 1
        print(
            "PASS",
            title,
            "native layout, actions, offline, remount and reopen",
            flush=True,
        )
