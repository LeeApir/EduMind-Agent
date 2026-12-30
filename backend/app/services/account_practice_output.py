"""Bind newly admitted practice commands to a current account route."""

from contextvars import ContextVar

from app.core.credential_crypto import CredentialFailure
from app.services.account_course_output import bound_output, enabled, select_binding, wire_gateway
from app.services.account_dispatch_scope import AccountDispatchBinding, recheck_binding
from app.services.course_output import INPUT_PROFILE, _count
from app.services.course_step_settlement import GrantUnavailable
from app.services.course_step_store import one, query
from app.services.free_course_snapshots import SnapshotError
from app.services.provider_gateway import ProviderError


evaluation_online: ContextVar[bool] = ContextVar("evaluation_online", default=True)


async def allow_evaluation_signal(db):
    if enabled() and evaluation_online.get():
        await query(db, "SELECT set_config('edumind.account_evaluation', 'on', true)")


async def require_current(db, owner, purpose):
    if (binding := await select_binding(db, owner, purpose)) is None:
        raise SnapshotError("GENERATION_DISABLED")
    return binding


async def bind_practice(db, owner, purpose, job):
    binding = await require_current(db, owner, purpose)
    await query(db, """
        INSERT INTO account_practice_bindings(owner_id,purpose,job_id,permission_id,permission_version)
        VALUES (:owner,:purpose,:job,:permission,:version)
    """, owner=owner, purpose=purpose, job=job, permission=binding.permission, version=binding.version)


async def practice_binding(db, owner, purpose, job):
    row = await one(db, """
        SELECT permission_id,permission_version FROM account_practice_bindings
        WHERE owner_id=:owner AND purpose=:purpose AND job_id=:job
    """, owner=owner, purpose=purpose, job=job)
    if row is None:
        raise GrantUnavailable("CAPABILITY_UNAVAILABLE")
    binding = AccountDispatchBinding(owner, purpose, row["permission_id"], row["permission_version"])
    try:
        await recheck_binding(db, binding)
    except CredentialFailure:
        raise GrantUnavailable("CAPABILITY_UNAVAILABLE") from None
    return binding


async def practice_output(db, binding):
    from app.services.practice_output import PracticeOutput

    try:
        profile = await bound_output(db, binding)
    except ProviderError:
        raise GrantUnavailable("CAPABILITY_UNAVAILABLE") from None
    route = next(iter(profile.routes.values()))
    return PracticeOutput(lambda: wire_gateway(profile, route.endpoint), profile.catalog,
                          INPUT_PROFILE, _count, profile.deployment_cap)


def job_filter(selection):
    excludes_account = "" if enabled() else "NOT "
    return f"""({selection}) AND {excludes_account}EXISTS (
        SELECT 1 FROM account_practice_bindings p
        WHERE p.job_id=j.id AND p.owner_id=j.owner_id
    )"""
