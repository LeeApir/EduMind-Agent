"""Authenticated draft and paper behavior on the isolated database."""

from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
from jsonschema import Draft202012Validator
from test_accounts import credentials, guest
from test_basic_quiz_api import SCHEMAS, browsers, check  # noqa: F401, F811
from test_basic_quiz_generation import BANKER_QUIZ, PASS, STACK_QUIZ, ReplayAdapter
from test_course_topics import BANKER, STACK, FixedAdapter, candidate, material
from test_free_course_api import dbwork, migrate  # noqa: F401

from app.agents.review_agent import ReviewAgent
from app.services.basic_quiz_generation import generate_questions, review_and_publish
from app.services.basic_quiz_store import read_quiz_context
from app.services.course_runtime import activate_dispatch
from app.services.course_step_store import one
from app.services.course_topics import extract_topics, read_topic_work, save_topics
from app.services.generated_classrooms import save_generated_classroom
from app.services.provider_gateway import ProviderGateway


def key():
    return {"Idempotency-Key": uuid4().hex}


def login(browser, account):
    guest(browser)
    response = browser.post("/api/auth/login", json=account)
    assert response.status_code == 200
    browser.headers["X-CSRF-Token"] = response.json()["csrf_token"]


@pytest.fixture
def paper(browsers, request):  # noqa: F811
    banker = getattr(request, "param", None) == "banker"
    title, lessons, quiz = (
        ("银行家算法", BANKER, BANKER_QUIZ) if banker else ("栈", STACK, STACK_QUIZ)
    )
    _, first, other, visitor = browsers
    account = credentials(uuid4().hex)
    registered = visitor.post("/api/auth/register", json=account)
    assert registered.status_code == 201
    owner = UUID(registered.json()["user"]["id"])
    visitor.headers["X-CSRF-Token"] = registered.json()["csrf_token"]
    assert first.post("/api/auth/logout").status_code == 204
    login(first, account)
    course = uuid4()

    async def seed(sessions):
        async with sessions.begin() as db:
            await save_generated_classroom(
                db, owner, course, title, material(course, title, lessons)
            )
            source = (await read_topic_work(db, owner, course)).source
        topics = [candidate(*lesson, scene=f"scene-{i}") for i, lesson in enumerate(lessons, 1)]
        manifest = await extract_topics(source, ProviderGateway(FixedAdapter(topics)))
        async with sessions.begin() as db:
            await save_topics(db, owner, source, manifest)
            context = await read_quiz_context(db, owner, course)
        ident = await generate_questions(
            sessions,
            owner,
            context,
            uuid4(),
            ProviderGateway(ReplayAdapter("questions", quiz)),
        )
        await review_and_publish(
            sessions,
            owner,
            context,
            ident,
            uuid4(),
            ReviewAgent(ProviderGateway(ReplayAdapter("review", PASS))),
        )

    dbwork(seed)
    path = f"/api/courses/{course}/basic-quiz"
    ready = check(first.get(path), 200)
    body = {name: ready[name] for name in ("course_id", "course_version", "paper_id")}
    return first, other, visitor, account, path, body, ready["questions"]


def answer(question, value):
    return {"question_id": question["question_id"], "version": question["version"], "value": value}


def test_draft_replay_conflict_and_relogin(paper):
    first, other, restarted, account, path, body, questions = paper
    url = path + "/draft"
    selected = answer(questions[0], [questions[0]["options"][0]["id"]])
    initial = {**body, "revision": 0, "focus": questions[1]["question_id"], "answers": [selected]}
    original_key = key()
    check(other.put(url, json=initial, headers=original_key), 404, "NOT_FOUND")
    check(first.put(url, json=initial, headers={**key(), "X-CSRF-Token": ""}), 403, "CSRF_FAILED")
    for patch, code in [
        ({"paper_id": "old"}, "STALE_VERSION"),
        ({"course_version": "old"}, "STALE_VERSION"),
        ({"focus": "outside"}, "INVALID_INPUT"),
        ({"answers": [selected, selected]}, "INVALID_INPUT"),
        ({"answers": [{**selected, "version": 2}]}, "STALE_VERSION"),
        ({"answers": [{**selected, "value": ["unknown"]}]}, "INVALID_INPUT"),
        ({"answers": [answer(questions[1], "  ")]}, "INVALID_INPUT"),
        ({"answers": [answer(questions[2], ["a"])]}, "INVALID_INPUT"),
        ({"score": 1}, "INVALID_INPUT"),
    ]:
        check(
            first.put(url, json={**initial, **patch}, headers=key()),
            409 if code == "STALE_VERSION" else 422,
            code,
        )

    original = first.put(url, json=initial, headers=original_key)
    assert original.status_code == 200 and original.headers["cache-control"] == "no-store"
    validator = Draft202012Validator({**SCHEMAS["Draft"], "components": {"schemas": SCHEMAS}})
    validator.validate(original.json())
    assert original.json()["revision"] == 1
    check(first.put(url, json={**initial, "focus": None}, headers=original_key), 409, "KEY_REUSED")

    def save(text):
        return first.put(
            url,
            json={**body, "revision": 1, "focus": None, "answers": [answer(questions[2], text)]},
            headers=key(),
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(save, ["  原答  ", "另一份回答"]))
    assert sorted(r.status_code for r in results) == [200, 409]
    winner = next(r.json() for r in results if r.status_code == 200)
    assert winner["revision"] == 2
    assert first.put(url, json=initial, headers=original_key).json() == original.json()
    assert check(first.get(path), 200)["draft"] == winner
    assert restarted.post("/api/auth/logout").status_code == 204
    login(restarted, account)
    assert check(restarted.get(path), 200)["draft"] == winner
    cleared = restarted.put(
        url, json={**body, "revision": 2, "answers": [], "focus": None}, headers=key()
    )
    assert cleared.json() == {"revision": 3, "focus": None, "answers": []}

    async def inspect(sessions):
        async with sessions() as db:
            row = await one(
                db,
                """
                SELECT revision,answers FROM basic_quiz_drafts WHERE paper_id=:paper
            """,
                paper=UUID(body["paper_id"]),
            )
            assert row["revision"] == 3 and row["answers"] == []
            receipts = await one(
                db,
                "SELECT count(*) AS total FROM basic_quiz_draft_receipts WHERE paper_id=:paper",
                paper=UUID(body["paper_id"]),
            )

            assert receipts["total"] == 3

    dbwork(inspect)


@pytest.mark.parametrize("paper", ["stack", "banker"], indirect=True)
def test_atomic_submission_and_replay(paper):
    first, other, restarted, account, path, body, questions = paper
    choice = questions[0]["options"]
    values = [choice[1]["id"], choice[0]["id"]] if len(choice) == 3 else [choice[0]["id"]]
    answers = [answer(questions[0], values), answer(questions[1], " 4 ")]
    if len(questions) == 4:
        answers.append(answer(questions[2], [questions[2]["options"][1]["id"]]))
    else:
        answers.append(answer(questions[2], "  我的推理  "))
    draft = {**body, "revision": 0, "focus": None, "answers": answers}
    draft_key = key()
    saved = first.put(path + "/draft", json=draft, headers=draft_key)
    assert saved.status_code == 200
    payload = {**body, "revision": 1, "confirm_blanks": False}
    url = path + "/submissions"
    check(other.post(url, json=payload, headers=key()), 404, "NOT_FOUND")
    check(first.post(url, json={**payload, "revision": 0}, headers=key()), 409, "DRAFT_CONFLICT")
    if len(questions) == 4:
        check(first.post(url, json=payload, headers=key()), 422, "CONFIRM_BLANKS")
        payload["confirm_blanks"] = True
    attempt = key()

    def send(headers):
        return first.post(url, json=payload, headers=headers)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(send, [attempt, attempt]))
    assert results[0].json() == results[1].json()
    assert send(attempt).json() == results[0].json()
    check(first.post(url, json={**payload, "revision": 2}, headers=attempt), 409, "KEY_REUSED")
    check(send(key()), 409, "ALREADY_SUBMITTED")
    check(
        first.put(path + "/draft", json={**draft, "revision": 1}, headers=key()),
        409,
        "ALREADY_SUBMITTED",
    )
    assert first.put(path + "/draft", json=draft, headers=draft_key).json() == saved.json()
    review = check(results[0], 200)
    expected = (
        ["correct", "correct", "incorrect", "blank"]
        if len(questions) == 4
        else ["incorrect", "incorrect", "self"]
    )
    assert [item["result"] for item in review["items"]] == expected
    assert [item["response"] for item in review["items"]][: len(answers)] == [
        a["value"] for a in answers
    ]

    async def inspect(sessions):
        async with sessions() as db:
            row = await one(
                db,
                """
                SELECT count(*) AS total,count(*) FILTER (WHERE correct) AS correct
                FROM basic_quiz_evidence WHERE submission_id=:id AND first_independent
                  AND source='after_class' AND course_version=:version
            """,
                id=UUID(review["submission_id"]),
                version=body["course_version"],
            )
            assert row["total"] == len(questions) - 1
            assert row["correct"] == (2 if len(questions) == 4 else 0)

    dbwork(inspect)


def test_submission_rolls_back_when_evidence_write_fails(paper, monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError

    from app.services import basic_quiz_submissions as service

    first, other, restarted, account, path, body, questions = paper
    draft = {**body, "revision": 0, "focus": None, "answers": [answer(questions[1], "1")]}
    assert first.put(path + "/draft", json=draft, headers=key()).status_code == 200
    payload = {**body, "revision": 1, "confirm_blanks": True}
    original = service.query

    async def fail(db, statement, **params):
        result = await original(db, statement, **params)
        if "INSERT INTO basic_quiz_evidence" in statement:
            raise SQLAlchemyError("injected")
        return result

    attempt = key()
    with monkeypatch.context() as patch:
        patch.setattr(service, "query", fail)
        check(first.post(path + "/submissions", json=payload, headers=attempt), 503, "UNAVAILABLE")

    async def inspect(sessions):
        async with sessions() as db:
            assert (
                await one(
                    db,
                    "SELECT id FROM basic_quiz_submissions WHERE paper_id=:paper",
                    paper=UUID(body["paper_id"]),
                )
                is None
            )

    dbwork(inspect)
    assert check(first.get(path), 200)["draft"]["revision"] == 1
    assert (
        check(first.post(path + "/submissions", json=payload, headers=attempt), 200)["items"][1][
            "result"
        ]
        == "correct"
    )


def test_concurrent_distinct_submit_keys_allow_one_result(paper):
    first, _, _, _, path, body, _ = paper
    payload = {**body, "revision": 0, "confirm_blanks": True}
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(
            pool.map(
                lambda headers: first.post(path + "/submissions", json=payload, headers=headers),
                [key(), key()],
            )
        )
    assert sorted(r.status_code for r in replies) == [200, 409]
    check(next(r for r in replies if r.status_code == 409), 409, "ALREADY_SUBMITTED")
    review = check(next(r for r in replies if r.status_code == 200), 200)
    assert all(item["result"] == "blank" and item["response"] is None for item in review["items"])

    async def inspect(sessions):
        async with sessions() as db:
            assert (
                await one(
                    db,
                    "SELECT 1 FROM basic_quiz_evidence WHERE submission_id=:id",
                    id=UUID(review["submission_id"]),
                )
                is None
            )

    dbwork(inspect)


@pytest.mark.parametrize("paper", ["stack", "banker"], indirect=True)
def test_reopen_exact_review_without_scoring(paper, monkeypatch):
    from app.services import basic_quiz_submissions as service
    from app.services import course_topics

    first, other, restarted, account, path, body, questions = paper
    base = path + "/submissions/"
    check(first.get(base + str(uuid4())), 404, "NOT_FOUND")
    check(first.get(base + "invalid"), 404, "NOT_FOUND")
    raw = "  保留原文和步骤  "
    draft = {
        **body,
        "revision": 0,
        "answers": [answer(questions[-1], raw), answer(questions[1], "1")],
        "focus": None,
    }
    assert first.put(path + "/draft", json=draft, headers=key()).status_code == 200
    assert check(first.get(path), 200)["state"] == "ready"
    stored = check(
        first.post(
            path + "/submissions",
            json={**body, "revision": 1, "confirm_blanks": True},
            headers=key(),
        ),
        200,
    )
    assert stored["items"][-1]["response"] == raw
    assert stored["items"][-1]["result"] == "self"
    assert stored["items"][-1]["topics"][0]["scene"].startswith("scene-")
    assert stored["items"][-1]["explanation"]
    assert stored["items"][-1]["dimensions"]["importance"] == "核心"
    url = base + stored["submission_id"]

    def forbidden(*args, **kwargs):
        pytest.fail("Reading a receipt cannot score again")

    monkeypatch.setattr(service, "_score", forbidden)
    assert check(first.get(path), 200) == stored
    assert check(first.get(url), 200) == stored
    check(other.get(url), 404, "NOT_FOUND")
    check(first.get(base + str(uuid4())), 404, "NOT_FOUND")
    check(first.get(url.replace(body["course_id"], str(uuid4()))), 404, "NOT_FOUND")
    assert first.post("/api/auth/logout").status_code == 204
    check(first.get(url), 401, "UNAUTHORIZED")
    assert restarted.post("/api/auth/logout").status_code == 204
    login(restarted, account)
    assert check(restarted.get(url), 200) == stored
    assert check(restarted.get(path), 200) == stored

    async def enable_runtime(sessions):
        async with sessions.begin() as db:
            await activate_dispatch(db, drained=True)

    dbwork(enable_runtime)
    # Simulate a new teaching version without rewriting immutable classroom rows.
    changed = "a" * 64
    monkeypatch.setattr(course_topics, "course_version", lambda *_: changed)
    fresh = check(restarted.get(path), 200)
    assert fresh == {
        "course_id": body["course_id"],
        "course_version": changed,
        "state": "not_started",
        "generation": 0,
        "retryable": True,
    }
    assert check(restarted.get(url), 200) == stored
    check(
        restarted.post(
            path + "/submissions",
            json={**body, "revision": 1, "confirm_blanks": True},
            headers=key(),
        ),
        409,
        "STALE_VERSION",
    )

    async def inspect(sessions):
        async with sessions() as db:
            count = await one(
                db,
                """
                SELECT count(*) AS total FROM basic_quiz_evidence WHERE submission_id=:id
            """,
                id=UUID(stored["submission_id"]),
            )
            assert count["total"] == 1

    dbwork(inspect)


def test_corrupt_review_fails_closed(paper):
    from app.services.course_step_store import query

    first, _, _, _, path, body, _ = paper
    stored = check(
        first.post(
            path + "/submissions",
            json={**body, "revision": 0, "confirm_blanks": True},
            headers=key(),
        ),
        200,
    )

    async def corrupt(sessions):
        async with sessions.begin() as db:
            await query(
                db,
                """
                UPDATE basic_quiz_submissions SET review=jsonb_set(review,'{paper_id}','"wrong"')
                WHERE id=:id
            """,
                id=UUID(stored["submission_id"]),
            )

    async def restore(sessions):
        async with sessions.begin() as db:
            await query(
                db,
                """
                UPDATE basic_quiz_submissions
                SET review=jsonb_set(review,'{paper_id}',to_jsonb(CAST(:paper AS text)))
                WHERE id=:id
                """,
                id=UUID(stored["submission_id"]),
                paper=stored["paper_id"],
            )

    dbwork(corrupt)
    try:
        check(first.get(path), 503, "UNAVAILABLE")
        check(first.get(path + "/submissions/" + stored["submission_id"]), 503, "UNAVAILABLE")
    finally:
        dbwork(restore)
    assert check(first.get(path + "/submissions/" + stored["submission_id"]), 200) == stored
