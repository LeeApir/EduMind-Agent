"""Test independent handout recovery and quiz preparation after classroom publication."""

import json
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from test_basic_quiz_generation import BANKER_QUIZ
from test_basic_quiz_worker import FixedQuizGateway
from test_course_continuation_capacity import dispose
from test_course_generation_jobs import account, setup, step_resume, submit  # noqa: F401
from test_course_output import configure
from test_course_prefetch import GOAL, OrderedReplay
from test_course_runtime import PROTOCOL, drain_classroom, owner_scope, runtime  # noqa: F401
from test_course_topics import BANKER, candidate, draft
from test_free_course_api import dbwork, migrate  # noqa: F401

from app.core import provider_factory
from app.main import app
from app.models.course_generation_job import CourseGenerationJob
from app.services.basic_quiz_worker import dispatch_next as dispatch_quiz
from app.services.course_runtime import dispatch_next
from app.services.course_step_store import one, query
from app.services.practice_output import configured_practice
from app.services.provider_gateway import (
    OutputFailureReason,
    ProviderError,
    ProviderErrorCode,
    StructuredResult,
    TextResult,
    TokenUsage,
)


class BankerQuiz(FixedQuizGateway):
    async def generate_structured(self, request):
        if request.stage == "topics":
            work = json.loads(request.prompt.messages[-1].content)
            items = []
            for title, line in self.lessons:
                scene = next(scene["id"] for scene in work["scenes"] if line in scene["narration"])
                items.append(candidate(title, line, scene=scene))
            self.stages.append("topics")
            return StructuredResult({"topics": items}, "fixed", TokenUsage(13, 7))
        return await super().generate_structured(request)


@pytest.mark.parametrize(
    ("revoked", "historical_diagnostic"), [(False, False), (False, True), (True, False)],
    ids=["continued", "historical-core-mapping", "revoked"],
)
def test_handout_mapping_retry_and_automatic_quiz_are_independent(
    runtime, monkeypatch, revoked, historical_diagnostic,  # noqa: F811
):
    adapter, _ = runtime
    replay = OrderedReplay(2, simulation=True)
    handout_calls = []

    async def lesson(kind, order, value):
        if kind == "actions":
            value = [{"type": "text", "content": BANKER[order - 1][1]}]
        if kind == "content" and order == 2 and replay.visits[kind, order] == 1:
            raise ProviderError(
                ProviderErrorCode.INVALID_OUTPUT,
                output_failure_reason=OutputFailureReason.OUTPUT_TOKEN_LIMIT,
                usage=TokenUsage(11, 7),
            )
        return value

    replay.on_request = lesson

    async def fixed(request):
        system, user = (message.content for message in request.messages)
        if "edumind.course-handout.v1" not in system:
            return await replay.generate_text(request)
        handout_calls.append(system)
        outlines = json.loads(user[user.index("{"):])["outlines"]
        result = draft(BANKER)
        for section, outline in zip(result["core"], outlines, strict=True):
            section["outlineIds"] = [outline["id"]]
        if len(handout_calls) == 1:
            result["core"][1]["outlineIds"] = ["rejected-unverified-id"]
        else:
            assert "previous handout failed outline mapping" in system
            assert "Check core outlineIds against the current outline" in system
            assert ("Use only outline IDs from the supplied outline" in system) is (
                not historical_diagnostic
            )
            assert "rejected-unverified-id" not in system
        return TextResult(json.dumps(result, ensure_ascii=False), "fixed", TokenUsage(11, 7))

    monkeypatch.setattr(adapter, "generate_text", fixed)
    quiz = BankerQuiz(lessons=BANKER, questions=BANKER_QUIZ)
    configure(monkeypatch, adapter, window=9000, structured_adapter=quiz)
    client = TestClient(app, base_url="https://testserver")
    headers = {**account(client), **PROTOCOL}
    submitted = submit(client, headers, GOAL)
    assert submitted.status_code == 202, submitted.text
    work = owner_scope(client, submitted.json())
    cid = submitted.json()["course_id"]
    course = UUID(cid)
    path = f"/api/om-course-jobs/{cid}"

    async def run(sessions):
        async with sessions.begin() as db:
            job = await db.get(CourseGenerationJob, work.job)
            job.progress = {**job.progress, "automatic_retries": False}
        for _ in range(3):
            assert await dispatch_next(sessions, "classroom")
        assert await dispatch_next(sessions, "handout")
        handout = client.get(path + "/handout", headers=PROTOCOL).json()
        assert handout["error"] == "CORE_MAPPING" and handout["draft"] is None
        assert handout["retry_available"]
        assert len(handout_calls) == 1
        if historical_diagnostic:
            async with sessions.begin() as db:
                job = await db.get(CourseGenerationJob, work.job)
                saved = {**job.progress["handout"]}
                saved.pop("mapping_failure")
                job.progress = {**job.progress, "handout": saved}
        assert client.get(path + "/handout", headers=PROTOCOL).json() == handout

        assert await dispatch_next(sessions, "classroom")
        interrupted = client.get(path + "/classroom", headers=PROTOCOL).json()
        assert interrupted["job"]["error_code"] == "OUTPUT_TRUNCATED"
        assert len(interrupted["classroom"]["scenes"]) == 1
        monkeypatch.setenv("EDUMIND_OM_CLASSROOM_CONTINUATION", "1")
        classroom_command = {**headers, "Idempotency-Key": str(uuid4())}
        assert step_resume(
            client, cid, classroom_command, interrupted["job"]["revision"],
        ).status_code == 202
        assert await drain_classroom(sessions)
        completed = client.get(path + "/classroom", headers=PROTOCOL).json()
        assert completed["job"]["status"] == "succeeded"
        assert completed["classroom"]["scenes"][:1] == interrupted["classroom"]["scenes"]
        assert client.get(path + "/handout", headers=PROTOCOL).json() == handout

        if revoked:
            async with sessions.begin() as db:
                await query(db, """
                    UPDATE om_run_grants SET revoked=true WHERE id IN (
                        SELECT grant_id FROM om_runtime_jobs WHERE job_id=:job)
                """, job=work.job)
        quiz_gateway = configured_practice(provider_factory.build_default_provider_gateway)
        for _ in range(3):
            assert await dispatch_quiz(sessions, gateway_factory=quiz_gateway) is (not revoked)
        assert not await dispatch_quiz(sessions, gateway_factory=quiz_gateway)
        command = {**headers, "Idempotency-Key": str(uuid4())}
        first = step_resume(client, cid, command, handout["revision"], action="handout/retry")
        assert first.status_code == (409 if revoked else 202), first.text
        if not revoked:
            duplicate = step_resume(
                client, cid, command, handout["revision"], action="handout/retry",
            )
            assert duplicate.status_code == 200
            assert await dispatch_next(sessions, "handout")
        assert not await dispatch_next(sessions, "handout")
        reopened_handout = client.get(path + "/handout", headers=PROTOCOL).json()
        assert len(handout_calls) == (1 if revoked else 2)
        assert reopened_handout["status"] == ("failed" if revoked else "ready")
        assert client.get(path + "/handout", headers=PROTOCOL).json() == reopened_handout
        reopened_classroom = client.get(path + "/classroom", headers=PROTOCOL).json()
        assert reopened_classroom["classroom"] == completed["classroom"]
        assert reopened_classroom["job"]["revision"] == completed["job"]["revision"]
        assert quiz.stages == ([] if revoked else ["topics", "questions", "review"])
        async with sessions() as db:
            paper = await one(db, "SELECT id FROM basic_quiz_papers WHERE course_id=:id", id=course)
            assert (paper is None) is revoked

    try:
        dbwork(run)
    finally:
        dbwork(lambda sessions: dispose(sessions, work))
