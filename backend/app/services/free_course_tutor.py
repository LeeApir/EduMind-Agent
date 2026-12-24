"""Exact public-scene tutor contexts. No Provider or implicit model dispatch."""

from copy import deepcopy
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.free_course_evidence import FreeCourseAttestationRevocation
from app.models.free_course_tutor import FreeCourseTutorReply, FreeCourseTutorTurn
from app.models.learning_state import LearningEvidence
from app.services.free_course_evidence import effective_evidence
from app.services.free_course_quality import visibility_state
from app.services.free_course_snapshots import (
    SnapshotError,
    SnapshotRepository,
    digest,
)
from app.services.free_scene_availability import read_ready_scene
from app.services.owned_learning import latest_profile


def identity(row: FreeCourseTutorTurn) -> str:
    return digest("tutor-context-v1", context=row.context_json, sources=row.sources_json)


async def preferences(db: AsyncSession, owner: UUID) -> dict[str, Any]:
    profile = await latest_profile(db, owner)
    result: dict[str, Any] = {}
    if profile is None:
        return result
    evidence = profile.evidence or {}
    for field in ("cognitive_style", "engineering_preference"):
        proofs = evidence.get(field)
        value = getattr(profile, field)
        explicit = (
            [
                p
                for p in proofs
                if isinstance(p, dict)
                and p.get("source")
                in ("initial_query", "learner_statement", "explicit_feedback", "manual_correction")
                and isinstance(p.get("confidence"), (int, float))
                and p["confidence"] > 0
            ]
            if isinstance(proofs, list)
            else []
        )
        if value is not None and explicit:
            result[field] = dict(
                value=deepcopy(value), source="student_declared", evidence=explicit
            )
    return result


async def check_sources(db: AsyncSession, owner: UUID, cid: UUID, sources: dict[str, Any]) -> bool:
    """Recheck all used source facts; a newer head alone does not erase valid history."""
    try:
        for binding in sources["scenes"]:
            actual = await read_ready_scene(
                db,
                owner,
                cid,
                version=binding["course_version"],
                scene_id=UUID(binding["scene_id"]),
            )
            if actual["scene_version_id"] != binding["scene_version_id"]:
                return False
        for exercise in sources["exercises"]:
            if await visibility_state(
                db, owner, cid, UUID(exercise["scene_version_id"]), exercise["anchor_id"]
            ):
                return False
            for aid in exercise["answer_attestations"]:
                rev = await db.scalar(
                    select(FreeCourseAttestationRevocation).where(
                        FreeCourseAttestationRevocation.user_id == owner,
                        FreeCourseAttestationRevocation.attestation_id == UUID(aid),
                    )
                )
                if rev and rev.reason_json.get("kind") == "confirmed_defect":
                    return False
        current = await preferences(db, owner)
        for p in sources["preferences"]:
            if digest("tutor-preference", value=current.get(p["field"])) != p["digest"]:
                return False
        for eid in sources["evidence_ids"]:
            row = await db.get(LearningEvidence, UUID(eid))
            if row is None or row.user_id != owner or not await effective_evidence(db, row):
                return False
    except SnapshotError:
        return False
    return True


class TutorTurns:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]):
        self.sessions = sessions


    async def read(self, owner: UUID, cid: UUID, tid: UUID) -> dict[str, Any]:
        async with self.sessions() as db:
            await SnapshotRepository(db, owner)._course(cid)
            turn = await db.scalar(
                select(FreeCourseTutorTurn).where(
                    FreeCourseTutorTurn.user_id == owner,
                    FreeCourseTutorTurn.course_id == cid,
                    FreeCourseTutorTurn.id == tid,
                )
            )
            if turn is None:
                raise SnapshotError("NOT_FOUND")
            if turn.context_digest != identity(turn):
                raise SnapshotError("SNAPSHOT_CORRUPT")
            op = await SnapshotRepository(db, owner)._operation(cid, turn.operation_id)
            reply = await db.scalar(
                select(FreeCourseTutorReply).where(FreeCourseTutorReply.turn_id == tid)
            )
            status = (
                "ready"
                if reply
                else {
                    "succeeded": "failed",
                    "cancel_requested": "running",
                    "partially_succeeded": "failed",
                    "awaiting_clarification": "failed",
                }.get(op.state, op.state)
            )
            reason = op.reason_code
            valid = await check_sources(db, owner, cid, turn.sources_json)
            if not valid:
                status, reason = "invalidated", "CONTEXT_UNAVAILABLE"
            if reply and reply.reply_digest != digest(
                "tutor-reply-v1", markdown=reply.markdown, anchor_refs=reply.anchor_refs
            ):
                raise SnapshotError("SNAPSHOT_CORRUPT")
            return dict(
                turn_id=str(tid),
                operation_id=str(op.id),
                binding=deepcopy(turn.binding_json),
                message=turn.message,
                status=status,
                markdown=reply.markdown if status == "ready" and reply else None,
                anchor_refs=deepcopy(reply.anchor_refs) if status == "ready" and reply else [],
                reason_code=reason,
            )
