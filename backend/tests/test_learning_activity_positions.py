"""Isolated PostgreSQL coverage of verified activity sources and position fencing."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from catalog_fixtures import approval_fixture, package_fixture
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_accounts import guest
from test_basic_quiz_answers import login, paper  # noqa: F401
from test_basic_quiz_api import browsers  # noqa: F401
from test_course_topics import BANKER, draft
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_quiz_followup_common import alembic, submitted

from app.api.learning_positions import router
from app.models.course_generation_job import CourseGenerationJob
from app.services.catalog_package import validate_package
from app.services.catalog_publication import publish_catalog, revoke_catalog
from app.services.course_step_store import one, query
from app.services.learning_activity import backfill_submission_page, prune_learning_activity
from app.services.learning_positions import learning_material

HEAD = "0072_learning_activity"
PREVIOUS = "0071_personalized_practice"


def endpoint(course, kind="classroom"):
    return f"/api/courses/{course}/learning-position", {"kind": kind}


def browser_for(actor=None):
    site = FastAPI()
    site.include_router(router)
    headers = {"Origin": "https://testserver"}
    if actor is not None:
        headers["X-CSRF-Token"] = actor.headers["X-CSRF-Token"]
    return TestClient(site, base_url="https://testserver",
                      cookies=None if actor is None else actor.cookies, headers=headers)


def command(position, *, scene="scene-1"):
    return {**{key: position[key] for key in ("course_version", "lease", "position_revision")},
            "action": "scene_playback", "locator": {"kind": "classroom", "scene": scene}}


def send(browser, path, payload, key=None, status=200, code=None):
    result = browser.post(path, json=payload, headers={"Idempotency-Key": key or uuid4().hex})
    assert result.status_code == status, result.text
    assert result.headers["cache-control"] == "no-store"
    if code:
        assert result.json() == {"code": code}
    return result.json()


def assert_head(command_name, revision):
    result = alembic(command_name, revision)
    assert result.returncode == 0, result.stderr


def test_old_submission_upgrade_backfill_and_rollback(paper):  # noqa: F811
    assert_head("downgrade", PREVIOUS)
    _, _, submission, _, binding = submitted(paper)

    async def original(sessions):
        async with sessions() as db:
            return await one(db, "SELECT * FROM basic_quiz_submissions WHERE id=:id", id=submission)

    before = dbwork(original)
    assert_head("upgrade", HEAD)

    async def check(sessions):
        async with sessions.begin() as db:
            scope = {"owner": before["owner_id"], "id": submission}
            lookup = """SELECT * FROM learning_activity_index
                        WHERE owner_id=:owner AND source_id=:id"""
            assert await one(db, lookup, **scope) is None
            await query(db, "SAVEPOINT test_verified_backfill")
            page = await backfill_submission_page(db, owner=scope["owner"], source="basic_quiz")
            assert page.last == submission
            assert (page.scanned, page.inserted, page.unverified) == (1, 1, 0)
            await query(db, "ROLLBACK TO SAVEPOINT test_verified_backfill")
            assert await one(db, lookup, **scope) is None
            await query(db, "SAVEPOINT test_missing_evidence")
            await query(db, "UPDATE basic_quiz_submissions SET review_digest=:digest WHERE id=:id",
                        digest="0"*64, id=submission)
            missing = await backfill_submission_page(db, owner=scope["owner"], source="basic_quiz")
            assert (missing.scanned, missing.inserted, missing.unverified) == (1, 0, 1)
            await query(db, "ROLLBACK TO SAVEPOINT test_missing_evidence")
            first = await backfill_submission_page(db, owner=scope["owner"], source="basic_quiz")
            repeat = await backfill_submission_page(db, owner=scope["owner"], source="basic_quiz")
            assert first.inserted == 1 and repeat.inserted == 0
            activity = await one(db, lookup, **scope)
            assert activity["occurred_at"] == before["submitted_at"]
            assert activity["course_version"] == binding.course_version
            assert activity["basic_quiz_id"] == submission and activity["locator"] is None

    dbwork(check)
    assert dbwork(original) == before
    assert_head("downgrade", PREVIOUS)
    assert dbwork(original) == before
    assert_head("upgrade", HEAD)


def test_position_permissions_replay_and_stale_tabs(paper, monkeypatch):  # noqa: F811
    actor, other, new_session, account, _, body, _ = paper
    course = UUID(body["course_id"])
    path, params = endpoint(course)
    with browser_for(other) as outsider:
        assert outsider.get(path, params=params).status_code == 404
    assert other.post("/api/auth/logout").status_code == 204
    guest(other)
    with (
        browser_for() as anonymous, browser_for(other) as guest_browser, browser_for(actor) as page,
    ):
        assert anonymous.get(path, params=params).status_code == 401
        assert guest_browser.get(path, params=params).json() == {"code": "LOGIN_REQUIRED"}
        initial = page.get(path, params=params)
        assert initial.status_code == 200 and initial.headers["cache-control"] == "no-store"
        assert initial.json()["locator"] is None
        second = page.get(path, params=params).json()
        assert page.get(path, params={"kind": "unknown"}).status_code == 422
        payload = command(initial.json())
        idempotency = uuid4().hex
        assert page.post(path, json=payload, headers={"Idempotency-Key": idempotency,
                                                      "X-CSRF-Token": ""}).status_code == 403
        send(page, path, {**payload, "course_version": "old"}, status=409, code="STALE_VERSION")
        send(page, path, command(initial.json(), scene="unknown"), status=422, code="INVALID_INPUT")
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda _: send(page, path, payload, idempotency), range(2)))
        assert responses[0] == responses[1]
        send(page, path, command(initial.json(), scene="scene-2"), idempotency, 409, "KEY_REUSED")
        send(page, path, command(second), status=409, code="POSITION_CHANGED")
        saved = page.get(path, params=params).json()
        assert saved["locator"] == payload["locator"] and saved["position_revision"] == 1
        assert send(page, path, command(saved, scene="scene-2"))["position_revision"] == 2
        assert send(page, path, payload, idempotency) == responses[0]

    assert new_session.post("/api/auth/logout").status_code == 204
    login(new_session, account)
    with browser_for(new_session) as reopened:
        send(reopened, path, payload, idempotency, 409, "POSITION_CHANGED")
        old = reopened.get(path, params=params).json()
        assert old["locator"]["scene"] == "scene-2"

        async def next_version(db, owner, ident, test_catalog):
            material = await learning_material(db, owner, ident, test_catalog)
            return replace(material, version="test-material-v2")

        # Existing generated classrooms are immutable. Vary only the admitted
        # version at the resolver boundary to exercise a stale page and snapshot.
        with monkeypatch.context() as fixture:
            fixture.setattr("app.api.learning_positions.learning_material", next_version)
            send(reopened, path, command(old), status=409, code="STALE_VERSION")
            changed = reopened.get(path, params=params).json()
            assert changed["locator"] is None and changed["position_revision"] == 2
            assert changed["course_version"] == "test-material-v2"

        async def designated(_db, course_id):
            return body["course_version"] if course_id == course else None
        reopened.app.state.quiz_test_course_version = designated
        assert reopened.get(path, params=params).status_code == 404

    async def count(sessions):
        async with sessions() as db:
            row = await one(db, """
                SELECT count(*) AS total,min(ingest_seq) AS first,max(ingest_seq) AS last
                FROM learning_activity_index WHERE course_id=:course
            """, course=course)
            assert dict(row) == {"total": 2, "first": 1, "last": 2}

    dbwork(count)
    result = alembic("downgrade", PREVIOUS)
    assert result.returncode != 0 and "positions or activity prevent downgrade" in result.stderr


@pytest.mark.parametrize("paper", ["banker"], indirect=True)
def test_handout_retention_deletion_and_new_submit(paper):  # noqa: F811
    actor, _, submitted_id, _, binding = submitted(paper)
    course = UUID(binding.course_id)

    async def prepare(sessions):
        async with sessions.begin() as db:
            original = await one(db, """
                SELECT s.owner_id,s.submitted_at,c.original_goal,i.occurred_at
                FROM basic_quiz_submissions s JOIN learning_activity_index i
                  ON i.owner_id=s.owner_id AND i.source_id=s.id AND i.basic_quiz_id=s.id
                JOIN free_courses c ON c.id=i.private_course_id WHERE s.id=:id
            """, id=submitted_id)
            assert original["occurred_at"] == original["submitted_at"]
            db.add(CourseGenerationJob(
                id=uuid4(), user_id=original["owner_id"], course_id=course,
                published_course_id=course, idempotency_key=str(course), state="succeeded",
                goal=original["original_goal"],
                progress={"handout": {"status": "ready", "draft": draft(BANKER)}},
            ))
            return original["owner_id"]

    owner = dbwork(prepare)
    path, params = endpoint(course, "handout")
    with browser_for(actor) as page:
        current = page.get(path, params=params).json()
        payload = {**command(current), "action": "chapter_selected",
                   "locator": {"kind": "handout", "anchor": "topic-1"}}
        key = uuid4().hex
        send(page, path, {**payload, "locator": {"kind": "handout", "anchor": "reading"}},
             status=422, code="INVALID_INPUT")
        accepted = send(page, path, payload, key)
        assert accepted["locator"] == payload["locator"]

        async def age(sessions, receipts=False):
            async with sessions.begin() as db:
                await query(db, """
                    UPDATE learning_activity_index
                    SET occurred_at=clock_timestamp()-interval '8760 hours'
                    WHERE owner_id=:owner AND source='position'
                """, owner=owner)
                await query(db, """
                    UPDATE learning_position_leases
                    SET expires_at=clock_timestamp()-interval '1 second'
                    WHERE owner_id=:owner
                """, owner=owner)
                if receipts:
                    await query(db, """
                        UPDATE learning_position_receipts
                        SET expires_at=clock_timestamp()-interval '1 second'
                        WHERE owner_id=:owner
                    """, owner=owner)
                await prune_learning_activity(db, limit=50)
                assert await one(db, """
                    SELECT 1 FROM basic_quiz_submissions WHERE id=:id
                """, id=submitted_id)
                assert await one(db, """
                    SELECT 1 FROM learning_activity_index WHERE owner_id=:owner AND source_id=:id
                """, owner=owner, id=submitted_id)
                assert await one(db, """
                    SELECT 1 FROM learning_activity_index
                    WHERE owner_id=:owner AND source='position'
                """, owner=owner) is None

        dbwork(age)
        assert send(page, path, payload, key) == accepted
        dbwork(lambda sessions: age(sessions, receipts=True))
        send(page, path, payload, key, 409, "POSITION_CHANGED")
        assert page.get(path, params=params).json()["locator"] == payload["locator"]

        async def delete_user(sessions):
            async with sessions.begin() as db:
                await query(db, "DELETE FROM users WHERE id=:owner", owner=owner)
                for table in ("learning_activity_index", "learning_positions",
                              "learning_position_leases", "learning_position_receipts",
                              "learning_activity_watermarks"):
                    assert await one(db, f"SELECT 1 FROM {table} WHERE owner_id=:owner",
                                     owner=owner) is None

        dbwork(delete_user)
        assert page.get(path, params=params).status_code == 401


def test_formal_shared_position_is_per_learner_and_revoked(browsers):  # noqa: F811
    _, actor, other, _ = browsers

    async def publish(sessions):
        async with sessions.begin() as db:
            candidate = package_fixture()
            candidate.manifest["package_id"] = "act-" + uuid4().hex
            package = validate_package(candidate.payload())
            release = await publish_catalog(db, package, approval=approval_fixture(package),
                                            trusted_digest=package.digest)
            return release.id

    course = dbwork(publish)
    path, params = endpoint(course, "handout")
    with browser_for(actor) as first, browser_for(other) as second:
        initial = first.get(path, params=params).json()
        payload = {**command(initial), "action": "chapter_selected",
                   "locator": {"kind": "handout", "anchor": "stack"}}
        key = uuid4().hex
        assert send(first, path, payload, key)["position_revision"] == 1
        assert second.get(path, params=params).json()["locator"] is None

        async def revoke(sessions):
            async with sessions.begin() as db:
                await revoke_catalog(db, course)
            async with sessions() as db:
                for table in ("learning_positions", "learning_activity_index",
                              "learning_position_receipts", "learning_position_leases"):
                    assert await one(db, f"SELECT 1 FROM {table} WHERE course_id=:course",
                                     course=course) is None

        dbwork(revoke)
        assert second.get(path, params=params).status_code == 404
        send(first, path, payload, key, 404, "NOT_FOUND")
