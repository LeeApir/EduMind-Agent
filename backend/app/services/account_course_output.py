"""Account-selected routes for managed classroom and handout branches."""

from dataclasses import asdict, replace
from os import getenv
from uuid import UUID

from app.core.config import ProviderSettings
from app.core.credential_crypto import CredentialFailure
from app.core.provider_target import ProviderTargetGuard, target_policy_from_environment
from app.services import account_model_settings as store
from app.services.account_chat_probe import AccountChatProbe
from app.services.openai_compatible import OpenAICompatibleAdapter
from app.services.account_dispatch_scope import (
    AccountDispatchBinding,
    check_permission,
    enabled_permission_bindings,
    freeze_binding,
    recheck_binding,
    required_resource,
    verified_capability,
)
from app.services.course_output import CourseOutput
from app.services.course_step_store import document_digest
from app.services.deepseek_responses import DeepSeekResponsesAdapter
from app.services.generation_output_policy import OutputCatalog, OutputProtocol
from app.services.provider_gateway import ProviderError, ProviderErrorCode, ProviderGateway

JOB_BINDINGS = "account_course_dispatch"


def enabled():
    return getenv("EDUMIND_ACCOUNT_DAILY_DISPATCH") == "1"


async def select_binding(db, owner, purpose):
    for permission in reversed(await store.items(db, owner, "permission")):
        if not any(
            binding["purpose"] == purpose for binding in enabled_permission_bindings(permission)
        ):
            continue
        try:
            return await freeze_binding(db, owner, purpose, permission["id"])
        except CredentialFailure:
            continue
    return None


async def new_bindings(db, owner):
    bindings = {}
    for purpose in ("classroom", "handout", "basic_quiz"):
        frozen = await select_binding(db, owner, purpose)
        if frozen is not None:
            bindings[purpose] = {**asdict(frozen), "owner": str(frozen.owner), "permission": str(frozen.permission)}
    if "classroom" not in bindings:
        raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True)
    return bindings


def get_binding(job, branch):
    raw = job.progress.get(JOB_BINDINGS, {}).get(branch)
    if not enabled() or raw is None or raw["owner"] != str(job.user_id) or raw["purpose"] != branch:
        raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True)
    return AccountDispatchBinding(job.user_id, branch, UUID(raw["permission"]), raw["version"])


async def account_branch_output(db, job, branch):
    return await bound_output(db, get_binding(job, branch))


async def bound_output(db, frozen):
    try:
        permission = await required_resource(db, frozen.owner, "permission", frozen.permission)
        if permission["version"] != frozen.version:
            raise CredentialFailure()
        binding = await check_permission(db, frozen.owner, frozen.purpose, permission)
        provider = await required_resource(db, frozen.owner, "provider", UUID(binding["provider_id"]))
        model = await required_resource(db, frozen.owner, "model", UUID(binding["model_resource_id"]))
        cap = verified_capability(provider, model, frozen.purpose)
        if cap is None:
            raise CredentialFailure()
    except CredentialFailure:
        raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True) from None
    context_limit = model["data"]["context_limit"]
    if context_limit is not None:
        context = min(cap.shared_context or context_limit, context_limit)
        if context <= cap.context_margin:
            raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True)
        cap = replace(cap, shared_context=context, input_window=min(cap.input_window, context))
    route = cap.route
    profile = CourseOutput(OutputCatalog([cap]), {route.protocol: route}, document_digest(binding),
                           deployment_cap=model["data"]["output_limit"])
    return profile


def responses_gateway(profile, base_url, key):
    route = next(iter(profile.routes.values()))
    settings = ProviderSettings(base_url=base_url, api_key=key, model=route.model)
    guard = ProviderTargetGuard(base_url, target_policy_from_environment())
    if route.protocol == OutputProtocol.CHAT:
        operation = AccountChatProbe(settings, guard, capability=profile.capability(route.protocol))
        return ProviderGateway(OpenAICompatibleAdapter(operation))
    return ProviderGateway(DeepSeekResponsesAdapter(settings, guard, output_route=route))


def wire_gateway(profile, route):
    return responses_gateway(profile, route.removesuffix("/responses").removesuffix("/chat/completions"), "wire-only")


async def account_reply(sessions, job, branch, request):
    return await account_send(sessions, get_binding(job, branch), job.course_id, request)


async def account_send(sessions, frozen, course, request):
    from app.services.account_learning_usage import begin_usage, finish_usage
    from app.services.provider_gateway import StructuredRequest

    structured = isinstance(request, StructuredRequest)
    plan = request.prompt.output_plan if structured else request.output_plan
    if plan is None:
        raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True)
    # Commit the attribution before touching the network. Existing managed
    # settlement remains the source of truth for uncertain sends and retries.
    async with sessions.begin() as db:
        try:
            binding = await recheck_binding(db, frozen)
        except CredentialFailure:
            raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True) from None
        admitted = await begin_usage(
            db, attempt=plan.attempt, owner=frozen.owner, course=course, binding=binding
        )
        if not admitted:
            # Existing unresolved evidence must stay unresolved, including on replay.
            raise ProviderError(ProviderErrorCode.TEMPORARILY_UNAVAILABLE)

    async with sessions.begin() as db:
        try:
            binding = await recheck_binding(db, frozen)
            profile = await bound_output(db, frozen)
            if profile.capability(plan.decision.capability.route.protocol) != plan.decision.capability:
                raise CredentialFailure()
            provider = await required_resource(db, frozen.owner, "provider", UUID(binding["provider_id"]))
            secret = store.unseal(frozen.owner, provider)
            try:
                key = secret["api_key"]
                if set(secret) != {"api_key"} or any(not 33 <= ord(char) <= 126 for char in key):
                    raise CredentialFailure()
                gateway = responses_gateway(profile, binding["base_url"], key)
            finally:
                secret.clear()
        except CredentialFailure:
            raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True) from None
        try:
            answer = await (
                gateway.generate_structured(request, retry_safe=False) if structured
                else gateway.generate_text(request, retry_safe=False)
            )
        except ProviderError as error:
            await finish_usage(db, attempt=plan.attempt, provider=provider["data"],
                               model=binding["model_id"], usage=error.usage)
            await db.commit()
            raise
        await finish_usage(db, attempt=plan.attempt, provider=provider["data"],
                           model=binding["model_id"], usage=answer.usage)
    return answer


async def published_course_binding(db, *, owner, course, purpose):
    from sqlalchemy import select

    from app.models.course_generation_job import CourseGenerationJob

    job = await db.scalar(select(CourseGenerationJob).where(
        CourseGenerationJob.user_id == owner, CourseGenerationJob.published_course_id == course,
    ))
    if job is None:
        raise ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True)
    return get_binding(job, purpose)


async def rebind_candidate(db, job, branch, *, lock=False):
    from app.core.product_mode import course_generation_enabled
    from app.services.account_dispatch_scope import scope_binding
    from app.services.course_step_store import one

    if (not course_generation_enabled() or not enabled()
            or job.scheduler_version != 2 or job.handout_scheduler_version != 2
            or job.class_policy != "step" or job.handout_policy != "step"):
        return None
    progress = job.progress
    handout = progress.get("handout", {})
    if branch == "classroom":
        if (job.state != "failed" or job.published_course_id is not None
                or progress.get("request_pending") or progress.get("retry_after")
                or progress.get("resume_blocker", "missing") is not None
                or progress.get("task_engine_mode") or progress.get("auto_procedural_skill")
                or job.failure_code not in {"INTERRUPTED", "GENERATION_FAILED", "GENERATION_TIMEOUT",
                                            "TRIAL_AUTHORIZATION_UNAVAILABLE"}):
            return None
        plan = progress.get("plan")
        if (progress.get("scenes_completed", 0) != job.prefix_count
                or len(progress.get("scenes", [])) != job.prefix_count
                or (job.prefix_count and not plan)
                or (plan and (plan.get("issues") or job.prefix_count > len(plan.get("outlines", []))))):
            return None
    elif (handout.get("status") != "failed" or handout.get("pending")
          or handout.get("retry_allowed") is not True or handout.get("retry_after")
          or handout.get("retry_blocker") not in (None, "TRIAL_AUTHORIZATION_UNAVAILABLE")
          or handout.get("error") not in {"INTERRUPTED", "GENERATION_FAILED", "GENERATION_TIMEOUT",
                                         "TRIAL_AUTHORIZATION_UNAVAILABLE"}):
        return None
    if branch in progress.get(JOB_BINDINGS, {}):
        return None
    try:
        target = await scope_binding(db, job.user_id, branch)
    except CredentialFailure:
        return None
    if target["state"] != "available":
        return None
    pause = await store.get(db, job.user_id, "budget", UUID(int=0))
    if pause and pause["data"]["paused"]:
        return None
    lock_clause = "FOR UPDATE OF b,g" if lock else ""
    return await one(db, f"""
        SELECT b.grant_id FROM om_run_branches b
        JOIN om_run_grants g ON g.id=b.grant_id
        WHERE b.owner_id=:owner AND b.job_id=:job AND b.branch=:branch AND b.state='paused'
          AND b.holder IS NULL AND NOT g.revoked AND g.authorization_kind='trial'
          AND g.expires_at<=clock_timestamp() AND NOT EXISTS (
            SELECT 1 FROM om_run_steps s WHERE s.owner_id=b.owner_id AND s.job_id=b.job_id
              AND (s.kind='handout')=(b.branch='handout')
              AND (s.state IN ('running','unknown','retry_wait') OR s.next_at>clock_timestamp())
          ) AND NOT EXISTS (
            SELECT 1 FROM om_run_branches other JOIN om_run_grants old ON old.id=other.grant_id
            WHERE other.owner_id=b.owner_id AND other.job_id=b.job_id AND old.revoked
          ) AND NOT EXISTS (
            SELECT 1 FROM om_run_settlements pending
            WHERE pending.grant_id=g.id AND (pending.settled_at IS NULL OR pending.dispatch_state='unknown')
          ) AND NOT EXISTS (
            SELECT 1 FROM om_run_attempts a LEFT JOIN om_run_settlements r ON r.attempt_id=a.settlement_ref
            WHERE a.owner_id=b.owner_id AND a.job_id=b.job_id AND
              (a.state IN ('reserved','dispatching','unknown') OR
               (r.attempt_id IS NOT NULL AND (r.settled_at IS NULL OR r.dispatch_state='unknown')))
          ) AND NOT EXISTS (
            SELECT 1 FROM om_run_branches running WHERE running.owner_id=b.owner_id
              AND running.job_id=b.job_id AND running.state IN ('queued','running','unknown')
          )
        {lock_clause}
    """, owner=job.user_id, job=job.id, branch=branch)


async def rebind_paused(db, job, branch, permission_id):
    """Only an explicit resume can replace a stopped branch's future authority."""
    from uuid import uuid4

    from app.core.auth import AuthFailure
    from app.services.course_step_store import query

    def unavailable():
        return AuthFailure(409, "OM_RESUME_UNAVAILABLE", "Course generation cannot resume.")

    if await rebind_candidate(db, job, branch, lock=True) is None:
        raise unavailable()
    try:
        binding = await freeze_binding(db, job.user_id, branch, permission_id)
        profile = await bound_output(db, binding)
    except (CredentialFailure, ProviderError):
        raise unavailable() from None
    new_grant = uuid4()
    await query(db, """
        INSERT INTO om_run_grants(id,expires_at,authorization_kind)
        VALUES (:grant,'infinity','product')
    """, grant=new_grant)
    await query(db, """
        UPDATE om_run_branches SET grant_id=:grant WHERE owner_id=:owner AND job_id=:job AND branch=:branch
    """, grant=new_grant, owner=job.user_id, job=job.id, branch=branch)
    await query(db, """
        UPDATE om_runtime_jobs SET grant_id=:grant WHERE owner_id=:owner AND job_id=:job
    """, grant=new_grant, owner=job.user_id, job=job.id)
    bindings = {**job.progress.get(JOB_BINDINGS, {}), branch: {
        **asdict(binding), "owner": str(job.user_id), "permission": str(binding.permission),
    }}
    job.progress = {**job.progress, JOB_BINDINGS: bindings,
                    "generation_output_binding": profile.binding}
    if branch == "classroom" and job.failure_code == "TRIAL_AUTHORIZATION_UNAVAILABLE":
        job.failure_code = "INTERRUPTED"
    await db.flush()
    await db.refresh(job, attribute_names=["updated_at"])
