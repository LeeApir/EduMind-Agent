import json
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_basic_quiz_api import browsers  # noqa: F401
from test_basic_quiz_product import product_publication
from test_course_topics import BANKER, material
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_personalized_generation import Fixed

from app.api.course_analysis import router as analysis_router
from app.api.learning_history import router as history_router
from app.api.learning_overview import router as overview_router
from app.api.mistakes import router as legacy_book
from app.api.personalized_practice import router
from app.services.course_step_store import one
from app.services.generated_classrooms import save_generated_classroom
from app.services.personalized_answers import evidence_fact, source_for
from app.services.personalized_jobs import POLICY_ENV
from app.services.personalized_worker import dispatch_practice
from app.services.provider_gateway import ProviderGateway


@pytest.mark.parametrize("essay", [False, True])
def test_score_replay_reopen_and_real_mistake_origin(browsers, monkeypatch, essay):  # noqa: F811
    owner, browser, other, _ = browsers
    limits = {"calls": 3, "input_bytes": 100_000, "tokens": 200_000}
    monkeypatch.setenv(POLICY_ENV, json.dumps({"generate": limits, "review": limits}))

    async def seed(sessions):
        if essay:
            course = uuid4()
            async with sessions.begin() as db:
                await save_generated_classroom(
                    db, owner, course, "安全序列", material(course, "银行家算法", BANKER)
                )
                from app.services.personalized_scope import practice_material
                work = await practice_material(db, owner, course)
                from app.services.course_runtime import activate_dispatch
                await activate_dispatch(db, drained=True)
            return course, work.source.version
        course, version, _ = await product_publication(sessions, owner, automatic=False)
        return course, version

    course, course_version = dbwork(seed)
    app = FastAPI()
    app.include_router(router)
    app.include_router(legacy_book)
    app.include_router(analysis_router)
    app.include_router(history_router)
    app.include_router(overview_router)
    start = f"/api/courses/{course}/personalized-practice"

    class AnswerFixture(Fixed):
        async def generate_structured(self, request):
            result = await super().generate_structured(request)
            if request.stage == "generate" and essay:
                result.value.update(
                    kind="essay", prompt="如何计算剩余需求？请说明步骤。",
                    answer="最大需求减去已分配量。", explanation="两者的差为剩余需求。",
                )
            return result

    adapter = AnswerFixture("success")

    async def prepare(sessions):
        for _ in range(2):
            assert await dispatch_practice(sessions, lambda: ProviderGateway(adapter))

    headers = {**browser.headers, "Idempotency-Key": uuid4().hex}
    version = {"course_version": course_version, "generation": 1}
    with TestClient(app, base_url="https://testserver", cookies=browser.cookies) as client:
        created = client.post(start, json={"mode": "smart", "course_version": course_version},
                              headers=headers)
        assert created.status_code == 202, created.text
        path = f"{start}/{created.json()['exercise_id']}"
        dbwork(prepare)
        question = client.get(path).json()["question"]
        payload = {**version, "answer": {
            "question_id": question["question_id"], "version": question["version"],
            "value": "用减法计算。" if essay else "A",
        }}
        first = client.post(path + "/answer", json=payload, headers=headers)
        assert first.status_code == 200, first.text
        result = first.json()
        assert result["feedback"]["result"] == ("self" if essay else "incorrect")
        assert client.post(path + "/answer", json=payload, headers=headers).json() == result
        assert client.get(path).json()["feedback"] == result["feedback"]
        assert client.post(path + "/answer", json=payload, headers={
            **headers, "Idempotency-Key": uuid4().hex,
        }).json()["code"] == "ALREADY_SUBMITTED"
        attempt_id = result["attempt_id"]
        detail = f"/api/mistakes/personalized/{attempt_id}"
        if essay:
            assert client.get(detail).status_code == 404
            collected = client.post(path + "/bookmark", json=version, headers=headers)
            assert collected.status_code == 200, collected.text
            assert client.post(path + "/bookmark", json=version, headers=headers).json() == (
                collected.json()
            )
        entry = client.get(detail).json()["entry"]
        assert entry["origin"] == "personalized"
        assert not {"paper_id", "submission_id"} & entry.keys()
        assert entry["incorrect_count"] == int(not essay)
        recent = client.get("/api/personalized-practice").json()["recent"]
        assert recent[0]["attempt_id"] == attempt_id

        async def inspect(sessions):
            async with sessions.begin() as db:
                source = await source_for(db, owner, UUID(attempt_id))
                evidence = await evidence_fact(db, source)
                assert evidence["source_ref"]["id"] == attempt_id
                assert evidence["attributions"] == []
                assert evidence["response"] == payload["answer"]["value"]
                assert evidence["hint_seen"] is None
                count = await one(db, """
                    SELECT count(*) AS count FROM personalized_attempts WHERE job_id=:id
                """, id=source["job_id"])
                assert count["count"] == 1

        dbwork(inspect)

        legacy = client.get("/api/mistakes")
        assert legacy.json() == {"groups": []}
        assert legacy.headers["cache-control"] == "no-store"
        mixed = client.get("/api/mistakes", params={"view": "mixed", "consolidated": "false"})
        assert mixed.json()["view"] == "mixed"
        assert mixed.json()["groups"][0]["entries"] == [entry]
        assert client.get("/api/mistakes?view=mixed&view=mixed").status_code == 422
        assert client.get("/api/mistakes?view=new").status_code == 422
        assert client.get("/api/mistakes?view=mixed&consolidated=true").json()["groups"] == []
        assert client.get(f"/api/mistakes/personalized/{uuid4()}").status_code == 404

        prompt = client.get(detail + "/redo")
        assert prompt.status_code == 200
        assert "reference" not in prompt.json()["question"]
        binding = {field: entry[field] for field in (
            "course_id", "course_version", "question_id", "version", "revision"
        )}
        marked = client.post(detail + "/mark", json={**binding, "consolidated": True},
                             headers=headers)
        assert marked.status_code == 200, marked.text
        redo = client.post(detail + "/redo", json={
            **binding, "revision": marked.json()["revision"], "answer": payload["answer"],
        }, headers=headers)
        assert redo.status_code == 200, redo.text
        assert [a["source"] for a in redo.json()["attempts"]] == ["personalized", "redo"]
        assert redo.json()["entry"]["consolidated"] is essay
        assert redo.json()["attempts"][0]["feedback"] == result["feedback"]

        analysis = f"/api/courses/{course}/analysis/attempts"
        params = {"course_version": course_version}
        personal = client.get(f"{analysis}/personalized/{attempt_id}", params=params)
        assert personal.status_code == 200
        assert personal.json()["feedback"] == result["feedback"]
        assert personal.json()["original_quiz"] is None

        async def redo_identity(sessions):
            async with sessions.begin() as db:
                row = await one(db, """
                    SELECT id FROM personalized_attempts WHERE job_id=:job AND ordinal=2
                """, job=UUID(created.json()["exercise_id"]))
                return row["id"]

        redo_id = dbwork(redo_identity)
        repeated = client.get(f"{analysis}/redo/{redo_id}", params=params)
        assert repeated.status_code == 200
        assert repeated.json()["origin_ref"] == personal.json()["ref"]
        assert repeated.json()["feedback"] == redo.json()["attempts"][1]["feedback"]
        history = client.get("/api/learning-analysis/history", params={"course_id": str(course)})
        assert history.status_code == 200
        rows = [item for day in history.json()["days"] for item in day["items"]]
        assert [row["type"] for row in rows] == ["review", "practice"]
        assert rows[1]["locator"] == {
            "kind": "personalized", "exercise_id": created.json()["exercise_id"],
            "attempt_id": attempt_id,
        }
        assert rows[0]["locator"] == {
            "kind": "personalized_history", "first_attempt_id": attempt_id,
            "attempt_id": rows[0]["activity_id"],
        }
        assert rows[0]["activity_id"] != attempt_id
        assert [row["reviewed_mistakes"] for row in rows] == [1, 0]
        assert all(row["mode"] == "smart" for row in rows)
        overview = client.get("/api/learning-analysis/overview").json()
        assert overview["coverage"] == "complete_for_enabled_sources"
        assert overview["totals"]["completed_exercises"] == 2
        assert overview["totals"]["reviewed_mistakes"] == 1

        with TestClient(app, base_url="https://testserver", cookies=other.cookies) as outsider:
            assert outsider.get(path).status_code == 404
            assert outsider.get(detail).status_code == 404
            assert outsider.get("/api/mistakes?view=mixed").json()["groups"] == []
