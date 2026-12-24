"""Bounded revision impact, private staging and atomic full replacement; no external calls."""

from typing import Any, cast
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.free_course_revision import (
    FreeCourseRevision,
    FreeCourseRevisionPlan,
    FreeCourseRevisionStage,
)
from app.models.free_course_writes import FreeCourseOperation
from app.services.free_course_snapshots import (
    SnapshotError,
    SnapshotRepository,
    digest,
)


async def context(db: AsyncSession, oid: UUID) -> FreeCourseRevision | None:
    op = await db.get(FreeCourseOperation, oid)
    if op is None or op.kind not in ("revise_scene", "adjust_outline", "clarify"):
        return None
    return cast(
        FreeCourseRevision | None,
        await db.scalar(select(FreeCourseRevision).where(FreeCourseRevision.operation_id == oid)),
    )


async def preview(
    db: AsyncSession,
    owner: UUID,
    cid: UUID,
    *,
    kind: str,
    base: int | None,
    scene_id: UUID | None = None,
) -> dict[str, Any]:
    if (
        kind not in ("revise_scene", "adjust_outline")
        or (base is not None and (type(base) is not int or base < 1))
        or (base is None and kind == "revise_scene")
    ):
        raise SnapshotError("INVALID_REVISION_INPUT")
    repo = SnapshotRepository(db, owner)
    course = await repo.get_course(cid)
    if course["head_version"] != base:
        raise SnapshotError("STALE_COURSE_VERSION")
    if base is None:
        plan = {"scenes": []}
    else:
        manifest = await repo.get_version(cid, base)
        plan = await repo.get_plan(cid, UUID(manifest["plan_id"]))
    ids = [s["scene_id"] for s in plan["scenes"]]
    if (kind == "revise_scene" and str(scene_id) not in ids) or (
        kind == "adjust_outline" and scene_id is not None
    ):
        raise SnapshotError("NOT_FOUND")
    affected = set(ids) if kind == "adjust_outline" else {str(scene_id)}
    for s in plan["scenes"]:
        if set(s["depends_on"]) & affected:
            affected.add(s["scene_id"])
    value = dict(
        course_id=str(cid),
        base_head_version=base,
        kind=kind,
        affected_scene_ids=[i for i in ids if i in affected],
        requires_outline_adjustment=kind == "adjust_outline",
        max_attempts=13,
        max_seconds=600,
    )
    return {**value, "impact_digest": digest("revision-impact", **value)}


async def stages(db: AsyncSession, oid: UUID) -> dict[str, FreeCourseRevisionStage]:
    return {
        str(s.scene_id): s
        for s in (
            await db.scalars(
                select(FreeCourseRevisionStage).where(FreeCourseRevisionStage.operation_id == oid)
            )
        ).all()
    }


async def plan_binding(db: AsyncSession, oid: UUID) -> UUID | None:
    return cast(
        UUID | None,
        await db.scalar(
            select(FreeCourseRevisionPlan.plan_id).where(FreeCourseRevisionPlan.operation_id == oid)
        ),
    )


class Revisions:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]):
        self.sessions = sessions

    async def impact(
        self, owner: UUID, cid: UUID, *, kind: str, base: int | None, scene_id: UUID | None = None
    ) -> dict[str, Any]:
        async with self.sessions() as db:
            return await preview(db, owner, cid, kind=kind, base=base, scene_id=scene_id)
