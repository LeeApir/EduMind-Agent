"""Exercise the mounted course library and its existing scheduler boundaries."""

import json
from contextlib import closing
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from uuid import UUID, uuid4

from catalog_fixtures import approval_fixture, package_fixture
from jsonschema import Draft202012Validator
from PIL import Image, ImageChops
from test_account_isolation import register
from test_accounts import client
from test_basic_quiz_answers import paper  # noqa: F401
from test_basic_quiz_api import browsers  # noqa: F401
from test_course_topics import BANKER, STACK, material
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_free_course_snapshots import CONTENT
from test_free_course_snapshots import setup as open_legacy_snapshot
from test_free_scene_availability import make_validation
from test_free_scene_availability import setup as open_scene_course
from test_generated_classrooms import artifact as single_slide
from test_generated_classrooms import widget_artifact
from test_learning_activity_positions import command, endpoint, send
from test_quiz_followup_common import submitted

from app.main import app
from app.models.course_generation_job import CourseGenerationJob
from app.models.free_course import FreeCourse
from app.services import course_library_covers as covers
from app.services.catalog_package import validate_package
from app.services.catalog_publication import publish_catalog, revoke_catalog
from app.services.course_library import PERSONAL_CANDIDATES
from app.services.course_runtime import activate_dispatch
from app.services.course_step_store import JobScope, one, query
from app.services.course_step_worker import StepTrialLimits, provision_isolated_job
from app.services.course_topic_publication import notify_topic_publication
from app.services.course_topics import read_topic_work
from app.services.free_scene_availability import commit_scene
from app.services.generated_classrooms import admit_generated_classroom, save_generated_classroom

PATH = "/api/course-library"
DOCS = Path(__file__).parents[2] / "docs/api"
EXAMPLES = json.loads((DOCS / "course-library.examples.json").read_text())
SPEC = json.loads((DOCS / "openapi.yaml").read_text())
OLD = datetime(2020, 1, 1, tzinfo=UTC)


def get(browser, status=200, path=PATH, **params):
    result = browser.get(path, params=params)
    assert result.status_code == status, result.text
    assert result.headers["Cache-Control"] == "no-store"
    return result.json()


def fetch_cover(browser, scope, cid, key, status=200, **params):
    result = browser.get(f"{PATH}/covers/{scope}/{cid}", params={"key": key, **params})
    assert result.status_code == status, result.text
    for header, value in EXAMPLES["cases"]["covers"]["headers"].items():
        assert result.headers[header] == value
    if status == 200:
        assert result.headers["Content-Type"] == "image/png"
        assert len(result.content) < 320 * 180
        with Image.open(BytesIO(result.content)) as image:
            assert image.format == "PNG" and image.size == (320, 180)
            image.verify()
    return result


def validate(name, body):
    Draft202012Validator({
        **SPEC["components"]["schemas"][name], "components": SPEC["components"],
    }).validate(body)


async def seed_job(db, owner, goal, *, state="queued", course=None):
    job = CourseGenerationJob(
        user_id=owner, course_id=course or uuid4(), goal=goal, idempotency_key=uuid4().hex,
        created_at=OLD, state=state, failure_code="GENERATION_FAILED" if state=="failed" else None,
    )
    db.add(job)
    await db.flush()
    return job


def test_personal_pages_search_status_and_stale_cursor(browsers, monkeypatch):  # noqa: F811
    owner, first, second, guest = browsers
    other = UUID(second.get("/api/auth/session").json()["user"]["id"])
    test = uuid4()
    bad = uuid4()
    complete, same_title = uuid4(), uuid4()

    async def seed(sessions):
        async with sessions.begin() as db:
            await activate_dispatch(db, drained=True)
            for cid in (complete, same_title):
                artifact = admit_generated_classroom(cid, material(cid, "栈与后进先出", STACK))
                db.add(FreeCourse(id=cid, user_id=owner, original_goal="栈", created_at=OLD,
                                  generated_classroom=artifact))
                await db.flush()
                await notify_topic_publication(db, cid, "栈", artifact)
            existing = await seed_job(db, owner, "栈", course=complete)
            existing.state, existing.published_course_id = "succeeded", complete
            ids = [complete, same_title]
            for n in range(23):
                job = await seed_job(db, owner, f"全量标记 {n:02d}",
                                     state="failed" if n < 2 else "queued")
                ids.append(job.course_id)
            db.add(FreeCourse(id=test, user_id=owner, original_goal="专属测试课", created_at=OLD))
            db.add(FreeCourse(id=bad, user_id=other, original_goal="他人课", created_at=OLD))
            await seed_job(db, owner, "同 ID 异主冲突", course=bad)
            return ids

    expected = sorted(map(str, dbwork(seed)))
    monkeypatch.setattr(app.state, "test_course_ids", lambda: {test}, raising=False)
    args = dict(scope="personal", limit=9)
    page = get(first, **args)
    validate("PersonalCourseLibraryPage", page)
    ordered = [row["course_id"] for row in page["items"]]
    cursor = page["next_cursor"]
    assert cursor and not any(cid in cursor for cid in expected)
    assert get(second, 422, cursor=cursor, **args) == {"code": "INVALID_INPUT"}
    with closing(client()) as new_session:
        register(new_session)
        assert get(new_session, 422, cursor=cursor, **args) == {"code": "INVALID_INPUT"}
    assert get(first, 422, scope="personal", sort="name", limit=9, cursor=cursor) == {
        "code": "INVALID_INPUT",
    }
    while page["next_cursor"]:
        page = get(first, cursor=page["next_cursor"], **args)
        ordered.extend(row["course_id"] for row in page["items"])
    assert ordered == expected
    assert get(second, scope="personal")["items"] == []
    assert get(guest, 403, scope="personal") == {"code": "LOGIN_REQUIRED"}
    assert get(first, 404, f"{PATH}/courses/{test}") == {"code": "NOT_FOUND"}
    assert get(first, 404, f"{PATH}/courses/{bad}") == {"code": "NOT_FOUND"}
    titles = get(first, scope="personal", sort="name", q="栈")["items"]
    assert [row["course_id"] for row in titles] == sorted(map(str, (complete, same_title)))
    assert get(first, scope="personal", q="%")["items"] == []
    across_pages = get(first, scope="personal", q="全量标记 22")["items"]
    assert [row["display_title"] for row in across_pages] == ["全量标记 22"]
    failed = get(first, scope="personal", state="failed", limit=1)
    changing = UUID(failed["items"][0]["course_id"])
    assert failed["items"][0]["classroom"] == {
        "state": "failed", "saved_scenes": 0, "planned_scenes": None, "playable": False,
    }
    later_cursor = failed["next_cursor"]
    assert len(get(first, scope="personal", state="running", limit=100)["items"]) == 21

    async def publish(sessions):
        async with sessions.begin() as db:
            await save_generated_classroom(
                db, owner, changing, "同 ID 发布", material(changing, "同 ID 发布", BANKER),
            )
            await query(db, "UPDATE om_course_jobs SET state='succeeded',failure_code=NULL,"
                            "published_course_id=:c WHERE course_id=:c", c=changing)

    dbwork(publish)
    assert get(first, 409, scope="personal", state="failed", limit=1, cursor=later_cursor) == {
        "code": "CURSOR_STALE",
    }
    current = get(first, path=f"{PATH}/courses/{changing}")
    validate("PersonalCourseLibraryCard", current)
    assert current["classroom"]["state"] == "ready"
    assert current["classroom"]["saved_scenes"] == len(BANKER)
    assert "open_course" in current["actions"] and "resume_generation" not in current["actions"]


def test_checkpoint_resume_and_pause(browsers, monkeypatch):  # noqa: F811
    owner, first, *_ = browsers
    course = uuid4()
    title = "死锁与银行家算法"
    lessons = [(f"安全性检查 {i}", "计算剩余需求后核对可用资源。") for i in range(1, 11)]
    raw = material(course, title, lessons)
    plan = {
        "title": title, "language_directive": raw["languageDirective"], "outlines": raw["outlines"],
    }
    path = f"{PATH}/courses/{course}"

    async def seed(sessions):
        async with sessions.begin() as db:
            job = await seed_job(db, owner, title, course=course)
            authorization = await provision_isolated_job(
                db, JobScope(owner, job.id), step_trial=StepTrialLimits(40, 500000, 400000),
            )
            job.state, job.failure_code, job.prefix_count = "failed", "GENERATION_FAILED", 8
            job.progress = {
                **job.progress, "plan": plan, "scenes": raw["scenes"][:8], "scenes_completed": 8,
                "resume_blocker": None, "request_pending": False,
            }
            await query(db, """
                UPDATE om_run_branches SET state='paused' WHERE owner_id=:owner AND job_id=:job
                  AND branch='classroom'
            """, owner=owner, job=job.id)
            return authorization.grant

    grant = dbwork(seed)
    item = get(first, path=path)
    expected = EXAMPLES["cases"]["resume"]["steps"][0]["response"]
    assert item["classroom"] == expected["classroom"]
    assert item["actions"] == expected["actions"]
    assert item["course_version"] is None and item["resume_reason"] is None
    assert item["cover"]["kind"] == "first_scene"
    key = item["cover"]["key"]
    png = fetch_cover(first, "personal", course, key).content

    with monkeypatch.context() as paused:
        paused.setenv("EDUMIND_PRODUCT_MODE", "catalog_only")
        item = get(first, path=path)
        assert item["classroom"] == expected["classroom"]
        assert item["resume_reason"] == "paused"
        assert item["cover"]["key"] == key
        assert fetch_cover(first, "personal", course, key).content == png
        assert "resume_generation" not in item["actions"]

    async def count(sessions):
        async with sessions() as db:
            return (await one(db, """
                SELECT count(*) AS n FROM om_run_settlements WHERE grant_id=:grant
            """, grant=grant))["n"]

    assert dbwork(count) == 0

    async def pending(sessions, value):
        async with sessions.begin() as db:
            await query(db, """
                UPDATE om_course_jobs SET progress=jsonb_set(progress,'{request_pending}',
                      to_jsonb(CAST(:pending AS boolean))) WHERE course_id=:course
            """, pending=value, course=course)

    dbwork(lambda sessions: pending(sessions, True))
    protected = get(first, path=path)
    assert protected["classroom"] == expected["classroom"]
    assert protected["resume_reason"] == "not_safe"
    assert "resume_generation" not in protected["actions"]
    dbwork(lambda sessions: pending(sessions, False))

    async def revoke(sessions):
        async with sessions.begin() as db:
            await query(db, "UPDATE om_run_grants SET revoked=true WHERE id=:grant", grant=grant)

    dbwork(revoke)
    item = get(first, path=path)
    assert item["classroom"] == expected["classroom"]
    assert item["resume_reason"] == "not_safe" and "resume_generation" not in item["actions"]
    assert item["cover"]["key"] == key
    assert fetch_cover(first, "personal", course, key).content == png

    async def publish(sessions):
        async with sessions.begin() as db:
            saved = admit_generated_classroom(course, raw)
            db.add(FreeCourse(id=course, user_id=owner, original_goal=title,
                              generated_classroom=saved))
            await db.flush()
            await query(db, """
                UPDATE om_course_jobs SET state='succeeded', prefix_count=10,
                  published_course_id=:course, failure_code=NULL WHERE course_id=:course
            """, course=course)
            await db.flush()
            await notify_topic_publication(db, course, title, saved)

    dbwork(publish)
    published = get(first, path=path)
    assert published["classroom"]["state"] == "ready"
    assert published["cover"]["key"] != key
    fetch_cover(first, "personal", course, key, 404)
    assert fetch_cover(first, "personal", course, published["cover"]["key"]).content == png


def test_current_quiz_lifecycle_and_position_are_independent(paper, monkeypatch):  # noqa: F811
    first, _, _, _, quiz_path, body, _ = paper
    cid = UUID(body["course_id"])
    owner = UUID(first.get("/api/auth/session").json()["user"]["id"])
    path = f"{PATH}/courses/{cid}"
    initial = get(first, path=path)
    assert initial["quiz"] == {"state": "ready", "generation": 1, "retryable": False}
    assert initial["classroom"]["state"] == "ready" and initial["position"] is None
    assert initial["course_version"] == body["course_version"]
    position, args = endpoint(cid)
    send(first, position, command(first.get(position, params=args).json(), scene="scene-2"))
    with_position = get(first, path=path)
    assert with_position["position"]["locator"]["scene"] == "scene-2"
    validate("PersonalCourseLibraryCard", with_position)
    assert datetime.fromisoformat(with_position["last_studied_at"]) >= datetime.fromisoformat(
        with_position["position"]["accepted_at"]
    )

    async def stale_position(sessions):
        async with sessions.begin() as db:
            await query(db, """
                UPDATE learning_positions SET course_version=:version
                WHERE owner_id=:owner AND course_id=:course
            """, version="e"*64, owner=owner, course=cid)

    dbwork(stale_position)
    assert get(first, path=path)["position"] is None
    submitted(paper)
    assert get(first, path=path)["quiz"]["state"] == "submitted"
    failed_course = uuid4()

    async def seed_failed(sessions):
        async with sessions.begin() as db:
            await activate_dispatch(db, drained=True)
            await save_generated_classroom(
                db, owner, failed_course, "银行家算法",
                material(failed_course, "银行家算法", BANKER),
            )
            work = await read_topic_work(db, owner, failed_course)
            await query(db, """
                INSERT INTO basic_quiz_preparations(course_id,course_version,owner_id,generation,
                                                    stage,state,retryable)
                VALUES (:course,:v,:owner,2,'topics','failed',true)
            """, course=failed_course, v=work.source.version, owner=owner)

    dbwork(seed_failed)
    failed_path = f"{PATH}/courses/{failed_course}"
    assert get(first, path=failed_path)["quiz"] == {
        "state": "failed", "generation": 2, "retryable": True,
    }
    monkeypatch.setenv("EDUMIND_PRODUCT_MODE", "catalog_only")
    failed = get(first, path=failed_path)
    assert failed["classroom"]["state"] == "ready" and "open_course" in failed["actions"]
    assert failed["quiz"] == {"state": "failed", "generation": 2, "retryable": False}
    assert get(first, path=quiz_path)["state"] == "submitted"


def test_shared_cards_are_public_fixed_nodes_and_recheck_revocation(browsers):  # noqa: F811
    _, first, _, visitor = browsers
    approved = package_fixture()
    approved.manifest["package_id"] = "library-" + uuid4().hex[:20]
    approved = validate_package(approved.payload())

    async def seed(sessions):
        async with sessions.begin() as db:
            result = await publish_catalog(db, approved, approval=approval_fixture(approved),
                                           trusted_digest=approved.digest)
            return result.id

    release = dbwork(seed)
    with closing(client()) as anonymous:
        assert get(anonymous, 401, scope="personal") == {"code": "UNAUTHORIZED"}
        result = get(anonymous, scope="shared", sort="name")
    validate("SharedCourseLibraryPage", result)
    cards = [row for row in result["items"] if row["release_id"] == str(release)]
    assert {row["node_id"] for row in cards} == set(approved.nodes)
    assert all(row["cover"] == {"kind": "default"} for row in cards)
    node = cards[0]["node_id"]
    fetch_cover(visitor, "shared", release, "unavailable", 404, node=node)
    fetch_cover(visitor, "shared", release, "unavailable", 422)
    assert all(row["actions"] == ["open_shared"] and row["course_version"] == approved.digest
               for row in cards)
    first_page = get(visitor, scope="shared", limit=1)
    assert first_page["next_cursor"]
    assert get(first, scope="shared", limit=1) == first_page
    assert get(first, 404, f"{PATH}/courses/{release}") == {"code": "NOT_FOUND"}

    async def remove(sessions):
        async with sessions.begin() as db:
            await revoke_catalog(db, release)

    dbwork(remove)
    fetch_cover(visitor, "shared", release, "unavailable", 404, node=node)
    assert get(visitor, 409, scope="shared", limit=1, cursor=first_page["next_cursor"]) == {
        "code": "CURSOR_STALE",
    }
    remaining = get(visitor, scope="shared", limit=100)
    assert not any(row["release_id"] == str(release) for row in remaining["items"])


def test_legacy_snapshot_and_candidate_plan(browsers):  # noqa: F811
    owner, first, *_ = browsers

    async def seed(sessions):
        async with sessions.begin() as db:
            repo, cid, fence, plan, scenes, _ = await open_legacy_snapshot(db, owner)
            saved = await repo.store_scene(
                cid, fence, expected_head=1, key="first", plan_id=plan,
                scene_id=scenes[0], content=CONTENT, actions=[], dependencies=[],
            )
            await repo.commit_manifest(
                cid, fence, expected_head=1, key="commit", plan_id=plan,
                bindings=[UUID(saved["scene_version_id"]), None],
            )
            result = await query(db, "EXPLAIN (ANALYZE,BUFFERS,COSTS OFF) " + PERSONAL_CANDIDATES,
                                 owner=owner, course=None)
            print("\n".join(result.scalars()))
            return cid

    course = dbwork(seed)
    item = get(first, path=f"{PATH}/courses/{course}")
    assert item["course_version"] == 2
    assert item["classroom"]["playable"] and "open_course" in item["actions"]
    assert item["position"] is None and item["last_studied_at"] is None
    assert first.get(f"/api/free-courses/{course}/versions/2").status_code == 200


def test_cover_scopes_and_fallback(browsers, monkeypatch):  # noqa: F811
    owner, first, second, guest = browsers
    complete, interactive = uuid4(), uuid4()

    async def seed(sessions):
        async with sessions.begin() as db:
            for cid, artifact in [
                (complete, material(complete, "栈", STACK)),
                (interactive, widget_artifact(interactive, "交互")),
            ]:
                saved = admit_generated_classroom(cid, artifact)
                db.add(FreeCourse(id=cid, user_id=owner, original_goal=saved["title"],
                                  generated_classroom=saved))
            return (await seed_job(db, owner, "未生成")).course_id

    waiting = dbwork(seed)
    cards = {row["course_id"]: row for row in get(first, scope="personal")["items"]}
    descriptor = cards[str(complete)]["cover"]
    assert descriptor["kind"] == "first_scene"
    validate("CourseLibraryCover", descriptor)
    key = descriptor["key"]
    assert cards[str(interactive)]["cover"] == cards[str(waiting)]["cover"] == {"kind": "default"}
    assert cards[str(interactive)]["classroom"]["playable"]
    assert "open_course" in cards[str(interactive)]["actions"]
    assert first.get(f"/api/free-courses/{interactive}").status_code == 200
    fetch_cover(first, "personal", complete, key)
    fetch_cover(second, "personal", complete, key, 404)
    fetch_cover(guest, "personal", complete, key, 404)
    fetch_cover(first, "personal", complete, "", 422)
    fetch_cover(first, "personal", complete, key, 422, node="stack")
    fetch_cover(first, "test", complete, key, 404)
    fetch_cover(first, "personal", interactive, key, 404)
    fetch_cover(first, "personal", waiting, key, 404)

    def render_failure(_source):
        raise OSError("simulated local rendering failure")

    with monkeypatch.context() as fail:
        fail.setattr(covers, "render", render_failure)
        assert fetch_cover(first, "personal", complete, key, 204).content == b""
        assert get(first, path=f"{PATH}/courses/{complete}")["cover"] == descriptor
        assert first.get(f"/api/free-courses/{complete}").status_code == 200

    cookie = first.cookies.jar
    header = "; ".join(f"{item.name}={item.value}" for item in cookie)
    assert first.post("/api/auth/logout").status_code == 204
    assert fetch_cover(first, "personal", complete, key, 404).json() == {"code": "NOT_FOUND"}
    replay = first.get(f"{PATH}/covers/personal/{complete}", params={"key": key},
                       headers={"Cookie": header})
    assert replay.status_code == 404 and replay.headers["Cache-Control"] == "no-store"


def test_legacy_cover_waits_for_admitted_first_scene(browsers):  # noqa: F811
    owner, first, *_ = browsers

    async def prepare(sessions):
        async with sessions() as db:
            _, course, fence, plan, scenes = await open_scene_course(db, owner)
            return course, fence, plan, scenes[0]

    course, fence, plan, scene = dbwork(prepare)
    path = f"{PATH}/courses/{course}"
    assert get(first, path=path)["cover"] == {"kind": "default"}

    async def publish(sessions):
        async with sessions() as db:
            validation = await make_validation(db, owner, course, fence, plan, scene, 1)
            await commit_scene(db, owner, course, fence, validation_id=validation,
                               expected_head=1, key="first")
            await db.commit()

    dbwork(publish)
    item = get(first, path=path)
    assert item["course_version"] == 2 and item["classroom"]["playable"]
    assert item["cover"]["kind"] == "first_scene"
    fetch_cover(first, "personal", course, item["cover"]["key"])


def cover_fixture(course, *, label, left, color):
    result = single_slide(course, "概述")
    canvas = result["scene"]["content"]["canvas"]
    canvas["background"] = {"type": "solid", "color": "#f5f7ff"}
    canvas["elements"] = [
        {
            "id": "text-a", "type": "text", "top": 52, "left": left, "width": 350, "height": 100,
            "content": f'<p style="color: {color}; font-size: 40px">{label}</p>',
        },
        {
            "id": "figure", "type": "shape", "top": 200, "left": left,
            "width": 220, "height": 140, "fill": color,
            "path": "M 0 0 L 1 0 L 1 1 L 0 1 Z", "viewBox": [1, 1], "fixedRatio": False,
        },
    ]
    return result


def test_same_title_first_scene_covers_show_actual_layout(browsers):  # noqa: F811
    owner, first, second, _ = browsers
    fixtures = [
        (uuid4(), "Process", 25, "#0000ff"),
        (uuid4(), "Thread", 520, "#ffaa00"),
    ]

    async def seed(sessions):
        async with sessions.begin() as db:
            for course, label, left, color in fixtures:
                await save_generated_classroom(
                    db, owner, course, "概述", cover_fixture(
                        course, label=label, left=left, color=color,
                    ),
                )

    dbwork(seed)
    images = []
    for course, _label, left, color in fixtures:
        item = get(first, path=f"{PATH}/courses/{course}")
        assert item["display_title"] == "概述"
        assert item["cover"]["kind"] == "first_scene"
        key = item["cover"]["key"]
        png = fetch_cover(first, "personal", course, key).content
        fetch_cover(second, "personal", course, key, 404)
        with Image.open(BytesIO(png)) as decoded:
            image = decoded.convert("RGB")
        pixel = bytes.fromhex(color[1:])
        assert image.getpixel((round(left * .32) + 10, 75)) == tuple(pixel)
        text_row = image.crop((round(left * .32), 16, round(left * .32) + 100, 48))
        assert tuple(pixel) in text_row.get_flattened_data()
        images.append(image)
    assert ImageChops.difference(*images).getbbox()


def test_slide_cover_ignores_unsafe_and_unsupported_elements():
    course = uuid4()
    raw = cover_fixture(course, label="Safe text", left=25, color="#0000ff")["scene"]
    canvas = raw["content"]["canvas"]
    text, shape = canvas["elements"]
    text["content"] += (
        '<script>hidden script</script><style>hidden css</style>'
        '<img src="https://invalid.example/image.png">'
        '<svg><text>hidden vector</text></svg><pre>hidden code</pre>'
    )
    shape["path"] = "M 0 0 L 1 0 L 0 1 Z"
    canvas["elements"].append({"type": "image", "src": "https://invalid.example/image.png"})
    preview = covers.slide_cover(course, ["personal"], raw)
    assert preview is not None
    assert [element.text for element in preview.elements] == ["Safe text"]
    canvas["elements"].pop(0)
    assert covers.slide_cover(course, ["personal"], raw) is None
