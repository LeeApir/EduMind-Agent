"""Admission, product policy and private job state for ADR0074."""

from dataclasses import dataclass
from os import getenv
from typing import Any, Literal, cast
from uuid import UUID, uuid4, uuid5

from fastapi import Request
from pydantic import Field, ValidationError
from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.basic_quiz_repair import MAX_QUESTION_ATTEMPTS
from app.core.product_mode import course_generation_enabled
from app.services.account_practice_output import bind_practice, enabled, practice_binding, require_current
from app.services.course_step_settlement import GrantUnavailable, check_grant
from app.services.course_step_store import document_bytes, document_digest, one, query
from app.services.course_topics import StrictModel
from app.services.demo_practice_policy import (
    STAGE_LIMITS, check_demo_budget, check_demo_stages, demo_practice, demo_stage_ids,
    enroll_demo_stages,
)
from app.services.free_course_snapshots import SnapshotError
from app.services.quiz_followup_common import (
    OriginalSource,
    Receipt,
    SourceBinding,
    load_original_source,
    require_eligible,
    run_command,
)

Kind = Literal["explanation", "variant"]
Step = Literal["explain", "variant", "review"]
POLICY_ENV = "EDUMIND_QUIZ_FOLLOWUP_POLICY"
K = "owner_id=:owner AND submission_id=:submission AND question_id=:question AND version=:version"


class Limits(StrictModel):
    calls: int = Field(gt=0, le=1000)
    input_bytes: int = Field(gt=0, le=100_000_000)
    tokens: int = Field(gt=0, le=100_000_000)


class ExplanationPolicy(StrictModel):
    explain: Limits
    review: Limits


class VariantPolicy(StrictModel):
    variant: Limits
    review: Limits


class ProductPolicy(StrictModel):
    explanation: ExplanationPolicy | None = None
    variant: VariantPolicy | None = None


class Generate(SourceBinding):
    generation: int = Field(ge=0)


@dataclass(frozen=True, slots=True)
class Authorization:
    limits: Limits
    course_pool: UUID | None
    deployment_pool: UUID
    provider_pool: UUID


def initial_step(kind: Kind) -> Step:
    return "explain" if kind == "explanation" else "variant"


def stage_grant_id(job: UUID, kind: Kind, step: Step) -> UUID:
    if (demo := demo_practice.get()) is not None:
        ids = demo_stage_ids(job, demo.binding()[0])
        return ids[int(step == "review")]
    # The same scope retains its grant and counters across all student retries.
    return uuid5(job, f"edumind.quiz-followup.v1/{kind}/{step}")


def product_limits(kind: Kind, step: Step) -> Limits:
    if enabled() and course_generation_enabled():
        return Limits(calls=STAGE_LIMITS[0], input_bytes=STAGE_LIMITS[1], tokens=STAGE_LIMITS[2])
    try:
        policy = ProductPolicy.model_validate_json(getenv(POLICY_ENV, ""))
    except ValidationError:
        raise SnapshotError("GENERATION_DISABLED") from None
    settings = policy.explanation if kind == "explanation" else policy.variant
    if not course_generation_enabled() or settings is None:
        raise SnapshotError("GENERATION_DISABLED")
    if step == "review":
        return settings.review
    if isinstance(settings, ExplanationPolicy) and step == "explain":
        return settings.explain
    if isinstance(settings, VariantPolicy) and step == "variant":
        return settings.variant
    raise SnapshotError("NOT_READY")


async def authorization(
    db: AsyncSession, source: OriginalSource, kind: Kind, step: Step, *, lock: bool = False
) -> Authorization:
    if (demo := demo_practice.get()) is not None:
        if step not in (initial_step(kind), "review"):
            raise SnapshotError("NOT_READY")
        _, control = await demo.authorize(db, source.owner_id, source.course_id, lock=lock)
        return Authorization(
            Limits(calls=STAGE_LIMITS[0], input_bytes=STAGE_LIMITS[1], tokens=STAGE_LIMITS[2]),
            None, control["deployment_pool"], control["provider_pool"],
        )
    limits = product_limits(kind, step)
    daily = enabled()
    if daily:
        await require_current(db, source.owner_id, kind)
    scope = dict(owner=source.owner_id, course=source.course_id)
    control = await one(
        db,
        """
        SELECT r.deployment_pool,r.provider_pool, d.paused OR p.paused AS paused
        FROM om_runtime_control r JOIN om_run_pools d ON d.id=r.deployment_pool
        JOIN om_run_pools p ON p.id=r.provider_pool
        """,
    )
    if control is None or control["paused"]:
        raise SnapshotError("GENERATION_DISABLED")
    runtime = await one(
        db,
        """
        SELECT r.course_pool,g.authorization_kind,g.revoked,
               g.expires_at>clock_timestamp() AS current
        FROM om_course_jobs j JOIN om_runtime_jobs r ON r.job_id=j.id AND r.owner_id=j.user_id
        JOIN om_run_grants g ON g.id=r.grant_id
        WHERE j.user_id=:owner AND j.published_course_id=:course
        """
        + (" FOR SHARE OF r,g" if lock else ""),
        **scope,
    )
    if runtime is not None and (
        runtime["revoked"] or (not daily and (runtime["authorization_kind"] != "product" or not runtime["current"]))
    ):
        raise SnapshotError("GENERATION_DISABLED")
    if await one(
        db,
        """
        SELECT 1 FROM om_course_jobs j
        JOIN om_run_branches b ON b.job_id=j.id AND b.owner_id=j.user_id
        JOIN om_run_grants g ON g.id=b.grant_id
        WHERE j.user_id=:owner AND j.published_course_id=:course
          AND (g.revoked OR (NOT :daily AND (g.authorization_kind='trial' OR g.expires_at<=clock_timestamp())))
        LIMIT 1
        """,
        daily=daily, **scope,
    ):
        raise SnapshotError("GENERATION_DISABLED")
    return Authorization(
        limits,
        runtime["course_pool"] if runtime else None,
        control["deployment_pool"],
        control["provider_pool"],
    )


async def check_job_authorization(
    db: AsyncSession, ident: UUID, kind: Kind, *, lock: bool = False
) -> None:
    if (demo := demo_practice.get()) is not None:
        permit, _ = demo.binding()
        await check_demo_stages(db, demo_stage_ids(ident, permit), permit, lock=lock)
        return
    # Revoking either stage fences the whole job, including any later stage not yet granted.
    rows = (
        (
            await query(
                db,
                """
        SELECT revoked,authorization_kind,expires_at>clock_timestamp() AS current
        FROM om_run_grants WHERE id=ANY(CAST(:ids AS uuid[])) ORDER BY id
        """
                + (" FOR SHARE" if lock else ""),
                ids=[
                    stage_grant_id(ident, kind, initial_step(kind)),
                    stage_grant_id(ident, kind, "review"),
                ],
            )
        )
        .mappings()
        .all()
    )
    for row in rows:
        if row["revoked"] or not row["current"] or row["authorization_kind"] != "product":
            raise SnapshotError("GENERATION_DISABLED")


async def stage_grant(db: AsyncSession, grant: UUID, *, lock: bool = False) -> RowMapping | None:
    return await one(
        db,
        "SELECT *,expires_at>clock_timestamp() AS current FROM om_run_grants WHERE id=:id"
        + (" FOR UPDATE" if lock else ""),
        id=grant,
    )


def check_budget(
    limits: Limits, grant: RowMapping | None, *, calls: int = 1, size: int = 0, tokens: int = 0
) -> None:
    if demo_practice.get() is not None:
        if grant is None:
            raise GrantUnavailable("FOLLOWUP_AUTHORIZATION")
        check_demo_budget(grant, calls=calls, size=size, tokens=tokens)
        return
    if grant is not None:
        if grant["authorization_kind"] != "product":
            raise GrantUnavailable("FOLLOWUP_AUTHORIZATION")
        check_grant(grant)
    for counter, limit, amount in (
        ("calls", limits.calls, calls),
        ("bytes", limits.input_bytes, size),
        ("tokens", limits.tokens, tokens),
    ):
        charged = grant[f"used_{counter}"] + grant[f"reserved_{counter}"] if grant else 0
        if charged + amount > limit:
            raise GrantUnavailable("FOLLOWUP_LIMIT")


async def get_job(
    db: AsyncSession, source: OriginalSource, kind: Kind, *, lock: bool = False
) -> RowMapping | None:
    """Precondition: source was checked in this transaction. This does not create or dispatch."""
    return await one(
        db,
        f"SELECT * FROM followup_jobs WHERE {K} AND kind=:kind" + (" FOR UPDATE" if lock else ""),
        **source.key(),
        kind=kind,
    )


async def job_status(db: AsyncSession, source: OriginalSource, kind: Kind) -> dict[str, Any]:
    """Read-only, with a closed status projection. Published content is projected by its owner."""
    require_eligible(source, kind)
    return await project_job_status(db, source, kind, await get_job(db, source, kind))


def _new_variant_round(job: RowMapping) -> bool:
    # The exhausted job retains only the next-round instructions, bound by its digest.
    checkpoint = job["candidate"]
    return (
        job["kind"] == "variant" and job["step"] == "variant"
        and job["repair_revision"] == MAX_QUESTION_ATTEMPTS and isinstance(checkpoint, dict)
        and checkpoint.get("attempt") == 1
        and document_digest(checkpoint) == job["checkpoint_digest"]
    )


async def _last_variant_revision(db: AsyncSession, job: RowMapping) -> RowMapping | None:
    return await one(
        db,
        """
        SELECT d.reason_code,r.settled_at,r.calls FROM followup_dispatches d
        JOIN om_run_settlements r USING(attempt_id)
        WHERE d.job_id=:id AND d.generation=:generation AND d.repair_revision=:revision
        ORDER BY d.created_at DESC LIMIT 1
        """,
        id=job["id"],
        generation=job["generation"],
        revision=job["repair_revision"],
    )


async def _check_variant_round(
    db: AsyncSession, source: OriginalSource, job: RowMapping
) -> None:
    settled = await _last_variant_revision(db, job)
    if settled is None or settled["settled_at"] is None or settled["calls"] != 1:
        raise SnapshotError("NOT_READY")
    await _check_step_budget(db, source, "variant", "review", job["id"])


async def _legacy_variant_round(
    db: AsyncSession, job: RowMapping
) -> dict[str, object] | None:
    # The earlier worker retained only an exhausted variant's checked dispatch diagnostic.
    if (
        job["kind"] != "variant" or job["step"] != "variant" or job["retryable"]
        or job["repair_revision"] != MAX_QUESTION_ATTEMPTS or job["candidate"] is not None
    ):
        return None
    entry = await _last_variant_revision(db, job)
    if entry is not None and entry["settled_at"] is not None and entry["calls"] == 1 and (
        entry["reason_code"] in {
            "MISSING_ANSWER", "ANSWER_DOMAIN", "DUPLICATE_OPTIONS", "INVALID_TOPIC_REFERENCE",
            "INVALID_BREADTH", "ANSWER_DISCLOSURE", "INVALID_QUESTION_OUTPUT",
            "INVALID_VARIANT_SCOPE", "INVALID_RESULT", "INVALID_OUTPUT", "REVIEW_REJECTED",
            "REVIEW_FACT", "REVIEW_DIFFICULTY", "REVIEW_MISCONCEPTION", "REVIEW_CODE_SAFETY",
        }
    ):
        return {"attempt": 1, "reason": entry["reason_code"]}
    return None


async def _check_step_budget(
    db: AsyncSession, source: OriginalSource, kind: Kind, step: Step, job: UUID
) -> None:
    policy = await authorization(db, source, kind, step)
    grant = await stage_grant(db, stage_grant_id(job, kind, step))
    check_budget(policy.limits, grant, size=1, tokens=1)


async def project_job_status(
    db: AsyncSession, source: OriginalSource, kind: Kind, job: RowMapping | None
) -> dict[str, Any]:
    """Project a checked job without reading another snapshot of its state."""
    if job is None:
        if demo_practice.get() is not None:
            await authorization(db, source, kind, initial_step(kind))
        return {"state": "idle", "generation": 0}
    state = {"state": job["state"], "generation": job["generation"]}
    if job["state"] == "running" and kind == "variant" and job["repair_revision"] > 1:
        # A manual continuation increments generation. Only a rejected,
        # returned revision in this generation proves an automatic repair.
        if await one(db, """
            SELECT 1 FROM followup_dispatches d JOIN om_run_settlements r USING(attempt_id)
            WHERE d.job_id=:id AND d.generation=:generation AND d.repair_revision=:previous
              AND d.reason_code IS NOT NULL AND r.dispatch_state='returned'
              AND r.released_at IS NOT NULL
              AND NOT EXISTS (
                SELECT 1 FROM followup_dispatches live
                JOIN om_run_settlements receipt USING(attempt_id)
                WHERE live.job_id=d.job_id AND live.generation=d.generation
                  AND live.repair_revision=:revision AND live.step=:step
                  AND (live.lease_until<=clock_timestamp() OR receipt.dispatch_state='unknown')
              )
        """, id=job["id"], generation=job["generation"], revision=job["repair_revision"],
            previous=job["repair_revision"]-1, step=job["step"]):
            try:
                if enabled() and demo_practice.get() is None:
                    await practice_binding(db, source.owner_id, kind, job["id"])
                await check_job_authorization(db, job["id"], kind)
                await authorization(db, source, kind, job["step"])
            except (SnapshotError, GrantUnavailable):
                pass
            else:
                state["auto_recovering"] = True
    if job["state"] == "failed":
        dispatch = await one(
            db,
            """
            SELECT reason_code,step FROM followup_dispatches
            WHERE job_id=:id AND generation=:gen
            ORDER BY created_at DESC LIMIT 1
            """,
            id=job["id"],
            gen=job["generation"],
        )
        reason = "unavailable"
        if dispatch is not None:
            if dispatch["reason_code"] == "FOLLOWUP_AUTHORIZATION":
                reason = "authorization"
            else:
                reason = "review" if dispatch["step"] == "review" else "generation"
        legacy_round = await _legacy_variant_round(db, job)
        retryable = bool(job["retryable"] or legacy_round is not None)
        if retryable:
            try:
                await load_original_source(
                    db,
                    owner_id=source.owner_id,
                    submission_id=source.submission_id,
                    question_id=source.question_id,
                    course_id=source.course_id,
                    binding=source.binding(),
                )
                if enabled() and demo_practice.get() is None:
                    await practice_binding(db, source.owner_id, kind, job["id"])
                await check_job_authorization(db, job["id"], kind)
                await _check_step_budget(db, source, kind, job["step"], job["id"])
                if legacy_round is not None or _new_variant_round(job):
                    await _check_variant_round(db, source, job)
            except SnapshotError as exc:
                if exc.code == "GENERATION_DISABLED":
                    reason = "authorization"
                retryable = False
            except GrantUnavailable:
                retryable = False
        state.update(reason=reason, retryable=retryable)
    return state


async def request_generation(
    db: AsyncSession,
    request: Request,
    *,
    course_id: UUID,
    submission_id: UUID,
    question_id: str,
    kind: Kind,
    payload: Generate,
) -> Receipt:
    """Called by the feature route in the caller's transaction. Never calls a provider."""

    async def accept(source: OriginalSource) -> Receipt:
        job = await get_job(db, source, kind, lock=True)
        if job is not None and job["state"] == "unknown":
            raise SnapshotError("UNKNOWN_DISPATCH")
        if (job["generation"] if job is not None else 0) != payload.generation:
            raise SnapshotError("STALE_GENERATION")
        legacy_round = None
        if job is not None and job["state"] == "failed":
            legacy_round = await _legacy_variant_round(db, job)
        if job is not None and (
            job["state"] != "failed" or (not job["retryable"] and legacy_round is None)
        ):
            if job["state"] == "submitted":
                raise SnapshotError("ALREADY_SUBMITTED")
            raise SnapshotError("NOT_READY")
        step = cast(Step, job["step"]) if job is not None else initial_step(kind)
        ident = job["id"] if job is not None else uuid4()
        if job is None and (demo := demo_practice.get()) is not None:
            permit, _ = await demo.authorize(db, source.owner_id, source.course_id, lock=True)
            await enroll_demo_stages(db, demo_stage_ids(ident, permit), permit)
        await check_job_authorization(db, ident, kind)
        new_round = job is not None and (legacy_round is not None or _new_variant_round(job))
        try:
            await _check_step_budget(db, source, kind, step, ident)
            if job is not None and new_round:
                await _check_variant_round(db, source, job)
        except GrantUnavailable as exc:
            raise SnapshotError(
                "NOT_READY" if exc.code == "FOLLOWUP_LIMIT" else "GENERATION_DISABLED"
            ) from None
        generation = payload.generation + 1
        if enabled() and demo_practice.get() is None:
            if job is None:
                await bind_practice(db, source.owner_id, kind, ident)
            else:
                try:
                    await practice_binding(db, source.owner_id, kind, ident)
                except GrantUnavailable:
                    raise SnapshotError("GENERATION_DISABLED") from None
        if job is None:
            await query(
                db,
                """
                INSERT INTO followup_jobs
                  (id,owner_id,submission_id,question_id,version,kind,generation,state,step)
                VALUES (:id,:owner,:submission,:question,:version,:kind,1,'running',:step)
                """,
                **source.key(),
                id=ident,
                kind=kind,
                step=step,
            )
        else:
            await query(
                db,
                """
                UPDATE followup_jobs SET generation=:gen,state='running',retryable=false,
                  repair_revision=:revision,
                  candidate=coalesce(CAST(:legacy AS jsonb),candidate),
                  checkpoint_digest=coalesce(:digest,checkpoint_digest),
                  updated_at=clock_timestamp() WHERE id=:id
                """,
                id=ident,
                gen=generation,
                revision=1 if new_round else job["repair_revision"],
                legacy=document_bytes(legacy_round).decode() if legacy_round else None,
                digest=document_digest(legacy_round) if legacy_round else None,
            )
        return Receipt(202, {"state": "running", "generation": generation})

    return await run_command(
        db,
        request,
        course_id=course_id,
        submission_id=submission_id,
        question_id=question_id,
        operation=kind,
        binding=SourceBinding(**payload.model_dump(exclude={"generation"})),
        payload=payload.model_dump(),
        execute=accept,
    )
