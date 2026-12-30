"""Bounded classroom interruption with real dispatch, authorization and quiz preparation."""

import asyncio
import json
import threading
from uuid import uuid4

from account_workspace import open_account
from playwright.sync_api import expect
from test_basic_quiz_generation import BANKER_QUIZ
from test_basic_quiz_worker import FixedQuizGateway
from test_course_topics import BANKER

from app.services.provider_gateway import (
    ProviderError,
    ProviderErrorCode,
    RejectionEvidence,
    TextResult,
    TokenUsage,
)

TITLE = "银行家算法"


class ClassroomQuiz(FixedQuizGateway):
    """Bind synthetic quiz citations to the IDs issued by the real classroom worker."""

    async def generate_structured(self, request):
        result = await super().generate_structured(request)
        if request.stage == "topics":
            scenes = json.loads(request.prompt.messages[1].content)["scenes"]
            for topic in result.value["topics"]:
                ref = topic["scenes"][0]
                ref["scene_id"] = next(scene["id"] for scene in scenes
                                       if any(ref["quote"] in line for line in scene["narration"]))
        print("fixed classroom quiz", request.stage, flush=True)
        return result


class LibraryAdapter(ClassroomQuiz):
    def __init__(self):
        super().__init__(lessons=BANKER, questions=BANKER_QUIZ)
        self.start = threading.Event()
        self.previewed = threading.Event()
        self.resume = threading.Event()
        self.completed = 0
        self.rejected = 0

    async def generate_text(self, request):
        system, user = [m.content for m in request.messages]
        order = self.completed + 1
        speech = BANKER[(order - 1) % 2][1]
        if "edumind.course-handout.v1" in system:
            from test_course_topics import draft
            value = draft(BANKER)
            outlines = json.loads(user[user.index("{"):])["outlines"]
            value["core"][0]["outlineIds"] = [outlines[0]["id"]]
            value["core"][1]["outlineIds"] = [outline["id"] for outline in outlines[1:]]
        elif system.startswith("# Scene Outline Generator"):
            assert TITLE in user
            value = dict(courseTitle=TITLE, languageDirective="中文", outlines=[
                dict(id=f"outline-{i}", type="slide", title=f"安全性检查 {i}",
                     description=TITLE, keyPoints=[TITLE]) for i in range(1, 11)
            ])
        elif system.startswith("# Slide Content Generator"):
            gate = self.start if order == 1 else self.previewed
            while not gate.is_set():
                await asyncio.sleep(.05)
            if order == 9 and not self.resume.is_set():
                self.rejected += 1
                raise ProviderError(ProviderErrorCode.RATE_LIMITED, rejection=RejectionEvidence.RATE_LIMIT)
            value = dict(elements=[dict(type="text", left=80, top=50, width=800, height=100,
                                       content=f"<p>{speech}</p>", defaultFontName="Arial", defaultColor="#17233a")])
        else:
            assert system.startswith("# Slide Action Generator"), system[:50]
            value = [dict(type="text", content=speech)]
            self.completed += 1
        return TextResult(json.dumps(value, ensure_ascii=False), "fixed", TokenUsage(12, 7))


def verify(page, args, adapter, base):
    import native_skills
    import quiz_followup_smoke

    quiz_followup_smoke.BASE = base
    page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(base + "/") else route.abort())
    page.goto(base, wait_until="networkidle")
    open_account(page, "注册", "Library" + uuid4().hex[:8], "synthetic library password")
    goal = native_skills.EXAMPLES[0][0] if args.skills else TITLE
    page.get_by_label("这次学习的目标").fill(goal)
    with page.expect_response(lambda r: r.url.endswith("/api/om-course-jobs") and r.request.method == "POST") as submitted:
        page.locator(".goal-composer").get_by_role("button", name="进入课堂", exact=True).click()
    assert submitted.value.status == 202, submitted.value.text()
    assert submitted.value.request.post_data_json == {"goal": goal}
    cid = submitted.value.json()["course_id"]
    url = base + f"/courses/{cid}/classroom"
    expect(page).to_have_url(url)
    if args.skills:
        assert submitted.value.json()["task_engine_mode"] is False
        expect(page.locator(".progressive-header")).to_contain_text("课堂已就绪", timeout=60000)
        frame = page.frame_locator("iframe.course-classroom-player")
        expect(frame.get_by_test_id("scene-title")).to_have_text("环节 1")
        frame.get_by_role("button", name="播放课堂").click()
        page.get_by_role("button", name="下一页", exact=True).click()
        expect(frame.frame_locator("iframe").locator("#progress-display")).to_have_text("0/2")
        quiz_followup_smoke.await_paper(page, cid)
        page.screenshot(path=args.output / "skill-player.png")
        print("PASS procedural skill scene 2 and automatic quiz ready", cid, flush=True)
        return

    page.goto(base)
    card = page.locator(f'[data-course-id="{cid}"]')
    try:
        expect(card.locator(".cover")).to_contain_text("EduMind")
        page.screenshot(path=args.output / "before.png")
    finally:
        adapter.start.set()
    try:
        expect(card.locator("img")).to_be_visible(timeout=45000)
        expect(card).to_contain_text("1/10 幕")
        page.screenshot(path=args.output / "first.png")
    finally:
        adapter.previewed.set()
    expect(card).to_contain_text("生成失败 8/10 幕", timeout=90000)
    expect(card.locator("img")).to_be_visible()
    page.screenshot(path=args.output / "interrupted.png")
    page.reload()
    expect(card.locator("img")).to_be_visible()
    card.click()
    expect(page).to_have_url(url)
    resume = page.get_by_role("button", name="继续生成", exact=True)
    expect(resume).to_be_enabled(timeout=30000)
    assert adapter.completed == 8 and adapter.rejected
    adapter.resume.set()
    with page.expect_response(lambda r: r.url.endswith("/resume")) as accepted:
        resume.click()
    assert accepted.value.status == 202, accepted.value.text()
    expect(page.locator(".progressive-header")).to_contain_text("课堂已就绪", timeout=60000)
    quiz_followup_smoke.await_paper(page, cid)
    assert adapter.completed == 10 and adapter.stages == ["topics", "questions", "review"], adapter.stages
    page.reload()
    expect(page.locator("iframe.course-classroom-player")).to_be_visible()
    page.goto(base)
    expect(card.locator(".ready")).to_have_text("10 幕")
    expect(card.locator("img")).to_be_visible()
    print("PASS", cid, "default → PNG → 8/10 → resume → 10/10", adapter.stages, flush=True)
