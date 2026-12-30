import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import COOKIE_NAME
from app.core.database import create_database_engine
from app.main import app
from app.models.auth import User
from app.models.learning import StudentProfile

origin = "https://testserver"
password = "correct horse battery 45"
url = os.getenv("EDUMIND_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not url, reason="isolated PostgreSQL needed")


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setenv("EDUMIND_DATABASE_URL", url)


def client():
    return TestClient(app, base_url=origin, headers={"Origin": origin})


def guest(c):
    r = c.post("/api/auth/guest")
    assert r.status_code == 201, r.text
    c.headers["X-CSRF-Token"] = r.json()["csrf_token"]
    return r.json()["user"]["id"]


def credentials(name):
    return {"identifier": name, "password": password}


def test_upgrade():
    with client() as c:
        uid = UUID(guest(c))
        token = c.cookies[COOKIE_NAME]

        async def profile(check):
            engine = create_database_engine(url)
            try:
                async with AsyncSession(engine) as db:
                    if check:
                        u = await db.get(User, uid)
                        assert (
                            u.password_hash.startswith("$argon2id$")
                            and password not in u.password_hash
                        )
                        assert (
                            await db.scalar(
                                select(StudentProfile).where(StudentProfile.user_id == uid)
                            )
                        ).version == 3
                    else:
                        db.add(StudentProfile(user_id=uid, merge_rule_version="test", version=3))
                        await db.commit()
            finally:
                await engine.dispose()

        asyncio.run(profile(False))
        data = credentials("测试" + uuid4().hex[:12])
        for bad in [
            dict(data, user_id=str(uid)),
            dict(data, password="short"),
            dict(data, identifier="a@@b"),
        ]:
            r = c.post("/api/auth/register", json=bad)
            assert r.status_code == 422 and password not in r.text
        r = c.post("/api/auth/register", json=data)
        assert r.status_code == 201, r.text
        assert password not in r.text and r.json()["user"]["id"] == str(uid)
        assert not r.json()["user"]["is_guest"] and c.cookies[COOKIE_NAME] != token
        asyncio.run(profile(True))
        with client() as old:
            old.cookies.set(COOKIE_NAME, token)
            assert old.post("/api/auth/register", json=data).status_code == 401


def test_concurrent_email():
    name = uuid4().hex + "@Example.com"

    def register(value):
        with client() as c:
            guest(c)
            r = c.post("/api/auth/register", json=credentials(value))
            assert c.get("/api/auth/session").json()["user"]["is_guest"] == (r.status_code == 409)
            return r.status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(register, [name, name.lower()])) == [201, 409]


def test_legacy_identity_cannot_upgrade(monkeypatch):
    with client() as c:
        uid = UUID(guest(c))

        async def quarantine():
            engine = create_database_engine(url)
            try:
                async with AsyncSession(engine) as db:
                    (await db.get(User, uid)).kind = "legacy"
                    await db.commit()
            finally:
                await engine.dispose()

        asyncio.run(quarantine())
        assert c.post("/api/auth/register", json=credentials("legacy")).status_code == 401
        monkeypatch.setattr(app.state, "local_workspace_owner", uid, raising=False)
        fresh = c.post("/api/auth/guest")
        assert fresh.status_code == 201 and fresh.json()["user"]["id"] != str(uid)


@pytest.mark.parametrize("remember", [True, False])
def test_login_lifecycle(remember):
    data = credentials("User" + uuid4().hex[:16])
    with client() as c:
        account = guest(c)
        assert c.post("/api/auth/register", json=data).status_code == 201
    with client() as c:
        visitor = guest(c)
        old = c.cookies[COOKIE_NAME]
        assert c.post("/api/auth/login", json=dict(data, password="x" * 16)).status_code == 401
        assert c.get("/api/auth/me").json()["id"] == visitor
        r = c.post("/api/auth/login", json=dict(data, remember_me=remember))
        assert r.status_code == 200 and r.json()["user"]["id"] == account != visitor
        assert ("Max-Age=2592000" in r.headers["set-cookie"]) == remember
        assert c.post("/api/auth/logout").status_code == 403
        token = c.cookies[COOKIE_NAME]
        assert old != token
    with client() as restarted:
        restarted.cookies.set(COOKIE_NAME, token, domain="testserver.local")
        assert restarted.get("/api/auth/session").json() == r.json()
        restarted.headers["X-CSRF-Token"] = r.json()["csrf_token"]
        assert restarted.post("/api/auth/logout", headers={"Origin": "null"}).status_code == 403
        assert restarted.post("/api/auth/logout").status_code == 204
        assert restarted.post("/api/auth/logout").status_code == 204
        for value in (old, token):
            restarted.cookies.set(COOKIE_NAME, value)
            assert restarted.get("/api/auth/me").status_code == 401


def test_loopback_and_missing_origin(monkeypatch):
    address = "http://127.0.0.1:5217"
    monkeypatch.setenv("EDUMIND_LOOPBACK_HTTP", "1")
    with TestClient(app, base_url=address, client=("127.0.0.1", 1234)) as c:
        assert c.post("/api/auth/guest").status_code == 403
        c.headers["Origin"] = address
        r = c.post("/api/auth/guest")
        assert "edumind_workspace_v2" in r.cookies
        assert c.get("/api/auth/session").status_code == 200
        assert c.get("/api/auth/session", headers={"Forwarded": "anything"}).status_code == 403


@pytest.mark.parametrize("remember,hours", [(False, 2), (True, 720)])
def test_absolute_expiration(monkeypatch, remember, hours):
    from datetime import datetime, timezone

    import app.core.auth as auth

    with client() as c:
        guest(c)
        data = credentials("test" + uuid4().hex[:16])
        data["remember_me"] = remember
        r = c.post("/api/auth/register", json=data)
        expiry = datetime.fromisoformat(r.json()["expires_at"])
        assert abs((expiry - datetime.now(timezone.utc)).total_seconds() - hours * 3600) < 5

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return expiry

        monkeypatch.setattr(auth, "datetime", Clock)
        assert c.get("/api/auth/session").status_code == 401
