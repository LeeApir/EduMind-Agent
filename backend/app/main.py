"""Application entry point for the EduMind MVP API."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from os import getenv
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from app.api.animation_events import router as animation_events_router
from app.api.animation_generation import router as animation_generation_router
from app.api.animation_jobs import router as animation_jobs_router
from app.api.animation_media import router as animation_media_router
from app.api.auth import router as auth_router
from app.api.basic_quiz import router as basic_quiz_router
from app.api.catalog import router as catalog_router
from app.api.classroom import router as classroom_router
from app.api.course_analysis import router as course_analysis_router
from app.api.course_generation_jobs import router as course_generation_jobs_router
from app.api.course_library import router as course_library_router
from app.api.course_mastery import router as course_mastery_router
from app.api.course_recommendations import RecommendationSources
from app.api.course_recommendations import router as recommendations_router
from app.api.debate import router as debate_router
from app.api.free_courses import router as free_courses_router
from app.api.knowledge_graph import router as knowledge_graph_router
from app.api.learning_events import router as learning_events_router
from app.api.learning_history import router as learning_history_router
from app.api.learning_overview import router as learning_overview_router
from app.api.learning_positions import router as learning_positions_router
from app.api.learning_profile import router as learning_profile_router
from app.api.learning_reads import router as learning_reads_router
from app.api.learning_sessions import router as learning_sessions_router
from app.api.markdown_notes import router as markdown_notes_router
from app.api.mistakes import router as mistakes_router
from app.api.account_model_settings import legacy_router, router as account_model_settings_router
from app.api.model_preferences import router as model_preferences_router
from app.api.paths import router as paths_router
from app.api.personalized_practice import router as personalized_router
from app.api.profile import router as profile_router
from app.api.provider_connections import router as provider_connections_router
from app.api.provider_model_catalog import router as provider_model_catalog_router
from app.api.provider_probe import router as provider_probe_router
from app.api.quiz import router as quiz_router
from app.api.quiz_followup_explanation import router as explanation_router
from app.api.quiz_followup_variant import router as variant_router
from app.core import provider_factory
from app.core.auth import AuthFailure, require_account
from app.core.config import ConfigurationError
from app.core.database import DatabaseRuntime, database_lifespan
from app.core.product_mode import (
    catalog_only,
    course_generation_enabled,
    procedural_skill_enabled,
    require_dynamic_mode,
)
from app.services.basic_quiz_worker import basic_quiz_worker
from app.services.course_generation_jobs import course_generation_worker
from app.services.course_handouts import worker as handout_worker
from app.services.course_mastery import personalized_review_signals
from app.services.course_runtime import step_queue_worker
from app.services.evaluation_result import reviewed_evaluation
from app.services.free_course_contract import public_openapi
from app.services.free_course_snapshots import SnapshotError
from app.services.knowledge_graph import KnowledgeGraphValidationError
from app.services.personalized_worker import personalized_worker
from app.services.profile_runtime import evaluation_worker
from app.services.quiz_followup_explanation import ExplanationHandler
from app.services.quiz_followup_variant_generation import VariantHandler
from app.services.quiz_followup_worker import worker as followup_worker


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[dict[str, DatabaseRuntime]]:
    async with database_lifespan(app) as state:
        workers = []
        enabled = course_generation_enabled()
        if enabled or getenv("EDUMIND_DATABASE_URL"):
            sessions = state["database_runtime"].session_factory()
            # A pause stops dispatch, but must not suspend withdrawal cleanup.
            runtime = getattr(app.state, "evaluation_runtime", None) if enabled else None
            workers.append(asyncio.create_task(evaluation_worker(
                sessions, runtime, getattr(app.state, "quiz_test_course_version", None),
            )))
        if enabled:
            workers.extend([
                asyncio.create_task(basic_quiz_worker(sessions)),
                asyncio.create_task(
                    personalized_worker(
                        sessions, provider_factory.build_default_provider_gateway,
                        designated=getattr(app.state, "quiz_test_course_version", None),
                    )
                ),
                asyncio.create_task(
                    followup_worker(
                        sessions,
                        handlers={"explanation": ExplanationHandler(), "variant": VariantHandler()},
                        gateway_factory=provider_factory.build_default_provider_gateway,
                    )
                ),
                asyncio.create_task(course_generation_worker(sessions)),
                asyncio.create_task(handout_worker(sessions)),
            ])
            workers.extend(asyncio.create_task(step_queue_worker(sessions)) for _ in range(4))
        try:
            yield state
        finally:
            for worker in workers:
                worker.cancel()
            for worker in workers:
                with suppress(asyncio.CancelledError):
                    await worker


app = FastAPI(title="EduMind Agent API", version="0.1.0", lifespan=lifespan)
app.include_router(auth_router)
app.include_router(catalog_router)
app.include_router(classroom_router)
app.include_router(debate_router, dependencies=[Depends(require_dynamic_mode)])
app.include_router(animation_jobs_router, dependencies=[Depends(require_account)])
app.include_router(animation_generation_router, dependencies=[Depends(require_account)])
app.include_router(animation_media_router)
app.include_router(animation_events_router, dependencies=[Depends(require_account)])
app.include_router(knowledge_graph_router)
app.include_router(learning_reads_router)
app.include_router(learning_events_router)
app.include_router(learning_sessions_router, dependencies=[Depends(require_dynamic_mode)])
app.include_router(markdown_notes_router, dependencies=[Depends(require_account)])
app.include_router(account_model_settings_router)
app.include_router(legacy_router)
app.include_router(model_preferences_router, dependencies=[Depends(require_account)])
app.include_router(course_generation_jobs_router, dependencies=[Depends(require_account)])
app.include_router(profile_router, dependencies=[Depends(require_account)])
app.include_router(provider_connections_router, dependencies=[Depends(require_account)])
app.include_router(provider_model_catalog_router, dependencies=[Depends(require_account)])
app.include_router(provider_probe_router, dependencies=[Depends(require_account)])
app.include_router(paths_router, dependencies=[Depends(require_account)])
app.include_router(quiz_router)
app.include_router(basic_quiz_router)
app.include_router(explanation_router)
app.include_router(variant_router)
app.include_router(course_mastery_router)
app.include_router(course_analysis_router)
app.include_router(course_library_router)
app.include_router(recommendations_router)
app.include_router(learning_profile_router)
app.state.course_recommendation_sources = RecommendationSources(evaluation=reviewed_evaluation)
app.include_router(learning_history_router)
app.include_router(learning_overview_router)
app.include_router(learning_positions_router)
app.include_router(personalized_router)
app.include_router(mistakes_router)
app.state.personalized_review_signals = personalized_review_signals
app.include_router(free_courses_router, dependencies=[Depends(require_account)])


@app.middleware("http")
async def course_protocol_cache(request: Request, call_next: RequestResponseEndpoint) -> Response:
    try:
        response = await call_next(request)
    except (SQLAlchemyError, OSError, ConfigurationError):
        if not request.url.path.startswith("/api/auth/"):
            raise
        return await auth_failure_handler(
            request, AuthFailure(503, "AUTH_UNAVAILABLE", "Session service unavailable.")
        )
    if request.url.path.split("/")[1:3] == ["api", "om-course-jobs"]:
        response.headers["Cache-Control"] = "no-store"
        response.headers.add_vary_header("X-Course-Protocol")
    return response


@app.exception_handler(KnowledgeGraphValidationError)
async def graph_failure_handler(
    _request: Request, _error: KnowledgeGraphValidationError
) -> JSONResponse:
    """Fail closed for every graph consumer, without exposing source/configuration paths."""
    return JSONResponse(
        status_code=503,
        content={
            "code": "GRAPH_UNAVAILABLE",
            "message": "Knowledge graph unavailable.",
            "retryable": False,
        },
        headers={"Cache-Control": "no-store"},
    )


@app.exception_handler(AuthFailure)
async def auth_failure_handler(_request: Request, error: AuthFailure) -> JSONResponse:
    """Keep authentication errors aligned with the public API contract."""
    return JSONResponse(
        status_code=error.status_code,
        content={"code": error.code, "message": error.message, "retryable": False},
        headers={"Cache-Control": "no-store"},
    )


@app.exception_handler(RequestValidationError)
async def validation_error_handler(
    _request: Request, _error: RequestValidationError
) -> JSONResponse:
    """Return a stable VALIDATION_ERROR body for schema-invalid requests."""
    return JSONResponse(
        status_code=422,
        content={
            "code": "VALIDATION_ERROR",
            "message": "Request did not satisfy the schema.",
            "retryable": False,
        },
        headers={"Cache-Control": "no-store"},
    )


@app.get("/health", tags=["system"])
async def health_check() -> dict[str, str]:
    """Return process health without contacting a model provider."""
    return {"status": "ok"}


@app.get("/api/runtime", tags=["system"])
async def runtime_scope() -> dict[str, str | bool]:
    scope: dict[str, str | bool] = {"mode": "catalog_only" if catalog_only() else "dynamic"}
    if course_generation_enabled():
        scope["om_generation_available"] = True
    if procedural_skill_enabled():
        scope["procedural_skill_available"] = True
    return scope


@app.exception_handler(SnapshotError)
async def free_course_failure(_request: Request, error: SnapshotError) -> JSONResponse:
    invalid = error.code.startswith("INVALID_") or error.code in {
        "EVENT_CURSOR_INVALID",
        "OPERATION_KIND_INVALID",
    }
    code = "VALIDATION_ERROR" if invalid else error.code
    status = (
        404
        if error.code == "NOT_FOUND"
        else 422
        if invalid
        else 503
        if error.code == "PUBLIC_PROJECTION_INVALID"
        else 409
    )
    return JSONResponse(
        status_code=status,
        content=dict(
            code=code, message="Free course request could not be completed.", retryable=False
        ),
        headers={"Cache-Control": "no-store"},
    )


def free_course_openapi() -> dict[str, Any]:
    if app.openapi_schema is None:
        app.openapi_schema = public_openapi(
            get_openapi(title=app.title, version=app.version, routes=app.routes)
        )
    return app.openapi_schema


app.openapi = free_course_openapi  # type: ignore[method-assign]
