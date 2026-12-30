"""Authorization for the local, owner-initiated 5218 practice companion."""

from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid5

from pydantic import AwareDatetime, Field, ValidationError
from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.product_mode import course_generation_enabled
from app.services.catalog_publication import approved_release
from app.services.course_output import require_practice_output
from app.services.course_step_settlement import GrantUnavailable, check_grant
from app.services.course_step_store import one, query
from app.services.course_topics import StrictModel
from app.services.free_course_snapshots import SnapshotError
from app.services.generation_output_policy import OutputProtocol, OutputRoute
from app.services.provider_gateway import ProviderError

DEADLINE = datetime(2026, 12, 29, 16, 6, tzinfo=UTC)
CALL_LIMIT = 3
INPUT_LIMIT = 253952
TOKEN_LIMIT = 286720
STAGE_LIMITS = (CALL_LIMIT, CALL_LIMIT * INPUT_LIMIT, CALL_LIMIT * TOKEN_LIMIT)


class PracticePermit(StrictModel):
    owner: UUID
    expires_at: AwareDatetime
    output: str = Field(pattern="^[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class DemoPractice:
    path: Path
    owner: UUID
    outbound_enabled: Path

    def binding(self) -> tuple[PracticePermit, OutputRoute]:
        try:
            if not course_generation_enabled() or any(
                not path.is_file() or path.is_symlink()
                for path in (self.outbound_enabled, self.path.with_suffix(".enabled"), self.path)
            ):
                raise SnapshotError("GENERATION_DISABLED")
            info = self.path.stat()
            if info.st_mode & 0o077 or info.st_size > 4096:
                raise SnapshotError("GENERATION_DISABLED")
            permit = PracticePermit.model_validate_json(self.path.read_bytes())
            if permit.owner != self.owner or not datetime.now(UTC) < permit.expires_at <= DEADLINE:
                raise SnapshotError("GENERATION_DISABLED")
            profile, protocol = require_practice_output()
            route = profile.routes[protocol]
            if (
                protocol != OutputProtocol.RESPONSES or profile.responses_approval != permit.output
                or (route.provider, route.model, route.endpoint)
                != ("deepseek", "deepseek-flash", "https://api.deepseek.com/responses")
            ):
                raise SnapshotError("GENERATION_DISABLED")
            return permit, route
        except (OSError, ValidationError, ProviderError):
            raise SnapshotError("GENERATION_DISABLED") from None

    async def authorize(
        self, db: AsyncSession, owner: UUID, course: UUID, *, lock: bool = False,
    ) -> tuple[PracticePermit, RowMapping]:
        permit, _ = self.binding()
        if owner != permit.owner or await approved_release(db, course):
            raise SnapshotError("GENERATION_DISABLED")
        owned = await one(db, """
            SELECT 1 FROM free_courses c JOIN users u ON u.id=c.user_id
            WHERE c.id=:course AND c.user_id=:owner AND u.kind='account'
              AND c.om_classroom IS NOT NULL
        """ + (" FOR SHARE OF c,u" if lock else ""), owner=owner, course=course)
        if owned is None:
            raise SnapshotError("GENERATION_DISABLED")
        params = dict(owner=owner, course=course)
        # Independent practice permission accepts trial provenance, while explicit
        # revocation on either generation route still fences the course.
        for table, alias in (("om_runtime_jobs", "r"), ("om_run_branches", "b")):
            grants = (await query(db, f"""
                SELECT g.revoked FROM om_course_jobs j
                JOIN {table} {alias} ON {alias}.job_id=j.id AND {alias}.owner_id=j.user_id
                JOIN om_run_grants g ON g.id={alias}.grant_id
                WHERE j.published_course_id=:course AND j.user_id=:owner
                ORDER BY g.id
            """ + (f" FOR SHARE OF j,{alias},g" if lock else ""), **params)).mappings()
            if any(row["revoked"] for row in grants):
                raise SnapshotError("GENERATION_DISABLED")
        control = await one(db, """
            SELECT r.deployment_pool,r.provider_pool
            FROM om_runtime_control r JOIN om_run_pools d ON d.id=r.deployment_pool
            JOIN om_run_pools p ON p.id=r.provider_pool
            WHERE NOT (d.paused OR p.paused)
        """)
        if control is None:
            raise SnapshotError("GENERATION_DISABLED")
        return permit, control


# Set only inside the dedicated launcher's request and worker scopes. Presence
# with a disabled permit must never fall through to the ordinary product policy.
demo_practice: ContextVar[DemoPractice | None] = ContextVar("demo_practice", default=None)


async def enroll_demo_stages(
    db: AsyncSession, ids: tuple[UUID, UUID], permit: PracticePermit,
) -> None:
    """Call only inside the transaction accepting a new explicit student command."""
    for ident in sorted(ids):
        await query(db, """
            INSERT INTO om_run_grants
              (id, expires_at, authorization_kind, call_limit, byte_limit, token_limit)
            VALUES (:id,:expires,'trial',:calls,:size,:tokens)
        """, id=ident, expires=permit.expires_at, calls=STAGE_LIMITS[0],
            size=STAGE_LIMITS[1], tokens=STAGE_LIMITS[2])


async def check_demo_stages(
    db: AsyncSession, ids: tuple[UUID, UUID], permit: PracticePermit, *, lock: bool = False,
) -> None:
    rows = (await query(db, """
        SELECT *, expires_at>clock_timestamp() AS current
        FROM om_run_grants WHERE id=ANY(CAST(:ids AS uuid[])) ORDER BY id
    """ + (" FOR SHARE" if lock else ""), ids=list(ids))).mappings().all()
    if len(rows) != len(ids) or any(
        row["authorization_kind"] != "trial" or row["expires_at"] != permit.expires_at
        or (row["call_limit"], row["byte_limit"], row["token_limit"]) != STAGE_LIMITS
        or row["revoked"] or not row["current"] for row in rows
    ):
        raise SnapshotError("GENERATION_DISABLED")


def check_demo_budget(
    grant: RowMapping, *, calls: int, size: int, tokens: int,
) -> None:
    if size > INPUT_LIMIT or tokens > TOKEN_LIMIT:
        raise GrantUnavailable("FOLLOWUP_LIMIT")
    try:
        check_grant(grant, calls=calls, prompt_bytes=size, tokens=tokens)
    except GrantUnavailable as exc:
        if exc.code.endswith("_LIMIT"):
            raise GrantUnavailable("FOLLOWUP_LIMIT") from None
        raise


def practice_job_filter() -> tuple[str, dict]:
    """Select only explicitly enrolled jobs in the companion, and vice versa."""
    marker = ("EXISTS (SELECT 1 FROM om_run_grants demo_grant "
              "WHERE demo_grant.id=j.id AND demo_grant.authorization_kind='trial')")
    scope = demo_practice.get()
    if scope is None:
        return "NOT " + marker, {}
    return "j.owner_id=:demo_owner AND " + marker, {"demo_owner": scope.owner}


def demo_stage_ids(job: UUID, permit: PracticePermit) -> tuple[UUID, UUID]:
    # The first finite grant doubles as a queryable marker. The reviewer grant
    # also commits to the approved output profile for the lifetime of the job.
    return job, uuid5(job, f"edumind.demo-practice.review/{permit.output}")
