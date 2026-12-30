from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_basic_quiz_api import browsers  # noqa: F401
from test_basic_quiz_product import product_publication
from test_demo_practice_policy import fixed_permit
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_personalized_generation import Fixed

from app.api.personalized_practice import router
from app.services.course_step_store import one, query
from app.services.demo_practice_policy import demo_practice, demo_stage_ids
from app.services.personalized_worker import dispatch_practice
from app.services.provider_gateway import ProviderGateway


def test_demo_practice_without_paper_reuses_the_same_task_budget(browsers, monkeypatch, tmp_path):
    owner, student, other, _ = browsers

    async def seed(sessions):
        course, version, parent = await product_publication(sessions, owner, automatic=False)
        async with sessions.begin() as db:
            await query(db, """
                UPDATE om_run_grants SET authorization_kind='trial',
                    call_limit=1,byte_limit=1000,token_limit=1000 WHERE id=:id
            """, id=parent)
            assert not await one(db, "SELECT id FROM basic_quiz_papers WHERE course_id=:course",
                                 course=course)
        return course, version, parent

    course, version, parent = dbwork(seed)
    demo, permit = fixed_permit(monkeypatch, tmp_path, owner)
    app = FastAPI()
    app.include_router(router)
    path = f"/api/courses/{course}/personalized-practice"
    headers = {**student.headers, "Idempotency-Key": uuid4().hex}
    token = demo_practice.set(demo)
    try:
        with TestClient(app, base_url="https://testserver", cookies=student.cookies) as client:
            assert client.get(path).json()["topics"] == []
            params = {"course_version": version, "mode": "smart"}
            start = client.post(path, json=params, headers=headers)
            assert start.status_code == 202, start.text
            status = start.json()
            assert client.post(path, json=params, headers=headers).json() == status
            assert client.post(path, json=params, headers={
                **headers, "Idempotency-Key": uuid4().hex,
            }).status_code == 409
            exercise = f"{path}/{status['exercise_id']}"
            with TestClient(app, base_url="https://testserver", cookies=other.cookies) as foreign:
                assert foreign.get(exercise).status_code == 404

            adapter = Fixed("success")

            async def dispatch(sessions):
                for stage in ("generate", "review"):
                    assert await dispatch_practice(sessions, lambda: ProviderGateway(adapter))
                    assert adapter.steps[-1] == stage
                assert not await dispatch_practice(sessions, lambda: ProviderGateway(adapter))
                initial, review = demo_stage_ids(UUID(status["exercise_id"]), permit)
                async with sessions() as db:
                    for ident in (initial, review, parent):
                        row = await one(db, """
                            SELECT authorization_kind,used_calls FROM om_run_grants WHERE id=:id
                        """, id=ident)
                        assert row["authorization_kind"] == "trial"
                        assert row["used_calls"] == (0 if ident == parent else 1)

            dbwork(dispatch)
            ready = client.get(exercise).json()
            assert ready["state"] == "ready"
            assert adapter.steps == ["generate", "review"]
            demo.path.with_suffix(".enabled").unlink()
            response = client.post(exercise + "/answer", json={
                "course_version": version, "generation": ready["generation"],
                "answer": {"question_id": ready["question"]["question_id"],
                           "version": ready["question"]["version"], "value": "A"},
            }, headers={**headers, "Idempotency-Key": uuid4().hex})
            assert response.status_code == 200, response.text
            assert response.json()["feedback"]["result"] == "incorrect"
            assert client.post(path, json=params, headers={
                **headers, "Idempotency-Key": uuid4().hex,
            }).json() == {"code": "GENERATION_DISABLED"}
    finally:
        demo_practice.reset(token)
