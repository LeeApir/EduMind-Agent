"""Exercise the unmounted mistake book router on isolated PostgreSQL."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry
from referencing.jsonschema import DRAFT202012
from test_accounts import guest
from test_basic_quiz_answers import answer, key, paper  # noqa: F401
from test_basic_quiz_api import browsers, check  # noqa: F401
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_mistake_entries import second_stack, submit_request
from test_quiz_followup_common import req

from app.api.mistakes import router
from app.services.basic_quiz_drafts import Answer
from app.services.course_step_store import document_bytes, one, query
from app.services.mistake_entries import record_variant_mistake
from app.services.quiz_followup_common import append_attempt, resolve_source

DOCS = Path(__file__).resolve().parents[2] / "docs/api"
BASE = "https://example.test/docs/api/"
SCHEMAS = json.loads((DOCS / "quiz-followup.openapi.json").read_text())["components"]
REGISTRY = Registry().with_resource(
    BASE + "basic-quiz.openapi.json",
    DRAFT202012.create_resource(json.loads((DOCS / "basic-quiz.openapi.json").read_text())),
)


def validate(response, schema):
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"
    value = response.json()
    Draft202012Validator(
        {
            "$id": BASE + "quiz-followup.openapi.json",
            "components": SCHEMAS,
            "$ref": "#/components/schemas/" + schema,
        },
        registry=REGISTRY,
        format_checker=FormatChecker(),
    ).validate(value)
    return value


def expect_error(response, status, code):
    assert response.status_code == status, response.text
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"code": code}


@pytest.fixture
def http():
    app = FastAPI()
    app.include_router(router)

    def make(actor=None):
        client = TestClient(app, base_url="https://testserver")
        if actor is not None:
            client.cookies.update(actor.cookies)
            client.headers.update(
                {"Origin": "https://testserver", "X-CSRF-Token": actor.headers["X-CSRF-Token"]}
            )
        return client

    return app, make


@contextmanager
def revoked_course(course, *, run=dbwork):
    async def change(sessions, *, revoke):
        async with sessions.begin() as db:
            if revoke:
                await query(
                    db,
                    """
                    INSERT INTO catalog_releases
                      (id,package_id,version,manifest_digest,graph_version,payload,approval,
                       status,revoked_at)
                    VALUES (:id,:package,'v1',:digest,'test','{}','{}','revoked',clock_timestamp())
                    """,
                    id=course,
                    package=str(course),
                    digest=course.hex,
                )
            else:
                await query(db, "DELETE FROM catalog_releases WHERE id=:id", id=course)

    run(lambda sessions: change(sessions, revoke=True))
    try:
        yield
    finally:
        run(lambda sessions: change(sessions, revoke=False))


def mistake_path(review, question, origin="original"):
    return f"/api/mistakes/{review['submission_id']}/{question['question_id']}/{origin}"


def bookmark_path(path, review, question):
    return f"{path}/submissions/{review['submission_id']}/items/{question['question_id']}/bookmark"


def test_book_filters_by_version_and_topic_and_orders_only_visible_matches(paper, http):  # noqa: F811
    app, make = http
    browser, other, _, _, _, body, _ = paper
    review = check(submit_request(paper)(), 200)
    wrong = review["items"][0]
    old_id = UUID(review["submission_id"])
    owner = UUID(browser.get("/api/auth/me").json()["id"])
    second = second_stack(browser, owner)
    second_review = check(submit_request(second)(), 200)
    new_id = UUID(second_review["submission_id"])

    async def setup(sessions):
        async with sessions.begin() as db:
            await query(
                db,
                """
                UPDATE mistake_entries
                SET last_activity_at=statement_timestamp(),revision=2,
                    consolidated=(submission_id=:new)
                WHERE submission_id IN (:old,:new)
                """,
                old=old_id,
                new=new_id,
            )
            first_title = await one(
                db,
                "SELECT om_classroom->>'title' AS title FROM free_courses WHERE id=:id",
                id=UUID(body["course_id"]),
            )
            return first_title["title"]

    title = dbwork(setup)
    with make(browser) as owned, make(other) as outsider:
        groups = validate(owned.get("/api/mistakes"), "Book")["groups"]
        assert [group["course_id"] for group in groups] == sorted(
            [body["course_id"], second_review["course_id"]]
        )
        assert [group["title"] for group in groups] == [title, title]
        assert [len(group["entries"]) for group in groups] == [1, 1]
        assert {group["entries"][0]["incorrect_count"] for group in groups} == {1}
        assert {group["entries"][0]["submission_id"] for group in groups} == {
            str(old_id),
            str(new_id),
        }
        assert validate(outsider.get("/api/mistakes"), "Book") == {"groups": []}
        expect_error(outsider.get(mistake_path(review, wrong["question"])), 404, "NOT_FOUND")

        params = {
            "course_id": body["course_id"],
            "course_version": body["course_version"],
            "topic_id": wrong["topics"][0]["id"],
            "kind": wrong["question"]["kind"],
            "difficulty": wrong["dimensions"]["difficulty"],
            "consolidated": "false",
        }
        result = validate(owned.get("/api/mistakes", params=params), "Book")["groups"]
        assert [group["course_id"] for group in result] == [body["course_id"]]
        assert result[0]["entries"][0]["question_id"] == wrong["question"]["question_id"]
        for patch in (
            {"course_version": "other"},
            {"topic_id": "unknown"},
            {"kind": "essay"},
            {"difficulty": "深入推理" if params["difficulty"] != "深入推理" else "基础理解"},
            {"consolidated": "true"},
        ):
            assert validate(owned.get("/api/mistakes", params={**params, **patch}), "Book") == {
                "groups": []
            }
        done = validate(owned.get("/api/mistakes?consolidated=true"), "Book")["groups"]
        assert [group["course_id"] for group in done] == [second_review["course_id"]]
        for invalid in (
            {"topic_id": params["topic_id"]},
            {"topic_id": params["topic_id"], "course_id": params["course_id"]},
            {"topic_id": params["topic_id"], "course_version": params["course_version"]},
            {"consolidated": "yes"},
        ):
            expect_error(owned.get("/api/mistakes", params=invalid), 422, "INVALID_INPUT")

        async def designated(db, course):
            return body["course_version"] if str(course) == body["course_id"] else None

        app.state.quiz_test_course_version = designated
        visible = validate(owned.get("/api/mistakes"), "Book")["groups"]
        assert [group["course_id"] for group in visible] == [second_review["course_id"]]
        expect_error(owned.get(mistake_path(review, wrong["question"])), 404, "NOT_FOUND")


def test_history_projects_original_and_variant_with_stable_times(paper, http):  # noqa: F811
    _, make = http
    browser = paper[0]
    review = check(submit_request(paper)(), 200)
    wrong = review["items"][0]
    original = wrong["question"]
    session = UUID(review["submission_id"])
    variant = {
        **original,
        "question_id": "variant-fixture",
        "prompt": "依次入栈 X、Y，首先出栈哪个？",
    }

    async def seed(sessions):
        async with sessions.begin() as db:
            source = await resolve_source(
                db,
                req(browser, "/"),
                submission_id=session,
                question_id=original["question_id"],
            )
            options = variant["options"]
            scoring = {k: wrong[k] for k in ("reference", "explanation", "topics", "dimensions")}
            scoring["dimensions"] = {**scoring["dimensions"], "difficulty": "深入推理"}
            scoring["private_review"] = "must stay private"
            await query(
                db,
                """
                INSERT INTO followup_jobs
                    (id,owner_id,submission_id,question_id,version,kind,generation,state,step,
                     published_generation,published_question_id,published_question_version,
                     public_content,scoring_key)
                VALUES (:id,:owner,:submission,:question,:version,'variant',1,'ready','review',
                        1,:actual,:actual_version,CAST(:public AS jsonb),CAST(:scoring AS jsonb))
                """,
                **source.key(),
                id=uuid4(),
                actual=variant["question_id"],
                actual_version=variant["version"],
                public=document_bytes(variant).decode(),
                scoring=document_bytes(scoring).decode(),
            )
            given = await append_attempt(
                db,
                source=source,
                origin="variant",
                kind="variant",
                answer=Answer.model_validate(answer(variant, [options[0]["id"]])),
            )
            assert await record_variant_mistake(db, source=source, attempt=given)
            second = await append_attempt(
                db,
                source=source,
                origin="variant",
                kind="redo",
                answer=Answer.model_validate(answer(variant, [options[1]["id"]])),
            )
            repeated = await append_attempt(
                db,
                source=source,
                origin="original",
                kind="redo",
                answer=Answer.model_validate(answer(original, [options[1]["id"]])),
            )
            return source.submitted_at, given.at, second.at, repeated.at

    submitted, given, second, repeated = dbwork(seed)
    with make(browser) as owned:
        start = validate(owned.get(mistake_path(review, original)), "History")
        variants = validate(owned.get(mistake_path(review, original, "variant")), "History")
        assert [a["source"] for a in start["attempts"]] == ["after_class", "redo"]
        assert start["attempts"][0]["feedback"] == wrong
        assert [a["at"] for a in start["attempts"]] == [submitted.isoformat(), repeated.isoformat()]
        assert [a["source"] for a in variants["attempts"]] == ["variant", "redo"]
        assert [a["at"] for a in variants["attempts"]] == [given.isoformat(), second.isoformat()]
        assert [a["feedback"]["result"] for a in variants["attempts"]] == ["incorrect", "correct"]
        assert [a["feedback"]["question"]["question_id"] for a in variants["attempts"]] == [
            "variant-fixture"
        ] * 2
        assert variants["entry"]["question_id"] == original["question_id"]
        assert variants["entry"]["prompt"] == variant["prompt"]
        assert variants["entry"]["difficulty"] == "深入推理"
        assert validate(owned.get(mistake_path(review, original, "variant")), "History") == variants
        (group,) = validate(owned.get("/api/mistakes"), "Book")["groups"]
        assert [entry["origin"] for entry in group["entries"]] == ["variant", "original"]
        expect_error(owned.get(mistake_path(review, original, "invalid")), 422, "INVALID_INPUT")


def test_bookmark_replay_and_revocation(paper, http, monkeypatch):  # noqa: F811
    _, make = http
    browser, other, _, _, path, body, questions = paper
    review = check(submit_request(paper)(), 200)
    essay = questions[-1]
    endpoint = bookmark_path(path, review, essay)
    payload = {**body, "version": essay["version"]}
    idem = key()

    with make(browser) as owned, make(other) as outsider, make() as anonymous:
        expect_error(anonymous.get("/api/mistakes"), 401, "UNAUTHORIZED")
        expect_error(anonymous.get(mistake_path(review, essay)), 401, "UNAUTHORIZED")
        with TestClient(
            browser.app, base_url="https://testserver", headers={"Origin": "https://testserver"}
        ) as newcomer:
            guest(newcomer)
            with make(newcomer) as visitor:
                expect_error(
                    visitor.get("/api/mistakes?topic_id=without-course"), 403, "LOGIN_REQUIRED"
                )
                expect_error(visitor.get(mistake_path(review, essay)), 403, "LOGIN_REQUIRED")
                expect_error(
                    visitor.post(endpoint, json=payload, headers=idem), 403, "LOGIN_REQUIRED"
                )
        expect_error(outsider.post(endpoint, json=payload, headers=idem), 404, "NOT_FOUND")
        expect_error(owned.get(mistake_path(review, essay)), 404, "NOT_FOUND")
        for question in questions[:2]:
            expect_error(
                owned.post(
                    bookmark_path(path, review, question),
                    json={**body, "version": question["version"]},
                    headers=key(),
                ),
                409,
                "NOT_ELIGIBLE",
            )
        expect_error(
            owned.post(endpoint, json=payload, headers={**idem, "X-CSRF-Token": "wrong"}),
            403,
            "CSRF_FAILED",
        )

        def save(headers):
            return validate(owned.post(endpoint, json=payload, headers=headers), "Entry")

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, duplicate = pool.map(save, [idem, idem])
        assert duplicate == first == save(key())
        assert first["question_id"] == essay["question_id"] and first["kind"] == "essay"
        assert first["incorrect_count"] == 0 and first["revision"] == 1
        history = validate(owned.get(mistake_path(review, essay)), "History")
        assert history["entry"] == first
        assert [a["source"] for a in history["attempts"]] == ["after_class"]
        assert history["attempts"][0]["feedback"] == review["items"][-1]

        async def changed_entry(sessions):
            async with sessions.begin() as db:
                count = await one(
                    db,
                    """
                    UPDATE mistake_entries SET consolidated=true,revision=revision+1
                    WHERE submission_id=:id AND collection='bookmark'
                    RETURNING revision,last_activity_at
                    """,
                    id=UUID(review["submission_id"]),
                )
                assert count["revision"] == 2
                return count["last_activity_at"]

        marked_at = dbwork(changed_entry)
        assert save(idem) == first
        assert save(key()) == {**first, "revision": 2, "consolidated": True}
        new_history = {**history, "entry": {**first, "revision": 2, "consolidated": True}}

        with monkeypatch.context() as version:
            version.setattr("app.services.quiz_followup_common.course_version", lambda *args: "new")
            assert validate(owned.get(mistake_path(review, essay)), "History") == new_history
            versioned = validate(
                owned.get("/api/mistakes", params={"course_version": body["course_version"]}),
                "Book",
            )
            assert [g["course_id"] for g in versioned["groups"]] == [body["course_id"]]
            expect_error(owned.post(endpoint, json=payload, headers=idem), 409, "STALE_VERSION")

        async def confirm_bookmark(sessions):
            async with sessions.begin() as db:
                rows = (
                    (
                        await query(
                            db,
                            """
                        SELECT revision,last_activity_at FROM mistake_entries
                        WHERE submission_id=:id AND collection='bookmark'
                        """,
                            id=UUID(review["submission_id"]),
                        )
                    )
                    .mappings()
                    .all()
                )
                assert [dict(row) for row in rows] == [
                    {"revision": 2, "last_activity_at": marked_at}
                ]

        dbwork(confirm_bookmark)
        with revoked_course(UUID(body["course_id"])):
            assert validate(owned.get("/api/mistakes"), "Book") == {"groups": []}
            expect_error(owned.get(mistake_path(review, essay)), 404, "NOT_FOUND")
            expect_error(owned.post(endpoint, json=payload, headers=idem), 404, "NOT_FOUND")
