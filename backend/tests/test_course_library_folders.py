"""Isolated folder commands, ownership, retries and migration boundaries."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from course_library_db import library_migration_db  # noqa: F401
from jsonschema import Draft202012Validator
from test_basic_quiz_api import browsers  # noqa: F401
from test_course_library import EXAMPLES, PATH, SPEC, get, seed_job, validate
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_quiz_followup_common import alembic

from app.main import app
from app.services.course_step_store import one

FOLDERS = PATH + "/folders"
PREVIOUS = "0074_course_library_settings"
DATA = {"name": "数据结构", "color": "#68acf9", "icon": "tree"}


def command(browser, method, url, body, expected, *, key=None, headers=None):
    options = dict(headers or {})
    if key is not None:
        options["Idempotency-Key"] = key
    result = browser.request(method, url, json=body, headers=options)
    assert result.status_code == expected, result.text
    assert result.headers["cache-control"] == "no-store"
    data = result.json()
    if expected >= 400:
        assert set(data) == {"code"}
    elif method != "DELETE":
        validate("CourseLibraryFolder", data)
    return data


@pytest.mark.usefixtures("library_migration_db")
def test_folder_upgrade_retains_rename_and_rejects_loss(browsers):  # noqa: F811
    owner, first, *_ = browsers

    async def seed(sessions):
        async with sessions.begin() as db:
            return (await seed_job(db, owner, "原目标", state="failed")).course_id

    course = dbwork(seed)
    path = f"{PATH}/courses/{course}"
    renamed = first.patch(path, json={"revision": 0, "display_title": "原课程"}).json()
    assert renamed["revision"] == 1
    down = alembic("downgrade", PREVIOUS)
    assert down.returncode == 0, down.stderr
    up = alembic("upgrade", "head")
    assert up.returncode == 0, up.stderr
    assert get(first, path=path) == renamed
    assert get(first, path=FOLDERS) == {"items": []}
    created = command(first, "POST", FOLDERS, DATA, 201, key="first")
    assert alembic("downgrade", PREVIOUS).returncode != 0
    assert command(first, "DELETE", f"{FOLDERS}/{created['id']}?revision=1", None, 200) == {
        "folder_id": created["id"], "detached_count": 0,
    }
    assert get(first, path=path) == renamed
    refused = alembic("downgrade", PREVIOUS)
    assert refused.returncode != 0 and "folders or receipts prevent downgrade" in refused.stderr
    assert command(first, "POST", FOLDERS, DATA, 404, key="first") == {"code": "NOT_FOUND"}

    async def receipt(sessions):
        async with sessions() as db:
            return await one(db, """
                SELECT key_digest,request_digest,folder_id FROM course_library_folder_receipts
                WHERE owner_id=:owner
            """, owner=owner)

    entry = dbwork(receipt)
    assert str(entry["folder_id"]) == created["id"]
    assert len(entry["key_digest"]) == len(entry["request_digest"]) == 64


def test_folder_commands_match_approved_examples(browsers):  # noqa: F811
    _, first, second, _ = browsers
    original = command(first, "POST", FOLDERS, DATA, 201, key="seed")
    twin = command(second, "POST", FOLDERS, DATA, 201, key="seed")
    assert original["id"] != twin["id"]
    assert get(second, path=FOLDERS)["items"] == [twin]
    steps = EXAMPLES["cases"]["folder_commands"]["steps"]
    sample_id = steps[0]["response"]["id"]
    actual_id = None
    for step in steps:
        expected = step["response"].copy()
        url = step["path"].replace(sample_id, actual_id or sample_id)
        body = command(first, step["method"], url, step.get("request"), step["status"],
                       key=step.get("idempotency_key"))
        if step["status"] == 201:
            actual_id = body["id"]
        for field in ("id", "folder_id"):
            if expected.get(field) == sample_id:
                expected[field] = actual_id
        assert body == expected
    assert get(first, path=FOLDERS)["items"] == [original]
    assert get(second, path=FOLDERS)["items"] == [twin]


def test_appearance_normalization_and_revisions(browsers):  # noqa: F811
    _, first, *_ = browsers
    colors = EXAMPLES["fixed"]["preset_colors"] + ["#2b71af"]
    icons = EXAMPLES["fixed"]["icons"]
    folder = command(first, "POST", FOLDERS, DATA, 201, key="appearance")
    url = f"{FOLDERS}/{folder['id']}"
    for index, icon in enumerate(icons):
        color = colors[index % len(colors)]
        change = {"revision": folder["revision"], "icon": icon, "color": color.upper()}
        folder = command(first, "PATCH", url, change, 200)
        assert folder["color"] == color and folder["icon"] == icon
        assert get(first, path=FOLDERS)["items"] == [folder]
    rename = {"revision": folder["revision"], "name": "  Cafe\u0301  "}
    updated = command(first, "PATCH", url, rename, 200)
    assert updated == {**folder, "name": "Café", "revision": folder["revision"] + 1}
    assert command(first, "PATCH", url, {**rename, "revision": updated["revision"]}, 200) == updated
    assert command(first, "PATCH", url, rename, 409) == {"code": "STALE_REVISION"}
    assert command(first, "DELETE", url + "?revision=1", None, 409) == {"code": "STALE_REVISION"}
    other = command(first, "POST", FOLDERS, {**DATA, "name": "Alpha"}, 201, key="other")
    duplicate = {"revision": updated["revision"], "name": "ALPHA"}
    assert command(first, "PATCH", url, duplicate, 409) == {
        "code": "NAME_TAKEN",
    }
    assert get(first, path=FOLDERS)["items"] == [other, updated]


def test_reject_invalid_and_unauthorized_commands(browsers):  # noqa: F811
    _, first, second, guest = browsers
    folder = command(first, "POST", FOLDERS, DATA, 201, key="owner")
    url = f"{FOLDERS}/{folder['id']}"
    for invalid in (
        {"name": " "}, {"name": "a\n"}, {"name": "题" * 121}, {"color": "url(x)"},
        {"color": "#fff"}, {"color": "#112233\n"}, {"icon": "<svg>"}, {"icon": "none"},
        {"parent_id": str(uuid4())}, {"owner_id": str(uuid4())},
    ):
        assert command(first, "POST", FOLDERS, {**DATA, **invalid}, 422, key="bad") == {
            "code": "INVALID_INPUT",
        }
    for body in (
        {"revision": 1}, {"revision": 1, "name": None}, {"revision": 1, "color": None},
        {"revision": True, "icon": None}, {"icon": "tree"}, {"revision": 1, "icon": "url"},
    ):
        assert command(first, "PATCH", url, body, 422) == {"code": "INVALID_INPUT"}
    assert command(first, "POST", FOLDERS, DATA, 422) == {"code": "INVALID_INPUT"}
    assert command(first, "DELETE", url, None, 422) == {"code": "INVALID_INPUT"}
    foreign = command(second, "PATCH", url, {"revision": 0, "icon": None}, 404)
    assert foreign == {"code": "NOT_FOUND"}
    assert command(second, "DELETE", url + "?revision=1", None, 404) == {"code": "NOT_FOUND"}
    assert get(guest, 403, path=FOLDERS) == {"code": "LOGIN_REQUIRED"}
    assert command(guest, "POST", FOLDERS, DATA, 403, key="guest") == {"code": "LOGIN_REQUIRED"}
    for headers in ({"Origin": "https://elsewhere.invalid"}, {"X-CSRF-Token": ""}):
        assert command(first, "DELETE", url + "?revision=1", None, 403, headers=headers) == {
            "code": "CSRF_FAILED",
        }
    assert get(first, path=FOLDERS)["items"] == [folder]
    assert get(second, path=FOLDERS)["items"] == []


def test_concurrent_create_replays_one_folder_and_contract(browsers):  # noqa: F811
    _, first, *_ = browsers

    def create():
        return first.post(FOLDERS, json=DATA, headers={"Idempotency-Key": "double-click"})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: create(), range(2)))
    assert sorted(r.status_code for r in results) == [200, 201]
    assert results[0].json() == results[1].json()
    assert get(first, path=FOLDERS)["items"] == [results[0].json()]
    for path in (FOLDERS, FOLDERS + "/{folder_id}"):
        for method, spec in SPEC["paths"][path].items():
            assert spec["operationId"] == app.openapi()["paths"][path][method]["operationId"]
            for result in spec["responses"].values():
                Draft202012Validator.check_schema(result["content"]["application/json"]["schema"])
