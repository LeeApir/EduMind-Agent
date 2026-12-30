"""Standalone profile routes use the same immutable submissions as analysis."""

from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from test_basic_quiz_answers import paper  # noqa: F401
from test_basic_quiz_api import browsers  # noqa: F401
from test_course_analysis import browser, read
from test_course_mastery_evidence import _mark
from test_course_topics import STACK, material
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_mistake_book import revoked_course
from test_quiz_followup_explanation import submit

from app.api.course_analysis import router as analysis_router
from app.api.learning_profile import router
from app.services.course_step_store import one
from app.services.course_topics import read_topic_work
from app.services.generated_classrooms import save_generated_classroom
from app.services.mastery_annotations import AnnotationKey, save_annotations


@pytest.mark.parametrize("paper", ["stack", "banker"], indirect=True)
def test_profile_before_and_after_submit_with_exact_review_reference(paper):  # noqa: F811
    first, other, _, _, _, binding, questions = paper
    course, pid = map(UUID, (binding["course_id"], binding["paper_id"]))
    version = binding["course_version"]
    prefix = f"/api/courses/{course}"
    path = prefix + "/learning-profile"
    server = FastAPI()
    server.include_router(analysis_router)
    server.include_router(router)

    with browser(server, first) as actor, browser(server, other) as outsider:
        before = read(actor, path)
        assert before["state"] == "before_first_quiz"
        assert before["practice_entry"] == "practice" and before["quiz"] is None
        assert read(outsider, path, status=404, code="NOT_FOUND") == {"code": "NOT_FOUND"}
        _, review = submit(paper, {
            0: [questions[0]["options"][0]["id"]],
            len(questions) - 1: "用步骤说明本次作答。",
        })
        ready = read(actor, path)
        assert ready["state"] == "ready"
        assert ready["quiz"]["submission_id"] == review["submission_id"]
        assert ready["quiz"]["counts"]["self"] == 1
        assert ready["quiz"]["counts"]["blank"] == len(questions) - 2
        assert all(axis["plot_value"] is None for axis in ready["dimensions"])

        async def setup(sessions):
            async with sessions.begin() as db:
                row = await one(db, """
                    SELECT s.owner_id,k.items FROM basic_quiz_submissions s
                    JOIN basic_quiz_scoring_keys k ON k.paper_id=s.paper_id
                    WHERE s.paper_id=:pid
                """, pid=pid)
                owner = row["owner_id"]
                work = await read_topic_work(db, owner, course)
                item = review["items"][0]
                topic = next(t for t in work.manifest.topics if t.id == item["topics"][0]["id"])
                question = item["question"]
                await save_annotations(db, AnnotationKey(
                    owner, course, version, "basic_quiz", pid, question["question_id"],
                    question["version"],
                ), row["items"][0], [
                    {**_mark(topic, "fixed"), "primary_ability": "process_tracking"},
                ])
                empty = uuid4()
                await save_generated_classroom(db, owner, empty, "栈", material(empty, "栈", STACK))
                return empty

        empty = dbwork(setup)
        no_paper = read(actor, f"/api/courses/{empty}/learning-profile")
        assert no_paper["practice_entry"] == "my_learning"
        outcome = review["items"][0]["result"]
        updated = read(actor, path)
        assert updated["behaviors"]["independent"]["count"] == 1
        axis = next(row for row in updated["dimensions"] if row["ability"] == "process_tracking")
        assert axis["plot_value"] == (2 if outcome == "correct" else 1) / 3
        attempt = axis["attempts"][0]
        page = read(actor, path + "/behaviors/independent", params={"course_version": version})
        assert page["items"] == [{**attempt, "role": "counted"}]
        assert page["next_cursor"] is None
        assert read(actor, path + "/behaviors/hint", params={
            "course_version": version,
        })["items"] == []
        ref = attempt["ref"]
        source = read(actor, prefix + "/analysis/attempts/basic_quiz/" + ref["attempt_id"],
                      params={"course_version": version})
        assert source["ref"] == ref and source["feedback"] == review["items"][0]
        read(actor, path + "/behaviors/independent", params={
            "course_version": "0" * 64,
        }, status=409, code="STALE_VERSION")
        with revoked_course(course):
            read(actor, path, status=404, code="NOT_FOUND")
            read(actor, path + "/behaviors/independent", params={
                "course_version": version,
            }, status=404, code="NOT_FOUND")
