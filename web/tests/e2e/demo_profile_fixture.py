"""Explicit historical-label and evaluation companion browser replay."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from playwright.sync_api import expect

from demo_practice_fixture import BASE, configure, directory, write_private
from quiz_followup_smoke import background_dbwork


def fixed_evaluation(inputs):
    assert all(set(item) == {"number", "correct", "primary_ability"} for item in inputs["items"])
    if "draft" in inputs:
        return "evaluation-review", {"passed": True, "digest": inputs["digest"]}
    wrong = next(item for item in inputs["items"] if not item["correct"])
    return "evaluation-draft", {
        "summary": [{"kind": "single_error", "numbers": [wrong["number"]]}],
        "strengths": [], "next_steps": [{"kind": "single_error", "numbers": [wrong["number"]]}],
    }


def configure_history(case):
    from app.services.course_step_store import query
    from app.services.demo_evaluation_policy import EvaluationPermit, HistoryPermit, PriceEvidence
    from app.services.profile_ability_backfill import Labels, apply_history, prepare_history
    from test_evaluation_worker import policy_for_test

    page, _, stack, _, review, _ = case
    owner = UUID(page.request.get(BASE + "/api/auth/me").json()["id"])
    version = review["course_version"]
    path = directory()
    profile = configure()
    consent = uuid4()
    policy = policy_for_test().model_copy(update={
        "provider": "deepseek", "model": "deepseek-flash",
    })
    now = datetime.now(UTC)
    expiry = now + timedelta(hours=1)

    async def prepare(sessions):
        async with sessions.begin() as db:
            await query(db, """
                INSERT INTO profile_evaluation_consents(id,owner_id,policy_digest,expires_at)
                VALUES (:id,:owner,:digest,:expiry)
            """, id=consent, owner=owner, digest=policy.binding(), expiry=expiry)
            batch = await prepare_history(db, owner, stack, version)
            assert len(batch.attempts) == 2
            label = Labels.model_validate({"batch_digest": batch.digest(), "items": [{"number": 1, "primary_ability": "process_tracking"}]})
            assert await apply_history(db, batch, label, label) == 1

    background_dbwork(prepare)
    write_private(path / "evaluation-policy.json", policy.model_dump(mode="json"))
    permit = EvaluationPermit(
        owner=owner, consent=consent, activated_at=now, expires_at=expiry,
        output=profile.responses_approval, policy_digest=policy.binding(),
        pricing=PriceEvidence(version="fixture-price", source="synthetic", verified_on=now.date(),
                              expires_on=now.date(), input_micros_per_million=100,
                              output_micros_per_million=100),
    )
    write_private(path / "evaluation.json", permit.model_dump(mode="json"))
    write_private(path / "historical-evaluation.json", HistoryPermit(
        owner=owner, consent=consent, expires_at=expiry, courses={stack: version},
    ).model_dump(mode="json"))
    (path / "evaluation.enabled").touch(mode=0o600)


def exercise_profile(case):
    from app.services.demo_evaluation_policy import DemoEvaluation, demo_evaluation
    from app.services.learning_evaluation import queue_historical_initial
    from app.services.learning_evaluation_policy import EvaluationPolicy
    from app.services.course_step_store import one

    page, other, stack, banker, review, _ = case
    path = directory()
    owner = UUID(page.request.get(BASE + "/api/auth/me").json()["id"])
    version = review["course_version"]
    api = f"{BASE}/api/courses/{stack}/learning-profile"
    page.goto(BASE + "/learning-analysis/profile")
    panel = page.get_by_role("region", name="学习画像")
    page.get_by_role("combobox", name="课程").select_option(str(stack))
    initial = page.request.get(api).json()
    assert initial["behaviors"]["independent"]["count"] == 2
    assert sum(d["evidence_count"] for d in initial["dimensions"]) == 1
    assert initial["evaluation"]["state"] == "not_generated"
    assert not (path / "dispatch.log").exists()
    assert other.request.get(api).status == 404

    async def enqueue(sessions):
        policy = EvaluationPolicy.model_validate_json((path / "evaluation-policy.json").read_bytes())
        token = demo_evaluation.set(DemoEvaluation(path / "evaluation.json", owner, path / "enabled"))
        try:
            async with sessions.begin() as db:
                assert await queue_historical_initial(db, owner, stack, version, policy)
                assert await queue_historical_initial(db, owner, stack, version, policy) is None
        finally:
            demo_evaluation.reset(token)

    background_dbwork(enqueue)
    evaluation = panel.get_by_role("region", name="AI 学习评价")
    # The regular page is read-only; reload to observe the background result.
    import time
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        result = page.request.get(api).json()
        if result["evaluation"]["state"] == "ready":
            break
        time.sleep(.2)
    else:
        raise AssertionError(result["evaluation"])
    page.reload()
    expect(evaluation.get_by_text("本次评价", exact=False)).to_be_visible()
    expect(panel.locator("svg circle")).to_have_count(1)
    evaluation.get_by_role("button").first.press("Enter")
    expect(page.get_by_role("dialog").get_by_role("heading", name="原题反馈")).to_be_visible()
    page.keyboard.press("Escape")
    page.get_by_role("combobox", name="课程").select_option(str(banker))
    page.get_by_role("combobox", name="课程").select_option(str(stack))
    expect(evaluation.get_by_text("本次评价", exact=False)).to_be_visible()
    assert len((path / "dispatch.log").read_text().splitlines()) == 2

    async def verify(sessions):
        async with sessions() as db:
            row = await one(db, """
                SELECT count(*) AS stages,sum(s.calls) AS calls
                FROM profile_evaluation_dispatches d JOIN om_run_settlements s USING(attempt_id)
            """)
            assert tuple(row.values()) == (2, 2)

    background_dbwork(verify)
    (path / "evaluation.enabled").unlink()
    page.reload()
    expect(evaluation.get_by_text("本次评价", exact=False)).to_be_visible()
    assert len((path / "dispatch.log").read_text().splitlines()) == 2
    print("Demo profile: old trial source, historical label, private facts, two reviewed HTTP stages, original link and stopped read.", flush=True)
