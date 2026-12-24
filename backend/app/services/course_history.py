"""Explicit operator transitions for a verified legacy course checkpoint."""

import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.product_mode import course_generation_enabled, procedural_skill_enabled
from app.models.course_generation_job import CourseGenerationJob as Job
from app.models.free_course import FreeCourse
from app.services import course_generation_jobs as jobs
from app.services.course_engine import EngineStep, run_engine_step, validate_engine_plan
from app.services.course_handouts import save as save_handout
from app.services.course_protocol import Branch
from app.services.course_runtime import bind_dispatch_scope, read_dispatch_scope
from app.services.course_step_store import (
    JobScope,
    StepConflict,
    document_bytes,
    document_digest,
    one,
    query,
)
from app.services.generated_classrooms import (
    check_generated_course_size,
    generated_classroom_prefix,
)
from app.services.provider_gateway import P0_DEFAULT_MAX_OUTPUT_TOKENS

# A v1 failure must have definite local/return evidence. Timeout and unknown
# states require separate reconciliation and are never imported by this command.
_HANDOUT_FAILURES = {
    "BUDGET",
    "TEMPLATE",
    "DRAFT_STRUCTURE",
    "JSON_PARSE",
    "JSON_REPAIR",
    "CORE_MAPPING",
    "CASE_MAPPING",
    "INVALID_DRAFT",
    "OUTPUT_TRUNCATED",
}
_CLASSROOM_FAILURES = {
    "ARTIFACT_REJECTED",
    "ENGINE_REJECTED_OUTPUT",
    "MODEL_BUDGET_EXHAUSTED",
    "MODEL_INPUT_BUDGET_EXHAUSTED",
    "REQUIRED_TEMPLATE_UNAVAILABLE",
    "ENGINE_UNAVAILABLE",
}


@dataclass(frozen=True)
class HistoryApproval:
    scope: JobScope
    branch: Branch
    source_digest: str
    approval_version: str
    key: str
    authorization: UUID


async def _job(db: AsyncSession, scope: JobScope, *, lock: bool = False) -> Job:
    statement = select(Job).where(Job.id == scope.job, Job.user_id == scope.owner)
    if lock:
        statement = statement.with_for_update()
    row = await db.scalar(statement)
    if row is None:
        raise StepConflict("course unavailable")
    return row


def _snapshot(job: Job) -> dict[str, Any]:
    return {
        "state": job.state,
        "stage": job.stage,
        "failure_code": job.failure_code,
        "plan_revision": job.plan_revision,
        "prefix_count": job.prefix_count,
        "updated_at": job.updated_at.isoformat(),
        "progress": job.progress,
    }


async def _handout_baseline(
    db: AsyncSession, job: Job, handout: dict[str, Any]
) -> dict[str, Any]:
    """Normalize only the v1 first pre-dispatch refusal, never the source snapshot."""
    if handout.get("status") != "failed" or handout.get("error") not in {"BUDGET", "TEMPLATE"}:
        return handout
    if handout.get("calls") or handout.get("bytes"):
        return handout  # Earlier charged attempts still require both original counters.
    # The first refusal wrote only status/error. Retries retain keys and dispatch
    # metadata even if both usage fields were subsequently lost.
    if handout.keys() - {"status", "error", "calls", "bytes"}:
        raise StepConflict("legacy handout usage evidence is ambiguous")
    if await one(
        db,
        """
        SELECT 1 FROM om_legacy_dispatches
        WHERE owner_id=:owner AND job_id=:job AND branch='handout' LIMIT 1
        """,
        owner=job.user_id,
        job=job.id,
    ):
        raise StepConflict("legacy handout usage evidence contradicts dispatch history")
    if "calls" not in handout and "bytes" not in handout:
        return {**handout, "calls": 0, "bytes": 0}
    return handout  # Strict validation below also rejects partial or malformed zeroes.


def _historical_usage(p: dict[str, Any], handout: dict[str, Any]) -> tuple[int, int, int, int]:
    """Keep reported usage distinct from the conservative bound for unreported tokens."""
    calls = size = tokens = held = 0
    for ledger, count_key, size_key in (
        (p, "calls_used", "prompt_bytes"),
        (handout, "calls", "bytes"),
    ):
        if ledger is handout and not ledger and not p.get("plan"):
            continue
        count, amount = ledger.get(count_key), ledger.get(size_key)
        if type(count) is not int or type(amount) is not int or count < 0 or amount < 0:
            raise StepConflict("legacy usage evidence is missing or invalid")
        dispatched = (
            bool(p.get("plan"))
            if ledger is p
            else (
                bool(handout.get("attempt"))
                or handout.get("status") == "ready"
                or handout.get("error") not in {"BUDGET", "TEMPLATE"}
            )
        )
        if bool(count) != bool(amount) or (not count and dispatched):
            raise StepConflict("inconsistent legacy dispatch evidence")
        for key in ("input_tokens", "output_tokens", "usage_reported_calls"):
            if key in ledger and (type(ledger[key]) is not int or ledger[key] < 0):
                raise StepConflict("invalid legacy usage")
        reported = ledger.get("usage_reported_calls", 0)
        if reported > count:
            raise StepConflict("inconsistent legacy usage reports")
        complete = "input_tokens" in ledger and "output_tokens" in ledger
        if ledger is handout and count == 1 and complete:
            reported = 1
        if not complete or reported < count:
            # Freeze the unverified portion, without presenting an estimate as consumption.
            held += max(0, amount - ledger.get("input_tokens", 0))
            held += max(0, count * P0_DEFAULT_MAX_OUTPUT_TOKENS - ledger.get("output_tokens", 0))
        calls += count
        size += amount
        tokens += ledger.get("input_tokens", 0) + ledger.get("output_tokens", 0)
    return calls, size, tokens, held


async def _preflight(
    db: AsyncSession, job: Job, branch: Branch
) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
    if job.scheduler_version != 1 or job.handout_scheduler_version != 1:
        raise StepConflict("legacy version required")
    p = job.progress
    handout = p.get("handout", {})
    if not isinstance(handout, dict):
        raise StepConflict("invalid legacy handout usage evidence")
    if (
        job.deadline_at is not None
        or p.get("request_pending") is True
        or handout.get("pending") is True
        or handout.get("status") in {"queued", "running"}
        or handout.get("status") == "failed"
        and handout.get("error") not in _HANDOUT_FAILURES
    ):
        raise StepConflict("unresolved legacy dispatch")
    if await one(
        db,
        """
        SELECT 1 FROM om_legacy_dispatches l JOIN om_run_settlements r ON r.attempt_id=l.attempt_id
        WHERE l.owner_id=:owner AND l.job_id=:job
          AND (r.released_at IS NULL OR r.dispatch_state='unknown') LIMIT 1
    """,
        owner=job.user_id,
        job=job.id,
    ):
        raise StepConflict("unresolved legacy dispatch")
    published = None
    if branch == "handout":
        if job.state != "succeeded" or handout.get("status") != "failed":
            raise StepConflict("only a failed handout for a published course can switch alone")
        published = await db.scalar(
            select(FreeCourse.generated_classroom).where(
                FreeCourse.id == job.course_id,
                FreeCourse.user_id == job.user_id,
            )
        )
        if not published or not published.get("outlines") or not published.get("scenes"):
            raise StepConflict("published evidence unavailable")
        raw_scenes = published["scenes"]
        if not isinstance(raw_scenes, list) or not all(isinstance(s, dict) for s in raw_scenes):
            raise StepConflict("published scene evidence invalid")
        scenes: list[dict[str, Any]] = raw_scenes
        if len(scenes) != len(p.get("plan", {}).get("outlines", [])):
            raise StepConflict("published plan mismatch")
    else:
        if (
            job.state != "failed"
            or job.failure_code not in _CLASSROOM_FAILURES
            or p.get("request_pending") is not False
        ):
            raise StepConflict("definite classroom failure required")
        scenes = p.get("scenes", [])
        expected = len(scenes) + 1
        if (
            expected <= len(p.get("plan", {}).get("outlines", []))
            and p.get("scene_order") != expected
        ):
            raise StepConflict("legacy stopping point does not match prefix")
    evidence = {
        "owner": str(job.user_id),
        "job": str(job.id),
        "course": str(job.course_id),
        "goal": job.goal,
        "snapshot": _snapshot(job),
        "published": published,
    }
    handout = await _handout_baseline(db, job, handout)
    _historical_usage(p, handout)
    if not p.get("plan"):
        if (
            branch == "classroom"
            and not scenes
            and job.stage == "outline"
            and not p.get("scenes_completed", 0)
            and p.get("scene_order") is None
            and not handout
        ):
            return document_digest(evidence), [], handout
        raise StepConflict("legacy outline is unavailable")
    if p.get("preflight_revision") != jobs.PREFLIGHT_REVISION:
        raise StepConflict("capability provenance unavailable")
    checkpoint_progress = {**p, "scenes": scenes}
    checkpoint = jobs._checkpoint(checkpoint_progress, job.course_id)
    # Compare the rebuilt projection and the original plan without calling a model.
    plan = p["plan"]
    prefix = generated_classroom_prefix(job.course_id, plan, scenes)
    check_generated_course_size(prefix, p.get("code_lab_sources", {}))
    if published is not None and published != prefix:
        raise StepConflict("published classroom differs from its original plan")
    if checkpoint["startOrder"] > len(checkpoint["outlines"]):
        checkpoint["startOrder"] = 1
    async with asyncio.timeout(30):
        rebuilt = validate_engine_plan(
            await run_engine_step(
                EngineStep(job.id, job.course_id, 0, 1, 0, None, "preflight", 1, uuid4()),
                {
                    "goal": job.goal,
                    "taskEngineMode": bool(p.get("task_engine_mode")),
                    "checkpoint": checkpoint,
                },
                None,
            )
        )
    if rebuilt != plan or rebuilt["issues"]:
        raise StepConflict("pinned engine cannot reproduce the plan")
    return document_digest(evidence), scenes, handout


async def preflight_history(db: AsyncSession, scope: JobScope, branch: Branch) -> str:
    digest, _, _ = await _preflight(db, await _job(db, scope), branch)
    return digest


def _transition_id(approval: HistoryApproval) -> UUID:
    return uuid5(
        NAMESPACE_URL,
        document_digest(
            [
                "course-history",
                str(approval.scope.owner),
                str(approval.scope.job),
                approval.key,
            ]
        ),
    )


async def _import_keys(db: AsyncSession, scope: JobScope, operation: str, keys: Any) -> None:
    if (
        not isinstance(keys, list)
        or any(not isinstance(key, str) or not key or len(key) > 128 for key in keys)
        or len(set(keys)) != len(keys)
    ):
        raise StepConflict("legacy command keys are ambiguous")
    for key in keys:
        await query(
            db,
            """
            INSERT INTO om_run_commands(owner_id,job_id,operation,key_digest,params_digest,receipt)
            VALUES (:owner,:job,:operation,:key,:params,jsonb_build_object('imported',true))
        """,
            **scope.params(),
            operation=operation,
            key=document_digest(key),
            params=document_digest({"revision": None}),
        )


async def _historical_scene(
    db: AsyncSession,
    scope: JobScope,
    scene: dict[str, Any],
    source: Any,
) -> None:
    step, attempt, artifact = uuid4(), uuid4(), uuid4()
    checkpoint = {"scene": scene, "source": source}
    digest = document_digest(checkpoint)
    await query(
        db,
        """
        INSERT INTO om_run_steps(id,owner_id,job_id,plan_revision,kind,scene_order,
          outline_id,revision,dependency_digest,state,accepted_artifact)
        VALUES (:step,:owner,:job,1,'assemble',:position,:outline,1,:digest,'accepted',:artifact)
    """,
        **scope.params(),
        step=step,
        position=scene["order"],
        outline=scene["outlineId"],
        digest=digest,
        artifact=artifact,
    )
    await query(
        db,
        """
        INSERT INTO om_run_attempts(id,owner_id,job_id,step_id,attempt_no,epoch,input_digest,
            state,deadline_at,finished_at,result_code)
        VALUES (:id,:owner,:job,:step,1,0,:digest,'committed',now(),now(),'HISTORICAL_IMPORT')
    """,
        **scope.params(),
        id=attempt,
        step=step,
        digest=digest,
    )
    await query(
        db,
        """
        INSERT INTO om_run_artifacts(id,owner_id,job_id,step_id,attempt_id,role,
            schema_version,digest,dependency_digest,body)
        VALUES (:artifact,:owner,:job,:step,:attempt,'historical',1,:digest,:digest,
                CAST(:body AS jsonb))
    """,
        **scope.params(),
        artifact=artifact,
        step=step,
        attempt=attempt,
        digest=digest,
        body=document_bytes(checkpoint).decode(),
    )


async def switch_history(db: AsyncSession, approval: HistoryApproval) -> UUID:
    """Apply an operator-approved digest under the owner lock. No dispatch."""
    if not course_generation_enabled() or not approval.approval_version.strip() or not approval.key:
        raise StepConflict("explicit transition approval required")
    scope = approval.scope
    job = await _job(db, scope, lock=True)
    transition = _transition_id(approval)
    previous = await one(
        db,
        """
        SELECT branch,source_digest,approval_version,previous_counters
        FROM om_run_transitions WHERE id=:id AND owner_id=:owner AND job_id=:job
    """,
        **scope.params(),
        id=transition,
    )
    if previous:
        if (
            previous["branch"] != approval.branch
            or previous["source_digest"] != approval.source_digest
            or previous["approval_version"] != approval.approval_version
            or previous["previous_counters"]["grant"] != str(approval.authorization)
        ):
            raise StepConflict("conflicting transition receipt")
        return transition
    source_digest, scenes, handout = await _preflight(db, job, approval.branch)
    if source_digest != approval.source_digest:
        raise StepConflict("legacy job changed after approval")
    p = job.progress
    if p.get("task_engine_mode") and not procedural_skill_enabled():
        raise StepConflict("procedural skill unavailable")
    grant = await one(
        db,
        """
        SELECT * FROM om_run_grants WHERE id=:id AND NOT revoked AND expires_at>clock_timestamp()
          AND NOT EXISTS (SELECT 1 FROM om_runtime_jobs WHERE grant_id=:id)
        FOR UPDATE
    """,
        id=approval.authorization,
    )
    if grant is None or grant["authorization_kind"] != "trial":
        raise StepConflict("separate explicit history trial grant required")
    if any(
        grant[f"{state}_{counter}"]
        for state in ("used", "reserved")
        for counter in ("calls", "bytes", "tokens")
    ):
        raise StepConflict("history grant already has usage")
    old_calls, old_bytes, old_tokens, held = _historical_usage(p, handout)
    if (
        old_calls > grant["call_limit"]
        or old_bytes > grant["byte_limit"]
        or old_tokens + held > grant["token_limit"]
    ):
        raise StepConflict("approval does not cover historical usage")
    prior = await read_dispatch_scope(db, scope)
    dispatch = await bind_dispatch_scope(
        db, scope, grant=approval.authorization, replace_grant=True
    )
    if dispatch is None:
        raise StepConflict("common dispatch is not active")
    await query(
        db,
        """
        UPDATE om_run_grants SET used_calls=:calls,used_bytes=:bytes,used_tokens=:tokens,
          reserved_tokens=:held
        WHERE id=:id
    """,
        id=dispatch.grant,
        calls=old_calls,
        bytes=old_bytes,
        tokens=old_tokens,
        held=held,
    )
    snapshot = {
        **_snapshot(job),
        "grant": str(dispatch.grant),
        "previous_grant": str(prior.grant) if prior else None,
    }
    await query(
        db,
        """
        INSERT INTO om_run_transitions(id,owner_id,job_id,branch,from_version,to_version,
            source_digest,approval_version,previous_counters)
        VALUES (:id,:owner,:job,:branch,1,2,:digest,:approval,CAST(:snapshot AS jsonb))
    """,
        **scope.params(),
        id=transition,
        branch=approval.branch,
        digest=source_digest,
        approval=approval.approval_version,
        snapshot=document_bytes(snapshot).decode(),
    )
    job.plan_revision = int(bool(p.get("plan")))
    job.prefix_count = len(scenes)
    job.handout_scheduler_version = 2
    job.handout_policy = "step"
    job.handout_rev += 1
    new_handout = {**handout, "retry_allowed": handout.get("status") == "failed"}
    if new_handout.get("error") == "BUDGET":
        new_handout["error"] = "LEGACY_BUDGET"
    if approval.branch == "handout":
        save_handout(job, new_handout)
        job.progress = {
            **job.progress,
            "legacy_handout_budget": {
                k: handout[k] for k in ("calls", "bytes", "status") if k in handout
            },
        }
    else:
        job.scheduler_version = 2
        job.class_policy = "step"
        job.class_rev += 1
        total = len(p.get("plan", {}).get("outlines", []))
        job.stage = ("scene-content" if total > len(scenes) else "assembly") if total else "outline"
        job.progress = {
            **p,
            "handout": new_handout,
            "resume_blocker": None,
            "last_failure_code": job.failure_code,
            "automatic_retries": True,
            "scene_order": len(scenes) + 1 if total > len(scenes) else None,
            "remaining_step_calls": 2 * (total - len(scenes)) if total else 1,
        }
        await _import_keys(db, scope, "resume", p.get("resume_keys", []))
        for scene in scenes:
            await _historical_scene(
                db, scope, scene, p.get("code_lab_sources", {}).get(scene["id"])
            )
    await _import_keys(db, scope, "handout_retry", handout.get("keys", []))
    branches = (("classroom", "paused"),) if approval.branch == "classroom" else ()
    status = handout.get("status")
    for branch, state in (*branches, ("handout", "succeeded" if status == "ready" else "paused")):
        await query(
            db,
            """
            INSERT INTO om_run_branches(owner_id,job_id,branch,state,grant_id)
            VALUES (:owner,:job,:branch,:state,:grant)
        """,
            **scope.params(),
            branch=branch,
            state=state,
            grant=dispatch.grant,
        )
    return transition


async def rollback_history(db: AsyncSession, scope: JobScope, transition: UUID) -> None:
    """Restore legacy state only while all newer evidence is imported history."""
    job = await _job(db, scope, lock=True)
    entry = await one(
        db,
        """
        SELECT * FROM om_run_transitions WHERE id=:id AND owner_id=:owner AND job_id=:job
          AND from_version=1 AND to_version=2
    """,
        **scope.params(),
        id=transition,
    )
    if entry is None:
        raise StepConflict("transition not found")
    reversal = uuid5(NAMESPACE_URL, f"course-history-rollback:{transition}")
    if await one(db, "SELECT 1 FROM om_run_transitions WHERE id=:id", id=reversal):
        return
    if job.state == "running" or await one(
        db,
        """
        SELECT 1 FROM om_run_attempts WHERE owner_id=:owner AND job_id=:job
          AND result_code IS DISTINCT FROM 'HISTORICAL_IMPORT'
        UNION ALL SELECT 1 FROM om_run_commands WHERE owner_id=:owner AND job_id=:job
          AND NOT receipt ? 'imported'
        UNION ALL SELECT 1 FROM om_run_branches WHERE owner_id=:owner AND job_id=:job AND epoch<>0
        LIMIT 1
    """,
        **scope.params(),
    ):
        raise StepConflict("newer course dispatch or progress prevents rollback")
    original = entry["previous_counters"]
    await query(
        db,
        """
        INSERT INTO om_run_transitions(id,owner_id,job_id,branch,from_version,to_version,
          source_digest,approval_version,previous_counters)
        VALUES (:id,:owner,:job,:branch,2,1,:digest,:approval,'{}')
    """,
        **scope.params(),
        id=reversal,
        branch=entry["branch"],
        digest=entry["source_digest"],
        approval=entry["approval_version"],
    )
    for table in ("om_run_steps", "om_run_branches", "om_run_commands"):
        await query(
            db, f"DELETE FROM {table} WHERE owner_id=:owner AND job_id=:job", **scope.params()
        )
    if original["previous_grant"]:
        await query(
            db,
            """
            UPDATE om_runtime_jobs SET grant_id=:grant WHERE owner_id=:owner AND job_id=:job
        """,
            **scope.params(),
            grant=UUID(original["previous_grant"]),
        )
    else:
        await query(
            db,
            "DELETE FROM om_runtime_jobs WHERE owner_id=:owner AND job_id=:job",
            **scope.params(),
        )
    # Keep the consumed baseline in the detached grant for accounting.
    await query(
        db, "UPDATE om_run_grants SET revoked=true WHERE id=:id", id=UUID(original["grant"])
    )
    if entry["branch"] == "classroom":
        job.scheduler_version = 1
        job.class_policy = None
        job.class_rev += 1
    job.handout_scheduler_version = 1
    job.handout_policy = None
    job.handout_rev += 1
    job.state, job.stage, job.failure_code = (
        original["state"],
        original["stage"],
        original["failure_code"],
    )
    job.plan_revision, job.prefix_count = original["plan_revision"], original["prefix_count"]
    job.updated_at = datetime.fromisoformat(original["updated_at"])
    save_handout(job, original["progress"].get("handout", {}))
    job.progress = original["progress"]
