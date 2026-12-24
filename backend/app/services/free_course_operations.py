"""Durable legacy operation history and conservative cancellation, without a model worker."""

import json
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.free_course_progress import FreeCourseEvent, FreeCourseStep
from app.models.free_course_scheduler import (
    FreeCourseAttempt,
    FreeCourseCapacity,
    FreeCourseSettlement,
)
from app.models.free_course_tutor import FreeCourseTutorTurn
from app.models.free_course_writes import FreeCourseOperation
from app.services.free_course_contract import validate
from app.services.free_course_snapshots import (
    SnapshotError,
    SnapshotRepository,
    WriteFence,
    canonical,
    digest,
)
from app.services.free_scene_availability import EVENT_SCHEMA, _steps

POLICY = json.loads(Path(__file__).with_name("free_course_scheduler.policy.json").read_text())
ACTIVE = ("queued", "running", "cancel_requested")

TUTOR_POLICY = dict(
    kind="tutor_turn",
    version="free-course-tutor-v1",
    attempts=1,
    seconds=90,
    input_tokens=16000,
    output_tokens=2000,
    automatic_retries=0,
    format_repairs=0,
    shared_course_attempts=40,
    shared_course_input_tokens=600000,
    shared_course_output_tokens=144000,
)


FINITE_HEAD_PROMPT_VERSIONS = frozenset(
    {"head-goal-course-v1", "head-reuse-course-v1", "head-fixed-course-v1"}
)


@dataclass(frozen=True)
class Lease:
    owner: UUID
    course: UUID
    fence: WriteFence


class OperationLedger:
    """Append events and read budget facts under the caller's transaction."""

    async def _event(
        self, db: AsyncSession, lease: Lease, kind: str, payload: dict[str, Any]
    ) -> None:
        repo = SnapshotRepository(db, lease.owner)
        op = await repo._operation(lease.course, lease.fence.operation_id)
        if op.kind == "tutor_turn":
            turn = await db.scalar(
                select(FreeCourseTutorTurn).where(
                    FreeCourseTutorTurn.user_id == lease.owner,
                    FreeCourseTutorTurn.course_id == lease.course,
                    FreeCourseTutorTurn.operation_id == op.id,
                )
            )
            if turn is None:
                raise SnapshotError("NOT_FOUND")
            version = {
                "id": str(turn.course_version_id),
                "version": turn.binding_json["course_version"],
            }
        else:
            course = await repo.get_course(lease.course)
            version = (
                await repo.get_version(lease.course, course["head_version"])
                if course["head_version"]
                else None
            )
        seq = (
            await db.scalar(
                select(func.max(FreeCourseEvent.seq)).where(
                    FreeCourseEvent.operation_id == lease.fence.operation_id
                )
            )
            or 0
        ) + 1
        event = dict(
            schema_version="free-course-events-v1",
            operation_id=str(lease.fence.operation_id),
            seq=seq,
            type=kind,
            course_version=version["version"] if version else None,
            payload=payload,
        )
        if op.kind == "tutor_turn":
            validate("TutorEvent", event)
        else:
            Draft202012Validator(EVENT_SCHEMA).validate(event)
        if seq > 256 or len(canonical(event)) > 4096:
            raise SnapshotError("EVENT_LIMIT_EXCEEDED")
        db.add(
            FreeCourseEvent(
                user_id=lease.owner,
                course_id=lease.course,
                operation_id=lease.fence.operation_id,
                seq=seq,
                event_type=kind,
                course_version_id=UUID(version["id"]) if version else None,
                payload=payload,
            )
        )
        await db.flush()

    @staticmethod
    def _free(slot: FreeCourseCapacity) -> None:
        slot.state = "free"
        slot.user_id = slot.course_id = slot.operation_id = slot.pending_attempt_id = None
        slot.epoch = slot.expires_at = None

    async def _finish_cancel(
        self, db: AsyncSession, lease: Lease, op: FreeCourseOperation, *, only_if_idle: bool = False
    ) -> None:
        steps = await _steps(db, lease.owner, lease.course, op.id)
        slot = await db.scalar(
            select(FreeCourseCapacity)
            .where(FreeCourseCapacity.operation_id == op.id)
            .with_for_update()
        )
        pending = await db.scalar(
            select(FreeCourseAttempt.id)
            .outerjoin(
                FreeCourseSettlement, FreeCourseSettlement.attempt_id == FreeCourseAttempt.id
            )
            .where(FreeCourseAttempt.operation_id == op.id, FreeCourseSettlement.id.is_(None))
        )
        if only_if_idle and (slot is not None or pending is not None):
            return
        for step in steps:
            if step.state in ("pending", "running"):
                step.state, step.reason_code = "cancelled", "CANCELLED"
        if slot:
            if pending:
                slot.state, slot.pending_attempt_id = "quarantined", pending
            else:
                self._free(slot)
        op.state, op.reason_code = "cancelled", "CANCELLED"
        op.lease_token = op.lease_expires_at = None
        await self._event(db, lease, "done", {"state": "cancelled"})

    async def budget(self, db: AsyncSession, cid: UUID, oid: UUID) -> dict[str, int]:
        rows = (
            await db.execute(
                select(FreeCourseAttempt, FreeCourseSettlement)
                .outerjoin(
                    FreeCourseSettlement, FreeCourseSettlement.attempt_id == FreeCourseAttempt.id
                )
                .where(FreeCourseAttempt.course_id == cid)
            )
        ).all()
        result = dict(
            course_attempts=0,
            operation_attempts=0,
            course_input=0,
            course_output=0,
            operation_input=0,
            operation_output=0,
            transport_retry=0,
            format_repair=0,
        )
        for attempt, settled in rows:
            result["course_attempts"] += 1
            inp = (
                settled.input_tokens
                if settled and settled.input_tokens is not None
                else attempt.input_tokens
            )
            out = (
                settled.output_tokens
                if settled and settled.output_tokens is not None
                else attempt.output_tokens
            )
            result["course_input"] += inp
            result["course_output"] += out
            if attempt.operation_id == oid:
                result["operation_attempts"] += 1
                result["operation_input"] += inp
                result["operation_output"] += out
                if attempt.purpose in ("transport_retry", "format_repair"):
                    result[attempt.purpose] += 1
        return result


class HistoricalOperations(OperationLedger):
    """Read and stop owner-bound historical operations; never enqueue or dispatch."""

    tutor_allowed = True

    def __init__(self, sessions: async_sessionmaker[AsyncSession]):
        self.sessions = sessions

    async def cancel(
        self, owner: UUID, cid: UUID, oid: UUID, *, key: str, finish_if_idle: bool = False
    ) -> dict[str, Any]:
        route = f"/api/free-courses/{cid}/operations/{oid}/cancel"
        fingerprint = digest("cancel-operation", course_id=str(cid), operation_id=str(oid))
        async with self.sessions() as db, db.begin():
            repo = SnapshotRepository(db, owner)
            await repo._owner_lock()
            await repo._course(cid, lock=True)
            replay = await repo._receipt(route, key, fingerprint)
            if replay is not None and not finish_if_idle:
                return replay
            op = await repo._operation(cid, oid)
            if op.kind == "tutor_turn" and not self.tutor_allowed:
                raise SnapshotError("OPERATION_KIND_INVALID")
            if replay is None and op.state in ACTIVE and op.state != "cancel_requested":
                steps = await db.scalars(
                    select(FreeCourseStep)
                    .where(
                        FreeCourseStep.user_id == owner,
                        FreeCourseStep.course_id == cid,
                        FreeCourseStep.operation_id == oid,
                    )
                    .with_for_update()
                )
                for step in steps:
                    if step.state == "pending":
                        step.state, step.reason_code = "cancelled", "CANCELLED"
                op.state, op.cancel_requested_at = "cancel_requested", await repo._now()
                op.lease_epoch += 1
                op.lease_token = op.lease_expires_at = None
                await self._event(
                    db,
                    Lease(owner, cid, WriteFence(oid, op.lease_epoch, uuid4())),
                    "cancel_requested",
                    {"state": "cancel_requested"},
                )
            # The scheduler records attempts and capacity under the same owner lock.
            # Foreground trials can send before acquiring a fence. Only storage-only
            # records still need the original first-epoch check.
            if (
                finish_if_idle
                and op.state == "cancel_requested"
                and (
                    op.policy_snapshot in (POLICY, TUTOR_POLICY)
                    or (op.lease_epoch == 1 and not (op.policy_snapshot or op.config_snapshot))
                )
            ):
                await self._finish_cancel(
                    db,
                    Lease(owner, cid, WriteFence(oid, op.lease_epoch, uuid4())),
                    op,
                    only_if_idle=True,
                )
            if replay is not None:
                return replay
            await db.flush()
            result = await self._view(db, owner, cid, oid)
            return await repo._record(cid, route, key, fingerprint, result, status_code=200)

    async def read_operation(self, owner: UUID, cid: UUID, oid: UUID) -> dict[str, Any]:
        """Read-only, repeatable snapshot. No lease, send, receipt, resume or settlement writes."""
        async with self.sessions() as db, db.begin():
            # SET TRANSACTION must be the first statement. No locks or mutation are acquired.
            await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            return await self._view(db, owner, cid, oid)

    async def _view(self, db: AsyncSession, owner: UUID, cid: UUID, oid: UUID) -> dict[str, Any]:
        repo = SnapshotRepository(db, owner)
        course = await repo.get_course(cid)
        op = await db.scalar(
            select(FreeCourseOperation).where(
                FreeCourseOperation.user_id == owner,
                FreeCourseOperation.course_id == cid,
                FreeCourseOperation.id == oid,
            )
        )
        if op is None or (op.kind == "tutor_turn" and not self.tutor_allowed):
            raise SnapshotError("NOT_FOUND")
        steps = (
            await db.scalars(
                select(FreeCourseStep)
                .where(
                    FreeCourseStep.user_id == owner,
                    FreeCourseStep.course_id == cid,
                    FreeCourseStep.operation_id == oid,
                )
                .order_by(FreeCourseStep.created_at, FreeCourseStep.step_key)
            )
        ).all()
        prompt_version = op.config_snapshot.get("prompt_version")
        execution_mode = None
        if prompt_version in FINITE_HEAD_PROMPT_VERSIONS:
            execution_mode = "finite_head_foreground"
        elif prompt_version in (
            "stack-lifo-course-v1",
            "stack-learner-evidence-v1",
            "stack-learner-evidence-v2",
            "stack-learner-evidence-v3",
            "stack-boundaries-multiscene-v1",
            "stack-boundaries-fixed-outline-v1",
            "stack-boundaries-practice-evidence-v1",
            "stack-goal-selection-v1",
        ):
            execution_mode = "finite_stack_foreground"
        elif prompt_version in ("queue-fifo-course-v1", "queue-fifo-q01-revision-v1"):
            execution_mode = "finite_queue_foreground"
        elif prompt_version in (
            "binary-search-course-v1",
            "binary-search-revision-v1",
            "binary-search-program-frames-v1",
        ):
            execution_mode = "finite_binary_search_foreground"
        b = await self.budget(db, cid, oid)
        unknown = await db.scalar(
            select(FreeCourseAttempt.id)
            .outerjoin(
                FreeCourseSettlement, FreeCourseSettlement.attempt_id == FreeCourseAttempt.id
            )
            .where(
                FreeCourseAttempt.operation_id == oid,
                (
                    FreeCourseSettlement.input_tokens.is_(None)
                    | FreeCourseSettlement.output_tokens.is_(None)
                ),
            )
        )
        last = (
            await db.scalar(
                select(func.max(FreeCourseEvent.seq)).where(FreeCourseEvent.operation_id == oid)
            )
            or 0
        )
        return dict(
            operation_id=str(oid),
            course_id=str(cid),
            kind=op.kind,
            state=op.state,
            base_head_version=op.base_head_version,
            head_version=course["head_version"],
            last_event_id=last,
            deadline_at=op.deadline_at.isoformat(),
            reason_code=op.reason_code,
            clarification_questions=deepcopy(op.clarification_questions),
            request_id=str(op.request_id),
            steps=[
                dict(
                    step_key=s.step_key,
                    scene_id=str(s.scene_id) if s.scene_id else None,
                    state=s.state,
                    reason_code=s.reason_code,
                )
                for s in steps
            ],
            **({"execution_mode": execution_mode} if execution_mode else {}),
            budget=None
            if execution_mode
            else dict(
                attempts_used=b["operation_attempts"],
                attempts_remaining=max(
                    0, (1 if op.kind == "tutor_turn" else 13) - b["operation_attempts"]
                ),
                course_attempts_remaining=max(0, 40 - b["course_attempts"]),
                input_tokens_charged=b["operation_input"],
                output_tokens_charged=b["operation_output"],
                usage_unknown=unknown is not None,
                input_tokens_remaining=max(
                    0, (16000 if op.kind == "tutor_turn" else 200000) - b["operation_input"]
                ),
                output_tokens_remaining=max(
                    0, (2000 if op.kind == "tutor_turn" else 48000) - b["operation_output"]
                ),
                course_input_tokens_remaining=max(0, 600000 - b["course_input"]),
                course_output_tokens_remaining=max(0, 144000 - b["course_output"]),
            ),
        )
