"""Account-local settings metadata. Saving configuration never contacts a provider."""

from datetime import UTC, datetime, timedelta
from os import getenv
from typing import Annotated, Literal
from zoneinfo import ZoneInfo
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, Response
from fastapi.responses import JSONResponse
from pydantic import Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.provider_connections import CACHE_HEADERS, ProviderRoute, ProviderSecret, StrictInput
from app.core.auth import AuthenticatedSession, require_account
from app.core.credential_crypto import CredentialFailure
from app.core.product_mode import catalog_only
from app.services.course_step_store import document_digest, one, query
from app.core.database import database_session_factory
from app.services import account_model_settings as store
from app.services.account_dispatch_scope import (
    PURPOSES, SINGLETON, enabled_permission_bindings, resolve_model, routing, scope_binding,
)

router = APIRouter(prefix="/api/settings", tags=["Account settings"], route_class=ProviderRoute)
Account = Annotated[AuthenticatedSession, Depends(require_account)]
Sessions = Annotated[async_sessionmaker[AsyncSession], Depends(database_session_factory)]
Match = Annotated[str | None, Header(alias="If-Match", max_length=80)]
Purpose = Literal["classroom", "handout", "basic_quiz", "explanation", "variant",
                  "personalized", "evaluation"]
NAME = Annotated[str, Field(min_length=1, max_length=80)]
ProviderType = Literal["openai_compatible", "deepseek", "ollama", "anthropic", "gemini", "spark"]
Protocol = Literal["responses", "chat_completions", "anthropic_messages", "gemini_generate_content", "spark"]
Identifier = Annotated[UUID, Field(strict=False)]
ModelName = Annotated[str, Field(min_length=1, max_length=160, pattern=r"^[^\s\x00-\x1f\x7f]+$")]
Limit = Annotated[int, Field(ge=1, le=10_000_000)]
Url = Annotated[str, Field(min_length=1, max_length=500)]
Timeout = Annotated[int, Field(ge=1000, le=120000)]


class ProviderCreate(StrictInput):
    display_name: NAME
    provider_type: ProviderType
    base_url: Url
    protocol: Protocol
    timeout_ms: Timeout
    secret: ProviderSecret | None = Field(default=None, repr=False)


class MetadataPatch(StrictInput):
    @model_validator(mode="after")
    def validate_patch(self):
        if not self.model_fields_set or any(
            getattr(self, field) is None for field in self.model_fields_set
            if field not in {"secret", "context_limit", "output_limit", "home_view", "locale"}
        ):
            raise ValueError("Invalid patch")
        return self


class ProviderPatch(MetadataPatch):
    display_name: NAME | None = None
    provider_type: ProviderType | None = None
    base_url: Url | None = None
    protocol: Protocol | None = None
    timeout_ms: Timeout | None = None
    secret: ProviderSecret | None = Field(default=None, repr=False)


class ModelCreate(StrictInput):
    provider_id: Identifier
    model_id: ModelName
    display_name: NAME
    context_limit: Limit | None = None
    output_limit: Limit | None = None
    capability_preferences: dict[str, bool] = Field(default_factory=dict, max_length=16)


class ModelPatch(MetadataPatch):
    provider_id: Identifier | None = None
    model_id: ModelName | None = None
    display_name: NAME | None = None
    context_limit: Limit | None = None
    output_limit: Limit | None = None
    capability_preferences: dict[str, bool] | None = Field(default=None, max_length=16)


class Routing(StrictInput):
    default_model_id: Identifier | None
    overrides: dict[Purpose, Identifier | None]

    @model_validator(mode="after")
    def all_purposes(self):
        if self.overrides.keys() != set(PURPOSES):
            raise ValueError("All seven purposes are required")
        return self


class GeneralPatch(MetadataPatch):
    home_view: Literal["recent", "shared"] | None = None
    locale: Literal["zh-CN"] | None = None


class SettingsError(Exception):
    def __init__(self, status: int, code: str, **fields):
        self.status = status
        self.body = {"code": code, **fields}


class SettingsRoute(ProviderRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def safe(request):
            try:
                return await handler(request)
            except SettingsError as error:
                return JSONResponse(error.body, status_code=error.status, headers=CACHE_HEADERS)

        return safe


router.route_class = SettingsRoute


def etag(kind, version):
    return f'"{kind}-{version}"'


def check_version(match, kind, version):
    if match is None:
        raise SettingsError(428, "PRECONDITION_REQUIRED")
    if match != etag(kind, version):
        raise SettingsError(412, "PRECONDITION_FAILED")


async def lock(db, owner):
    if not await store.lock_account(db, owner):
        raise CredentialFailure("NOT_FOUND")


async def require(db, owner, kind, ident):
    row = await store.get(db, owner, kind, ident)
    if row is None:
        raise CredentialFailure("NOT_FOUND")
    return row


def view(row):
    data = {**row["data"], "id": row["id"], "config_version": row["version"]}
    if row["kind"] == "provider":
        data["credential_state"] = "configured" if row["envelope"] is not None else "missing"
    else:
        data["effective_capabilities"] = []
    return data


async def save_provider(db, owner, ident, previous, payload):
    data = {**(previous["data"] if previous else {}),
            **payload.model_dump(exclude_unset=previous is not None, exclude={"secret"})}
    data["base_url"] = store.normalize_base_url(data["base_url"])
    changed_target = previous is not None and any(
        previous["data"][field] != data[field] for field in store.TARGET_FIELDS
    )
    generation = previous["credential_version"] if previous else 0
    envelope = previous["envelope"] if previous else None
    if changed_target or "secret" in payload.model_fields_set:
        generation += 1
        envelope = None
        if payload.secret is not None:
            values = payload.secret.values()
            try:
                envelope = store.seal(owner, ident, data, generation, values)
            finally:
                values.clear()
    return await store.save(db, owner, "provider", ident, previous["version"] + 1 if previous else 1,
                            data, credential_version=generation, envelope=envelope)


@router.get("/providers")
async def providers(current: Account, sessions: Sessions):
    async with sessions() as db:
        return {"items": [view(row) for row in await store.items(db, current.user.id, "provider")]}


@router.post("/providers", status_code=201)
async def create_provider(payload: ProviderCreate, response: Response, current: Account, sessions: Sessions):
    owner = current.user.id
    async with sessions.begin() as db:
        await lock(db, owner)
        row = await save_provider(db, owner, uuid4(), None, payload)
    response.headers["ETag"] = etag("provider", row["version"])
    return view(row)


@router.get("/providers/{ident}")
async def get_provider(ident: UUID, response: Response, current: Account, sessions: Sessions):
    async with sessions() as db:
        row = await require(db, current.user.id, "provider", ident)
    response.headers["ETag"] = etag("provider", row["version"])
    return view(row)


@router.patch("/providers/{ident}")
async def patch_provider(ident: UUID, payload: ProviderPatch, response: Response, current: Account,
                         sessions: Sessions, if_match: Match = None):
    owner = current.user.id
    async with sessions.begin() as db:
        await lock(db, owner)
        previous = await require(db, owner, "provider", ident)
        check_version(if_match, "provider", previous["version"])
        row = await save_provider(db, owner, ident, previous, payload)
    response.headers["ETag"] = etag("provider", row["version"])
    return view(row)


@router.delete("/providers/{ident}", status_code=204)
async def delete_provider(ident: UUID, current: Account, sessions: Sessions, if_match: Match = None):
    owner = current.user.id
    async with sessions.begin() as db:
        await lock(db, owner)
        row = await require(db, owner, "provider", ident)
        check_version(if_match, "provider", row["version"])
        refs = [{"kind": "model", "id": str(model["id"])} for model in await store.items(db, owner, "model")
                if model["data"]["provider_id"] == str(ident)]
        if refs:
            raise SettingsError(409, "RESOURCE_IN_USE", references=refs)
        await store.remove(db, owner, "provider", ident)


async def save_model(db, owner, ident, previous, payload):
    data = {**(previous["data"] if previous else {}),
            **payload.model_dump(mode="json", exclude_unset=previous is not None)}
    await require(db, owner, "provider", UUID(data["provider_id"]))
    if data["context_limit"] and data["output_limit"] and data["output_limit"] > data["context_limit"]:
        raise CredentialFailure("VALIDATION_ERROR")
    return await store.save(db, owner, "model", ident, previous["version"] + 1 if previous else 1, data)


@router.get("/models")
async def models(current: Account, sessions: Sessions):
    async with sessions() as db:
        return {"items": [view(row) for row in await store.items(db, current.user.id, "model")]}


@router.post("/models", status_code=201)
async def create_model(payload: ModelCreate, response: Response, current: Account, sessions: Sessions):
    owner = current.user.id
    async with sessions.begin() as db:
        await lock(db, owner)
        row = await save_model(db, owner, uuid4(), None, payload)
    response.headers["ETag"] = etag("model", row["version"])
    return view(row)


@router.get("/models/{ident}")
async def get_model(ident: UUID, response: Response, current: Account, sessions: Sessions):
    async with sessions() as db:
        row = await require(db, current.user.id, "model", ident)
    response.headers["ETag"] = etag("model", row["version"])
    return view(row)


@router.patch("/models/{ident}")
async def patch_model(ident: UUID, payload: ModelPatch, response: Response, current: Account,
                      sessions: Sessions, if_match: Match = None):
    owner = current.user.id
    async with sessions.begin() as db:
        await lock(db, owner)
        previous = await require(db, owner, "model", ident)
        check_version(if_match, "model", previous["version"])
        row = await save_model(db, owner, ident, previous, payload)
    response.headers["ETag"] = etag("model", row["version"])
    return view(row)


@router.delete("/models/{ident}", status_code=204)
async def delete_model(ident: UUID, current: Account, sessions: Sessions, if_match: Match = None):
    owner = current.user.id
    async with sessions.begin() as db:
        await lock(db, owner)
        row = await require(db, owner, "model", ident)
        check_version(if_match, "model", row["version"])
        config, _ = await routing(db, owner)
        refs = [{"kind": "routing", "purpose": purpose} for purpose, assigned in
                {"default": config["default_model_id"], **config["overrides"]}.items()
                if assigned == str(ident)]
        if refs:
            raise SettingsError(409, "RESOURCE_IN_USE", references=refs)
        await store.remove(db, owner, "model", ident)


async def routing_view(db, owner, config):
    permissions = await store.items(db, owner, "permission")
    effective = {}
    for purpose, override in config["overrides"].items():
        ident = resolve_model(config, purpose)
        binding = await scope_binding(db, owner, purpose)
        state = binding["state"]
        if state == "available":
            authorized = any(binding in enabled_permission_bindings(row) for row in permissions)
            state = "authorized" if authorized else "authorization_required"
        effective[purpose] = {"inherited": override is None, "resolved_model_id": ident, "state": state}
    return {"default_model_id": config["default_model_id"], "overrides": config["overrides"],
            "effective": effective}


@router.get("/model-routing")
async def get_routing(response: Response, current: Account, sessions: Sessions):
    async with sessions() as db:
        config, version = await routing(db, current.user.id)
        result = await routing_view(db, current.user.id, config)
    response.headers["ETag"] = etag("routing", version)
    return result


@router.put("/model-routing")
async def put_routing(payload: Routing, response: Response, current: Account, sessions: Sessions,
                      if_match: Match = None):
    owner = current.user.id
    async with sessions.begin() as db:
        await lock(db, owner)
        previous, version = await routing(db, owner)
        check_version(if_match, "routing", version)
        for ident in set(payload.overrides.values()) | {payload.default_model_id}:
            if ident is not None:
                await require(db, owner, "model", ident)
        config = payload.model_dump(mode="json")
        config["epochs"] = {purpose: previous.get("epochs", {}).get(purpose, 1)
                            + (resolve_model(previous, purpose) != resolve_model(config, purpose))
                            for purpose in PURPOSES}
        await store.save(db, owner, "routing", SINGLETON, version + 1, config)
        result = await routing_view(db, owner, config)
    response.headers["ETag"] = etag("routing", version + 1)
    return result


def general(row):
    return (row["data"], row["version"]) if row else ({"home_view": None, "locale": None}, 1)


@router.get("/general")
async def get_general(response: Response, current: Account, sessions: Sessions):
    async with sessions() as db:
        data, version = general(await store.get(db, current.user.id, "general", SINGLETON))
    response.headers["ETag"] = etag("general", version)
    return data


@router.patch("/general")
async def patch_general(payload: GeneralPatch, response: Response, current: Account,
                        sessions: Sessions, if_match: Match = None):
    owner = current.user.id
    async with sessions.begin() as db:
        await lock(db, owner)
        data, version = general(await store.get(db, owner, "general", SINGLETON))
        check_version(if_match, "general", version)
        data.update(payload.model_dump(exclude_unset=True))
        await store.save(db, owner, "general", SINGLETON, version + 1, data)
    response.headers["ETag"] = etag("general", version + 1)
    return data


class CurrencyLimit(StrictInput):
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    reminder_amount_micros: int | None = Field(default=None, ge=1, le=2**53 - 1)


class BudgetPatch(StrictInput):
    paused: bool | None = None
    limits: list[CurrencyLimit] = Field(default_factory=list, max_length=40)

    @model_validator(mode="after")
    def valid_changes(self):
        if (not self.model_fields_set or ("paused" in self.model_fields_set and self.paused is None)
                or len({limit.currency for limit in self.limits}) != len(self.limits)):
            raise ValueError("Invalid budget changes")
        return self


def budget(row):
    return (row["data"], row["version"]) if row else ({"paused": False, "limits": []}, 1)


@router.get("/budget")
async def get_budget(response: Response, current: Account, sessions: Sessions):
    async with sessions() as db:
        data, version = budget(await store.get(db, current.user.id, "budget", SINGLETON))
    response.headers["ETag"] = etag("budget", version)
    return data


@router.patch("/budget")
async def patch_budget(payload: BudgetPatch, response: Response, current: Account,
                       sessions: Sessions, if_match: Match = None):
    owner = current.user.id
    async with sessions.begin() as db:
        await lock(db, owner)
        data, version = budget(await store.get(db, owner, "budget", SINGLETON))
        check_version(if_match, "budget", version)
        limits = {limit["currency"]: limit for limit in data["limits"]}
        for change in payload.limits:
            limit = limits.setdefault(change.currency, {"currency": change.currency, "reminder_amount_micros": None})
            limit.update(change.model_dump(exclude_unset=True))
        data["limits"] = [limits[currency] for currency in sorted(limits)]
        if payload.paused is not None:
            data["paused"] = payload.paused
        await store.save(db, owner, "budget", SINGLETON, version + 1, data)
    response.headers["ETag"] = etag("budget", version + 1)
    return data


legacy_router = APIRouter(route_class=SettingsRoute, tags=["Retired settings"])


@legacy_router.post("/api/providers/connections", status_code=410, operation_id="createProviderConnection")
@legacy_router.patch("/api/providers/connections/{connection_id}", status_code=410, operation_id="updateProviderConnection")
@legacy_router.post("/api/providers/connections/{connection_id}/temporary-credentials", status_code=410, operation_id="provideTemporaryCredential")
@legacy_router.post("/api/providers/connections/{connection_id}/test", status_code=410, operation_id="testProviderConnection")
@legacy_router.post("/api/providers/connections/{connection_id}/models/refresh", status_code=410, operation_id="refreshProviderModels")
@legacy_router.put("/api/model-preferences/{task_profile}", status_code=410, operation_id="setModelPreference")
async def retired_settings(_current: Account):
    raise SettingsError(410, "LEGACY_SETTINGS_RETIRED")


class ProbeConsent(StrictInput):
    accepted: Literal[True]
    config_version: int = Field(ge=1)
    model_id: ModelName
    data_categories: list[Literal["probe"]] = Field(min_length=1, max_length=1)


class ProbeRequest(StrictInput):
    operation_id: Identifier
    consent: ProbeConsent


def probe_worker_available():
    return getenv("EDUMIND_ACCOUNT_WORKER_READY") == "1"


def can_probe(row, settings, consent):
    if catalog_only() or getenv("EDUMIND_ACCOUNT_PROBES_STOPPED") == "1" or settings["paused"]:
        raise SettingsError(409, "FEATURE_UNAVAILABLE")
    if row["version"] != consent.config_version:
        raise SettingsError(409, "CONFIG_STALE")
    if row["data"]["protocol"] not in {"responses", "chat_completions"} or row["data"]["provider_type"] not in {"openai_compatible", "deepseek"}:
        raise SettingsError(422, "CAPABILITY_UNAVAILABLE")
    if row["envelope"] is None:
        raise SettingsError(409, "CREDENTIAL_MISSING")


async def receipt(db, owner, operation_id):
    return await one(db, """
        SELECT * FROM account_provider_probes WHERE owner_id=:owner AND operation_id=:operation
    """, owner=owner, operation=operation_id)


def receipt_view(row):
    result = {"operation_id": row["operation_id"], "state": row["state"],
              "learning_dispatch_authorized": False}
    if row["estimated_cost_micros"] is None:
        result["cost_state"] = "price_unknown"
    if row["state"] == "succeeded":
        result["capabilities_verified"] = ["text"]
    return result


@router.get("/providers/{ident}/test/{operation_id}")
async def get_probe(ident: UUID, operation_id: UUID, current: Account, sessions: Sessions):
    async with sessions() as db:
        row = await receipt(db, current.user.id, operation_id)
    if row is None or row["provider_id"] != ident:
        raise CredentialFailure("NOT_FOUND")
    return receipt_view(row)


@router.post("/providers/{ident}/test")
async def create_probe(ident: UUID, payload: ProbeRequest, current: Account, sessions: Sessions):
    owner = current.user.id
    operation = payload.operation_id
    digest = document_digest([str(ident), payload.consent.model_dump(mode="json")])
    async with sessions.begin() as db:
        await lock(db, owner)
        prior = await receipt(db, owner, operation)
        if prior is not None:
            if prior["digest"] != digest:
                raise SettingsError(409, "OPERATION_CONFLICT")
            return receipt_view(prior)
        row = await require(db, owner, "provider", ident)
        settings, _ = budget(await store.get(db, owner, "budget", SINGLETON))
        can_probe(row, settings, payload.consent)
        if await one(db, """
            SELECT operation_id FROM account_provider_probes
            WHERE owner_id=:owner AND provider_id=:provider AND model_id=:model AND state='unknown'
            ORDER BY created_at LIMIT 1
        """, owner=owner, provider=ident, model=payload.consent.model_id):
            raise SettingsError(409, "PROBE_UNRESOLVED")
        if not probe_worker_available():
            raise SettingsError(409, "GENERATION_DISABLED")
        queued = await one(db, """
            INSERT INTO account_provider_probes(owner_id,operation_id,provider_id,model_id,digest,state,queued_version)
            VALUES(:owner,:operation,:provider,:model,:digest,'unknown',:version) RETURNING *
        """, owner=owner, operation=operation, provider=ident, model=payload.consent.model_id,
            digest=digest, version=payload.consent.config_version)

    return receipt_view(queued)


@router.get("/usage")
async def get_usage(current: Account, sessions: Sessions,
                    month: Annotated[str | None, Field(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")] = None):
    zone = ZoneInfo("Asia/Shanghai")
    month = month or datetime.now(zone).strftime("%Y-%m")
    try:
        start = datetime.fromisoformat(month + "-01").replace(tzinfo=zone)
        end_of_year = start.replace(year=start.year + 1, month=1)
    except (ValueError, OverflowError):
        raise CredentialFailure("VALIDATION_ERROR") from None
    async with sessions() as db:
        daily = (await query(db, """
            WITH usage AS (
                SELECT created_at, provider_id, model_id, prompt_tokens, completion_tokens,
                       estimate_currency, estimated_cost_micros, NULL::uuid AS course_id,
                       NULL::text AS title, NULL::text AS purpose, 0 AS estimated
                FROM account_provider_probes WHERE owner_id=:owner AND queued_version IS NULL
                  AND attempted IS DISTINCT FROM false
                UNION ALL
                SELECT receipt.dispatched_at, u.provider_id, u.model_id, u.prompt_tokens, u.completion_tokens,
                       u.estimate_currency, u.estimated_cost_micros, course.id,
                       coalesce(course.om_classroom->>'title', course.original_goal),
                       u.purpose, 0
                FROM account_learning_usage u
                JOIN om_run_settlements receipt ON receipt.attempt_id=u.attempt_id
                LEFT JOIN free_courses course ON course.id=u.course_id AND course.user_id=u.owner_id
                WHERE u.owner_id=:owner AND receipt.dispatched_at IS NOT NULL
                  AND receipt.calls IS DISTINCT FROM 0
            )
            SELECT (created_at AT TIME ZONE 'Asia/Shanghai')::date AS date, count(*) AS total_calls,
                   sum(estimated) AS estimated_calls, coalesce(sum(prompt_tokens),0) AS prompt_tokens,
                   coalesce(sum(completion_tokens),0) AS completion_tokens,
                   count(*) FILTER (WHERE estimated_cost_micros IS NULL) AS unpriced_calls,
                   sum(estimated_cost_micros) AS estimated_cost_micros, estimate_currency,
                   provider_id, model_id, course_id, title, purpose
            FROM usage
            WHERE created_at>=:year_start AND created_at<:year_end
            GROUP BY 1, provider_id, model_id, estimate_currency, course_id, title, purpose
            ORDER BY 1, provider_id, model_id, course_id, purpose
        """, owner=current.user.id, year_start=start.replace(month=1), year_end=end_of_year)).mappings()
        counts = {"total_calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
                  "total_tokens": 0, "estimated_calls": 0}
        totals, by_day, by_model, by_course, estimates = counts.copy(), {}, {}, {}, {}
        unpriced = 0
        for row in daily:
            day = row["date"].isoformat()
            values = {name: row[name] for name in counts if name != "total_tokens"}
            values["total_tokens"] = values["prompt_tokens"] + values["completion_tokens"]
            heat = by_day.setdefault(day, {"date": day, "total_calls": 0, "total_tokens": 0})
            for key in ("total_calls", "total_tokens"):
                heat[key] += values[key]
            if day[:7] == month:
                unpriced += row["unpriced_calls"]
                currency = row["estimate_currency"]
                if currency is not None:
                    estimates[currency] = estimates.get(currency, 0) + row["estimated_cost_micros"]
                model = by_model.setdefault((row["provider_id"], row["model_id"]), {
                    "provider_id": row["provider_id"], "model_id": row["model_id"], **counts,
                })
                course = None
                if row["course_id"] is not None:
                    course = by_course.setdefault((row["course_id"], row["purpose"]), {
                        "course_id": row["course_id"], "title": row["title"], "purpose": row["purpose"], **counts,
                    })
                for key in counts:
                    model[key] += values[key]
                    totals[key] += values[key]
                    if course is not None:
                        course[key] += values[key]
    return {"month": month, "time_zone": zone.key, "totals": totals, "models": list(by_model.values()),
            "courses": list(by_course.values()), "days": list(by_day.values()),
            "estimates": [{"currency": currency, "estimated_cost_micros": amount}
                          for currency, amount in sorted(estimates.items())], "unpriced_calls": unpriced}


@router.get("/dispatch-scopes")
async def dispatch_scopes(current: Account, sessions: Sessions, purposes: str | None = None):
    selected = purposes.split(",") if purposes is not None else list(PURPOSES)
    if not selected or len(set(selected)) != len(selected) or not set(selected) <= set(PURPOSES):
        raise CredentialFailure("VALIDATION_ERROR")
    owner = current.user.id
    scopes = []
    async with sessions.begin() as db:
        await lock(db, owner)
        await query(db, """
            DELETE FROM account_model_settings WHERE owner_id=:owner AND kind='scope'
              AND CAST(data->>'expires_at' AS timestamptz) <= now()-interval '1 day'
        """, owner=owner)
        for purpose in selected:
            binding = await scope_binding(db, owner, purpose)
            if binding["state"] != "available":
                scopes.append(binding)
                continue
            now = datetime.now(UTC)
            expiry = min(now + timedelta(minutes=10), datetime.fromisoformat(binding["capability_expires_at"]))
            ident = uuid4()
            await store.save(db, owner, "scope", ident, 1, {"binding": binding, "expires_at": expiry.isoformat()})
            public = {k: v for k, v in binding.items()
                      if k not in {"routing_epoch", "credential_version", "capability_expires_at"}}
            scopes.append({**public, "scope_id": ident, "expires_at": expiry})
    return {"scopes": scopes}


class PermissionRequest(StrictInput):
    accepted: Literal[True]
    scope_ids: list[Identifier] = Field(min_length=1, max_length=7)


class PermissionView(StrictInput):
    id: Identifier
    generation: Literal[1]
    state: Literal["active", "stale", "revoked"]
    purposes: list[Purpose]
    disabled_purposes: list[Purpose]
    stale_purposes: list[Purpose]


class PermissionList(StrictInput):
    items: list[PermissionView]


def permission_revision(row):
    # Scope bindings use the immutable grant version. The edit revision is for
    # optimistic concurrency and must not invalidate other queued purposes.
    return row["data"].get("edit_revision", row["version"])


async def permission_view(db, owner, row):
    enabled = enabled_permission_bindings(row)
    stale = [binding["purpose"] for binding in enabled
             if await scope_binding(db, owner, binding["purpose"]) != binding]
    state = "stale" if stale else "active" if enabled else "revoked"
    purposes = [binding["purpose"] for binding in row["data"]["bindings"]]
    enabled_purposes = {binding["purpose"] for binding in enabled}
    return {"id": row["id"], "generation": 1, "state": state, "purposes": purposes,
            "disabled_purposes": [purpose for purpose in purposes if purpose not in enabled_purposes],
            "stale_purposes": stale}


@router.get("/dispatch-permissions", response_model=PermissionList)
async def permissions(current: Account, sessions: Sessions):
    owner = current.user.id
    async with sessions() as db:
        return {"items": [await permission_view(db, owner, row)
                          for row in await store.items(db, owner, "permission")]}


@router.post("/dispatch-permissions", status_code=201, response_model=PermissionView)
async def grant_permission(payload: PermissionRequest, response: Response, current: Account, sessions: Sessions):
    owner = current.user.id
    async with sessions.begin() as db:
        await lock(db, owner)
        bindings = {}
        for ident in payload.scope_ids:
            scope = await require(db, owner, "scope", ident)
            if datetime.fromisoformat(scope["data"]["expires_at"]) <= datetime.now(UTC):
                raise SettingsError(409, "SCOPE_EXPIRED")
            binding = scope["data"]["binding"]
            purpose = binding["purpose"]
            if purpose in bindings or await scope_binding(db, owner, purpose) != binding:
                raise SettingsError(409, "SCOPE_STALE")
            bindings[purpose] = binding
        # A client that read an older overlapping grant must refresh before
        # applying a purpose-wide withdrawal to this new confirmation.
        for existing in await store.items(db, owner, "permission"):
            if any(binding["purpose"] in bindings for binding in enabled_permission_bindings(existing)):
                await store.save(db, owner, "permission", existing["id"], existing["version"], {
                    **existing["data"], "edit_revision": permission_revision(existing) + 1,
                })
        row = await store.save(db, owner, "permission", uuid4(), 1,
                               {"bindings": list(bindings.values()), "revoked": False})
        if "evaluation" in bindings:
            await query(db, """
                INSERT INTO profile_evaluation_consents(id,owner_id,policy_digest,expires_at,account_dispatch)
                VALUES (:id,:owner,:digest,'infinity',true)
            """, id=row["id"], owner=owner, digest=document_digest(bindings["evaluation"]))
        for ident in payload.scope_ids:
            await store.remove(db, owner, "scope", ident)
    response.headers["ETag"] = etag("permission", 1)
    return {"id": row["id"], "generation": 1, "state": "active", "purposes": list(bindings),
            "disabled_purposes": [], "stale_purposes": []}


@router.get("/dispatch-permissions/{ident}", response_model=PermissionView)
async def get_permission(ident: UUID, response: Response, current: Account, sessions: Sessions):
    owner = current.user.id
    async with sessions() as db:
        row = await require(db, owner, "permission", ident)
        result = await permission_view(db, owner, row)
    response.headers["ETag"] = etag("permission", permission_revision(row))
    return result


@router.delete("/dispatch-permissions/{ident}/purposes/{purpose}", status_code=204)
async def disable_permission_purpose(
    ident: UUID, purpose: Purpose, response: Response, current: Account, sessions: Sessions,
    if_match: Match = None,
):
    owner = current.user.id
    async with sessions.begin() as db:
        await lock(db, owner)
        row = await require(db, owner, "permission", ident)
        revision = permission_revision(row)
        check_version(if_match, "permission", revision)
        data = row["data"]
        if not any(binding["purpose"] == purpose for binding in data["bindings"]):
            raise SettingsError(404, "NOT_FOUND")
        if any(binding["purpose"] == purpose for binding in enabled_permission_bindings(row)):
            disabled = []
            for existing in await store.items(db, owner, "permission"):
                if not any(binding["purpose"] == purpose for binding in enabled_permission_bindings(existing)):
                    continue
                current = existing["data"]
                await store.save(db, owner, "permission", existing["id"], existing["version"], {
                    **current, "edit_revision": permission_revision(existing) + 1,
                    "disabled_purposes": [*current.get("disabled_purposes", ()), purpose],
                })
                disabled.append(existing["id"])
            revision += 1
            if purpose == "evaluation":
                # Stop new signals while leaving published results readable.
                await query(db, """
                    UPDATE profile_evaluation_consents
                    SET expires_at=greatest(clock_timestamp(), granted_at + interval '1 microsecond')
                    WHERE id=ANY(CAST(:ids AS uuid[])) AND owner_id=:owner AND account_dispatch
                """, ids=disabled, owner=owner)
    response.headers["ETag"] = etag("permission", revision)


@router.delete("/dispatch-permissions/{ident}", status_code=204)
async def revoke_permission(ident: UUID, current: Account, sessions: Sessions, if_match: Match = None):
    owner = current.user.id
    async with sessions.begin() as db:
        await lock(db, owner)
        row = await require(db, owner, "permission", ident)
        revision = permission_revision(row)
        check_version(if_match, "permission", revision)
        await store.save(db, owner, "permission", ident, row["version"] + 1,
                         {**row["data"], "revoked": True, "edit_revision": revision + 1})
