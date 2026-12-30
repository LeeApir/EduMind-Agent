"""Verify a confirmed browser snapshot against the committed offline binding."""

from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.auth import AuthenticatedSession, AuthFailure, require_account
from app.core.database import database_session_factory

router = APIRouter(prefix="/api/history-recovery", include_in_schema=False)


class RecoveryProof(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation: UUID
    source: UUID
    course: UUID
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    tab: str = Field(min_length=1, max_length=160)


@router.post("/verify")
async def verify_recovery(
    payload: RecoveryProof,
    request: Request,
    response: Response,
    current: AuthenticatedSession = Depends(require_account),
    sessions: async_sessionmaker[AsyncSession] = Depends(database_session_factory),
):
    if not getattr(request.app.state, "history_recovery_enabled", False):
        raise AuthFailure(404, "NOT_FOUND", "Recovery unavailable.")
    async with sessions() as db:
        authorized = await db.scalar(
            text("""
            SELECT EXISTS (
                SELECT 1 FROM history_bindings b
                CROSS JOIN LATERAL jsonb_array_elements(b.manifest->'snapshots') snapshot
                WHERE b.operation_id=:operation AND b.target_id=:target
                  AND snapshot->>'source'=CAST(:source AS text)
                  AND snapshot->>'course'=CAST(:course AS text)
                  AND snapshot->>'digest'=:digest AND snapshot->>'tab'=:tab
                  AND snapshot->>'origin'=:origin
                  AND EXISTS (
                      SELECT 1 FROM history_binding_rows r WHERE r.operation_id=b.operation_id
                      AND r.source_id=CAST(:source AS uuid)
                      AND ((r.table_name='free_courses' AND r.row_key->>'id'=CAST(:course AS text))
                           OR (r.table_name='om_course_jobs'
                               AND r.row_key->>'id'=b.manifest->'jobs'->>CAST(:course AS text)))
                  )
                  AND (
                      EXISTS (SELECT 1 FROM free_courses WHERE id=CAST(:course AS uuid)
                              AND user_id=b.target_id)
                      OR EXISTS (SELECT 1 FROM om_course_jobs WHERE course_id=CAST(:course AS uuid)
                                 AND user_id=b.target_id)
                  )
            )
        """),
            dict(
                operation=payload.operation,
                target=current.user.id,
                source=str(payload.source),
                course=str(payload.course),
                digest=payload.digest,
                tab=payload.tab,
                origin=request.headers.get("origin"),
            ),
        )
    if not authorized:
        raise AuthFailure(404, "NOT_FOUND", "Recovery unavailable.")
    response.headers["Cache-Control"] = "no-store"
    return {"owner": str(current.user.id)}
