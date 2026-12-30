"""Smoke the real application router and lifespan with an isolated, fixed gateway."""

import json
import time

from fastapi.testclient import TestClient
from test_basic_quiz_answers import answer, key, paper  # noqa: F401
from test_basic_quiz_api import browsers  # noqa: F401
from test_basic_quiz_generation import PASS
from test_course_output import configure
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_quiz_followup_explanation import expect, submit
from test_quiz_followup_variant import APPROVED, STACK, binding, url_for
from test_quiz_followup_worker import POLICY

from app.main import app
from app.services import basic_quiz_submissions
from app.services.course_runtime import activate_dispatch
from app.services.mistake_entries import backfill_original_mistakes
from app.services.provider_gateway import StructuredResult, TokenUsage
from app.services.quiz_followup_jobs import POLICY_ENV


def test_mounted_followup_worker_and_book(paper, monkeypatch):  # noqa: F811
    student, other, _, _, _, body, questions = paper
    original, _, essay = questions
    submission, review = submit(paper, {0: [original["options"][0]["id"]], 2: "先弹出 C"})
    url = url_for(submission, original["question_id"])
    explanation = url.removesuffix("variant") + "explanation"
    bookmark = url_for(submission, essay["question_id"]).removesuffix("variant") + "bookmark"
    calls = []

    class FixedGateway:
        async def generate_structured(self, request):
            calls.append(request.stage)
            if request.stage == "review":
                value = APPROVED if calls[-2] == "variant" else PASS
            else:
                value = {
                    "explain": {"text": "后进先出，B 最后入栈，所以先弹出 B。"},
                    "variant": STACK,
                }[request.stage]
            return StructuredResult(value, "fixed", TokenUsage(10, 4))

    async def activate(sessions):
        async with sessions.begin() as db:
            await activate_dispatch(db, drained=True)

    dbwork(activate)
    configure(monkeypatch, None, structured_adapter=FixedGateway())
    monkeypatch.delenv(POLICY_ENV, raising=False)

    def ready(client, path):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            response = client.get(path)
            assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
            data = response.json()
            if data["state"] == "ready":
                return data
            assert data["state"] == "running", data
            time.sleep(0.05)
        raise AssertionError("Follow-up consumer did not publish.")

    with TestClient(app, base_url="https://testserver", headers=student.headers) as client:
        client.cookies.update(student.cookies)
        expect(
            client.post(url, json=binding(body, original), headers=key()),
            409,
            {"code": "GENERATION_DISABLED"},
        )
        assert not calls
        assert client.post(bookmark, json={**body, "version": 1}, headers=key()).status_code == 200
        monkeypatch.setenv(POLICY_ENV, json.dumps(POLICY))
        for path in (explanation, url):
            expect(
                client.post(path, json=binding(body, original), headers=key()),
                202,
                {"state": "running", "generation": 1},
            )
            published = ready(client, path)
        assert calls == ["explain", "review", "variant", "review"]
        assert set(published) == {"state", "generation", "question"}
        question = published["question"]
        payload = {
            **binding(body, original, 1),
            "answer": answer(question, [question["options"][1]["id"]]),
        }
        receipt = client.post(url + "/answer", json=payload, headers=key())
        assert receipt.status_code == 200 and receipt.json()["feedback"]["result"] == "incorrect"
        entries = client.get("/api/mistakes").json()["groups"][0]["entries"]
        assert {entry["origin"] for entry in entries} == {"original", "variant"}
        assert len(entries) == 3
        assert client.get(submission).json() == review
        expect(other.get(url), 404, {"code": "NOT_FOUND"})
        expect(other.get(explanation), 404, {"code": "NOT_FOUND"})
        assert other.get("/api/mistakes").json() == {"groups": []}
        assert client.post("/api/auth/logout").status_code == 204
        expect(client.get(url), 401, {"code": "UNAUTHORIZED"})
    monkeypatch.setenv("EDUMIND_OM_GENERATION_DEV", "0")
    with TestClient(app, base_url="https://testserver", headers=student.headers) as reopened:
        # The logged-out token cannot be used after a worker restart.
        reopened.cookies.update(student.cookies)
        expect(reopened.get(url), 401, {"code": "UNAUTHORIZED"})
    assert calls == ["explain", "review", "variant", "review"]


def test_mistake_book_waits_for_historical_index(paper, monkeypatch):  # noqa: F811
    student, other, _, _, _, _, questions = paper

    async def legacy(*args, **kwargs):
        pass

    with monkeypatch.context() as patch:
        patch.setattr(basic_quiz_submissions, "_collect_original_mistakes", legacy)
        submit(paper, {0: [questions[0]["options"][0]["id"]]})
    expect(student.get("/api/mistakes"), 503, {"code": "UNAVAILABLE"})
    assert other.get("/api/mistakes").json() == {"groups": []}

    async def catch_up(sessions):
        async with sessions.begin() as db:
            await backfill_original_mistakes(db)
            assert (await backfill_original_mistakes(db)).inserted == 0

    dbwork(catch_up)
    assert len(student.get("/api/mistakes").json()["groups"][0]["entries"]) == 1
