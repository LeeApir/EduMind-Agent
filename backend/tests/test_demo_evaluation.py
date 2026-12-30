from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_basic_quiz_answers import paper  # noqa: F401
from test_basic_quiz_api import browsers  # noqa: F401
from test_evaluation_worker import Fixed, policy_for_test
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_learning_evaluation import seed, state, practice
from test_quiz_followup_variant import review_for

from app.services import demo_evaluation_policy as local
from app.services.course_runtime import bind_dispatch_scope
from app.services.course_step_store import JobScope, query
from app.services.evaluation_worker import EvaluationGateway, dispatch_evaluation
from app.services.generation_output_policy import OutputProtocol, OutputRoute
from app.services.learning_evaluation import queue_historical_initial
from app.services.provider_gateway import ProviderGateway


@pytest.mark.parametrize("historical", [False, True])
def test_demo_trial_with_explicit_evaluation_consent(paper, tmp_path, monkeypatch, historical):
    policy = policy_for_test().model_copy(update={
        "provider": "deepseek", "model": "deepseek-flash",
    })
    scope = dbwork(lambda sessions: seed(sessions, paper, policy, mark_quiz=False))
    owner, course, version, consent, _ = scope
    path = tmp_path / "evaluation.json"
    marker = path.with_suffix(".enabled")
    marker.touch()
    master = tmp_path / "enabled"
    master.touch()
    path.touch(mode=0o600)
    route = OutputRoute("fixture", "1", "deepseek", "https://api.deepseek.com/responses",
                        "deepseek-flash", OutputProtocol.RESPONSES)
    profile = SimpleNamespace(routes={route.protocol: route}, responses_approval="a" * 64)
    monkeypatch.setattr(local, "require_practice_output", lambda: (profile, route.protocol))

    async def parent(sessions):
        async with sessions.begin() as db:
            job, grant = uuid4(), uuid4()
            await query(db, """
                INSERT INTO om_course_jobs(id,user_id,course_id,published_course_id,
                                           idempotency_key,goal,state,progress)
                VALUES (:job,:owner,:course,:course,:key,'fixture','succeeded','{}')
            """, job=job, owner=owner, course=course, key=str(job))
            await query(db, """
                INSERT INTO om_run_grants(id,expires_at,call_limit,byte_limit,token_limit)
                VALUES (:id,clock_timestamp()-interval '1 hour',1,100,100)
            """, id=grant)
            await bind_dispatch_scope(db, JobScope(owner, job), grant=grant)
    dbwork(parent)
    now = datetime.now(UTC)
    _, original = review_for(paper, both_wrong=True)
    activated = datetime.now(UTC) if historical else now
    path.write_text(local.EvaluationPermit(
        owner=owner, consent=consent, activated_at=activated,
        expires_at=activated + timedelta(minutes=10), output="a" * 64,
        policy_digest=policy.binding(),
    ).model_dump_json())

    if historical:
        approval = tmp_path / "historical-evaluation.json"
        approval.touch(mode=0o600)
        approval.write_text(local.HistoryPermit(
            owner=owner, consent=consent, expires_at=activated + timedelta(minutes=10),
            courses={course: version},
        ).model_dump_json())

    class LocalFixed(Fixed):
        async def generate_structured(self, request):
            from dataclasses import replace
            return replace(await super().generate_structured(request), model_id="deepseek-flash")

    adapter = LocalFixed()
    gateway = EvaluationGateway("deepseek", "deepseek-flash", ProviderGateway(adapter))

    async def run(sessions):
        token = local.demo_evaluation.set(local.DemoEvaluation(path, owner, master))
        try:
            if historical:
                assert not await dispatch_evaluation(sessions, policy, gateway)
                assert not adapter.calls and await state(sessions, scope) == []
                async with sessions.begin() as db:
                    assert await queue_historical_initial(db, owner, course, version, policy)
                    assert await queue_historical_initial(db, owner, course, version, policy) is None
            assert await dispatch_evaluation(sessions, policy, gateway)
            assert await dispatch_evaluation(sessions, policy, gateway)
            assert len(adapter.calls) == 2
            assert all(item["primary_ability"] is None for item in adapter.calls[0]["items"])
            assert (await state(sessions, scope))[0][1] == "completed"
            assert not await dispatch_evaluation(sessions, policy, gateway)
            marker.unlink()
            assert not await dispatch_evaluation(sessions, policy, gateway)
        finally:
            local.demo_evaluation.reset(token)

    dbwork(run)
