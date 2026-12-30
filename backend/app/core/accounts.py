"""Credential normalization and transactional abuse limits."""

import re
import unicodedata
from hashlib import sha256

from argon2 import PasswordHasher
from fastapi import Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthFailure

hasher = PasswordHasher(memory_cost=19456, time_cost=2, parallelism=1)
ATOM = r"[a-z0-9!#$%&'*+/=?^_`{|}~-]+"
LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"


def normalize(raw: str) -> tuple[str, str]:
    raw = raw.strip()
    if "@" in raw:
        email = raw.lower()
        if (
            raw.isascii()
            and len(email) <= 254
            and len(email.partition("@")[0]) <= 64
            and re.fullmatch(rf"{ATOM}(?:\.{ATOM})*@{LABEL}(?:\.{LABEL})+", email)
        ):
            return raw, "email:" + email
    else:
        display = unicodedata.normalize("NFKC", raw)
        key = unicodedata.normalize("NFKC", display.casefold())
        if all(
            3 <= len(v) <= 32 and all(c.isalpha() or c.isdecimal() or c in "_-" for c in v)
            for v in (display, key)
        ):
            return display, "user:" + key
    raise AuthFailure(422, "VALIDATION_ERROR", "Invalid identifier.")


async def limit(db: AsyncSession, request: Request, key: str) -> list[str]:
    buckets = []
    for value, maximum in (
        ("ip:" + (request.client.host if request.client else "unknown"), 60),
        (key, 10),
    ):
        bucket = sha256(value.encode()).hexdigest()
        await db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:b,0))"), {"b": bucket}
        )
        await db.execute(
            text(
                "DELETE FROM auth_failures WHERE bucket=:b "
                "AND failed_at<=now()-interval '15 minutes'"
            ),
            {"b": bucket},
        )
        count = await db.scalar(
            text("SELECT count(*) FROM auth_failures WHERE bucket=:b"), {"b": bucket}
        )
        if count >= maximum:
            raise AuthFailure(429, "RATE_LIMITED", "Try again later.")
        buckets.append(bucket)
    return buckets


async def failed(db: AsyncSession, buckets: list[str]) -> None:
    await db.execute(
        text("INSERT INTO auth_failures(bucket) VALUES (:b)"), [{"b": b} for b in buckets]
    )
    await db.commit()
