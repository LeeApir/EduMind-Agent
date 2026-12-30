"""Real PostgreSQL job, authorization and settlement behavior with a fixed gateway."""

import asyncio
import json
from uuid import UUID, uuid4

import httpx
import pytest
from test_accounts import guest
from test_basic_quiz_answers import paper  # noqa: F401, F811
from test_basic_quiz_api import browsers  # noqa: F401
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_practice_output import Replay
from test_quiz_followup_common import req, submitted

from app.core.auth import AuthFailure
from app.core.provider_factory import build_default_provider_gateway
from app.services import quiz_followup_worker
from app.services.course_runtime import activate_dispatch, bind_dispatch_scope
from app.services.course_step_settlement import TerminalReceipt, settle_dispatch
from app.services.course_step_store import JobScope, one, query
from app.services.deepseek_responses import _check_status
from app.services.free_course_snapshots import SnapshotError
from app.services.practice_output import configured_practice
from app.services.provider_gateway import (
    ChatMessage,
    ProviderError,
    ProviderErrorCode,
    ProviderGateway,
    RejectionEvidence,
    StructuredRequest,
    StructuredResult,
    TextRequest,
    TokenUsage,
)
from app.services.quiz_followup_common import resolve_source
from app.services.quiz_followup_jobs import (
    POLICY_ENV,
    Generate,
    get_job,
    job_status,
    request_generation,
    stage_grant_id,
)
from app.services.quiz_followup_worker import Publication, _reserve, dispatch_next, recover

LIMITS = {"calls": 3, "input_bytes": 500_000, "tokens": 500_000}
POLICY = {
    "explanation": {"explain": LIMITS, "review": LIMITS},
    "variant": {"variant": LIMITS, "review": LIMITS},
}


class FixedHandler:
    def request(self, source, step, checkpoint):
        if step == "review":
            assert checkpoint == {"text": "checked candidate"}
        else:
            assert checkpoint is None
        return StructuredRequest(TextRequest((ChatMessage("user", "test"),)), {}, stage=step)

    def candidate(self, source, value):
        return dict(value)

    def publication(self, source, checkpoint, value):
        assert checkpoint["text"] == "checked candidate" and value["text"] == "checked candidate"
        return Publication({"text": checkpoint["text"]})


class FakeAdapter:
    def __init__(self):
        self.calls = []
        self.error = None
        self.paused = False
        self.sent = asyncio.Event()
        self.release = asyncio.Event()

    async def generate_structured(self, request):
        self.calls.append(request.stage)
        if self.paused:
            self.sent.set()
            await self.release.wait()
        if self.error:
            raise self.error
        return StructuredResult({"text": "checked candidate"}, "fixed", TokenUsage(10, 4))


@pytest.fixture
def original(paper, monkeypatch):  # noqa: F811
    browser, other, sid, question, binding = submitted(paper)
    monkeypatch.setenv(POLICY_ENV, json.dumps(POLICY))
    course = UUID(binding.course_id)
    qid = question["question_id"]
    path = f"/api/courses/{course}/basic-quiz/submissions/{sid}/items/{qid}"

    async def init(sessions):
        async with sessions.begin() as db:
            await activate_dispatch(db, drained=True)

    dbwork(init)
    return browser, other, course, sid, qid, binding, path


async def ask(sessions, original, *, generation=0, key=None, actor=None, kind="explanation"):
    browser, _, course, sid, qid, binding, path = original
    async with sessions.begin() as db:
        return await request_generation(
            db,
            req(actor or browser, path + "/" + kind, "POST", key or uuid4().hex),
            course_id=course,
            submission_id=sid,
            question_id=qid,
            kind=kind,
            payload=Generate(**binding.model_dump(), generation=generation),
        )


async def get(sessions, original, *, kind="explanation", project=False):
    browser, _, course, sid, qid, _, path = original
    async with sessions() as db:
        source = await resolve_source(
            db, req(browser, path), submission_id=sid, question_id=qid, course_id=course
        )
        return await (job_status if project else get_job)(db, source, kind)


async def tick(sessions, adapter):
    return await dispatch_next(
        sessions,
        handlers={"explanation": FixedHandler()},
        gateway_factory=lambda: ProviderGateway(adapter),
    )


def test_parallel_consumer_and_same_key_resume_review_after_restart(original, monkeypatch):
    async def run(sessions):
        adapter = FakeAdapter()
        assert await get(sessions, original, project=True) == {"state": "idle", "generation": 0}
        assert not await tick(sessions, adapter)
        same = uuid4().hex
        first, second = await asyncio.gather(
            ask(sessions, original, key=same),
            ask(sessions, original, key=same),
        )
        assert first == second and first.status == 202
        assert first.response == {"state": "running", "generation": 1}
        with pytest.raises(SnapshotError, match="STALE_GENERATION"):
            await ask(sessions, original)
        adapter.paused = True
        working = asyncio.create_task(tick(sessions, adapter))
        try:
            await asyncio.wait_for(adapter.sent.wait(), 5)
            assert not await tick(sessions, adapter)
        finally:
            adapter.release.set()
            assert await working
        assert adapter.calls == ["explain"]
        job = await get(sessions, original)
        assert job["step"] == "review" and job["public_content"] is None
        adapter.error = ProviderError(
            ProviderErrorCode.RATE_LIMITED, rejection=RejectionEvidence.RATE_LIMIT
        )
        assert await tick(sessions, adapter)
        assert await get(sessions, original, project=True) == {
            "state": "failed",
            "generation": 1,
            "reason": "review",
            "retryable": True,
        }
        with monkeypatch.context() as patch:
            patch.setattr("app.services.quiz_followup_common.course_version", lambda *_: "new")
            assert not (await get(sessions, original, project=True))["retryable"]
            with pytest.raises(SnapshotError, match="STALE_VERSION"):
                await ask(sessions, original, generation=1)
        assert not await tick(sessions, adapter)
        resumed = await ask(sessions, original, generation=1)
        assert resumed.response == {"state": "running", "generation": 2}
        assert await ask(sessions, original, key=same) == first
        with pytest.raises(SnapshotError, match="KEY_REUSED"):
            await ask(sessions, original, key=same, generation=1)
        restarted = FakeAdapter()
        assert await tick(sessions, restarted)
        assert restarted.calls == ["review"]
        assert not await tick(sessions, restarted)
        after = await get(sessions, original)
        assert after["state"] == "ready" and after["candidate"] is None
        assert after["public_content"] == {"text": "checked candidate"}
        async with sessions() as db:
            ledger = await one(
                db,
                """
                SELECT count(*) AS attempts,count(DISTINCT r.grant_id) AS grants,
                       sum(r.calls) AS paid
                FROM followup_dispatches d JOIN om_run_settlements r USING(attempt_id)
                WHERE d.job_id=:id
                """,
                id=job["id"],
            )
            assert tuple(ledger.values()) == (3, 2, 2)

    dbwork(run)


@pytest.mark.parametrize(
    "mode", ["policy_missing", "disabled", "limit", "revoked", "foreign", "read_only"]
)
def test_denied_cases_have_no_dispatch(original, monkeypatch, mode):
    async def run(sessions):
        adapter = FakeAdapter()
        if mode == "policy_missing":
            monkeypatch.delenv(POLICY_ENV)
        if mode == "disabled":
            monkeypatch.setenv("EDUMIND_OM_GENERATION_DEV", "0")
        if mode == "foreign":
            with pytest.raises(SnapshotError, match="NOT_FOUND"):
                await ask(sessions, original, actor=original[1])
        elif mode in ("policy_missing", "disabled"):
            with pytest.raises(SnapshotError, match="GENERATION_DISABLED"):
                await ask(sessions, original)
        elif mode in ("limit", "revoked"):
            if mode == "limit":
                policy = {
                    **POLICY,
                    "explanation": {
                        "explain": {**LIMITS, "input_bytes": 1},
                        "review": LIMITS,
                    },
                }
                monkeypatch.setenv(POLICY_ENV, json.dumps(policy))
            assert (await ask(sessions, original)).status == 202
            if mode == "revoked":
                job = await get(sessions, original)
                async with sessions.begin() as db:
                    await query(
                        db,
                        """
                        INSERT INTO om_run_grants(id,expires_at,authorization_kind,revoked)
                        VALUES (:id,'infinity','product',true)
                        """,
                        id=stage_grant_id(job["id"], "explanation", "explain"),
                    )
        assert not await tick(sessions, adapter)
        assert adapter.calls == []
        if mode in ("limit", "revoked"):
            assert not (await get(sessions, original, project=True))["retryable"]
        else:
            assert await get(sessions, original) is None

    dbwork(run)


@pytest.mark.parametrize("late", [False, True])
def test_unknown_keeps_intent_until_reconciled(original, late):
    async def run(sessions):
        adapter = FakeAdapter()
        adapter.paused = late
        if not late:
            adapter.error = ProviderError(ProviderErrorCode.TIMEOUT)
        await ask(sessions, original)
        active = asyncio.create_task(tick(sessions, adapter))
        try:
            if late:
                await asyncio.wait_for(adapter.sent.wait(), 5)
                job = await get(sessions, original)
                async with sessions.begin() as db:
                    await query(
                        db,
                        """
                        UPDATE followup_dispatches
                        SET lease_until=clock_timestamp()-interval '1 second'
                        WHERE job_id=:id
                        """,
                        id=job["id"],
                    )
                await recover(sessions)
            else:
                assert await active
            assert await get(sessions, original, project=True) == {
                "state": "unknown",
                "generation": 1,
            }
            assert not await tick(sessions, adapter)
            with pytest.raises(SnapshotError, match="UNKNOWN_DISPATCH"):
                await ask(sessions, original, generation=1)
            if late:
                adapter.release.set()
                assert await active
            else:
                job = await get(sessions, original)
                async with sessions.begin() as db:
                    d = await one(
                        db,
                        "SELECT attempt_id FROM followup_dispatches WHERE job_id=:id",
                        id=job["id"],
                    )
                    await settle_dispatch(
                        db,
                        d["attempt_id"],
                        TerminalReceipt(
                            "provider_not_accepted",
                            0,
                            0,
                            0,
                        ),
                    )
            assert not await tick(sessions, adapter)
            assert adapter.calls == ["explain"]
            state = await get(sessions, original)
            assert state["state"] == "failed" and state["candidate"] is None
            assert (await ask(sessions, original, generation=1)).response["generation"] == 2
            # Keep other worker tests from consuming this requested retry.
            async with sessions.begin() as db:
                await query(db, "DELETE FROM followup_jobs WHERE id=:id", id=state["id"])
        finally:
            if not active.done():
                active.cancel()
                await asyncio.gather(active, return_exceptions=True)

    dbwork(run)


def test_followup_settlement_rolls_back_when_saving_terminal_result_is_interrupted(
    original, monkeypatch
):
    async def crash(db, claim, result):
        raise RuntimeError("interrupted before follow-up publication")

    async def run(sessions):
        await ask(sessions, original)
        adapter = FakeAdapter()
        assert await tick(sessions, adapter)
        with monkeypatch.context() as patch:
            patch.setattr(quiz_followup_worker, "_publish", crash)
            with pytest.raises(RuntimeError, match="interrupted before follow-up publication"):
                await tick(sessions, adapter)
        job = await get(sessions, original)
        async with sessions.begin() as db:
            row = await one(
                db,
                """
                SELECT d.attempt_id,r.dispatch_state,r.settled_at,r.reserved_bytes,
                       g.used_calls,g.reserved_calls
                FROM followup_dispatches d JOIN om_run_settlements r USING(attempt_id)
                JOIN om_run_grants g ON g.id=r.grant_id
                WHERE d.job_id=:job AND d.step='review'
                """,
                job=job["id"],
            )
            assert (row["dispatch_state"], row["settled_at"]) == ("dispatching", None)
            assert (row["used_calls"], row["reserved_calls"]) == (0, 1)
            await query(
                db,
                """
                UPDATE followup_dispatches SET lease_until=clock_timestamp()-interval '1 second'
                WHERE attempt_id=:attempt
                """,
                attempt=row["attempt_id"],
            )
        await recover(sessions)
        assert not await tick(sessions, adapter)
        with pytest.raises(SnapshotError, match="UNKNOWN_DISPATCH"):
            await ask(sessions, original, generation=1)
        async with sessions.begin() as db:
            receipt = TerminalReceipt("provider_terminal", 1, row["reserved_bytes"], 14)
            assert await settle_dispatch(db, row["attempt_id"], receipt)
            assert not await settle_dispatch(db, row["attempt_id"], receipt)
        assert not await tick(sessions, adapter)
        recovered = await get(sessions, original)
        assert recovered["state"] == "failed" and recovered["public_content"] is None
        assert recovered["candidate"] == job["candidate"]
        assert adapter.calls == ["explain", "review"]

    dbwork(run)


def test_revoke_during_review_only_settles_and_leaves_candidate_private(original):
    async def run(sessions):
        adapter = FakeAdapter()
        await ask(sessions, original)
        assert await tick(sessions, adapter)
        adapter.paused = True
        task = asyncio.create_task(tick(sessions, adapter))
        try:
            await asyncio.wait_for(adapter.sent.wait(), 5)
            job = await get(sessions, original)
            grant = stage_grant_id(job["id"], "explanation", "review")
            async with sessions.begin() as db:
                await query(db, "UPDATE om_run_grants SET revoked=true WHERE id=:id", id=grant)
            adapter.release.set()
            assert await task
            latest = await get(sessions, original)
            assert latest["state"] == "failed" and latest["public_content"] is None
            assert latest["candidate"] == {"text": "checked candidate"}
            async with sessions() as db:
                charges = await one(
                    db, "SELECT used_calls,reserved_calls FROM om_run_grants WHERE id=:id", id=grant
                )
                assert tuple(charges.values()) == (1, 0)
            with pytest.raises(SnapshotError, match="GENERATION_DISABLED"):
                await ask(sessions, original, generation=1)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    dbwork(run)


class VariantHandler(FixedHandler):
    def publication(self, source, checkpoint, value):
        item = source.feedback
        question = {**item["question"], "question_id": "fixed-variant"}
        return Publication(question, {"reference": item["reference"]})


def test_variant_has_its_own_stages_and_blocks_guest_and_restricted_course(original):
    async def run(sessions):
        browser, other, course, _, _, _, _ = original
        assert other.post("/api/auth/logout").status_code == 204
        guest(other)
        with pytest.raises(AuthFailure) as denied:
            await ask(sessions, original, actor=other, kind="variant")
        assert denied.value.code == "LOGIN_REQUIRED"
        assert (await ask(sessions, original, kind="variant")).status == 202
        fake = FakeAdapter()
        for _ in range(2):
            assert await dispatch_next(
                sessions,
                handlers={"variant": VariantHandler()},
                gateway_factory=lambda: ProviderGateway(fake),
            )
        assert fake.calls == ["variant", "review"]
        row = await get(sessions, original, kind="variant")
        assert row["public_content"]["question_id"] == "fixed-variant"
        assert "reference" not in row["public_content"]
        assert await get(sessions, original) is None
        async with sessions.begin() as db:
            source = await resolve_source(
                db, req(browser, "/"), submission_id=original[3], question_id=original[4]
            )
            job, grant = uuid4(), uuid4()
            await query(
                db,
                """
                INSERT INTO om_course_jobs(id,user_id,course_id,published_course_id,
                                           idempotency_key,goal,state,progress)
                VALUES (:job,:owner,:course,:course,:key,'fixture','succeeded','{}')
                """,
                job=job,
                owner=source.owner_id,
                course=course,
                key=str(job),
            )
            await query(
                db,
                """
                INSERT INTO om_run_grants(id,expires_at,call_limit,byte_limit,token_limit)
                VALUES (:id,'infinity',1,50000,50000)
                """,
                id=grant,
            )
            await bind_dispatch_scope(db, JobScope(source.owner_id, job), grant=grant)
        with pytest.raises(SnapshotError, match="GENERATION_DISABLED"):
            await ask(sessions, original)
        assert not await tick(sessions, fake)
        assert fake.calls == ["variant", "review"]

    dbwork(run)


def test_crash_after_reservation_before_intent_proves_unsent(original):
    async def run(sessions):
        await ask(sessions, original)
        job = await get(sessions, original)
        async with sessions.begin() as db:
            row = await one(
                db,
                """
                SELECT j.*,s.course_id,s.course_version,s.paper_id FROM followup_jobs j
                JOIN followup_sources s USING(owner_id,submission_id,question_id,version)
                WHERE j.id=:id FOR UPDATE OF j
                """,
                id=job["id"],
            )
            claim = await _reserve(db, row, FixedHandler())
        async with sessions.begin() as db:
            await query(
                db,
                """
                UPDATE followup_dispatches SET lease_until=clock_timestamp()-interval '1 second'
                WHERE attempt_id=:attempt
                """,
                attempt=claim.reservation.attempt,
            )
        adapter = FakeAdapter()
        assert not await tick(sessions, adapter)
        assert adapter.calls == []
        async with sessions() as db:
            ledger = await one(
                db,
                """
                SELECT dispatch_state,calls,released_at FROM om_run_settlements WHERE attempt_id=:id
                """,
                id=claim.reservation.attempt,
            )
            assert ledger["dispatch_state"] == "unsent" and ledger["calls"] == 0
            assert ledger["released_at"] is not None
        failed = await get(sessions, original, project=True)
        assert failed["state"] == "failed" and failed["retryable"]
        assert (await ask(sessions, original, generation=1)).response["generation"] == 2
        assert await tick(sessions, adapter)
        assert await tick(sessions, adapter)
        assert adapter.calls == ["explain", "review"]

    dbwork(run)

@pytest.mark.parametrize("kind", ["explanation", "variant"])
def test_managed_truncation_keeps_each_step_budget(original, kind):
    class Handler(VariantHandler if kind == "variant" else FixedHandler):
        def request(self, source, step, checkpoint):
            if step == "variant" and checkpoint:
                assert checkpoint["reason"] == "OUTPUT_TOKEN_LIMIT"
                return StructuredRequest(
                    TextRequest((ChatMessage("user", json.dumps(checkpoint)),)), {}, stage=step
                )
            return super().request(source, step, checkpoint)

    async def run(sessions):
        stage = "variant" if kind == "variant" else "explain"
        replay = Replay(FakeAdapter(), [stage, "review"], window=11000)

        async def tick():
            return await dispatch_next(
                sessions, handlers={kind: Handler()}, gateway_factory=replay.policy,
            )

        assert (await ask(sessions, original, kind=kind)).status == 202
        assert await tick()
        generation = 1
        if kind == "explanation":
            assert not await tick()
            assert (await ask(sessions, original, generation=1, kind=kind)).status == 202
            generation += 1
        projected = await get(sessions, original, kind=kind, project=True)
        assert projected.get("auto_recovering", False) is (kind == "variant")
        assert await tick()
        assert await tick()
        assert not await tick()
        row = await get(sessions, original, kind=kind)
        assert row["candidate"] and row["state"] == "failed" and row["retryable"]
        assert (await ask(sessions, original, generation=generation, kind=kind)).status == 202
        assert await tick()
        assert not await tick()
        assert (await get(sessions, original, kind=kind))["state"] == "ready"
        assert [r.stage for r in replay.sent] == [stage, stage, "review", "review"]
        assert all(r.prompt.max_output_tokens == 11000 for r in replay.sent)
        async with sessions() as db:
            for step in (stage, "review"):
                used = await one(db, """
                    SELECT used_calls, used_tokens FROM om_run_grants WHERE id=:grant
                """, grant=stage_grant_id(row["id"], kind, step))
                assert tuple(used.values()) == (2, 11044)

    dbwork(run)


@pytest.mark.parametrize(("kind", "status"), [("explanation", 401), ("variant", 429)])
def test_managed_followup_refusal_stops_without_another_dispatch(original, kind, status):
    class RejectedAdapter(FakeAdapter):
        async def generate_structured(self, request):
            self.calls.append(request.stage)
            _check_status(httpx.Response(status))

    async def run(sessions):
        stage = "variant" if kind == "variant" else "explain"
        adapter = RejectedAdapter()
        replay = Replay(adapter, [], window=11000)
        handler = VariantHandler() if kind == "variant" else FixedHandler()

        async def tick():
            return await dispatch_next(
                sessions, handlers={kind: handler}, gateway_factory=replay.policy,
            )

        assert (await ask(sessions, original, kind=kind)).status == 202
        assert await tick()
        assert not await tick()
        assert adapter.calls == [stage]
        row = await get(sessions, original, kind=kind)
        assert row["state"] == "failed" and not row["retryable"]
        async with sessions() as db:
            settled = await one(db, """
                SELECT g.used_calls,g.reserved_calls,g.reserved_tokens,
                       s.dispatch_state,s.released_at,d.reason_code
                FROM om_run_settlements s JOIN om_run_grants g ON s.grant_id=g.id
                JOIN followup_dispatches d USING (attempt_id)
                WHERE s.grant_id=:grant
            """, grant=stage_grant_id(row["id"], kind, stage))
            assert settled["used_calls"] == 1 and settled["reserved_calls"] == 0
            assert settled["reserved_tokens"] == 11300
            reason = "RATE_LIMITED" if status == 429 else "AUTHENTICATION_FAILED"
            assert settled["reason_code"] == reason
            assert settled["dispatch_state"] == "returned" and settled["released_at"] is not None

    dbwork(run)


@pytest.mark.parametrize("kind", ["explanation", "variant"])
def test_managed_followup_requires_capability_and_can_resume_beta(
    original, kind, monkeypatch, caplog,
):
    from test_managed_practice_routes import http_fixture, set_capabilities

    from app.services.quiz_followup_explanation import ExplanationHandler
    from app.services.quiz_followup_variant_generation import (
        VariantHandler as ProductVariantHandler,
    )

    calls = http_fixture(monkeypatch)
    set_capabilities(monkeypatch, ())
    caplog.set_level("INFO", logger="app.services.quiz_followup_worker")

    def forbidden(**_):
        pytest.fail("An unverified follow-up route must not build a gateway")

    async def run(sessions):
        assert (await ask(sessions, original, kind=kind)).status == 202
        handler = ProductVariantHandler() if kind == "variant" else ExplanationHandler()
        assert not await dispatch_next(
            sessions, handlers={kind: handler}, gateway_factory=configured_practice(forbidden),
        )
        job = await get(sessions, original, kind=kind)
        assert job["state"] == "failed"
        async with sessions() as db:
            assert not await one(db, """
                SELECT attempt_id FROM followup_dispatches WHERE job_id=:id
            """, id=job["id"])
        assert not calls
        set_capabilities(monkeypatch, ("beta_tools",))
        assert (await ask(sessions, original, kind=kind, generation=1)).status == 202
        for _ in range(2):
            assert await dispatch_next(
                sessions, handlers={kind: handler}, gateway_factory=configured_practice(
                    build_default_provider_gateway,
                ),
            )
        assert (await get(sessions, original, kind=kind))["state"] == "ready"

    dbwork(run)
    assert [path for path, _, _ in calls] == ["/beta/chat/completions"] * 2
    assert "Follow-up reservation rejected (CAPABILITY_UNAVAILABLE)" in caplog.text
