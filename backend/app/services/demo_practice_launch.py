"""Run scoped follow-up jobs under the existing local launcher's network gate."""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from contextvars import ContextVar
from functools import partial
from pathlib import Path
from uuid import UUID

from fastapi import FastAPI, Request
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import personalized_worker, quiz_followup_worker as followup
from app.services.course_step_settlement import DispatchUnavailable
from app.services.course_step_store import StepConflict, one
from app.services.demo_practice_policy import DemoPractice, demo_practice
from app.services.demo_quiz_launch import unavailable
from app.services.free_course_snapshots import SnapshotError
from app.services.generation_dispatch import FrozenOutput
from app.services.generation_output_policy import OutputProtocol, OutputRoute
from app.services.personalized_jobs import grant_id as personal_grant_id, policy as personal_policy
from app.services.practice_output import configured_practice
from app.services.provider_gateway import ProviderError, ProviderGateway, StructuredRequest
from app.services.quiz_followup_explanation import ExplanationHandler
from app.services.quiz_followup_jobs import (
    authorization, check_budget, check_job_authorization, stage_grant, stage_grant_id,
)
from app.services.quiz_followup_variant_generation import VariantHandler

UUID_PATH = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
FOLLOWUP_PATH = re.compile(
    rf"/api/courses/{UUID_PATH}/basic-quiz/submissions/{UUID_PATH}/items/"
    r"[A-Za-z0-9_-]{1,80}/(?:explanation|variant)"
)


PERSONALIZED_PATH = re.compile(
    rf"/api/courses/{UUID_PATH}/personalized-practice(?:/{UUID_PATH}/continue)?"
)
VerifySend = Callable[[AsyncSession, FrozenOutput], Awaitable[None]]


def permits_generation_path(request: Request) -> bool:
    # Owner, CSRF, version and grant are enforced by the selected handler.
    return request.method == "POST" and any(
        route.fullmatch(request.url.path) for route in (FOLLOWUP_PATH, PERSONALIZED_PATH)
    )


async def followup_send(db: AsyncSession, plan: FrozenOutput) -> None:
    row = await one(db, """
        SELECT j.*,s.course_id,s.course_version,s.paper_id,r.grant_id,
               r.reserved_bytes,r.reserved_tokens
        FROM followup_jobs j
        JOIN followup_sources s USING(owner_id,submission_id,question_id,version)
        JOIN followup_dispatches d ON d.job_id=j.id
          AND (j.generation,j.step,j.repair_revision)=(d.generation,d.step,d.repair_revision)
        JOIN om_run_settlements r USING(attempt_id)
        WHERE d.attempt_id=:attempt AND j.state='running' AND d.lease_until>clock_timestamp()
          AND r.dispatch_state='dispatching' AND r.detached_at IS NULL
        FOR SHARE OF j,d,r
    """, attempt=plan.attempt)
    if row is None or plan.step != row["step"]:
        raise unavailable()
    source = await followup._reload(db, row)
    permit = await authorization(db, source, row["kind"], row["step"], lock=True)
    await check_job_authorization(db, row["id"], row["kind"], lock=True)
    grant = stage_grant_id(row["id"], row["kind"], row["step"])
    if (
        row["grant_id"] != grant or row["reserved_bytes"] != plan.decision.input_bytes
        or row["reserved_tokens"] != plan.decision.request_tokens
    ):
        raise unavailable()
    check_budget(permit.limits, await stage_grant(db, grant), calls=0)


async def personalized_send(db: AsyncSession, plan: FrozenOutput, *, designated=None) -> None:
    row = await one(db, """
        SELECT j.*,r.grant_id,r.reserved_bytes,r.reserved_tokens
        FROM personalized_jobs j
        JOIN personalized_dispatches d ON d.job_id=j.id
          AND (j.generation,j.step,j.round,j.revision)=(d.generation,d.step,d.round,d.revision)
        JOIN om_run_settlements r USING(attempt_id)
        WHERE d.attempt_id=:attempt AND j.state='running' AND d.lease_until>clock_timestamp()
          AND r.dispatch_state='dispatching' AND r.detached_at IS NULL
        FOR SHARE OF j,d,r
    """, attempt=plan.attempt)
    if row is None or plan.step != row["step"]:
        raise unavailable()
    await personalized_worker._current(db, row, designated)
    limits, _ = await personal_policy(db, row["owner_id"], row["course_id"], row["id"], lock=True)
    grant = personal_grant_id(row["id"], row["step"])
    if (
        row["grant_id"] != grant or row["reserved_bytes"] != plan.decision.input_bytes
        or row["reserved_tokens"] != plan.decision.request_tokens
    ):
        raise unavailable()
    check_budget(getattr(limits, row["step"]), await stage_grant(db, grant), calls=0)


class DemoPracticeGateway:
    def __init__(
        self, sessions, demo: DemoPractice, gateway: ProviderGateway, sending: ContextVar[bool],
        verify: VerifySend = followup_send,
    ) -> None:
        self.sessions = sessions
        self.demo = demo
        self.gateway = gateway
        self.sending = sending
        self.verify = verify
        self.output_wire = gateway.output_wire

    async def generate_structured(self, request: StructuredRequest, *, retry_safe: bool = False):
        plan = request.prompt.output_plan
        try:
            permit, route = self.demo.binding()
            if plan is None or plan.decision.capability.route != route:
                raise unavailable()
            async with self.sessions.begin() as db:
                await self.verify(db, plan)
            if self.demo.binding() != (permit, route):
                raise unavailable()
        except (SnapshotError, DispatchUnavailable, SQLAlchemyError):
            raise unavailable() from None
        token = self.sending.set(True)
        try:
            return await self.gateway.generate_structured(request, retry_safe=False)
        finally:
            self.sending.reset(token)


def attach_demo_practice(
    app: FastAPI, path: str, owner: UUID, outbound_enabled: Path,
    provider: Callable[..., ProviderGateway], sending: ContextVar[bool],
    worker_context: ContextVar[bool],
) -> None:
    demo = DemoPractice(Path(path), owner, outbound_enabled)
    upstream_lifespan = app.router.lifespan_context

    @app.middleware("http")
    async def practice_context(request, call_next):
        token = demo_practice.set(demo)
        try:
            return await call_next(request)
        finally:
            demo_practice.reset(token)

    async def consume(sessions) -> None:
        def factory(
            *, output_routes: dict[OutputProtocol, OutputRoute], verify: VerifySend,
        ) -> ProviderGateway:
            try:
                _, route = demo.binding()
            except SnapshotError:
                raise unavailable() from None
            if output_routes != {route.protocol: route}:
                raise unavailable()
            return DemoPracticeGateway(
                sessions, demo, provider(output_routes=output_routes), sending, verify,
            )

        handlers = {"explanation": ExplanationHandler(), "variant": VariantHandler()}
        designated = getattr(app.state, "quiz_test_course_version", None)
        personal_verify = partial(personalized_send, designated=designated)
        context = demo_practice.set(demo)
        try:
            while True:
                token = worker_context.set(True)
                try:
                    followed = await followup.dispatch_next(
                        sessions, handlers=handlers,
                        gateway_factory=configured_practice(partial(factory, verify=followup_send)),
                    )
                    practiced = await personalized_worker.dispatch_practice(
                        sessions, configured_practice(partial(factory, verify=personal_verify)),
                        designated=designated,
                    )
                    if followed or practiced:
                        continue
                except (SQLAlchemyError, StepConflict, DispatchUnavailable,
                        SnapshotError, ProviderError) as error:
                    logging.warning("Local practice worker paused (%s)", type(error).__name__)
                finally:
                    worker_context.reset(token)
                await asyncio.sleep(1)
        finally:
            demo_practice.reset(context)

    @asynccontextmanager
    async def lifespan(application):
        async with upstream_lifespan(application) as state:
            worker = asyncio.create_task(consume(state["database_runtime"].factory))
            try:
                yield state
            finally:
                worker.cancel()
                with suppress(asyncio.CancelledError):
                    await worker

    app.router.lifespan_context = lifespan
