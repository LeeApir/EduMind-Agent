"""Owner-scoped display name and migration regressions against isolated PostgreSQL."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from uuid import UUID, uuid4

import pytest
from course_library_db import library_migration_db  # noqa: F401
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from test_accounts import client
from test_basic_quiz_answers import paper  # noqa: F401
from test_basic_quiz_api import browsers  # noqa: F401
from test_course_generation_jobs import (
    account,
    prepare_step_fixture,
    setup,  # noqa: F401
    step_resume,
)
from test_course_library import PATH, SPEC, get, seed_job, validate
from test_course_topics import STACK, material
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_quiz_followup_common import alembic, submitted

from app.main import app
from app.models.free_course import FreeCourse
from app.services.course_step_store import one, query
from app.services.generated_classrooms import save_generated_classroom

PREVIOUS = "0073_profile_evaluation"


def patch(browser, course, body, status=200, *, headers=None):
    result = browser.patch(f"{PATH}/courses/{course}", json=body, headers=headers)
    assert result.status_code == status, result.text
    assert result.headers["cache-control"] == "no-store"
    return result.json()


@pytest.mark.usefixtures("library_migration_db")
def test_empty_settings_round_trip_preserves_existing_course(browsers):  # noqa: F811
    owner, learner, *_ = browsers
    course = uuid4()

    async def seed(sessions):
        async with sessions.begin() as db:
            await save_generated_classroom(db, owner, course, "栈", material(course, "栈", STACK))

    dbwork(seed)
    path = f"{PATH}/courses/{course}"
    original = learner.get(f"/api/free-courses/{course}").json()
    before = get(learner, path=path)
    result = alembic("downgrade", PREVIOUS)
    assert result.returncode == 0, result.stderr

    async def absent(sessions):
        async with sessions() as db:
            return (await one(db, "SELECT to_regclass('course_library_settings') AS table_id"))[
                "table_id"
            ]
    assert dbwork(absent) is None
    result = alembic("upgrade", "head")
    assert result.returncode == 0, result.stderr
    assert dbwork(absent) is not None
    assert learner.get(f"/api/free-courses/{course}").json() == original
    assert get(learner, path=path) == before


@pytest.mark.usefixtures("library_migration_db")
def test_rename_uses_id_and_revision_preserving_original_evidence(paper):  # noqa: F811
    learner, _, same_account, _, quiz_path, body, _ = paper
    course = UUID(body["course_id"])
    owner = UUID(learner.get("/api/auth/session").json()["user"]["id"])
    twin = uuid4()

    async def add_twin(sessions):
        async with sessions.begin() as db:
            await save_generated_classroom(db, owner, twin, "栈", material(twin, "栈", STACK))
    dbwork(add_twin)
    _, _, submission, _, _ = submitted(paper)

    async def originals(sessions):
        async with sessions() as db:
            return await one(db, """
                SELECT to_jsonb(c) AS original,
                  (SELECT jsonb_agg(to_jsonb(q)) FROM basic_quiz_submissions q
                   WHERE q.id=:submission) AS submissions,
                  (SELECT jsonb_agg(to_jsonb(e) ORDER BY e.question_id) FROM basic_quiz_evidence e
                   WHERE e.submission_id=:submission) AS evidence,
                  (SELECT count(*) FROM om_run_settlements) AS settlements
                FROM free_courses c WHERE c.id=:course
            """, course=course, submission=submission)

    initial = dbwork(originals)
    assert initial["submissions"] and initial["evidence"]
    old = get(learner, path=f"{PATH}/courses/{course}")
    old_twin = get(learner, path=f"{PATH}/courses/{twin}")
    before = get(learner, scope="personal", sort="name", q="栈", limit=1)
    assert before["next_cursor"]
    renamed = patch(learner, course, {"revision": 0, "display_title": "  Cafe\u0301 % 栈  "})
    validate("PersonalCourseLibraryCard", renamed)
    assert renamed == {**old, "display_title": "Café % 栈", "revision": 1}
    assert get(learner, path=f"{PATH}/courses/{twin}") == old_twin
    assert get(same_account, path=f"{PATH}/courses/{course}") == renamed
    assert get(learner, 409, scope="personal", sort="name", q="栈", limit=1,
               cursor=before["next_cursor"]) == {"code": "CURSOR_STALE"}
    found = get(learner, scope="personal", sort="name", q="CAFé %")["items"]
    assert found == [renamed]
    assert get(learner, scope="personal", q="CAFÉ %")["items"] == []
    assert patch(learner, course, {"revision": 1, "display_title": "Cafe\u0301 % 栈"}) == renamed
    assert patch(learner, course, {"revision": 0, "display_title": "Café % 栈"}, 409) == {
        "code": "STALE_REVISION",
    }

    def update(browser, title):
        reply = browser.patch(f"{PATH}/courses/{course}",
                              json={"revision": 1, "display_title": title})
        return reply.status_code, reply.json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(update, browser, title) for browser, title in (
            (learner, "设备甲"), (same_account, "设备乙"),
        )]
        results = dict(job.result() for job in jobs)
    assert set(results) == {200, 409} and results[409] == {"code": "STALE_REVISION"}
    assert results[200]["revision"] == 2
    assert get(same_account, path=f"{PATH}/courses/{course}") == results[200]

    reset = patch(learner, course, {"revision": 2, "display_title": None})
    assert reset == {**old, "revision": 3}
    assert get(same_account, path=f"{PATH}/courses/{course}") == reset
    assert learner.get(quiz_path).json()["submission_id"] == str(submission)
    assert dbwork(originals) == initial
    assert patch(learner, course, {"revision": 0, "display_title": "旧请求"}, 409) == {
        "code": "STALE_REVISION",
    }
    result = alembic("downgrade", PREVIOUS)
    assert result.returncode != 0 and "Course library settings prevent downgrade" in result.stderr
    assert get(learner, path=f"{PATH}/courses/{course}") == reset


def test_rename_validation_csrf_and_scope(browsers, monkeypatch):  # noqa: F811
    owner, learner, outsider, guest = browsers
    course, tester, shared = uuid4(), uuid4(), uuid4()

    async def fixtures(sessions):
        async with sessions.begin() as db:
            db.add(FreeCourse(id=course, user_id=owner, original_goal="待整理"))
            db.add(FreeCourse(id=tester, user_id=owner, original_goal="测试"))
            db.add(FreeCourse(id=shared, user_id=owner, original_goal="范围冲突"))
            await query(db, """
                INSERT INTO catalog_releases
                  (id,package_id,version,manifest_digest,graph_version,payload,approval,status)
                VALUES (:id,:package,'1',:digest,'test','{}','{}','approved')
            """, id=shared, package=str(shared), digest=shared.hex * 2)

    dbwork(fixtures)
    monkeypatch.setattr(app.state, "test_course_ids", lambda: {tester}, raising=False)
    args = {"revision": 0, "display_title": "新版标题"}
    for ident in (uuid4(), tester, shared):
        assert patch(learner, ident, args, 404) == {"code": "NOT_FOUND"}
    assert patch(outsider, course, args, 404) == {"code": "NOT_FOUND"}
    assert patch(guest, course, args, 403) == {"code": "LOGIN_REQUIRED"}
    with closing(client()) as anonymous:
        assert patch(anonymous, course, args, 401) == {"code": "UNAUTHORIZED"}
    for headers in ({"X-CSRF-Token": ""}, {"Origin": "https://elsewhere.invalid"},
                    {"Sec-Fetch-Site": "cross-site"}):
        assert patch(learner, course, args, 403, headers=headers) == {"code": "CSRF_FAILED"}
    for bad in ("   ", "标题\n", "a\u0000b", "a\u0085b", "题"*121, 123, True, []):
        assert patch(learner, course, {**args, "display_title": bad}, 422) == {
            "code": "INVALID_INPUT",
        }
    for bad in (
        {"revision": 0}, {"display_title": None}, {**args, "revision": True},
        {**args, "revision": -1}, {**args, "folder_id": "bad"}, {**args, "owner_id": str(owner)},
    ):
        assert patch(learner, course, bad, 422) == {"code": "INVALID_INPUT"}

    unchanged = patch(learner, course, {"revision": 0, "display_title": None})
    assert unchanged["revision"] == 0 and unchanged["display_title"] == "待整理"
    assert patch(learner, course, {**args, "display_title": "题"*120})["revision"] == 1
    assert patch(learner, course, {**args, "revision": 1})["display_title"] == args["display_title"]
    schemas = SPEC["paths"][PATH + "/courses/{course_id}"]["patch"]
    assert schemas["operationId"] == app.openapi()["paths"][PATH + "/courses/{course_id}"]["patch"][
        "operationId"
    ]
    Draft202012Validator(schemas["requestBody"]["content"]["application/json"]["schema"]).validate(
        args
    )


def test_failed_job_can_be_renamed_before_resume_and_publish(setup):  # noqa: F811
    adapter, _ = setup
    adapter.scene_types = ["slide"] * 10
    adapter.fail_at, adapter.failure = 9, "invalid-action"
    browser = TestClient(app, base_url="https://testserver")
    headers = account(browser)
    course, _, _, run = prepare_step_fixture(browser, headers, adapter, automatic=False)
    path = f"/api/om-course-jobs/{course}/classroom"
    card_path = f"{PATH}/courses/{course}"
    library_headers = {
        "Origin": str(browser.base_url).rstrip("/"), "X-CSRF-Token": headers["X-CSRF-Token"],
    }

    assert run()
    protocol = {"X-Course-Protocol": "2"}
    before = browser.get(path, headers=protocol).json()
    assert before["job"]["status"] == "failed"
    first = get(browser, path=card_path)
    assert first["classroom"]["saved_scenes"] == 8
    assert "resume_generation" in first["actions"] and first["course_version"] is None
    named = patch(browser, course, {"revision": 0, "display_title": "我自己的链表课"},
                  headers=library_headers)
    assert named == {**first, "display_title": "我自己的链表课", "revision": 1}
    assert get(browser, scope="personal", q="我自己的链表课")["items"] == [named]
    assert browser.get(path, headers=protocol).json() == before
    assert step_resume(browser, course, headers, before["job"]["revision"]).status_code == 202

    adapter.failure = ""
    adapter.call_offset = -1
    assert run()
    ready = browser.get(path, headers=protocol).json()
    assert ready["job"]["status"] == "succeeded"
    assert ready["job"]["goal"] == before["job"]["goal"]
    assert ready["classroom"]["scenes"][:8] == before["classroom"]["scenes"]
    assert ready["classroom"]["title"] == before["classroom"]["title"]
    reopened = get(browser, path=card_path)
    assert reopened["course_id"] == course and reopened["revision"] == 1
    assert reopened["display_title"] == named["display_title"]
    assert reopened["classroom"]["state"] == "ready" and reopened["classroom"]["saved_scenes"] == 10
    assert reopened["course_version"] and "open_course" in reopened["actions"]
    assert get(browser, scope="personal", q="我自己的链表课")["items"] == [reopened]


def test_rename_serializes_with_same_id_publication(browsers):  # noqa: F811
    owner, learner, *_ = browsers
    course = uuid4()

    async def exercise(sessions):
        async with sessions.begin() as db:
            await seed_job(db, owner, "原始学习目标", course=course)

        async with sessions.begin() as publisher:
            pid = (await one(publisher, "SELECT pg_backend_pid() AS pid"))["pid"]
            await query(publisher, "SET LOCAL lock_timeout='5s'")
            await query(publisher, """
                SELECT id FROM om_course_jobs WHERE course_id=:course FOR UPDATE
            """, course=course)
            rename = asyncio.create_task(asyncio.to_thread(
                patch, learner, course, {"revision": 0, "display_title": "发布时改名"},
            ))
            async with sessions() as inspector, asyncio.timeout(5):
                while True:
                    blocked = await one(inspector, """
                        SELECT EXISTS (SELECT 1 FROM pg_stat_activity
                                       WHERE :pid=ANY(pg_blocking_pids(pid))) AS waiting
                    """, pid=pid)
                    if blocked["waiting"]:
                        break
                    await asyncio.sleep(0.02)
            await save_generated_classroom(
                publisher, owner, course, "原始学习目标", material(course, "课件原标题", STACK),
            )
            await query(publisher, """
                UPDATE om_course_jobs SET state='succeeded',published_course_id=:course
                WHERE course_id=:course
            """, course=course)
        return await rename

    card = dbwork(exercise)
    assert card["course_id"] == str(course)
    assert card["display_title"] == "发布时改名" and card["revision"] == 1
    assert card["classroom"]["state"] == "ready"
    assert get(learner, path=f"{PATH}/courses/{course}") == card
