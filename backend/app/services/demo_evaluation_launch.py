"""Opt-in local evaluation worker under the existing DNS and send-context gate."""

import asyncio
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from dataclasses import replace
import logging
from sqlalchemy.exc import SQLAlchemyError
from uuid import UUID

from pydantic import ValidationError

from app.services.course_output import require_practice_output
from app.services.course_step_settlement import GrantUnavailable, DispatchUnavailable
from app.services.course_step_store import one
from app.services.demo_evaluation_policy import DemoEvaluation, demo_evaluation
from app.services.demo_quiz_launch import unavailable
from app.services.evaluation_worker import EvaluationGateway, dispatch_evaluation
from app.services.free_course_snapshots import SnapshotError
from app.services.generation_output_policy import OutputCatalog
from app.services.learning_evaluation import _admitted, recover_evaluation, prune_evaluation
from app.services.learning_evaluation_policy import EvaluationPolicy
from app.services.practice_output import configured_practice
from app.services.profile_runtime import EvaluationRuntime
from app.services.provider_gateway import ProviderError


class LocalEvaluationGateway:
    def __init__(self, sessions, scope, policy, provider, sending):
        self.sessions = sessions
        self.scope = scope
        self.policy = policy
        self.provider = provider
        self.sending = sending

    def _gateway(self):
        permit, route = self.scope.binding()
        if permit.policy_digest != self.policy.binding():
            raise unavailable()
        return self.provider(output_routes={route.protocol: route})

    def output_wire(self, request):
        try:
            return self._gateway().output_wire(request)
        except GrantUnavailable:
            raise unavailable() from None

    async def generate_structured(self, request, *, retry_safe=False):
        plan = request.prompt.output_plan
        try:
            permit, route = self.scope.binding()
            if (plan is None or route != plan.decision.capability.route
                    or permit.pricing is None or permit.pricing.price() != plan.decision.capability.price):
                raise unavailable()
            async with self.sessions.begin() as db:
                job = await one(db, """
                    SELECT j.*, d.stage AS dispatch_stage,r.reserved_bytes,r.reserved_tokens
                    FROM profile_evaluation_jobs j
                    JOIN profile_evaluation_dispatches d ON d.job_id=j.id AND d.active
                    JOIN om_run_settlements r USING(attempt_id)
                    WHERE d.attempt_id=:attempt AND j.state='dispatching'
                      AND d.lease_until>clock_timestamp() AND r.dispatch_state='dispatching'
                      AND r.detached_at IS NULL
                    FOR SHARE OF j,d,r
                """, attempt=plan.attempt)
                if (
                    job is None or job["dispatch_stage"] != plan.step
                    or job["reserved_bytes"] < plan.decision.input_bytes
                    or job["reserved_tokens"] < plan.decision.request_tokens
                ):
                    raise unavailable()
                await _admitted(db, job, self.policy, None)
            if self.scope.binding() != (permit, route):
                raise unavailable()
            gateway = self._gateway()
        except (SnapshotError, DispatchUnavailable):
            raise unavailable() from None
        token = self.sending.set(True)
        try:
            return await gateway.generate_structured(request, retry_safe=False)
        finally:
            self.sending.reset(token)


def attach_demo_evaluation(app, path: str, owner: UUID, outbound_enabled: Path,
                           provider, sending, worker_context) -> None:
    scope = DemoEvaluation(Path(path), owner, outbound_enabled)
    upstream = app.router.lifespan_context

    def runtime(sessions):
        policy_path = scope.path.with_name("evaluation-policy.json")
        try:
            permit, route = scope.binding()
            if (not policy_path.is_file() or policy_path.is_symlink()
                    or policy_path.stat().st_mode & 0o077 or policy_path.stat().st_size > 8192):
                return None
            policy = EvaluationPolicy.model_validate_json(policy_path.read_bytes())
            profile, protocol = require_practice_output()
            price = permit.pricing.price() if permit.pricing else None
            if (policy.binding() != permit.policy_digest
                    or (policy.provider, policy.model) != (route.provider, route.model)
                    or price is None):
                return None
            gateway = LocalEvaluationGateway(sessions, scope, policy, provider, sending)
            output = configured_practice(lambda **_: gateway)
            output = replace(output, catalog=OutputCatalog([replace(profile.capability(protocol), price=price)]))
            return EvaluationRuntime(policy, EvaluationGateway(route.provider, route.model, gateway, output))
        except (OSError, ValidationError, GrantUnavailable, ProviderError):
            return None

    async def consume(sessions):
        mode = demo_evaluation.set(scope)
        network = worker_context.set(True)
        try:
            clock = asyncio.get_running_loop().time
            cleanup_at = 0.0
            while True:
                try:
                    current = runtime(sessions)
                    if clock() >= cleanup_at:
                        # Reuse the durable worker's withdrawal and settlement cleanup.
                        await prune_evaluation(sessions, current.policy if current else None)
                        cleanup_at = clock() + 60
                    if current is None:
                        await recover_evaluation(sessions)
                    else:
                        await dispatch_evaluation(sessions, current.policy, current.gateway)
                except (SQLAlchemyError, OSError, ValueError, RuntimeError):
                    logging.warning("Local evaluation worker deferred")
                await asyncio.sleep(0.5)
        finally:
            worker_context.reset(network)
            demo_evaluation.reset(mode)

    @asynccontextmanager
    async def lifespan(application):
        async with upstream(application) as state:
            task = asyncio.create_task(consume(state["database_runtime"].factory))
            try:
                yield state
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    app.router.lifespan_context = lifespan
