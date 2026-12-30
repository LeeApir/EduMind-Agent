"""Select only new evidence explicitly admitted to account evaluation."""

from uuid import UUID

from app.core.credential_crypto import CredentialFailure
from app.services.account_dispatch_scope import AccountDispatchBinding, recheck_binding, required_resource
from app.services.account_practice_output import practice_output
from app.services.course_step_settlement import GrantUnavailable
from app.services.course_step_store import one, query
from app.services.evaluation_worker import EvaluationGateway, dispatch_evaluation
from app.services.learning_evaluation import recover_evaluation
from app.services.learning_evaluation_policy import DailyEvaluationPolicy


async def dispatch_account_evaluation(sessions):
    await recover_evaluation(sessions, account_only=True)
    async with sessions.begin() as db:
        target = await one(db, """
            WITH available AS (
                SELECT j.consent_id, j.owner_id, j.updated_at AS queued_at, 0 AS priority
                FROM profile_evaluation_jobs j
                JOIN profile_evaluation_consents c ON c.id=j.consent_id AND c.account_dispatch
                WHERE j.state IN ('queued','awaiting_review')
                UNION ALL
                SELECT e.consent_id,e.owner_id,e.recorded_at,1 AS priority
                FROM profile_evaluation_events e
                JOIN profile_evaluation_consents c ON c.id=e.consent_id AND c.account_dispatch
                WHERE e.processed_at IS NULL AND NOT EXISTS (
                    SELECT 1 FROM profile_evaluation_jobs j WHERE j.owner_id=e.owner_id
                      AND j.course_id=e.course_id AND j.course_version=e.course_version
                      AND j.state IN ('queued','reserved','dispatching','unknown','awaiting_review')
                )
            )
            SELECT c.* FROM available a JOIN profile_evaluation_consents c ON c.id=a.consent_id
            ORDER BY a.priority,a.queued_at,a.consent_id LIMIT 1
        """)
        if target is None:
            return False
        frozen = AccountDispatchBinding(target["owner_id"], "evaluation", target["id"], 1)
        try:
            binding = await recheck_binding(db, frozen)
            profile = await practice_output(db, frozen)
        except (CredentialFailure, GrantUnavailable):
            # Do not resurrect old submissions after a lost grant or pause.
            await query(db, """
                UPDATE profile_evaluation_events SET processed_at=clock_timestamp()
                WHERE owner_id=:owner AND consent_id=:consent AND processed_at IS NULL
            """, owner=frozen.owner, consent=frozen.permission)
            await query(db, """
                UPDATE profile_evaluation_jobs SET state='cancelled',updated_at=clock_timestamp()
                WHERE owner_id=:owner AND consent_id=:consent AND state IN ('queued','awaiting_review')
            """, owner=frozen.owner, consent=frozen.permission)
            return True
        wire = profile()
        provider = await required_resource(db, frozen.owner, "provider", UUID(binding["provider_id"]))
        policy = DailyEvaluationPolicy(target["granted_at"], provider["data"]["provider_type"],
                                       binding["model_id"], frozen)
        gateway = EvaluationGateway(policy.provider, policy.model, wire, profile)
    return await dispatch_evaluation(sessions, policy, gateway)
