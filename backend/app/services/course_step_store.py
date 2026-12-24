"""Transactional private checkpoints for the step scheduler.

Callers own the transaction. Lock business records in job, branch, step, attempt
order. Settlement operations live separately and never acquire business locks.
"""

import hashlib
import json
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import RowMapping, text
from sqlalchemy.engine import Result
from sqlalchemy.ext.asyncio import AsyncSession

_ARTIFACT_BYTES = 512 * 1024


class StepConflict(RuntimeError):
    """The supplied write no longer matches the active checkpoint."""


def document_bytes(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def document_digest(value: Any) -> str:
    return hashlib.sha256(document_bytes(value)).hexdigest()


@dataclass(frozen=True)
class JobScope:
    owner: UUID
    job: UUID

    def params(self) -> dict[str, UUID]:
        return {"owner": self.owner, "job": self.job}


@dataclass(frozen=True)
class StepLease:
    scope: JobScope
    branch: str
    epoch: int
    holder: UUID


@dataclass(frozen=True)
class StepKey:
    plan: int
    kind: str
    order: int
    revision: int
    outline: str | None
    dependencies: str


async def query(db: AsyncSession, statement: str, **params: Any) -> Result[Any]:
    return await db.execute(text(statement), params)


async def one(db: AsyncSession, statement: str, **params: Any) -> RowMapping | None:
    return (await query(db, statement, **params)).mappings().one_or_none()


async def lock_lease(db: AsyncSession, lease: StepLease) -> tuple[RowMapping, RowMapping]:
    scope = lease.scope.params()
    job = await one(
        db,
        """
        SELECT * FROM om_course_jobs WHERE user_id = :owner AND id = :job FOR UPDATE
    """,
        **scope,
    )
    if job is None:
        raise StepConflict("job unavailable")
    version = "handout_scheduler_version" if lease.branch == "handout" else "scheduler_version"
    if job[version] != 2:
        raise StepConflict("branch version mismatch")
    branch = await one(
        db,
        """
        SELECT * FROM om_run_branches
        WHERE owner_id = :owner AND job_id = :job AND branch = :branch
          AND state = 'running' AND holder = :holder AND epoch = :epoch
          AND lease_until > clock_timestamp()
        FOR UPDATE
    """,
        **scope,
        branch=lease.branch,
        holder=lease.holder,
        epoch=lease.epoch,
    )
    if branch is None:
        raise StepConflict("stale execution lease")
    return job, branch


def _check_step(lease: StepLease, job: RowMapping, key: StepKey) -> None:
    if (key.kind == "handout") != (lease.branch == "handout"):
        raise StepConflict("branch mismatch")
    plan = job["plan_revision"]
    if key.plan != plan and not (key.kind == "outline" and plan == 0 and key.plan == 1):
        raise StepConflict("stale plan")


async def add_step(db: AsyncSession, lease: StepLease, key: StepKey) -> UUID:
    job, _ = await lock_lease(db, lease)
    _check_step(lease, job, key)
    params = dict(
        **lease.scope.params(),
        plan=key.plan,
        kind=key.kind,
        order=key.order,
        revision=key.revision,
        outline=key.outline,
        dependencies=key.dependencies,
    )
    step = await one(
        db,
        """
        INSERT INTO om_run_steps
        (id, owner_id, job_id, plan_revision, kind, scene_order, revision,
         outline_id, dependency_digest, state)
        VALUES (:step, :owner, :job, :plan, :kind, :order, :revision,
                :outline, :dependencies, 'ready')
        ON CONFLICT (owner_id, job_id, plan_revision, kind, scene_order, revision) DO NOTHING
        RETURNING id
    """,
        **params,
        step=uuid4(),
    )
    if step is not None:
        return UUID(str(step["id"]))
    existing = await one(
        db,
        """
        SELECT id FROM om_run_steps WHERE owner_id = :owner AND job_id = :job
          AND plan_revision = :plan AND kind = :kind AND scene_order = :order
          AND revision = :revision AND outline_id IS NOT DISTINCT FROM :outline
          AND dependency_digest = :dependencies AND state <> 'invalidated'
    """,
        **params,
    )
    if existing is None:
        raise StepConflict("step already has different dependencies")
    return UUID(str(existing["id"]))


async def lock_step(
    db: AsyncSession, lease: StepLease, step_id: UUID, dependencies: str
) -> tuple[RowMapping, RowMapping, RowMapping]:
    job, branch = await lock_lease(db, lease)
    step = await one(
        db,
        """
        SELECT * FROM om_run_steps WHERE owner_id = :owner AND job_id = :job AND id = :step
          AND state <> 'invalidated' AND dependency_digest = :dependencies FOR UPDATE
    """,
        **lease.scope.params(),
        step=step_id,
        dependencies=dependencies,
    )
    if step is None:
        raise StepConflict("step unavailable")
    _check_step(
        lease,
        job,
        StepKey(
            step["plan_revision"],
            step["kind"],
            step["scene_order"],
            step["revision"],
            step["outline_id"],
            step["dependency_digest"],
        ),
    )
    return job, branch, step


async def begin_attempt(
    db: AsyncSession,
    lease: StepLease,
    step_id: UUID,
    dependencies: str,
    *,
    attempt: UUID,
    input_digest: str,
    seconds: float,
    reserved: bool = False,
) -> None:
    _, branch, step = await lock_step(db, lease, step_id, dependencies)
    if step["state"] != "ready":
        raise StepConflict("step unavailable for attempt")
    if reserved:
        receipt = await one(
            db,
            """
            SELECT attempt_id FROM om_run_settlements
            WHERE attempt_id = :attempt AND grant_id = :grant
              AND dispatch_state = 'reserved' AND detached_at IS NULL
            FOR UPDATE
        """,
            attempt=attempt,
            grant=branch["grant_id"],
        )
        if receipt is None:
            raise StepConflict("missing reservation")
    await query(
        db,
        """
        INSERT INTO om_run_attempts
            (id, owner_id, job_id, step_id, attempt_no, epoch, input_digest,
             state, settlement_ref, deadline_at)
        SELECT :attempt, :owner, :job, :step, coalesce(max(attempt_no), 0) + 1,
               :epoch, :input_digest, :state, :settlement,
               clock_timestamp() + make_interval(secs => :seconds)
        FROM om_run_attempts WHERE step_id = :step
    """,
        **lease.scope.params(),
        step=step_id,
        attempt=attempt,
        epoch=lease.epoch,
        input_digest=input_digest,
        seconds=seconds,
        state="reserved" if reserved else "local",
        settlement=attempt if reserved else None,
    )
    await query(db, "UPDATE om_run_steps SET state = 'running' WHERE id = :step", step=step_id)


async def lock_attempt(
    db: AsyncSession,
    lease: StepLease,
    step_id: UUID,
    dependencies: str,
    attempt_id: UUID,
) -> tuple[RowMapping, RowMapping, RowMapping, RowMapping]:
    job, branch, step = await lock_step(db, lease, step_id, dependencies)
    attempt = await one(
        db,
        """
        SELECT *, deadline_at > clock_timestamp() AS within_deadline
        FROM om_run_attempts WHERE owner_id = :owner AND job_id = :job AND step_id = :step
          AND id = :attempt AND epoch = :epoch FOR UPDATE
    """,
        **lease.scope.params(),
        step=step_id,
        attempt=attempt_id,
        epoch=lease.epoch,
    )
    if attempt is None:
        raise StepConflict("stale attempt")
    return job, branch, step, attempt


async def save_candidate(
    db: AsyncSession,
    lease: StepLease,
    step_id: UUID,
    dependencies: str,
    attempt_id: UUID,
    body: dict[str, Any],
    *,
    rejected: bool = False,
) -> UUID:
    _, _, step, attempt = await lock_attempt(db, lease, step_id, dependencies, attempt_id)
    encoded = document_bytes(body)
    if len(encoded) > _ARTIFACT_BYTES:
        raise StepConflict("artifact too large")
    digest = hashlib.sha256(encoded).hexdigest()
    role = "rejected" if rejected else "candidate"
    previous = await one(
        db,
        """
        SELECT id, digest, role FROM om_run_artifacts
        WHERE owner_id = :owner AND job_id = :job AND step_id = :step AND attempt_id = :attempt
    """,
        **lease.scope.params(),
        step=step_id,
        attempt=attempt_id,
    )
    if previous is not None:
        if previous["digest"] != digest or previous["role"] != role:
            raise StepConflict("conflicting receipt")
        return UUID(str(previous["id"]))
    if step["state"] != "running" or attempt["state"] not in {"local", "returned"}:
        raise StepConflict("attempt cannot save a candidate")
    if not attempt["within_deadline"]:
        raise StepConflict("attempt expired")
    artifact = uuid4()
    await query(
        db,
        """
        INSERT INTO om_run_artifacts
            (id, owner_id, job_id, step_id, attempt_id, role, schema_version,
             digest, dependency_digest, body)
        VALUES (:artifact, :owner, :job, :step, :attempt, :role, 1,
                :digest, :dependencies, CAST(:body AS jsonb))
    """,
        **lease.scope.params(),
        artifact=artifact,
        step=step_id,
        attempt=attempt_id,
        role=role,
        digest=digest,
        dependencies=dependencies,
        body=encoded.decode("utf-8"),
    )
    return artifact


async def accept_candidate(
    db: AsyncSession,
    lease: StepLease,
    step_id: UUID,
    dependencies: str,
    attempt_id: UUID,
    artifact_id: UUID,
) -> bool:
    """Accept the candidate in the same transaction as caller-owned progress changes."""
    _, _, step, attempt = await lock_attempt(db, lease, step_id, dependencies, attempt_id)
    if step["state"] == "accepted":
        if step["accepted_artifact"] != artifact_id or attempt["state"] != "committed":
            raise StepConflict("conflicting acceptance")
        return False
    artifact = await one(
        db,
        """
        SELECT id FROM om_run_artifacts
        WHERE owner_id = :owner AND job_id = :job AND step_id = :step AND attempt_id = :attempt
          AND id = :artifact AND dependency_digest = :dependencies
          AND role = 'candidate' AND body IS NOT NULL
    """,
        **lease.scope.params(),
        step=step_id,
        attempt=attempt_id,
        artifact=artifact_id,
        dependencies=dependencies,
    )
    if (
        artifact is None
        or not attempt["within_deadline"]
        or step["state"] != "running"
        or attempt["state"] not in {"local", "returned", "validated"}
    ):
        raise StepConflict("candidate is not acceptable")
    await query(
        db,
        """
        UPDATE om_run_attempts SET state = 'committed', finished_at = clock_timestamp()
        WHERE id = :attempt
    """,
        attempt=attempt_id,
    )
    await query(
        db,
        """
        UPDATE om_run_steps SET state = 'accepted', accepted_artifact = :artifact,
                                failure_fingerprint = NULL, next_at = NULL WHERE id = :step
    """,
        artifact=artifact_id,
        step=step_id,
    )
    return True


async def read_accepted(db: AsyncSession, scope: JobScope, step: UUID) -> RowMapping | None:
    return await one(
        db,
        """
        SELECT a.id, a.digest, a.body, s.dependency_digest, s.revision
        FROM om_run_steps s JOIN om_run_artifacts a ON a.id = s.accepted_artifact
        WHERE s.owner_id = :owner AND s.job_id = :job AND s.id = :step
          AND s.state = 'accepted' AND a.body IS NOT NULL
    """,
        **scope.params(),
        step=step,
    )


async def invalidate_content_dependents(
    db: AsyncSession, scope: JobScope, plan: int, order: int
) -> None:
    """Invalidate only unpublished actions/assembly that depend on replaced content."""
    params = {**scope.params(), "plan": plan, "order": order}
    targets = """
        owner_id=:owner AND job_id=:job AND plan_revision=:plan
        AND kind IN ('actions','assemble') AND scene_order>=:order
    """
    if await one(
        db, f"SELECT 1 FROM om_run_steps WHERE {targets} AND state IN ('running','unknown')",
        **params,
    ):
        raise StepConflict("dependent step is unresolved")
    await query(
        db, f"UPDATE om_run_steps SET state='invalidated' WHERE {targets} AND state<>'invalidated'",
        **params,
    )


async def purge_expired_candidates(db: AsyncSession, scope: JobScope) -> int:
    job = await one(
        db,
        """
        SELECT id FROM om_course_jobs WHERE user_id = :owner AND id = :job FOR UPDATE
    """,
        **scope.params(),
    )
    if job is None:
        return 0
    result = await query(
        db,
        """
        UPDATE om_run_artifacts a SET body = NULL, purged_at = clock_timestamp()
        FROM om_run_steps s, om_run_attempts t
        WHERE a.owner_id = :owner AND a.job_id = :job AND a.step_id = s.id AND a.attempt_id = t.id
          AND a.body IS NOT NULL AND a.created_at < clock_timestamp() - interval '24 hours'
          AND t.state IN ('failed','unsent','committed')
          AND (s.state = 'invalidated' OR a.role = 'rejected')
          AND NOT EXISTS (
              SELECT 1 FROM om_run_steps r WHERE r.accepted_artifact = a.id
          ) AND NOT EXISTS (
              SELECT 1 FROM om_run_branches b
              WHERE b.owner_id = :owner AND b.job_id = :job AND b.state = 'running'
                AND b.lease_until > clock_timestamp()
          )
        RETURNING a.id
    """,
        **scope.params(),
    )
    return len(result.all())
