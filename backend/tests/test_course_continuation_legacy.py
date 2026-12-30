"""Unbound pre-managed v2 jobs cannot prove the historic provider route."""

import json
import os
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_course_continuation_capacity import dispose
from test_course_generation_jobs import account, setup, submit  # noqa: F401
from test_course_output import configure
from test_course_prefetch import GOAL, OrderedReplay, stored_content
from test_course_runtime import PROTOCOL, owner_scope, runtime  # noqa: F401
from test_course_topics import BANKER, draft
from test_free_course_api import dbwork, migrate  # noqa: F401

from app.main import app
from app.models.course_generation_job import CourseGenerationJob
from app.services import course_step_worker
from app.services.course_engine import CourseEngineError
from app.services.course_future_output import SETTING, FutureOutputApproval
from app.services.course_handouts import Handout
from app.services.course_output import require_course_output
from app.services.course_runtime import attach_new_step_job, dispatch_next
from app.services.course_step_settlement import TerminalReceipt, settle_dispatch
from app.services.course_step_store import one, query
from app.services.course_step_worker import LimitedStepWorker
from app.services.generation_output_policy import OutputProtocol
from app.services.playback_diagnostics import PlaybackDiagnostic
from app.services.provider_gateway import (
    OutputFailureReason,
    ProviderError,
    ProviderErrorCode,
    TextResult,
    TokenUsage,
)


async def attach_legacy_fixture(db, job):
    await attach_new_step_job(db, job)
    progress = dict(job.progress)
    # Reproduce the pre-ADR0084 creation shape before any attempt is dispatched.
    progress.pop("generation_output_binding")
    assert progress["automatic_retries"] is True
    assert not any(
        k.startswith("continuation_") or k == "classroom_continuation" for k in progress
    )
    job.progress = progress


@pytest.mark.parametrize(
    "prefix,total,kind,mode", [
        (3, 7, "actions", "resume"), (1, 5, "content", "resume"), (4, 8, "content", "resume"),
        (4, 8, "content", "changed"), (4, 8, "content", "revoked"),
        (3, 7, "actions", "diagram_legacy"), (1, 5, "content", "diagram_legacy"),
        (4, 8, "content", "diagram_legacy"), (1, 5, "content", "diagram_old_edges"),
        (3, 7, "actions", "diagram_script_missing"), (1, 5, "content", "diagram_edge_fields"),
        (4, 8, "content", "diagram_html_incomplete"), (4, 8, "content", "diagram_script_syntax"),
        (3, 7, "actions", "diagram_old_html"), (4, 8, "content", "diagram_old_html"),
        (1, 5, "content", "diagram_unsafe"), (1, 5, "content", "diagram_size"),
        (1, 5, "content", "diagram_blank"),
    ],
)
def test_unbound_history_needs_future_approval_and_consent(
    runtime, monkeypatch, prefix, total, kind, mode,  # noqa: F811
):
    adapter, _ = runtime
    replay = OrderedReplay(total)
    configure(monkeypatch, adapter, window=9000)
    monkeypatch.delenv("EDUMIND_OM_CLASSROOM_CONTINUATION", raising=False)
    target = kind, prefix + 1
    diagram_order = (6 if kind == "actions" else prefix + 1) if mode.startswith("diagram_") else 0
    diagram_requests = []
    old_diagnostic = {
        "diagram_legacy": ("INVALID_WIDGET", "data"),
        "diagram_old_html": ("DIAGRAM_SCRIPT_TYPE", "html") if prefix == 3 else (
            "DIAGRAM_INTERACTION", "html"
        ),
        "diagram_old_edges": ("DIAGRAM_EDGES", "data"),
    }.get(mode)
    emit_historical = old_diagnostic is not None
    record_replacement = LimitedStepWorker._record_diagram_replacement

    async def emulate_historical_worker(worker, *args):
        if emit_historical or os.environ.get("EDUMIND_OM_CLASSROOM_CONTINUATION") != "1":
            return False
        return await record_replacement(worker, *args)

    monkeypatch.setattr(LimitedStepWorker, "_record_diagram_replacement", emulate_historical_worker)
    engine_step = course_step_worker.run_engine_step

    async def with_historical_diagnostic(*args, **kwargs):
        artifact = await engine_step(*args, **kwargs)
        data = artifact.get("data") or {}
        if emit_historical and old_diagnostic and data.get("messageProfile") == "diagram-v1":
            reason, field = old_diagnostic
            if mode == "diagram_old_html":
                reason, field = "INVALID_WIDGET", "html"
            raise CourseEngineError(
                "ENGINE_REJECTED_OUTPUT", "scene-content",
                PlaybackDiagnostic(reason=reason, field=field),
            )
        return artifact

    if old_diagnostic:
        monkeypatch.setattr(course_step_worker, "run_engine_step", with_historical_diagnostic)

    monkeypatch.setattr("app.api.course_generation_jobs.attach_new_step_job", attach_legacy_fixture)

    async def reject(stage, order, payload):
        if (stage, order) == target:
            if kind == "actions" and replay.visits[target] <= 2:
                raise ProviderError(ProviderErrorCode.TIMEOUT)
            if replay.visits[target] != 1:
                return payload
            raise ProviderError(
                ProviderErrorCode.INVALID_OUTPUT,
                output_failure_reason=OutputFailureReason.OUTPUT_TOKEN_LIMIT,
                usage=TokenUsage(11, 7),
            )
        return payload

    replay.on_request = reject

    async def fixed(request):
        if request.output_plan is None:
            assert request.max_output_tokens == 4096
        else:
            assert request.max_output_tokens > 4096
        if prefix == 1 and "edumind.course-handout.v1" in request.messages[0].content:
            raw = draft(BANKER)
            raw["core"][0]["outlineIds"] = [
                "unknown-old-outline" if request.output_plan is None else "order-1",
            ]
            raw["core"][1]["outlineIds"] = [f"order-{i}" for i in range(2, total + 1)]
            return TextResult(
                json.dumps(raw, ensure_ascii=False), "legacy-fixture", TokenUsage(11, 7),
            )
        system, user = (item.content for item in request.messages)
        if diagram_order and system.startswith("# Interactive Diagram Generator"):
            replay.visits["content", diagram_order] += 1
            if request.output_plan is None:
                raise ProviderError(
                    ProviderErrorCode.INVALID_OUTPUT,
                    output_failure_reason=OutputFailureReason.OUTPUT_TOKEN_LIMIT,
                    usage=TokenUsage(11, 7),
                )
            diagram_requests.append(user)
            first = len(diagram_requests) == 1
            edge = {"from": "a", "to": "b"}
            config = {
                "nodes": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}],
                "edges": [edge],
                "revealOrder": ["a", "b"],
            }
            if first and mode == "diagram_edge_fields":
                config["edges"] = [{**edge, "style": "PRIVATE_GENERATED_VALUE"}]
            markup = (
                '<svg><text id="node-a">A</text><text id="node-b">B</text></svg>'
                '<script type="application/json" id="widget-config">'
                + json.dumps(config) + '</script>'
            )
            controls = (
                '<script>document.onclick=()=>document.title="A";'
                'window.addEventListener("message",e=>document.title=e.data.type);</script>'
            )
            html = markup + controls
            if first and mode == "diagram_script_missing":
                html = markup
            if first and mode == "diagram_html_incomplete":
                html += '<div id="'
            if first and mode == "diagram_script_syntax":
                html = markup + '<script>const PRIVATE_GENERATED_VALUE = ;</script>'
            if mode == "diagram_unsafe":
                html = markup + '<iframe src="/local"></iframe>'
            if mode == "diagram_size":
                html = markup + "".join(f'<div id="extra-{i}"></div>' for i in range(257))
            document = "<html><body>" + html
            if not (first and mode == "diagram_html_incomplete"):
                document += "</body></html>"
            if first and mode == "diagram_blank":
                document = " "
            return TextResult(document, "fixed", TokenUsage(11, 7))
        answer = await replay.generate_text(request)
        if diagram_order and system.startswith("# Scene Outline Generator"):
            payload = json.loads(answer.text)
            payload["outlines"][diagram_order - 1].update(
                type="interactive", widgetType="diagram", widgetOutline={"nodeCount": 2},
            )
            return replace(answer, text=json.dumps(payload, ensure_ascii=False))
        return answer

    monkeypatch.setattr(adapter, "generate_text", fixed)
    client = TestClient(app, base_url="https://testserver")
    headers = {**account(client), **PROTOCOL}
    value = submit(client, headers, GOAL)
    assert value.status_code == 202
    scope = owner_scope(client, value.json())
    cid = value.json()["course_id"]
    path = f"/api/om-course-jobs/{cid}"
    library = f"/api/course-library/courses/{cid}"

    async def inspect(sessions):
        async with sessions() as db:
            job = await db.get(CourseGenerationJob, scope.job)
            step = await one(db, """
                SELECT s.state,s.dependency_digest,a.id,a.input_digest,a.state AS attempt_state,
                       a.result_code,r.dispatch_state,r.released_at,r.settled_at,
                       r.reserved_bytes,r.reserved_tokens,r.receipt_digest,r.classroom_protect_until,
                       r.grant_id=b.grant_id AS same_grant
                FROM om_run_steps s JOIN om_run_attempts a ON a.step_id=s.id
                JOIN om_run_settlements r ON r.attempt_id=a.settlement_ref
                JOIN om_run_branches b ON b.job_id=s.job_id AND b.owner_id=s.owner_id
                   AND b.branch='classroom'
                WHERE s.job_id=:job AND s.kind=:kind AND s.scene_order=:scene
                ORDER BY a.attempt_no DESC LIMIT 1
            """, job=scope.job, kind=kind, scene=prefix + 1)
            return dict(job.progress), dict(step)

    async def scenario(sessions):
        nonlocal emit_historical
        for _ in range(40):
            if not await dispatch_next(sessions, "classroom"):
                break
            async with sessions() as db:
                row = await db.get(CourseGenerationJob, scope.job)
                if row.prefix_count == 1:
                    await dispatch_next(sessions, "handout")
        before = client.get(path + "/classroom", headers=PROTOCOL).json()
        assert before["job"]["status"] == "failed", before["job"]
        assert before["job"]["error_code"] == (
            "UNKNOWN_RESULT" if kind == "actions" else "OUTPUT_TRUNCATED"
        )
        assert len(before["classroom"]["scenes"]) == prefix
        handout = client.get(path + "/handout", headers=PROTOCOL).json()
        if prefix == 1:
            assert handout["error"] == "CORE_MAPPING", handout
        else:
            assert handout["status"] == "ready", handout
        progress, receipt = await inspect(sessions)
        assert "generation_output_binding" not in progress and progress["automatic_retries"] is True
        assert receipt["same_grant"]
        assert receipt["reserved_tokens"] - receipt["reserved_bytes"] == 4096
        assert receipt["classroom_protect_until"] is None
        assert receipt["dispatch_state"] == ("unknown" if kind == "actions" else "returned")
        if kind == "actions":
            async with sessions() as db:
                assert await stored_content(db, scope.job, prefix + 1) is not None

        prior_visits = replay.visits.copy()
        monkeypatch.setenv("EDUMIND_OM_CLASSROOM_CONTINUATION", "1")
        assert not await dispatch_next(sessions, "classroom")
        paused = client.get(path, headers=PROTOCOL).json()
        print("legacy", prefix, paused["continuation"], paused["resume_available"], flush=True)
        assert paused["continuation"]["next"] == {"kind": kind, "scene_order": prefix + 1}
        assert paused["continuation"]["reason"] == "service_unavailable"
        assert not paused["resume_available"]
        assert "resume_generation" not in client.get(library).json()["actions"]
        for body in ({}, {"accept_duplicate_charge": True}):
            command = {**headers, "Idempotency-Key": str(uuid4()),
                       "X-Course-Revision": str(paused["revision"])}
            assert client.post(path + "/resume", headers=command, json=body).status_code == 409
        if prefix == 1:
            updated = Handout.model_validate_json(
                client.get(path + "/handout", headers=PROTOCOL).content,
            )
            assert not updated.retry_available
            command = {**headers, "Idempotency-Key": str(uuid4()),
                       "X-Course-Revision": str(handout["revision"])}
            assert client.post(path + "/handout/retry", headers=command).status_code == 409
        assert not await dispatch_next(sessions, "classroom")
        assert not await dispatch_next(sessions, "handout")
        assert replay.visits == prior_visits
        assert await inspect(sessions) == (progress, receipt)
        reopened = client.get(path + "/classroom", headers=PROTOCOL).json()
        assert reopened["classroom"] == before["classroom"]

        async with sessions() as db:
            job = await db.get(CourseGenerationJob, scope.job)
            grant = await one(db, "SELECT grant_id FROM om_runtime_jobs WHERE job_id=:job",
                              job=scope.job)
            assert grant
            fields = dict(
                owner=scope.owner, course=job.course_id, job=scope.job,
                plan_revision=job.plan_revision, grant=grant["grant_id"],
                output=require_course_output(OutputProtocol.RESPONSES).responses_approval,
                token_ceiling=2_000_000, expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            )
            approvals = [FutureOutputApproval(branch="classroom", attempt=receipt["id"], **fields)]
            if prefix == 1:
                h = await one(db, """
                    SELECT a.id FROM om_run_attempts a JOIN om_run_steps s ON s.id=a.step_id
                    WHERE a.job_id=:job AND s.kind='handout' AND a.result_code='CORE_MAPPING'
                """, job=scope.job)
                assert h
                approvals.append(FutureOutputApproval(branch="handout", attempt=h["id"], **fields))

        def allow(entries):
            monkeypatch.setenv(SETTING, json.dumps([
                entry.model_dump(mode="json") for entry in entries
            ]))

        # Wrong historical attempt and expired future authorization both stay stopped.
        approved = approvals[0]
        allow([approved.model_copy(update={"attempt": uuid4()})])
        assert not client.get(path, headers=PROTOCOL).json()["resume_available"]
        allow([approved.model_copy(update={"expires_at": datetime.now(timezone.utc)})])
        assert not client.get(path, headers=PROTOCOL).json()["resume_available"]
        allow([approved.model_copy(update={"token_ceiling": 1})])
        budget_view = client.get(path, headers=PROTOCOL).json()
        assert not budget_view["resume_available"]
        assert budget_view["continuation"]["reason"] == "authorization_required"
        allow(approvals)
        if kind == "actions":
            assert await dispatch_next(sessions, "classroom")  # Register the historical protection.
            protected = client.get(path, headers=PROTOCOL).json()
            assert protected["continuation"]["reason"] == "protection_wait"
            assert not protected["resume_available"] and replay.visits == prior_visits
            async with sessions.begin() as db:
                saved_content = await stored_content(db, scope.job, prefix + 1)
                clock = await one(db, """
                    SELECT extract(epoch FROM r.classroom_protect_until - a.finished_at) AS seconds
                    FROM om_run_settlements r JOIN om_run_attempts a ON a.id=r.attempt_id
                    WHERE r.attempt_id=:attempt
                """, attempt=receipt["id"])
                assert clock["seconds"] == 300
                await query(db, """
                    UPDATE om_run_settlements
                    SET classroom_protect_until=clock_timestamp()-interval '1 second'
                    WHERE attempt_id=:attempt
                """, attempt=receipt["id"])
        offered = client.get(path, headers=PROTOCOL).json()
        assert offered["resume_available"], offered
        assert offered["continuation"]["confirm_cost"]
        assert "resume_generation" in client.get(library).json()["actions"]
        assert not await dispatch_next(sessions, "classroom")
        assert replay.visits == prior_visits
        command = {**headers, "Idempotency-Key": str(uuid4()),
                   "X-Course-Revision": str(offered["revision"])}
        assert client.post(path + "/resume", headers=command, json={}).status_code == 409
        body = {"accept_duplicate_charge": True}
        assert client.post(path + "/resume", headers=command, json=body).status_code == 202
        assert client.post(path + "/resume", headers=command, json=body).status_code == 200
        second = {**command, "Idempotency-Key": str(uuid4())}
        assert client.post(path + "/resume", headers=second, json=body).status_code == 409

        if mode in {"changed", "revoked"}:
            if mode == "changed":
                dispatch_intent = LimitedStepWorker._dispatch_intent

                async def change_after_reserving(worker, *args, **kwargs):
                    configure(monkeypatch, adapter, window=10000)
                    await dispatch_intent(worker, *args, **kwargs)

                monkeypatch.setattr(LimitedStepWorker, "_dispatch_intent", change_after_reserving)
            else:
                async with sessions.begin() as db:
                    await query(db, "UPDATE om_run_grants SET revoked=true WHERE id=:grant",
                                grant=approved.grant)
            assert await dispatch_next(sessions, "classroom")
            assert client.post(path + "/resume", headers=command, json=body).status_code == 409
            assert replay.visits == prior_visits
            assert client.get(path, headers=PROTOCOL).json()["status"] == "failed"
            if mode == "changed":
                async with sessions() as db:
                    rejected = await one(db, """
                        SELECT dispatch_state,dispatched_at,calls,end_evidence
                        FROM om_run_settlements WHERE grant_id=:grant
                        ORDER BY created_at DESC LIMIT 1
                    """, grant=approved.grant)
                    assert tuple(rejected.values()) == ("unsent", None, 0, "cancelled_reservation")
            return

        if prefix == 1:
            offered_h = Handout.model_validate_json(
                client.get(path + "/handout", headers=PROTOCOL).content,
            )
            assert offered_h.retry_available, offered_h
            h_command = {**headers, "Idempotency-Key": str(uuid4()),
                         "X-Course-Revision": str(offered_h.revision)}
            response = client.post(path + "/handout/retry", headers=h_command)
            assert response.status_code == 202, response.text
            assert await dispatch_next(sessions, "handout")
            assert client.get(path + "/handout", headers=PROTOCOL).json()["status"] == "ready"
            monkeypatch.setenv("EDUMIND_OM_CLASSROOM_CONTINUATION", "0")
            assert client.post(path + "/handout/retry", headers=h_command).status_code == 409
            monkeypatch.setenv("EDUMIND_OM_CLASSROOM_CONTINUATION", "1")
            assert client.post(path + "/handout/retry", headers=h_command).status_code == 200

        if kind == "actions":
            assert await dispatch_next(sessions, "classroom")
            waiting = client.get(path, headers=PROTOCOL).json()
            assert waiting["auto_recovering"], waiting
            assert not await dispatch_next(sessions, "classroom")
            assert replay.visits[target] == 2
            async with sessions.begin() as db:
                trial = await one(db, """
                    SELECT r.attempt_id,r.reserved_bytes,
                        extract(epoch FROM r.classroom_protect_until-a.finished_at) AS seconds
                    FROM om_run_pools p JOIN om_run_settlements r ON r.attempt_id=p.classroom_probe
                    JOIN om_run_attempts a ON a.id=r.attempt_id
                    WHERE p.scope='provider' AND a.job_id=:job AND r.dispatch_state='unknown'
                """, job=scope.job)
                assert trial and trial["seconds"] == 300 and trial["attempt_id"] != receipt["id"]
                await query(db, """
                    UPDATE om_run_settlements SET
                        classroom_protect_until=clock_timestamp()-interval '1 second'
                    WHERE attempt_id=:attempt
                """, attempt=trial["attempt_id"])
                await query(db, """
                    UPDATE om_run_steps SET next_at=clock_timestamp()-interval '1 second'
                    WHERE job_id=:job AND state='retry_wait'
                """, job=scope.job)

        async def dispatch_until_idle():
            for _ in range(3 * total):
                if not await dispatch_next(sessions, "classroom"):
                    break

        if diagram_order:
            for _ in range(3 * total):
                assert await dispatch_next(sessions, "classroom")
                if diagram_requests:
                    break
            view = client.get(path, headers=PROTOCOL).json()
            saved_prefix = client.get(path + "/classroom", headers=PROTOCOL).json()["classroom"][
                "scenes"
            ]
            assert len(saved_prefix) == diagram_order - 1

            async def latest_diagram_failure():
                async with sessions() as db:
                    failure = await one(db, """
                        SELECT f.id,f.diagnostic,f.stop_reason,f.retry_count,
                            r.dispatch_state,r.calls,r.receipt_digest,
                            EXISTS (
                                SELECT 1 FROM om_run_artifacts p WHERE p.attempt_id=a.id
                            ) AS stored_candidate
                        FROM om_run_failures f JOIN om_run_attempts a ON a.id=f.attempt_id
                        JOIN om_run_steps s ON s.id=a.step_id
                        JOIN om_run_settlements r ON r.attempt_id=a.settlement_ref
                        WHERE f.job_id=:job AND s.kind='content' AND s.scene_order=:order
                        ORDER BY f.id DESC LIMIT 1
                    """, job=scope.job, order=diagram_order)
                    assert failure
                    assert failure["dispatch_state"] == "returned" and failure["calls"] == 1
                    assert bool(failure["stored_candidate"]) == (
                        failure["stop_reason"] == "DIAGRAM_EXPLANATION"
                    )
                    assert failure["receipt_digest"]
                return failure

            def resume_diagram(progress):
                return client.post(path + "/resume", headers={
                    **headers, "Idempotency-Key": str(uuid4()),
                    "X-Course-Revision": str(progress["revision"]),
                }, json=body)

            async def release_retry_wait():
                async with sessions.begin() as db:
                    await query(db, """
                        UPDATE om_run_steps SET next_at=clock_timestamp()-interval '1 second'
                        WHERE job_id=:job AND state='retry_wait'
                    """, job=scope.job)

            hard_stops = {
                "diagram_size": {"reason": "SIZE_LIMIT", "field": "html"},
            }
            if mode in hard_stops:
                failure = await latest_diagram_failure()
                assert failure["diagnostic"] == hard_stops[mode] and failure["retry_count"] == 0
                assert not view["resume_available"] and not view.get("auto_recovering")
                assert view["resume_blocker"] == "ENGINE_REJECTED_OUTPUT"
                assert resume_diagram(view).status_code == 409
                assert not await dispatch_next(sessions, "classroom")
                assert len(diagram_requests) == 1
                assert client.get(path + "/classroom", headers=PROTOCOL).json()["classroom"][
                    "scenes"
                ] == saved_prefix
                return
            if old_diagnostic:
                if mode == "diagram_old_edges":
                    assert view["auto_recovering"]
                    await release_retry_wait()
                    assert await dispatch_next(sessions, "classroom")
                    view = client.get(path, headers=PROTOCOL).json()
                if mode == "diagram_old_html":
                    async with sessions.begin() as db:
                        job = await db.get(CourseGenerationJob, scope.job)
                        reason, field = old_diagnostic
                        detail = {"reason": reason, "field": field}
                        job.progress = {**job.progress, "diagnostic": detail}
                        last = await latest_diagram_failure()
                        await query(db, """
                            UPDATE om_run_failures SET diagnostic=CAST(:detail AS jsonb)
                            WHERE id=:id
                        """, id=last["id"], detail=json.dumps(detail))
                    view = client.get(path, headers=PROTOCOL).json()
                failure = await latest_diagram_failure()
                reason, field = old_diagnostic
                assert failure["diagnostic"] == {"reason": reason, "field": field}
                expected_stop = "CORRECTION_LIMIT" if mode == "diagram_old_edges" else (
                    "ENGINE_REJECTED_OUTPUT"
                )
                assert failure["stop_reason"] == expected_stop
                assert view["resume_available"] and not await dispatch_next(sessions, "classroom")
                assert len(diagram_requests) == (2 if mode == "diagram_old_edges" else 1)
                # Progress alone cannot authorize a new request.
                async with sessions.begin() as db:
                    await query(db, """
                        UPDATE om_run_failures SET diagnostic='{}'::jsonb WHERE id=:id
                    """, id=failure["id"])
                blocked = client.get(path, headers=PROTOCOL).json()
                assert not blocked["resume_available"]
                assert resume_diagram(blocked).status_code == 409
                assert not await dispatch_next(sessions, "classroom")
                async with sessions.begin() as db:
                    await query(db, """
                        UPDATE om_run_failures SET diagnostic=CAST(:diagnostic AS jsonb)
                        WHERE id=:id
                    """, id=failure["id"], diagnostic=json.dumps(failure["diagnostic"]))
                emit_historical = False
                response = resume_diagram(view)
                assert response.status_code == 202, response.text
                assert await dispatch_next(sessions, "classroom")
                assert await latest_diagram_failure() == failure
            elif mode != "diagram_edge_fields":
                failure = await latest_diagram_failure()
                assert failure["stop_reason"] == "DIAGRAM_EXPLANATION"
                assert failure["retry_count"] == 0 and not view.get("auto_recovering")
        await dispatch_until_idle()
        final = client.get(path + "/classroom", headers=PROTOCOL).json()
        if diagram_order:
            expected_calls = 2 if mode == "diagram_old_edges" else 1
            assert len(diagram_requests) == expected_calls
            classroom = final["classroom"]
            diagram = classroom["scenes"][diagram_order - 1]
            assert [action["type"] for action in diagram["actions"]] == ["speech"]
            if mode == "diagram_edge_fields":
                assert diagram["content"]["data"]["config"] is None
            else:
                assert diagram["type"] == "slide"
                assert classroom["outlines"][diagram_order - 1]["type"] == "slide"
                assert diagram["outlineId"] == classroom["outlines"][diagram_order - 1]["id"]
                assert "讲解版" in diagram["content"]["canvas"]["elements"][0]["content"]
                assert "PRIVATE_GENERATED_VALUE" not in json.dumps(diagram)
        assert final["job"]["status"] == "succeeded", final["job"]
        assert final["job"]["course_id"] == cid
        assert final["classroom"]["scenes"][:prefix] == before["classroom"]["scenes"]
        assert len(final["classroom"]["scenes"]) == total
        if diagram_order:
            assert final["classroom"]["scenes"][:diagram_order - 1] == saved_prefix
        if prefix != 1:
            assert client.get(path + "/handout", headers=PROTOCOL).json() == handout
        async with sessions.begin() as db:
            job = await db.get(CourseGenerationJob, scope.job)
            assert "generation_output_binding" not in job.progress
            old = await one(db, """
                SELECT dispatch_state,reserved_tokens,receipt_digest
                FROM om_run_settlements WHERE attempt_id=:attempt
            """, attempt=receipt["id"])
            assert tuple(old.values()) == (
                receipt["dispatch_state"], receipt["reserved_tokens"], receipt["receipt_digest"],
            )
            if kind == "actions":
                assert await stored_content(db, scope.job, prefix + 1) == saved_content
                assert replay.visits["content", prefix + 1] == 1
                terminal = TerminalReceipt("provider_terminal", 1, receipt["reserved_bytes"], 18)
                assert await settle_dispatch(db, receipt["id"], terminal)
                assert not await settle_dispatch(db, receipt["id"], terminal)
                assert await settle_dispatch(
                    db, trial["attempt_id"], replace(terminal, input_bytes=trial["reserved_bytes"]),
                )
        assert client.get(path + "/classroom", headers=PROTOCOL).json() == final

    try:
        dbwork(scenario)
    finally:
        dbwork(lambda sessions: dispose(sessions, scope))


def test_first_and_last_diagram_fall_back_without_more_calls(runtime, monkeypatch):  # noqa: F811
    adapter, _ = runtime
    configure(monkeypatch, adapter, window=9000)
    monkeypatch.setenv("EDUMIND_OM_CLASSROOM_CONTINUATION", "1")
    replay = OrderedReplay(2)

    async def fixed(request):
        system, user = (item.content for item in request.messages)
        if system.startswith("# Interactive Diagram Generator"):
            order = 1 if "01" in user else 2
            replay.visits["content", order] += 1
            if order == 1:
                return TextResult("<html><svg></svg><script>const = ;</script></html>",
                                  "fixture", TokenUsage(11, 7))
            raise ProviderError(
                ProviderErrorCode.INVALID_OUTPUT,
                output_failure_reason=OutputFailureReason.OUTPUT_TOKEN_LIMIT,
                usage=TokenUsage(11, 7),
            )
        answer = await replay.generate_text(request)
        if system.startswith("# Scene Outline Generator"):
            payload = json.loads(answer.text)
            for outline in payload["outlines"]:
                outline.update(type="interactive", widgetType="diagram",
                               widgetOutline={"nodeCount": 2})
            return replace(answer, text=json.dumps(payload, ensure_ascii=False))
        return answer

    monkeypatch.setattr(adapter, "generate_text", fixed)
    client = TestClient(app, base_url="https://testserver")
    headers = {**account(client), **PROTOCOL}
    response = submit(client, headers, GOAL)
    assert response.status_code == 202
    created = response.json()
    scope = owner_scope(client, created)
    path = f"/api/om-course-jobs/{created['course_id']}/classroom"

    async def run(sessions):
        for _ in range(10):
            if not await dispatch_next(sessions, "classroom"):
                break
        value = client.get(path, headers=PROTOCOL).json()
        assert value["job"]["status"] == "succeeded", value
        assert value["job"]["course_id"] == created["course_id"]
        assert replay.visits == {("outline", 0): 1, ("content", 1): 1, ("content", 2): 1}
        assert [x["type"] for x in value["job"]["progress"]["scenes"]] == ["slide", "slide"]
        assert [x["type"] for x in value["classroom"]["outlines"]] == ["slide", "slide"]
        for index, scene in enumerate(value["classroom"]["scenes"], 1):
            assert scene["type"] == "slide" and scene["outlineId"] == f"order-{index}"
            assert "每个任务执行一次" in scene["actions"][0]["text"]
        assert client.get(path, headers=PROTOCOL).json() == value

    try:
        dbwork(run)
    finally:
        dbwork(lambda sessions: dispose(sessions, scope))


@pytest.mark.parametrize("blocker", ["unbound", "route_changed", "revoked"])
def test_queued_step_rechecks_approval_before_dispatch(runtime, monkeypatch, blocker):  # noqa: F811
    adapter, _ = runtime
    replay = OrderedReplay(1)
    monkeypatch.setattr(adapter, "generate_text", replay.generate_text)
    configure(monkeypatch, adapter, window=9000)
    monkeypatch.delenv("EDUMIND_OM_CLASSROOM_CONTINUATION", raising=False)
    if blocker == "unbound":
        monkeypatch.setattr(
            "app.api.course_generation_jobs.attach_new_step_job", attach_legacy_fixture,
        )
    client = TestClient(app, base_url="https://testserver")
    headers = {**account(client), **PROTOCOL}
    created = submit(client, headers, GOAL)
    assert created.status_code == 202
    scope = owner_scope(client, created.json())
    path = f"/api/om-course-jobs/{created.json()['course_id']}"

    async def run(sessions):
        if blocker == "route_changed":
            configure(monkeypatch, adapter, model="different-fixture", window=9000)
        if blocker == "revoked":
            async with sessions.begin() as db:
                await query(db, """
                    UPDATE om_run_grants SET revoked=true WHERE id=(
                        SELECT grant_id FROM om_runtime_jobs WHERE job_id=:job
                    )
                """, job=scope.job)
        monkeypatch.setenv("EDUMIND_OM_CLASSROOM_CONTINUATION", "1")
        assert await dispatch_next(sessions, "classroom")
        failed = client.get(path, headers=PROTOCOL).json()
        assert failed["status"] == "failed"
        assert not failed["resume_available"]
        assert failed["continuation"]["reason"] == (
            "authorization_required" if blocker == "revoked" else "service_unavailable"
        )
        assert not replay.visits
        async with sessions() as db:
            rows = await one(db, """
                SELECT g.used_calls,g.reserved_calls,
                    (SELECT count(*) FROM om_run_settlements r WHERE r.grant_id=g.id) AS receipts
                FROM om_run_grants g JOIN om_runtime_jobs j ON j.grant_id=g.id
                WHERE j.job_id=:job
            """, job=scope.job)
            assert tuple(rows.values()) == (0, 0, 0)

    try:
        dbwork(run)
    finally:
        dbwork(lambda sessions: dispose(sessions, scope))
