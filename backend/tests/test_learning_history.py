"""ADR0080 history snapshots and isolated account/API behavior."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from test_accounts import guest
from test_basic_quiz_answers import answer, key, paper  # noqa: F401
from test_basic_quiz_api import browsers  # noqa: F401
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_learning_activity_positions import browser_for, command, endpoint, send
from test_mistake_book import http, mistake_path, revoked_course  # noqa: F401
from test_quiz_followup_common import submitted
from test_quiz_followup_variant import APPROVED, STACK, binding, review_for, surface, url_for
from test_quiz_followup_variant import http as variant_http  # noqa: F401

from app.api.learning_history import _decode, _page, router
from app.api.learning_overview import router as overview_router
from app.services.course_step_store import one, query
from app.services.free_course_snapshots import SnapshotError
from app.services.learning_history import Event, merge, range_start, read_events

PATH = "/api/learning-analysis/history"
FIXTURE = Path(__file__).parents[2] / "docs/api/learning-activity.examples.json"
EXAMPLES = json.loads(FIXTURE.read_text())


def items(response):
    return [item for day in response["days"] for item in day["items"]]


def ids(response):
    return [item["activity_id"] for item in items(response)]


def test_approved_sequence_pages_filters_and_late_arrival():
    expected = EXAMPLES["timeline_expected"]
    snapshot = EXAMPLES["snapshot"]
    zone = ZoneInfo(snapshot["time_zone"])
    now = datetime.fromisoformat(snapshot["as_of"])
    events = [Event(ident, seq, datetime.fromisoformat(at), course, version, kind, detail)
              for ident, seq, at, course, version, kind, detail in EXAMPLES["normalized_events"]]
    for event in events:
        if event.kind == "quiz":
            event.detail["results"] = event.detail["result_counts"]
    rows = merge(events, zone)
    args = {"range": "7", "limit": "4"}
    boundary = {"as_of": now.isoformat(), "watermark": snapshot["watermark"]}
    initial = _page(rows, args, zone, boundary, b"test")
    page = initial
    for expected_ids in expected["limit_4_pages"]:
        assert ids(page) == expected_ids
        if page["next_cursor"]:
            cursor = _decode(b"test", page["next_cursor"], now)
            page = _page(rows, args, zone, cursor, b"test")
    assert page["next_cursor"] is None
    filtered = _page(rows, {**args, "limit": "50", "course_id": "banker", "type": "classroom"},
                     zone, boundary, b"test")
    assert ids(filtered) == expected["banker_classroom_ids"]
    merged = next(item for item in items(filtered) if item["activity_id"] == "e18")
    assert merged["atomic_count"] == 3 and merged["locator"]["scene"] == "scene-8"
    assert merged["start_at"] == "2026-12-27T12:00:00+00:00"
    assert items(filtered)[0]["local_day"] != items(filtered)[1]["local_day"]
    quiz = _page(rows, {**args, "type": "quiz", "course_id": "banker"}, zone, boundary, b"test")
    assert ids(quiz) == ["e12"]
    assert items(quiz)[0]["results"] == {"correct": 1, "incorrect": 1, "self": 1, "blank": 1}
    late = expected["after_first_page"]["late_event"]
    events.append(Event("e26", 26, datetime.fromisoformat(late["occurred_at"]),
                        "stack", 1, "practice", {}))
    events.sort(key=lambda event: (event.at, event.seq))
    new_rows = merge(events, zone)
    refreshed = _page(new_rows, args, zone, boundary, b"test")
    new_cursor = _decode(b"test", refreshed["next_cursor"], now)
    assert ids(_page(new_rows, args, zone, new_cursor, b"test")) == (
        expected["after_first_page"]["new_snapshot_next_ids"]
    )
    with pytest.raises(SnapshotError, match="CURSOR_STALE"):
        _decode(b"test", initial["next_cursor"], now + timedelta(minutes=10))


def test_local_dates_and_adjacent_threshold():
    dst = EXAMPLES["timeline_expected"]["dst_case"]
    zone = ZoneInfo(dst["time_zone"])
    start = range_start(datetime.fromisoformat(dst["as_of"]), zone, dst["range"])
    assert start == datetime.fromisoformat(dst["start_utc"])
    assert start is not None
    events = [
        Event(str(i), i, start + timedelta(seconds=seconds), "stack", version, "classroom", {})
        for i, (seconds, version) in enumerate([(0, 1), (1800, 1), (3601, 1), (3602, 2)])
    ]
    assert [r["atomic_count"] for r in merge(events, zone)] == [2, 1, 1]


def test_positions_quiz_cursor_replay_and_permissions(paper):  # noqa: F811
    actor, other, _, _, _, body, _ = paper
    course = UUID(body["course_id"])
    path, params = endpoint(course)
    with browser_for(actor) as page, browser_for(other) as outsider, browser_for() as anonymous:
        page.app.include_router(router)
        outsider.app.include_router(router)
        anonymous.app.include_router(router)
        assert anonymous.get(PATH).status_code == 401
        for params_bad in ({"limit": "51"}, {"type": "invalid"}, {"time_zone": "../UTC"},
                           {"range": "1"}, {"course_id": "invalid"}, {"time_zone": "bad/zone"}):
            assert page.get(PATH, params=params_bad).status_code == 422
        for scene in ("scene-1", "scene-2"):
            opened = page.get(path, params=params).json()
            send(page, path, command(opened, scene=scene))
        _, _, submission, question, _ = submitted(paper)
        first = page.get(PATH, params={"limit": 1})
        assert first.status_code == 200 and first.headers["cache-control"] == "no-store"
        quiz = items(first.json())[0]
        assert quiz["completed_exercises"] == 1 and quiz["results"]["incorrect"] == 1
        assert quiz["locator"] == {"kind": "quiz_review", "submission_id": str(submission),
                                   "question_id": question["question_id"]}
        cursor = first.json()["next_cursor"]
        assert cursor
        query_args = {"limit": 1, "cursor": cursor}
        assert outsider.get(PATH).json()["days"] == []
        for client, args in [(outsider, query_args), (page, {**query_args, "type": "quiz"}),
                             (page, {**query_args, "cursor": "x" + cursor})]:
            stale = client.get(PATH, params=args)
            assert stale.status_code == 409 and stale.json() == {"code": "CURSOR_STALE"}
        assert other.post("/api/auth/logout").status_code == 204
        guest(other)
        with browser_for(other) as visitor:
            visitor.app.include_router(router)
            assert visitor.get(PATH).json() == {"code": "LOGIN_REQUIRED"}
        send(page, path, command(page.get(path, params=params).json()))
        second = page.get(PATH, params=query_args).json()
        assert second["as_of"] == first.json()["as_of"] and second["next_cursor"] is None
        positions = items(second)[0]
        assert positions["atomic_count"] == 2 and positions["locator"]["scene_index"] == 2
        assert positions["locator"]["scene_count"] == 2
        assert len(items(page.get(PATH).json())) == 3

        owner = UUID(actor.get("/api/auth/session").json()["user"]["id"])

        async def invalidate(sessions):
            async with sessions.begin() as db:
                await query(db, """
                    UPDATE basic_quiz_submissions SET review_digest=:digest WHERE id=:id
                """, id=submission, digest="0" * 64)
                await query(db, """
                    UPDATE learning_activity_index SET course_version='old'
                    WHERE course_id=:course AND source='position'
                """, course=course)

                boundary = await one(db, """
                    SELECT last_seq FROM learning_activity_watermarks WHERE owner_id=:owner
                """, owner=owner)
                events = await read_events(db, owner, datetime.now(UTC), boundary["last_seq"], None)
                remaining = merge(events, ZoneInfo("UTC"))
                assert len(remaining) == 1 and remaining[0]["atomic_count"] == 3
                assert remaining[0]["locator"] is None
                assert remaining[0]["location_status"] == "unavailable"
                await db.rollback()

        dbwork(invalidate)
        with revoked_course(course):
            assert page.get(PATH, params=query_args).status_code == 409
            assert page.get(PATH).json()["days"] == []


def test_independent_variant_and_redo_locations(paper, http, variant_http):  # noqa: F811
    actor, _, _, _, _, body, questions = paper
    _, make = http
    url, review = review_for(paper)
    question = questions[0]
    variant_url = url_for(url, question["question_id"])
    with variant_http(actor) as generate, make(actor) as owned, browser_for(actor) as timeline:
        timeline.app.include_router(router)
        timeline.app.include_router(overview_router)
        variant = surface(generate, variant_url, body, question, STACK, APPROVED)
        result = generate.post(variant_url + "/answer", json={
            **binding(body, question, 1), "answer": answer(variant, [variant["options"][1]["id"]]),
        }, headers=key())
        assert result.status_code == 200
        path = mistake_path(review, question, "variant")
        redo = owned.post(path + "/redo", json={
            **body, "version": question["version"], "revision": 1,
            "answer": answer(variant, [variant["options"][0]["id"]]),
        }, headers=key())
        assert redo.status_code == 200
        rows = items(timeline.get(PATH, params={"type": "review"}).json())
        assert [r["locator"]["source"] for r in rows] == ["redo", "variant"]
        assert all(r["locator"]["origin"] == "variant" for r in rows)
        assert all(r["locator"]["attempt_id"] == r["activity_id"] for r in rows)
        assert rows[0]["activity_id"] != rows[1]["activity_id"]
        assert all(r["reviewed_mistakes"] == r["completed_exercises"] == 1 for r in rows)
        overview = timeline.get("/api/learning-analysis/overview").json()
        assert overview["coverage"] == "complete_for_enabled_sources"
        assert overview["totals"]["completed_exercises"] == 3
        assert overview["totals"]["reviewed_mistakes"] == 2
