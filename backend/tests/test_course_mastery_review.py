import json
from copy import deepcopy
from uuid import UUID, uuid4

import pytest
from test_basic_quiz_api import browsers  # noqa: F401
from test_basic_quiz_generation import BANKER_QUIZ, STACK_QUIZ, ReplayAdapter
from test_basic_quiz_worker import (
    FixedQuizGateway,
    dispatch,
    grant,
    passing_item_audit,
    publication,
)
from test_course_topics import BANKER as BANKER_LESSONS
from test_course_topics import STACK as STACK_LESSONS
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_quiz_followup_variant import (
    APPROVED,
    BANKER,
    STACK,
    binding,
    http,  # noqa: F401
    key,
    paper,  # noqa: F401
    review_for,
    tick,
    url_for,
)

from app.services.basic_quiz_store import read_paper, read_quiz_context
from app.services.course_mastery_review import (
    checked_marking,
    comparison_inventory,
    uncovered_core_targets,
)
from app.services.course_step_store import document_bytes, document_digest, one, query
from app.services.mastery_annotations import AnnotationKey, read_annotations, save_annotations


def _mark(lessons, *, topic=1):
    return {
        "topic_id": f"topic-{topic}",
        "target_id": f"追踪{lessons[topic - 1][0]}的步骤",
        "decision_structure": "trace required operations in order",
        "primary_ability": "process_tracking",
    }


@pytest.mark.parametrize(
    "fixture,lessons", [(STACK_QUIZ, STACK_LESSONS), (BANKER_QUIZ, BANKER_LESSONS)]
)
def test_original_marking_is_private_and_does_not_gate_publication(fixture, lessons):
    async def run(sessions):
        owner, course, version = await publication(sessions, automatic=True, lessons=lessons)
        data = deepcopy(fixture)
        mark = _mark(lessons)
        data["questions"][0]["mastery"] = mark
        data["questions"][1]["mastery"] = {"invalid": True}
        data["questions"][-1]["mastery"] = _mark(lessons, topic=2)
        adapter = FixedQuizGateway(lessons=lessons, questions=data)

        def review(request):
            payload = json.loads(request.prompt.messages[-1].content)
            assert payload["references"]["mastery_comparison"] == []
            audit = passing_item_audit(request)
            audit["items"][0]["mastery"] = mark
            audit["items"][1]["mastery"] = {"topic_id": "invented"}
            audit["items"][-1]["mastery"] = _mark(lessons, topic=2)
            return audit

        adapter.review_response = review
        for stage in ("topics", "questions", "review"):
            await grant(sessions, owner, course, version, stage)
            assert await dispatch(sessions, adapter)
        assert not await dispatch(sessions, adapter)
        assert adapter.stages == ["topics", "questions", "review"]
        async with sessions() as db:
            context = await read_quiz_context(db, owner, course)
            ready = await read_paper(db, owner, context)
            assert len(ready.questions) == len(data["questions"])
            keys = await one(
                db, "SELECT items FROM basic_quiz_scoring_keys WHERE paper_id=:id", id=ready.id
            )
            annotations = []
            for surface, scoring in zip(ready.questions, keys["items"], strict=True):
                assert "mastery" not in surface and "mastery" not in scoring
                k = AnnotationKey(
                    owner,
                    course,
                    version,
                    "basic_quiz",
                    ready.id,
                    surface["question_id"],
                    surface["version"],
                )
                annotations.append(await read_annotations(db, k, scoring))
            assert [len(items) for items in annotations] == [1] + [0] * (len(ready.questions) - 1)
            assert annotations[0][0]["target_id"] == mark["target_id"]
            assert uncovered_core_targets(context.topics, annotations) == ("topic-2",)

    dbwork(run)


def test_variant_checks_frozen_comparison_without_changing_the_surface(paper, http):  # noqa: F811
    first, _, _, _, _, body, questions = paper
    submission, review = review_for(paper)
    original = questions[0]
    url = url_for(submission, original["question_id"])
    goals = STACK_LESSONS if len(questions) == 3 else BANKER_LESSONS
    mark = _mark(goals)
    candidate = {
        **(STACK if len(questions) == 3 else BANKER),
        "mastery": mark,
    }
    with http(first) as student:
        assert student.post(url, json=binding(body, original), headers=key()).status_code == 202
        assert tick(ReplayAdapter("variant", candidate))

        class Audit(ReplayAdapter):
            async def generate_structured(self, request):
                payload = json.loads(request.prompt.messages[-1].content)
                comparison = payload["mastery_comparison"]
                assert comparison
                self.result = {
                    **APPROVED,
                    "mastery": {
                        **mark,
                        "comparisons": {
                            entry["key"]: "equivalent"
                            if entry["question"] == original
                            else "distinct"
                            for entry in comparison
                            if "topic-1" in entry["topic_ids"]
                        },
                    },
                }
                return await super().generate_structured(request)

        auditor = Audit("review", APPROVED)
        assert tick(auditor)
        assert not tick(auditor)
        ready = student.get(url).json()
        assert ready["state"] == "ready" and "mastery" not in ready["question"]

    async def check(sessions):
        async with sessions() as db:
            row = await one(
                db,
                """
                SELECT attributions FROM mastery_question_annotations
                WHERE source='variant' AND question_id=:question
            """,
                question=ready["question"]["question_id"],
            )
            assert row["attributions"][0]["novelty_check"] == "equivalent"
            assert row["attributions"][0]["topic_id"] == review["items"][0]["topics"][0]["id"]

    dbwork(check)


def test_long_target_history_keeps_early_equivalence_and_fails_closed_on_gaps(paper):  # noqa: F811
    _, _, _, _, _, body, _ = paper

    async def run(sessions):
        course, version = UUID(body["course_id"]), body["course_version"]
        async with sessions.begin() as db:
            owner = (
                await one(db, "SELECT user_id FROM free_courses WHERE id=:course", course=course)
            )["user_id"]
            context = await read_quiz_context(db, owner, course)
            target = context.topics.topics[0].assessment_goal
            proposed = {**_mark(STACK_LESSONS), "decision_steps": ["search_valid_sequence"]}
            candidate = {**STACK, "mastery": proposed}

            async def add(prompt, *, kind="fill", topic="topic-1", audited=None):
                ident = uuid4()
                question = {"kind": kind, "prompt": prompt, "question_id": ident.hex, "version": 1}
                if kind == "single":
                    question["options"] = [
                        {"id": f"option-{i}", "label": label}
                        for i, label in enumerate(STACK["options"])
                    ]
                scoring = {"topic_ids": [topic], "reference": "1", "explanation": "固定已审解法。"}
                await query(
                    db,
                    """
                    INSERT INTO personalized_jobs(id,owner_id,course_id,course_version,scope,
                        state,question,scoring_key,question_id,question_version)
                    VALUES(:id,:owner,:course,:version,'{}','submitted',
                        CAST(:question AS jsonb),CAST(:scoring AS jsonb),:qid,1)
                """,
                    id=ident,
                    owner=owner,
                    course=course,
                    version=version,
                    question=document_bytes(question).decode(),
                    scoring=document_bytes(scoring).decode(),
                    qid=ident.hex,
                )
                if audited is not None:
                    await save_annotations(
                        db,
                        AnnotationKey(
                            owner,
                            course,
                            version,
                            "personalized",
                            ident,
                            ident.hex,
                            1,
                        ),
                        scoring,
                        [
                            {
                                "part_id": "whole",
                                "topic_id": topic,
                                "target_id": target,
                                "review_version": "fixture",
                                "novelty_check": "distinct",
                                **audited,
                            }
                        ],
                    )
                return question

            early = await add(
                candidate["prompt"],
                kind="single",
                audited={"reviewed_family": "early-family", "decision_steps": ["update_state"]},
            )
            for i in range(28):
                await add(f"跨主题自评 {i}", topic="topic-2", kind="essay")
                await add(f"同主题自评 {i}", kind="essay")
                await add(
                    f"无关知识点 {i}",
                    topic="topic-2",
                    audited={
                        "reviewed_family": "topic-two-family",
                        "target_id": context.topics.topics[1].assessment_goal,
                    },
                )
                await add(
                    f"同知识点不同已核实目标 {i}",
                    audited={
                        "reviewed_family": f"other-target-{i}",
                        "target_id": "另一个考查目标",
                    },
                )
                await add(
                    f"已核实同题组历史 {i}",
                    audited={
                        "reviewed_family": "one-family",
                        "decision_steps": ["search_valid_sequence"],
                    },
                )
                await add(
                    f"历史中已核验必须更新状态的题目 {i}",
                    audited={
                        "reviewed_family": f"known-path-{i}",
                        "decision_steps": ["update_state"],
                    },
                )

            async def inventory(question):
                return await comparison_inventory(db, owner, course, version, [question])

            def grade(question, comparison, *, steps=None, complete=True):
                reviewed = dict(question["mastery"])
                if steps is not None:
                    reviewed["decision_steps"] = steps
                if complete:
                    reviewed["comparisons"] = {
                        entry["key"]: "distinct" for entry in comparison or []
                    }
                return checked_marking(
                    reviewed,
                    proposed=question["mastery"],
                    question=question,
                    topic_ids=["topic-1"],
                    manifest=context.topics,
                    inventory=comparison,
                    review_version="fixture",
                )

            comparison = await inventory(candidate)
            assert comparison is not None and len(comparison) <= 4
            assert any(entry["question"] == early for entry in comparison)
            (recorded,) = grade(candidate, comparison)
            assert (recorded["novelty_check"], recorded["reviewed_family"]) == (
                "equivalent",
                "early-family",
            )
            assert not grade(candidate, comparison, steps=["compute_arithmetic"])

            novel = {**candidate, "prompt": "验证给定入栈约束下是否存在合法的出栈序列。"}
            comparison = await inventory(novel)
            assert comparison is not None and len(comparison) <= 3
            assert grade(novel, comparison)[0]["novelty_check"] == "distinct"
            assert not grade(novel, comparison, complete=False)

            for i in range(25):
                await add(f"缺少范围或判定步骤依据的旧题 {i}")
            assert await inventory(novel) is None
            assert not grade(novel, None)
            another = {**novel, "topic_ids": ["topic-2"], "mastery": _mark(STACK_LESSONS, topic=2)}
            combined = await comparison_inventory(db, owner, course, version, [novel, another])
            assert combined is not None
            assert combined[-1]["unavailable_candidates"] == [document_digest(novel)]
            assert any(document_digest(another) in row["candidate_keys"] for row in combined)
            assert not grade(novel, combined, complete=False)

    dbwork(run)
