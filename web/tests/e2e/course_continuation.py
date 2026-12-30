"""Fault scenarios for generation_output.py --continuation, on its isolated servers."""

import json
import re
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from os import environ
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
from account_workspace import open_account
from basic_quiz import PASSWORD
from playwright.sync_api import expect
from quiz_followup_smoke import background_dbwork

from app.services.course_future_output import FutureOutputApproval
from app.services.course_output import SETTING as OUTPUT_SETTING, require_course_output
from app.services.course_step_settlement import TerminalReceipt, settle_dispatch
from app.services.course_step_store import one, query
from app.services.deepseek_responses import _check_status
from app.services.generation_output_policy import OutputProtocol
from app.services.provider_gateway import (
    OutputFailureReason,
    ProviderError,
    ProviderErrorCode,
    RejectionEvidence,
    TextResult,
    TokenUsage,
)
from test_course_topics import BANKER, STACK, draft

CASES = {
    "R1": ("栈", 7),
    "R2": ("银行家算法", 5),
    "R3": ("栈", 8),
    "C1": ("栈", 10),
    "C2": ("银行家算法", 7),
    "NEW": ("凸透镜成像", 2),
    "LIMIT": ("栈有限重试", 2),
    "LOSS-A": ("栈失联甲", 2),
    "LOSS-B": ("栈失联乙", 2),
    "REVOKE": ("栈撤权", 2),
}
PHYSICS = (("焦点", "平行于主光轴的光经凸透镜折射后汇聚于焦点。"),
           ("物距与像距", "物体位于两倍焦距之外时，成倒立缩小的实像。"))
LABEL = re.compile(r"T167-(" + "|".join(CASES) + r")\b")


class ContinuationReplay:
    def __init__(self, harness):
        self.h = harness
        self.ledger = harness.OUT / "continuation-calls.jsonl"
        self.calls = Counter(
            (row["case"], row["kind"], row["scene"])
            for row in read_rows(self.ledger)
        )
        self.fixed = harness.Fixed()

    async def generate_structured(self, request):
        return await self.fixed.generate_structured(request)

    async def generate_text(self, request):
        system, user = (message.content for message in request.messages)
        label = LABEL.search(user)
        assert label is not None, f"Missing fixture marker for {system.splitlines()[0]}"
        case = label[1]
        title, total = CASES[case]
        lessons = BANKER if title == "银行家算法" else PHYSICS if case == "NEW" else STACK
        if system.startswith("# Scene Outline Generator"):
            kind, order = "outline", 0
        elif "edumind.course-handout.v1" in system:
            kind, order = "handout", 0
        elif system.startswith("# Simulation Widget Content Generator"):
            kind, order = "content", {"R2": 2, "R3": 5}[case]
        else:
            kind = "actions" if "Action Generator" in system else "content"
            order = int(re.search(rf"T167-{case}[^\n]*?第(\d+)幕", user)[1])
        key = case, kind, order
        self.calls[key] += 1
        visit = self.calls[key]
        with self.ledger.open("a") as log:
            print(json.dumps(dict(
                case=case, kind=kind, scene=order, visit=visit,
                at=datetime.now(UTC).isoformat(),
                attempt=str(request.output_plan.attempt) if request.output_plan else None,
                limit=request.max_output_tokens,
            )), file=log)

        if kind == "outline":
            if case in {"R1", "R2", "R3"}:
                await self.h.wait_for_release(case + "-outline")
            outlines = [
                dict(id=f"{case.lower()}-{n}", type="slide", title=f"T167-{case} {title} 第{n}幕",
                     description=title, keyPoints=[lessons[(n - 1) % 2][0]])
                for n in range(1, total + 1)
            ]
            interactive = {"R2": 2, "R3": 5}.get(case)
            if interactive:
                outlines[interactive - 1].update(
                    type="interactive", widgetType="simulation",
                    widgetOutline={"concept": f"T167-{case} {title} 第{interactive}幕"},
                )
            value = dict(courseTitle=f"T167-{case} {title}", languageDirective="中文", outlines=outlines)
        elif kind == "handout":
            outlines = json.loads(user[user.index("{"):])["outlines"]
            value = draft(lessons)
            value["core"][0]["outlineIds"] = [outlines[0]["id"]]
            value["core"][1]["outlineIds"] = [o["id"] for o in outlines[1:]]
            if case == "R2" and visit == 1:
                value["core"][0]["outlineIds"] = ["unverified-outline"]
            if case == "R2" and visit == 2:
                assert "Use only outline IDs from the supplied outline." in system
                assert "unverified-outline" not in system
        else:
            if ((case, kind, order) == ("R1", "actions", 4) and visit == 1
                    or case == "LOSS-A" and kind == "content" and order == 2 and visit <= 2
                    or case in {"LOSS-B", "REVOKE"} and kind == "content" and order == 2 and visit == 1):
                if case == "R1":
                    await self.h.wait_for_release("R1-loss")
                if case == "LOSS-A" and visit == 2:
                    await self.h.wait_for_release("LOSS-A-trial")
                raise ProviderError(ProviderErrorCode.TIMEOUT)
            if (case, kind, order) in {("R2", "content", 2), ("R3", "content", 5)} and visit == 1:
                if request.output_plan is None:
                    raise ProviderError(
                        ProviderErrorCode.INVALID_OUTPUT,
                        output_failure_reason=OutputFailureReason.OUTPUT_TOKEN_LIMIT,
                        usage=TokenUsage(11, 4096),
                    )
                raise self.h.cut()
            if case == "LIMIT" and kind == "content" and order == 1 and visit <= 3:
                _check_status(
                    httpx.Response(429, headers={"Retry-After": "2"}),
                    RejectionEvidence.RATE_LIMIT,
                )
            speech = lessons[(order - 1) % 2][1]
            if kind == "actions":
                value = [dict(type="text", content=speech)]
            elif "Simulation Widget" in system:
                value = self.fixed.simulation.simulation_html
            else:
                value = {"elements": [dict(
                    type="text", left=80, top=50, width=800, height=300,
                    content=f"<p>{speech}</p>", defaultFontName="Arial", defaultColor="#17233a",
                )]}
        return TextResult(
            value if isinstance(value, str) else json.dumps(value, ensure_ascii=False),
            self.h.MODEL, TokenUsage(11, 7),
        )


def read_rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def until(check, description, seconds=45):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(0.15)
    raise AssertionError(f"Timed out waiting for {description}")


class Exercise:
    def __init__(self, harness, browser, restart):
        self.h = harness
        self.restart = restart
        self.context = browser.new_context(viewport={"width": 1280, "height": 900})
        self.context.route("**/*", lambda route: (
            route.continue_() if route.request.url.startswith(harness.BASE + "/") else route.abort()
        ))
        self.page = self.context.new_page()
        self.page.set_default_timeout(30000)
        self.name = "Resume" + uuid4().hex[:8]
        self.courses = {}
        self.results = {}

    def dispatches(self, case=None):
        return [
            row for row in read_rows(self.h.OUT / "continuation-calls.jsonl")
            if case is None or row["case"] == case
        ]

    def rejected_attempts(self):
        if "LIMIT" not in self.courses:
            return []
        rejected = [
            row["attempt"] for row in self.dispatches("LIMIT")
            if row["kind"] == "content" and row["scene"] == 1 and row["visit"] <= 3
        ]
        assert len(rejected) == 3
        return rejected

    def release(self, label):
        (self.h.OUT / f"release-{label}").touch()

    def route(self, case, view="classroom"):
        return f"{self.h.BASE}/courses/{self.courses[case]}/{view}"

    def read(self, case, suffix=""):
        return self.h.read(self.page, self.courses[case], suffix)

    def wait_status(self, case, state, **fields):
        def match():
            observed = self.read(case)
            if observed["status"] == state and all(observed.get(k) == v for k, v in fields.items()):
                return observed
            return None

        try:
            return until(match, f"{case} {state} {fields}")
        except AssertionError as error:
            observed = self.read(case)
            raise AssertionError(f"{error}; observed {observed['status']}, "
                                 f"{observed.get('error_code')}, {observed.get('continuation')}") from error

    def create(self, case, *, historical=False, legacy_unbound=False):
        title = CASES[case][0]
        self.courses[case] = self.h.create(self.page, f"T167-{case}：逐步理解{title}。")
        if historical:
            async def disable(sessions):
                async with sessions.begin() as db:
                    await query(db, """
                        UPDATE om_course_jobs SET
                            progress=jsonb_set(progress, '{automatic_retries}', 'false'::jsonb)
                        WHERE course_id=:course
                    """, course=UUID(self.courses[case]))
            if not legacy_unbound:
                background_dbwork(disable)
            self.release(case + "-outline")

    def classroom(self, case, total, prefix=None):
        job = self.wait_status(case, "succeeded")
        scenes = self.read(case, "/classroom")["classroom"]["scenes"]
        assert job["course_id"] == self.courses[case] and len(scenes) == total
        if prefix:
            assert scenes[:len(prefix)] == prefix
        self.page.goto(self.route(case))
        expect(self.page.locator(".progressive-header")).to_contain_text(f"已完成 {total} / {total} 幕")
        expect(self.page.locator(".progressive-header")).to_contain_text("课堂已就绪")
        self.results[case] = {"classroom": total, "status": job["status"]}
        return scenes

    def attachments(self, case):
        handout = until(lambda: (
            state if (state := self.read(case, "/handout"))["status"] == "ready" else None
        ), f"{case} ready handout")
        paper = self.h.quiz.await_paper(self.page, self.courses[case])
        self.results[case].update(handout=handout["status"], quiz=paper["state"])
        return handout, paper

    def handout_retry(self):
        self.page.goto(self.route("R2", "reading"))
        button = self.page.get_by_role("button", name="重试讲义", exact=True)
        expect(button).to_be_enabled()
        button.click()
        expect(self.page.get_by_role("button", name="三、小结与思考")).to_be_visible()

    def resume(self, case, *, confirm=False, page=None):
        page = page or self.page
        if page.url != self.route(case):
            page.goto(self.route(case))
        action = page.get_by_role("button", name="继续生成", exact=True)
        expect(action).to_be_enabled(timeout=20000)
        if confirm:
            action.click()
            action = page.get_by_role("button", name="我接受重复计费风险并继续", exact=True)
        with page.expect_response(
            lambda response: response.url.endswith(f'{self.courses[case]}/resume')
            and response.request.method == "POST"
        ) as request:
            action.click()
        return request.value

    def clock(self, *cases, shift_retry=True):
        """Advance only persisted test deadlines, preserving unknown state and settlement."""
        async def move(sessions):
            async with sessions.begin() as db:
                result = {}
                for case in cases:
                    course = UUID(self.courses[case])
                    rows = (await query(db, """
                        SELECT r.attempt_id,r.reserved_bytes,r.classroom_protect_until,
                               extract(epoch from r.classroom_protect_until-a.finished_at) seconds
                        FROM om_run_settlements r JOIN om_run_attempts a ON a.id=r.attempt_id
                        JOIN om_course_jobs j ON j.id=a.job_id
                        WHERE j.course_id=:course AND r.dispatch_state='unknown'
                          AND r.classroom_protect_until>clock_timestamp()
                          AND r.released_at IS NULL
                    """, course=course)).mappings().all()
                    assert rows and all(row["seconds"] == 300 for row in rows), (case, rows)
                    for row in rows:
                        await query(db, """
                            UPDATE om_run_settlements SET
                              classroom_protect_until=clock_timestamp()-interval '1 second'
                            WHERE attempt_id=:attempt
                        """, attempt=row["attempt_id"])
                    if shift_retry:
                        await query(db, """
                            UPDATE om_run_steps SET next_at=clock_timestamp()-interval '1 second'
                            WHERE job_id=(SELECT id FROM om_course_jobs WHERE course_id=:course)
                              AND state='retry_wait'
                        """, course=course)
                    result[case] = rows
                return result

        return background_dbwork(move)

    def late(self, losses):
        async def deliver(sessions):
            async with sessions.begin() as db:
                for rows in losses.values():
                    for row in rows:
                        receipt = TerminalReceipt("provider_terminal", 1, row["reserved_bytes"], 18)
                        assert await settle_dispatch(db, row["attempt_id"], receipt)
                        assert not await settle_dispatch(db, row["attempt_id"], receipt)

        background_dbwork(deliver)

    def historical(self, *, r2_first=False, legacy_unbound=False, legacy_approved=False):
        snapshots = {}
        self.create("R1", historical=True, legacy_unbound=legacy_unbound)
        # R1's ready handout must predate the interrupted A4 request.
        until(lambda: self.read("R1", "/handout")["status"] == "ready", "R1 handout")
        self.release("R1-loss")
        for case, reason, prefix in [
            ("R1", "UNKNOWN_RESULT", 3), ("R2", "OUTPUT_TRUNCATED", 1),
            ("R3", "OUTPUT_TRUNCATED", 4),
        ]:
            if case != "R1":
                self.create(case, historical=True, legacy_unbound=legacy_unbound)
            self.wait_status(case, "failed", error_code=reason)
            view = self.read(case, "/classroom")
            scenes = view["classroom"]["scenes"]
            assert len(scenes) == prefix
            handout_state = "failed" if case == "R2" else "ready"
            handout = until(lambda: (
                row if (row := self.read(case, "/handout"))["status"] == handout_state else None
            ), f"{case} pre-continuation handout")
            assert case != "R2" or handout["error"] == "CORE_MAPPING"
            snapshots[case] = (scenes, handout)
        if legacy_unbound:
            self.verify_unbound_history(snapshots)
            if not legacy_approved:
                return
        approvals = self.approve_future() if legacy_approved else None
        self.restart(True, approvals)
        until(lambda: (self.read("R1")["continuation"] or {}).get("retry_at"), "R1 registered loss")
        self.page.goto(self.route("R1"))
        expect(self.page.get_by_role("button", name="继续生成", exact=True)).to_be_disabled()
        self.h.capture(self.page, "R1-protection")
        if legacy_approved:
            cutoff = self.read("R1")["continuation"]["retry_at"]
            self.restart(True, approvals)
            assert self.read("R1")["continuation"]["retry_at"] == cutoff
        self.page.get_by_role("button", name="下一页", exact=True).click()
        saved = self.page.frame_locator("iframe.course-classroom-player").get_by_test_id("scene-title")
        expect(saved).to_have_text(snapshots["R1"][0][1]["title"])
        losses = self.clock("R1")
        until(lambda: self.read("R1")["resume_available"], "R1 consent available")
        self.page.reload()
        expect(saved).to_have_text(snapshots["R1"][0][1]["title"])
        if r2_first:
            before = self.dispatches("R1")
            state = self.read("R2")
            assert state["continuation"]["confirm_cost"] and state["resume_available"]
            self.page.goto(self.route("R2"))
            posts = []
            self.page.on("request", lambda req: posts.append(req.url)
                         if req.url.endswith("/resume") else None)
            self.page.get_by_role("button", name="继续生成", exact=True).click()
            dialog = self.page.get_by_role("dialog", name="确认继续生成")
            expect(dialog).to_contain_text("可能再次计费")
            self.h.capture(self.page, "R2-cost")
            dialog.get_by_role("button", name="取消", exact=True).click()
            assert not posts
            accepted = self.resume("R2", confirm=True)
            assert accepted.status == 202 and len(posts) == 1
            assert accepted.request.post_data_json == {"accept_duplicate_charge": True}
            self.classroom("R2", 5, snapshots["R2"][0])
            self.h.capture(self.page, "R2-first")
            assert self.dispatches("R1") == before
            assert self.read("R1")["error_code"] == "UNKNOWN_RESULT"
            self.results["R1"] = {"extra_dispatches": 0, "status": "failed"}
            return

        before = self.dispatches("R1")
        self.page.get_by_role("button", name="继续生成", exact=True).click()
        dialog = self.page.get_by_role("dialog", name="确认继续生成")
        expect(dialog).to_contain_text("可能再次计费")
        self.h.capture(self.page, "R1-cost")
        dialog.get_by_role("button", name="取消", exact=True).click()
        assert self.dispatches("R1") == before

        second = self.context.new_page()
        second.goto(self.route("R1"))
        second.get_by_role("button", name="继续生成", exact=True).click()
        held = []
        resume_url = f"**/api/om-course-jobs/{self.courses['R1']}/resume"
        second.route(resume_url, lambda route: held.append(route), times=1)
        with second.expect_request(resume_url):
            second.get_by_role("button", name="我接受重复计费风险并继续", exact=True).click()
        accepted = self.resume("R1", confirm=True)
        assert accepted.status == 202 and accepted.json()["course_id"] == self.courses["R1"]
        with second.expect_response(resume_url) as stale:
            assert len(held) == 1
            held[0].continue_()
        assert stale.value.status == 409, stale.value.text()
        assert stale.value.json()["code"] == "COURSE_REVISION_CONFLICT"
        second.close()

        for case in ("R1", "R2", "R3"):
            scenes, handout = snapshots[case]
            if case != "R1":
                response = self.resume(case, confirm=legacy_approved)
                assert response.status == 202, response.text()
            self.classroom(case, CASES[case][1], scenes)
            if case == "R2":
                if legacy_approved:
                    handout = {**handout, "retry_available": True}
                assert self.read(case, "/handout") == handout
                paper = self.h.quiz.await_paper(self.page, self.courses[case])
                assert self.read(case, "/handout") == handout
                self.handout_retry()
                assert self.h.quiz.await_paper(self.page, self.courses[case]) == paper
            ready, _ = self.attachments(case)
            assert case == "R2" or ready == handout
            with_player = self.page.frame_locator("iframe.course-classroom-player")
            self.page.goto(self.route(case))
            expect(with_player.get_by_test_id("scene-title")).to_contain_text(f"T167-{case}")
            if case in {"R2", "R3"}:
                order = 2 if case == "R2" else 5
                self.page.get_by_role("button", name="场景", exact=True).click()
                directory = self.page.get_by_role("navigation", name="场景目录")
                directory.get_by_role("button").nth(order - 1).click()
                expect(with_player.get_by_test_id("scene-title")).to_contain_text(f"第{order}幕")
                with_player.get_by_test_id("start-playback").click()
                control = with_player.frame_locator("iframe").locator("#switches")
                expect(control).to_have_text("2")
                control.click()
                expect(control).to_have_text("3")
            self.h.capture(self.page, case + "-published")
            calls = Counter((r["kind"], r["scene"]) for r in self.dispatches(case))
            assert calls["outline", 0] == 1
            step, order = {"R1": ("actions", 4), "R2": ("content", 2), "R3": ("content", 5)}[case]
            assert calls[step, order] == 2
            for kind in ("content", "actions"):
                for scene in range(1, CASES[case][1] + 1):
                    assert calls[kind, scene] == (2 if (kind, scene) == (step, order) else 1)
            if case == "R2" and legacy_approved:
                self.restart(True, approvals)
        published = self.read("R1", "/classroom")
        self.late(losses)
        assert self.read("R1", "/classroom") == published
        if legacy_approved:
            for case, original in self.control_baselines.items():
                observed = self.control_state(case)
                assert observed == original, case

            async def read_history(sessions):
                async with sessions() as db:
                    rows = (await query(db, """
                        SELECT j.course_id, j.published_course_id,
                            j.progress ? 'generation_output_binding' AS bound
                        FROM om_course_jobs j WHERE j.course_id=ANY(CAST(:ids AS uuid[]))
                    """, ids=[UUID(cid) for cid in self.courses.values()])).mappings().all()
                    return rows

            rows = background_dbwork(read_history)
            assert len(rows) == 5
            assert all(row["course_id"] == row["published_course_id"] and not row["bound"]
                       for row in rows)
            print("PASS legacy courses retained original IDs and historical bindings stayed absent",
                  flush=True)

    def approve_future(self):
        with patch.dict(environ, {OUTPUT_SETTING: self.h.configuration()}):
            output = require_course_output(OutputProtocol.RESPONSES).responses_approval

        async def read_scopes(sessions):
            async with sessions() as db:
                rows = (await query(db, """
                    SELECT j.id AS job,j.course_id AS course,j.user_id AS owner,j.plan_revision,
                           a.id AS attempt,r.grant_id AS grant,
                           CASE WHEN s.kind='handout' THEN 'handout' ELSE 'classroom' END AS branch
                    FROM om_course_jobs j JOIN om_run_attempts a ON a.job_id=j.id
                    JOIN om_run_steps s ON s.id=a.step_id
                    JOIN om_run_settlements r ON r.attempt_id=a.settlement_ref
                    WHERE j.course_id=ANY(CAST(:ids AS uuid[]))
                      AND a.result_code IN ('UNKNOWN_RESULT','OUTPUT_TRUNCATED','CORE_MAPPING')
                """, ids=[UUID(self.courses[case]) for case in ("R1", "R2", "R3")])).mappings().all()
                assert len(rows) == 4, rows
                return [
                    FutureOutputApproval(
                        **row, output=output, token_ceiling=2_000_000,
                        expires_at=datetime.now(UTC) + timedelta(hours=1),
                    ).model_dump(mode="json")
                    for row in rows
                ]

        return json.dumps(background_dbwork(read_scopes))

    def control_state(self, case):
        classroom = self.read(case, "/classroom")
        classroom["job"].pop("continuation", None)
        return (classroom, self.read(case, "/handout"), self.h.quiz.await_paper(
            self.page, self.courses[case], state="submitted",
        ))

    def verify_unbound_history(self, snapshots):
        async def snapshot(sessions):
            async with sessions() as db:
                rows = (await query(db, """
                    SELECT j.course_id,j.progress,j.class_rev,j.handout_rev,
                           (SELECT jsonb_agg(to_jsonb(r) ORDER BY r.attempt_id)
                            FROM om_run_attempts a JOIN om_run_settlements r
                              ON a.settlement_ref=r.attempt_id WHERE a.job_id=j.id) settlements
                    FROM om_course_jobs j WHERE j.course_id=ANY(CAST(:ids AS uuid[]))
                    ORDER BY j.course_id
                """, ids=[UUID(cid) for cid in self.courses.values()])).all()
                return rows

        prior = background_dbwork(snapshot)
        assert len(prior) == 5
        for row in prior:
            assert "generation_output_binding" not in row.progress
            assert row.progress["automatic_retries"] is True
        ledger = self.h.OUT / "requests.jsonl"
        calls, old_calls = ledger.read_bytes(), self.dispatches()
        assert all(row["attempt"] is None and row["limit"] == 4096 for row in old_calls)
        controls = {case: self.control_state(case) for case in ("C1", "C2")}
        self.control_baselines = controls
        self.restart(True)
        for case in ("R2", "R3", "R1"):
            self.page.goto(self.h.BASE)
            self.page.locator(".course-card").filter(has_text=f"T167-{case}").click()
            expect(self.page).to_have_url(self.route(case))
            expect(self.page.get_by_role("button", name="继续生成", exact=True)).to_be_disabled()
            expect(self.page.locator(".generation-notice")).to_contain_text("生成服务暂不可用")
            job = self.read(case)
            assert job["continuation"]["reason"] == "service_unavailable"
            assert not job["resume_available"]
            assert self.read(case, "/classroom")["classroom"]["scenes"] == snapshots[case][0]
            self.h.capture(self.page, case + "-missing-route")
            self.results[case] = {"status": "failed", "prefix": len(snapshots[case][0]),
                                  "reason": job["continuation"]["reason"], "extra_dispatches": 0}
        self.page.goto(self.route("R2", "reading"))
        expect(self.page.get_by_text("当前无法重试讲义", exact=False)).to_be_visible()
        assert not self.read("R2", "/handout")["retry_available"]
        for case, original in controls.items():
            self.page.goto(self.h.BASE)
            self.page.locator(".course-card").filter(has_text=f"T167-{case}").click()
            expect(self.page.locator(".progressive-header")).to_contain_text("课堂已就绪")
            self.h.practice(self.page, self.courses[case])
            expect(self.page.get_by_role("heading", name="基础知识测验复盘")).to_be_visible()
            assert self.control_state(case) == original, case
            self.h.capture(self.page, case + "-submission-preserved")
        assert background_dbwork(snapshot) == prior
        assert self.dispatches() == old_calls and ledger.read_bytes() == calls

    def controls(self, *, legacy_unbound=False):
        for case in ("C1", "C2"):
            self.create(case)
            self.classroom(case, CASES[case][1])
            self.attachments(case)
        self.h.practice(self.page, self.courses["C1"])
        paper = self.page.get_by_role("region", name="课后练习")
        paper.get_by_role("radio").first.check()
        paper.locator("input[type=text]").fill("1")
        paper.locator("textarea").fill("先弹出 C，再弹出 B")
        expect(self.page.get_by_text("已自动保存")).to_be_visible()
        submission = self.h.submit(self.page, self.courses["C1"])
        self.results["C1"]["submitted_questions"] = len(submission["items"])
        if legacy_unbound:
            self.h.practice(self.page, self.courses["C2"])
            paper = self.page.get_by_role("region", name="课后练习")
            paper.get_by_role("checkbox").first.check()
            paper.get_by_role("radio").first.check()
            paper.locator("input[type=text]").fill("1")
            paper.locator("textarea").fill("验证安全序列")
            expect(self.page.get_by_text("已自动保存")).to_be_visible()
            result = self.h.submit(self.page, self.courses["C2"])
            self.results["C2"]["submitted_questions"] = len(result["items"])
        before = {case: (self.read(case, "/classroom"), self.read(case, "/handout"))
                  for case in ("C1", "C2")}
        ledger = self.h.OUT / "requests.jsonl"
        calls = ledger.read_bytes()
        self.page.goto(self.h.BASE)
        self.page.get_by_label(f"账号菜单：{self.name}").click()
        self.page.get_by_role("button", name="退出登录", exact=True).click()
        open_account(self.page, "登录", self.name, PASSWORD)
        for case in ("R1", "R2", "R3", "C1", "C2"):
            if case not in self.courses:
                continue
            self.page.goto(self.h.BASE)
            card = self.page.locator(".course-card").filter(has_text=f"T167-{case}")
            expect(card).to_have_count(1)
            card.click()
            expect(self.page).to_have_url(re.compile(
                rf"{re.escape(self.h.BASE)}/courses/{self.courses[case]}/(classroom|reading|practice)"
            ))
            expect(self.page.locator(".progressive-header")).to_contain_text("课堂已就绪")
        assert {case: (self.read(case, "/classroom"), self.read(case, "/handout"))
                for case in ("C1", "C2")} == before
        self.h.practice(self.page, self.courses["C1"])
        expect(self.page.get_by_role("heading", name="基础知识测验复盘")).to_be_visible()
        assert self.h.quiz.await_paper(self.page, self.courses["C1"], state="submitted")[
            "submission_id"
        ] == submission["submission_id"]
        assert ledger.read_bytes() == calls
        self.h.capture(self.page, "C1-reopened-quiz")

    def bounded(self):
        self.create("LIMIT")
        expect(self.page.get_by_text("自动恢复中", exact=False)).to_be_visible()
        self.h.capture(self.page, "limited-retry")
        paused = self.wait_status("LIMIT", "failed")
        assert not paused["auto_recovering"], paused
        if not paused["resume_available"]:
            assert paused["continuation"]["reason"] == "provider_cooling", paused
        self.wait_status("LIMIT", "failed", resume_available=True)
        assert len([r for r in self.dispatches("LIMIT") if r["kind"] == "content"]) == 3
        accepted = self.resume("LIMIT")
        assert accepted.status == 202, accepted.text()
        self.classroom("LIMIT", 2)
        first_scene = [r for r in self.dispatches("LIMIT") if (r["kind"], r["scene"]) == ("content", 1)]
        assert len(first_scene) == 4
        for before, after in zip(first_scene[:2], first_scene[1:3], strict=True):
            gap = datetime.fromisoformat(after["at"]) - datetime.fromisoformat(before["at"])
            assert gap.total_seconds() >= 2

    def capacity(self, label):
        async def read_capacity(sessions):
            async with sessions() as db:
                return dict(await one(db, """
                    SELECT
                      (SELECT count(*) FROM om_run_branches
                       WHERE branch='classroom' AND state='running' AND holder IS NOT NULL) live,
                      (SELECT count(*) FROM om_run_slots s
                       JOIN om_run_pools p ON p.id=s.pool_id
                       JOIN om_run_settlements r ON r.attempt_id=s.attempt_id
                       WHERE p.scope='provider' AND r.released_at IS NULL
                         AND r.dispatch_state='unknown') unknown,
                      (SELECT count(*) FROM om_run_pools p
                       JOIN om_run_settlements r ON r.attempt_id=p.classroom_probe
                       WHERE p.scope='provider' AND r.released_at IS NULL
                         AND r.dispatch_state IN ('reserved','dispatching')) probes
                """))

        sample = background_dbwork(read_capacity)
        print("Capacity", label, sample, flush=True)
        return sample

    def wait_loss(self, case):
        def waiting():
            job = self.read(case)
            continuation = job.get("continuation") or {}
            return job if continuation.get("reason") == "protection_wait" else None

        return until(waiting, f"{case} protection")

    def double_loss(self):
        self.create("LOSS-A")
        self.wait_loss("LOSS-A")
        self.create("LOSS-B")
        self.wait_loss("LOSS-B")
        prefixes = {
            case: self.read(case, "/classroom")["classroom"]["scenes"]
            for case in ("LOSS-A", "LOSS-B")
        }
        assert all(len(scenes) == 1 for scenes in prefixes.values())
        sample = self.capacity("two-unknown")
        assert sample == {"live": 0, "unknown": 2, "probes": 0}, sample
        before = {case: self.wait_loss(case)["continuation"]["retry_at"] for case in prefixes}
        self.restart(True)
        assert {case: self.wait_loss(case)["continuation"]["retry_at"] for case in prefixes} == before
        assert not self.dispatches("NEW")
        self.page.goto(self.route("LOSS-A"))
        expect(self.page.get_by_text("自动恢复中", exact=False)).to_be_visible()
        self.h.capture(self.page, "two-unknown")
        losses = self.clock("LOSS-A")
        until(lambda: any(
            row["kind"] == "content" and row["scene"] == 2 and row["visit"] == 2
            for row in self.dispatches("LOSS-A")
        ), "same-pool trial")
        trial = self.capacity("one-trial")
        assert trial["probes"] == 1 and trial["unknown"] == 2 and trial["live"] == 1, trial
        self.create("NEW")
        start = time.monotonic()
        expect(self.page.locator(".progressive-header")).not_to_contain_text("课堂已就绪")
        until(lambda: self.read("NEW")["status"] == "queued", "new course queued behind protection")
        assert not self.dispatches("NEW")
        self.release("LOSS-A-trial")
        again = self.wait_loss("LOSS-A")["continuation"]["retry_at"]
        assert (datetime.fromisoformat(again) - datetime.fromisoformat(before["LOSS-A"])
                ).total_seconds() > 0
        assert self.capacity("trial-lost") == {"live": 0, "unknown": 3, "probes": 0}
        assert not self.dispatches("NEW")
        losses["LOSS-A"].extend(self.clock("LOSS-A")["LOSS-A"])
        losses.update(self.clock("LOSS-B"))
        self.classroom("NEW", 2)
        waited = time.monotonic() - start
        assert "凸透镜" in json.dumps(self.read("NEW", "/classroom"), ensure_ascii=False)
        for case in ("LOSS-A", "LOSS-B"):
            self.classroom(case, 2, prefixes[case])
        published = {case: self.read(case, "/classroom") for case in prefixes}
        self.late(losses)
        assert {case: self.read(case, "/classroom") for case in prefixes} == published
        self.results["overlap"] = {
            "new_course_wait_seconds_with_controlled_clock": round(waited, 3),
            "protection_seconds": 300,
            "samples": [sample, trial],
        }

    def revoked(self):
        self.create("REVOKE")
        self.wait_loss("REVOKE")
        rows = self.dispatches("REVOKE")

        async def revoke(sessions):
            async with sessions.begin() as db:
                await query(db, """
                    UPDATE om_run_grants SET revoked=true WHERE id IN (
                      SELECT b.grant_id FROM om_run_branches b
                      JOIN om_course_jobs j ON j.id=b.job_id WHERE j.course_id=:course
                    )
                """, course=UUID(self.courses["REVOKE"]))

        background_dbwork(revoke)
        losses = self.clock("REVOKE")
        blocked = self.wait_status("REVOKE", "failed", resume_available=False)
        assert blocked["continuation"]["reason"] == "authorization_required", blocked
        self.page.reload()
        expect(self.page.get_by_role("button", name="继续生成", exact=True)).to_be_disabled()
        expect(self.page.locator(".generation-notice")).to_contain_text("生成授权不足")
        assert self.dispatches("REVOKE") == rows
        self.late(losses)
        assert self.dispatches("REVOKE") == rows
        self.results["REVOKE"] = {"status": blocked["status"], "extra_dispatches": 0}
        self.h.capture(self.page, "revoked")

    def run(self, faults_only=False, r2_first=False, legacy_unbound=False, legacy_approved=False):
        expect.set_options(timeout=20000)
        self.page.goto(self.h.BASE, wait_until="networkidle")
        open_account(self.page, "注册", self.name, PASSWORD)
        if legacy_unbound or legacy_approved:
            self.controls(legacy_unbound=True)
            self.historical(
                legacy_unbound=True, legacy_approved=legacy_approved, r2_first=r2_first,
            )
        elif r2_first:
            self.historical(r2_first=True)
        elif not faults_only:
            self.historical()
            self.controls()
        else:
            self.restart(True)
        if not (r2_first or legacy_unbound or legacy_approved):
            self.bounded()
            self.double_loss()
            self.revoked()
        (self.h.OUT / "continuation-outcome.json").write_text(
            json.dumps(self.results, ensure_ascii=False, indent=2) + "\n",
        )
