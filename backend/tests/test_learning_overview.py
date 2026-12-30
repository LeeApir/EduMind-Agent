"""Approved two-course reconciliation and isolated overview API checks."""

from datetime import datetime
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from catalog_fixtures import approval_fixture, package_fixture
from test_basic_quiz_answers import answer, key, paper  # noqa: F401
from test_basic_quiz_api import browsers  # noqa: F401
from test_basic_quiz_product import product_publication
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_learning_activity_positions import browser_for, command, endpoint, send
from test_learning_history import EXAMPLES

from app.api.learning_overview import router
from app.services.catalog_package import validate_package
from app.services.catalog_publication import publish_catalog, revoke_catalog
from app.services.course_step_store import query
from app.services.learning_history import Event
from app.services.learning_overview import distribution, summarize

PATH = "/api/learning-analysis/overview"


def read(client, **params):
    result = client.get(PATH, params=params)
    assert result.status_code == 200, result.text
    assert result.headers["cache-control"] == "no-store"
    return result.json()


def test_two_course_calendar_and_current_distribution():
    fixture = EXAMPLES
    zone = ZoneInfo(fixture["snapshot"]["time_zone"])
    now = datetime.fromisoformat(fixture["snapshot"]["as_of"])
    courses = {
        name: {"title": course["title"], "distribution": distribution(course["topics"])}
        for name, course in fixture["courses"].items()
    }
    events = []
    for ident, seq, at, course, version, kind, detail in fixture["normalized_events"]:
        summary = dict(detail)
        if kind == "quiz":
            counts = detail["result_counts"]
            answered = ("correct", "incorrect", "self")
            summary["completed_exercises"] = sum(counts[k] for k in answered)
        elif kind in ("practice", "review"):
            summary.update(completed_exercises=1, reviewed_mistakes=int(kind == "review"))
        events.append(Event(ident, seq, datetime.fromisoformat(at), course, version, kind, summary))

    expected = fixture["current_expected"]
    for period, start, days, studied, active, completed, reviewed, stack, banker in (
        fixture["overview_expected"]
    ):
        result = summarize(events, courses, now, zone, period)
        assert result["days"][0]["day"] == start and len(result["days"]) == days
        assert result["totals"] == {
            "study_days": studied, "active_courses": active, "completed_exercises": completed,
            "reviewed_mistakes": reviewed,
        }
        assert [day for day in result["days"] if day["total"]] == [
            day for day in fixture["chart_nonzero_expected"] if day["day"] >= start
        ]
        assert sum(day["total"] for day in result["days"]) == completed
        assert result["current"]["level_order"] == expected["level_order"]
        assert result["current"]["distribution"] == expected["distribution"]["all"]
        for row in result["courses"]:
            name = row["course_id"]
            assert row["completed_exercises"] == {"stack": stack, "banker": banker}[name]
            assert row["distribution"] == expected["distribution"][name]
            assert row["latest_activity"]["activity_id"] == expected["recent"][name]
    later = datetime.fromisoformat(fixture["zero_recent_case"]["as_of"])
    empty = summarize(events, courses, later, zone, "7")
    assert not any(empty["totals"].values()) and len(empty["days"]) == 7
    assert empty["current"] == result["current"]
    assert [r["latest_activity"] for r in empty["courses"]] == [
        r["latest_activity"] for r in result["courses"]
    ]


def test_private_replay_no_activity_and_coverage(paper):  # noqa: F811
    actor, other, _, _, path, body, questions = paper
    course = UUID(body["course_id"])
    with browser_for(actor) as page, browser_for(other) as outsider:
        page.app.include_router(router)
        outsider.app.include_router(router)
        initial = read(page)
        assert initial["range"] == "7" and initial["time_zone"] == "UTC"
        assert len(initial["days"]) == 7 and not any(initial["totals"].values())
        assert initial["courses"][0]["latest_activity"] is None
        assert initial["courses"][0]["action"] == "analysis"
        assert initial["current"]["distribution"] == [0, 0, 0, 0, 2]
        assert read(page, range="all")["days"] == []
        assert read(outsider)["courses"] == []
        position, params = endpoint(course)
        send(page, position, command(page.get(position, params=params).json(), scene="scene-2"))
        answers = [answer(questions[0], [questions[0]["options"][0]["id"]]),
                   answer(questions[2], "自评答案")]
        draft = {**body, "revision": 0, "focus": None, "answers": answers}
        assert actor.put(path + "/draft", json=draft, headers=key()).status_code == 200
        payload = {**body, "revision": 1, "confirm_blanks": True}
        headers = key()
        first = actor.post(path + "/submissions", json=payload, headers=headers)
        assert first.status_code == 200
        replay = actor.post(path + "/submissions", json=payload, headers=headers)
        assert replay.json() == first.json()
        for period in ("7", "30", "90", "all"):
            data = read(page, range=period, time_zone="Asia/Shanghai")
            assert data["coverage"] == "complete_for_enabled_sources"
            assert data["totals"] == {"study_days": 1, "active_courses": 1,
                                      "completed_exercises": 2, "reviewed_mistakes": 0}
            row = data["courses"][0]
            assert row["latest_activity"]["type"] == "quiz"
            assert row["latest_position"]["locator"]["scene"] == "scene-2"
            assert row["completed_exercises"] == 2
            assert data["current"]["distribution"] == [0, 0, 0, 1, 1]
            assert data["days"][-1]["by_course"] == {str(course): 2}

        async def missing(sessions):
            async with sessions.begin() as db:
                await query(db, """
                    DELETE FROM learning_activity_index
                    WHERE course_id=:course AND source='basic_quiz'
                """, course=course)

        dbwork(missing)
        partial = read(page)
        assert partial["coverage"] == "partial" and partial["totals"]["completed_exercises"] == 0
        assert partial["current"] == data["current"]


def test_shared_reading_and_access_boundaries(browsers):  # noqa: F811
    owner, actor, other, guest = browsers
    private, version, _ = dbwork(lambda sessions: product_publication(
        sessions, owner, automatic=False,
    ))

    async def seed(sessions):
        async with sessions.begin() as db:
            job = uuid4()
            await query(db, """
                INSERT INTO om_course_jobs
                    (id,user_id,course_id,idempotency_key,goal,state,failure_code)
                VALUES (:job,:owner,:course,:key,'栈','failed','BUDGET')
            """, job=job, owner=owner, course=uuid4(), key=str(job))
            package = package_fixture()
            package.manifest["package_id"] = "read-" + uuid4().hex
            package = validate_package(package.payload())
            release = await publish_catalog(db, package, approval=approval_fixture(package),
                                            trusted_digest=package.digest)
            return release.id

    shared = dbwork(seed)
    with browser_for(actor) as page, browser_for(other) as outsider:
        page.app.include_router(router)
        outsider.app.include_router(router)
        assert [r["course_id"] for r in read(page)["courses"]] == [str(private)]
        assert read(page)["current"]["distribution"] is None

        async def designated(db, course):
            return version if course == private else None

        page.app.state.quiz_test_course_version = designated
        assert read(page)["courses"] == []
        path, params = endpoint(shared, "handout")
        payload = {**command(page.get(path, params=params).json()), "action": "chapter_selected",
                   "locator": {"kind": "handout", "anchor": "stack"}}
        send(page, path, payload)
        data = read(page)
        assert data["totals"] == {"study_days": 1, "active_courses": 1,
                                  "completed_exercises": 0, "reviewed_mistakes": 0}
        assert data["courses"][0]["action"] == "resume"
        assert data["courses"][0]["distribution"] is None
        assert data["courses"][0]["latest_activity"]["locator"] == payload["locator"]
        assert data["current"]["distribution"] is None
        assert read(outsider)["courses"] == []

        async def revoke(sessions):
            async with sessions.begin() as db:
                await revoke_catalog(db, shared)

        dbwork(revoke)
        assert read(page)["courses"] == []
        for invalid in ("range=8", "range=7&range=30", "time_zone=bad/zone", "type=quiz"):
            assert page.get(PATH + "?" + invalid).status_code == 422
    for account, status in [(None, 401), (guest, 403)]:
        with browser_for(account) as page:
            page.app.include_router(router)
            assert page.get(PATH).status_code == status
