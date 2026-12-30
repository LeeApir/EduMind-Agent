from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_accounts import client, guest
from test_basic_quiz_answers import paper  # noqa: F401
from test_basic_quiz_api import browsers  # noqa: F401
from test_course_mastery_evidence import _json, _mark
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_mistake_book import revoked_course
from test_quiz_followup_variant import review_for

from app.api.course_mastery import router
from app.api.learning_overview import router as overview_router
from app.services.basic_quiz_store import SCORING_RULE_VERSION
from app.services.course_step_store import document_digest, one, query
from app.services.course_topics import read_topic_work
from app.services.mastery_annotations import AnnotationKey, save_annotations


def _read(url, actor=None, status=200):
    app = FastAPI()
    app.include_router(router)
    app.include_router(overview_router)
    with TestClient(app, base_url="https://testserver") as browser:
        if actor is not None:
            browser.cookies.update(actor.cookies)
        result = browser.get(url)
    assert result.status_code == status, result.text
    assert result.headers["cache-control"] == "no-store"
    return result.json()


@pytest.mark.parametrize("paper", ["stack", "banker"], indirect=True)
def test_current_course_mastery_basis_counts_and_access(paper):  # noqa: F811
    first, other, _, _, _, body, _ = paper
    _, submission = review_for(paper)
    course, sid = UUID(body["course_id"]), UUID(submission["submission_id"])
    version, pid = body["course_version"], UUID(body["paper_id"])
    path = f"/api/courses/{course}/mastery"
    assert _read(path, status=401) == {"code": "UNAUTHORIZED"}
    with client() as visitor:
        guest(visitor)
        assert _read(path, visitor, 403) == {"code": "LOGIN_REQUIRED"}
    assert _read(path, other, 404) == {"code": "NOT_FOUND"}

    feedback = submission["items"][0]

    async def seed(sessions):
        async with sessions.begin() as db:
            row = await one(
                db,
                """
                SELECT s.owner_id,k.items FROM basic_quiz_submissions s
                JOIN basic_quiz_scoring_keys k ON k.paper_id=s.paper_id WHERE s.id=:sid
            """,
                sid=sid,
            )
            owner = row["owner_id"]
            work = await read_topic_work(db, owner, course)
            topic = work.manifest.topics[0]
            question = feedback["question"]
            await query(
                db,
                """
                UPDATE basic_quiz_topic_manifests SET manifest=jsonb_set(
                    manifest, '{topics,0,assessment_goals}', '["判断另一条件","识别无效输入"]'
                ) WHERE course_id=:course AND course_version=:version
            """,
                course=course,
                version=version,
            )
            await save_annotations(
                db,
                AnnotationKey(
                    owner,
                    course,
                    version,
                    "basic_quiz",
                    pid,
                    question["question_id"],
                    question["version"],
                ),
                row["items"][0],
                [_mark(topic, "original")],
            )
            return owner, topic, row["items"][0]

    owner, topic, scoring = dbwork(seed)
    first_result = _read(path, first)["topics"][0]
    assert (
        first_result["level"],
        first_result["assessed_target_count"],
        first_result["target_count"],
        first_result["evidence_count"],
    ) == ("not_mastered", 1, 3, 1)
    assert [target["level"] for target in first_result["targets"]] == [
        "not_mastered",
        "unassessed",
        "unassessed",
    ]
    assert first_result["review_suggested"] and first_result["targets"][0]["error_streak"] == 1
    (basis,) = first_result["targets"][0]["evidence"]
    assert basis["question_id"] == feedback["question"]["question_id"]
    assert basis["response"] == feedback["response"] and basis["submission_id"] == str(sid)
    assert "reference" not in basis and "scoring_key" not in basis

    async def practice(sessions, version=version):
        async with sessions.begin() as db:
            last = None
            for prompt in ("检验条件后更新量。", "逆推上一步资源变化。", "比较两个完成次序。"):
                job, last = uuid4(), uuid4()
                q = {"question_id": job.hex, "version": 1, "kind": "fill", "prompt": prompt}
                result = {
                    **feedback,
                    "question": q,
                    "response": "1",
                    "reference": "1",
                    "result": "correct",
                    "topics": [feedback["topics"][0]],
                }
                key = {**scoring, "question_id": job.hex, "reference": "1", "topic_ids": [topic.id]}
                await query(
                    db,
                    """
                    INSERT INTO personalized_jobs(id,course_id,owner_id,course_version,scope,
                        question,question_id,question_version,scoring_key,state)
                    VALUES (:id,:course,:owner,:version,'{}',CAST(:q AS jsonb),:qid,1,
                        CAST(:key AS jsonb),'submitted')
                """,
                    id=job,
                    course=course,
                    owner=owner,
                    version=version,
                    q=_json(q),
                    qid=job.hex,
                    key=_json(key),
                )
                await query(
                    db,
                    """
                    INSERT INTO personalized_attempts(id,job_id,owner_id,course_id,course_version,
                        question_id,question_version,ordinal,rule_version,feedback,digest,hint_seen)
                    VALUES (:id,:job,:owner,:course,:version,:qid,1,1,:rule,
                        CAST(:feedback AS jsonb),:digest,false)
                """,
                    id=last,
                    job=job,
                    owner=owner,
                    course=course,
                    version=version,
                    qid=job.hex,
                    rule=SCORING_RULE_VERSION,
                    feedback=_json(result),
                    digest=document_digest(result),
                )
                await save_annotations(
                    db,
                    AnnotationKey(
                        owner,
                        course,
                        version,
                        "personalized",
                        job,
                        job.hex,
                        1,
                    ),
                    key,
                    [_mark(topic, job.hex)],
                )
            return last

    last = dbwork(practice)
    observed = _read(path, first)
    assert _read(path, first) == observed
    summary = observed["topics"][0]
    assert (summary["level"], summary["assessed_target_count"], summary["target_count"]) == (
        "proficient",
        1,
        3,
    )
    assert [t["level"] for t in summary["targets"]] == [
        "proficient",
        "unassessed",
        "unassessed",
    ]
    assert not summary["review_suggested"]
    overview = _read("/api/learning-analysis/overview", first)
    current = overview["current"]
    assert current["distribution"][0] == 1
    assert sum(current["distribution"]) == len(observed["topics"])
    assert current["distribution"] == overview["courses"][0]["distribution"]

    with revoked_course(course):
        assert _read(path, first, 404) == {"code": "NOT_FOUND"}

    dbwork(lambda sessions: practice(sessions, "0" * 64))
    assert _read(path, first) == observed

    async def retract(sessions):
        async with sessions.begin() as db:
            await query(db, "DELETE FROM personalized_attempts WHERE id=:id", id=last)

    dbwork(retract)
    rebuilt = _read(path, first)["topics"][0]
    assert rebuilt["level"] == "basic" and rebuilt["evidence_count"] == 3
    assert all(e["attempt_id"] != str(last) for t in rebuilt["targets"] for e in t["evidence"])
