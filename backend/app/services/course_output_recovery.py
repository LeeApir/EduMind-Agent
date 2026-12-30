"""Content-free checkpoints and bounded recovery for confirmed output truncation."""

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.course_step_store import one

COMPACT = {
    "outline": "Use concise titles and short key points while keeping all required teaching goals.",
    "content": "Use concise prose and remove decorative or duplicate markup and comments. "
               "Preserve the scene type, teaching objectives and all required interactions.",
    "actions": "Shorten the narration and omit only optional effects. Preserve all required "
               "targets and a complete, useful teacher explanation.",
    "handout": "Use concise paragraphs. Preserve the required sections, outline mappings, "
               "case references and complete reflection.",
}


def key(kind: str, order: int) -> str:
    return f"{kind}:{order}"


def read(progress: dict, kind: str, order: int, revision: int) -> dict | None:
    history = progress.get("output_recovery")
    value = history.get(key(kind, order)) if isinstance(history, dict) else None
    if (
        not isinstance(value, dict) or value.get("revision") != revision
        or type(value.get("limit")) is not int or value["limit"] <= 0
        or type(value.get("compact")) is not bool or not isinstance(value.get("attempt"), str)
        or not isinstance(value.get("dependencies"), str)
    ):
        return None
    return value


async def known_truncation(
    db: AsyncSession, *, owner: UUID, job: UUID, grant: UUID, attempt: UUID,
) -> bool:
    return await one(
        db,
        """
        SELECT 1 FROM om_run_attempts a JOIN om_run_settlements r
            ON r.attempt_id=a.settlement_ref
        WHERE a.id=:attempt AND a.owner_id=:owner AND a.job_id=:job
          AND r.grant_id=:grant AND r.detached_at IS NULL
          AND r.dispatch_state='returned' AND r.settled_at IS NOT NULL
          AND r.calls=1 AND r.tokens<=r.reserved_tokens
          AND a.result_code='OUTPUT_TRUNCATED'
        """,
        owner=owner, job=job, grant=grant, attempt=attempt,
    ) is not None


async def legacy_checkpoint(
    db: AsyncSession, *, owner: UUID, job: UUID, grant: UUID, kind: str, order: int,
    revision: int,
) -> dict[str, Any] | None:
    """Recover the exact legacy output ceiling from a verified, settled attempt."""
    row = await one(
        db,
        """
        SELECT a.id, s.dependency_digest, r.reserved_tokens-r.reserved_bytes AS cap
        FROM om_run_steps s JOIN om_run_attempts a ON a.step_id=s.id
        JOIN om_run_settlements r ON r.attempt_id=a.settlement_ref
        WHERE s.owner_id=:owner AND s.job_id=:job AND s.plan_revision=:revision
          AND s.kind=:kind AND s.scene_order=:scene AND s.state='paused'
          AND a.attempt_no=(SELECT max(x.attempt_no) FROM om_run_attempts x WHERE x.step_id=s.id)
          AND a.state='failed' AND a.result_code='OUTPUT_TRUNCATED'
          AND r.grant_id=:grant AND r.detached_at IS NULL
          AND r.dispatch_state='returned' AND r.settled_at IS NOT NULL
          AND r.calls=1 AND r.tokens<=r.reserved_tokens
          AND r.reserved_tokens-r.reserved_bytes IN (4096,8192)
        """,
        owner=owner, job=job, grant=grant, kind=kind, scene=order, revision=revision,
    )
    if row is None:
        return None
    return checkpoint(row["id"], row["dependency_digest"], revision, row["cap"], False)


def checkpoint(
    attempt: UUID, dependencies: str, revision: int, limit: int, compact: bool,
) -> dict[str, Any]:
    return {
        "attempt": str(attempt), "dependencies": dependencies, "revision": revision,
        "limit": limit, "compact": compact,
    }


def write(progress: dict, kind: str, order: int, value: dict) -> None:
    progress["output_recovery"] = {
        **progress.get("output_recovery", {}), key(kind, order): value,
    }
