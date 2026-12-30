from copy import deepcopy
from uuid import UUID, uuid4

import pytest
from test_basic_quiz_answers import answer, key, paper  # noqa: F401
from test_basic_quiz_api import browsers  # noqa: F401
from test_basic_quiz_generation import STACK_QUIZ
from test_basic_quiz_product import product_publication
from test_course_analysis import app, browser, read
from test_course_mastery_evidence import _json
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_mistake_book import revoked_course
from test_quiz_followup_explanation import submit
from test_quiz_followup_variant import (
    APPROVED,
    STACK,
    binding,
    http,  # noqa: F401
    review_for,
    surface,
    url_for,
)

from app.services.basic_quiz_drafts import Answer
from app.services.course_step_store import document_digest, one, query
from app.services.quiz_followup_common import append_attempt, load_original_source


def address(body):
    return f"/api/courses/{body['course_id']}/analysis"


def locate(client, body, source, aid, **kwargs):
    return read(client, address(body) + f"/attempts/{source}/{aid}",
                params={"course_version": body["course_version"]}, **kwargs)


@pytest.mark.parametrize("paper", ["stack", "banker"], indirect=True)
def test_frozen_quiz_counts_and_feedback(paper):  # noqa: F811
    first, other, _, _, base, body, questions = paper
    path = address(body)
    with browser(app(), first) as owner, browser(app(), other) as outsider:
        initial = read(owner, path)
        assert initial["quiz_stats_state"] == "no_submission"
        assert all(t["counts"]["accuracy"] is None for t in initial["question_types"])
        assert read(owner, path + "/quizzes")["items"] == []
        locate(owner, body, "basic_quiz", f"{uuid4()}:{questions[0]['question_id']}",
               status=404, code="NOT_FOUND")
        wrong = questions[0]["options"][-1 if len(questions) == 4 else 0]["id"]
        answers = {0: [wrong], len(questions) - 1: "解释步骤"}
        if len(questions) == 4:
            answers[1] = "4"
        draft = {**body, "revision": 0, "focus": None,
                 "answers": [answer(questions[i], value) for i, value in answers.items()]}
        assert first.put(base + "/draft", json=draft, headers=key()).status_code == 200
        command = {**body, "revision": 1, "confirm_blanks": True}
        headers = key()
        sent = first.post(base + "/submissions", json=command, headers=headers)
        assert sent.status_code == 200, sent.text
        replay = first.post(base + "/submissions", json=command, headers=headers)
        assert replay.json() == sent.json()
        review = sent.json()
        sid = review["submission_id"]
        history = read(owner, path + "/quizzes")
        assert len(history["items"]) == 1
        record = history["items"][0]
        correct = int(len(questions) == 4)
        assert record["counts"] == {
            "issued_count": len(questions), "answered_count": 2 + correct, "correct": correct,
            "incorrect": 1, "blank": 1, "self": 1, "objective_answered": 1 + correct,
            "accuracy": correct / (1 + correct),
        }
        assert record["version_state"] == "current"
        assert "attempts" not in record
        data = read(owner, path)
        kinds = {item["kind"]: item["counts"] for item in data["question_types"]}
        assert len(kinds) == 5 and kinds["essay"]["accuracy"] is None
        assert kinds["essay"]["self"] == 1 and kinds["fill"]["correct"] == correct
        assert sum(c["issued_count"] for c in kinds.values()) == len(questions)
        items = read(owner, path + "/quizzes", params={"submission_id": sid})["items"][0]
        assert [a["position"] for a in items["attempts"]] == list(range(1, len(questions) + 1))
        for item, original in zip(items["attempts"], review["items"], strict=True):
            ref = item["ref"]
            assert ref["attempt_id"] == sid + ":" + original["question"]["question_id"]
            detail = locate(owner, body, ref["source"], ref["attempt_id"])
            assert detail["question"] == original["question"]
            if original["result"] == "blank":
                assert detail["detail_state"] == "question_only"
                assert "feedback" not in detail and detail["original_quiz"] is None
                assert "reference" not in str(detail) and "explanation" not in str(detail)
                assert "reference" in original
            else:
                assert detail["feedback"] == original
                assert detail["original_quiz"]["submission_id"] == sid
        aid = items["attempts"][0]["ref"]["attempt_id"]
        locate(outsider, body, "basic_quiz", aid, status=404, code="NOT_FOUND")
        locate(owner, {**body, "course_version": "0" * 64}, "basic_quiz", aid,
               status=404, code="NOT_FOUND")
        locate(owner, body, "variant", aid, status=404, code="NOT_FOUND")
        read(owner, path + "/quizzes", params={"submission_id": sid, "cursor": "invalid"},
             status=422, code="INVALID_INPUT")
        with revoked_course(UUID(body["course_id"])):
            locate(owner, body, "basic_quiz", aid, status=404, code="NOT_FOUND")
            read(owner, path + "/quizzes", status=404, code="NOT_FOUND")


@pytest.fixture
def essay_paper(monkeypatch, request):
    monkeypatch.setattr("test_basic_quiz_answers.STACK_QUIZ", {
        "questions": [deepcopy(STACK_QUIZ["questions"][-1])],
    })
    return request.getfixturevalue("paper")


def test_only_self_assessment_has_no_objective_denominator(essay_paper):
    first, _, _, _, _, body, questions = essay_paper
    submit(essay_paper, {len(questions) - 1: "先出栈，再更新栈顶。"})
    with browser(app(), first) as owner:
        record = read(owner, address(body) + "/quizzes")["items"][0]
        assert record["counts"]["issued_count"] == 1
        assert record["counts"]["accuracy"] is None
        assert record["counts"]["self"] == 1 and record["counts"]["blank"] == len(questions) - 1


def test_variant_and_redo_resolve_the_actual_attempt(paper, http):  # noqa: F811
    first, _, _, _, _, body, questions = paper
    submission, review = review_for(paper)
    sid = UUID(review["submission_id"])
    original = questions[0]
    url = url_for(submission, original["question_id"])
    with http(first) as student:
        variant = surface(student, url, body, original, STACK, APPROVED)
        payload = {**binding(body, original, 1), "answer": answer(
            variant, [variant["options"][1]["id"]],
        )}
        sent = student.post(url + "/answer", json=payload, headers=key())
        assert sent.status_code == 200, sent.text

    async def redo(sessions):
        async with sessions.begin() as db:
            row = await one(db, """
                SELECT owner_id,id FROM followup_attempts WHERE submission_id=:sid
                  AND source='variant'
            """, sid=sid)
            source = await load_original_source(
                db, owner_id=row["owner_id"], course_id=UUID(body["course_id"]),
                submission_id=sid, question_id=original["question_id"],
            )
            attempt = await append_attempt(
                db, source=source, origin="variant", kind="redo",
                answer=Answer.model_validate(answer(variant, [variant["options"][0]["id"]])),
            )
            return str(row["id"]), str(attempt.id)

    aid, redo_id = dbwork(redo)
    with browser(app(), first) as owner:
        result = locate(owner, body, "variant", aid)
        assert result["feedback"] == sent.json()["feedback"]
        assert result["origin_ref"]["attempt_id"] == f"{sid}:{original['question_id']}"
        repeated = locate(owner, body, "redo", redo_id)
        assert repeated["origin_ref"] == result["ref"]
        assert repeated["feedback"]["result"] == "correct"
        assert repeated["question"] == variant
        original_id = f"{sid}:{original['question_id']}"
        initial = locate(owner, body, "basic_quiz", original_id)
        assert initial["feedback"] == review["items"][0]
        assert initial["review_links"][-1]["kind"] == "variant"
        assert locate(owner, body, "variant", aid) == result
        locate(owner, body, "redo", aid, status=404, code="NOT_FOUND")
        assert len(read(owner, address(body) + "/quizzes")["items"]) == 1
        assert sum(t["counts"]["issued_count"] for t in read(owner, address(body))[
            "question_types"
        ]) == len(questions)


def test_historical_receipt_and_partial_review(paper):  # noqa: F811
    first, _, _, _, _, body, questions = paper
    _, review = review_for(paper)
    sid = UUID(review["submission_id"])
    course = UUID(body["course_id"])
    old_version = "a" * 64
    historical = {**review, "course_version": old_version, "paper_id": str(uuid4()),
                  "submission_id": str(uuid4())}

    async def seed(sessions):
        async with sessions.begin() as db:
            row = await one(db, "SELECT owner_id FROM basic_quiz_submissions WHERE id=:id", id=sid)
            await query(db, """
                INSERT INTO basic_quiz_topic_manifests(course_id,course_version,manifest)
                SELECT course_id,:old,
                    jsonb_set(manifest,'{course_version}',to_jsonb(CAST(:old AS varchar)))
                FROM basic_quiz_topic_manifests WHERE course_id=:course AND course_version=:version
            """, course=course, version=body["course_version"], old=old_version)
            cand = uuid4()
            await query(db, """
                INSERT INTO basic_quiz_candidates(id,course_id,course_version,digest,questions)
                VALUES (:id,:course,:old,:old,'{}')
            """, id=cand, course=course, old=old_version)
            await query(db, """
                INSERT INTO basic_quiz_papers(id,course_id,course_version,candidate_id,
                    review_policy,questions)
                VALUES (:id,:course,:old,:cand,'fixed',CAST(:questions AS jsonb))
            """, id=UUID(historical["paper_id"]), course=course, old=old_version, cand=cand,
                questions=_json(questions))
            await query(db, """
                INSERT INTO basic_quiz_submissions
                  (id,owner_id,paper_id,revision,key_digest,request_digest,review,review_digest,
                   submitted_at)
                VALUES (:id,:owner,:paper,1,:old,:old,CAST(:review AS jsonb),:digest,
                        clock_timestamp()-interval '1 day')
            """, id=UUID(historical["submission_id"]), owner=row["owner_id"],
                paper=UUID(historical["paper_id"]), old=old_version, review=_json(historical),
                digest=document_digest(historical))
            return row["owner_id"]

    owner_id = dbwork(seed)
    other_course, _, _ = dbwork(lambda s: product_publication(s, owner_id, automatic=False))
    path = address(body)
    old_id = historical["submission_id"] + ":" + questions[0]["question_id"]

    async def lose_items(sessions):
        async with sessions.begin() as db:
            partial = {**historical, "items": []}
            await query(db, """
                UPDATE basic_quiz_submissions
                SET review=CAST(:review AS jsonb),review_digest=:digest
                WHERE id=:id
            """, id=UUID(historical["submission_id"]), review=_json(partial),
                digest=document_digest(partial))

    with browser(app(), first) as owner:
        first_page = read(owner, path + "/quizzes", params={"limit": 1})
        assert first_page["items"][0]["submission_id"] == str(sid)
        cursor = first_page["page"]["next_cursor"]
        second = read(owner, path + "/quizzes", params={"cursor": cursor})
        assert second["items"][0]["version_state"] == "historical"
        detail = locate(owner, historical, "basic_quiz", old_id)
        assert detail["feedback"] == review["items"][0] and detail["review_links"] == []
        assert not detail["counted_target_ids"]
        locate(owner, {**historical, "course_id": other_course}, "basic_quiz", old_id,
               status=404, code="NOT_FOUND")
        assert sum(t["counts"]["issued_count"] for t in read(owner, path)["question_types"]) == (
            len(questions)
        )
        dbwork(lose_items)
        row = read(owner, path + "/quizzes", params={
            "submission_id": historical["submission_id"],
        })["items"][0]
        assert row["detail_state"] == "summary_only" and row["counts"] is None
        assert row["attempts"] == []
        locate(owner, historical, "basic_quiz", old_id, status=404, code="NOT_FOUND")
