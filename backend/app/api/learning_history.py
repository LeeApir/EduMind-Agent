"""Account-bound history snapshots. Application registration belongs to T090."""

import base64
import hmac
import json
import re
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.api.learning_snapshot import read_snapshot
from app.api.personalized_practice import designated
from app.api.quiz_followup_http import Sessions, canonical_uuid, error_response, response
from app.core.auth import AuthFailure
from app.services.course_step_store import document_bytes, document_digest
from app.services.free_course_snapshots import SnapshotError
from app.services.learning_history import merge, range_start, read_events

router = APIRouter(tags=["Learning activity"])


def _filters(args: dict[str, str]) -> dict[str, str]:
    args.setdefault("limit", "20")
    if (
        not re.fullmatch(r"[1-9]|[1-4][0-9]|50", args["limit"])
        or ("type" in args and args["type"] not in (
            "classroom", "handout", "quiz", "practice", "review",
        ))
        or ("cursor" in args and not 1 <= len(args["cursor"]) <= 1024)
    ):
        raise SnapshotError("INVALID_INPUT")
    try:
        if "course_id" in args:
            canonical_uuid(args["course_id"])
    except SnapshotError:
        raise SnapshotError("INVALID_INPUT") from None
    return args


def _encode(key: bytes, snapshot: dict[str, Any]) -> str:
    body = document_bytes(snapshot)
    return base64.urlsafe_b64encode(hmac.digest(key, body, "sha256") + body).decode()


def _decode(key: bytes, cursor: str, now: datetime) -> dict[str, Any]:
    try:
        raw = base64.b64decode(cursor, altchars=b"-_", validate=True)
        signature, body = raw[:32], raw[32:]
        if not hmac.compare_digest(signature, hmac.digest(key, body, "sha256")):
            raise ValueError
        snapshot: dict[str, Any] = json.loads(body)
        age = now - datetime.fromisoformat(snapshot["as_of"])
        if not timedelta() <= age < timedelta(minutes=10):
            raise ValueError
        return snapshot
    except (ValueError, KeyError, TypeError):
        raise SnapshotError("CURSOR_STALE") from None


def _page(
    rows: list[dict[str, Any]], args: dict[str, str], zone: ZoneInfo,
    snapshot: dict[str, Any], key: bytes,
) -> dict[str, Any]:
    # Hash the full authorized stream, including separators outside the requested filter.
    digest = document_digest(rows)
    if snapshot.get("visible", digest) != digest:
        raise SnapshotError("CURSOR_STALE")
    start = range_start(datetime.fromisoformat(snapshot["as_of"]), zone, args["range"])
    tail = snapshot.get("tail")
    selected = [
        row for row in reversed(rows)
        if (start is None or datetime.fromisoformat(row["tail_at"]) >= start)
        and ("type" not in args or row["type"] == args["type"])
        and ("course_id" not in args or row["course_id"] == args["course_id"])
        and (tail is None or [row["tail_at"], row["tail_seq"]] < tail)
    ]
    limit = int(args["limit"])
    page = selected[:limit]
    next_cursor = None
    if len(selected) > limit:
        last = page[-1]
        next_cursor = _encode(key, {
            **snapshot, "visible": digest, "tail": [last["tail_at"], last["tail_seq"]],
        })
    days: dict[str, list[dict[str, Any]]] = {}
    for row in page:
        days.setdefault(row["local_day"], []).append({
            name: value for name, value in row.items() if name != "tail_seq"
        })
    return {
        "as_of": snapshot["as_of"], "time_zone": zone.key,
        "days": [{"day": day, "items": items} for day, items in days.items()],
        "next_cursor": next_cursor,
    }


@router.get("/api/learning-analysis/history", operation_id="readLearningHistory")
async def history(request: Request, sessions: Sessions) -> JSONResponse:
    try:
        async with sessions.begin() as db:
            current, args, zone, clock = await read_snapshot(
                db, request, "30", {"limit", "course_id", "type", "cursor"},
            )
            args = _filters(args)
            cursor = args.pop("cursor", None)
            owner = current.user.id
            key = hmac.digest(bytes.fromhex(current.record.token_hash),
                              document_bytes(["learning-history", str(owner), args]), "sha256")
            snapshot = (_decode(key, cursor, clock["now"]) if cursor else {
                "as_of": clock["now"].isoformat(), "watermark": clock["watermark"],
            })
            events = await read_events(
                db, owner, datetime.fromisoformat(snapshot["as_of"]),
                snapshot["watermark"], designated(request),
            )
            # Include every source, even a deleted member inside a merged segment.
            sources = document_digest([event.activity_id for event in events])
            if snapshot.get("sources", sources) != sources:
                raise SnapshotError("CURSOR_STALE")
            snapshot["sources"] = sources
            return response(_page(merge(events, zone), args, zone, snapshot, key))
    except SnapshotError as exc:
        if exc.code == "CURSOR_STALE":
            return response({"code": exc.code}, 409)
        return error_response(exc)
    except (AuthFailure, SQLAlchemyError, OSError) as exc:
        return error_response(exc)
