"""Consume only durably queued, explicitly requested account probes."""

import asyncio

from app.api.account_model_settings import SettingsError, budget, can_probe, lock, require
from app.api.account_model_settings import ProbeConsent
from app.core.config import ProviderSettings
from app.core.credential_crypto import CredentialFailure
from app.core.provider_target import ProviderTargetGuard, target_policy_from_environment
from app.services import account_model_settings as store
from app.services.account_dispatch_scope import SINGLETON
from app.services.account_chat_probe import AccountChatProbe
from app.services.course_step_store import one
from app.services.deepseek_responses import DeepSeekResponsesAdapter
from app.services.local_model_estimates import estimate
from app.services.openai_compatible import OpenAICompatibleAdapter
from app.services.provider_gateway import ProviderError, ProviderErrorCode, ProviderGateway
from app.services.provider_probe import PROBE_PROMPT


def probe_gateway(row, model_id, key):
    base_url = row["data"]["base_url"]
    settings = ProviderSettings(base_url=base_url, api_key=key, model=model_id)
    guard = ProviderTargetGuard(base_url, target_policy_from_environment())
    if row["data"].get("protocol") == "chat_completions":
        return ProviderGateway(OpenAICompatibleAdapter(AccountChatProbe(settings, guard)))
    return ProviderGateway(DeepSeekResponsesAdapter(settings, guard))


async def dispatch_probe(sessions):
    # Clear the queue marker before I/O. An interrupted attempt becomes an
    # unknown receipt, which no subsequent worker has authority to send.
    async with sessions.begin() as db:
        queued = await one(db, """
            SELECT * FROM account_provider_probes WHERE queued_version IS NOT NULL
            ORDER BY created_at,operation_id LIMIT 1 FOR UPDATE SKIP LOCKED
        """)
        if queued is None:
            return False
        owner, operation, ident = queued["owner_id"], queued["operation_id"], queued["provider_id"]
        await one(db, """
            UPDATE account_provider_probes SET queued_version=NULL
            WHERE owner_id=:owner AND operation_id=:operation RETURNING operation_id
        """, owner=owner, operation=operation)
    consent = ProbeConsent(accepted=True, config_version=queued["queued_version"],
                           model_id=queued["model_id"], data_categories=["probe"])
    async with sessions.begin() as db:
        await lock(db, owner)
        state, prompt_tokens, completion_tokens = "unknown", None, None
        observed = False
        currency, cost = None, None
        try:
            row = await require(db, owner, "provider", ident)
            settings, _ = budget(await store.get(db, owner, "budget", SINGLETON))
            can_probe(row, settings, consent)
            secret = store.unseal(owner, row)
            try:
                key = secret["api_key"]
                if set(secret) != {"api_key"} or any(not 33 <= ord(char) <= 126 for char in key):
                    raise CredentialFailure()
                gateway = probe_gateway(row, consent.model_id, key)
            finally:
                secret.clear()
            observed = True
            # Hold the owner lock through send so a cross-process edit, pause
            # or revocation cannot race the validated credential.
            async with asyncio.timeout(min(row["data"]["timeout_ms"] / 1000, 10)):
                result = await gateway.generate_text(PROBE_PROMPT)
            state = "succeeded"
            if result.usage is not None:
                prompt_tokens = result.usage.input_tokens
                completion_tokens = result.usage.output_tokens
                currency, cost = estimate(provider=row["data"], model=consent.model_id,
                                          prompt_tokens=prompt_tokens, completion_tokens=completion_tokens)
        except TimeoutError:
            pass
        except ProviderError as error:
            observed = error.code != ProviderErrorCode.INVALID_TARGET and not error.unsent
            if error.code not in {ProviderErrorCode.TIMEOUT, ProviderErrorCode.TEMPORARILY_UNAVAILABLE}:
                state = "failed"
        except (CredentialFailure, SettingsError):
            state = "failed"
        row = await one(db, """
            UPDATE account_provider_probes SET state=:state, attempted=:observed,
                prompt_tokens=:prompt_tokens, completion_tokens=:completion_tokens,
                estimate_currency=:currency, estimated_cost_micros=:cost
            WHERE owner_id=:owner AND operation_id=:operation RETURNING *
        """, owner=owner, operation=operation, state=state, observed=observed,
            prompt_tokens=prompt_tokens, completion_tokens=completion_tokens, currency=currency, cost=cost)
    return True
