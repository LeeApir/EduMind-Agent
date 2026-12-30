"""T045 behavior through the actual mistake and variant routers on isolated PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

from test_basic_quiz_answers import answer, key, paper  # noqa: F401
from test_basic_quiz_api import browsers, check  # noqa: F401
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_mistake_book import (  # noqa: F401
    bookmark_path,
    expect_error,
    http,
    mistake_path,
    revoked_course,
    validate,
)
from test_mistake_entries import submit_request
from test_quiz_followup_variant import APPROVED, STACK, binding, review_for, surface, url_for
from test_quiz_followup_variant import http as variant_http  # noqa: F401

from app.services import mistake_book
from app.services.course_step_store import one
from app.services.free_course_snapshots import SnapshotError


def stored(submission, origin="original"):
    async def read(sessions):
        async with sessions() as db:
            row = await one(
                db,
                """
                SELECT m.revision,m.consolidated,m.incorrect_count,m.last_activity_at,
                    (SELECT jsonb_agg(
                        jsonb_build_array(a.ordinal,a.source,a.result,a.first_independent)
                        ORDER BY a.ordinal)
                     FROM followup_attempts a WHERE a.submission_id=m.submission_id
                        AND a.question_id=m.question_id AND a.origin=m.origin) AS attempts,
                    (SELECT count(*) FROM basic_quiz_evidence e
                     WHERE e.submission_id=m.submission_id AND e.first_independent) AS evidence
                FROM mistake_entries m WHERE m.submission_id=:submission AND m.origin=:origin
                """,
                submission=UUID(submission),
                origin=origin,
            )
            return dict(row)

    return dbwork(read)


def test_original_redo_is_blank_and_wrong_repeat_resets_consolidation(paper, http):  # noqa: F811
    _, make = http
    browser, other, _, _, _, body, questions = paper
    review = check(submit_request(paper)(), 200)
    question = questions[0]
    path = mistake_path(review, question)
    submit_id = review["submission_id"]
    source = {**body, "version": question["version"]}
    unchanged_key = key()
    mark_key = key()

    with make(browser) as owned, make(browser) as second, make(other) as outsider:
        blank = validate(owned.get(path + "/redo"), "RedoQuestion")
        assert blank == {"revision": 1, "question": question}
        before = stored(submit_id)
        unchanged = validate(
            owned.post(
                path + "/mark",
                json={**source, "revision": 1, "consolidated": False},
                headers=unchanged_key,
            ),
            "Entry",
        )
        assert unchanged["revision"] == 1 and not unchanged["consolidated"]
        assert stored(submit_id) == before

        marked = validate(
            owned.post(
                path + "/mark",
                json={**source, "revision": 1, "consolidated": True},
                headers=mark_key,
            ),
            "Entry",
        )
        assert marked["revision"] == 2 and marked["consolidated"]
        done = validate(owned.get("/api/mistakes?consolidated=true"), "Book")["groups"]
        assert done[0]["entries"] == [marked]
        expect_error(
            owned.post(
                path + "/mark", json={**source, "revision": 1, "consolidated": True}, headers=key()
            ),
            409,
            "REVISION_CONFLICT",
        )
        expect_error(
            owned.post(
                path + "/mark",
                json={**source, "revision": 1, "consolidated": True},
                headers=unchanged_key,
            ),
            409,
            "KEY_REUSED",
        )

        for val in ([], ["invalid-option"]):
            expect_error(
                owned.post(
                    path + "/redo",
                    json={**source, "revision": 2, "answer": answer(question, val)},
                    headers=key(),
                ),
                422,
                "INVALID_INPUT",
            )
        assert validate(owned.get(path + "/redo"), "RedoQuestion") == {
            "revision": 2,
            "question": question,
        }
        wrong = {
            **source,
            "revision": 2,
            "answer": answer(question, [question["options"][0]["id"]]),
        }
        command_keys = [key(), key()]
        with ThreadPoolExecutor(max_workers=2) as pool:
            writes = [
                pool.submit(actor.post, path + "/redo", json=wrong, headers=headers)
                for actor, headers in zip((owned, second), command_keys, strict=True)
            ]
            results = [future.result() for future in writes]
        assert sorted(response.status_code for response in results) == [200, 409]
        winning = next(i for i, response in enumerate(results) if response.status_code == 200)
        expect_error(results[1 - winning], 409, "REVISION_CONFLICT")
        history = validate(results[winning], "History")
        assert history["entry"] == {
            **marked,
            "revision": 3,
            "incorrect_count": 2,
            "consolidated": False,
        }
        assert [a["feedback"]["result"] for a in history["attempts"]] == ["incorrect", "incorrect"]
        assert validate(owned.get("/api/mistakes?consolidated=true"), "Book") == {"groups": []}
        pending = validate(owned.get("/api/mistakes?consolidated=false"), "Book")["groups"]
        assert pending[0]["entries"] == [history["entry"]]

        correct = {
            **source,
            "revision": 3,
            "answer": answer(question, [question["options"][1]["id"]]),
        }
        new = validate(owned.post(path + "/redo", json=correct, headers=key()), "History")
        assert new["entry"] == {**history["entry"], "revision": 4}
        assert new["attempts"][:-1] == history["attempts"]
        assert new["attempts"][-1]["feedback"]["result"] == "correct"
        assert (
            validate(
                owned.post(path + "/redo", json=wrong, headers=command_keys[winning]), "History"
            )
            == history
        )
        assert (
            validate(
                owned.post(
                    path + "/mark",
                    json={**source, "revision": 1, "consolidated": False},
                    headers=unchanged_key,
                ),
                "Entry",
            )
            == unchanged
        )
        expect_error(
            outsider.post(path + "/redo", json=wrong, headers=command_keys[winning]),
            404,
            "NOT_FOUND",
        )

        after = stored(submit_id)
        assert after["attempts"] == [[1, "redo", "incorrect", False], [2, "redo", "correct", False]]
        assert after["evidence"] == before["evidence"] == 2
        assert after["last_activity_at"] >= before["last_activity_at"]

        with revoked_course(UUID(body["course_id"])):
            expect_error(owned.get(path + "/redo"), 404, "NOT_FOUND")
            expect_error(
                owned.post(path + "/redo", json=wrong, headers=command_keys[winning]),
                404,
                "NOT_FOUND",
            )
            expect_error(
                owned.post(
                    path + "/mark",
                    json={**source, "revision": 1, "consolidated": True},
                    headers=mark_key,
                ),
                404,
                "NOT_FOUND",
            )


def test_variant_redo_uses_the_actual_published_question(paper, http, variant_http):  # noqa: F811
    _, make = http
    browser, _, _, _, _, body, questions = paper
    url, review = review_for(paper)
    question = questions[0]
    source = {**body, "version": question["version"]}
    variant_url = url_for(url, question["question_id"])
    with variant_http(browser) as generate, make(browser) as owned:
        variant = surface(generate, variant_url, body, question, STACK, APPROVED)
        written = generate.post(
            variant_url + "/answer",
            json={
                **binding(body, question, 1),
                "answer": answer(variant, [variant["options"][1]["id"]]),
            },
            headers=key(),
        )
        assert written.status_code == 200 and written.json()["feedback"]["result"] == "incorrect"
        path = mistake_path(review, question, "variant")
        blank = validate(owned.get(path + "/redo"), "RedoQuestion")
        assert blank == {"revision": 1, "question": variant}
        expect_error(
            owned.post(
                path + "/redo",
                json={
                    **source,
                    "revision": 1,
                    "answer": answer(question, [variant["options"][0]["id"]]),
                },
                headers=key(),
            ),
            422,
            "INVALID_INPUT",
        )
        response = validate(
            owned.post(
                path + "/redo",
                json={
                    **source,
                    "revision": 1,
                    "answer": answer(variant, [variant["options"][0]["id"]]),
                },
                headers=key(),
            ),
            "History",
        )
        assert response["entry"]["origin"] == "variant"
        assert response["entry"]["question_id"] == question["question_id"]
        assert response["entry"]["incorrect_count"] == 1
        assert [a["source"] for a in response["attempts"]] == ["variant", "redo"]
        assert response["attempts"][-1]["feedback"]["result"] == "correct"
        assert stored(review["submission_id"], "variant")["attempts"] == [
            [1, "variant", "incorrect", True],
            [2, "redo", "correct", False],
        ]
        assert stored(review["submission_id"])["revision"] == 1


def test_essay_redo_rolls_back_attempt_index_and_receipt_together(paper, http, monkeypatch):  # noqa: F811
    _, make = http
    browser, _, _, _, root, body, questions = paper
    review = check(submit_request(paper)(), 200)
    essay = questions[-1]
    path = mistake_path(review, essay)
    source = {**body, "version": essay["version"]}
    command = key()
    with make(browser) as owned:
        favorite = validate(
            owned.post(bookmark_path(root, review, essay), json=source, headers=key()), "Entry"
        )
        assert validate(owned.get(path + "/redo"), "RedoQuestion") == {
            "revision": 1,
            "question": essay,
        }
        expect_error(
            owned.post(
                path + "/redo",
                json={**source, "revision": 1, "answer": answer(essay, "  ")},
                headers=command,
            ),
            422,
            "INVALID_INPUT",
        )
        payload = {**source, "revision": 1, "answer": answer(essay, "先读栈顶，再按后进先出弹出。")}
        original = mistake_book.read_history

        async def fail(db, source, origin):
            response = await original(db, source, origin)
            assert response["entry"]["revision"] == 2 and len(response["attempts"]) == 2
            raise SnapshotError("UNAVAILABLE")

        with monkeypatch.context() as patch:
            patch.setattr(mistake_book, "read_history", fail)
            expect_error(
                owned.post(path + "/redo", json=payload, headers=command), 503, "UNAVAILABLE"
            )
        current = validate(owned.get(path), "History")
        assert current["entry"] == favorite and len(current["attempts"]) == 1
        result = validate(owned.post(path + "/redo", json=payload, headers=command), "History")
        assert result["entry"] == {**favorite, "revision": 2}
        assert [a["feedback"]["result"] for a in result["attempts"]] == ["self", "self"]
        assert (
            validate(owned.post(path + "/redo", json=payload, headers=command), "History") == result
        )
        with monkeypatch.context() as patch:
            patch.setattr("app.services.quiz_followup_common.course_version", lambda *args: "new")
            assert validate(owned.get(path), "History") == result
            expect_error(owned.get(path + "/redo"), 409, "STALE_VERSION")
            expect_error(
                owned.post(path + "/redo", json=payload, headers=command), 409, "STALE_VERSION"
            )
