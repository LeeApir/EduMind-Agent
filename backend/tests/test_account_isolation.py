"""HTTP boundary tests with real owner rows, fixed content and offline course replay."""

import asyncio
from uuid import UUID, uuid4

import pytest
from catalog_fixtures import approval_fixture, package_fixture
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_accounts import client, credentials, guest, url
from test_free_course_api import dbwork, ready

from app.core.auth import COOKIE_NAME, account_session_active, token_hash
from app.core.database import create_database_engine
from app.models.free_course_writes import FreeCourseOperation
from app.services.catalog_package import validate_package
from app.services.catalog_publication import publish_catalog

pytestmark = pytest.mark.skipif(not url, reason="isolated PostgreSQL needed")


def register(c):
    uid = guest(c)
    result = c.post("/api/auth/register", json=credentials(uuid4().hex))
    assert result.status_code == 201
    c.headers["X-CSRF-Token"] = result.json()["csrf_token"]
    c.headers["Idempotency-Key"] = uuid4().hex
    return UUID(uid)


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setenv("EDUMIND_DATABASE_URL", url)
    calls = []

    def forbidden(*args, **kwargs):
        calls.append(1)
        pytest.fail("unexpected provider")

    for target in (
        "core.provider_factory",
        "services.profile_behavior_updates",
        "api.classroom",
        "api.learning_sessions",
    ):
        monkeypatch.setattr("app." + target + ".build_default_provider_gateway", forbidden)
    yield
    assert not calls


async def publish():
    engine = create_database_engine(url)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            package = package_fixture()
            package.manifest["package_id"] = "account-" + uuid4().hex
            package = validate_package(package.payload())
            release = await publish_catalog(
                db, package, approval=approval_fixture(package), trusted_digest=package.digest
            )
            await db.commit()
            return str(release.id), package.nodes["array"]["exercise"]["items"]
    finally:
        await engine.dispose()


def test_fixed_guest_and_private_answers():
    release, items = asyncio.run(publish())
    with client() as c, client() as other:
        guest(c)
        c.headers["Idempotency-Key"] = uuid4().hex
        enrollment = c.post(
            "/api/catalog/sessions", json={"release_id": release, "node_id": "array"}
        )
        path = "/api/learning-units/" + enrollment.json()["learning_unit_id"]
        resources = c.get(path).json()["scenes"][0]["resources"]
        quiz = next(r for r in resources if r["type"] == "exercise")
        assert "answer" not in str(quiz["content"])
        payload = {
            "resource_id": quiz["id"],
            "resource_version": 1,
            "answers": [{"question_id": q["id"], "answer": "wrong"} for q in items],
        }
        c.headers["Idempotency-Key"] = uuid4().hex
        result = c.post("/api/quiz-submissions", json=payload)
        assert result.status_code == 200, result.text
        assert [q["reference_answer"] for q in result.json()["question_results"]] == [
            q["answer"] for q in items
        ]
        assert result.json()["profile_update_status"] == "no_change"
        latest = "/api/quiz-submissions/latest?resource_version=1&resource_id=" + quiz["id"]
        r = c.post("/api/auth/register", json=credentials(uuid4().hex))
        assert r.status_code == 201
        assert c.get(latest).status_code == 200
        register(other)
        assert other.get(path).status_code == 404
        assert other.get(latest).status_code == 404
        assert other.post("/api/quiz-submissions", json=payload).status_code == 404


def test_guest_cannot_dispatch_or_read_private_events():
    with client() as c:
        guest(c)
        cid = str(uuid4())
        for path in [
            "/api/om-course-jobs",
            "/api/om-course-jobs/" + cid + "/resume",
            "/api/free-courses",
            "/api/providers/connections/" + cid + "/test",
            "/api/om-course-jobs/" + cid + "/handout/retry",
            "/api/learning-units/" + cid + "/animations/generate",
            "/api/learning-units/" + cid + "/classroom/messages",
            "/api/animation-jobs/" + cid + "/retry",
        ]:
            r = c.post(path, json={})
            assert r.status_code == 403 and r.json()["code"] == "LOGIN_REQUIRED", path
        assert c.get("/api/animation-jobs/" + cid + "/events").status_code == 403


def test_course_and_sse_ownership():
    with client() as c, client() as other, client() as visitor:
        owner = register(c)
        register(other)
        guest(visitor)
        cid, *_ = ready(owner)

        async def operation(sessions):
            async with sessions() as db:
                return await db.scalar(
                    select(FreeCourseOperation.id).where(FreeCourseOperation.course_id == cid)
                )

        path = f"/api/free-courses/{cid}"
        op = path + "/operations/" + str(dbwork(operation))
        stream = op + "/events"
        assert c.get(path).status_code == 200
        assert "event: done" in c.get(stream).text
        for user, status in ((other, 404), (visitor, 403)):
            for route in (path, op, stream):
                assert user.get(route).status_code == status
            assert user.get(stream, headers={"Last-Event-ID": "1"}).status_code == status

        digest = token_hash(c.cookies[COOKIE_NAME])

        async def active(sessions):
            return await account_session_active(sessions, owner, digest)

        assert dbwork(active)
        assert c.post("/api/auth/logout").status_code == 204
        assert not dbwork(active)
        assert c.get(stream, headers={"Last-Event-ID": "1"}).status_code == 401
