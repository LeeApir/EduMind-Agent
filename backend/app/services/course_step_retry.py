"""Bounded retries for a single logical course step. All waits use persisted PG time."""

import math
import random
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
) -> tuple[bool, float, str | None]:
    """Caller holds the branch and job locks. Only a confirmed return is eligible."""
    handout = lease.branch == "handout"
    correction = not handout and (
        code in SIMULATION_REPAIR_GUIDANCE
        or code == "ENGINE_REJECTED_OUTPUT"
        or (code == "ARTIFACT_REJECTED" and diagnostic is not None)
    )
    if code not in TRANSIENT and not correction:
        return False, 0, "NOT_AUTO_RETRYABLE"
    data = progress["handout"] if handout else progress
    history = await one(
        db,
        """
        SELECT coalesce(sum(retry_count),0) AS retries,
          bool_or(failure_fingerprint IS NOT NULL AND retry_count>0 AND EXISTS (
            SELECT 1 FROM om_run_attempts t WHERE t.step_id=s.id
              AND t.result_code NOT IN ('PROVIDER_RATE_LIMITED','PROVIDER_NOT_ACCEPTED')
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
    delay = delay or 0
    if not math.isfinite(delay) or not 0 <= delay <= 1e10:
        delay = 1e10
    stop = None
    if not allow_automatic:
        stop = "RETRY_BLOCKED"
    elif progress.get("automatic_retries") is not True:
        stop = "AUTO_RETRY_DISABLED"
    elif delay > 300:
        stop = "RETRY_AFTER"
    elif count >= (1 if handout else 2):
        stop = "RETRY_LIMIT"
    elif correction and history["corrected"]:
        stop = "CORRECTION_LIMIT"
    elif data.get("manual_attempt"):
        stop = "MANUAL_ATTEMPT"
    automatic = stop is None
    if not automatic and not delay:
        return False, 0, stop
    # A deferred return already has its provider deadline. Only the jitter
    # needs anchoring to the original failure, never to the promotion time.
    jitter = random.uniform(0, min(30, 2 ** (count + 1))) if automatic else 0
    delay = jitter if active.get("finished_at") else max(delay, jitter)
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
        delay=delay,
        inc=int(automatic),
        auto=automatic,
        fingerprint=document_digest([code, diagnostic.reason if diagnostic else None]),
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
