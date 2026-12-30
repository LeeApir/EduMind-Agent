"""Opaque cookie authentication and CSRF checks."""

from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from hmac import compare_digest
from os import getenv
from typing import Literal
from uuid import UUID

from fastapi import Depends, FastAPI, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.database import database_session_factory
from app.models.auth import GuestSessionRecord, User

COOKIE_NAME = "__Host-edumind-v2"
LOCAL_COOKIE_NAME = "edumind_local_session"
SESSION_LIFETIME_SECONDS = 2 * 60 * 60
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


class AuthFailure(Exception):
    """Safe, structured authentication failure without secret material."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class AuthenticatedSession:
    user: User
    record: GuestSessionRecord
    csrf_token: str


def token_hash(token: str) -> str:
    """Hash a bearer secret with domain separation before database lookup."""
    prefix = b"edumind-session-v2:"
    return sha256(prefix + token.encode("utf-8")).hexdigest()


def csrf_for_token(token: str) -> str:
    """Derive a separate token so page reload can recover it without storing plaintext."""
    return sha256(b"edumind-csrf:" + token.encode("utf-8")).hexdigest()


def verify_origin(request: Request) -> None:
    """Reject browser requests from another origin, including same-site subdomains."""
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise AuthFailure(403, "CSRF_FAILED", "Cross-origin request rejected.")
    origin = request.headers.get("origin")
    if origin is None:
        if request.method in UNSAFE_METHODS:
            raise AuthFailure(403, "CSRF_FAILED", "Origin required.")
        return
    allowed = getenv("EDUMIND_PUBLIC_ORIGIN", str(request.base_url).rstrip("/"))
    if origin != allowed or origin != str(request.base_url).rstrip("/"):
        raise AuthFailure(403, "CSRF_FAILED", "Cross-origin request rejected.")


def verify_csrf(request: Request, session_token: str) -> None:
    """Require a non-simple header on every authenticated write request."""
    if request.method not in UNSAFE_METHODS:
        return
    verify_origin(request)
    supplied = request.headers.get("x-csrf-token", "")
    if (
        not supplied
        or not supplied.isascii()
        or not compare_digest(supplied, csrf_for_token(session_token))
    ):
        raise AuthFailure(403, "CSRF_FAILED", "CSRF token missing or invalid.")


def cookie_name(request: Request) -> str:
    if request.url.scheme == "https":
        return COOKIE_NAME
    if (
        getenv("EDUMIND_LOOPBACK_HTTP") == "1"
        and request.url.hostname in {"localhost", "127.0.0.1"}
        and request.client
        and request.client.host in {"127.0.0.1", "::1"}
        and not any(
            k in request.headers
            for k in (
                "forwarded",
                "x-real-ip",
                "x-forwarded-for",
                "x-forwarded-host",
                "x-forwarded-proto",
            )
        )
    ):
        return "edumind_workspace_v2" if request.url.port == 5217 else "edumind_dev_v2"
    raise AuthFailure(403, "HTTPS_REQUIRED", "Secure transport required.")


def digest(request: Request, token: str) -> str:
    name = cookie_name(request)
    return token_hash(token if name == COOKIE_NAME else name + ":" + token)


def valid(record: GuestSessionRecord, user: User) -> bool:
    return (
        record.version == 2
        and record.kind == user.kind
        and user.kind in {"guest", "account"}
        and record.revoked_at is None
        and record.expires_at > datetime.now(timezone.utc)
    )


async def resolve(
    request: Request, db: AsyncSession, *, lock: bool | Literal["no_key_update"] = False
) -> AuthenticatedSession | None:
    token = request.cookies.get(cookie_name(request))
    if not token or not token.isascii() or len(token) != 43:
        return None
    query = (
        select(GuestSessionRecord, User)
        .join(User)
        .where(GuestSessionRecord.token_hash == digest(request, token))
    )
    if lock:
        query = query.with_for_update(key_share=lock == "no_key_update")
    row = (await db.execute(query)).one_or_none()
    if row is None or not valid(row[0], row[1]):
        return None
    verify_csrf(request, token)
    return AuthenticatedSession(row[1], row[0], csrf_for_token(token))


async def require_authenticated_session(
    request: Request,
    session_factory: async_sessionmaker[AsyncSession] = Depends(database_session_factory),
) -> AuthenticatedSession:
    async with session_factory() as db:
        current = await resolve(request, db)
        if current is None:
            raise AuthFailure(401, "UNAUTHORIZED", "Session missing or expired.")
        return current


async def require_account(
    current: AuthenticatedSession = Depends(require_authenticated_session),
) -> AuthenticatedSession:
    """Check identity before resolving any generation or private route dependency."""
    if current.user.kind != "account":
        raise AuthFailure(403, "LOGIN_REQUIRED", "Sign in to continue.")
    return current


async def account_session_active(
    sessions: async_sessionmaker[AsyncSession], owner: UUID, token_hash: str
) -> bool:
    """Use a fresh snapshot before publishing a private stream frame."""
    async with sessions() as db:
        row = (
            await db.execute(
                select(GuestSessionRecord, User)
                .join(User)
                .where(
                    GuestSessionRecord.token_hash == token_hash,
                    User.id == owner,
                    User.kind == "account",
                )
            )
        ).one_or_none()
        return row is not None and valid(row[0], row[1])


def test_catalog_allowed(app: FastAPI, user: User) -> bool:
    if user.kind != "account" or not getattr(app.state, "test_catalog_mounted", False):
        return False
    try:
        return UUID(getenv("EDUMIND_TEST_CATALOG_USER_ID", "")) == user.id
    except ValueError:
        return False


async def require_test_catalog(
    request: Request, current: AuthenticatedSession = Depends(require_account)
) -> None:
    if not test_catalog_allowed(request.app, current.user):
        raise AuthFailure(404, "NOT_FOUND", "Course unavailable.")
