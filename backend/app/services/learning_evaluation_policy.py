"""Explicit evaluation policy and its separate conservative cost envelope."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import uuid4, uuid5

from pydantic import AwareDatetime, Field
from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.credential_crypto import CredentialFailure
from app.services.account_course_output import enabled
from app.services.account_dispatch_scope import AccountDispatchBinding, recheck_binding
from app.core.product_mode import catalog_only
from app.services.course_runtime import active_control, owner_dispatch_pool
from app.services.course_step_settlement import (
    GrantUnavailable,
    Reservation,
    lock_capacity,
    reserve_dispatch,
)
from app.services.course_step_store import document_digest, one, query
from app.services.course_topics import StrictModel
from app.services.demo_evaluation_policy import demo_evaluation

Stage = Literal["draft", "review"]
PURPOSE = "learning_profile_evaluation"


class EvaluationLimit(StrictModel):
    input_bytes: int = Field(gt=0, le=10_000_000)
    tokens: int = Field(gt=0, le=10_000_000)
    cost_micros: int = Field(gt=0, le=10**12)


class EvaluationPolicy(StrictModel):
    """Passed by an explicitly authorized worker. A missing policy never dispatches."""

    approved_at: AwareDatetime
    provider: str = Field(min_length=1, max_length=100)
    model: str = Field(min_length=1, max_length=150)
    draft: EvaluationLimit
    review: EvaluationLimit
    account_daily_micros: int = Field(gt=0, le=10**15)
    account_monthly_micros: int = Field(gt=0, le=10**15)
    instance_daily_micros: int = Field(gt=0, le=10**15)
    instance_monthly_micros: int = Field(gt=0, le=10**15)

    def binding(self) -> str:
        return document_digest([PURPOSE, self.model_dump(mode="json")])


@dataclass(frozen=True)
class DailyEvaluationLimit:
    input_bytes: int = 24576
    tokens: int = 32768


@dataclass(frozen=True)
class DailyEvaluationPolicy:
    approved_at: datetime
    provider: str
    model: str
    account: AccountDispatchBinding
    draft: DailyEvaluationLimit = DailyEvaluationLimit()
    review: DailyEvaluationLimit = DailyEvaluationLimit()


async def authorization(
    db: AsyncSession, job: RowMapping, policy: EvaluationPolicy | DailyEvaluationPolicy | None,
) -> datetime:
    if policy is None or catalog_only():
        raise GrantUnavailable("EVALUATION_DISABLED")
    if isinstance(policy, DailyEvaluationPolicy):
        consent = await one(db, """
            SELECT expires_at,policy_digest FROM profile_evaluation_consents
            WHERE id=:id AND owner_id=:owner AND account_dispatch AND revoked_at IS NULL
              AND expires_at>clock_timestamp()
        """, id=job["consent_id"], owner=job["owner_id"])
        if (not enabled() or job["owner_id"] != policy.account.owner
                or job["consent_id"] != policy.account.permission or consent is None):
            raise GrantUnavailable("EVALUATION_NOT_AUTHORIZED")
        try:
            binding = await recheck_binding(db, policy.account)
        except CredentialFailure:
            raise GrantUnavailable("EVALUATION_NOT_AUTHORIZED") from None
        if consent["policy_digest"] != document_digest(binding) or await one(db, """
            SELECT 1 FROM om_course_jobs j JOIN om_run_grants g ON g.id IN (
                SELECT grant_id FROM om_runtime_jobs WHERE job_id=j.id
                UNION SELECT grant_id FROM om_run_branches WHERE job_id=j.id
            ) WHERE j.user_id=:owner AND j.published_course_id=:course AND g.revoked LIMIT 1
        """, owner=job["owner_id"], course=job["course_id"]):
            raise GrantUnavailable("EVALUATION_NOT_AUTHORIZED")
        return consent["expires_at"]
    grant = await one(db, """
        SELECT g.expires_at,g.policy_digest,clock_timestamp() AS now
        FROM profile_evaluation_consents g
        WHERE g.id=:consent AND g.owner_id=:owner AND g.revoked_at IS NULL AND NOT g.account_dispatch
          AND g.expires_at>clock_timestamp() FOR SHARE OF g
    """, consent=job["consent_id"], owner=job["owner_id"])
    if (
        grant is None or grant["policy_digest"] != policy.binding()
        or policy.approved_at > grant["now"]
    ):
        raise GrantUnavailable("EVALUATION_NOT_AUTHORIZED")
    demo = demo_evaluation.get()
    if demo is not None:
        permit, route = demo.binding()
        if (
            job["owner_id"] != permit.owner or job["consent_id"] != permit.consent
            or policy.binding() != permit.policy_digest
            or (policy.provider, policy.model) != (route.provider, route.model)
        ):
            raise GrantUnavailable("EVALUATION_NOT_AUTHORIZED")
        if "source_event_seq" in job:
            event = await one(db, """
                SELECT occurred_at FROM profile_evaluation_events WHERE seq=:seq
            """, seq=job["source_event_seq"])
            if event is None or (
                event["occurred_at"] < permit.activated_at
                and not demo.historical(job["course_id"], job["course_version"])
            ):
                raise GrantUnavailable("EVALUATION_NOT_AUTHORIZED")
    predicate = "g.revoked" if demo is not None else (
        "g.authorization_kind<>'product' OR g.revoked OR g.expires_at<=clock_timestamp()"
    )
    if await one(db, f"""
        SELECT 1 FROM om_course_jobs j
        JOIN om_run_grants g ON g.id IN (
            SELECT grant_id FROM om_runtime_jobs WHERE job_id=j.id
            UNION SELECT grant_id FROM om_run_branches WHERE job_id=j.id
        )
        WHERE j.user_id=:owner AND j.published_course_id=:course
          AND ({predicate})
        LIMIT 1
    """, owner=job["owner_id"], course=job["course_id"]):
        raise GrantUnavailable("EVALUATION_NOT_AUTHORIZED")
    return min(grant["expires_at"], permit.expires_at) if demo is not None else grant["expires_at"]


async def _cost(
    db: AsyncSession, owner_key: str, policy: EvaluationPolicy, amount: int,
) -> None:
    # Protect the cross-account instance envelope as well as both owner windows.
    await query(db, "SELECT pg_advisory_xact_lock(735097)")
    row = await one(db, """
        WITH active AS (
            SELECT d.owner_key,d.cost_micros,s.settled_at,
                   COALESCE(s.dispatched_at,s.created_at) AS at
            FROM profile_evaluation_dispatches d JOIN om_run_settlements s USING (attempt_id)
            WHERE s.dispatch_state<>'unsent'
        ), bounds AS (
            SELECT date_trunc('day',now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC' AS day,
                   date_trunc('month',now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC' AS month
        )
        SELECT coalesce(sum(cost_micros) FILTER (
            WHERE owner_key=:owner AND (settled_at IS NULL OR at>=day)),0) AS owner_day,
            coalesce(sum(cost_micros) FILTER (
            WHERE owner_key=:owner AND (settled_at IS NULL OR at>=month)),0) AS owner_month,
            coalesce(sum(cost_micros) FILTER (WHERE settled_at IS NULL OR at>=day),0) AS daily,
            coalesce(sum(cost_micros) FILTER (WHERE settled_at IS NULL OR at>=month),0) AS monthly
        FROM active CROSS JOIN bounds
    """, owner=owner_key)
    assert row is not None
    if any(used + amount > limit for used, limit in zip(
        row.values(),
        (policy.account_daily_micros, policy.account_monthly_micros,
         policy.instance_daily_micros, policy.instance_monthly_micros),
        strict=True,
    )):
        raise GrantUnavailable("EVALUATION_COST_LIMIT")


async def reserve_stage(
    db: AsyncSession, job: RowMapping, policy: EvaluationPolicy | DailyEvaluationPolicy, stage: Stage,
) -> Reservation:
    expiry = await authorization(db, job, policy)
    control = await active_control(db)
    if control is None:
        raise GrantUnavailable("EVALUATION_CAPACITY_UNAVAILABLE")
    maximum = getattr(policy, stage)
    owner_key = document_digest([PURPOSE, str(job["owner_id"])])
    daily = isinstance(policy, DailyEvaluationPolicy)
    if not daily:
        charge = maximum.cost_micros + (policy.review.cost_micros if stage == "draft" else 0)
        await _cost(db, owner_key, policy, charge)
    pools = (
        control["deployment_pool"], control["provider_pool"],
        await owner_dispatch_pool(db, job["owner_id"]),
        uuid5(job["course_id"], PURPOSE),
    )
    await query(db, """
        INSERT INTO om_run_pools (id,scope,capacity) VALUES (:id,'course',1)
        ON CONFLICT DO NOTHING
    """, id=pools[3])
    grant = uuid5(job["id"], f"{PURPOSE}/{stage}")
    await query(db, """
        INSERT INTO om_run_grants(id,authorization_kind,expires_at)
        VALUES (:grant,'product',:expiry) ON CONFLICT DO NOTHING
    """, grant=grant, expiry=expiry)
    claim = Reservation(uuid4(), grant, pools, maximum.input_bytes, maximum.tokens)
    grant_row, _ = await lock_capacity(db, claim.grant, claim.pools)
    if grant_row["authorization_kind"] != "product" or (
        grant_row["used_calls"] or grant_row["reserved_calls"]
    ):
        raise GrantUnavailable("EVALUATION_STEP_ALREADY_RESERVED")
    await reserve_dispatch(db, claim)
    await query(db, """
        INSERT INTO profile_evaluation_dispatches
          (attempt_id,job_id,stage,owner_key,cost_micros,lease_until)
        VALUES (:attempt,:job,:stage,:owner,:cost,clock_timestamp()+interval '40 seconds')
    """, attempt=claim.attempt, job=job["id"], stage=stage, owner=owner_key,
        cost=0 if daily else maximum.cost_micros)
    return claim


async def check_stage(db: AsyncSession, claim: Reservation) -> None:
    grant, pools = await lock_capacity(db, claim.grant, claim.pools)
    if (
        grant["authorization_kind"] != "product" or grant["revoked"] or not grant["current"]
        or any(pool["paused"] for pool in pools)
    ):
        raise GrantUnavailable("EVALUATION_NOT_AUTHORIZED")
