"""Authenticated classroom snapshots, controls and historical messages."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.profile_events import ProfileEventSchemaError
from app.api.knowledge_graph import knowledge_graph_repository
from app.core.auth import AuthenticatedSession, AuthFailure, require_authenticated_session
from app.core.database import database_session_factory
from app.core.product_mode import require_dynamic_mode, require_legacy_course_generation
from app.core.provider_factory import build_default_provider_gateway
from app.services.classroom import (
    ClassroomNotFound,
    ClassroomReplayUnavailable,
    ClassroomVersionConflict,
    InvalidModeCombination,
    classroom_payload,
    create_classroom,
    owned_classroom,
    set_classroom_mode,
)
from app.services.classroom_controls import (
    ClassroomControlConflict,
    ClassroomControlInvalid,
    apply_classroom_control,
)
from app.services.classroom_speech import (
    classroom_message_payload,
    classroom_messages,
    classroom_operation_payload,
    owned_classroom_operation,
)
from app.services.knowledge_graph import KnowledgeGraphRepository
from app.services.learning_events import LearningEventInvalid, LearningEventNotFound
from app.services.learning_operations import IdempotencyConflict
from app.services.provider_gateway import ProviderGateway

router = APIRouter(tags=["Classroom"])


class ModeChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["focus", "interactive"]
    enabled_roles: list[Literal["beginner", "advanced"]]


class ReexplanationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["simpler", "deeper", "another_example"]
    base_scene_version: int = Field(ge=1)


class LearningControl(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["pause", "resume", "skip", "prerequisite", "select_resource"]
    resource_type: Literal["explanation", "code", "exercise", "animation"] | None = None
    target_node_id: str | None = Field(default=None, min_length=2, max_length=64)


def _not_found() -> AuthFailure:
    return AuthFailure(404, "NOT_FOUND", "Classroom not found.")


def _conflict(code: str, message: str) -> AuthFailure:
    return AuthFailure(409, code, message)


def _event(event: str, data: dict[str, object]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _chunks(text: str, size: int = 80) -> Iterator[str]:
    for start in range(0, len(text), size):
        yield text[start : start + size]


def provider_gateway() -> ProviderGateway:
    return build_default_provider_gateway()


def _generation(generation_id: UUID | None) -> str | None:
    return str(generation_id) if generation_id is not None else None


@router.get("/api/learning-units/{unit_id}/classroom")
async def get_classroom(
    unit_id: UUID,
    response: Response,
    current: AuthenticatedSession = Depends(require_authenticated_session),
    sessions: async_sessionmaker[AsyncSession] = Depends(database_session_factory),
) -> dict[str, object]:
    async with sessions() as db:
        session = await owned_classroom(db, owner_id=current.user.id, unit_id=unit_id)
    if session is None:
        raise _not_found()
    response.headers["Cache-Control"] = "no-store"
    return classroom_payload(session)


@router.post("/api/learning-units/{unit_id}/classroom")
async def create_classroom_endpoint(
    unit_id: UUID,
    response: Response,
    current: AuthenticatedSession = Depends(require_authenticated_session),
    idempotency_key: str = Header(min_length=16, max_length=128, alias="Idempotency-Key"),
    sessions: async_sessionmaker[AsyncSession] = Depends(database_session_factory),
) -> dict[str, object]:
    async with sessions() as db:
        try:
            receipt, created = await create_classroom(
                db, owner_id=current.user.id, unit_id=unit_id, idempotency_key=idempotency_key
            )
        except IdempotencyConflict:
            raise _conflict("IDEMPOTENCY_CONFLICT", "Idempotency key conflicts.") from None
        except ClassroomNotFound:
            raise _not_found() from None
        except ClassroomReplayUnavailable:
            raise _conflict(
                "IDEMPOTENCY_RESULT_UNAVAILABLE", "Original receipt is unavailable."
            ) from None
    response.headers["Cache-Control"] = "no-store"
    response.status_code = 201 if created else 200
    return receipt


@router.patch(
    "/api/learning-units/{unit_id}/classroom/mode", dependencies=[Depends(require_dynamic_mode)]
)
async def set_classroom_mode_endpoint(
    unit_id: UUID,
    payload: ModeChange,
    response: Response,
    current: AuthenticatedSession = Depends(require_authenticated_session),
    idempotency_key: str = Header(min_length=16, max_length=128, alias="Idempotency-Key"),
    if_match_revision: int = Header(ge=1, alias="If-Match-Classroom-Revision"),
    sessions: async_sessionmaker[AsyncSession] = Depends(database_session_factory),
) -> dict[str, object]:
    async with sessions() as db:
        try:
            receipt, _ = await set_classroom_mode(
                db,
                owner_id=current.user.id,
                unit_id=unit_id,
                idempotency_key=idempotency_key,
                mode=payload.mode,
                enabled_roles=list(payload.enabled_roles),
                expected_revision=if_match_revision,
            )
        except IdempotencyConflict:
            raise _conflict("IDEMPOTENCY_CONFLICT", "Idempotency key conflicts.") from None
        except ClassroomVersionConflict as error:
            raise _conflict(
                "CLASSROOM_VERSION_CONFLICT",
                f"Classroom revision is now {error.current_revision}.",
            ) from None
        except ClassroomNotFound:
            raise _not_found() from None
        except ClassroomReplayUnavailable:
            raise _conflict(
                "IDEMPOTENCY_RESULT_UNAVAILABLE", "Original receipt is unavailable."
            ) from None
        except InvalidModeCombination:
            raise AuthFailure(
                422, "VALIDATION_ERROR", "Focus mode enables no companion roles."
            ) from None
    response.headers["Cache-Control"] = "no-store"
    return receipt


@router.post("/api/learning-units/{unit_id}/classroom/controls")
async def control_classroom(
    unit_id: UUID,
    payload: LearningControl,
    response: Response,
    current: AuthenticatedSession = Depends(require_authenticated_session),
    idempotency_key: str = Header(min_length=16, max_length=128, alias="Idempotency-Key"),
    if_match_revision: int = Header(ge=1, alias="If-Match-Classroom-Revision"),
    sessions: async_sessionmaker[AsyncSession] = Depends(database_session_factory),
    graph: KnowledgeGraphRepository = Depends(knowledge_graph_repository),
) -> dict[str, object]:
    async with sessions() as db:
        try:
            receipt, _ = await apply_classroom_control(
                db,
                owner_id=current.user.id,
                unit_id=unit_id,
                idempotency_key=idempotency_key,
                expected_revision=if_match_revision,
                action=payload.action,
                resource_type=payload.resource_type,
                target_node_id=payload.target_node_id,
                graph=graph,
            )
        except IdempotencyConflict:
            raise _conflict("IDEMPOTENCY_CONFLICT", "Idempotency key conflicts.") from None
        except ClassroomVersionConflict as error:
            raise _conflict(
                "CLASSROOM_VERSION_CONFLICT",
                f"Classroom revision is now {error.current_revision}.",
            ) from None
        except ClassroomControlConflict:
            raise _conflict("CLASSROOM_CONTROL_CONFLICT", "A detour is active.") from None
        except ClassroomNotFound:
            raise _not_found() from None
        except ClassroomReplayUnavailable:
            raise _conflict(
                "IDEMPOTENCY_RESULT_UNAVAILABLE", "Original receipt is unavailable."
            ) from None
        except (ClassroomControlInvalid, LearningEventInvalid, ProfileEventSchemaError):
            raise AuthFailure(422, "VALIDATION_ERROR", "Learning control is invalid.") from None
        except LearningEventNotFound:
            raise _not_found() from None
    response.headers["Cache-Control"] = "no-store"
    return receipt


@router.post(
    "/api/learning-units/{unit_id}/classroom/messages",
    response_model=None,
    deprecated=True,
    dependencies=[Depends(require_dynamic_mode), Depends(require_legacy_course_generation)],
    responses={409: {"description": "Legacy classroom speech has been retired."}},
)
async def stream_classroom_speech(unit_id: UUID) -> None:
    raise AuthFailure(409, "FREE_COURSE_DISABLED", "Legacy classroom speech has been retired.")


@router.post(
    "/api/learning-units/{unit_id}/classroom/scenes/{scene_key}/reexplanations",
    response_model=None,
    deprecated=True,
    dependencies=[Depends(require_dynamic_mode), Depends(require_legacy_course_generation)],
    responses={409: {"description": "Legacy scene generation has been retired."}},
)
async def stream_reexplanation(unit_id: UUID, scene_key: str) -> None:
    raise AuthFailure(409, "FREE_COURSE_DISABLED", "Legacy scene generation has been retired.")


@router.get(
    "/api/learning-units/{unit_id}/classroom/messages", dependencies=[Depends(require_dynamic_mode)]
)
async def get_classroom_messages(
    unit_id: UUID,
    response: Response,
    current: AuthenticatedSession = Depends(require_authenticated_session),
    after: int = Query(default=0, ge=0),
    sessions: async_sessionmaker[AsyncSession] = Depends(database_session_factory),
) -> dict[str, object]:
    async with sessions() as db:
        session, messages = await classroom_messages(
            db, owner_id=current.user.id, unit_id=unit_id, after=after
        )
        if session is None:
            raise _not_found()
        if after > session.message_cursor:
            raise _conflict(
                "MESSAGE_CURSOR_INVALID",
                "Message cursor exceeds the current classroom.",
            )
        payload = {
            "messages": [classroom_message_payload(message) for message in messages],
            "last_message_cursor": session.message_cursor,
        }
    response.headers["Cache-Control"] = "no-store"
    return payload


@router.get(
    "/api/classroom-operations/{operation_id}", dependencies=[Depends(require_dynamic_mode)]
)
async def get_classroom_operation(
    operation_id: UUID,
    response: Response,
    current: AuthenticatedSession = Depends(require_authenticated_session),
    sessions: async_sessionmaker[AsyncSession] = Depends(database_session_factory),
) -> dict[str, object]:
    async with sessions() as db:
        operation = await owned_classroom_operation(
            db, owner_id=current.user.id, operation_id=operation_id
        )
        if operation is None:
            raise AuthFailure(404, "NOT_FOUND", "Resource not found.")
        payload = classroom_operation_payload(operation)
    response.headers["Cache-Control"] = "no-store"
    return payload
