"""Persistent capacity and settlement shared by both course branches."""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.course_step_store import (
    StepConflict,
    StepLease,
    document_digest,
    lock_attempt,
    one,
    query,
)


class DispatchUnavailable(StepConflict):
    """A grant or capacity pool cannot authorize a request."""


class GrantUnavailable(DispatchUnavailable):
    """An explicit authorization cannot cover the proposed dispatch."""

    def __init__(self, code: str):
        super().__init__("grant unavailable")
        self.code = code


def check_grant(
    grant: RowMapping | None,
    *,
    calls: int = 0,
    prompt_bytes: int = 0,
    tokens: int = 0,
) -> None:
    if grant is None or not grant["current"] or grant["revoked"]:
        raise GrantUnavailable("TRIAL_AUTHORIZATION_UNAVAILABLE")
    for counter, limit, increment, code in (
        ("calls", grant["call_limit"], calls, "TRIAL_CALL_LIMIT"),
        ("bytes", grant["byte_limit"], prompt_bytes, "TRIAL_INPUT_LIMIT"),
        ("tokens", grant["token_limit"], tokens, "TRIAL_TOKEN_LIMIT"),
    ):
        if limit is None:
            if grant["authorization_kind"] != "product":
                raise GrantUnavailable("TRIAL_AUTHORIZATION_UNAVAILABLE")
            continue
        if grant[f"used_{counter}"] + grant[f"reserved_{counter}"] + increment > limit:
            raise GrantUnavailable(code)


class CapacityBusy(DispatchUnavailable):
    """Live attempts occupy the slots. No reservation has been made."""


@dataclass(frozen=True)
class Reservation:
    attempt: UUID
    grant: UUID
    pools: tuple[UUID, UUID, UUID, UUID]
    input_bytes: int
    max_tokens: int


async def _lock_capacity(
    db: AsyncSession, grant: UUID, pools: tuple[UUID, ...]
) -> tuple[RowMapping, Sequence[RowMapping]]:
    authorization = await one(
        db,
        """
        SELECT *, expires_at > clock_timestamp() AS current
        FROM om_run_grants WHERE id = :grant FOR UPDATE
    """,
        grant=grant,
    )
    if authorization is None:
        raise GrantUnavailable("TRIAL_AUTHORIZATION_UNAVAILABLE")
    locked = (
        (
            await query(
                db,
                """
        SELECT * FROM om_run_pools WHERE id = ANY(CAST(:pools AS uuid[])) ORDER BY id FOR UPDATE
    """,
                pools=list(pools),
            )
        )
        .mappings()
        .all()
    )
    if {pool["scope"] for pool in locked} != {"deployment", "provider", "owner", "course"}:
        raise DispatchUnavailable("incomplete capacity pools")
    return authorization, locked


async def reserve_dispatch(db: AsyncSession, reservation: Reservation) -> None:
    """Run before writing the business attempt in the same transaction."""
    grant, pools = await _lock_capacity(db, reservation.grant, reservation.pools)
    check_grant(grant, calls=1, prompt_bytes=reservation.input_bytes, tokens=reservation.max_tokens)
    if len(pools) != 4 or reservation.input_bytes <= 0 or reservation.max_tokens <= 0:
        raise DispatchUnavailable("invalid reservation")
    busy = False
    for pool in pools:
        # Unknown and detached attempts keep their slots. Full capacity is
        # temporary for independent jobs, even when no live holder remains.
        count = await one(
            db,
            "SELECT count(*) AS used FROM om_run_slots WHERE pool_id=:pool",
            pool=pool["id"],
        )
        if pool["paused"] or count is None:
            raise DispatchUnavailable("capacity unavailable")
        busy |= count["used"] >= pool["capacity"]
    if busy:
        raise CapacityBusy("capacity unavailable")
    await query(
        db,
        """
        INSERT INTO om_run_settlements
            (attempt_id, grant_id, reserved_bytes, reserved_tokens, dispatch_state)
        VALUES (:attempt, :grant, :bytes, :tokens, 'reserved')
    """,
        attempt=reservation.attempt,
        grant=reservation.grant,
        bytes=reservation.input_bytes,
        tokens=reservation.max_tokens,
    )
    await query(
        db,
        """
        INSERT INTO om_run_slots (pool_id, attempt_id, lease_until)
        SELECT id, :attempt, clock_timestamp() + interval '45 seconds'
        FROM om_run_pools WHERE id = ANY(CAST(:pools AS uuid[]))
    """,
        attempt=reservation.attempt,
        pools=list(reservation.pools),
    )
    await query(
        db,
        """
        UPDATE om_run_grants SET reserved_calls = reserved_calls + 1,
                                 reserved_bytes = reserved_bytes + :bytes,
                                 reserved_tokens = reserved_tokens + :tokens
        WHERE id = :grant
    """,
        grant=reservation.grant,
        bytes=reservation.input_bytes,
        tokens=reservation.max_tokens,
    )


async def enter_dispatch(
    db: AsyncSession,
    lease: StepLease,
    step: UUID,
    dependencies: str,
    reservation: Reservation,
) -> None:
    grant, pools = await _lock_capacity(db, reservation.grant, reservation.pools)
    # The reservation already contributes its usage. Recheck current explicit
    # authorization before converting it to the unique dispatch intent.
    check_grant(grant)
    if any(pool["paused"] for pool in pools):
        raise DispatchUnavailable("dispatch disabled")
    _, branch, record, attempt = await lock_attempt(
        db, lease, step, dependencies, reservation.attempt
    )
    if await one(
        db,
        """
        SELECT 1 FROM om_run_attempts WHERE owner_id=:owner AND job_id=:job
          AND state='unknown' LIMIT 1
    """,
        **lease.scope.params(),
    ):
        raise DispatchUnavailable("unresolved request")
    if (
        branch["grant_id"] != reservation.grant
        or record["state"] != "running"
        or attempt["state"] != "reserved"
        or not attempt["within_deadline"]
    ):
        raise StepConflict("reservation is no longer active")
    await commit_dispatch_intent(db, reservation)
    await query(
        db,
        "UPDATE om_run_attempts SET state = 'dispatching' WHERE id = :attempt",
        attempt=reservation.attempt,
    )


async def commit_dispatch_intent(db: AsyncSession, reservation: Reservation) -> None:
    """Caller holds capacity and the owner-scoped live execution fence."""
    transitioned = await one(
        db,
        """
        UPDATE om_run_settlements
        SET dispatch_state = 'dispatching', dispatched_at = clock_timestamp()
        WHERE attempt_id = :attempt AND grant_id = :grant AND dispatch_state = 'reserved'
          AND detached_at IS NULL AND reserved_bytes = :bytes AND reserved_tokens = :tokens
          AND ARRAY(SELECT pool_id FROM om_run_slots WHERE attempt_id = :attempt ORDER BY pool_id)
              = CAST(:pools AS uuid[])
        RETURNING attempt_id
    """,
        attempt=reservation.attempt,
        grant=reservation.grant,
        bytes=reservation.input_bytes,
        tokens=reservation.max_tokens,
        pools=sorted(reservation.pools),
    )
    if transitioned is None:
        raise StepConflict("reservation already consumed or detached")


@dataclass(frozen=True)
class TerminalReceipt:
    """Trusted terminal evidence from the backend adapter or reconciliation."""

    evidence: str
    calls: int
    input_bytes: int
    tokens: int | None

    def digest(self) -> str:
        return document_digest([self.evidence, self.calls, self.input_bytes, self.tokens])


async def terminal_recorded(db: AsyncSession, attempt: UUID, receipt: TerminalReceipt) -> bool:
    """Check the independent ledger even when the job was deleted or the lease expired."""
    entry = await one(
        db,
        """
        SELECT dispatch_state, released_at, settled_at, receipt_digest, input_bytes
        FROM om_run_settlements WHERE attempt_id=:attempt FOR UPDATE
    """,
        attempt=attempt,
    )
    if entry is None:
        raise StepConflict("unknown settlement")
    if entry["dispatch_state"] in {"dispatching", "unknown"}:
        return False
    if entry["dispatch_state"] != "returned" or entry["released_at"] is None:
        raise StepConflict("conflicting terminal state")
    if entry["settled_at"] is not None:
        if entry["receipt_digest"] != receipt.digest():
            raise StepConflict("conflicting settlement receipt")
        return True
    if entry["input_bytes"] != receipt.input_bytes:
        raise StepConflict("conflicting partial receipt")
    return receipt.tokens is None


async def _lock_settlement(db: AsyncSession, attempt: UUID) -> RowMapping:
    initial = await one(
        db,
        """
        SELECT grant_id FROM om_run_settlements WHERE attempt_id = :attempt
    """,
        attempt=attempt,
    )
    if initial is None:
        raise StepConflict("unknown settlement")
    grant = initial["grant_id"]
    await one(db, "SELECT id FROM om_run_grants WHERE id = :grant FOR UPDATE", grant=grant)
    await query(
        db,
        """
        SELECT p.id FROM om_run_pools p JOIN om_run_slots sl ON sl.pool_id = p.id
        WHERE sl.attempt_id = :attempt ORDER BY p.id FOR UPDATE OF p
    """,
        attempt=attempt,
    )
    entry = await one(
        db,
        """
        SELECT * FROM om_run_settlements WHERE attempt_id = :attempt FOR UPDATE
    """,
        attempt=attempt,
    )
    if entry is None:
        raise StepConflict("unknown settlement")
    return entry


async def release_ended(db: AsyncSession, attempt: UUID) -> None:
    """A trusted terminal response proves execution ended even if billing cannot commit."""
    entry = await _lock_settlement(db, attempt)
    if entry["dispatch_state"] in {"dispatching", "unknown"}:
        await _release_ended(db, attempt, entry)


async def _release_ended(db: AsyncSession, attempt: UUID, entry: RowMapping) -> bool:
    if entry["released_at"] is not None:
        return False
    await query(
        db,
        """
        UPDATE om_run_settlements SET released_at=clock_timestamp(),
          end_evidence='execution_ended' WHERE attempt_id=:attempt
    """,
        attempt=attempt,
    )
    await query(db, "DELETE FROM om_run_slots WHERE attempt_id=:attempt", attempt=attempt)
    return True


async def settle_dispatch(db: AsyncSession, attempt: UUID, receipt: TerminalReceipt) -> bool:
    """Once-only accounting, including after business deletion. Holds no business locks."""
    entry = await _lock_settlement(db, attempt)
    grant = entry["grant_id"]
    digest = receipt.digest()
    if entry["settled_at"] is not None:
        if entry["receipt_digest"] != digest:
            raise StepConflict("conflicting settlement receipt")
        return False
    if receipt.evidence == "execution_ended":
        if entry["dispatch_state"] not in {"unknown", "dispatching"} or (
            receipt.calls,
            receipt.input_bytes,
            receipt.tokens,
        ) != (0, 0, None):
            raise StepConflict("invalid end evidence")
        return await _release_ended(db, attempt, entry)
    partial = entry["dispatch_state"] == "returned"
    if partial and receipt.evidence != "provider_terminal":
        raise StepConflict("cannot undo a confirmed return")
    if receipt.evidence in {"detached_reservation", "cancelled_reservation"}:
        valid = (
            (entry["detached_at"] is not None or receipt.evidence == "cancelled_reservation")
            and entry["dispatch_state"] == "reserved"
            and (receipt.calls, receipt.input_bytes, receipt.tokens) == (0, 0, 0)
        )
    elif receipt.evidence == "provider_not_accepted":
        valid = entry["dispatch_state"] in {"dispatching", "unknown"} and (
            receipt.calls,
            receipt.input_bytes,
            receipt.tokens,
        ) == (0, 0, 0)
    else:
        valid = (
            receipt.evidence == "provider_terminal"
            and receipt.calls == 1
            and entry["dispatch_state"] in {"dispatching", "unknown", "returned"}
            and receipt.input_bytes == entry["reserved_bytes"]
            and (receipt.tokens is None or receipt.tokens >= 0)
        )
    if not valid:
        raise StepConflict("receipt cannot settle this reservation")
    if partial and receipt.tokens is None:
        return False
    # Confirmed return without complete usage consumes a call and the input bytes.
    # Keep the token reservation until trusted usage arrives.
    await query(
        db,
        """
        UPDATE om_run_grants SET
          reserved_calls = reserved_calls - :calls_reserved,
          reserved_bytes = reserved_bytes - :reserved_bytes,
          reserved_tokens = reserved_tokens - :reserved_tokens,
          used_calls = used_calls + :calls, used_bytes = used_bytes + :bytes,
          used_tokens = used_tokens + :tokens
        WHERE id = :grant
    """,
        grant=grant,
        calls_reserved=0 if partial else 1,
        reserved_bytes=0 if partial else entry["reserved_bytes"],
        reserved_tokens=entry["reserved_tokens"] if receipt.tokens is not None else 0,
        calls=0 if partial else receipt.calls,
        bytes=0 if partial else receipt.input_bytes,
        tokens=receipt.tokens or 0,
    )
    await query(db, "DELETE FROM om_run_slots WHERE attempt_id = :attempt", attempt=attempt)
    await query(
        db,
        """
        UPDATE om_run_settlements SET dispatch_state = :state,
          settled_at = CASE WHEN :complete THEN clock_timestamp() END,
          released_at = coalesce(released_at, clock_timestamp()),
          end_evidence = coalesce(end_evidence, :evidence), receipt_digest = :digest,
          calls = :calls, input_bytes = :bytes, tokens = :tokens WHERE attempt_id = :attempt
    """,
        attempt=attempt,
        state="returned" if receipt.calls else "unsent",
        evidence=receipt.evidence,
        complete=receipt.tokens is not None,
        digest=digest if receipt.tokens is not None else None,
        calls=receipt.calls if receipt.tokens is not None else None,
        bytes=receipt.input_bytes,
        tokens=receipt.tokens,
    )
    return True


async def record_return(
    db: AsyncSession,
    lease: StepLease,
    step: UUID,
    dependencies: str,
    attempt_id: UUID,
) -> bool:
    """Fence business progress and let only the first return increment usage."""
    _, _, record, attempt = await lock_attempt(db, lease, step, dependencies, attempt_id)
    receipt = await one(
        db,
        """
        SELECT dispatch_state FROM om_run_settlements
        WHERE attempt_id = :attempt AND detached_at IS NULL AND released_at IS NOT NULL FOR UPDATE
    """,
        attempt=attempt_id,
    )
    if (
        receipt is None
        or receipt["dispatch_state"] != "returned"
        or record["state"] != "running"
        or attempt["state"] not in {"dispatching", "returned"}
        or not attempt["within_deadline"]
    ):
        raise StepConflict("return cannot advance business step")
    if attempt["state"] == "returned":
        return False
    await query(
        db, "UPDATE om_run_attempts SET state = 'returned' WHERE id = :attempt", attempt=attempt_id
    )
    return True
