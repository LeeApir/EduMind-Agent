"""POST SSE first-screen endpoint; temporary tokens are never formal resources."""

import json
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.auth import AuthenticatedSession, AuthFailure, require_authenticated_session
from app.core.database import database_session_factory
from app.core.product_mode import require_legacy_course_generation
from app.core.provider_factory import build_default_provider_gateway
from app.services.learning_operations import (
    operation_payload,
    owned_operation,
)
from app.services.provider_gateway import ProviderGateway

router = APIRouter(tags=["Learning"])


class StartLearningRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal: str = Field(min_length=1, max_length=2000)
    preferred_language: str = "c"
    generation_protocol: Literal["shared-plan-v1"] | None = None
    teaching_mode: Literal["target", "recommended"] | None = None


def provider_gateway() -> ProviderGateway:
    """Resolve the one server-configured P0 provider at request time."""
    return build_default_provider_gateway()


def _event(event: str, data: dict[str, object]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.post(
    "/api/learning-sessions",
    response_model=None,
    deprecated=True,
    dependencies=[Depends(require_legacy_course_generation)],
    responses={409: {"description": "Legacy course generation has been retired."}},
)
async def start_learning_session() -> None:
    raise AuthFailure(409, "FREE_COURSE_DISABLED", "Legacy course generation has been retired.")


@router.get("/api/learning-operations/{operation_id}")
async def get_learning_operation(
    operation_id: UUID,
    response: Response,
    current: AuthenticatedSession = Depends(require_authenticated_session),
    session_factory: async_sessionmaker[AsyncSession] = Depends(database_session_factory),
) -> dict[str, object]:
    response.headers["Cache-Control"] = "no-store"
    async with session_factory() as db:
        operation = await owned_operation(db, owner_id=current.user.id, operation_id=operation_id)
        if operation is None:
            raise AuthFailure(404, "NOT_FOUND", "Resource not found.")
        return operation_payload(operation)
