"""Server approval for future requests on an explicitly selected unbound v2 branch."""

from collections.abc import Mapping
from os import getenv
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.course_generation_job import CourseGenerationJob as Job
from app.services.course_output import CourseOutput, approved_course_output, require_course_output
from app.services.course_protocol import Branch
from app.services.course_step_settlement import check_grant
from app.services.course_step_store import document_digest, one
from app.services.generation_output_policy import OutputProtocol
from app.services.provider_gateway import ProviderError, ProviderErrorCode

SETTING = "EDUMIND_COURSE_FUTURE_OUTPUT_APPROVALS"
CONFIRMATION = "future_output_confirmation"


class FutureOutputApproval(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    owner: UUID
    course: UUID
    job: UUID
    plan_revision: int = Field(gt=0)
    branch: Branch
    attempt: UUID
    grant: UUID
    output: str = Field(pattern=r"^[0-9a-f]{64}$")
    token_ceiling: int = Field(gt=0, le=2**63 - 1)
    expires_at: AwareDatetime

    def digest(self) -> str:
        return document_digest(self.model_dump(mode="json"))

    def bounded_grant(self, grant: Mapping) -> dict:
        limit = grant["token_limit"]
        return {
            **grant,
            "token_limit": self.token_ceiling if limit is None else min(limit, self.token_ceiling),
        }


_approval_list = TypeAdapter(list[FutureOutputApproval])


def approvals() -> list[FutureOutputApproval]:
    raw = getenv(SETTING, "")
    if not raw or len(raw) > 65536:
        return []
    try:
        entries = _approval_list.validate_json(raw)
    except ValidationError:
        return []
    scopes = {(entry.job, entry.branch) for entry in entries}
    return entries if len(scopes) == len(entries) else []


def _unavailable() -> ProviderError:
    return ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True)


async def future_output(
    db: AsyncSession, job: Job, branch: Branch, *, confirmed: bool = True,
) -> tuple[CourseOutput, FutureOutputApproval]:
    """Check the permit, original financial evidence and accepted course checkpoints."""
    if (
        getenv("EDUMIND_OM_CLASSROOM_CONTINUATION") != "1"
        or "generation_output_binding" in job.progress
        or job.scheduler_version != 2 or job.class_policy != "step"
        or (branch == "handout" and (job.handout_scheduler_version != 2
                                     or job.handout_policy != "step"))
    ):
        raise _unavailable()
    permit = next((
        entry for entry in approvals()
        if entry.job == job.id and entry.owner == job.user_id and entry.course == job.course_id
        and entry.plan_revision == job.plan_revision and entry.branch == branch
    ), None)
    if permit is None:
        raise _unavailable()
    output = require_course_output(OutputProtocol.RESPONSES)
    if permit.output != output.responses_approval:
        raise _unavailable()
    data = job.progress if branch == "classroom" else job.progress.get("handout", {})
    already_confirmed = data.get(CONFIRMATION) == permit.digest()
    if confirmed and not already_confirmed:
        raise _unavailable()

    plan = job.progress.get("plan") or {}
    outlines = plan.get("outlines", [])
    if (
        plan.get("issues") or job.progress.get("scenes_completed") != job.prefix_count
        or not 0 < job.prefix_count <= len(outlines)
    ):
        raise _unavailable()
    evidence = await one(db, """
        SELECT g.*,g.expires_at>clock_timestamp() AS current, s.kind,s.scene_order,
               b.state AS branch_state,b.holder,s.outline_id,s.state AS step_state,
               a.state AS attempt_state,a.result_code,
               r.dispatch_state,r.released_at,r.settled_at,r.calls,r.tokens,r.reserved_tokens,
               r.reserved_tokens-r.reserved_bytes AS cap,
               a.attempt_no=(SELECT max(x.attempt_no) FROM om_run_attempts x WHERE x.step_id=s.id)
                   AS last_attempt
        FROM om_run_attempts a
        JOIN om_run_steps s ON s.id=a.step_id
        JOIN om_run_branches b ON b.job_id=a.job_id AND b.owner_id=a.owner_id
        JOIN om_run_settlements r ON r.attempt_id=a.settlement_ref AND r.grant_id=b.grant_id
        JOIN om_runtime_jobs j ON j.job_id=a.job_id AND j.owner_id=a.owner_id
            AND j.grant_id=b.grant_id
        JOIN om_run_grants g ON g.id=r.grant_id
        JOIN om_runtime_owners o ON o.owner_id=a.owner_id
        CROSS JOIN om_runtime_control control
        JOIN users u ON u.id=a.owner_id AND u.kind='account'
        WHERE a.id=:attempt AND a.owner_id=:owner AND a.job_id=:job
          AND s.plan_revision=:plan AND s.kind IN ('content','actions','handout')
          AND (s.kind='handout')=(:branch='handout') AND b.branch=:branch
          AND a.epoch<=b.epoch AND g.id=:grant AND r.detached_at IS NULL
          AND r.dispatched_at IS NOT NULL AND :expires_at>clock_timestamp()
          AND (r.released_at IS NOT NULL OR (
              SELECT count(*) FROM om_run_slots slot WHERE slot.attempt_id=r.attempt_id
                AND slot.pool_id IN (control.provider_pool,control.deployment_pool,
                                     o.pool_id,j.course_pool)
          )=4)
          AND EXISTS (
              SELECT 1 FROM om_run_steps x JOIN om_run_artifacts p ON p.id=x.accepted_artifact
              WHERE x.owner_id=a.owner_id AND x.job_id=a.job_id AND x.plan_revision=:plan
                AND x.kind='outline' AND x.state='accepted' AND p.body IS NOT NULL
          )
          AND CAST(:prefix AS integer)=(
              SELECT count(*) FROM om_run_steps x
              JOIN om_run_artifacts p ON p.id=x.accepted_artifact
              WHERE x.owner_id=a.owner_id AND x.job_id=a.job_id AND x.plan_revision=:plan
                AND x.kind='assemble' AND x.state='accepted' AND p.body IS NOT NULL
                AND x.scene_order BETWEEN 1 AND CAST(:prefix AS integer)
          )
    """, attempt=permit.attempt, owner=job.user_id, job=job.id, plan=job.plan_revision,
        branch=branch, grant=permit.grant, expires_at=permit.expires_at, prefix=job.prefix_count)
    if evidence is None:
        raise _unavailable()
    code = evidence["result_code"]
    if code == "UNKNOWN_RESULT" and branch == "classroom":
        if evidence["attempt_state"] not in {"unknown", "failed"} or (
            evidence["dispatch_state"] not in {"unknown", "returned"}
        ):
            raise _unavailable()
    elif (
        code not in ({"OUTPUT_TRUNCATED"} if branch == "classroom"
                     else {"CORE_MAPPING", "OUTPUT_TRUNCATED"})
        or evidence["attempt_state"] != "failed" or evidence["dispatch_state"] != "returned"
        or evidence["settled_at"] is None or evidence["calls"] != 1
        or evidence["tokens"] is None or evidence["tokens"] > evidence["reserved_tokens"]
        or evidence["cap"] not in {4096, 8192}
    ):
        raise _unavailable()
    if not already_confirmed:
        if (
            not evidence["last_attempt"] or evidence["holder"] is not None
            or evidence["branch_state"] not in {"paused", "unknown"}
        ):
            raise _unavailable()
        order = job.prefix_count + 1
        if branch == "classroom":
            stage = {"scene-content": "content", "scene-actions": "actions"}.get(job.stage)
            matches = (
                job.state == "failed" and job.failure_code == code
                and evidence["kind"] == stage and evidence["scene_order"] == order
                and order <= len(outlines) and evidence["outline_id"] == outlines[order - 1]["id"]
            )
            if matches and stage == "actions":
                matches = await one(db, """
                    SELECT 1 FROM om_run_steps s JOIN om_run_artifacts p ON p.id=s.accepted_artifact
                    WHERE s.owner_id=:owner AND s.job_id=:job AND s.plan_revision=:plan
                      AND s.kind='content' AND s.scene_order=:scene AND s.state='accepted'
                      AND s.outline_id=:outline AND p.body IS NOT NULL
                """, owner=job.user_id, job=job.id, plan=job.plan_revision,
                    scene=order, outline=evidence["outline_id"]) is not None
        else:
            matches = data.get("status") == "failed" and data.get("error") == code
        if not matches or evidence["step_state"] != (
            "unknown" if code == "UNKNOWN_RESULT" else "paused"
        ):
            raise _unavailable()
    check_grant(permit.bounded_grant(evidence), tokens=0 if confirmed else 1)
    return output, permit


async def branch_output(
    db: AsyncSession, job: Job, branch: Branch, *, required: bool, confirmed: bool = True,
) -> tuple[CourseOutput | None, FutureOutputApproval | None]:
    """Resolve managed output without filling the original job's historical route."""
    from app.services.account_course_output import JOB_BINDINGS, account_branch_output

    if JOB_BINDINGS in job.progress:
        return await account_branch_output(db, job, branch), None
    data = job.progress if branch == "classroom" else job.progress.get("handout", {})
    if "generation_output_binding" not in job.progress and (
        CONFIRMATION in data or required
        or any(permit.job == job.id and permit.branch == branch for permit in approvals())
    ):
        return await future_output(db, job, branch, confirmed=confirmed)
    return approved_course_output(job.progress, required=required), None
