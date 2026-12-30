"""Replay practice policy against synthetic Responses wire bodies and isolated grants."""

from copy import deepcopy

import pytest
from test_basic_quiz_worker import FixedQuizGateway, grant, manual, publication, status
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_generation_dispatch import fixture

from app.api.basic_quiz import _status
from app.services.basic_quiz_store import read_paper, read_quiz_context
from app.services.basic_quiz_worker import dispatch_next
from app.services.course_step_store import one, query
from app.services.course_topics import read_topic_work
from app.services.generation_output_policy import OutputProtocol
from app.services.practice_output import PracticeOutput
from app.services.provider_gateway import (
    OutputFailureReason,
    ProviderError,
    ProviderErrorCode,
    ProviderGateway,
    TokenUsage,
)


class Replay:
    def __init__(self, adapter, limits=(), window=16384):
        self.wire, catalog, self.http = fixture(OutputProtocol.RESPONSES, window=window)
        self.adapter = adapter
        self.limits = list(limits)
        self.sent = []
        self.missing = False
        self.policy = PracticeOutput(lambda: ProviderGateway(self), catalog, "fixed-count",
                                     lambda body: 300)

    def output_wire(self, request):
        return self.wire.output_wire(request)

    async def generate_structured(self, request):
        self.sent.append(request)
        if self.limits and self.limits[0] == request.stage:
            self.limits.pop(0)
            raise ProviderError(
                ProviderErrorCode.INVALID_OUTPUT,
                output_failure_reason=OutputFailureReason.OUTPUT_TOKEN_LIMIT,
                usage=None if self.missing else TokenUsage(30, request.prompt.max_output_tokens),
            )
        return await self.adapter.generate_structured(request)


@pytest.mark.parametrize(
    "case", ["topics", "initial", "last", "split", "review", "budget", "pending"])
def test_quiz_policy(case):
    async def run(sessions):
        owner, course, version = await publication(sessions, automatic=False)
        grants = {}
        for stage in ("topics", "questions", "review"):
            grants[stage] = await grant(sessions, owner, course, version, stage)
        adapter = FixedQuizGateway()
        if case == "split":
            adapter.questions = deepcopy(adapter.questions)
            adapter.questions["questions"][:2] = [{}, {}]
        limits = {"topics": ["topics"], "initial": ["questions"],
                  "last": ["questions"] * 3, "review": ["review"]}
        replay = Replay(adapter, limits.get(case, []))

        if case == "pending":
            replay.missing = True
            replay.limits = ["topics"]

        async def tick():
            return await dispatch_next(sessions, gateway_factory=replay.policy)

        await manual(sessions, owner, course, 0)
        assert await tick()
        if case == "pending":
            assert not await tick()
            assert await manual(sessions, owner, course, 1) == "UNKNOWN_DISPATCH"
            assert len(replay.sent) == 1
            async with sessions() as db:
                held = await one(db, "SELECT reserved_tokens FROM om_run_grants WHERE id=:id",
                                 id=grants["topics"])
                assert held["reserved_tokens"] == 16684
            return
        if case == "topics":
            assert not await tick()
            assert (await status(sessions, course, version))["retryable"]
            assert len(replay.sent) == 1
            assert (await manual(sessions, owner, course, 1))["generation"] == 2
            assert await manual(sessions, owner, course, 1) == "STALE_GENERATION"
            assert await tick()
            assert replay.sent[0].prompt.messages != replay.sent[1].prompt.messages
        if case == "budget":
            async with sessions.begin() as db:
                await query(db, "UPDATE om_run_grants SET token_limit=300 WHERE id=:id",
                            id=grants["review"])
        assert await tick()
        if case in {"initial", "last", "split"}:
            async with sessions() as db:
                work = await read_topic_work(db, owner, course)
                for _ in range(2):
                    projected = await _status(db, owner, work)
                    assert projected.get("auto_recovering", False) is (case != "split")
            assert len(replay.sent) == 2
        if case == "split":
            replay.limits = ["questions"]
            async with sessions.begin() as db:
                await query(db, "UPDATE om_run_grants SET call_limit=5 WHERE id=:id",
                            id=grants["questions"])
        for _ in range(7):
            if not await tick():
                break
        row = await status(sessions, course, version)
        assert all(r.prompt.max_output_tokens == 16384 for r in replay.sent)
        assert not replay.http
        if case in ("review", "last", "budget"):
            assert row["state"] == "failed"
            if case == "budget":
                assert not any(r.stage == "review" for r in replay.sent)
                return
            assert row["retryable"]
            if case == "last":
                assert len([r for r in replay.sent if r.stage == "questions"]) == 3
                async with sessions.begin() as db:
                    await query(db, "UPDATE om_run_grants SET call_limit=4 WHERE id=:id",
                                id=grants["questions"])
            await manual(sessions, owner, course, 1)
            assert await tick()
            assert replay.sent[-1].stage == ("review" if case == "review" else "questions")
            if case == "last":
                assert await tick()
        assert (await status(sessions, course, version))["state"] == "ready"
        async with sessions() as db:
            context = await read_quiz_context(db, owner, course)
            paper = await read_paper(db, owner, context)
            assert len(paper.questions) == (1 if case == "split" else 3)
            for stage, grant_id in grants.items():
                usage = await one(db, """
                    SELECT used_calls,reserved_calls FROM om_run_grants WHERE id=:id
                """, id=grant_id)
                assert usage["used_calls"] == sum(r.stage == stage for r in replay.sent)
                assert usage["reserved_calls"] == 0
        if case == "split":
            import json

            groups = [[t["position"] for t in json.loads(r.prompt.messages[-1].content)["targets"]]
                      for r in replay.sent if "repair-v1" in r.prompt.messages[0].content]
            assert groups == [[1, 2], [1], [2]]

    dbwork(run)
