"""Membership changes must leave the original learning records intact."""

from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
from course_library_db import library_migration_db  # noqa: F401
from jsonschema import Draft202012Validator
from test_basic_quiz_answers import paper  # noqa: F401
from test_basic_quiz_api import browsers  # noqa: F401
from test_course_library import PATH, SPEC, get, seed_job, validate
from test_course_library_folders import DATA, FOLDERS, command
from test_course_library_rename import patch
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_quiz_followup_common import alembic, submitted

from app.main import app
from app.services.course_step_store import one


def create(browser, name):
    body = {**DATA, "name": name}
    return command(browser, "POST", FOLDERS, body, 201, key=name.encode().hex())["id"]


def counts(browser):
    return {f["id"]: f["course_count"] for f in get(browser, path=FOLDERS)["items"]}


@pytest.mark.usefixtures("library_migration_db")
def test_membership_and_learning_invariants(paper, monkeypatch):  # noqa: F811
    first, other, _, _, quiz_path, body, _ = paper
    owner = UUID(first.get("/api/auth/session").json()["user"]["id"])
    other_owner = UUID(other.get("/api/auth/session").json()["user"]["id"])
    course = body["course_id"]
    submitted(paper)

    async def seed(sessions):
        async with sessions.begin() as db:
            task = await seed_job(db, owner, "未完成课程", state="failed")
            foreign = await seed_job(db, other_owner, "乙的课", state="failed")
            return str(task.course_id), str(foreign.course_id)

    task, foreign = dbwork(seed)
    home = f"{PATH}/courses/{course}"
    original = get(first, path=home)
    assert original["quiz"]["state"] == "submitted"

    def learning_records():
        return [get(first, path=path) for path in (
            f"/api/free-courses/{course}", quiz_path, f"/api/courses/{course}/mastery",
            "/api/mistakes", f"/api/courses/{course}/analysis",
        )]

    before = learning_records()

    async def facts(sessions):
        async with sessions() as db:
            return await one(db, """
                SELECT (SELECT to_jsonb(j) FROM om_course_jobs j WHERE j.course_id=:task) AS job,
                       (SELECT jsonb_agg(to_jsonb(e) ORDER BY e.question_id)
                        FROM basic_quiz_evidence e WHERE e.owner_id=:owner) AS evidence,
                       (SELECT jsonb_agg(to_jsonb(a) ORDER BY a.ingest_seq)
                        FROM learning_activity_index a WHERE a.owner_id=:owner) AS activity
            """, task=UUID(task), owner=owner)

    raw = dbwork(facts)
    assert raw["activity"] and raw["evidence"]
    a, b = create(first, "甲"), create(first, "乙")
    separate = create(other, "甲")
    other_card = patch(other, foreign, {"revision": 0, "folder_id": separate})
    assert counts(other) == {separate: 1}
    assert get(first, scope="personal", folder_id=b)["items"] == []
    assert get(first, 404, scope="personal", folder_id=separate) == {"code": "NOT_FOUND"}
    assert get(first, 422, scope="shared", folder_id=a) == {"code": "INVALID_INPUT"}
    for invalid in (separate, str(uuid4())):
        attempt = {"revision": 0, "folder_id": invalid, "display_title": "禁止写入"}
        assert patch(first, course, attempt, 404) == {"code": "NOT_FOUND"}
        assert get(first, path=home) == original
    assert patch(first, foreign, {"revision": 1, "folder_id": a}, 404) == {"code": "NOT_FOUND"}
    assert patch(first, course, {"revision": 0, "folder_id": "bad"}, 422) == {
        "code": "INVALID_INPUT",
    }
    assert patch(first, course, {"revision": 0, "folder_id": a}, 403,
                 headers={"X-CSRF-Token": ""}) == {"code": "CSRF_FAILED"}
    assert counts(first) == {a: 0, b: 0}

    move = {"revision": 0, "folder_id": a, "display_title": "我的栈课"}
    schema = SPEC["paths"][PATH + "/courses/{course_id}"]["patch"]
    request_schema = schema["requestBody"]["content"]["application/json"]["schema"]
    Draft202012Validator(request_schema).validate(move)
    moved = patch(first, course, move)
    validate("PersonalCourseLibraryCard", moved)
    assert moved == {**original, "revision": 1, "folder_id": a, "display_title": "我的栈课"}
    assert patch(first, course, {**move, "revision": 1}) == moved
    assert patch(first, course, move, 409) == {"code": "STALE_REVISION"}
    assert patch(first, task, {"revision": 0, "folder_id": a})["revision"] == 1
    assert patch(first, task, {"revision": 1, "folder_id": a})["revision"] == 1
    assert counts(first) == {a: 2, b: 0}
    assert get(first, scope="personal", folder_id=a, q="我的栈")["items"] == [moved]
    failed = get(first, scope="personal", folder_id=a, state="failed")["items"]
    assert [item["course_id"] for item in failed] == [task]
    assert len(get(first, scope="personal")["items"]) == 2
    page = get(first, scope="personal", folder_id=a, limit=1)
    assert page["next_cursor"]
    assert patch(first, task, {"revision": 1, "folder_id": b})["revision"] == 2
    assert counts(first) == {a: 1, b: 1}
    assert get(first, 409, scope="personal", folder_id=a, limit=1, cursor=page["next_cursor"]) == {
        "code": "CURSOR_STALE",
    }
    assert patch(first, task, {"revision": 2, "folder_id": None})["revision"] == 3
    assert counts(first) == {a: 1, b: 0}
    assert patch(first, task, {"revision": 3, "folder_id": a})["revision"] == 4
    renamed = patch(first, task, {"revision": 4, "display_title": "任务改名"})
    assert renamed["folder_id"] == a and renamed["revision"] == 5
    assert command(first, "PATCH", f"{FOLDERS}/{a}", {"revision": 1, "icon": None}, 200)[
        "course_count"
    ] == 2
    assert command(first, "POST", FOLDERS, {**DATA, "name": "甲"}, 200, key="甲".encode().hex())[
        "course_count"
    ] == 2
    with monkeypatch.context() as hidden:
        hidden.setattr(app.state, "test_course_ids", lambda: {UUID(task)}, raising=False)
        assert counts(first) == {a: 1, b: 0}
        assert get(first, scope="personal", folder_id=a)["items"] == [moved]
    refused = alembic("downgrade", "0075_course_library_folders")
    assert refused.returncode != 0 and "memberships prevent downgrade" in refused.stderr
    assert command(first, "DELETE", f"{FOLDERS}/{a}?revision=2", None, 200) == {
        "folder_id": a, "detached_count": 2,
    }
    assert counts(first) == {b: 0}
    assert get(first, 404, scope="personal", folder_id=a) == {"code": "NOT_FOUND"}
    assert get(first, path=home) == {**moved, "revision": 2, "folder_id": None}
    assert get(first, path=f"{PATH}/courses/{task}") == {
        **renamed, "folder_id": None, "revision": 6,
    }
    assert patch(first, course, {"revision": 2, "folder_id": a}, 404) == {"code": "NOT_FOUND"}
    assert get(other, path=f"{PATH}/courses/{foreign}") == other_card
    assert counts(other) == {separate: 1}
    assert learning_records() == before
    assert dbwork(facts) == raw


def test_delete_and_move_are_serialized(browsers):  # noqa: F811
    owner, learner, *_ = browsers

    async def seed(sessions):
        async with sessions.begin() as db:
            return (await seed_job(db, owner, "原任务", state="failed")).course_id

    course = dbwork(seed)
    folder = create(learner, "并发")
    url = f"{PATH}/courses/{course}"
    with ThreadPoolExecutor(max_workers=2) as pool:
        move = pool.submit(learner.patch, url, json={"revision": 0, "folder_id": folder})
        delete = pool.submit(learner.delete, f"{FOLDERS}/{folder}?revision=1")
    assert delete.result().status_code == 200
    final = get(learner, path=url)
    assert final["folder_id"] is None and counts(learner) == {}
    detached = delete.result().json()["detached_count"]
    assert (move.result().status_code, detached, final["revision"]) in (
        (200, 1, 2), (404, 0, 0),
    )
    assert final["display_title"] == "原任务"
