"""Exercise generation, independent review and storage with fixed model responses."""

import asyncio
import json
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

import pytest
from jsonschema import Draft202012Validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from test_course_topics import BANKER, STACK, FixedAdapter, candidate, material, user
from test_free_course_api import dbwork, migrate  # noqa: F401

from app.agents.review_agent import BASIC_QUIZ_REVIEW_POLICY, ReviewAgent
from app.agents.review_schema import REVIEW_PROMPT_VERSION, ReviewSchemaError
from app.services import basic_quiz_store as store
from app.services.basic_quiz_generation import generate_questions, review_and_publish
from app.services.basic_quiz_schema import QuizBuildError
from app.services.course_topics import extract_topics, read_topic_work, save_topics
from app.services.free_course_snapshots import SnapshotError
from app.services.generated_classrooms import save_generated_classroom
from app.services.provider_gateway import (
    ProviderError,
    ProviderErrorCode,
    ProviderGateway,
    StructuredResult,
)

PASS = {"review_version": REVIEW_PROMPT_VERSION, "verdict": "pass", "issues": []}
REJECT = {
    "review_version": REVIEW_PROMPT_VERSION,
    "verdict": "reject",
    "issues": [{"area": "fact", "severity": "major", "message": "Unsupported reference steps."}],
}
ROOT = Path(__file__).resolve().parents[2]
CONTRACT = json.loads((ROOT / "docs/api/basic-quiz.openapi.json").read_text())
QUESTION = Draft202012Validator(CONTRACT["components"]["schemas"]["Question"])


class ReplayAdapter:
    def __init__(self, stage, result):
        self.stage = stage
        self.result = result
        self.payloads = []
        self.instructions = []

    async def generate_structured(self, request):
        assert request.stage == self.stage
        Draft202012Validator.check_schema(request.json_schema)
        self.payloads.append(json.loads(request.prompt.messages[-1].content))
        self.instructions.append(request.prompt.messages[0].content)
        if isinstance(self.result, Exception):
            raise self.result
        return StructuredResult(self.result, "fixed-response")


def item(kind, prompt, answer, explanation, *, topic=1, options=()):
    return {
        "kind": kind,
        "prompt": prompt,
        "options": list(options),
        "answer": answer,
        "explanation": explanation,
        "topic_ids": [f"topic-{topic}"],
        "dimensions": {
            "difficulty": "基础理解",
            "importance": "核心",
            "novelty": "课堂同类题",
            "breadth": "单知识点",
        },
    }


STACK_QUIZ = {
    "questions": [
        item(
            "single",
            "A、B 依次入栈，哪个先出栈？",
            [2],
            "B 最后入栈，按后进先出规则先弹出。",
            options=["A", "B"],
        ),
        item(
            "fill",
            "栈顶下标为 2，弹出一个元素后下标是多少？填阿拉伯数字。",
            "1",
            "弹出一个元素后栈顶下标减一。",
            topic=2,
        ),
        item(
            "essay",
            "依次压入 A、B、C，描述两次出栈的结果及原因。",
            "先弹出 C，此时 B 在栈顶。再弹出 B。A 留在栈中。",
            "每次都取当前栈顶，所以后入栈的先弹出。",
        ),
    ]
}
BANKER_QUIZ = {
    "questions": [
        item(
            "multiple",
            "计算某进程的剩余需求需要哪些量？",
            [1, 2],
            "剩余需求等于最大需求减去已分配量。",
            options=["最大需求", "已分配量", "可用向量"],
        ),
        item(
            "fill",
            "最大需求为 7，已分配量为 3。剩余需求为多少？填阿拉伯数字。",
            "4",
            "用最大需求 7 减去已分配量 3。",
        ),
        item(
            "judge",
            "模拟进程完成后，应把它已获得的资源归还给工作向量。",
            [1],
            "完成进程会释放它已占有的资源。",
            topic=2,
            options=["正确", "错误"],
        ),
        item(
            "essay",
            "工作向量为 2，进程剩余需求为 1，已分配量为 3。说明模拟完成后的变化。",
            "需求 1 不超过工作向量 2，可以模拟完成。把已分配量 3 归还，工作向量变为 5。",
            "用工作向量检查能否完成，再归还已分配资源。",
            topic=2,
        ),
    ]
}


async def seed(sessions, title, lessons):
    owner, course = uuid4(), uuid4()
    async with sessions.begin() as db:
        db.add(user(owner))
        await db.flush()
        await save_generated_classroom(
            db, owner, course, f"理解{title}", material(course, title, lessons)
        )
        source = (await read_topic_work(db, owner, course)).source
    topics = [candidate(*lesson, scene=f"scene-{i}") for i, lesson in enumerate(lessons, 1)]
    manifest = await extract_topics(source, ProviderGateway(FixedAdapter(topics)))
    async with sessions.begin() as db:
        await save_topics(db, owner, source, manifest)
        return owner, await store.read_quiz_context(db, owner, course)


@pytest.mark.parametrize(
    "title,lessons,fixture",
    [
        ("栈", STACK, STACK_QUIZ),
        ("银行家算法", BANKER, BANKER_QUIZ),
    ],
)
def test_reviewed_publication_uses_exact_candidate_and_protected_keys(title, lessons, fixture):
    async def exercise(sessions):
        owner, context = await seed(sessions, title, lessons)
        generator = ReplayAdapter("questions", fixture)
        gateway = ProviderGateway(generator)

        async def generate():
            return await generate_questions(sessions, owner, context, uuid4(), gateway)

        candidate_id = await generate()
        assert candidate_id == await generate()
        assert generator.payloads[0]["goal"] == context.goal
        assert generator.payloads[0]["topics"][0]["scenes"][0]["quote"] == lessons[0][1]
        async with sessions() as db:
            assert await store.read_paper(db, owner, context) is None
            assert (
                await db.scalar(
                    select(func.count())
                    .select_from(store.candidates)
                    .where(store.candidates.c.course_id == context.course_id)
                )
                == 1
            )

        adapter = ReplayAdapter("review", PASS)
        reviewer = ReviewAgent(ProviderGateway(adapter))

        async def review():
            return await review_and_publish(
                sessions, owner, context, candidate_id, uuid4(), reviewer
            )

        paper, replay = await asyncio.gather(review(), review())
        assert paper == replay == await review()
        assert len(paper.questions) == len(fixture["questions"])
        assert adapter.payloads[0]["references"] == generator.payloads[0]
        assert adapter.payloads[0]["candidate"] == fixture
        assert "full coverage are preferences" in generator.instructions[0]
        assert (
            "gaps in aggregate core-goal coverage are not review failures"
            in adapter.instructions[0]
        )
        async with sessions() as db:
            record = (
                await db.execute(
                    select(store.scoring_keys).where(store.scoring_keys.c.paper_id == paper.id)
                )
            ).one()
            assert await store.read_paper(db, uuid4(), context) is None
            stored_paper = (
                await db.execute(select(store.papers).where(store.papers.c.id == paper.id))
            ).one()
        assert stored_paper.review_policy == BASIC_QUIZ_REVIEW_POLICY
        assert record.rule_version == store.SCORING_RULE_VERSION
        for generated, surface, saved in zip(
            fixture["questions"], paper.questions, record.items, strict=True
        ):
            QUESTION.validate(surface)
            assert saved["topic_ids"] == generated["topic_ids"]
            assert saved["question_id"] == surface["question_id"]
            assert saved["version"] == surface["version"]
            assert saved["explanation"] == generated["explanation"]
            assert saved["dimensions"] == generated["dimensions"]
            if isinstance(generated["answer"], list):
                assert saved["reference"] == [
                    surface["options"][i - 1]["id"] for i in generated["answer"]
                ]
            else:
                assert saved["reference"] == generated["answer"]

    dbwork(exercise)


@pytest.mark.parametrize(
    "profile",
    ["all_advanced", "mostly_application", "all_basic_objective", "essays_only", "partial"],
)
def test_composition_preferences_do_not_block_reviewed_publication(profile):
    payload = deepcopy(BANKER_QUIZ)
    questions = payload["questions"]
    if profile == "all_advanced":
        for question in questions:
            question["dimensions"]["difficulty"] = "深入推理"
    elif profile == "mostly_application":
        for question in questions[1:]:
            question["dimensions"]["difficulty"] = "常规应用"
    elif profile == "all_basic_objective":
        questions.pop()
    elif profile == "essays_only":
        questions[:] = [questions[-1]]
    else:
        questions[:] = questions[:2]

    async def exercise(sessions):
        owner, context = await seed(sessions, "银行家算法", BANKER)
        adapter = ReplayAdapter("questions", payload)
        ident = await generate_questions(
            sessions, owner, context, uuid4(), ProviderGateway(adapter)
        )
        audit = ReplayAdapter("review", PASS)
        paper = await review_and_publish(
            sessions, owner, context, ident, uuid4(), ReviewAgent(ProviderGateway(audit))
        )
        assert audit.payloads[0]["candidate"] == payload
        assert [question["kind"] for question in paper.questions] == [q["kind"] for q in questions]
        async with sessions() as db:
            keys = await db.scalar(
                select(store.scoring_keys.c["items"]).where(
                    store.scoring_keys.c.paper_id == paper.id
                )
            )
        assert [key["dimensions"] for key in keys] == [q["dimensions"] for q in questions]
        assert [key["topic_ids"] for key in keys] == [q["topic_ids"] for q in questions]

    dbwork(exercise)


@pytest.mark.parametrize(
    "defect,code",
    [
        ("missing_answer", "MISSING_ANSWER"),
        ("out_of_range", "ANSWER_DOMAIN"),
        ("wrong_type", "ANSWER_DOMAIN"),
        ("duplicate_answer", "ANSWER_DOMAIN"),
        ("duplicate_option", "DUPLICATE_OPTIONS"),
        ("judge_three", "ANSWER_DOMAIN"),
        ("bad_topic", "INVALID_TOPIC_REFERENCE"),
        ("unsupported_type", "INVALID_QUESTION_OUTPUT"),
        ("malformed", "INVALID_QUESTION_OUTPUT"),
        ("empty", "INVALID_QUESTION_OUTPUT"),
        ("over_capacity", "INVALID_QUESTION_OUTPUT"),
        ("answer_leak", "ANSWER_DISCLOSURE"),
        ("transport", "INVALID_OUTPUT"),
        ("timeout", "TIMEOUT"),
    ],
)
def test_invalid_generation_stops_before_candidate_and_records_reason(defect, code):
    async def exercise(sessions):
        owner, context = await seed(sessions, "银行家算法", BANKER)
        payload = deepcopy(BANKER_QUIZ)
        first = payload["questions"][0]
        if defect == "missing_answer":
            del first["answer"]
        elif defect == "out_of_range":
            first["answer"] = [9]
        elif defect == "wrong_type":
            first["answer"] = "two options"
        elif defect == "duplicate_answer":
            first["answer"] = [1, 1]
        elif defect == "duplicate_option":
            first["options"][1] = first["options"][0]
        elif defect == "judge_three":
            payload["questions"][2]["options"].append("未知")
        elif defect == "bad_topic":
            first["topic_ids"] = ["topic-from-another-course"]
        elif defect == "unsupported_type":
            first["kind"] = "simulation"
        elif defect == "malformed":
            payload["questions"] = "incomplete output"
        elif defect == "empty":
            payload["questions"] = []
        elif defect == "over_capacity":
            payload["questions"] *= 9
        elif defect == "answer_leak":
            first["prompt"] += " 正确答案：最大需求和已分配量"
        elif defect == "transport":
            payload = ProviderError(ProviderErrorCode.INVALID_OUTPUT)
        elif defect == "timeout":
            payload = ProviderError(ProviderErrorCode.TIMEOUT)
        adapter = ReplayAdapter("questions", payload)
        attempt = uuid4()
        with pytest.raises((QuizBuildError, ProviderError)):
            await generate_questions(sessions, owner, context, attempt, ProviderGateway(adapter))
        assert len(adapter.payloads) == 1
        async with sessions() as db:
            assert await store.read_paper(db, owner, context) is None
            assert (
                await db.scalar(
                    select(store.candidates.c.id).where(
                        store.candidates.c.course_id == context.course_id
                    )
                )
                is None
            )
            failure = (
                await db.execute(
                    select(store.build_failures).where(store.build_failures.c.attempt_id == attempt)
                )
            ).one()
        assert failure.reason == code
        assert failure.stage == "questions"
        if defect in ("missing_answer", "wrong_type", "bad_topic"):
            assert failure.question_number == 1

    dbwork(exercise)


@pytest.mark.parametrize(
    "verdict,error,code",
    [
        (REJECT, QuizBuildError, "QUIZ_REVIEW_REJECTED"),
        ({**REJECT, "verdict": "revise"}, QuizBuildError, "QUIZ_REVIEW_REVISE"),
        ({**PASS, "issues": REJECT["issues"]}, ReviewSchemaError, "INVALID_QUIZ_REVIEW_OUTPUT"),
    ],
)
def test_nonpassing_review_keeps_only_private_candidate(verdict, error, code):
    async def exercise(sessions):
        owner, context = await seed(sessions, "栈", STACK)
        unchecked = deepcopy(STACK_QUIZ)
        unchecked["questions"][2]["answer"] = "先弹出 A，然后弹出 B。"
        candidate_id = await generate_questions(
            sessions,
            owner,
            context,
            uuid4(),
            ProviderGateway(ReplayAdapter("questions", unchecked)),
        )
        adapter = ReplayAdapter("review", verdict)
        attempt = uuid4()
        with pytest.raises(error):
            await review_and_publish(
                sessions,
                owner,
                context,
                candidate_id,
                attempt,
                ReviewAgent(ProviderGateway(adapter)),
            )
        assert adapter.payloads[0]["candidate"] == unchecked
        async with sessions() as db:
            assert await store.read_paper(db, owner, context) is None
            assert (await store.read_candidate(db, owner, context, candidate_id)).id == candidate_id
            failure = (
                await db.execute(
                    select(store.build_failures).where(store.build_failures.c.attempt_id == attempt)
                )
            ).one()
        assert failure.reason == code
        assert failure.stage == "review"

    dbwork(exercise)


@pytest.mark.parametrize(
    "prompt,explanation",
    [
        (
            "依次压入 A、B；允许中途弹出一次。下一次弹出的是哪个元素？",
            "如果已经弹出过 B，则下一次弹出 A；否则下一次弹出 B。",
        ),
        (
            "某个允许抵消的事务栈在提交后按哪项事务协议执行回滚？",
            "课堂未提供事务协议或回滚行为。",
        ),
    ],
    ids=["ambiguous", "ungrounded"],
)
def test_advanced_single_type_quiz_still_requires_a_passing_review(prompt, explanation):
    question = item("single", prompt, [1], explanation, options=["A", "B"])
    question["dimensions"]["difficulty"] = "深入推理"

    async def exercise(sessions):
        owner, context = await seed(sessions, "栈", STACK)
        adapter = ReplayAdapter("questions", {"questions": [question]})
        ident = await generate_questions(
            sessions, owner, context, uuid4(), ProviderGateway(adapter)
        )
        audit = ReplayAdapter("review", REJECT)
        with pytest.raises(QuizBuildError, match="QUIZ_REVIEW_REJECTED"):
            await review_and_publish(
                sessions, owner, context, ident, uuid4(), ReviewAgent(ProviderGateway(audit))
            )
        assert audit.payloads[0]["candidate"] == {"questions": [question]}
        async with sessions() as db:
            assert await store.read_paper(db, owner, context) is None

    dbwork(exercise)


def test_cross_course_and_owner_are_rejected_before_review():
    async def exercise(sessions):
        owner, source = await seed(sessions, "栈", STACK)
        other, target = await seed(sessions, "银行家算法", BANKER)
        candidate_id = await generate_questions(
            sessions,
            owner,
            source,
            uuid4(),
            ProviderGateway(ReplayAdapter("questions", STACK_QUIZ)),
        )
        adapter = ReplayAdapter("review", PASS)
        reviewer = ReviewAgent(ProviderGateway(adapter))
        with pytest.raises(SnapshotError, match="QUIZ_CANDIDATE_UNAVAILABLE"):
            await review_and_publish(sessions, other, target, candidate_id, uuid4(), reviewer)
        with pytest.raises(SnapshotError, match="NOT_FOUND"):
            await review_and_publish(sessions, other, source, candidate_id, uuid4(), reviewer)
        assert adapter.payloads == []

    dbwork(exercise)


def test_paper_is_rolled_back_if_protected_keys_cannot_be_saved(monkeypatch):
    original = store._split_questions

    def invalid_keys(checkpoint):
        public, _ = original(checkpoint)
        return public, {"invalid": "not an array"}

    async def exercise(sessions):
        owner, context = await seed(sessions, "栈", STACK)
        candidate_id = await generate_questions(
            sessions,
            owner,
            context,
            uuid4(),
            ProviderGateway(ReplayAdapter("questions", STACK_QUIZ)),
        )
        monkeypatch.setattr(store, "_split_questions", invalid_keys)
        with pytest.raises(IntegrityError):
            await review_and_publish(
                sessions,
                owner,
                context,
                candidate_id,
                uuid4(),
                ReviewAgent(ProviderGateway(ReplayAdapter("review", PASS))),
            )
        async with sessions() as db:
            assert await store.read_paper(db, owner, context) is None

    dbwork(exercise)
