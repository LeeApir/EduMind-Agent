"""HTTP contract checks using authenticated clients and isolated model replay."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from jsonschema import Draft202012Validator
from test_account_isolation import publish, register
from test_accounts import client, guest
from test_basic_quiz_generation import item
from test_basic_quiz_worker import FixedQuizGateway, dispatch, grant
from test_course_output import configure
from test_course_topics import STACK, material
from test_free_course_api import database_url, dbwork, migrate  # noqa: F401

from app.core import provider_factory
from app.main import app
from app.services.basic_quiz_worker import dispatch_next
from app.services.course_runtime import activate_dispatch
from app.services.course_step_settlement import TerminalReceipt, settle_dispatch
from app.services.course_step_store import one, query
from app.services.course_topics import read_topic_work
from app.services.demo_quiz_launch import ManualQuizGateway
from app.services.demo_quiz_scope import DemoQuizScope
from app.services.generated_classrooms import save_generated_classroom
from app.services.practice_output import configured_practice
from app.services.provider_gateway import ProviderError, ProviderErrorCode

ROOT = Path(__file__).resolve().parents[2]
SCHEMAS = json.loads((ROOT / "docs/api/basic-quiz.openapi.json").read_text())["components"][
    "schemas"
]
STATUS = Draft202012Validator(
    json.loads(
        json.dumps({**SCHEMAS["Status"], "$defs": SCHEMAS}).replace(
            "#/components/schemas/", "#/$defs/"
        )
    )
)
EXAMPLES = json.loads((ROOT / "docs/api/basic-quiz.before.json").read_text())


@pytest.fixture
def browsers(monkeypatch):
    monkeypatch.setenv("EDUMIND_DATABASE_URL", database_url())
    monkeypatch.setenv("EDUMIND_PRODUCT_MODE", "catalog_only")
    monkeypatch.setattr(
        "app.core.provider_factory.build_default_provider_gateway",
        lambda: pytest.fail("Unexpected model dispatch"),
    )
    with client() as first, client() as second, client() as visitor:
        owner = UUID(str(register(first)))
        register(second)
        del first.headers["Idempotency-Key"]
        guest(visitor)
        monkeypatch.setenv("EDUMIND_PRODUCT_MODE", "dynamic")
        monkeypatch.setenv("EDUMIND_OM_GENERATION_DEV", "1")
        yield owner, first, second, visitor


def check(response, code, expected=None):
    assert response.status_code == code, response.text
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    if expected:
        assert data == {"code": expected}
    else:
        STATUS.validate(data)
    return data


def test_private_quiz_read_replay_and_retry(browsers):
    owner, first, second, visitor = browsers
    course = uuid4()
    path = f"/api/courses/{course}/basic-quiz"

    async def seed(sessions):
        async with sessions.begin() as db:
            await activate_dispatch(db, drained=True)
            await save_generated_classroom(db, owner, course, "栈", material(course, "栈", STACK))
            version = (await read_topic_work(db, owner, course)).source.version
        for stage in ("topics", "questions", "review"):
            await grant(sessions, owner, course, version, stage)
        return version

    version = dbwork(seed)
    body = {"course_id": str(course), "course_version": version, "generation": 0}
    key = {"Idempotency-Key": uuid4().hex}
    for browser in (second, visitor):
        check(browser.get(path), 404, "NOT_FOUND")
        check(browser.post(path + "/prepare", json=body, headers=key), 404, "NOT_FOUND")
    check(first.get(path.replace(str(course), str(uuid4()))), 404, "NOT_FOUND")
    check(
        first.post(path + "/prepare", json=body, headers={**key, "Origin": "https://other"}),
        403,
        "CSRF_FAILED",
    )
    check(
        first.post(path + "/prepare", json=body, headers={**key, "X-CSRF-Token": "bad"}),
        403,
        "CSRF_FAILED",
    )
    check(
        first.post(path + "/prepare", json={**body, "course_id": str(uuid4())}, headers=key),
        422,
        "INVALID_INPUT",
    )
    check(
        first.post(path + "/prepare", json={**body, "course_version": "stale"}, headers=key),
        409,
        "STALE_VERSION",
    )
    check(
        first.post(path + "/prepare", json={**body, "actor": "other"}, headers=key),
        422,
        "INVALID_INPUT",
    )
    check(first.post(path + "/prepare", json=body), 422, "INVALID_INPUT")
    for _ in range(2):
        assert check(first.get(path), 200) == {**EXAMPLES[3]["response"], **body}

    def send():
        return check(first.post(path + "/prepare", json=body, headers=key), 202)

    with ThreadPoolExecutor(max_workers=2) as pool:
        receipts = list(pool.map(lambda _: send(), range(2)))
    assert (
        receipts
        == [{**EXAMPLES[4]["response"], "course_id": str(course), "course_version": version}] * 2
    )
    check(
        first.post(path + "/prepare", json={**body, "generation": 1}, headers=key),
        409,
        "KEY_REUSED",
    )
    check(
        first.post(path + "/prepare", json=body, headers={"Idempotency-Key": uuid4().hex}),
        409,
        "STALE_GENERATION",
    )

    async def step(sessions, refused=None):
        adapter = FixedQuizGateway()
        adapter.refuse_stage = refused
        assert await dispatch(sessions, adapter)
        return adapter.stages

    assert dbwork(lambda sessions: step(sessions, "topics")) == ["topics"]
    assert check(first.get(path), 200)["retryable"] is True
    second_key = {"Idempotency-Key": uuid4().hex}
    retry = check(
        first.post(path + "/prepare", json={**body, "generation": 1}, headers=second_key), 202
    )
    assert retry["generation"] == 2
    assert send() == receipts[0]
    for stage in ("topics", "questions", "review"):
        assert check(first.get(path), 200)["stage"] == stage
        assert dbwork(step) == [stage]
    ready = check(first.get(path), 200)
    assert ready["generation"] == 2 and ready["state"] == "ready"
    assert len(ready["questions"]) == 3
    assert ready["draft"] == {"revision": 0, "focus": None, "answers": []}
    assert check(first.get(path), 200) == ready
    assert send() == receipts[0]
    check(second.post(path + "/prepare", json=body, headers=key), 404, "NOT_FOUND")

    async def corrupt(sessions):
        async with sessions.begin() as db:
            await query(
                db,
                """
                UPDATE basic_quiz_papers SET questions=jsonb_set(questions,'{0,version}','0')
                WHERE course_id=:course
            """,
                course=course,
            )

    dbwork(corrupt)
    check(first.get(path), 503, "UNAVAILABLE")

    assert first.post("/api/auth/logout").status_code == 204
    check(first.post(path + "/prepare", json=body, headers=key), 401, "UNAUTHORIZED")


def test_absent_session_incomplete_and_unauthorized_dispatch(browsers, monkeypatch):
    monkeypatch.setenv("EDUMIND_OM_GENERATION_DEV", "0")
    owner, first, second, visitor = browsers
    course, incomplete = uuid4(), uuid4()

    async def seed(sessions):
        async with sessions.begin() as db:
            await save_generated_classroom(db, owner, course, "栈", material(course, "栈", STACK))
            await query(
                db,
                """
                INSERT INTO om_course_jobs(id,user_id,course_id,idempotency_key,goal,state)
                VALUES (:job,:owner,:course,:key,'栈','queued')
            """,
                job=uuid4(),
                owner=owner,
                course=incomplete,
                key=str(incomplete),
            )

    dbwork(seed)
    path = f"/api/courses/{course}/basic-quiz"
    with client() as anonymous:
        check(anonymous.get(path), 401, "UNAUTHORIZED")
    assert check(first.get(f"/api/courses/{incomplete}/basic-quiz"), 200) == {
        **EXAMPLES[0]["response"],
        "course_id": str(incomplete),
    }
    status = check(first.get(path), 200)
    assert status["state"] == "unavailable" and status["course_version"]
    check(
        first.post(
            path + "/prepare",
            json={
                "course_id": str(course),
                "course_version": status["course_version"],
                "generation": 0,
            },
            headers={"Idempotency-Key": uuid4().hex},
        ),
        409,
        "NOT_READY",
    )

    async def verify(sessions):
        async with sessions() as db:
            assert (
                await one(
                    db,
                    "SELECT * FROM basic_quiz_preparations WHERE course_id=:course",
                    course=course,
                )
                is None
            )

    dbwork(verify)

    async def unknown(sessions):
        async with sessions.begin() as db:
            await query(
                db,
                """
                INSERT INTO basic_quiz_preparations
                    (course_id,course_version,owner_id,generation,stage,state)
                VALUES (:course,:version,:owner,1,'topics','unknown')
            """,
                course=course,
                version=status["course_version"],
                owner=owner,
            )

    dbwork(unknown)
    assert check(first.get(path), 200) == {
        **EXAMPLES[2]["response"],
        "course_id": str(course),
        "course_version": status["course_version"],
    }
    check(
        first.post(
            path + "/prepare",
            json={
                "course_id": str(course),
                "course_version": status["course_version"],
                "generation": 0,
            },
            headers={"Idempotency-Key": uuid4().hex},
        ),
        409,
        "UNKNOWN_DISPATCH",
    )


def test_fixed_course_permissions_and_revocation(browsers, monkeypatch):
    owner, first, second, visitor = browsers
    release, _ = asyncio.run(publish())
    path = f"/api/courses/{release}/basic-quiz"
    for browser in (first, second, visitor):
        status = check(browser.get(path), 200)
        assert status["state"] == "unavailable"
        body = {"course_id": release, "course_version": status["course_version"], "generation": 0}
        code = "LOGIN_REQUIRED" if browser is visitor else "NOT_READY"
        check(
            browser.post(path + "/prepare", json=body, headers={"Idempotency-Key": uuid4().hex}),
            403 if browser is visitor else 409,
            code,
        )

    course = uuid4()

    async def mounted(db, cid):
        return "test-version" if cid == course else None

    monkeypatch.setattr(app.state, "quiz_test_course_version", mounted, raising=False)
    monkeypatch.setattr(app.state, "test_catalog_mounted", True, raising=False)
    monkeypatch.setenv("EDUMIND_TEST_CATALOG_USER_ID", str(owner))
    path = f"/api/courses/{course}/basic-quiz"
    assert check(first.get(path), 200)["state"] == "unavailable"
    for browser in (second, visitor):
        check(browser.get(path), 404, "NOT_FOUND")
    monkeypatch.setenv("EDUMIND_TEST_CATALOG_USER_ID", str(uuid4()))
    check(first.get(path), 404, "NOT_FOUND")


def test_local_demo_manual_quiz_only(browsers, monkeypatch, tmp_path, request):
    owner, first, second, visitor = browsers
    target, incomplete, planned, outside, automatic = [uuid4() for _ in range(5)]
    path = f"/api/courses/{target}/basic-quiz"
    key = {"Idempotency-Key": uuid4().hex}
    sending = ContextVar("fixed_demo_quiz_send", default=False)

    lessons = [
        ("TCP 三次握手", "客户端发送 SYN，服务端回复 SYN-ACK，最后客户端发送 ACK。"),
        ("TCP 重传", "发送方未收到确认并达到重传超时后，重发相应数据段。"),
    ]
    questions = {"questions": [
        item("single", "TCP 建连时客户端先发什么？", [1], "第一步由客户端发送 SYN。",
             options=["SYN", "ACK"]),
        item("fill", "SYN-ACK 之后由客户端发什么？", "ACK", "第三步发 ACK。"),
        item("essay", "为什么需要重传？", "未收到确认且超时时重发数据段。",
             "重传保证丢失的数据能够重新送达。", topic=2),
    ]}

    class Adapter(FixedQuizGateway):
        async def generate_structured(self, request):
            assert sending.get() and request.prompt.output_plan is not None
            if request.stage == "topics" and len(self.stages) == 3:
                self.stages.append(request.stage)
                raise ProviderError(ProviderErrorCode.TIMEOUT)
            return await super().generate_structured(request)

    adapter = Adapter(lessons=lessons, questions=questions)
    configure(monkeypatch, None, structured_adapter=adapter)

    async def seed(sessions):
        versions = {}
        async with sessions.begin() as db:
            await activate_dispatch(db, drained=True)
            for course in (target, planned, outside, automatic):
                await save_generated_classroom(
                    db, owner, course, "TCP", material(course, "TCP", lessons),
                    prepare_quiz=course == automatic,
                )
                versions[course] = (await read_topic_work(db, owner, course)).source.version
        for course in (target, outside):
            for stage in ("topics", "questions", "review"):
                await grant(sessions, owner, course, versions[course], stage)
        return versions

    versions = dbwork(seed)

    async def cleanup(sessions):
        async with sessions.begin() as db:
            pending = await one(db, """
                SELECT r.attempt_id,r.reserved_bytes FROM basic_quiz_preparations p
                JOIN om_run_settlements r ON r.attempt_id=p.attempt_id
                WHERE p.course_id=:course AND r.dispatch_state='unknown'
            """, course=planned)
            if pending is not None:
                await settle_dispatch(
                    db, pending["attempt_id"],
                    TerminalReceipt("provider_terminal", 1, pending["reserved_bytes"], 20),
                )
            await query(db, """
                DELETE FROM basic_quiz_preparations WHERE course_id=:course AND attempt_id IS NULL
            """, course=outside)
            await query(db, """
                UPDATE basic_quiz_topic_manifests SET auto_prepare=false,product_auto_prepare=false
                WHERE course_id=:course
            """, course=automatic)

    request.addfinalizer(lambda: dbwork(cleanup))
    config = tmp_path / "scope.json"
    config.touch(mode=0o600)
    config.write_text(json.dumps({"owner": str(owner), "courses": {
        str(target): versions[target], str(incomplete): None, str(planned): None,
    }}))
    demo = DemoQuizScope.load(config)
    monkeypatch.setattr(app.state, "demo_quiz_scope", demo, raising=False)

    async def consume(sessions):
        def gateway(**route):
            return ManualQuizGateway(
                sessions, demo, provider_factory.build_default_provider_gateway(**route), sending,
            )

        progressed = await dispatch_next(sessions, gateway_factory=configured_practice(gateway),
                                         demo=demo)
        assert not sending.get()
        return progressed

    def status():
        return check(first.get(path), 200)

    def payload(course, generation=0):
        return {"course_id": str(course), "course_version": versions[course],
                "generation": generation}

    def prepare(course, headers=key):
        return first.post(f"/api/courses/{course}/basic-quiz/prepare",
                          headers=headers, json=payload(course))

    assert status()["state"] == "unavailable"
    check(prepare(target), 409, "DEMO_CONTINUATION_ONLY")
    demo.enable_file.touch(mode=0o600)
    assert status()["state"] == "not_started"
    check(prepare(outside), 409, "DEMO_CONTINUATION_ONLY")
    check(prepare(planned), 409, "DEMO_CONTINUATION_ONLY")
    for browser in (second, visitor):
        check(browser.post(path + "/prepare", headers=key, json=payload(target)), 404, "NOT_FOUND")
    assert not dbwork(consume) and adapter.stages == []
    with ThreadPoolExecutor(max_workers=2) as pool:
        receipts = list(pool.map(lambda _: check(prepare(target), 202), range(2)))
    assert receipts[0] == receipts[1]

    async def add_unscoped_work(sessions):
        # A generic queued task with a real grant still stays out of this worker.
        async with sessions.begin() as db:
            await query(db, """
                INSERT INTO basic_quiz_topic_manifests(course_id,course_version)
                VALUES (:course,:version) ON CONFLICT DO NOTHING
            """, course=outside, version=versions[outside])
            await query(db, """
                INSERT INTO basic_quiz_preparations
                    (course_id,course_version,owner_id,generation,stage,state)
                VALUES (:course,:version,:owner,1,'topics','preparing')
            """, course=outside, version=versions[outside], owner=owner)

    dbwork(add_unscoped_work)
    for stage in ("topics", "questions", "review"):
        assert status()["stage"] == stage
        assert dbwork(consume)
    assert adapter.stages == ["topics", "questions", "review"]
    ready = status()
    assert ready["state"] == "ready"
    assert status() == ready and not dbwork(consume)

    demo.enable_file.unlink()
    question = ready["questions"][0]
    draft = {
        "course_id": str(target), "course_version": versions[target], "paper_id": ready["paper_id"],
        "revision": 0, "focus": question["question_id"],
        "answers": [{"question_id": question["question_id"], "version": question["version"],
                     "value": [question["options"][0]["id"]]}],
    }
    saved = first.put(path + "/draft", headers={"Idempotency-Key": uuid4().hex}, json=draft)
    assert saved.status_code == 200, saved.text
    submitted = first.post(
        path + "/submissions", headers={"Idempotency-Key": uuid4().hex},
        json={**{k: v for k, v in draft.items() if k not in {"focus", "answers"}},
              "revision": saved.json()["revision"], "confirm_blanks": True},
    )
    assert submitted.status_code == 200, submitted.text
    review = status()
    assert review["state"] == "submitted" and review == submitted.json()
    assert review["items"][0]["result"] == "correct"

    demo.versions[planned] = versions[planned]
    demo.enable_file.touch(mode=0o600)
    check(prepare(planned), 409, "DEMO_CONTINUATION_ONLY")

    async def approve(sessions):
        for stage in ("topics", "questions", "review"):
            await grant(sessions, owner, planned, versions[planned], stage)

    dbwork(approve)
    check(prepare(planned), 202)
    assert dbwork(consume)
    planned_path = f"/api/courses/{planned}/basic-quiz"
    assert check(first.get(planned_path), 200)["state"] == "unknown"
    check(prepare(planned, {"Idempotency-Key": uuid4().hex}), 409, "UNKNOWN_DISPATCH")
    assert not dbwork(consume)
    assert adapter.stages == ["topics", "questions", "review", "topics"]

    async def remaining(sessions):
        async with sessions() as db:
            row = await one(db, """
                SELECT state,attempt_id FROM basic_quiz_preparations WHERE course_id=:course
            """, course=outside)
            assert tuple(row.values()) == ("preparing", None)
            assert await one(db, """
                SELECT 1 FROM basic_quiz_preparations WHERE course_id IN (:auto,:incomplete)
            """, auto=automatic, incomplete=incomplete) is None

    dbwork(remaining)
