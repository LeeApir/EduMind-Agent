from datetime import UTC, datetime
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_basic_quiz_answers import paper  # noqa: F401
from test_basic_quiz_api import browsers, check  # noqa: F401
from test_basic_quiz_generation import PASS, ReplayAdapter, item
from test_basic_quiz_product import product_publication
from test_course_mastery_evidence import _json, _mark
from test_course_topics import STACK, FixedAdapter, candidate, draft, material
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_mistake_book import revoked_course
from test_quiz_followup_explanation import submit
from test_quiz_followup_variant import review_for

from app.agents.review_agent import ReviewAgent
from app.api.course_analysis import router
from app.api.course_mastery import router as mastery_router
from app.services.basic_quiz_drafts import Answer
from app.services.basic_quiz_generation import generate_questions, review_and_publish
from app.services.basic_quiz_store import SCORING_RULE_VERSION, read_quiz_context
from app.services.course_step_store import document_digest, one, query
from app.services.course_topics import extract_topics, read_topic_work, save_topics
from app.services.generated_classrooms import save_generated_classroom
from app.services.learning_overview import read_overview
from app.services.mastery_annotations import AnnotationKey, save_annotations
from app.services.provider_gateway import ProviderGateway
from app.services.quiz_followup_common import append_attempt, load_original_source


def app():
    server = FastAPI()
    server.include_router(router)
    server.include_router(mastery_router)
    return server


def browser(server, actor=None):
    return TestClient(
        server, base_url="https://testserver", cookies=actor.cookies if actor else None,
    )


def read(client, path, *, params=None, status=200, code=None):
    result = client.get(path, params=params)
    assert result.status_code == status, result.text
    assert result.headers["Cache-Control"] == "no-store"
    if code:
        assert result.json() == {"code": code}
    return result.json()


def topic_detail(client, path, version, **params):
    return read(client, path, params={"course_version": version, **params})


@pytest.mark.parametrize("paper", ["stack", "banker"], indirect=True)
def test_analysis_reuses_mastery_and_only_lists_readable_facts(paper):  # noqa: F811
    first, other, _, _, _, body, _ = paper
    _, review = review_for(paper)
    course, sid, pid = map(UUID, (body["course_id"], review["submission_id"], body["paper_id"]))
    version = body["course_version"]
    feedback = review["items"][0]
    q = feedback["question"]
    server = app()
    path = f"/api/courses/{course}/analysis"

    async def seed(sessions):
        async with sessions.begin() as db:
            row = await one(db, """
                SELECT s.owner_id,k.items FROM basic_quiz_submissions s
                JOIN basic_quiz_scoring_keys k ON k.paper_id=s.paper_id WHERE s.id=:sid
            """, sid=sid)
            owner = row["owner_id"]
            work = await read_topic_work(db, owner, course)
            topic = work.manifest.topics[0]
            await query(db, """
                UPDATE basic_quiz_topic_manifests SET manifest=jsonb_set(
                    manifest, '{topics,0,assessment_goals}', '["判断另一条件","识别无效输入"]'
                ) WHERE course_id=:course AND course_version=:version
            """, course=course, version=version)
            key = AnnotationKey(owner, course, version, "basic_quiz", pid,
                                q["question_id"], q["version"])
            await save_annotations(db, key, row["items"][0], [_mark(topic, "original")])
            source = await load_original_source(
                db, owner_id=owner, course_id=course, submission_id=sid,
                question_id=q["question_id"],
            )
            redo = await append_attempt(db, source=source, origin="original", kind="redo",
                                       answer=Answer(question_id=q["question_id"],
                                                     version=q["version"],
                                                     value=feedback["reference"]))
            return owner, topic, row["items"][0], str(redo.id)

    owner, topic, scoring, redo_id = dbwork(seed)
    detail_path = f"{path}/topics/{topic.id}"

    async def add(sessions, label, *, goal=None, hint=False, novelty="distinct", version=version):
        job, attempt = uuid4(), uuid4()
        q = {"question_id": job.hex, "version": 1, "kind": "fill", "prompt": label}
        result = {**feedback, "question": q, "response": "1", "reference": "1",
                  "result": "correct", "topics": [feedback["topics"][0]]}
        key = {**scoring, "question_id": job.hex, "reference": "1", "topic_ids": [topic.id]}
        async with sessions.begin() as db:
            await query(db, """
                INSERT INTO personalized_jobs(id,course_id,owner_id,course_version,scope,
                    question,question_id,question_version,scoring_key,state)
                VALUES (:id,:course,:owner,:version,'{}',CAST(:q AS jsonb),:qid,1,
                    CAST(:key AS jsonb),'submitted')
            """, id=job, course=course, owner=owner, version=version, q=_json(q),
                qid=job.hex, key=_json(key))
            await query(db, """
                INSERT INTO personalized_attempts(id,job_id,owner_id,course_id,course_version,
                    question_id,question_version,ordinal,rule_version,feedback,digest,hint_seen)
                VALUES (:id,:job,:owner,:course,:version,:qid,1,1,:rule,
                    CAST(:feedback AS jsonb),:digest,:hint)
            """, id=attempt, job=job, owner=owner, course=course, version=version, qid=job.hex,
                rule=SCORING_RULE_VERSION, feedback=_json(result), digest=document_digest(result),
                hint=hint)
            mark = _mark(topic, "original" if novelty == "equivalent" else job.hex, novelty=novelty)
            if goal:
                mark["target_id"] = goal
            await save_annotations(
                db, AnnotationKey(owner, course, version, "personalized", job, job.hex, 1),
                key, [mark],
            )
        return str(attempt)

    with browser(server, first) as signed_in, browser(server, other) as outsider:
        def compare(level, assessed):
            data = read(signed_in, path)
            reference = read(signed_in, f"/api/courses/{course}/mastery")["topics"]
            assert data["topics"] == [{k: t[k] for k in data["topics"][0]} for t in reference]
            assert data["distribution"]["total"] == 2
            assert sum(data["distribution"][k] for k in (
                "proficient", "basic", "initial", "not_mastered", "unassessed",
            )) == 2
            assert data["coverage"] == {"assessed_target_count": assessed, "target_count": 4}
            assert data["topics"][0]["level"] == level
            return topic_detail(signed_in, detail_path, version)

        before = compare("not_mastered", 1)
        assert before["targets"][0]["review_suggested"]
        assert before["targets"][0]["error_streak"] == 1
        assert before["targets"][0]["evidence_count"] == 1
        assert before["review_links"][0]["target"]["scene_id"] == "scene-1"
        assert before["review_links"][1]["state"] == "unavailable"
        roles = {a["ref"]["attempt_id"]: a for a in before["attempts"]}
        original_id = f"{sid}:{q['question_id']}"
        assert roles[original_id]["counted_target_ids"] == [topic.assessment_goal]
        assert roles[redo_id]["role"] == "redo" and roles[redo_id]["counted_target_ids"] == []

        ids = [dbwork(lambda s: add(s, prompt)) for prompt in (
            "检验条件后更新量。", "逆推上一步资源变化。", "比较两个完成次序。",
        )]
        hinted = dbwork(lambda s: add(s, "提示后作答。", hint=True))
        missing = dbwork(lambda s: add(s, "送达信息缺失。", hint=None))
        duplicate = dbwork(lambda s: add(s, "更换同一条件的数值。", novelty="equivalent"))
        old = dbwork(lambda s: add(s, "过期材料中的类似问题。", version="0" * 64))

        detail = compare("proficient", 1)
        observed = {a["ref"]["attempt_id"]: a for a in detail["attempts"]}
        assert all(observed[a]["role"] == "counted" for a in ids)
        assert observed[hinted]["role"] == "assisted"
        assert observed[missing]["role"] == "unverified"
        assert observed[duplicate]["role"] == "equivalent"
        assert old not in observed
        assert detail["targets"][0]["evidence_count"] == 4
        assert all("reference" not in row and "response" not in row for row in observed.values())

        lower = dbwork(lambda s: add(s, "检查另一独立约束。", goal="判断另一条件"))
        mixed = compare("initial", 2)
        assert [t["level"] for t in mixed["targets"]] == ["proficient", "initial", "unassessed"]
        first_page = topic_detail(signed_in, detail_path, version, limit=1)
        cursor = first_page["page"]["next_cursor"]
        assert first_page["attempts"][0]["ref"]["attempt_id"] == lower
        with revoked_course(course):
            read(signed_in, detail_path, params={"course_version": version, "cursor": cursor},
                 status=404, code="NOT_FOUND")

        async def retract(sessions):
            async with sessions.begin() as db:
                await query(db, "DELETE FROM personalized_attempts WHERE id=:id", id=UUID(lower))

        dbwork(retract)
        compare("proficient", 1)
        next_page = topic_detail(signed_in, detail_path, version, cursor=cursor, limit=1)
        assert next_page["attempts"][0]["ref"]["attempt_id"] != lower
        read(signed_in, path + "/topics/topic-2",
             params={"course_version": version, "cursor": cursor},
             status=422, code="INVALID_INPUT")
        read(signed_in, detail_path, params={"course_version": version, "cursor": cursor + "A"},
             status=422, code="INVALID_INPUT")
        read(signed_in, detail_path, params={"course_version": "0" * 64},
             status=409, code="STALE_VERSION")
        read(outsider, path, status=404, code="NOT_FOUND")
        read(outsider, detail_path, params={"course_version": version, "cursor": cursor},
             status=404, code="NOT_FOUND")



def test_unmarked_paper_uses_topic_scores_without_faking_target_coverage(browsers):  # noqa: F811
    owner, first, other, _ = browsers
    course = uuid4()
    names = "ABCDEFG"
    lesson_points = [(n, f"课堂说明如何判断知识点 {n}。") for n in names]
    items = [
        item("fill", prompt, "1", "固定题解", topic=topic)
        for prompt, topic in (
            ("读取当前边界。", 1), ("复核停止条件。", 1), ("追踪输入状态。", 2),
            ("比较更新顺序。", 2), ("判断终止分支。", 3), ("检查两个前置约束。", 4),
            ("说明组合条件。", 4), ("标出处置结果。", 3),
        )
    ]
    items[5]["topic_ids"].append("topic-5")
    items[6].update(kind="essay", answer="此处为自评答案", topic_ids=["topic-4", "topic-5"])
    for index in (5, 6):
        items[index]["dimensions"]["breadth"] = "多知识点结合"

    async def publish(sessions):
        async with sessions.begin() as db:
            await save_generated_classroom(
                db, owner, course, "知识点基础复核",
                material(course, "知识点基础复核", lesson_points),
            )
            source = (await read_topic_work(db, owner, course)).source
        candidates = [
            candidate(*point, scene=f"scene-{i}", importance="拓展" if i >= 6 else "核心")
            for i, point in enumerate(lesson_points, 1)
        ]
        for i in (1, 2, 4):
            candidates[i]["assessment_goals"] = ["检查其他条件", "比较另一条路径"]
        manifest = await extract_topics(source, ProviderGateway(FixedAdapter(candidates)))
        async with sessions.begin() as db:
            await save_topics(db, owner, source, manifest)
            context = await read_quiz_context(db, owner, course)
        choice = await generate_questions(
            sessions, owner, context, uuid4(),
            ProviderGateway(ReplayAdapter("questions", {"questions": items})),
        )
        await review_and_publish(
            sessions, owner, context, choice, uuid4(),
            ReviewAgent(ProviderGateway(ReplayAdapter("review", PASS))),
        )

    dbwork(publish)
    quiz_path = f"/api/courses/{course}/basic-quiz"
    ready = check(first.get(quiz_path), 200)
    body = {k: ready[k] for k in ("course_id", "course_version", "paper_id")}
    _, review = submit(
        (first, other, None, None, quiz_path, body, ready["questions"]),
        dict(enumerate(["1", "2", "1", "2", "1", "2", "学生的自评作答", "1"])),
    )
    path = f"/api/courses/{course}/analysis"
    version = ready["course_version"]
    sid = review["submission_id"]

    with browser(app(), first) as signed_in, browser(app(), other) as outsider:
        summary = read(signed_in, path)
        assert [t["level"] for t in summary["topics"]] == [
            "initial", "initial", "basic", "not_mastered", "not_mastered",
            "unassessed", "unassessed",
        ]
        assert [t["review_suggested"] for t in summary["topics"]] == [
            True, True, False, True, True, False, False,
        ]
        assert summary["coverage"] == {"assessed_target_count": 0, "target_count": 13}
        mastery = read(signed_in, f"/api/courses/{course}/mastery")["topics"]
        assert [t["evidence_count"] for t in mastery] == [2, 2, 2, 1, 1, 0, 0]
        assert [t["target_count"] for t in mastery] == [1, 3, 3, 1, 3, 1, 1]
        assert not any(t["assessed_target_count"] for t in mastery)
        detail = topic_detail(signed_in, path + "/topics/topic-5", version)
        assert [
            (a["position"], a["role"], a["counted_target_ids"]) for a in detail["attempts"]
        ] == [(6, "counted", []), (7, "non_objective", [])]
        quiz = read(signed_in, path + "/quizzes", params={"submission_id": sid})
        attempts = quiz["items"][0]["attempts"]
        assert len(attempts) == 8
        assert sum(attempt["role"] == "counted" for attempt in attempts) == 7
        read(outsider, path, status=404, code="NOT_FOUND")

    async def overview(sessions):
        async with sessions.begin() as db:
            whole = await read_overview(db, owner, datetime.now(UTC), 2**63 - 1,
                                       ZoneInfo("UTC"), "7", None)
            row = next(t for t in whole["courses"] if t["course_id"] == str(course))
            assert row["distribution"] == [0, 1, 2, 2, 2]
            assert whole["current"]["distribution"] == row["distribution"]

    dbwork(overview)


def test_analysis_distinguishes_readiness_and_excludes_non_private_courses(browsers):  # noqa: F811
    owner, signed_in, _, visitor = browsers
    server = app()
    course, version, _ = dbwork(lambda s: product_publication(s, owner, automatic=False))
    path = f"/api/courses/{course}/analysis"
    pending = uuid4()

    async def seed_pending(sessions):
        async with sessions.begin() as db:
            job = uuid4()
            await query(db, """
                INSERT INTO om_course_jobs
                    (id,user_id,course_id,idempotency_key,goal,state,failure_code)
                VALUES (:job,:owner,:course,:key,'栈','failed','BUDGET')
            """, job=job, owner=owner, course=pending, key=str(job))

    dbwork(seed_pending)

    async def change(sessions, state):
        async with sessions.begin() as db:
            if state == "shared":
                await query(db, """
                    INSERT INTO catalog_releases
                      (id,package_id,version,manifest_digest,graph_version,payload,approval,status)
                    VALUES (:id,:package,'v1',:digest,'test','{}','{}','approved')
                """, id=course, package=str(course), digest=course.hex)
                return
            if state == "failed":
                await query(db, """
                    INSERT INTO basic_quiz_preparations
                        (course_id,course_version,owner_id,generation,stage,state)
                    VALUES (:course,:version,:owner,1,'topics','failed')
                """, course=course, version=version, owner=owner)
                return
            material = draft(STACK)
            if state in ("handout", "changed_handout"):
                progress = {"status": "ready", "draft": material}
                if state == "changed_handout":
                    progress["draft"] = {**material, "summary": "已变化的讲义摘要。"}
                await query(db, """
                    UPDATE om_course_jobs SET progress=jsonb_set(
                      progress,'{handout}',CAST(:branch AS jsonb)
                    ) WHERE published_course_id=:course AND user_id=:owner
                """, course=course, owner=owner, branch=_json(progress))
            topics = [] if state == "empty" else [{
                "id": "topic-1", "name": "栈顺序", "summary": "最后入栈的元素最先出栈。",
                "importance": "核心", "assessment_goal": "解释出栈顺序", "handout_sections": [1],
                "scenes": [{"scene_id": "scene-1",
                            "quote": "最后入栈的元素最先出栈。"}],
            }]
            await query(db, """
                UPDATE basic_quiz_topic_manifests SET manifest=CAST(:manifest AS jsonb)
                WHERE course_id=:course AND course_version=:version
            """, course=course, version=version, manifest=_json({
                "course_version": version, "topics": topics,
                "handout_digest": document_digest(material) if state in (
                    "handout", "changed_handout",
                ) else None,
            }))

    with browser(server, signed_in) as active, browser(server, visitor) as guest:
        with browser(server) as anonymous:
            read(anonymous, path, status=401, code="UNAUTHORIZED")
        read(guest, path, status=403, code="LOGIN_REQUIRED")
        read(active, f"/api/courses/{pending}/analysis", status=409, code="NOT_READY")
        preparing = read(active, path)
        assert preparing["topics_state"] == "preparing" and preparing["distribution"] is None
        dbwork(lambda s: change(s, "failed"))
        read(active, path, status=503, code="UNAVAILABLE")
        dbwork(lambda s: change(s, "empty"))
        empty = read(active, path)
        assert empty["topics_state"] == "empty"
        assert not any(empty["distribution"].values())
        dbwork(lambda s: change(s, "unanswered"))
        unanswered = read(active, path)
        assert unanswered["topics_state"] == "ready"
        assert unanswered["distribution"]["unassessed"] == unanswered["distribution"]["total"] == 1
        detail = topic_detail(active, path + "/topics/topic-1", version)
        assert detail["attempts"] == [] and detail["targets"][0]["evidence_count"] == 0
        assert detail["targets"][0]["review_suggested"] is False
        dbwork(lambda s: change(s, "handout"))
        link = topic_detail(active, path + "/topics/topic-1", version)["review_links"][1]
        assert link["target"] == {
            "course_version": version, "scene_id": "scene-1", "chapter": "ch1",
        }
        dbwork(lambda s: change(s, "changed_handout"))
        link = topic_detail(active, path + "/topics/topic-1", version)["review_links"][1]
        assert link == {"kind": "handout", "state": "unavailable", "target": None}

        async def designated(db, ident):
            return version if ident == course else None

        server.state.quiz_test_course_version = designated
        read(active, path, status=404, code="NOT_FOUND")
        del server.state.quiz_test_course_version
        dbwork(lambda s: change(s, "shared"))
        read(active, path, status=404, code="NOT_FOUND")
