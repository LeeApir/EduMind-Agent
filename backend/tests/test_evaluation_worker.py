"""Fixed gateway and real PostgreSQL for the two-stage evaluation boundary."""

import json
from dataclasses import replace
from datetime import datetime, timezone

import pytest
from test_basic_quiz_answers import paper  # noqa: F401
from test_basic_quiz_api import browsers  # noqa: F401
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_learning_evaluation import practice, seed, settings
from test_practice_output import Replay
from test_quiz_followup_explanation import submit
from test_quiz_followup_variant import review_for

from app.services.course_analysis import analysis_work
from app.services.course_step_store import one, query
from app.services.evaluation_result import reviewed_evaluation
from app.services.evaluation_worker import EvaluationGateway, dispatch_evaluation
from app.services.generation_output_policy import OutputCatalog, TokenPrice
from app.services.learning_evaluation import prune_evaluation
from app.services.learning_evaluation_policy import EvaluationLimit
from app.services.learning_profile_view import read_learning_profile
from app.services.provider_gateway import ProviderGateway, StructuredResult, TokenUsage


class Fixed:
    def __init__(self):
        self.calls = []
        self.mode = "valid"

    async def generate_structured(self, request):
        data = json.loads(request.prompt.messages[-1].content)
        self.calls.append(data)
        assert len(data["items"]) <= 12
        assert all(set(item) == {"number", "correct", "primary_ability"} for item in data["items"])
        if self.mode == "timeout":
            raise TimeoutError
        if "draft" in data:
            value = {"passed": self.mode != "reject", "digest": data["digest"]}
            if self.mode == "wrong_digest":
                value["digest"] = "wrong"
        else:
            claims = [
                {"kind": "bounded_strength" if item["correct"] else "single_error",
                 "numbers": [item["number"]]} for item in data["items"]
            ]
            value = {
                "summary": claims[:1],
                "strengths": [c for c in claims if c["kind"] == "bounded_strength"][:2],
                "next_steps": [c for c in claims if c["kind"] == "single_error"][:2],
            }
            if self.mode == "bad_ref":
                value["summary"] = [{"kind": "single_error", "numbers": [99]}]
            if self.mode == "wrong_answer":
                value["summary"] = [{"kind": "bounded_strength", "numbers": [1]}]
            if self.mode == "wrong_pair":
                value["summary"] = [{"kind": "repeated_error", "numbers": [1, 2]}]
            if self.mode == "unsafe":
                value["summary"][0]["url"] = "https://invalid.example"
        return StructuredResult(value, "fixture-v1", TokenUsage(100, 50))


def policy_for_test():
    stage = EvaluationLimit(input_bytes=12000, tokens=18000, cost_micros=100)
    return settings().model_copy(update={"draft": stage, "review": stage})


@pytest.mark.parametrize("paper", ["stack", "banker"], indirect=True)
def test_approved_references_and_failure_keep_previous_evaluation(paper):  # noqa: F811
    policy = policy_for_test()
    owner, course, version, consent, topic = dbwork(lambda s: seed(s, paper, policy))
    scope = owner, course, version, consent, topic
    _, review = review_for(paper)
    fixed = Fixed()
    gateway = EvaluationGateway("fixed", "fixture-v1", ProviderGateway(fixed))

    async def run(sessions):
        async def read():
            async with sessions() as db:
                work = await analysis_work(db, owner, course, designated=None)
                result = await read_learning_profile(db, owner, work)
                return result["evaluation"], await reviewed_evaluation(db, owner, work)

        async def tick():
            return await dispatch_evaluation(sessions, policy, gateway)

        assert (await read())[0]["state"] == "not_generated"
        assert await tick()
        assert (await read())[0]["state"] == "generating"
        assert await tick()
        current, shared = await read()
        assert current["state"] == "ready" and not current["is_stale"]
        assert shared.result.id == current["result"]["id"]
        ref = current["result"]["summary"][0]["refs"][0]
        assert ref == {
            "source": "basic_quiz", "attempt_id": review["submission_id"] + ":"
            + review["items"][0]["question"]["question_id"],
            "course_id": str(course), "course_version": version,
        }
        assert "遗漏" not in current["result"]["summary"][0]["text"]
        assert len(fixed.calls) == 2
        assert not await tick()
        async with sessions.begin() as db:
            for _ in range(5):
                await practice(db, scope)
        for _ in range(4):
            assert not await tick()
        assert await tick()
        fixed.mode = "reject"
        assert await tick()
        failed, shared = await read()
        assert failed == {"state": "failed", "result": current["result"], "is_stale": True}
        assert shared is None
        assert len(fixed.calls) == 4
        async with sessions.begin() as db:
            await query(db, """
                UPDATE profile_evaluation_consents SET granted_at=clock_timestamp()-interval '1 hour',
                    expires_at=clock_timestamp()-interval '1 second'
                WHERE id=:id
            """, id=consent)
        await prune_evaluation(sessions, None)
        assert (await read())[0]["result"] == current["result"]
        assert not await tick()
        assert len(fixed.calls) == 4
        async with sessions.begin() as db:
            await query(db, """
                UPDATE profile_evaluation_consents SET revoked_at=clock_timestamp() WHERE id=:id
            """, id=consent)
        assert (await read())[0]["result"] is None
        await prune_evaluation(sessions, policy)
        async with sessions() as db:
            row = await one(db, """
                SELECT count(*) AS remaining FROM profile_evaluation_jobs
                WHERE course_id=:course AND (body IS NOT NULL OR snapshot IS NOT NULL)
            """, course=course)
            assert row["remaining"] == 0

    dbwork(run)


@pytest.mark.parametrize("mode", ["bad_ref", "wrong_answer", "unsafe", "wrong_digest", "timeout"])
def test_invalid_output_and_ambiguous_delivery(paper, mode):  # noqa: F811
    policy = policy_for_test()
    scope = dbwork(lambda s: seed(s, paper, policy))
    review_for(paper)
    fixed = Fixed()
    fixed.mode = mode
    gateway = EvaluationGateway("fixed", "fixture-v1", ProviderGateway(fixed))

    async def run(sessions):
        assert await dispatch_evaluation(sessions, policy, gateway)
        if mode == "wrong_digest":
            assert await dispatch_evaluation(sessions, policy, gateway)
        assert not await dispatch_evaluation(sessions, policy, gateway)
        assert len(fixed.calls) == (2 if mode == "wrong_digest" else 1)
        async with sessions() as db:
            row = await one(db, """
                SELECT state,body FROM profile_evaluation_jobs WHERE course_id=:course
            """, course=scope[1])
            assert row["state"] == ("unknown" if mode == "timeout" else "failed")
            assert row["body"] is None

    dbwork(run)



@pytest.mark.parametrize("mode", ["correct", "wrong_pair", "revoked"])
def test_verified_outcomes_and_withdrawal_between_stages(paper, mode):  # noqa: F811
    policy = policy_for_test()
    owner, course, _, consent, _ = dbwork(lambda s: seed(s, paper, policy))
    if mode == "correct":
        submit(paper, {0: [paper[-1][0]["options"][1]["id"]], 1: "1"})
    else:
        review_for(paper, both_wrong=True)
    fixed = Fixed()
    fixed.mode = mode
    gateway = EvaluationGateway("fixed", "fixture-v1", ProviderGateway(fixed))

    async def run(sessions):
        assert await dispatch_evaluation(sessions, policy, gateway)
        if mode == "revoked":
            async with sessions.begin() as db:
                await query(db, """
                    UPDATE profile_evaluation_consents SET revoked_at=clock_timestamp()
                    WHERE id=:id
                """, id=consent)
        if mode == "correct":
            assert await dispatch_evaluation(sessions, policy, gateway)
        assert not await dispatch_evaluation(sessions, policy, gateway)
        async with sessions() as db:
            work = await analysis_work(db, owner, course, designated=None)
            result = (await read_learning_profile(db, owner, work))["evaluation"]
            if mode == "correct":
                assert result["state"] == "ready"
                assert result["result"]["next_steps"] == []
                assert len(result["result"]["strengths"]) == 2
                assert len(fixed.calls) == 2
            else:
                assert result["result"] is None
                assert len(fixed.calls) == 1

    dbwork(run)

@pytest.mark.parametrize("mode", ["cap", "truncated", "no_price"])
def test_managed_evaluation_reserves_whole_stage(paper, mode):  # noqa: F811
    policy = policy_for_test()
    _, course, *_ = dbwork(lambda s: seed(s, paper, policy))
    review_for(paper)
    fixed = Fixed()
    replay = Replay(fixed, ["learning_profile_evaluation_draft"] if mode == "truncated" else [])
    wire = replay.output_wire
    from app.services.provider_gateway import ChatMessage, StructuredRequest, TextRequest

    sample = wire(StructuredRequest(TextRequest((ChatMessage("user", "fixture"),),
                                               max_output_tokens=1), {}, stage="draft"))
    cap = replay.policy.catalog.lookup(sample.route, today=datetime.now(timezone.utc).date())
    route = replace(sample.route, provider=policy.provider, model=policy.model)
    price = None if mode == "no_price" else TokenPrice("synthetic", 100, 100)
    catalog = OutputCatalog([replace(cap, route=route, price=price)])

    def bound(request):
        value = wire(request)
        return replace(value, route=route, body={**value.body, "model": route.model})

    replay.output_wire = bound
    gateway = EvaluationGateway(policy.provider, policy.model, replay.policy(),
                                replace(replay.policy, catalog=catalog))

    async def run(sessions):
        assert await dispatch_evaluation(sessions, policy, gateway)
        if mode == "cap":
            assert await dispatch_evaluation(sessions, policy, gateway)
        assert not await dispatch_evaluation(sessions, policy, gateway)
        assert len(replay.sent) == {"cap": 2, "truncated": 1, "no_price": 0}[mode]
        assert all(r.prompt.max_output_tokens == 768 for r in replay.sent)
        async with sessions() as db:
            row = await one(db, """
                SELECT j.state, s.reserved_tokens, s.reserved_bytes, d.cost_micros
                FROM profile_evaluation_jobs j JOIN profile_evaluation_dispatches d
                  ON j.id=d.job_id JOIN om_run_settlements s USING (attempt_id)
                WHERE j.course_id=:course AND d.stage='draft'
            """, course=course)
            assert tuple(row.values()) == (
                {"cap": "completed", "truncated": "failed", "no_price": "cancelled"}[mode],
                18000, 12000, 100,
            )

    dbwork(run)
