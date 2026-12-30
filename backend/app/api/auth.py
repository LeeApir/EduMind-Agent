"""Guest and account session endpoints."""

from datetime import datetime, timedelta, timezone
from secrets import token_urlsafe

from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.concurrency import run_in_threadpool

from app.core.accounts import failed, hasher, limit, normalize
from app.core.auth import (
    COOKIE_NAME,
    AuthenticatedSession,
    AuthFailure,
    cookie_name,
    csrf_for_token,
    digest,
    require_authenticated_session,
    resolve,
    test_catalog_allowed,
    verify_origin,
)
from app.core.database import database_session_factory
from app.models.auth import GuestSessionRecord, User

router = APIRouter(prefix="/api/auth", tags=["Authentication"])
Factory = async_sessionmaker[AsyncSession]


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    identifier: str = Field(max_length=512)
    password: SecretStr = Field(min_length=15, max_length=128)
    remember_me: bool = False


def session_payload(request: Request, session: AuthenticatedSession) -> dict[str, object]:
    return {
        "user": {
            "id": str(session.user.id),
            "is_guest": session.user.is_guest,
            "identifier": session.user.identifier,
        },
        "csrf_token": session.csrf_token,
        "expires_at": session.record.expires_at.isoformat(),
        "remember_me": session.record.remember_me,
        "capabilities": {"test_course_catalog": test_catalog_allowed(request.app, session.user)},
    }


async def issue(
    request: Request, response: Response, db: AsyncSession, user: User, remember: bool = False
) -> dict[str, object]:
    token = token_urlsafe(32)
    now = datetime.now(timezone.utc)
    lifetime = timedelta(days=30) if remember else timedelta(hours=2)
    record = GuestSessionRecord(
        token_hash=digest(request, token),
        user_id=user.id,
        kind=user.kind,
        version=2,
        remember_me=remember,
        created_at=now,
        expires_at=now + lifetime,
    )
    db.add(record)
    await db.commit()
    name = cookie_name(request)
    response.set_cookie(
        name,
        token,
        max_age=int(lifetime.total_seconds()) if remember else None,
        secure=name == COOKIE_NAME,
        httponly=True,
        samesite="lax",
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"
    return session_payload(request, AuthenticatedSession(user, record, csrf_for_token(token)))


@router.post("/guest", status_code=201)
async def create_guest_session(
    request: Request,
    response: Response,
    session_factory: Factory = Depends(database_session_factory),
) -> dict[str, object]:
    verify_origin(request)
    async with session_factory() as db:
        if await resolve(request, db):
            raise AuthFailure(409, "SESSION_EXISTS", "Session exists.")
        user = User(kind="guest", is_guest=True)
        db.add(user)
        await db.flush()
        return await issue(request, response, db, user)


@router.get("/session")
async def get_current_session(
    request: Request,
    response: Response,
    current: AuthenticatedSession = Depends(require_authenticated_session),
) -> dict[str, object]:
    response.headers["Cache-Control"] = "no-store"
    return session_payload(request, current)


async def locked_guest(request: Request, db: AsyncSession) -> AuthenticatedSession:
    current = await resolve(request, db, lock=True)
    if not current:
        raise AuthFailure(401, "UNAUTHORIZED", "Guest session required.")
    if not current.user.is_guest:
        raise AuthFailure(409, "SESSION_EXISTS", "Sign out first.")
    return current


@router.post("/register", status_code=201)
async def register(
    request: Request,
    response: Response,
    body: Credentials,
    session_factory: Factory = Depends(database_session_factory),
) -> dict[str, object]:
    async with session_factory() as db:
        current = await locked_guest(request, db)
        display, key = normalize(body.identifier)
        buckets = await limit(db, request, key)
        if await db.scalar(select(User.id).where(User.identifier_key == key)):
            await failed(db, buckets)
            raise AuthFailure(409, "ACCOUNT_CONFLICT", "Identifier unavailable.")
        user = current.user
        user.password_hash = await run_in_threadpool(hasher.hash, body.password.get_secret_value())
        user.identifier, user.identifier_key = display, key
        user.email = key[6:] if key.startswith("email:") else None
        user.kind, user.is_guest = "account", False
        await db.execute(
            update(GuestSessionRecord)
            .where(GuestSessionRecord.user_id == user.id, GuestSessionRecord.revoked_at.is_(None))
            .values(revoked_at=datetime.now(timezone.utc))
        )
        return await issue(request, response, db, user, body.remember_me)


@router.get("/me")
async def me(
    request: Request,
    response: Response,
    current: AuthenticatedSession = Depends(require_authenticated_session),
) -> object:
    response.headers["Cache-Control"] = "no-store"
    return session_payload(request, current)["user"]


_DUMMY = hasher.hash(token_urlsafe(32))


@router.post("/login")
async def login(
    request: Request,
    response: Response,
    body: Credentials,
    session_factory: Factory = Depends(database_session_factory),
) -> dict[str, object]:
    async with session_factory() as db:
        current = await locked_guest(request, db)
        _, key = normalize(body.identifier)
        buckets = await limit(db, request, key)
        user = await db.scalar(
            select(User).where(User.kind == "account", User.identifier_key == key)
        )
        encoded = user.password_hash if user else None
        password = body.password.get_secret_value()
        try:
            matches: bool = await run_in_threadpool(hasher.verify, encoded or _DUMMY, password)
        except (VerificationError, InvalidHashError):
            matches = False
        if not matches or not user or not encoded:
            await failed(db, buckets)
            raise AuthFailure(401, "INVALID_CREDENTIALS", "Invalid credentials.")
        if hasher.check_needs_rehash(encoded):
            user.password_hash = await run_in_threadpool(hasher.hash, password)
        current.record.revoked_at = datetime.now(timezone.utc)
        return await issue(request, response, db, user, body.remember_me)


@router.post("/logout", status_code=204, response_model=None)
async def logout(
    request: Request,
    response: Response,
    session_factory: Factory = Depends(database_session_factory),
) -> None:
    verify_origin(request)
    name = cookie_name(request)
    async with session_factory() as db:
        current = await resolve(request, db, lock=True)
        if current:
            current.record.revoked_at = datetime.now(timezone.utc)
            await db.commit()
    response.delete_cookie(
        name, path="/", secure=name == COOKIE_NAME, httponly=True, samesite="lax"
    )
    response.headers["Cache-Control"] = "no-store"
