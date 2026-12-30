"""Freeze and recheck explicitly approved owner bindings independently of browser sessions."""

from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from uuid import UUID

from app.core.credential_crypto import CredentialFailure
from app.services import account_model_settings as store
from app.services.course_output import load_course_output
from app.services.generation_dispatch import output_endpoint
from app.services.generation_output_policy import OutputProtocol, OutputUnavailable
from app.services.provider_gateway import ProviderError

PURPOSES = ("classroom", "handout", "basic_quiz", "explanation", "variant",
            "personalized", "evaluation")
SINGLETON = UUID(int=0)


async def required_resource(db, owner, kind, ident):
    row = await store.get(db, owner, kind, ident)
    if row is None:
        raise CredentialFailure("NOT_FOUND")
    return row


async def routing(db, owner):
    row = await store.get(db, owner, "routing", SINGLETON)
    return (row["data"], row["version"]) if row else (
        {"default_model_id": None, "overrides": dict.fromkeys(PURPOSES)}, 1
    )


SCOPE_CATEGORIES = {
    "classroom": ["learning_goal", "classroom_material"],
    "handout": ["classroom_material"],
    "basic_quiz": ["classroom_material", "candidate_questions"],
    "explanation": ["question_feedback"],
    "variant": ["question_feedback", "candidate_questions"],
    "personalized": ["learning_goal", "candidate_questions"],
    "evaluation": ["profile_evidence", "content_for_review"],
}


def resolve_model(config, purpose):
    return config["overrides"][purpose] or config["default_model_id"]


def verified_capability(provider, model, purpose):
    conf = provider["data"]
    protocol = {"responses": OutputProtocol.RESPONSES, "chat_completions": OutputProtocol.CHAT}.get(
        conf["protocol"]
    )
    if protocol is None:
        return None
    suffix = "/responses" if protocol == OutputProtocol.RESPONSES else "/chat/completions"
    try:
        output = load_course_output("EDUMIND_ACCOUNT_OUTPUT_CAPABILITIES", account_catalog=True)
        if output is None:
            return None
        capability = output.catalog.matching_channel(
            provider=conf["provider_type"], endpoint=output_endpoint(conf["base_url"], suffix),
            model=model["data"]["model_id"], protocol=protocol, today=datetime.now(UTC).date(),
        )
        preferences = model["data"]["capability_preferences"]
        if purpose != "handout" and (
            "json_schema" not in capability.structured_modes or preferences.get("structured_output") is False
        ):
            return None
        if purpose == "handout" and preferences.get("text") is False:
            return None
        return capability
    except (ProviderError, OutputUnavailable, ValueError):
        return None


async def scope_binding(db, owner, purpose):
    config, _ = await routing(db, owner)
    ident = resolve_model(config, purpose)
    if ident is None:
        return {"state": "not_configured", "purpose": purpose}
    model = await required_resource(db, owner, "model", UUID(ident))
    provider = await required_resource(db, owner, "provider", UUID(model["data"]["provider_id"]))
    view = {"purpose": purpose, "provider_id": str(provider["id"]),
            "provider_config_version": provider["version"], "base_url": provider["data"]["base_url"],
            "protocol": provider["data"]["protocol"], "model_id": model["data"]["model_id"],
            "model_resource_id": ident, "model_config_version": model["version"],
            "data_categories": SCOPE_CATEGORIES[purpose]}
    if provider["envelope"] is None:
        return {**view, "state": "credential_missing"}
    capability = verified_capability(provider, model, purpose)
    if capability is None:
        return {**view, "state": "capability_unavailable"}
    return {**view, "state": "available", "capability_version": capability.version,
            "capability_expires_at": datetime.combine(
                capability.expires_on + timedelta(days=1), time.min, tzinfo=UTC).isoformat(),
            "routing_epoch": config.get("epochs", {}).get(purpose, 1),
            "credential_version": provider["credential_version"]}


@dataclass(frozen=True, slots=True)
class AccountDispatchBinding:
    owner: UUID
    purpose: str
    permission: UUID
    version: int


async def freeze_binding(db, owner: UUID, purpose: str, permission_id: UUID) -> AccountDispatchBinding:
    if purpose not in PURPOSES:
        raise CredentialFailure("CONSENT_REQUIRED")
    await require_send_account(db, owner)
    permission = await required_resource(db, owner, "permission", permission_id)
    await check_permission(db, owner, purpose, permission)
    return AccountDispatchBinding(owner, purpose, permission_id, permission["version"])


async def require_send_account(db, owner):
    if not await store.lock_account(db, owner):
        raise CredentialFailure("NOT_FOUND")
    budget = await store.get(db, owner, "budget", SINGLETON)
    if budget is not None and budget["data"]["paused"]:
        raise CredentialFailure("FEATURE_UNAVAILABLE")


def enabled_permission_bindings(permission):
    data = permission["data"]
    if data["revoked"]:
        return []
    disabled = set(data.get("disabled_purposes", ()))
    return [binding for binding in data["bindings"] if binding["purpose"] not in disabled]


async def check_permission(db, owner, purpose, permission):
    saved = next((binding for binding in enabled_permission_bindings(permission)
                  if binding["purpose"] == purpose), None)
    if saved is None:
        raise CredentialFailure("CONSENT_REQUIRED")
    current = await scope_binding(db, owner, purpose)
    if current != saved:
        raise CredentialFailure("CONSENT_REQUIRED")
    return current


async def recheck_binding(db, frozen: AccountDispatchBinding):
    """Caller owns the transaction and keeps its lock through the send boundary."""
    await require_send_account(db, frozen.owner)
    permission = await required_resource(db, frozen.owner, "permission", frozen.permission)
    if permission["version"] != frozen.version:
        raise CredentialFailure("CONSENT_REQUIRED")
    return await check_permission(db, frozen.owner, frozen.purpose, permission)
