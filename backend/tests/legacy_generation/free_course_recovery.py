"""Legacy explicit continuation for historical generation fixtures."""

from copy import deepcopy
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.free_course import FreeCourseRequest
from app.models.free_course_progress import FreeCourseStep
from app.models.free_course_recovery import FreeCourseOperationSource
from app.models.free_course_scheduler import FreeCourseAttempt, FreeCourseSettlement
from app.models.free_course_writes import FreeCourseOperation
from app.services.free_course_operations import ACTIVE, POLICY, HistoricalOperations, Lease
from app.services.free_course_snapshots import (
    SCHEMA,
    SnapshotError,
    SnapshotRepository,
    WriteFence,
    digest,
)
from app.services.free_scene_availability import read_availability


class Recovery(HistoricalOperations):
    tutor_allowed = False

    async def _unresolved(self, db: AsyncSession, owner: UUID) -> bool:
        return (
            await db.scalar(
                select(FreeCourseAttempt.id)
                .outerjoin(
                    FreeCourseSettlement, FreeCourseSettlement.attempt_id == FreeCourseAttempt.id
                )
                .where(FreeCourseAttempt.user_id == owner, FreeCourseSettlement.id.is_(None))
            )
            is not None
        )

    async def start(
        self,
        owner: UUID,
        cid: UUID,
        *,
        kind: str,
        source_operation_id: UUID,
        expected_head: int | None,
        key: str,
        supplement: str | None = None,
    ) -> dict[str, Any]:
        if kind not in ("resume", "clarify"):
            raise SnapshotError("OPERATION_KIND_INVALID")
        if expected_head is not None and (type(expected_head) is not int or expected_head < 1):
            raise SnapshotError("STALE_COURSE_VERSION")
        if (kind == "resume" and supplement is not None) or (
            kind == "clarify"
            and (
                not isinstance(supplement, str) or not supplement.strip() or len(supplement) > 4000
            )
        ):
            raise SnapshotError("INVALID_OPERATION_INPUT")
        route = f"/api/free-courses/{cid}/operations"
        fingerprint = digest(
            "explicit-operation",
            kind=kind,
            source_operation_id=str(source_operation_id),
            expected_head=expected_head,
            supplement=supplement,
        )
        async with self.sessions() as db, db.begin():
            repo = SnapshotRepository(db, owner)
            await repo._owner_lock()
            course = await repo._course(cid, lock=True)
            replay = await repo._receipt(route, key, fingerprint)
            if replay is not None:
                return replay
            source = await repo._operation(cid, source_operation_id)
            if source.state in ACTIVE:
                raise SnapshotError("OPERATION_ACTIVE")
            if source.kind == "tutor_turn" or source.policy_snapshot != POLICY:
                raise SnapshotError("OPERATION_KIND_INVALID")
            if await db.scalar(
                select(FreeCourseOperation.id).where(
                    FreeCourseOperation.user_id == owner, FreeCourseOperation.state.in_(ACTIVE)
                )
            ):
                raise SnapshotError("OPERATION_ACTIVE")
            if await self._unresolved(db, owner):
                raise SnapshotError("OUTCOME_UNRESOLVED")
            await repo._expected(course, expected_head)
            latest = await db.scalar(
                select(FreeCourseOperation.id)
                .where(
                    FreeCourseOperation.user_id == owner,
                    FreeCourseOperation.course_id == cid,
                    FreeCourseOperation.kind != "tutor_turn",
                )
                .order_by(FreeCourseOperation.created_at.desc(), FreeCourseOperation.id.desc())
                .limit(1)
            )
            if latest != source.id:
                raise SnapshotError("STALE_SOURCE_OPERATION")
            if kind == "clarify" and source.state != "awaiting_clarification":
                raise SnapshotError("CLARIFICATION_NOT_REQUIRED")
            from legacy_generation.free_course_revision import context as revision_context

            source_revision = await revision_context(db, source.id) if kind == "clarify" else None
            request = await db.get(FreeCourseRequest, source.request_id)
            if request is None:
                raise SnapshotError("SNAPSHOT_CORRUPT")
            await repo.get_request(cid, request.version)
            # resume binds the same immutable original request/plan. It never invents a new
            # source, relabels an old candidate or copies a ready scene into another plan.
            recoverable: list[dict[str, Any]] | None = None
            plan_id: UUID | None = None
            if kind == "resume" and expected_head is not None:
                manifest = await repo.get_version(cid, expected_head)
                plan_id = UUID(manifest["plan_id"])
                plan = await repo.get_plan(cid, plan_id)
                if plan["request_id"] != str(request.id):
                    raise SnapshotError("STALE_SOURCE_OPERATION")
                availability = await read_availability(db, owner, cid, version=expected_head)
                missing = {
                    s["scene_id"] for s in availability["scenes"] if s["content_state"] != "ready"
                }
                if any(
                    s["scene_version_id"] is not None and s["scene_id"] in missing
                    for s in manifest["scenes"]
                ):
                    raise SnapshotError("HEAD_NOT_RECOVERABLE")
                # A ready descendant cannot be silently regenerated by a missing predecessor.
                affected = set(missing)
                for scene in plan["scenes"]:
                    if set(scene["depends_on"]) & affected:
                        affected.add(scene["scene_id"])
                if affected != missing:
                    raise SnapshotError("HEAD_NOT_RECOVERABLE")
                recoverable = [s for s in plan["scenes"] if s["scene_id"] in missing]
                if not recoverable:
                    raise SnapshotError("NOTHING_TO_RESUME")
            if kind == "clarify":
                if expected_head is not None and (
                    source_revision is None
                    or source_revision.kind != "adjust_outline"
                    or source_revision.base_head != expected_head
                ):
                    raise SnapshotError("STALE_COURSE_VERSION")
                number = await db.scalar(
                    select(func.max(FreeCourseRequest.version)).where(
                        FreeCourseRequest.course_id == cid, FreeCourseRequest.user_id == owner
                    )
                )
                payload = dict(
                    request_text=supplement,
                    kind="adjustment",
                    profile_id=str(request.profile_id) if request.profile_id else None,
                    profile_version=request.profile_version,
                    evidence_snapshot=deepcopy(request.evidence_snapshot),
                    nonsecret_config_snapshot=deepcopy(request.nonsecret_config_snapshot),
                    parent_request_id=str(request.id),
                )
                request = FreeCourseRequest(
                    user_id=owner,
                    course_id=cid,
                    version=(number or 0) + 1,
                    schema_version=SCHEMA,
                    digest=digest("request", **payload),
                    **{
                        **payload,
                        "profile_id": request.profile_id,
                        "parent_request_id": request.id,
                    },
                )
                db.add(request)
                await db.flush()
            used = await self.budget(db, cid, source.id)
            if (
                used["course_attempts"] >= 40
                or used["course_input"] >= 600000
                or used["course_output"] >= 144000
            ):
                raise SnapshotError("BUDGET_EXHAUSTED")
            op = FreeCourseOperation(
                user_id=owner,
                course_id=cid,
                request_id=request.id,
                kind=kind,
                state="queued",
                base_head_version=expected_head,
                config_snapshot=deepcopy(source.config_snapshot),
                policy_snapshot=deepcopy(POLICY),
            )
            db.add(op)
            await db.flush()
            db.add(
                FreeCourseOperationSource(
                    user_id=owner, course_id=cid, operation_id=op.id, source_operation_id=source.id
                )
            )
            if source_revision is not None:
                from app.models.free_course_revision import FreeCourseRevision

                db.add(
                    FreeCourseRevision(
                        user_id=owner,
                        course_id=cid,
                        operation_id=op.id,
                        kind=source_revision.kind,
                        base_head=source_revision.base_head,
                        instruction=supplement or "",
                        impact_json=deepcopy(source_revision.impact_json),
                        impact_digest=source_revision.impact_digest,
                    )
                )
            if recoverable is None:
                db.add(
                    FreeCourseStep(
                        user_id=owner,
                        course_id=cid,
                        operation_id=op.id,
                        step_key="plan",
                        state="pending",
                    )
                )
            else:
                for scene in recoverable:
                    db.add(
                        FreeCourseStep(
                            user_id=owner,
                            course_id=cid,
                            operation_id=op.id,
                            plan_id=plan_id,
                            scene_id=UUID(scene["scene_id"]),
                            step_key="scene:" + scene["scene_key"],
                            state="pending",
                        )
                    )
            await self._event(db, Lease(owner, cid, WriteFence(op.id, 0, uuid4())), "queued", {})
            return await repo._record(
                cid,
                route,
                key,
                fingerprint,
                dict(course_id=str(cid), operation_id=str(op.id)),
                status_code=202,
            )
