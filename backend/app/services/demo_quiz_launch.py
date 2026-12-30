"""Attach the manual-only quiz worker to the local continuation launcher."""

import asyncio
import logging
from collections.abc import Callable
from contextlib import asynccontextmanager, suppress
from contextvars import ContextVar
from dataclasses import replace
from pathlib import Path

from fastapi import FastAPI
from sqlalchemy.exc import SQLAlchemyError

from app.core.product_mode import course_generation_enabled
from app.services.basic_quiz_preparation import authorized_stage
from app.services.basic_quiz_worker import POLL_SECONDS, Sessions, dispatch_next
from app.services.course_output import require_practice_output
from app.services.course_step_settlement import GrantUnavailable, check_grant
from app.services.course_step_store import one
from app.services.demo_quiz_scope import DemoQuizScope
from app.services.free_course_snapshots import SnapshotError
from app.services.generation_output_policy import OutputProtocol, OutputRoute
from app.services.practice_output import configured_practice
from app.services.provider_gateway import (
    ProviderError,
    ProviderErrorCode,
    ProviderGateway,
    StructuredRequest,
)


def unavailable() -> ProviderError:
    return ProviderError(ProviderErrorCode.CAPABILITY_UNAVAILABLE, unsent=True)


class ManualQuizGateway:
    def __init__(
        self, sessions: Sessions, scope: DemoQuizScope, gateway: ProviderGateway,
        sending: ContextVar[bool],
    ) -> None:
        self.sessions = sessions
        self.scope = scope
        self.gateway = gateway
        self.sending = sending
        self.output_wire = gateway.output_wire

    async def generate_structured(self, request: StructuredRequest, *, retry_safe: bool = False):
        plan = request.prompt.output_plan
        if not self.scope.enabled() or plan is None:
            raise unavailable()
        async with self.sessions.begin() as db:
            active = await one(db, f"""
                SELECT p.owner_id,p.course_id,p.course_version,p.stage,r.grant_id
                FROM basic_quiz_preparations p JOIN om_run_settlements r
                  ON r.attempt_id=p.attempt_id
                WHERE p.attempt_id=:attempt AND p.state='preparing'
                  AND r.dispatch_state='dispatching' AND r.detached_at IS NULL
                  {self.scope.selection()}
                FOR SHARE OF p,r
            """, attempt=plan.attempt, **self.scope.sql_params())
            if active is None:
                raise unavailable()
            if active["course_id"] not in self.scope.versions and self.scope.home:
                if not await self.scope.home.active_course(db, active["course_id"]):
                    raise unavailable()
            try:
                grant = await authorized_stage(
                    db, active["owner_id"], active["course_id"], active["course_version"],
                    active["stage"], lock=True,
                )
                if (
                    grant is None or grant["id"] != active["grant_id"]
                    or grant["authorization_kind"] != "trial"
                ):
                    raise unavailable()
                check_grant(grant)
            except GrantUnavailable:
                raise unavailable() from None
        if not self.scope.enabled() or (
            self.scope.home and active["course_id"] not in self.scope.versions
            and not self.scope.home.permit()
        ):
            raise unavailable()
        token = self.sending.set(True)
        try:
            return await self.gateway.generate_structured(request, retry_safe=False)
        finally:
            self.sending.reset(token)


def attach_demo_quiz(
    app: FastAPI, scope_path: str, provider: Callable[..., ProviderGateway],
    model: str, sending: ContextVar[bool], worker_context: ContextVar[bool],
) -> DemoQuizScope:
    """Wrap the existing 5218 lifespan, keeping its pinned provider and network gate."""
    def approved_route():
        profile, protocol = require_practice_output()
        route = profile.routes[protocol]
        if route.provider != "deepseek" or route.model != model:
            raise unavailable()
        return route

    def route_ready() -> bool:
        if not course_generation_enabled():
            return False
        try:
            approved_route()
        except ProviderError:
            return False
        return True

    scope = replace(DemoQuizScope.load(Path(scope_path)), route_ready=route_ready)
    upstream_lifespan = app.router.lifespan_context

    async def worker(sessions: Sessions) -> None:
        scope = app.state.demo_quiz_scope

        def factory(*, output_routes: dict[OutputProtocol, OutputRoute]) -> ProviderGateway:
            route = approved_route()
            if output_routes != {route.protocol: route} or not scope.enabled():
                raise unavailable()
            gateway = provider(output_routes=output_routes)
            return ManualQuizGateway(sessions, scope, gateway, sending)

        while True:
            try:
                if scope.enabled():
                    # The original DNS gate covers both approve_base and the transport.
                    # Only ManualQuizGateway may enable sending, after checking the receipt.
                    token = worker_context.set(True)
                    try:
                        if await dispatch_next(
                            sessions, gateway_factory=configured_practice(factory), demo=scope,
                        ):
                            continue
                    finally:
                        worker_context.reset(token)
            except (SQLAlchemyError, SnapshotError, ProviderError) as error:
                logging.warning("Local quiz worker paused (%s)", type(error).__name__)
            await asyncio.sleep(POLL_SECONDS)

    @asynccontextmanager
    async def lifespan(application):
        async with upstream_lifespan(application) as state:
            task = asyncio.create_task(worker(state["database_runtime"].factory))
            try:
                yield state
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    app.state.demo_quiz_scope = scope
    app.router.lifespan_context = lifespan
    return scope
