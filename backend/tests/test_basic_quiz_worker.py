"""Exercise quiz-only scheduling, capacity and recovery on isolated PostgreSQL."""

import asyncio
import json
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_basic_quiz_generation import BANKER_QUIZ, STACK_QUIZ, item
from test_course_topics import BANKER, STACK, candidate, material, user
from test_deepseek_responses import adapter as responses_adapter
from test_deepseek_responses import response as responses_body
from test_free_course_api import dbwork, migrate  # noqa: F401

from app.agents.basic_quiz_item_review import QUIZ_ITEM_REVIEW_POLICY, ItemReviewPlan
from app.agents.review_schema import ReviewSchemaError
from app.api.basic_quiz import _status
from app.services import basic_quiz_store, basic_quiz_worker
from app.services.basic_quiz_preparation import enqueue_preparation, grant_quiz_stage, preparation
from app.services.basic_quiz_schema import (
    QuestionSet,
    QuizBuildError,
    ValidQuestion,
    parse_question_batch,
)
from app.services.basic_quiz_store import (
    read_candidate,
    read_paper,
    read_quiz_context,
    save_candidate,
)
from app.services.basic_quiz_worker import dispatch_next, recover_preparations
from app.services.course_runtime import activate_dispatch
from app.services.course_step_settlement import TerminalReceipt, settle_dispatch
from app.services.course_step_store import one, query
from app.services.course_topics import read_topic_work
from app.services.free_course_snapshots import SnapshotError
from app.services.generated_classrooms import save_generated_classroom
from app.services.provider_gateway import (
    ProviderError,
    ProviderErrorCode,
    ProviderGateway,
    RejectionEvidence,
    StructuredResult,
    TokenUsage,
)


def passing_item_audit(request):
    return item_audit_for(json.loads(request.prompt.messages[-1].content))


def item_audit_for(payload):
    return {
        "review_version": QUIZ_ITEM_REVIEW_POLICY,
        "material_version": payload["material_version"],
        "batch_digest": payload["batch_digest"],
        "combination": "checked",
        "items": [
            {"address": item["address"], "verdict": "pass", "issues": []}
            for item in payload["items"]
            if item["review_item"]
        ],
        "relationships": [],
    }


class FixedQuizGateway:
    def __init__(self, *, lessons=STACK, questions=STACK_QUIZ):
        self.lessons = lessons
        self.questions = questions
        self.stages = []
        self.refuse_stage = None
        self.pause_stage = None
        self.question_requests = []
        self.repair_response = lambda _: {"items": []}
        self.review_requests = []
        self.review_response = passing_item_audit
        self.sent = asyncio.Event()
        self.release = asyncio.Event()

    async def generate_structured(self, request):
        stage = request.stage
        self.stages.append(stage)
        if self.pause_stage == stage:
            self.sent.set()
            await self.release.wait()
        if self.refuse_stage == stage:
            raise ProviderError(
                ProviderErrorCode.RATE_LIMITED, rejection=RejectionEvidence.RATE_LIMIT
            )
        if stage == "review":
            self.review_requests.append(request)
            return StructuredResult(self.review_response(request), "fixed-quiz", TokenUsage(13, 7))
        if stage == "questions":
            self.question_requests.append(request)
            if "basic-quiz-repair-v1" in request.prompt.messages[0].content:
                return StructuredResult(self.repair_response(request), "fixed", TokenUsage(13, 7))
        result = {
            "topics": {
                "topics": [
                    candidate(*lesson, scene=f"scene-{i}")
                    for i, lesson in enumerate(self.lessons, 1)
                ]
            },
            "questions": self.questions,
        }[stage]
        return StructuredResult(result, "fixed-quiz", TokenUsage(13, 7))

    def gateway(self):
        return ProviderGateway(self)


async def publication(sessions, *, automatic, title="栈", lessons=STACK):
    owner, course = uuid4(), uuid4()
    goal = f"理解{title}基本行为"
    result = material(course, title, lessons)
    async with sessions.begin() as db:
        await activate_dispatch(db, drained=True)
        db.add(user(owner))
        await db.flush()
        await save_generated_classroom(db, owner, course, goal, result, prepare_quiz=automatic)
        await save_generated_classroom(db, owner, course, goal, result, prepare_quiz=automatic)
        work = await read_topic_work(db, owner, course)
        version = work.source.version
        await query(
            db,
            """
            INSERT INTO om_course_jobs(id,user_id,course_id,published_course_id,
              idempotency_key,goal,state,progress)
            VALUES (:job,:owner,:course,:course,:key,:goal,'succeeded',
              '{"handout":{"status":"failed","error":"BUDGET"}}')
        """,
            job=uuid4(),
            owner=owner,
            course=course,
            goal=goal,
            key=str(course),
        )
    return owner, course, version


async def grant(sessions, owner, course, version, stage):
    async with sessions.begin() as db:
        return await grant_quiz_stage(
            db,
            owner,
            course,
            version,
            stage,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=3),
            call_limit=3,
            byte_limit=500000,
            token_limit=500000,
        )


async def status(sessions, course, version):
    async with sessions() as db:
        return await preparation(db, course, version)


async def manual(sessions, owner, course, generation):
    async with sessions.begin() as db:
        work = await read_topic_work(db, owner, course)
        try:
            return await enqueue_preparation(db, owner, work, generation)
        except SnapshotError as error:
            return error.code


async def dispatch(sessions, adapter):
    return await dispatch_next(sessions, gateway_factory=adapter.gateway)


def test_published_notice_creates_one_paper_with_independent_stage_budgets():
    async def run(sessions):
        owner, course, version = await publication(sessions, automatic=True)
        adapter = FixedQuizGateway()
        assert not await dispatch(sessions, adapter)
        assert await status(sessions, course, version) is None
        assert adapter.stages == []
        grants = [
            await grant(sessions, owner, course, version, stage)
            for stage in ("topics", "questions", "review")
        ]
        # Multiple consumers can see the same notice, but only one owns any attempt.
        for _ in range(3):
            await asyncio.gather(dispatch(sessions, adapter), dispatch(sessions, adapter))
        assert not await dispatch(sessions, adapter)
        assert adapter.stages == ["topics", "questions", "review"]
        row = await status(sessions, course, version)
        assert row["state"] == "ready" and row["generation"] == 1
        async with sessions() as db:
            context = await read_quiz_context(db, owner, course)
            paper = await read_paper(db, owner, context)
            assert len(paper.questions) == 3
            for grant_id in grants:
                used = await one(
                    db, "SELECT used_calls,used_tokens FROM om_run_grants WHERE id=:id", id=grant_id
                )
                assert tuple(used.values()) == (1, 20)
            room = await one(
                db,
                """
                SELECT state,progress->'handout' AS handout
                FROM om_course_jobs WHERE course_id=:course
            """,
                course=course,
            )
            assert room["state"] == "succeeded"
            assert room["handout"] == {"status": "failed", "error": "BUDGET"}

    dbwork(run)


def test_historical_manual_prepare_resumes_only_refused_stage():
    async def run(sessions):
        owner, course, version = await publication(sessions, automatic=False)
        for stage in ("topics", "questions", "review"):
            await grant(sessions, owner, course, version, stage)
        adapter = FixedQuizGateway()
        assert not await dispatch(sessions, adapter)
        assert (await manual(sessions, owner, course, 0))["generation"] == 1
        assert await dispatch(sessions, adapter)
        adapter.refuse_stage = "questions"
        assert await dispatch(sessions, adapter)
        failed = await status(sessions, course, version)
        assert failed["state"] == "failed" and failed["retryable"]
        assert not await dispatch(sessions, adapter)
        attempts = await asyncio.gather(
            manual(sessions, owner, course, 1), manual(sessions, owner, course, 1)
        )
        assert [item for item in attempts if isinstance(item, str)] == ["STALE_GENERATION"]
        assert [item["generation"] for item in attempts if not isinstance(item, str)] == [2]
        adapter.refuse_stage = None
        assert await dispatch(sessions, adapter)
        assert await dispatch(sessions, adapter)
        assert adapter.stages == ["topics", "questions", "questions", "review"]
        assert (await status(sessions, course, version))["state"] == "ready"
        async with sessions() as db:
            failure = await one(
                db,
                """
                SELECT stage,reason FROM basic_quiz_build_failures WHERE attempt_id=:attempt
            """,
                attempt=failed["attempt_id"],
            )
            assert tuple(failure.values()) == ("questions", "RATE_LIMITED")

    dbwork(run)


def test_resumes_legacy_banker_rejection_at_questions_without_regenerating_topics(monkeypatch):
    # Synthetic practice items; the historical eighth question was not retained.
    payload = deepcopy(BANKER_QUIZ)
    payload["questions"].extend(
        [
            item(
                "fill", "最大需求为 9，已分配 2。剩余需求是多少？填整数。", "7", "9 减 2 等于 7。"
            ),
            item(
                "fill", "剩余需求为 2，已分配 4。最大需求是多少？填整数。", "6", "2 加 4 等于 6。"
            ),
            item(
                "fill",
                "工作向量为 4，进程完成后释放 2。新工作向量是多少？填整数。",
                "6",
                "4 加 2 等于 6。",
                topic=2,
            ),
            item(
                "fill",
                "可用资源为 2。甲还需 3 且已占 2，乙还需 2 且已占 1。依次模拟乙和甲完成。"
                "甲完成后可用资源是多少？填整数。",
                "5",
                "乙先完成，归还 1，使可用量达到 3。甲随后完成并归还 2，最终为 5。",
                topic=2,
            ),
        ]
    )
    payload["questions"][7]["dimensions"]["difficulty"] = "深入推理"

    async def run(sessions):
        owner, course, version = await publication(
            sessions, automatic=False, title="银行家算法", lessons=BANKER
        )
        for stage in ("topics", "questions", "review"):
            await grant(sessions, owner, course, version, stage)
        adapter = FixedQuizGateway(lessons=BANKER, questions=payload)
        assert (await manual(sessions, owner, course, 0))["generation"] == 1
        assert await dispatch(sessions, adapter)
        async with sessions() as db:
            before = (await read_topic_work(db, owner, course)).manifest
            assert before is not None

        def legacy_admit(value, manifest):
            assert value == payload
            assert manifest == before
            raise QuizBuildError("questions", "DIFFICULTY_OUT_OF_SCOPE", 8)

        with monkeypatch.context() as patch:
            patch.setattr(basic_quiz_worker, "parse_question_batch", legacy_admit)
            assert await dispatch(sessions, adapter)
        failed = await status(sessions, course, version)
        assert (failed["state"], failed["stage"], failed["retryable"]) == (
            "failed",
            "questions",
            True,
        )
        assert not await dispatch(sessions, adapter)
        assert (await manual(sessions, owner, course, 1))["generation"] == 2
        assert await dispatch(sessions, adapter)
        assert await dispatch(sessions, adapter)
        assert not await dispatch(sessions, adapter)
        assert adapter.stages == ["topics", "questions", "questions", "review"]
        async with sessions() as db:
            context = await read_quiz_context(db, owner, course)
            assert context.topics == before
            paper = await read_paper(db, owner, context)
            assert len(paper.questions) == 8
            key = await one(
                db,
                "SELECT items->7->'dimensions' AS dimensions "
                "FROM basic_quiz_scoring_keys WHERE paper_id=:paper",
                paper=paper.id,
            )
            assert key["dimensions"] == payload["questions"][7]["dimensions"]
            diagnostic = await one(
                db,
                "SELECT reason,question_number FROM basic_quiz_build_failures WHERE attempt_id=:id",
                id=failed["attempt_id"],
            )
            assert tuple(diagnostic.values()) == ("DIFFICULTY_OUT_OF_SCOPE", 8)

    dbwork(run)


@pytest.mark.parametrize("case", ["mixed", "all_bad", "invalid_json", "invalid_envelope"])
def test_worker_keeps_only_valid_items_and_safe_reasons_from_transport(case):
    first, second, third = deepcopy(STACK_QUIZ["questions"])
    bad = [
        "malformed private text",
        {**second, "answer": "  "},
        {**first, "answer": [9]},
        {**first, "topic_ids": ["other-course"]},
        {**first, "prompt": "答案：B"},
    ]
    items = [first, *bad, first, third] if case == "mixed" else bad
    raw = json.dumps({"questions": items}, ensure_ascii=False)
    if case == "invalid_json":
        raw = raw + " trailing"
    if case == "invalid_envelope":
        raw = json.dumps({"questions": items, "unexpected": True}, ensure_ascii=False)
    calls = []

    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        schema = body["text"]["format"]["schema"]
        assert schema["properties"]["questions"]["items"]["$ref"].endswith("/CandidateQuestion")
        return httpx.Response(200, json=responses_body(raw))

    async def run(sessions):
        owner, course, version = await publication(sessions, automatic=False)
        for stage in ("topics", "questions", "review"):
            await grant(sessions, owner, course, version, stage)
        assert (await manual(sessions, owner, course, 0))["generation"] == 1
        assert await dispatch(sessions, FixedQuizGateway())
        gateway = ProviderGateway(responses_adapter(httpx.MockTransport(respond)))
        assert await dispatch_next(sessions, gateway_factory=lambda: gateway)
        adapter = FixedQuizGateway()
        if case == "mixed":
            queued = await status(sessions, course, version)
            assert queued["state"] == "preparing" and queued["stage"] == "review"
            assert await dispatch(sessions, adapter)
            sent = json.loads(adapter.review_requests[0].prompt.messages[-1].content)
            assert [item["address"]["position"] for item in sent["items"]] == [1, 8]
            assert "malformed private text" not in str(sent)
            assert "other-course" not in str(sent)
        assert len(calls) == 1
        row = await status(sessions, course, version)
        assert row["stage"] == "questions"
        assert row["state"] == ("failed" if case.startswith("invalid_") else "preparing")
        async with sessions() as db:
            context = await read_quiz_context(db, owner, course)
            assert await read_paper(db, owner, context) is None
            failure = await one(
                db,
                "SELECT reason,question_number FROM basic_quiz_build_failures WHERE attempt_id=:id",
                id=row["attempt_id"],
            )
            if case.startswith("invalid_"):
                assert row["candidate_id"] is None and row["retryable"]
                assert tuple(failure.values()) == ("INVALID_OUTPUT", None)
                return
            record = await read_candidate(db, owner, context, row["candidate_id"])
            recovered = record.batch.model_dump(mode="json")["items"]
            reasons = [
                "INVALID_QUESTION_OUTPUT",
                "MISSING_ANSWER",
                "ANSWER_DOMAIN",
                "INVALID_TOPIC_REFERENCE",
                "ANSWER_DISCLOSURE",
            ]
            if case == "mixed":
                assert recovered[0] == {"position": 1, "revision": 1, "question": first}
                assert recovered[-1] == {"position": 8, "revision": 1, "question": third}
                rejected = recovered[1:-1]
                reasons.append("DUPLICATE_QUESTION")
                start = 2
                assert record.audit.passed_positions() == (1, 8)
            else:
                assert record.audit is None
                rejected = recovered
                start = 1
            for position, (entry, reason) in enumerate(zip(rejected, reasons, strict=True), start):
                assert entry == {
                    "position": position, "revision": 1, "reason": reason,
                    **({"topic_ids": second["topic_ids"]} if reason == "MISSING_ANSWER"
                       else {"topic_ids": first["topic_ids"]} if reason in {
                           "ANSWER_DOMAIN", "ANSWER_DISCLOSURE", "DUPLICATE_QUESTION"
                       } else {}),
                }
            assert failure is None
            for _ in range(2):
                assert await dispatch(sessions, adapter)
            assert not await dispatch(sessions, adapter)
            final = await status(sessions, course, version)
            assert final["state"] == ("ready" if case == "mixed" else "failed")
            assert not final["retryable"]
            saved = await read_candidate(db, owner, context, final["candidate_id"])
            if case == "mixed":
                assert saved.previous_audit == record.audit
                paper = await read_paper(db, owner, context)
                assert [q["prompt"] for q in paper.questions] == [first["prompt"], third["prompt"]]
            else:
                assert await read_paper(db, owner, context) is None
            assert [item.revision for item in saved.batch.items] == (
                [1, 3, 3, 3, 3, 3, 3, 1] if case == "mixed" else [3] * 5
            )

    dbwork(run)


@pytest.mark.parametrize(
    "defect",
    ["missing", "stale", "wrong_digest", "wrong_material", "duplicate", "conflict", "unknown",
     "invalid_relationship", "malformed", "refused"],
)
def test_invalid_audit_keeps_candidate_and_continues_review_only(defect):
    def response(request):
        audit = passing_item_audit(request)
        if defect == "missing":
            audit["items"].pop()
        elif defect == "stale":
            audit["items"][0]["address"]["revision"] += 1
        elif defect == "wrong_digest":
            audit["items"][0]["address"]["digest"] = "0" * 64
        elif defect == "wrong_material":
            audit["material_version"] = "0" * 64
        elif defect == "duplicate":
            audit["items"].append(audit["items"][0])
        elif defect == "conflict":
            audit["items"][0]["issues"] = ["unsafe"]
        elif defect == "unknown":
            audit["combination"] = "unknown"
        elif defect == "invalid_relationship":
            audit["relationships"] = [{"kind": "duplicate", "source": 1, "target": 2}]
        else:
            return {"verdict": "pass"}
        return audit

    async def run(sessions):
        owner, course, version = await publication(sessions, automatic=False)
        for stage in ("topics", "questions", "review"):
            await grant(sessions, owner, course, version, stage)
        # One objective item alone is sufficient for the ordinary all-pass path.
        adapter = FixedQuizGateway(questions={"questions": STACK_QUIZ["questions"][:1]})
        assert (await manual(sessions, owner, course, 0))["generation"] == 1
        assert await dispatch(sessions, adapter)
        assert await dispatch(sessions, adapter)
        queued = await status(sessions, course, version)
        if defect == "refused":
            adapter.refuse_stage = "review"
        elif defect == "malformed":
            gateway = ProviderGateway(
                responses_adapter(
                    httpx.MockTransport(
                        lambda _: httpx.Response(200, json=responses_body('{"bad":'))
                    )
                )
            )
            assert await dispatch_next(sessions, gateway_factory=lambda: gateway)
        else:
            adapter.review_response = response
        if defect != "malformed":
            assert await dispatch(sessions, adapter)
        row = await status(sessions, course, version)
        assert row["candidate_id"] == queued["candidate_id"]
        assert (row["stage"], row["state"], row["retryable"]) == ("review", "failed", True)
        async with sessions() as db:
            context = await read_quiz_context(db, owner, course)
            record = await read_candidate(db, owner, context, row["candidate_id"])
            assert record.audit is None
            assert await read_paper(db, owner, context) is None
            diagnostic = await one(
                db,
                "SELECT stage,reason FROM basic_quiz_build_failures WHERE attempt_id=:id",
                id=row["attempt_id"],
            )
            reason = {
                "refused": "RATE_LIMITED",
                "malformed": "INVALID_OUTPUT",
            }.get(defect, "INVALID_QUIZ_REVIEW_OUTPUT")
            assert tuple(diagnostic.values()) == ("review", reason)
        assert not await dispatch(sessions, adapter)
        assert (await manual(sessions, owner, course, 1))["generation"] == 2
        adapter.refuse_stage = None
        adapter.review_response = passing_item_audit
        assert await dispatch(sessions, adapter)
        assert adapter.stages == ["topics", "questions"] + ["review"] * (
            1 if defect == "malformed" else 2
        )
        if defect not in {"refused", "malformed"}:
            assert adapter.review_requests[0] == adapter.review_requests[1]
        assert not await dispatch(sessions, adapter)
        ready = await status(sessions, course, version)
        async with sessions() as db:
            paper = await read_paper(db, owner, context)
            assert ready["state"] == "ready" and len(paper.questions) == 1
            record = await read_candidate(db, owner, context, ready["candidate_id"])
            assert record.audit.passed_positions() == (1,)

    dbwork(run)


def test_batch_review_isolates_relationships_and_rereviews_only_changed_item():
    def response(request):
        audit = passing_item_audit(request)
        audit["items"][3].update(verdict="reject", issues=["incorrect_answer"])
        audit["relationships"] = [
            {"kind": "reveals_answer", "source": 1, "target": 2},
            {"kind": "depends_on", "source": 3, "target": 1},
            {"kind": "duplicate", "source": 6, "target": 7},
        ]
        return audit

    async def run(sessions):
        owner, course, version = await publication(
            sessions, automatic=False, title="银行家算法", lessons=BANKER
        )
        for stage in ("topics", "questions", "review"):
            await grant(sessions, owner, course, version, stage)
        payload = deepcopy(BANKER_QUIZ)
        payload["questions"].extend(
            item("fill", f"最大需求为 {n}，已分配 2。剩余需求是多少？填整数。",
                 str(n - 2), f"{n} 减 2 等于 {n - 2}。")
            for n in (9, 10, 11)
        )
        adapter = FixedQuizGateway(lessons=BANKER, questions=payload)
        adapter.review_response = response
        assert (await manual(sessions, owner, course, 0))["generation"] == 1
        for _ in range(3):
            assert await dispatch(sessions, adapter)
        assert adapter.stages == ["topics", "questions", "review"]
        failed = await status(sessions, course, version)
        assert (failed["stage"], failed["state"], failed["retryable"]) == (
            "questions", "preparing", False
        )
        async with sessions() as db:
            context = await read_quiz_context(db, owner, course)
            record = await read_candidate(db, owner, context, failed["candidate_id"])
            assert await read_paper(db, owner, context) is None
        assert record.audit.passed_positions() == (5,)
        assert record.audit.items[3].issues == ["incorrect_answer"]

        replacement = payload["questions"][3].copy()
        replacement["prompt"] += " 请按给定条件计算。"
        corrected = parse_question_batch({"questions": [replacement]}, context.topics).items[0]
        assert isinstance(corrected, ValidQuestion)
        corrected = corrected.model_copy(update={"position": 4, "revision": 2})
        batch = record.batch.model_copy(update={
            "items": [*record.batch.items[:3], corrected, *record.batch.items[4:]]
        })
        plan = ItemReviewPlan(batch, version, record.audit)
        request = plan.request({})
        sent = json.loads(request.prompt.messages[-1].content)["items"]
        assert [entry["address"]["position"] for entry in sent] == list(range(1, 8))
        assert [entry["address"]["position"] for entry in sent if entry["review_item"]] == [4]
        result = passing_item_audit(request)
        result["items"][0]["address"]["revision"] = 1
        with pytest.raises(ReviewSchemaError):
            plan.validate(result)
        result = passing_item_audit(request)
        result["relationships"] = [
            *record.audit.model_dump(mode="json")["relationships"],
            {"kind": "depends_on", "source": 4, "target": 2},
        ]
        checked = plan.validate(result)
        assert checked.passed_positions() == (5,)
        assert checked.items[3].address.revision == 2
        assert checked.items[4] == record.audit.items[4]
        result["relationships"].append(
            {"kind": "duplicate", "source": 7, "target": 6}
        )
        with pytest.raises(ReviewSchemaError):
            plan.validate(result)
        refreshed = ItemReviewPlan(batch, "0" * 64, record.audit).request({})
        refreshed_items = json.loads(refreshed.prompt.messages[-1].content)["items"]
        assert all(item["review_item"] for item in refreshed_items)
        for _ in range(2):
            assert await dispatch(sessions, adapter)
        assert not await dispatch(sessions, adapter)

    dbwork(run)


@pytest.mark.parametrize(
    "case", ["second", "third", "exhausted", "batch", "audit_fault", "repair_leaks"]
)
def test_worker_repairs_only_failing_positions(case):
    original = deepcopy(BANKER_QUIZ)
    original["questions"].extend(
        item("fill", f"最大需求为 {n}，已分配 2。剩余需求是多少？填整数。",
             str(n - 2), f"{n} 减 2 等于 {n - 2}。")
        for n in range(9, 13)
    )
    targets = [2, 8] if case == "batch" else [8]
    review_payloads = []
    repair_payloads = []

    def audit_response(request):
        payload = json.loads(request.prompt.messages[-1].content)
        review_payloads.append(payload)
        audit = passing_item_audit(request)
        if case == "audit_fault" and len(review_payloads) == 2:
            audit["items"] = []
            return audit
        if case == "repair_leaks" and len(review_payloads) == 2:
            audit["relationships"] = [{"kind": "reveals_answer", "source": 8, "target": 1}]
            return audit
        for verdict in audit["items"]:
            address = verdict["address"]
            number, revision = address["position"], address["revision"]
            if number in targets and (
                revision == 1 or case == "exhausted" or (case == "third" and revision == 2)
            ):
                verdict.update(verdict="reject", issues=["ambiguous"])
        return audit

    def repair_response(request):
        payload = json.loads(request.prompt.messages[-1].content)
        repair_payloads.append(payload)
        assert [entry["position"] for entry in payload["targets"]] == targets
        assert "switch scenario or question type" in request.prompt.messages[0].content
        return {"items": [
            {
                "position": target["position"], "revision": target["revision"],
                "question": item(
                    "fill",
                    f"情境 {target['revision']}-{target['position']}。最大需求是 7，"
                    "已经获配 2，进程还需几个资源？填整数。",
                    "5", "7 减 2 等于 5。",
                ),
            }
            for target in payload["targets"]
        ]}

    async def run(sessions):
        owner, course, version = await publication(
            sessions, automatic=False, title="银行家算法", lessons=BANKER
        )
        for stage in ("topics", "questions", "review"):
            await grant(sessions, owner, course, version, stage)
        adapter = FixedQuizGateway(lessons=BANKER, questions=original)
        adapter.review_response = audit_response
        adapter.repair_response = repair_response
        assert (await manual(sessions, owner, course, 0))["generation"] == 1
        for index in range(5):
            assert await dispatch(sessions, adapter)
            async with sessions() as db:
                work = await read_topic_work(db, owner, course)
                projected = await _status(db, owner, work)
                third_attempt = case in {"third", "exhausted", "repair_leaks"}
                recovering = index in (2, 3) or (index == 4 and third_attempt)
                assert projected.get("auto_recovering", False) is recovering
        if case == "audit_fault":
            failed = await status(sessions, course, version)
            assert (failed["stage"], failed["state"], failed["retryable"]) == (
                "review", "failed", True
            )
            async with sessions() as db:
                context = await read_quiz_context(db, owner, course)
                assert await read_paper(db, owner, context) is None
            assert not await dispatch(sessions, adapter)
            assert (await manual(sessions, owner, course, 1))["generation"] == 2
            assert await dispatch(sessions, adapter)
            assert review_payloads[-1] == review_payloads[-2]
        if case in {"third", "exhausted", "repair_leaks"}:
            assert await dispatch(sessions, adapter)
            assert await dispatch(sessions, adapter)
        assert not await dispatch(sessions, adapter)
        expected_repairs = 2 if case in {"third", "exhausted", "repair_leaks"} else 1
        assert adapter.stages.count("questions") == 1 + expected_repairs
        assert adapter.stages.count("review") == (
            2 + int(case in {"third", "exhausted", "audit_fault", "repair_leaks"})
        )
        assert len(repair_payloads) == expected_repairs
        for revision, payload in enumerate(repair_payloads, 2):
            issue = "answer_disclosure" if case == "repair_leaks" and revision == 3 else "ambiguous"
            assert [
                (entry["revision"], entry["issues"]) for entry in payload["targets"]
            ] == [(revision, [issue])] * len(targets)
        first_addresses = {entry["address"]["position"]: entry["address"]
                           for entry in review_payloads[0]["items"]}
        for payload in review_payloads[1:]:
            assert [
                entry["address"]["position"] for entry in payload["items"] if entry["review_item"]
            ] == targets
            assert all(
                entry["address"] == first_addresses[entry["address"]["position"]]
                for entry in payload["items"] if not entry["review_item"]
            )
        ready = await status(sessions, course, version)
        async with sessions() as db:
            context = await read_quiz_context(db, owner, course)
            record = await read_candidate(db, owner, context, ready["candidate_id"])
            paper = await read_paper(db, owner, context)
            assert ready["state"] == "ready"
            if case == "exhausted":
                assert [q["prompt"] for q in paper.questions] == [
                    q["prompt"] for q in original["questions"][:7]
                ]
                assert record.audit.passed_positions() == tuple(range(1, 8))
            else:
                assert len(paper.questions) == 8
            assert [item.revision for item in record.batch.items] == [
                expected_repairs + 1 if position in targets else 1 for position in range(1, 9)
            ]

    dbwork(run)


def test_worker_reviews_legacy_candidate_without_changing_its_stored_payload():
    calls = []

    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        schema = body["text"]["format"]["schema"]
        assert schema["properties"]["review_version"]["const"] == QUIZ_ITEM_REVIEW_POLICY
        payload = json.loads(body["input"][-1]["content"])
        return httpx.Response(200, json=responses_body(json.dumps(item_audit_for(payload))))

    async def run(sessions):
        owner, course, version = await publication(sessions, automatic=False)
        for stage in ("topics", "questions", "review"):
            await grant(sessions, owner, course, version, stage)
        adapter = FixedQuizGateway()
        assert (await manual(sessions, owner, course, 0))["generation"] == 1
        assert await dispatch(sessions, adapter)
        assert await dispatch(sessions, adapter)
        async with sessions.begin() as db:
            context = await read_quiz_context(db, owner, course)
            legacy = await save_candidate(
                db, owner, context, QuestionSet.model_validate(STACK_QUIZ)
            )
            await query(
                db,
                "UPDATE basic_quiz_preparations SET candidate_id=:id WHERE course_id=:course",
                id=legacy,
                course=course,
            )
        gateway = ProviderGateway(responses_adapter(httpx.MockTransport(respond)))
        assert await dispatch_next(sessions, gateway_factory=lambda: gateway)
        assert adapter.stages == ["topics", "questions"] and len(calls) == 1
        async with sessions() as db:
            assert len((await read_paper(db, owner, context)).questions) == 3
            raw = await one(
                db, "SELECT questions FROM basic_quiz_candidates WHERE id=:id", id=legacy
            )
            assert raw["questions"] == STACK_QUIZ

    dbwork(run)


@pytest.mark.parametrize("interruption", ["cancel", "expiry"])
def test_interruption_never_automatically_resends_and_late_result_only_settles(interruption):
    async def run(sessions):
        owner, course, version = await publication(sessions, automatic=False)
        await grant(sessions, owner, course, version, "topics")
        assert (await manual(sessions, owner, course, 0))["generation"] == 1
        adapter = FixedQuizGateway()
        adapter.pause_stage = "topics"
        active = asyncio.create_task(dispatch(sessions, adapter))
        await asyncio.wait_for(adapter.sent.wait(), 5)
        running = await status(sessions, course, version)
        if interruption == "cancel":
            active.cancel()
            with pytest.raises(asyncio.CancelledError):
                await active
        else:
            async with sessions.begin() as db:
                await query(
                    db,
                    """
                    UPDATE basic_quiz_preparations
                    SET deadline_at=clock_timestamp()-interval '1 second'
                    WHERE course_id=:course
                """,
                    course=course,
                )
                await recover_preparations(db)
        assert (await status(sessions, course, version))["state"] == "unknown"
        assert await manual(sessions, owner, course, 1) == "UNKNOWN_DISPATCH"
        assert not await dispatch(sessions, adapter)
        if interruption == "expiry":
            adapter.release.set()
            assert await active
            assert not await dispatch(sessions, adapter)
            assert (await status(sessions, course, version))["state"] == "failed"
        assert adapter.stages == ["topics"]
        async with sessions() as db:
            work = await read_topic_work(db, owner, course)
            assert work.manifest is None
            receipt = await one(
                db,
                """
                SELECT dispatch_state FROM om_run_settlements WHERE attempt_id=:attempt
            """,
                attempt=running["attempt_id"],
            )
            assert receipt["dispatch_state"] == (
                "unknown" if interruption == "cancel" else "returned"
            )
        if interruption == "cancel":
            # Simulate trusted reconciliation after checking the retained unknown slot.
            async with sessions.begin() as db:
                await settle_dispatch(
                    db, running["attempt_id"], TerminalReceipt("provider_not_accepted", 0, 0, 0)
                )

    dbwork(run)


@pytest.mark.parametrize("mode", ["review_budget", "generation_budget", "review_revoked"])
def test_finish_uses_only_still_authorized_reviewed_questions(mode):
    first, second = STACK_QUIZ["questions"][:2]
    bad = {name: value for name, value in second.items() if name != "answer"}
    adapter = FixedQuizGateway(questions={"questions": [first, bad]})

    def replacement(request):
        target, = json.loads(request.prompt.messages[-1].content)["targets"]
        return {"items": [{**{name: target[name] for name in ("position", "revision")},
                           "question": second}]}

    async def run(sessions):
        owner, course, version = await publication(sessions, automatic=False)
        grants = {
            step: await grant(sessions, owner, course, version, step)
            for step in ("topics", "questions", "review")
        }
        if mode != "review_revoked":
            stage = "review" if mode == "review_budget" else "questions"
            async with sessions.begin() as db:
                await query(
                    db, "UPDATE om_run_grants SET call_limit=1 WHERE id=:id", id=grants[stage]
                )
        assert (await manual(sessions, owner, course, 0))["generation"] == 1
        for _ in range(3):
            assert await dispatch(sessions, adapter)
        if mode == "review_budget":
            adapter.repair_response = replacement
            assert await dispatch(sessions, adapter)
            assert (await status(sessions, course, version))["stage"] == "review"
        if mode == "review_revoked":
            assert await dispatch(sessions, adapter)
            adapter.pause_stage = "questions"
            active = asyncio.create_task(dispatch(sessions, adapter))
            try:
                await asyncio.wait_for(adapter.sent.wait(), 5)
                async with sessions.begin() as db:
                    await query(
                        db, "UPDATE om_run_grants SET revoked=true WHERE id=:id",
                        id=grants["review"],
                    )
                adapter.release.set()
                assert await active
            finally:
                if not active.done():
                    active.cancel()
                    await asyncio.gather(active, return_exceptions=True)
        else:
            assert await dispatch(sessions, adapter)
        assert not await dispatch(sessions, adapter)
        assert adapter.stages == {
            "generation_budget": ["topics", "questions", "review"],
            "review_budget": ["topics", "questions", "review", "questions"],
            "review_revoked": ["topics", "questions", "review", "questions", "questions"],
        }[mode]
        final = await status(sessions, course, version)
        async with sessions() as db:
            context = await read_quiz_context(db, owner, course)
            paper = await read_paper(db, owner, context)
            if mode == "review_revoked":
                assert final["state"] == "failed" and paper is None
            else:
                assert final["state"] == "ready"
                assert [q["prompt"] for q in paper.questions] == [first["prompt"]]
            assert await manual(sessions, owner, course, 1) == "NOT_READY"

    dbwork(run)


def test_unreviewed_candidate_is_rejected_and_partial_publication_rolls_back(monkeypatch):
    first, second = STACK_QUIZ["questions"][:2]
    bad = {name: value for name, value in second.items() if name != "answer"}
    adapter = FixedQuizGateway(questions={"questions": [first, bad]})
    raced_paper = []
    real_execute = AsyncSession.execute

    async def fail_scoring_insert(db, statement, *args, **kwargs):
        if getattr(statement, "table", None) is basic_quiz_store.scoring_keys:
            paper_id = await db.scalar(select(basic_quiz_store.papers.c.id).where(
                basic_quiz_store.papers.c.course_id == course_id[0]
            ))
            assert paper_id is not None
            raced_paper.append(paper_id)
            raise RuntimeError("scoring key write interrupted")
        return await real_execute(db, statement, *args, **kwargs)

    course_id = []

    async def run(sessions):
        owner, course, version = await publication(sessions, automatic=False)
        course_id.append(course)
        for step in ("topics", "questions", "review"):
            await grant(sessions, owner, course, version, step)
        await manual(sessions, owner, course, 0)
        for _ in range(2):
            assert await dispatch(sessions, adapter)
        staged = await status(sessions, course, version)
        async with sessions.begin() as db:
            context = await read_quiz_context(db, owner, course)
            unreviewed = await read_candidate(db, owner, context, staged["candidate_id"])
            with pytest.raises(SnapshotError, match="QUIZ_CANDIDATE_UNAVAILABLE"):
                await basic_quiz_store._publish_reviewed(
                    db, owner, context, unreviewed.id, unreviewed.digest, QUIZ_ITEM_REVIEW_POLICY
                )
        for _ in range(2):
            assert await dispatch(sessions, adapter)
        with monkeypatch.context() as patch:
            patch.setattr(AsyncSession, "execute", fail_scoring_insert)
            with pytest.raises(RuntimeError, match="scoring key write interrupted"):
                await dispatch(sessions, adapter)
        assert len(raced_paper) == 1
        active = await status(sessions, course, version)
        assert active["state"] == "preparing" and active["attempt_id"] is not None
        async with sessions.begin() as db:
            assert await read_paper(db, owner, context) is None
            assert await db.scalar(select(basic_quiz_store.scoring_keys.c.paper_id).where(
                basic_quiz_store.scoring_keys.c.paper_id == raced_paper[0]
            )) is None
            r = await one(
                db,
                "SELECT dispatch_state,reserved_bytes FROM om_run_settlements WHERE attempt_id=:id",
                id=active["attempt_id"],
            )
            assert r["dispatch_state"] == "dispatching"
            await query(
                db,
                """
                UPDATE basic_quiz_preparations
                SET deadline_at=clock_timestamp()-interval '1 second'
                WHERE course_id=:course
                """,
                course=course,
            )
            await recover_preparations(db)
            receipt = TerminalReceipt("provider_terminal", 1, r["reserved_bytes"], 20)
            await settle_dispatch(db, active["attempt_id"], receipt)
        assert not await dispatch(sessions, adapter)

    dbwork(run)


def test_review_settlement_and_candidate_save_roll_back_together(monkeypatch):
    async def crash(db, work, value):
        assert work.stage == "review"
        raise RuntimeError("interrupted before saving the audit")

    async def run(sessions):
        owner, course, version = await publication(sessions, automatic=False)
        for stage in ("topics", "questions", "review"):
            await grant(sessions, owner, course, version, stage)
        await manual(sessions, owner, course, 0)
        adapter = FixedQuizGateway()
        for _ in range(2):
            assert await dispatch(sessions, adapter)
        candidate = (await status(sessions, course, version))["candidate_id"]
        with monkeypatch.context() as patch:
            patch.setattr(basic_quiz_worker, "_complete", crash)
            with pytest.raises(RuntimeError, match="interrupted before saving"):
                await dispatch(sessions, adapter)
        running = await status(sessions, course, version)
        attempt = running["attempt_id"]
        async with sessions.begin() as db:
            ledger = await one(
                db,
                """
                SELECT r.dispatch_state,r.settled_at,r.reserved_bytes,g.used_calls,g.reserved_calls
                FROM om_run_settlements r JOIN om_run_grants g ON g.id=r.grant_id
                WHERE r.attempt_id=:id
                """,
                id=attempt,
            )
            assert tuple(ledger.values())[0:2] == ("dispatching", None)
            assert (ledger["used_calls"], ledger["reserved_calls"]) == (0, 1)
            await query(
                db,
                """
                UPDATE basic_quiz_preparations
                SET deadline_at=clock_timestamp()-interval '1 second'
                WHERE course_id=:course
                """,
                course=course,
            )
            await recover_preparations(db)
        restarted = FixedQuizGateway()
        assert not await dispatch(sessions, restarted)
        assert await manual(sessions, owner, course, 1) == "UNKNOWN_DISPATCH"
        async with sessions.begin() as db:
            receipt = TerminalReceipt("provider_terminal", 1, ledger["reserved_bytes"], 20)
            assert await settle_dispatch(db, attempt, receipt)
            assert not await settle_dispatch(db, attempt, receipt)
        assert not await dispatch(sessions, restarted)
        recovered = await status(sessions, course, version)
        assert recovered["state"] == "failed" and recovered["candidate_id"] == candidate
        async with sessions() as db:
            context = await read_quiz_context(db, owner, course)
            assert await read_paper(db, owner, context) is None
            counters = await one(
                db,
                """
                SELECT g.used_calls,g.used_tokens,g.reserved_calls
                FROM om_run_settlements r JOIN om_run_grants g ON g.id=r.grant_id
                WHERE r.attempt_id=:id
                """,
                id=attempt,
            )
            assert tuple(counters.values()) == (1, 20, 0)
        assert restarted.stages == []

    dbwork(run)


def test_byte_budget_stops_dispatch_with_safe_diagnostic():
    async def run(sessions):
        owner, course, version = await publication(sessions, automatic=True)
        grant_id = await grant(sessions, owner, course, version, "topics")
        async with sessions.begin() as db:
            await query(db, "UPDATE om_run_grants SET byte_limit=1 WHERE id=:id", id=grant_id)
        adapter = FixedQuizGateway()
        assert not await dispatch(sessions, adapter)
        assert adapter.stages == []
        row = await status(sessions, course, version)
        assert row["state"] == "failed" and not row["retryable"]
        async with sessions() as db:
            failure = await one(
                db,
                "SELECT reason FROM basic_quiz_build_failures WHERE course_id=:course",
                course=course,
            )
            assert failure["reason"] == "TRIAL_INPUT_LIMIT"

    dbwork(run)
