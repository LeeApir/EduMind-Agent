"""Internal account-scoped state for the daily launcher. No credential or send path."""

import fcntl
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.course_step_store import one
from app.services.course_topics import StrictModel


class Purpose(StrEnum):
    CLASSROOM = "classroom"
    HANDOUT = "handout"
    BASIC_QUIZ = "basic_quiz"
    EXPLANATION = "explanation"
    VARIANT = "variant"
    PERSONALIZED = "personalized"
    EVALUATION = "evaluation"


class PricingEvidence(StrictModel):
    route: str
    currency: str
    unit: str
    tier: str
    capability_digest: str
    pricing_page_digest: str | None = None
    capability_page_digest: str | None = None
    source: str
    verified_at: AwareDatetime
    expires_at: AwareDatetime
    cache_hit_micros: int | None = Field(default=None, ge=0)
    input_micros: int = Field(ge=0)
    output_micros: int = Field(ge=0)

    def conditions(self) -> tuple[str, ...]:
        return self.route, self.currency, self.unit, self.tier, self.capability_digest


class CatalogState(StrictModel):
    accepted: PricingEvidence | None = None
    pending: PricingEvidence | None = None
    checked_at: AwareDatetime
    next_check_at: AwareDatetime
    source_available: bool
    recheck_required: bool = False


class DailyPreference(StrictModel):
    catalog: dict[str, CatalogState] = Field(default_factory=dict)
    routes: dict[Purpose, str] = Field(default_factory=dict)
    paused_purposes: set[Purpose] = Field(default_factory=set)
    paused: bool = True
    monthly_budget_micros: int | None = Field(default=None, ge=0)
    reminder_micros: int | None = Field(default=None, ge=0)


@dataclass(frozen=True, slots=True)
class PreferenceStore:
    directory: Path

    def _file(self, owner: UUID) -> Path:
        info = self.directory.stat()
        if self.directory.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Expected a private settings directory")
        return self.directory / f"{owner}.json"

    def read(self, owner: UUID) -> DailyPreference:
        path = self._file(owner)
        if path.is_symlink():
            raise ValueError("Unexpected settings symbolic link")
        if not path.exists():
            return DailyPreference()
        info = path.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > 65536:
            raise ValueError("Invalid private daily settings")
        return DailyPreference.model_validate_json(path.read_bytes())

    def update(self, owner: UUID, change: Callable[[DailyPreference], DailyPreference]) -> DailyPreference:
        path = self._file(owner)
        with os.fdopen(os.open(path.with_suffix(".lock"), os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW,
                               0o600), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            value = change(self.read(owner))
            with NamedTemporaryFile(dir=self.directory, delete=False) as output:
                scratch = Path(output.name)
                try:
                    output.write(value.model_dump_json().encode())
                    output.flush()
                    os.fsync(output.fileno())
                    os.replace(scratch, path)
                finally:
                    scratch.unlink(missing_ok=True)
            return value


def catalog_verdict(
    old: PricingEvidence, checked: PricingEvidence | None, *, now: datetime | None = None,
) -> str:
    now = now or datetime.now(UTC)
    if checked is None:
        return "retain" if old.verified_at <= now < old.expires_at else "paused"
    if not checked.verified_at <= now < checked.expires_at:
        return "paused"
    if checked.conditions() != old.conditions() or (
        checked.input_micros > old.input_micros or checked.output_micros > old.output_micros
        or (checked.cache_hit_micros is None) != (old.cache_hit_micros is None)
        or (checked.cache_hit_micros or 0) > (old.cache_hit_micros or 0)
    ):
        return "confirmation_required"
    return "adopt"


def weekly_check_due(old: PricingEvidence, now: datetime) -> bool:
    return now >= min(old.expires_at, old.verified_at + timedelta(days=7))


async def owner_usage(db: AsyncSession, owner: UUID, *, now: datetime | None = None) -> dict:
    """Project original attributed receipts only. Cost is unavailable without a price receipt."""
    local = (now or datetime.now(UTC)).astimezone(ZoneInfo("Asia/Shanghai"))
    month = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    result = await one(db, """
        WITH owned AS (
          SELECT a.id AS attempt FROM om_run_attempts a WHERE a.owner_id=:owner
          UNION
          SELECT d.attempt_id FROM followup_dispatches d JOIN followup_jobs j ON j.id=d.job_id
          WHERE j.owner_id=:owner
          UNION
          SELECT d.attempt_id FROM personalized_dispatches d JOIN personalized_jobs j ON j.id=d.job_id
          WHERE j.owner_id=:owner
          UNION
          SELECT d.attempt_id FROM profile_evaluation_dispatches d
          JOIN profile_evaluation_jobs j ON j.id=d.job_id WHERE j.owner_id=:owner
          UNION
          SELECT r.attempt_id FROM om_run_settlements r
          JOIN basic_quiz_prepare_grants g ON g.grant_id=r.grant_id WHERE g.owner_id=:owner
          UNION
          SELECT attempt_id FROM om_legacy_dispatches WHERE owner_id=:owner
        )
        SELECT coalesce(sum(r.calls) FILTER (WHERE r.settled_at IS NOT NULL
                  AND coalesce(r.dispatched_at,r.created_at) >= :month), 0) AS settled_calls,
               coalesce(sum(r.tokens) FILTER (WHERE r.settled_at IS NOT NULL
                  AND coalesce(r.dispatched_at,r.created_at) >= :month), 0) AS settled_tokens,
               coalesce(sum(r.reserved_tokens) FILTER
                 (WHERE r.dispatch_state IN ('reserved','dispatching') AND r.settled_at IS NULL), 0)
                 AS in_flight_reserved_tokens,
               count(*) FILTER (WHERE r.settled_at IS NULL AND r.dispatch_state IN ('unknown','returned'))
                 AS unresolved,
               coalesce(sum(r.reserved_tokens) FILTER
                 (WHERE r.settled_at IS NULL AND r.dispatch_state IN ('unknown','returned')), 0)
                 AS unresolved_reserved_tokens
        FROM owned o JOIN om_run_settlements r ON r.attempt_id=o.attempt
    """, owner=owner, month=month)
    assert result is not None
    return {**result, "provider_invoice": None}
