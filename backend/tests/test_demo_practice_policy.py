from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_basic_quiz_api import browsers  # noqa: F401
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_basic_quiz_answers import paper  # noqa: F401
from test_quiz_followup_worker import original, req  # noqa: F401

from app.services import demo_practice_policy as policy
from app.services.course_runtime import bind_dispatch_scope
from app.services.course_step_settlement import GrantUnavailable
from app.services.course_step_store import JobScope, query
from app.services.free_course_snapshots import SnapshotError
from app.services.generation_output_policy import OutputProtocol, OutputRoute
from app.services.quiz_followup_common import resolve_source
from app.services.quiz_followup_jobs import stage_grant


def fixed_permit(monkeypatch, tmp_path, owner):
    route = OutputRoute(
        "fixture", "isolated", "deepseek", "https://api.deepseek.com/responses",
        "deepseek-flash", OutputProtocol.RESPONSES,
    )
    profile = SimpleNamespace(routes={route.protocol: route}, responses_approval="a" * 64)
    monkeypatch.setattr(policy, "require_practice_output", lambda: (profile, route.protocol))
    path = tmp_path / "practice.json"
    monkeypatch.setattr(policy, "DEADLINE", datetime.now(UTC) + timedelta(days=1))
    permit = policy.PracticePermit(owner=owner, expires_at=policy.DEADLINE, output="a" * 64)
    path.touch(mode=0o600)
    path.write_text(permit.model_dump_json())
    path.with_suffix(".enabled").touch()
    master = tmp_path / "enabled"
    master.touch()
    return policy.DemoPractice(path, owner, master), permit


def test_trial_course_gets_separate_finite_stages(original, monkeypatch, tmp_path):
    async def run(sessions):
        browser, _, course, sid, question, _, _ = original
        async with sessions.begin() as db:
            source = await resolve_source(db, req(browser, "/"), submission_id=sid, question_id=question)
            owner = source.owner_id
            demo, permit = fixed_permit(monkeypatch, tmp_path, owner)
            job, parent = uuid4(), uuid4()
            await query(db, """
                INSERT INTO om_course_jobs(id,user_id,course_id,published_course_id,
                                           idempotency_key,goal,state,progress)
                VALUES (:job,:owner,:course,:course,:key,'fixture','succeeded','{}')
            """, job=job, owner=owner, course=course, key=str(job))
            await query(db, """
                INSERT INTO om_run_grants(id,expires_at,call_limit,byte_limit,token_limit)
                VALUES (:id,clock_timestamp()-interval '1 hour',1,100,100)
            """, id=parent)
            await bind_dispatch_scope(db, JobScope(owner, job), grant=parent)
            assert (await demo.authorize(db, owner, course))[0] == permit
            with pytest.raises(SnapshotError, match="GENERATION_DISABLED"):
                await demo.authorize(db, uuid4(), course)
            ids = uuid4(), uuid4()
            with pytest.raises(SnapshotError, match="GENERATION_DISABLED"):
                await policy.check_demo_stages(db, ids, permit)
            await policy.enroll_demo_stages(db, ids, permit)
            await policy.check_demo_stages(db, ids, permit)
            stage = await stage_grant(db, ids[0])
            policy.check_demo_budget(stage, calls=1, size=policy.INPUT_LIMIT, tokens=policy.TOKEN_LIMIT)
            with pytest.raises(GrantUnavailable) as limited:
                policy.check_demo_budget(stage, calls=1, size=policy.INPUT_LIMIT + 1, tokens=1)
            assert limited.value.code == "FOLLOWUP_LIMIT"
            await query(db, "UPDATE om_run_grants SET used_calls=3 WHERE id=:id", id=ids[0])
            with pytest.raises(GrantUnavailable) as limited:
                policy.check_demo_budget(await stage_grant(db, ids[0]), calls=1, size=1, tokens=1)
            assert limited.value.code == "FOLLOWUP_LIMIT"
            assert (await stage_grant(db, ids[1]))["used_calls"] == 0
            assert (await stage_grant(db, parent))["used_calls"] == 0
            await query(db, "UPDATE om_run_grants SET revoked=true WHERE id=:id", id=parent)
            with pytest.raises(SnapshotError, match="GENERATION_DISABLED"):
                await demo.authorize(db, owner, course)
            demo.path.write_text(permit.model_copy(
                update={"expires_at": policy.DEADLINE - timedelta(days=30)},
            ).model_dump_json())
            with pytest.raises(SnapshotError, match="GENERATION_DISABLED"):
                demo.binding()

    dbwork(run)
