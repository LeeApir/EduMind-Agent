"""Course library queries and owner-scoped organization commands."""

import base64
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from hmac import compare_digest
from typing import Annotated, Any, Generic, Literal, TypeVar
from unicodedata import category, normalize
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from pydantic import AfterValidator, Field, ValidationError, model_validator
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.course_analysis import _account, _cursor_key, _decode, _encode, _params
from app.api.personalized_practice import designated
from app.api.quiz_followup_http import Sessions, canonical_uuid, error_response, response
from app.core.auth import AuthFailure, resolve, test_catalog_allowed
from app.services import course_library_covers as covers
from app.services import course_library_folders as folders
from app.services.course_library import (
    Card,
    name_key,
    personal_candidates,
    personal_cover,
    personal_row,
    shared_rows,
    update_course_settings,
)
from app.services.course_step_store import document_bytes, document_digest
from app.services.course_topics import StrictModel
from app.services.free_course_snapshots import SnapshotError
from app.services.knowledge_graph import KnowledgeGraphValidationError

router = APIRouter(prefix="/api/course-library", tags=["Course library"])
T = TypeVar("T", Card, dict[str, Any])


def _test_source(request: Request):
    # The mounted catalog can classify a registered ID even if its artifact is unusable.
    registered = getattr(request.app.state, "test_course_ids", None)
    if registered is None:
        return designated(request)
    ids = registered()

    async def listed(_db, course):
        return str(course) if course in ids else None

    return listed


@dataclass(frozen=True)
class Entry(Generic[T]):
    ident: tuple[str, ...]
    title: str
    time: datetime | None
    item: T


def _filters(request: Request) -> tuple[dict[str, str], str | None]:
    args = _params(request, {"scope", "sort", "q", "limit", "cursor", "state", "folder_id"})
    cursor = args.pop("cursor", None)
    scope = args.get("scope")
    if scope not in ("personal", "shared") or (
        scope == "shared" and args.keys() & {"state", "folder_id"}
    ):
        raise SnapshotError("INVALID_INPUT")
    args.setdefault("sort", "recent")
    args.setdefault("limit", "20")
    if scope == "personal":
        args.setdefault("state", "all")
    raw_query = args.get("q", "")
    if (
        args["sort"] not in ("recent", "name")
        or re.fullmatch(r"[1-9][0-9]?|100", args["limit"]) is None
        or args.get("state", "all") not in ("all", "ready", "running", "failed", "unavailable")
        or len(raw_query) > 120
        or (cursor is not None and not 1 <= len(cursor) <= 1024)
    ):
        raise SnapshotError("INVALID_INPUT")
    args["q"] = name_key(raw_query)
    if "folder_id" in args:
        try:
            canonical_uuid(args["folder_id"])
        except SnapshotError:
            raise SnapshotError("INVALID_INPUT") from None
    return args, cursor


def _cursor(
    raw: str, key: bytes | None, params: str,
) -> tuple[str, str]:
    try:
        if key is not None:
            bound, digest, tail = _decode(raw, key)
        else:
            bound, digest, tail = json.loads(base64.b64decode(raw, altchars=b"-_", validate=True))
        if bound != params or not all(
            isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value)
            for value in (digest, tail)
        ):
            raise ValueError
    except (ValueError, TypeError, UnicodeError, SnapshotError):
        raise SnapshotError("INVALID_INPUT") from None
    return digest, tail


def _page(
    entries: list[Entry[T]], args: dict[str, str], cursor: str | None, key: bytes | None,
) -> tuple[list[Entry[T]], str | None]:
    selected = [entry for entry in entries if args["q"] in name_key(entry.title)]
    selected.sort(key=lambda entry: entry.ident)
    by_name = args["sort"] == "name"
    if by_name:
        selected.sort(key=lambda entry: name_key(entry.title).encode("utf-8"))
    else:
        selected.sort(key=lambda entry: entry.time or datetime.min.replace(tzinfo=timezone.utc),
                      reverse=True)
    keys = [document_digest([
        entry.ident,
        name_key(entry.title) if by_name else entry.time.isoformat() if entry.time else None,
    ]) for entry in selected]
    digest = document_digest(keys)
    params = document_digest(args)
    start = 0
    if cursor is not None:
        previous, tail = _cursor(cursor, key, params)
        if previous != digest:
            raise SnapshotError("CURSOR_STALE")
        try:
            start = keys.index(tail) + 1
        except ValueError:
            raise SnapshotError("INVALID_INPUT") from None
    end = start + int(args["limit"])
    next_cursor = None
    if end < len(selected):
        binding = (params, digest, keys[end - 1])
        next_cursor = (_encode(binding, key) if key is not None
                       else base64.urlsafe_b64encode(document_bytes(binding)).decode("ascii"))
    return selected[start:end], next_cursor


def _failure(error: Exception) -> JSONResponse:
    if isinstance(error, SnapshotError) and error.code in (
        "CURSOR_STALE", "STALE_REVISION", "NAME_TAKEN", "KEY_REUSED",
    ):
        return response({"code": error.code}, 409)
    if isinstance(error, KnowledgeGraphValidationError):
        return response({"code": "UNAVAILABLE"}, 503)
    return error_response(error)


@router.get("", operation_id="listCourseLibrary")
async def library(request: Request, sessions: Sessions) -> JSONResponse:
    try:
        args, cursor = _filters(request)
        async with sessions.begin() as db:
            if args["scope"] == "personal":
                current = await _account(db, request)
                owner = current.user.id
                folder = canonical_uuid(args["folder_id"]) if "folder_id" in args else None
                if folder is not None:
                    await folders.require_folder(db, owner, folder)
                candidates = await personal_candidates(
                    db, owner, _test_source(request), folder=folder,
                )
                state = args["state"]
                entries = [
                    Entry((str(card.course_id),), card.title, card.recent_at, card)
                    for card in candidates if state in ("all", card.classroom["state"])
                    or (state == "running" and card.classroom["state"] == "queued")
                ]
                key = _cursor_key(current, ["course-library", str(owner)])
                page, next_cursor = _page(entries, args, cursor, key)
                items = [await personal_row(db, owner, row.item) for row in page]
            else:
                await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
                shared_entries = [
                    Entry((row["release_id"], row["node_id"]), row["display_title"],
                          datetime.fromisoformat(row["approved_at"]), row)
                    for row in await shared_rows(db, _test_source(request))
                ]
                shared_page, next_cursor = _page(shared_entries, args, cursor, None)
                items = [row.item for row in shared_page]
            return response({"scope": args["scope"], "items": items, "next_cursor": next_cursor})
    except (
        AuthFailure, SnapshotError, SQLAlchemyError, OSError, KnowledgeGraphValidationError,
    ) as error:
        return _failure(error)


@router.get("/covers/{scope}/{id}", operation_id="readCourseLibraryCover")
async def cover(request: Request, sessions: Sessions, scope: str, id: str) -> Response:
    try:
        args = _params(request, {"key", "node"})
        key = args.get("key", "")
        if (
            scope not in ("personal", "shared", "test")
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", key)
            or (scope == "shared" and not 1 <= len(args.get("node", "")) <= 120)
            or (scope != "shared" and "node" in args)
        ):
            raise SnapshotError("INVALID_INPUT")
        course_id = canonical_uuid(id)
        source = None
        # Approved public packages currently have no release/node first-scene source.
        # The library advertises the default and no public key is current.
        if scope != "shared":
            async with sessions.begin() as db:
                current = await _account(db, request)
                if scope == "personal":
                    owner = current.user.id
                    cards = await personal_candidates(
                        db, owner, _test_source(request), course=course_id,
                    )
                    if cards:
                        source = await personal_cover(db, owner, cards[0])
                elif test_catalog_allowed(request.app, current.user):
                    reader = getattr(request.app.state, "test_course_cover", None)
                    if reader is not None:
                        source = await reader(db, course_id)
        if source is None or not compare_digest(source.key, key):
            raise SnapshotError("NOT_FOUND")
    except AuthFailure:
        reply = response({"code": "NOT_FOUND"}, 404)
    except (SnapshotError, SQLAlchemyError, OSError) as error:
        reply = _failure(error)
    else:
        try:
            png = covers.render(source)
        except (OSError, ValueError):
            return Response(status_code=204, headers=covers.HEADERS)
        return Response(png, media_type="image/png", headers=covers.HEADERS)
    reply.headers.update(covers.HEADERS)
    return reply


@router.get("/courses/{course_id}", operation_id="readCourseLibraryCourse")
async def course(request: Request, course_id: str, sessions: Sessions) -> JSONResponse:
    try:
        async with sessions.begin() as db:
            current = await _account(db, request)
            _params(request, set())
            owner = current.user.id
            rows = await personal_candidates(
                db, owner, _test_source(request), course=canonical_uuid(course_id),
            )
            if not rows:
                raise SnapshotError("NOT_FOUND")
            return response(await personal_row(db, owner, rows[0]))
    except (AuthFailure, SnapshotError, SQLAlchemyError, OSError) as error:
        return _failure(error)


def _normalize_title(value: str) -> str:
    title = normalize("NFC", value.strip())
    if not 1 <= len(title) <= 120 or any(category(c) in ("Cc", "Cs") for c in value):
        raise ValueError("Invalid display title")
    return title


Title = Annotated[str, AfterValidator(_normalize_title)]
Revision = Annotated[int, Field(ge=0, le=9_007_199_254_740_991)]
Color = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$"), AfterValidator(str.lower)]
Icon = Literal[
    "tree", "cap", "folder", "book", "code", "formula", "globe", "music",
    "flask", "star", "target", "bulb",
]


class CourseSettings(StrictModel):
    revision: Revision
    display_title: Title | None = None
    folder_id: str | None = None

    @model_validator(mode="after")
    def check_changes(self) -> "CourseSettings":
        if self.model_fields_set == {"revision"}:
            raise ValueError("Missing course changes")
        if self.folder_id is not None and str(UUID(self.folder_id)) != self.folder_id:
            raise ValueError("Invalid folder ID")
        return self


class NewFolder(StrictModel):
    name: Title
    color: Color
    icon: Icon | None


class FolderEdit(StrictModel):
    revision: Revision
    name: Title | None = None
    color: Color | None = None
    icon: Icon | None = None

    @model_validator(mode="after")
    def check_fields(self) -> "FolderEdit":
        if self.model_fields_set == {"revision"} or any(
            key in self.model_fields_set and getattr(self, key) is None
            for key in ("name", "color")
        ):
            raise ValueError("Invalid folder edit")
        return self


async def _write_owner(db: AsyncSession, request: Request) -> UUID:
    # Keep the session and account locked while allowing publication FK checks.
    current = await resolve(request, db, lock="no_key_update")
    if current is None:
        raise AuthFailure(401, "UNAUTHORIZED", "Session unavailable.")
    if current.user.kind != "account":
        raise AuthFailure(403, "LOGIN_REQUIRED", "Account required.")
    return current.user.id


Command = TypeVar("Command", bound=StrictModel)


async def _command(request: Request, model: type[Command]) -> Command:
    _params(request, set())
    body = await request.body()
    if len(body) > 4096:
        raise SnapshotError("INVALID_INPUT")
    try:
        return model.model_validate_json(body)
    except ValidationError:
        raise SnapshotError("INVALID_INPUT") from None


@router.patch("/courses/{course_id}", operation_id="renameCourseLibraryCourse")
async def update_course(request: Request, course_id: str, sessions: Sessions) -> JSONResponse:
    try:
        async with sessions.begin() as db:
            owner = await _write_owner(db, request)
            course = canonical_uuid(course_id)
            command = await _command(request, CourseSettings)
            changes = command.model_dump(exclude_unset=True, exclude={"revision"})
            if command.folder_id is not None:
                changes["folder_id"] = UUID(command.folder_id)
            card = await update_course_settings(
                db, owner, course, _test_source(request),
                changes=changes, revision=command.revision,
            )
            result = await personal_row(db, owner, card)
        return response(result)
    except (AuthFailure, SnapshotError, SQLAlchemyError, OSError) as error:
        return _failure(error)


@router.get("/folders", operation_id="listCourseLibraryFolders")
async def list_folders(request: Request, sessions: Sessions) -> JSONResponse:
    try:
        async with sessions.begin() as db:
            current = await _account(db, request)
            _params(request, set())
            owner = current.user.id
            items = await folders.list_folders(db, owner)
            items = await folders.with_counts(db, owner, _test_source(request), items)
            return response({"items": items})
    except (AuthFailure, SnapshotError, SQLAlchemyError, OSError) as error:
        return _failure(error)


@router.post("/folders", operation_id="createCourseLibraryFolder", status_code=201)
async def create_folder(request: Request, sessions: Sessions) -> JSONResponse:
    try:
        async with sessions.begin() as db:
            owner = await _write_owner(db, request)
            keys = request.headers.getlist("Idempotency-Key")
            if len(keys) != 1 or not re.fullmatch(r"[ -~]{1,128}", keys[0]) or not keys[0].strip():
                raise SnapshotError("INVALID_INPUT")
            command = await _command(request, NewFolder)
            result, status = await folders.create_folder(db, owner, keys[0], command.model_dump())
            if status == 201:
                result["course_count"] = 0
            else:
                result, = await folders.with_counts(db, owner, _test_source(request), [result])
        return response(result, status)
    except (AuthFailure, SnapshotError, SQLAlchemyError, OSError) as error:
        return _failure(error)


@router.patch("/folders/{folder_id}", operation_id="editCourseLibraryFolder")
async def edit_folder(request: Request, folder_id: str, sessions: Sessions) -> JSONResponse:
    try:
        async with sessions.begin() as db:
            owner = await _write_owner(db, request)
            folder = canonical_uuid(folder_id)
            command = await _command(request, FolderEdit)
            changes = command.model_dump(exclude_unset=True, exclude={"revision"})
            result = await folders.edit_folder(db, owner, folder, command.revision, changes)
            result, = await folders.with_counts(db, owner, _test_source(request), [result])
        return response(result)
    except (AuthFailure, SnapshotError, SQLAlchemyError, OSError) as error:
        return _failure(error)


@router.delete("/folders/{folder_id}", operation_id="deleteCourseLibraryFolder")
async def delete_folder(request: Request, folder_id: str, sessions: Sessions) -> JSONResponse:
    try:
        async with sessions.begin() as db:
            owner = await _write_owner(db, request)
            folder = canonical_uuid(folder_id)
            value = _params(request, {"revision"}).get("revision", "")
            if not re.fullmatch(r"0|[1-9][0-9]{0,15}", value) or int(value) > 9_007_199_254_740_991:
                raise SnapshotError("INVALID_INPUT")
            result = await folders.delete_folder(db, owner, folder, int(value))
        return response(result)
    except (AuthFailure, SnapshotError, SQLAlchemyError, OSError) as error:
        return _failure(error)
