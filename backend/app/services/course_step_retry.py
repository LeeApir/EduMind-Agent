"""Bounded retries for a single logical course step. All waits use persisted PG time."""

import math
import random
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.course_engine import SIMULATION_REPAIR_GUIDANCE
from app.services.course_step_store import (
    StepLease,
    document_digest,
    invalidate_content_dependents,
    one,
    query,
)
from app.services.playback_diagnostics import PlaybackDiagnostic

TRANSIENT = {"PROVIDER_RATE_LIMITED", "PROVIDER_NOT_ACCEPTED"}
OUTLINE_SECONDS = 300
ACTIONS_SECONDS = 60
POLICY_KEY = "classroom_continuation"
RISK_AUTHORIZED_KEY = "continuation_retry_risk"
CREATION_NOTICE_KEY = "continuation_creation_notice"
OUTLINE_DEADLINE_KEY = "continuation_outline_deadline"
RETRY_FLOOR_KEY = "continuation_retry_floor"


def continuation_enabled(policy: str | None, progress: dict[str, Any]) -> bool:
    return policy == "step" and progress.get(POLICY_KEY) == 1


def continuation_retry_limit(scene_order: int) -> int:
    return 2 if scene_order <= 1 else 5


def continuation_backoff(retries: int) -> float:
    base = 2 ** retries
    return min(16, base + random.uniform(0, 0.2 * base))
HARD_STOP = {
    "SIMULATION_OUTPUT_TRUNCATED",
    "SIMULATION_HTML_LIMIT_EXCEEDED",
    "SIMULATION_SCRIPT_IMPORT_UNSUPPORTED",
}


async def schedule_retry(
    db: AsyncSession,
    lease: StepLease,
    active: RowMapping,
    progress: dict[str, Any],
    code: str,
    diagnostic: PlaybackDiagnostic | None,
    delay: float | None,
    *,
    allow_automatic: bool,
    continuation: bool = False,
    protection_until: datetime | None = None,
) -> tuple[bool, float, str | None]:
    """Caller holds the branch and job locks. Only a confirmed return is eligible."""
    handout = lease.branch == "handout"
    correction = code == "OUTPUT_TRUNCATED" or (not handout and (
        code in SIMULATION_REPAIR_GUIDANCE
        or code == "ENGINE_REJECTED_OUTPUT"
        or (code == "ARTIFACT_REJECTED" and diagnostic is not None)
    ))
    if code not in TRANSIENT and not correction and protection_until is None:
        return False, 0, "NOT_AUTO_RETRYABLE"
    data = progress["handout"] if handout else progress
    history = await one(
        db,
        """
        SELECT coalesce(sum(retry_count),0) AS retries,
          bool_or(failure_fingerprint IS NOT NULL AND retry_count>0 AND EXISTS (
            SELECT 1 FROM om_run_attempts t WHERE t.step_id=s.id
              AND t.result_code NOT IN (
                  'PROVIDER_RATE_LIMITED','PROVIDER_NOT_ACCEPTED','UNKNOWN_RESULT'
              )
              AND t.state='failed'
          )) AS corrected
        FROM om_run_steps s WHERE owner_id=:owner AND job_id=:job AND kind=:kind
          AND scene_order=:scene AND plan_revision=:plan
    """,
        **lease.scope.params(),
        kind=active["kind"],
        scene=active["scene_order"],
        plan=active["plan_revision"],
    )
    assert history is not None
    count = int(history["retries"])
    floor = progress.get(RETRY_FLOOR_KEY) if continuation else None
    if floor and floor["step"] == [active["plan_revision"], active["kind"], active["scene_order"]]:
        count = max(0, count - floor["count"])
    delay = delay or 0
    if not math.isfinite(delay) or not 0 <= delay <= 1e10:
        delay = 1e10
    retry_limit = continuation_retry_limit(active["scene_order"]) if continuation else (
        1 if handout else 2
    )
    stop = None
    if not allow_automatic:
        stop = "RETRY_BLOCKED"
    elif progress.get("automatic_retries") is not True:
        stop = "AUTO_RETRY_DISABLED"
    elif delay > 300:
        stop = "RETRY_AFTER"
    elif count >= retry_limit:
        stop = "RETRY_LIMIT"
    elif correction and history["corrected"]:
        stop = "CORRECTION_LIMIT"
    elif data.get("manual_attempt") and not continuation:
        stop = "MANUAL_ATTEMPT"
    delay_from_origin = 0.0
    if stop is None:
        delay_from_origin = (
            continuation_backoff(count) if continuation else
            random.uniform(0, min(30, 2 ** (count + 1)))
        )
        delay_from_origin = (
            delay_from_origin if active.get("finished_at") else max(delay, delay_from_origin)
        )
        if continuation and (active["kind"] == "outline" or protection_until is not None):
            clock = await one(db, "SELECT clock_timestamp() AS now")
            assert clock is not None
            origin = active.get("finished_at") or clock["now"]
            if protection_until is not None:
                delay_from_origin = max(
                    delay_from_origin, (protection_until - origin).total_seconds(),
                )
            due = origin + timedelta(seconds=delay_from_origin)
            if active["kind"] == "outline" and max(
                due, clock["now"], active.get("next_at") or due,
            ) >= datetime.fromisoformat(progress[OUTLINE_DEADLINE_KEY]):
                stop = "OUTLINE_DEADLINE"
    automatic = stop is None
    if not automatic and not delay:
        return False, 0, stop
    # A deferred return already has its provider deadline on the step.
    if not automatic:
        delay_from_origin = 0 if active.get("finished_at") else delay
    scheduled = await one(
        db,
        """
        UPDATE om_run_steps SET next_at=greatest(next_at,
          coalesce(CAST(:origin AS timestamptz),clock_timestamp())+make_interval(secs=>:delay)),
          retry_count=retry_count+:inc, failure_fingerprint=:fingerprint,
          state=CASE WHEN :auto THEN 'retry_wait' ELSE state END
        WHERE id=:step RETURNING extract(epoch FROM next_at) AS due
    """,
        step=active["id"],
        origin=active.get("finished_at"),
        delay=delay_from_origin,
        inc=int(automatic),
        auto=automatic,
        fingerprint=document_digest([
            code, diagnostic.model_dump(exclude_none=True) if diagnostic else None,
        ]),
    )
    assert scheduled is not None
    return automatic, float(scheduled["due"]), stop


async def remaining_wait(db: AsyncSession, lease: StepLease) -> float:
    waiting = await one(
        db,
        """
        SELECT id, kind, plan_revision, scene_order,
          extract(epoch FROM next_at-clock_timestamp()) AS remaining
        FROM om_run_steps WHERE owner_id=:owner AND job_id=:job
          AND (kind='handout')=:handout AND state='retry_wait' FOR UPDATE
    """,
        **lease.scope.params(),
        handout=lease.branch == "handout",
    )
    if waiting is None:
        return 0
    if waiting["remaining"] > 0:
        return float(waiting["remaining"])
    if waiting["kind"] == "content":
        await invalidate_content_dependents(
            db, lease.scope, waiting["plan_revision"], waiting["scene_order"]
        )
    await query(
        db,
        """
        UPDATE om_run_steps SET state=CASE WHEN kind='content' THEN 'invalidated' ELSE 'ready' END
        WHERE id=:step
    """,
        step=waiting["id"],
    )
    return 0
