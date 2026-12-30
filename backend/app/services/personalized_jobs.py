"""Durable commands and independent authorization for personalized practice."""

import re
from collections.abc import Awaitable, Callable
from os import getenv
from typing import Any, Literal
from uuid import UUID, uuid4, uuid5

from pydantic import Field, ValidationError
from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.product_mode import course_generation_enabled
from app.services.account_practice_output import bind_practice, enabled, practice_binding, require_current
from app.services.basic_quiz_schema import TopicID
from app.services.course_output import require_practice_output
from app.services.course_step_settlement import GrantUnavailable
from app.services.course_step_store import document_bytes, document_digest, one, query
from app.services.course_topics import StrictModel
from app.services.demo_practice_policy import (
    STAGE_LIMITS, check_demo_stages, demo_practice, demo_stage_ids, enroll_demo_stages,
)
from app.services.free_course_snapshots import SnapshotError
from app.services.personalized_scope import PracticeScope
from app.services.provider_gateway import ProviderError
from app.services.quiz_followup_jobs import Limits, check_budget, stage_grant

Step = Literal["generate", "review"]
POLICY_ENV = "EDUMIND_PERSONALIZED_PRACTICE_POLICY"
ACTIVE = "('running','unknown','failed','ready')"


class PracticePolicy(StrictModel):
    generate: Limits
    review: Limits


class PracticeCommand(StrictModel):
    course_version: TopicID
    generation: int = Field(ge=1)


def grant_id(job: UUID, step: Step) -> UUID:
    if (demo := demo_practice.get()) is not None:
        return demo_stage_ids(job, demo.binding()[0])[int(step == "review")]
    return uuid5(job, f"edumind.personalized.v1/{step}")


async def policy(
    db: AsyncSession, owner: UUID, course: UUID, job: UUID | None = None, *, lock: bool = False
) -> tuple[PracticePolicy, RowMapping]:
    if (demo := demo_practice.get()) is not None:
        permit, control = await demo.authorize(db, owner, course, lock=lock)
        if job is not None:
            await check_demo_stages(db, demo_stage_ids(job, permit), permit, lock=lock)
        limits = Limits(calls=STAGE_LIMITS[0], input_bytes=STAGE_LIMITS[1], tokens=STAGE_LIMITS[2])
        return PracticePolicy(generate=limits, review=limits), control
    if not course_generation_enabled():
        raise SnapshotError("GENERATION_DISABLED")
    daily = enabled()
    if daily:
        if job is None:
            await require_current(db, owner, "personalized")
        else:
            try:
                await practice_binding(db, owner, "personalized", job)
            except GrantUnavailable:
                raise SnapshotError("GENERATION_DISABLED") from None
    if daily:
        stage = Limits(calls=STAGE_LIMITS[0], input_bytes=STAGE_LIMITS[1], tokens=STAGE_LIMITS[2])
        limits = PracticePolicy(generate=stage, review=stage)
    else:
        try:
            limits = PracticePolicy.model_validate_json(getenv(POLICY_ENV, ""))
        except ValidationError:
            raise SnapshotError("GENERATION_DISABLED") from None
    control = await one(db, """
        SELECT r.* FROM om_runtime_control r
        JOIN om_run_pools d ON d.id=r.deployment_pool
        JOIN om_run_pools p ON p.id=r.provider_pool WHERE NOT (d.paused OR p.paused)
    """)
    if not control:
        raise SnapshotError("GENERATION_DISABLED")
    parent = await one(db, """
        SELECT g.authorization_kind,g.revoked,g.expires_at>clock_timestamp() AS current
        FROM om_course_jobs j JOIN om_runtime_jobs r ON r.job_id=j.id AND r.owner_id=j.user_id
        JOIN om_run_grants g ON g.id=r.grant_id
        WHERE j.published_course_id=:course AND j.user_id=:owner
    """ + (" FOR SHARE OF r,g" if lock else ""), course=course, owner=owner)
    if parent and (parent["revoked"] or (not daily and (parent["authorization_kind"] != "product"
                   or not parent["current"]))):
        raise SnapshotError("GENERATION_DISABLED")
    if await one(db, """
        SELECT 1 FROM om_course_jobs j JOIN om_run_branches b ON b.job_id=j.id
        JOIN om_run_grants g ON g.id=b.grant_id
        WHERE j.published_course_id=:course AND j.user_id=:owner
          AND (g.revoked OR (NOT :daily AND (g.authorization_kind='trial' OR g.expires_at<=clock_timestamp())))
        LIMIT 1
    """, course=course, owner=owner, daily=daily):
        raise SnapshotError("GENERATION_DISABLED")
    if job is not None:
        for stage in ("generate", "review"):
            entry = await stage_grant(db, grant_id(job, stage), lock=lock)
            if entry and (entry["revoked"] or not entry["current"]
                          or entry["authorization_kind"] != "product"):
                raise SnapshotError("GENERATION_DISABLED")
    return limits, control


async def can_dispatch(db: AsyncSession, job: RowMapping) -> bool:
    if job["failure_code"] == "capability" and not enabled():
        try:
            require_practice_output()
        except ProviderError:
            return False
    if await one(db, """
        SELECT 1 FROM personalized_dispatches d JOIN om_run_settlements r USING(attempt_id)
        WHERE d.job_id=:id AND r.settled_at IS NULL
          AND r.dispatch_state IN ('dispatching','unknown')
        LIMIT 1
    """, id=job["id"]):
        return False
    try:
        limits, _ = await policy(db, job["owner_id"], job["course_id"], job["id"])
        stages: tuple[Step, ...] = (
            ("generate", "review") if job["step"] == "generate" else ("review",)
        )
        for step in stages:
            check_budget(getattr(limits, step), await stage_grant(db, grant_id(job["id"], step)))
    except (GrantUnavailable, SnapshotError):
        return False
    return True


async def get_job(
    db: AsyncSession, owner: UUID, course: UUID, job: UUID, *, lock: bool = False
) -> RowMapping:
    row = await one(db, """
        SELECT * FROM personalized_jobs WHERE owner_id=:owner AND course_id=:course AND id=:id
    """ + (" FOR UPDATE" if lock else ""), owner=owner, course=course, id=job)
    if row is None:
        raise SnapshotError("NOT_FOUND")
    return row


async def active_job(
    db: AsyncSession, owner: UUID, course: UUID, version: str
) -> RowMapping | None:
    return await one(db, f"""
        SELECT * FROM personalized_jobs
        WHERE owner_id=:owner AND course_id=:course AND course_version=:version
          AND state IN {ACTIVE}
    """, owner=owner, course=course, version=version)


def accepted(job: RowMapping) -> dict[str, Any]:
    return {"exercise_id": str(job["id"]), "generation": job["generation"], "state": job["state"]}


async def project(db: AsyncSession, job: RowMapping, *, current: bool) -> dict[str, Any]:
    data = {**accepted(job), "course_version": job["course_version"]}
    state = job["state"]
    if state == "running":
        data["step"] = job["step"]
        if current and job["revision"] > 1 and await one(db, """
            SELECT 1 FROM personalized_dispatches d JOIN om_run_settlements r USING(attempt_id)
            WHERE d.job_id=:id AND d.generation=:generation AND d.round=:round
              AND d.revision=:previous AND r.dispatch_state='returned'
              AND r.released_at IS NOT NULL
              AND NOT EXISTS (
                SELECT 1 FROM personalized_dispatches live
                JOIN om_run_settlements receipt USING(attempt_id)
                WHERE live.job_id=d.job_id AND live.generation=d.generation
                  AND live.round=d.round AND live.revision=:revision AND live.step=:step
                  AND (live.lease_until<=clock_timestamp() OR receipt.dispatch_state='unknown')
              )
        """, id=job["id"], generation=job["generation"], round=job["round"],
            revision=job["revision"], previous=job["revision"]-1, step=job["step"]):
            try:
                await policy(db, job["owner_id"], job["course_id"], job["id"])
            except SnapshotError:
                pass
            else:
                data["auto_recovering"] = True
    elif state == "ready":
        data["question"] = job["question"]
    elif state == "failed":
        reason = job["failure_code"]
        data.update(
            reason="unavailable" if reason in {None, "capability"} else reason,
            retryable=current and job["retryable"] and await can_dispatch(db, job),
        )
    return data


async def new_job(
    db: AsyncSession, owner: UUID, course: UUID, version: str, scope: PracticeScope
) -> dict[str, Any]:
    await policy(db, owner, course)
    row = await one(db, """
        INSERT INTO personalized_jobs(id,owner_id,course_id,course_version,scope)
        VALUES (:id,:owner,:course,:version,CAST(:scope AS jsonb))
        ON CONFLICT DO NOTHING RETURNING id,generation,state
    """, id=uuid4(), owner=owner, course=course, version=version,
        scope=document_bytes(scope.model_dump(mode="json")).decode())
    if row is None:
        raise SnapshotError("NOT_READY")
    if (demo := demo_practice.get()) is not None:
        permit, _ = await demo.authorize(db, owner, course, lock=True)
        await enroll_demo_stages(db, demo_stage_ids(row["id"], permit), permit)
    elif enabled():
        await bind_practice(db, owner, "personalized", row["id"])
    return accepted(row)


def check_generation(job: RowMapping, command: PracticeCommand) -> None:
    if command.course_version != job["course_version"]:
        raise SnapshotError("STALE_VERSION")
    if command.generation != job["generation"]:
        raise SnapshotError("STALE_GENERATION")


async def change_job(
    db: AsyncSession, job: RowMapping, command: PracticeCommand, *, abandon: bool
) -> dict[str, Any]:
    check_generation(job, command)
    state = job["state"]
    if state == "unknown":
        raise SnapshotError("UNKNOWN_DISPATCH")
    if abandon:
        if state not in {"ready", "failed"}:
            raise SnapshotError("NOT_READY")
        status = await one(db, """
            UPDATE personalized_jobs SET state='abandoned',retryable=false,
                updated_at=clock_timestamp()
            WHERE id=:id RETURNING id,generation,state
        """, id=job["id"])
    else:
        if state != "failed" or not job["retryable"] or not await can_dispatch(db, job):
            raise SnapshotError("NOT_READY")
        exhausted = job["step"] == "generate" and job["revision"] == 3 and (
            job["failure_code"] == "exhausted"
        )
        status = await one(db, """
            UPDATE personalized_jobs SET generation=generation+1,state='running',retryable=false,
                revision=CASE WHEN :exhausted THEN 1 ELSE revision END,
                round=round+CASE WHEN :exhausted THEN 1 ELSE 0 END,
                updated_at=clock_timestamp()
            WHERE id=:id RETURNING id,generation,state
        """, id=job["id"], exhausted=exhausted)
    assert status is not None
    return accepted(status)


Result = tuple[int, dict[str, Any]]


async def write_command(
    db: AsyncSession, owner: UUID, course: UUID, path: str, key: str, payload: StrictModel,
    execute: Callable[[], Awaitable[Result]],
) -> Result:
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", key):
        raise SnapshotError("INVALID_INPUT")
    scope = {"owner": owner, "course": course, "path": path, "key": document_digest(key)}
    digest = document_digest(payload.model_dump(mode="json"))
    await query(db, "SELECT pg_advisory_xact_lock(hashtextextended(:scope, 173))",
                scope=f"{owner}:{course}")
    receipt = await one(db, """
        SELECT status,response,request_digest FROM personalized_receipts
        WHERE owner_id=:owner AND course_id=:course AND path=:path AND key_digest=:key
    """, **scope)
    if receipt:
        if receipt["request_digest"] != digest:
            raise SnapshotError("KEY_REUSED")
        return int(receipt["status"]), dict(receipt["response"])
    status, result = await execute()
    await query(db, """
        INSERT INTO personalized_receipts
          (owner_id,course_id,path,key_digest,request_digest,status,response)
        VALUES (:owner,:course,:path,:key,:digest,:status,CAST(:response AS jsonb))
    """, **scope, digest=digest, status=status, response=document_bytes(result).decode())
    return status, result
