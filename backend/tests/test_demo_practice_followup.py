from uuid import uuid4

import pytest
from test_basic_quiz_answers import paper  # noqa: F401
from test_basic_quiz_api import browsers  # noqa: F401
from test_demo_practice_policy import fixed_permit
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_quiz_followup_worker import FakeAdapter, ask, get, original, req, tick  # noqa: F401

from app.services.course_step_store import one
from app.services.demo_practice_policy import demo_practice, demo_stage_ids
from app.services.free_course_snapshots import SnapshotError
from app.services.quiz_followup_common import resolve_source
from app.services.quiz_followup_jobs import authorization


def test_explicit_followup_enrollment_keeps_old_jobs_out(original, monkeypatch, tmp_path):
    async def run(sessions):
        browser, _, _, sid, question, _, _ = original
        async with sessions.begin() as db:
            source = await resolve_source(db, req(browser, "/"), submission_id=sid, question_id=question)
        assert (await ask(sessions, original, kind="variant")).status == 202
        demo, permit = fixed_permit(monkeypatch, tmp_path, source.owner_id)
        token = demo_practice.set(demo)
        adapter = FakeAdapter()
        try:
            key = str(uuid4())
            assert (await ask(sessions, original, key=key)).status == 202
            assert (await ask(sessions, original, key=key)).status == 202
            assert await tick(sessions, adapter)
            assert await tick(sessions, adapter)
            assert not await tick(sessions, adapter)
            assert adapter.calls == ["explain", "review"]
            job = await get(sessions, original)
            assert job["public_content"] == {"text": "checked candidate"}
            assert (await get(sessions, original, kind="variant"))["state"] == "running"
            first, review = demo_stage_ids(job["id"], permit)
            async with sessions() as db:
                for ident in (first, review):
                    counters = await one(db, """
                        SELECT used_calls,authorization_kind FROM om_run_grants WHERE id=:id
                    """, id=ident)
                    assert tuple(counters.values()) == (1, "trial")
            demo.path.with_suffix(".enabled").unlink()
            assert (await get(sessions, original, project=True))["state"] == "ready"
            async with sessions() as db:
                with pytest.raises(SnapshotError, match="GENERATION_DISABLED"):
                    await authorization(db, source, "variant", "variant")
        finally:
            demo_practice.reset(token)

    dbwork(run)
