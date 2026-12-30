"""Fixed Provider responses for local coding in the shared classroom harness."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

from playwright.sync_api import expect
from sqlalchemy.ext.asyncio import async_sessionmaker

from om_course_checkpoint import verify_reopened_course

from app.core.database import create_database_engine
from app.models.course_generation_job import CourseGenerationJob
from app.services.generated_classrooms import save_generated_classroom
from app.services.provider_gateway import TextResult, TokenUsage

EXAMPLES = [
    (
        "Python 文本处理",
        "python",
        "Red red BLUE",
        "2",
        "3",
        "def solution(s):\n    return len(set(s.lower().split()))",
        "def solution(s):\n    return len(set(s.split()))",
    ),
    (
        "JavaScript 数组求和",
        "javascript",
        "2 -3 5",
        "4",
        "10",
        "function solution(s) { return s.trim().split(/\\s+/).map(Number)"
        ".reduce((a, b) => a + b, 0); }",
        "function solution(s) { return s.trim().split(/\\s+/).map(Number)"
        ".reduce((a, b) => a + Math.abs(b), 0); }",
    ),
    ("C 语言执行预检", "c", "", "", "", "", ""),
]
HTML_MARKER = "PRIVATE_EDITOR_MARKER"
SOLUTION_MARKER = "PRIVATE_REFERENCE_MARKER"
LOCAL_MARKER = "student-change-private-83"


class CodeAdapter:
    def __init__(self):
        self.index = 0
        self.calls = []
        self.documents = {}
        self.reference_in_hint = False

    async def generate_text(self, request):
        system, user = [message.content for message in request.messages]
        title, language, sample, expected, _, starter, _ = EXAMPLES[self.index]
        assert HTML_MARKER not in user and SOLUTION_MARKER not in user and LOCAL_MARKER not in user
        if "edumind.course-handout.v1" in system:
            handout_input = json.loads(user[user.index("{") :])
            outline_id = handout_input["outlines"][0]["id"]
            value = dict(
                version="edumind.course-handout.v1",
                summary=title,
                reading=[],
                core=[
                    dict(
                        title=title,
                        paragraphs=["输入为一行文本。"],
                        outlineIds=[item["id"] for item in handout_input["outlines"]],
                    )
                ],
                cases=[dict(outlineId=outline_id, question="如何处理给出的文本？")],
                reflection=dict(
                    question="如何处理空值？", hint="查看公开用例", analysis="结果为 0。"
                ),
            )
        elif system.startswith("# Scene Outline Generator"):
            value = dict(
                courseTitle=title,
                languageDirective="简体中文",
                outlines=[
                    dict(
                        id="code-lab",
                        type="interactive",
                        widgetType="code",
                        title=title,
                        description="练习一行文本输入",
                        keyPoints=["返回结果"],
                        widgetOutline=dict(language=language),
                    ),
                    dict(
                        id="recap",
                        type="slide",
                        title="C 例程阅读",
                        description="阅读示例",
                        keyPoints=["返回值"],
                        requiredElements=["code"],
                    ),
                ],
            )
        elif "# Code Playground Widget Generator" in system:
            comment = "#" if language == "python" else "//"
            solution = starter + f"\n{comment} {SOLUTION_MARKER}"
            config = dict(
                type="code",
                language=language,
                starterCode=starter,
                description="请修改程序并比较结果。",
                testCases=[
                    dict(id="one", input=sample, expected=expected, description="普通输入"),
                    dict(id="empty", input="", expected="0", description="空输入"),
                ],
                hints=[f"参考：\n{solution}" if self.reference_in_hint else "注意空输入。"],
                solution=solution,
            )
            value = (
                f"<html><body><p>{HTML_MARKER}</p>"
                '<script type="application/json" id="widget-config">'
                + json.dumps(config)
                + "</script></body></html>"
            )
            self.documents[self.index] = (value, solution)
        elif system.startswith("# Interactive Scene Action Generator"):
            assert "code-editor" in user
            value = [
                dict(
                    type="action",
                    name="widget_annotation",
                    params=dict(target="#code-editor", content="从代码区检查输入。"),
                ),
                dict(type="text", content="请先阅读函数，再自行运行用例。"),
            ]
        elif system.startswith("# Slide Content Generator"):
            value = dict(
                elements=[
                    dict(
                        id="c",
                        type="code",
                        left=80,
                        top=100,
                        width=800,
                        height=300,
                        language="c",
                        lines=[dict(id="l1", content="int main(void) { return 0; }")],
                    )
                ]
            )
        else:
            assert system.startswith("# Slide Action Generator"), system.splitlines()[0]
            value = [dict(type="text", content="这里展示 C 代码。")]
        self.calls.append(system.splitlines()[0])
        return TextResult(
            value if isinstance(value, str) else json.dumps(value), "fixed", TokenUsage(15, 8)
        )


def private_record(cid):
    async def read():
        engine = create_database_engine()
        try:
            async with async_sessionmaker(engine, expire_on_commit=False)() as db:
                from sqlalchemy import select

                progress = (
                    await db.execute(
                        select(CourseGenerationJob.progress).where(
                            CourseGenerationJob.course_id == UUID(cid)
                        )
                    )
                ).scalar_one()
                return list(progress["code_lab_sources"].values())
        finally:
            await engine.dispose()

    with ThreadPoolExecutor(1) as pool:
        return pool.submit(lambda: asyncio.run(read())).result()


def replay(page, args, adapter, base):
    requests = []
    page.on("request", lambda request: requests.append((request.url, request.post_data or "")))
    page.route(
        "**/*",
        lambda route: route.continue_()
        if route.request.url.startswith(base + "/")
        else route.abort(),
    )
    editor = page.get_by_role("textbox", name="代码")
    result = page.locator("#code-output")
    runtime = page.get_by_title("本地编程运行环境")

    def click(name):
        page.get_by_role("button", name=name, exact=True).click()

    for index, (title, language, _, _, wrong, starter, changed) in enumerate(EXAMPLES):
        adapter.index = index
        adapter.reference_in_hint = not args.step and language in ("python", "javascript")
        calls_before = len(adapter.calls)
        page.goto(base)
        page.wait_for_load_state("networkidle")
        page.get_by_label("这次学习的目标").fill(title)
        with page.expect_response(
            lambda r: r.url.endswith("/om-course-jobs") and r.request.method == "POST"
        ) as created:
            page.locator(".goal-composer").get_by_role("button", name="进入课堂", exact=True).click()
        cid = created.value.json()["course_id"]
        classroom = f"{base}/courses/{cid}/classroom"
        expect(page).to_have_url(classroom)
        if language == "c":
            expect(page.locator(".generation-notice")).to_contain_text("暂不支持这类互动内容")
            expect(page.locator(".generation-notice")).not_to_contain_text("interactive/code/c")
            job = page.evaluate("async id => (await fetch('/api/om-course-jobs/'+id)).json()", cid)
            assert job["progress"]["issues"][0]["capability"] == "interactive/code/c"
            expect(runtime).to_have_count(0)
            break

        if not args.step:
            notice = page.locator(".generation-notice")
            expect(notice).to_contain_text("互动课件配置无效")
            expect(notice).not_to_contain_text(SOLUTION_MARKER)
            failed = page.evaluate(
                "async id => (await fetch('/api/om-course-jobs/' + id + '/classroom')).json()", cid
            )
            assert failed["job"]["stage"] == "scene-content"
            assert failed["job"]["progress"]["completed"] == 0
            assert failed["classroom"]["scenes"] == []
            assert SOLUTION_MARKER not in json.dumps(failed)
            assert not any(
                name.startswith("# Interactive Scene Action Generator")
                for name in adapter.calls[calls_before:]
            )
            adapter.reference_in_hint = False
            page.reload()
            expect(notice).to_contain_text("互动课件配置无效")
            click("继续生成")
        expect(page.locator(".progressive-header")).to_contain_text("课堂已就绪", timeout=20000)
        expect(page).to_have_url(classroom)
        expect(editor).to_have_value(starter)
        page.locator("#code-hints summary").click()
        expect(page.locator("#code-hints")).to_contain_text("注意空输入。")
        expect(page.locator("#code-hints")).not_to_contain_text(SOLUTION_MARKER)
        expect(runtime).to_have_count(0)
        page.locator(".progressive-navigation [data-testid=play-toggle]").click()
        expect(page.get_by_text("从代码区检查输入。", exact=True)).to_be_visible()
        expect(editor.locator("..")).to_have_class("highlighted")
        expect(runtime).to_have_count(0)
        click("运行公开测试")
        expect(result).to_contain_text("普通输入 · 通过")
        expect(result).to_contain_text("空输入 · 通过")
        editor.fill(changed)
        click("运行公开测试")
        expect(result).to_contain_text("普通输入 · 结果不符")
        expect(result).to_contain_text(json.dumps(wrong))
        expect(result).to_contain_text("空输入 · 通过")
        editor.fill(starter)
        click("运行公开测试")
        expect(result).to_contain_text("空输入 · 通过")
        expect(result).to_contain_text("普通输入 · 通过")
        manual_input, manual_result = (
            ("Cat CAT dog tree", "3") if language == "python" else ("8 -1", "7")
        )
        page.get_by_role("textbox", name="输入文本").fill(manual_input)
        click("运行")
        expect(result).to_contain_text(json.dumps(manual_result))
        loop = (
            "def solution(s):\n    while True: pass"
            if language == "python"
            else "function solution(s) { while (true) {} }"
        )
        editor.fill(loop + ("\n# " if language == "python" else "\n// ") + LOCAL_MARKER)
        click("运行")
        expect(runtime).to_have_count(1)
        click("下一页")
        expect(runtime).to_have_count(0)
        expect(editor).to_have_count(0)
        slide = page.frame_locator(".progressive-stage iframe.course-classroom-player")
        expect(slide.get_by_text("int main(void) { return 0; }")).to_be_visible()
        click("上一页")
        expect(editor).to_have_value(starter)
        editor.fill(loop)
        click("运行")
        expect(runtime).to_have_count(1)
        click("课程讲义")
        expect(runtime).to_have_count(0)
        click("二、详细案例")
        page.get_by_role("button", name="查看第 1 幕", exact=False).click()
        preview = page.get_by_role("dialog")
        expect(preview.get_by_role("button", name="运行", exact=True)).to_be_disabled()
        expect(preview.get_by_role("textbox", name="代码")).to_have_value(starter)
        expect(runtime).to_have_count(0)
        click("返回讲义")
        click("返回课堂")
        page.reload()
        expect(page).to_have_url(classroom)
        expect(editor).to_have_value(starter)
        expect(page.get_by_role("textbox", name="输入文本")).to_have_value("")
        expect(runtime).to_have_count(0)
        public = page.evaluate(
            """async id => {
            const paths = ['/api/om-course-jobs/' + id + '/classroom', '/api/free-courses/' + id];
            return Promise.all(paths.map(path => fetch(path).then(r => r.text())));
        }""",
            cid,
        )
        for body in public:
            assert not any(
                marker in body for marker in (LOCAL_MARKER, SOLUTION_MARKER, HTML_MARKER)
            )
        html, solution = adapter.documents[index]
        assert private_record(cid) == [dict(html=html, solution=solution)]
        assert LOCAL_MARKER not in page.evaluate(
            "JSON.stringify(localStorage) + JSON.stringify(sessionStorage)"
        )
        verify_reopened_course(
            page, created.value.json(), 2, len(adapter.calls) - calls_before, int(not args.step)
        )
        page.screenshot(path=args.output / f"{language}.png")
        prior = "" if args.step else "rejected leaked reference before actions and resumed; "
        print(
            f"PASS {language}: {prior}guided, edited, retested, switched, previewed and reopened {cid}",
            flush=True,
        )

    assert all(
        url.startswith(base + "/") and LOCAL_MARKER not in url + body for url, body in requests
    )
    print(
        "PASS unsupported C preflight, no student code upload, and original sources private",
        flush=True,
    )

    owner = page.evaluate("async () => (await (await fetch('/api/auth/session')).json()).user.id")
    legacy_id = uuid4()

    async def seed_legacy():
        from test_generated_classrooms import widget_artifact

        engine = create_database_engine()
        try:
            async with async_sessionmaker(engine).begin() as db:
                title = "旧版头插法固定样例"
                await save_generated_classroom(
                    db, UUID(owner), legacy_id, title, widget_artifact(legacy_id, title)
                )
        finally:
            await engine.dispose()

    with ThreadPoolExecutor(1) as pool:
        pool.submit(lambda: asyncio.run(seed_legacy())).result()
    legacy_url = f"{base}/courses/{legacy_id}/classroom"
    page.goto(legacy_url)
    legacy_player = page.frame_locator(".course-classroom-player")
    widget = legacy_player.frame_locator("iframe")
    next_pointer = widget.get_by_role("button", name="node->next = head")
    head_pointer = widget.get_by_role("button", name="head = node")
    expect(widget.locator("#chain")).to_have_text("head → NULL")
    legacy_player.get_by_test_id("start-playback").click()
    head_pointer.click()
    expect(widget.locator("#chain")).to_have_text("head → 4")
    next_pointer.click()
    expect(widget.locator("#chain")).to_have_text("head → 4 ↺")
    widget.get_by_role("button", name="重试本次插入").click()
    for _ in range(2):
        next_pointer.click()
        head_pointer.click()
    expect(widget.locator("#chain")).to_have_text("head → 7 → 4 → NULL")
    page.reload()
    expect(page).to_have_url(legacy_url)
    expect(widget.locator("#chain")).to_have_text("head → NULL")
    print("PASS legacy C pointer order, self-loop, and reopen", flush=True)
