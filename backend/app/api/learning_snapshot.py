"""Shared account, calendar and transaction boundary for learning analysis reads."""

import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Request
from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthenticatedSession, AuthFailure, resolve
from app.services.course_step_store import one
from app.services.free_course_snapshots import SnapshotError


async def read_snapshot(
    db: AsyncSession, request: Request, default_range: str, extra: set[str],
) -> tuple[AuthenticatedSession, dict[str, str], ZoneInfo, RowMapping]:
    await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    current = await resolve(request, db)
    if current is None:
        raise AuthFailure(401, "UNAUTHORIZED", "Session unavailable.")
    if current.user.kind != "account":
        raise AuthFailure(403, "LOGIN_REQUIRED", "Account required.")
    args = {"range": default_range, "time_zone": "UTC"}
    seen = set()
    for name, value in request.query_params.multi_items():
        if name in seen or name not in args.keys() | extra:
            raise SnapshotError("INVALID_INPUT")
        seen.add(name)
        args[name] = value
    name = args["time_zone"]
    if (
        args["range"] not in ("7", "30", "90", "all")
        or not re.fullmatch(r"[A-Za-z0-9_+./-]{1,100}", name)
        or name.startswith(("posix/", "right/"))
        or name in ("localtime", "Factory")
    ):
        raise SnapshotError("INVALID_INPUT")
    try:
        zone = ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError):
        raise SnapshotError("INVALID_INPUT") from None
    clock = await one(db, """
        SELECT clock_timestamp() AS now, COALESCE((
            SELECT last_seq FROM learning_activity_watermarks WHERE owner_id=:owner
        ),0) AS watermark
    """, owner=current.user.id)
    assert clock is not None
    return current, args, zone, clock
