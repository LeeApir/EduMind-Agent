"""Fixed game documents exercised through generation, storage and the real classroom."""

import json
from pathlib import Path

from playwright.sync_api import expect

from om_course_checkpoint import verify_reopened_course

from app.services.provider_gateway import TextResult, TokenUsage

TEMPLATE = Path(__file__).resolve().parents[3] / "backend/course-engine/prompts/templates/game-content/system.md"
SOURCE = TEMPLATE.read_text()
START = SOURCE.index("window.addEventListener('message', function(event)")
LISTENER = SOURCE[START:SOURCE.index("```", START)]

EXAMPLES = [
    ("数字交换排序", "puzzle", "交换相邻数值，使三个数按升序排列。"),
    ("地理与物理单位配对", "card", "把地图距离和气温分别配对到适当的单位。"),
]

SORT = """
<p id="board"></p><button id="swap-left">交换前两项</button>
<button id="swap-right">交换后两项</button><button id="submit">检查顺序</button>
<script>
const find = id => document.getElementById(id);
const initial = [8, 2, 5];
let values;
function render() { find('board').textContent = values.join(' → '); }
function fresh() { values = initial.slice(); render(); }
function swap(index) {
  if (!running) return;
  [values[index], values[index + 1]] = [values[index + 1], values[index]];
  render();
}
find('swap-left').onclick = () => swap(0);
find('swap-right').onclick = () => swap(1);
find('submit').onclick = () => {
  if (!running) return;
  if (values.every((value, index) => index === 0 || values[index - 1] <= value)) finish('升序达成');
  else status.textContent = '还有逆序，继续交换';
};
</script>
"""

MATCH = """
<p id="board">等待选择</p><button id="distance">地图距离</button>
<button id="temperature">气温</button>
<button id="kilometer">km</button><button id="celsius">°C</button>
<script>
const find = id => document.getElementById(id);
let chosen, matched;
const items = { distance: ['地图距离', 'kilometer'], temperature: ['气温', 'celsius'] };
function fresh() { chosen = ''; matched = new Set(); find('board').textContent = '等待选择'; }
for (const key of Object.keys(items)) {
  find(key).onclick = () => {
    if (!running || matched.has(key)) return;
    chosen = key;
    find('board').textContent = items[key][0];
  };
}
for (const key of ['kilometer', 'celsius']) {
  find(key).onclick = () => {
    if (!running || !chosen) return;
    if (items[chosen][1] !== key) { status.textContent = '单位不匹配，请重试'; return; }
    matched.add(chosen);
    chosen = '';
    status.textContent = '配对成功 ' + matched.size + '/2';
    if (matched.size === 2) finish('全部配对达成');
  };
}
</script>
"""


def document(index):
    title, game_type, challenge = EXAMPLES[index]
    config = {
        "type": "game",
        "gameType": game_type,
        "description": challenge,
        "gameConfig": {
            "controls": ["start", "swap-left", "swap-right", "submit", "reset"]
            if not index
            else ["start", "distance", "temperature", "kilometer", "celsius", "reset"],
            "successCondition": "三个数升序排列" if not index else "两组概念与单位均正确配对",
            "initialConditions": {"values": [8, 2, 5]} if not index else {"matched": 0},
        },
    }
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
    <style>
      body{{background:#f8fafc;color:#173555;font:24px system-ui;padding:24px}}
      button{{font:inherit;padding:10px;margin:4px}}
    </style></head><body>
    <h1>{title}</h1><p id="objective">{challenge}</p>
    <button id="start" onclick="startGame()">开始游戏</button>
    <button id="reset" onclick="resetGame()">重新开始</button>
    <p id="feedback">准备就绪</p><output id="clock">0</output>
    <script type="application/json" id="widget-config">
    {json.dumps(config, ensure_ascii=False)}
    </script>
    {SORT if not index else MATCH}
    <script>
      const status = find('feedback'), clock = find('clock');
      let timer, elapsed = 0, running = false;
      function startGame() {{
        if (running) return;
        running = true;
        status.textContent = '正在游戏';
        timer = setInterval(() => clock.textContent = ++elapsed, 100);
      }}
      function finish(message) {{
        running = false; clearInterval(timer); status.textContent = message;
      }}
      function resetGame() {{ finish('准备就绪'); elapsed = 0; clock.textContent = '0'; fresh(); }}
      resetGame();
      {LISTENER}
    </script></body></html>"""


class GameAdapter:
    def __init__(self):
        self.index = 0
        self.invalid = True
        self.require_correction = True
        self.calls = []

    async def generate_text(self, request):
        system, user = [message.content for message in request.messages]
        title, game_type, challenge = EXAMPLES[self.index]
        if "edumind.course-handout.v1" in system:
            data = json.loads(user[user.index("{") :])
            value = dict(
                version="edumind.course-handout.v1",
                summary=title,
                reading=[],
                core=[
                    dict(
                        title=title,
                        paragraphs=[challenge],
                        outlineIds=[o["id"] for o in data["outlines"]],
                    )
                ],
                cases=[dict(outlineId="game", question="怎样达成游戏目标？")],
                reflection=dict(question="怎样达成目标？", hint="核对反馈", analysis=challenge),
            )
        elif system.startswith("# Scene Outline Generator"):
            assert "teaching game" in user
            value = dict(
                courseTitle=title,
                languageDirective="简体中文",
                outlines=[
                    dict(
                        id="intro",
                        type="slide",
                        title="规则导入",
                        description=challenge,
                        keyPoints=[challenge],
                    ),
                    dict(
                        id="game",
                        type="interactive",
                        widgetType="game",
                        title=title,
                        description=challenge,
                        keyPoints=[challenge],
                        widgetOutline=dict(gameType=game_type, challenge=challenge),
                    ),
                    dict(
                        id="recap",
                        type="quiz",
                        title="回顾规则",
                        description=challenge,
                        keyPoints=[challenge],
                    ),
                ],
            )
        elif system.startswith("# Slide Content Generator"):
            value = dict(
                elements=[
                    dict(
                        type="text",
                        left=60,
                        top=60,
                        width=800,
                        height=100,
                        content=f"<p>{challenge}</p>",
                        defaultFontName="Arial",
                        defaultColor="#17233a",
                    )
                ]
            )
        elif system.startswith("# Educational Game Widget Generator"):
            assert challenge in user and "Keep all progress and scores in memory" in user
            value = document(self.index)
            if self.invalid:
                self.invalid = False
                value = value.replace("<head>", '<head><script src="./missing-game.js"></script>')
            elif not self.index and self.require_correction:
                assert "INVALID_WIDGET" in user
        elif system.startswith("# Interactive Scene Action Generator"):
            assert "objective" in user and "onclick=" not in user
            value = [
                dict(type="action", name="widget_highlight", params=dict(target="#objective")),
                dict(
                    type="action",
                    name="widget_annotation",
                    params=dict(target="#objective", content="先读目标，再开始游戏。"),
                ),
                dict(type="text", content=challenge),
            ]
        elif system.startswith("# Quiz Content Generator"):
            value = [
                dict(
                    id="q",
                    type="single",
                    question="在哪里核对游戏目标？",
                    options=["规则", "页码"],
                    answer=["A"],
                    analysis="开局前阅读游戏目标。",
                    points=1,
                )
            ]
        else:
            assert system.startswith(("# Slide Action Generator", "# Quiz Action Generator"))
            value = [dict(type="text", content=challenge)]
        self.calls.append(system.splitlines()[0])
        return TextResult(
            value if isinstance(value, str) else json.dumps(value), "fixed", TokenUsage(17, 12)
        )


def replay(page, args, adapter, base):
    adapter.require_correction = not args.step
    requests = []
    page.on("request", lambda request: requests.append(request.url))
    page.route(
        "**/*",
        lambda route: route.continue_()
        if route.request.url.startswith(base + "/")
        else route.abort(),
    )
    frame = page.frame_locator(".progressive-stage iframe.course-classroom-player")
    game = frame.frame_locator("iframe")

    def click(name):
        page.get_by_role("button", name=name, exact=True).click()

    def read(cid):
        return page.evaluate(
            "async cid => (await fetch('/api/om-course-jobs/' + cid + '/classroom')).json()", cid
        )

    for index, (title, _, _) in enumerate(EXAMPLES):
        before = len(adapter.calls)
        adapter.index = index
        page.goto(base)
        page.wait_for_load_state("networkidle")
        page.get_by_label("这次学习的目标").fill(title)
        with page.expect_response(
            lambda r: r.url.endswith("/om-course-jobs") and r.request.method == "POST"
        ) as created:
            page.locator(".goal-composer").get_by_role("button", name="进入课堂", exact=True).click()
        cid = created.value.json()["course_id"]
        classroom_url = f"{base}/courses/{cid}/classroom"
        if not index and not args.step:
            expect(page.locator(".generation-notice")).to_contain_text("第 2 幕")
            expect(page.locator(".generation-notice")).to_contain_text("互动课件配置无效")
            failed = read(cid)
            assert failed["job"]["stage"] == "scene-content"
            assert len(failed["classroom"]["scenes"]) == 1
            assert "/missing-game.js" not in json.dumps(failed)
            click("继续生成")
        expect(page.locator(".progressive-header")).to_contain_text("课堂已就绪", timeout=20000)
        expect(page).to_have_url(classroom_url)
        ready = read(cid)
        if not index and not args.step:
            assert ready["classroom"]["scenes"][:1] == failed["classroom"]["scenes"]
        data = ready["classroom"]["scenes"][1]["content"]["data"]
        assert data["html"] == document(index) and data["messageProfile"] == "game-v1"
        click("下一页")
        expect(game.get_by_role("heading", name=title)).to_be_visible()
        outer_frame = page.locator(".progressive-stage iframe")
        expect(outer_frame).to_have_attribute("sandbox", "allow-scripts")
        expect(frame.locator("iframe")).to_have_attribute("sandbox", "allow-scripts")
        assert game.locator("body").evaluate("() => window.origin") == "null"
        page.locator(".progressive-navigation [data-testid=play-toggle]").click()
        expect(game.locator("#objective")).to_have_css("animation-name", "pulse-highlight")
        tooltip = game.locator(".teacher-annotation")
        expect(tooltip).to_have_text("先读目标，再开始游戏。")
        expect(tooltip).to_be_in_viewport()
        expect(tooltip).to_have_css("animation-name", "fadeIn")
        page.screenshot(path=args.output / f"annotation-{index}.png")
        expect(game.locator("#clock")).to_have_text("0")
        expect(game.locator("#feedback")).to_have_text("准备就绪")
        game.get_by_role("button", name="开始游戏").click()
        expect(game.locator("#clock")).not_to_have_text("0")
        if index:
            game.get_by_role("button", name="地图距离").click()
            game.get_by_role("button", name="°C").click()
            expect(game.locator("#feedback")).to_have_text("单位不匹配，请重试")
            game.get_by_role("button", name="km").click()
            expect(game.locator("#feedback")).to_have_text("配对成功 1/2")
            game.get_by_role("button", name="气温").click()
            game.get_by_role("button", name="°C").click()
            expect(game.locator("#feedback")).to_have_text("全部配对达成")
        else:
            game.get_by_role("button", name="检查顺序").click()
            expect(game.locator("#feedback")).to_have_text("还有逆序，继续交换")
            game.get_by_role("button", name="交换前两项").click()
            game.get_by_role("button", name="交换后两项").click()
            expect(game.locator("#board")).to_have_text("2 → 5 → 8")
            game.get_by_role("button", name="检查顺序").click()
            expect(game.locator("#feedback")).to_have_text("升序达成")
        page.screenshot(path=args.output / f"game-{index}.png")
        game.get_by_role("button", name="重新开始").click()
        expect(game.locator("#feedback")).to_have_text("准备就绪")
        expect(game.locator("#clock")).to_have_text("0")
        game.get_by_role("button", name="开始游戏").click()
        expect(game.locator("#clock")).not_to_have_text("0")
        game_frame = game.locator("#clock").element_handle().owner_frame()
        click("下一页")
        expect(frame.get_by_test_id("scene-title")).to_have_text("回顾规则")
        assert game_frame.is_detached()
        click("上一页")
        expect(game.locator("#clock")).to_have_text("0")
        game.get_by_role("button", name="开始游戏").click()
        expect(game.locator("#clock")).not_to_have_text("0")
        game_frame = game.locator("#clock").element_handle().owner_frame()
        click("课程讲义")
        assert game_frame.is_detached()
        click("返回课堂")
        expect(game.locator("#clock")).to_have_text("0")
        page.reload()
        expect(page).to_have_url(classroom_url)
        expect(game.locator("#feedback")).to_have_text("准备就绪")
        expect(game.locator("#board")).to_have_text("8 → 2 → 5" if not index else "等待选择")
        verify_reopened_course(
            page, created.value.json(), 3, len(adapter.calls) - before,
            int(index == 0 and not args.step),
        )
        print(
            f"PASS {title}: original HTML, teacher guidance, failure and success, "
            f"reset, teardown, reload {cid}",
            flush=True,
        )
    assert all(url.startswith(base + "/") and "missing-game.js" not in url for url in requests)
