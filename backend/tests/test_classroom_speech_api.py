"""Retired classroom speech rejects new sends while preserving durable history."""

import asyncio
import os
from collections.abc import Iterator
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.classroom import provider_gateway
from app.core.database import create_database_engine
from app.main import app
from app.models.classroom import ClassroomMessage, ClassroomOperation, ClassroomSession
from app.models.learning import GeneratedResource, LearningScene, LearningUnit, utc_now
from app.services.classroom import set_classroom_mode
from app.services.classroom_speech import (
    commit_classroom_speech,
    owned_classroom_operation,
    reserve_classroom_speech,
)
from app.services.provider_gateway import (
    ProviderError,
    ProviderErrorCode,
    ProviderGateway,
    RetryPolicy,
    StructuredRequest,
    StructuredResult,
)

TEST_DATABASE_URL = os.getenv("EDUMIND_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not TEST_DATABASE_URL, reason="isolated PostgreSQL URL not set")

TUTOR_TEXT = (
    "链表插入的关键是顺序：先创建新节点并保存当前节点的后继，再让当前节点的 next "
    "指向新节点，最后新节点的 next 指向之前保存的后继。这个两步连接不能颠倒，否则会"
    "丢失链表中原来的后半段。"
)


class FakeAdapter:
    def __init__(
        self,
        *,
        turn: dict[str, object] | None = None,
        review: str = "pass",
        fail_turn: bool = False,
    ) -> None:
        self.turn = turn or {
            "turn_version": "classroom-turn-v1",
            "utterances": [{"role": "tutor", "text": TUTOR_TEXT}],
        }
        self.review = review  # "pass" | "reject" | "unavailable"
        self.fail_turn = fail_turn
        self.calls: list[str] = []

    async def generate_structured(self, request: StructuredRequest) -> StructuredResult:
        properties = request.json_schema.get("properties", {})
        assert isinstance(properties, dict)
        if "turn_version" in properties:
            self.calls.append("turn")
            if self.fail_turn:
                raise ProviderError(ProviderErrorCode.TEMPORARILY_UNAVAILABLE)
            return StructuredResult(value=self.turn, model_id="turn-test")
        if "review_version" in properties:
            self.calls.append("review")
            if self.review == "unavailable":
                raise ProviderError(ProviderErrorCode.TEMPORARILY_UNAVAILABLE)
            return StructuredResult(
                value={
                    "review_version": "resource-review-v3",
                    "verdict": "pass" if self.review == "pass" else "reject",
                    "issues": (
                        []
                        if self.review == "pass"
                        else [{"area": "code_safety", "severity": "major", "message": "Unsafe."}]
                    ),
                },
                model_id="review-test",
            )
        raise AssertionError(f"unexpected schema keys: {sorted(properties)}")

    async def generate_text(self, request):  # type: ignore[no-untyped-def]
        raise AssertionError("unexpected text request")

    def stream_text(self, request):  # type: ignore[no-untyped-def]
        raise AssertionError("unexpected stream request")


@pytest.fixture
def database_url(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    assert TEST_DATABASE_URL is not None
    monkeypatch.setenv("EDUMIND_DATABASE_URL", TEST_DATABASE_URL)
    yield TEST_DATABASE_URL


@pytest.fixture(autouse=True)
def clear_overrides() -> Iterator[None]:
    yield
    app.dependency_overrides.clear()


def use_adapter(adapter: FakeAdapter) -> ProviderGateway:
    gateway = ProviderGateway(adapter, retry_policy=RetryPolicy(max_attempts=1))
    app.dependency_overrides[provider_gateway] = lambda: gateway
    return gateway


def seed_unit_with_intro(owner_id: UUID) -> UUID:
    async def insert() -> UUID:
        engine = create_database_engine(TEST_DATABASE_URL)
        try:
            sessions = async_sessionmaker(engine, expire_on_commit=False)
            async with sessions() as db:
                unit = LearningUnit(
                    user_id=owner_id,
                    title="链表插入",
                    status="ready",
                    knowledge_point_id="linked-list-insertion",
                )
                db.add(unit)
                await db.flush()
                scene = LearningScene(
                        learning_unit_id=unit.id, scene_key="intro", scene_order=1,
                        scene_type="first_learning", version=1,
                        generation_status="complete", review_status="passed",
                    )
                db.add(scene)
                await db.flush()
                db.add(GeneratedResource(
                    user_id=owner_id, learning_unit_id=unit.id, scene_id=scene.id,
                    resource_type="explanation", content={"text": "链表插入"},
                    review_status="passed", published_at=utc_now(),
                ))
                await db.commit()
                return unit.id
        finally:
            await engine.dispose()

    return asyncio.run(insert())


def make_guest() -> tuple[TestClient, UUID, str]:
    client = TestClient(app, base_url="https://testserver")
    created = client.post("/api/auth/guest")
    assert created.status_code == 201
    return client, UUID(created.json()["user"]["id"]), created.json()["csrf_token"]


def write_headers(
    csrf: str, *, key: str | None = None, revision: int | None = None
) -> dict[str, str]:
    headers = {"X-CSRF-Token": csrf, "Origin": "https://testserver"}
    if key is not None:
        headers["Idempotency-Key"] = key
    if revision is not None:
        headers["If-Match-Classroom-Revision"] = str(revision)
    return headers


def make_classroom(client: TestClient, csrf: str, unit_id: UUID) -> dict[str, object]:
    created = client.post(
        f"/api/learning-units/{unit_id}/classroom",
        headers=write_headers(csrf, key="classroom-create-key-0001"),
    )
    assert created.status_code == 201
    return created.json()


def post_speech(
    client: TestClient, csrf: str, unit_id: UUID, *, text: str, key: str, revision: int
) -> httpx.Response:
    return client.post(
        f"/api/learning-units/{unit_id}/classroom/messages",
        json={"text": text, "scene_version": 1},
        headers=write_headers(csrf, key=key, revision=revision),
    )


def seed_historical_speech(
    owner_id: UUID, unit_id: UUID, *, key: str = "classroom-speech-history-0001",
    published: bool = True,
) -> UUID:
    async def insert() -> UUID:
        engine = create_database_engine(TEST_DATABASE_URL)
        try:
            sessions = async_sessionmaker(engine, expire_on_commit=False)
            async with sessions() as db:
                reservation = await reserve_classroom_speech(
                    db, owner_id=owner_id, unit_id=unit_id, idempotency_key=key,
                    text="插入节点时为什么要先保存后继？", scene_version=1, expected_revision=1,
                )
                if published:
                    committed = await commit_classroom_speech(
                        db, owner_id=owner_id, operation=reservation.operation,
                        student_text="插入节点时为什么要先保存后继？",
                        utterances=(("tutor", TUTOR_TEXT),),
                    )
                    assert committed.published
                return reservation.operation.id
        finally:
            await engine.dispose()

    return asyncio.run(insert())


def speech_records(owner_id: UUID, unit_id: UUID) -> tuple:
    async def read() -> tuple:
        engine = create_database_engine(TEST_DATABASE_URL)
        try:
            sessions = async_sessionmaker(engine, expire_on_commit=False)
            async with sessions() as db:
                operations = (await db.scalars(
                    select(ClassroomOperation)
                    .where(ClassroomOperation.user_id == owner_id,
                           ClassroomOperation.learning_unit_id == unit_id)
                    .order_by(ClassroomOperation.id)
                )).all()
                session = await db.scalar(
                    select(ClassroomSession).where(ClassroomSession.learning_unit_id == unit_id)
                )
                assert session is not None
                messages = (await db.scalars(
                    select(ClassroomMessage).where(ClassroomMessage.session_id == session.id)
                    .order_by(ClassroomMessage.message_cursor)
                )).all()
                return (
                    session.revision, session.message_cursor,
                    [(op.id, op.status, op.updated_at) for op in operations],
                    [(msg.id, msg.role, msg.text) for msg in messages],
                )
        finally:
            await engine.dispose()

    return asyncio.run(read())


@pytest.mark.parametrize("mode", ["dynamic", "catalog_only"])
def test_retired_speech_rejects_new_and_repeated_requests_without_writes(
    database_url: str, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setenv("EDUMIND_PRODUCT_MODE", "dynamic")
    adapter = FakeAdapter()
    use_adapter(adapter)
    client, user_id, csrf = make_guest()
    unit_id = seed_unit_with_intro(user_id)
    make_classroom(client, csrf, unit_id)
    old_key = "classroom-speech-history-0001"
    operation_id = seed_historical_speech(user_id, unit_id, key=old_key)
    pending_key = "classroom-speech-history-pending"
    pending_id = seed_historical_speech(user_id, unit_id, key=pending_key, published=False)
    before = speech_records(user_id, unit_id)
    gateway_calls = []

    def unexpected_gateway():
        gateway_calls.append("constructed")
        pytest.fail("Retired speech evaluated a model dependency")

    app.dependency_overrides[provider_gateway] = unexpected_gateway
    messages_path = f"/api/learning-units/{unit_id}/classroom/messages"
    history = client.get(messages_path).json()
    assert history["last_message_cursor"] == 2
    assert [item["role"] for item in history["messages"]] == ["student", "tutor"]
    assert history["messages"][1]["text"] == TUTOR_TEXT
    monkeypatch.setenv("EDUMIND_PRODUCT_MODE", mode)
    expected = "FEATURE_UNAVAILABLE" if mode == "catalog_only" else "FREE_COURSE_DISABLED"
    try:
        for key in (old_key, pending_key, "classroom-speech-new-0001", "classroom-speech-new-0001"):
            response = post_speech(
                client, csrf, unit_id, text="插入节点时为什么要先保存后继？",
                key=key, revision=1,
            )
            assert response.status_code == 409
            assert response.json()["code"] == expected
        assert gateway_calls == adapter.calls == []
        assert speech_records(user_id, unit_id) == before
        # The historical access policy is unchanged when switching product mode.
        if mode == "catalog_only":
            assert client.get(messages_path).status_code == 409
        monkeypatch.setenv("EDUMIND_PRODUCT_MODE", "dynamic")
        with TestClient(app, base_url="https://testserver", cookies=client.cookies) as reopened:
            assert reopened.get(messages_path).json() == history
            published = reopened.get(f"/api/classroom-operations/{operation_id}")
            assert published.json()["status"] == "published"
            pending = reopened.get(f"/api/classroom-operations/{pending_id}")
            assert pending.json()["status"] == "accepted"
    finally:
        client.close()


def test_message_cursor_paging_and_invalid_cursor(database_url: str) -> None:
    adapter = FakeAdapter()
    use_adapter(adapter)
    client, user_id, csrf = make_guest()
    unit_id = seed_unit_with_intro(user_id)
    make_classroom(client, csrf, unit_id)
    try:
        seed_historical_speech(user_id, unit_id)
        messages_path = f"/api/learning-units/{unit_id}/classroom/messages"
        full = client.get(messages_path)
        assert full.json()["last_message_cursor"] == 2
        assert [item["cursor"] for item in full.json()["messages"]] == [1, 2]
        tail = client.get(messages_path, params={"after": 1})
        assert [item["cursor"] for item in tail.json()["messages"]] == [2]
        empty = client.get(messages_path, params={"after": 2})
        assert empty.json()["messages"] == []
        invalid = client.get(messages_path, params={"after": 99})
        assert invalid.status_code == 409
        assert invalid.json()["code"] == "MESSAGE_CURSOR_INVALID"
    finally:
        client.close()


def test_messages_and_operation_are_owner_scoped(database_url: str) -> None:
    adapter = FakeAdapter()
    use_adapter(adapter)
    client, user_id, csrf = make_guest()
    unit_id = seed_unit_with_intro(user_id)
    make_classroom(client, csrf, unit_id)
    try:
        operation_id = seed_historical_speech(user_id, unit_id)
        other, _, _ = make_guest()
        assert other.get(
            f"/api/learning-units/{unit_id}/classroom/messages"
        ).status_code == 404
        assert other.get(f"/api/classroom-operations/{operation_id}").status_code == 404
    finally:
        client.close()
        other.close()


@pytest.mark.parametrize("mode", ["dynamic", "catalog_only"])
def test_speech_requires_csrf_and_matching_origin(
    database_url: str, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setenv("EDUMIND_PRODUCT_MODE", "dynamic")
    use_adapter(FakeAdapter())
    client, user_id, csrf = make_guest()
    unit_id = seed_unit_with_intro(user_id)
    make_classroom(client, csrf, unit_id)
    monkeypatch.setenv("EDUMIND_PRODUCT_MODE", mode)
    try:
        path = f"/api/learning-units/{unit_id}/classroom/messages"
        with TestClient(app, base_url="https://testserver") as anonymous:
            assert anonymous.post(path, json={}).status_code == 401
        missing = client.post(
            path,
            json={"text": "继续", "scene_version": 1},
            headers={
                "Idempotency-Key": "classroom-speech-key-0010",
                "If-Match-Classroom-Revision": "1",
            },
        )
        assert missing.status_code == 403
        foreign = client.post(
            path,
            json={"text": "继续", "scene_version": 1},
            headers={
                "X-CSRF-Token": csrf,
                "Origin": "https://evil.example",
                "Idempotency-Key": "classroom-speech-key-0011",
                "If-Match-Classroom-Revision": "1",
            },
        )
        assert foreign.status_code == 403
        assert foreign.json()["code"] == "CSRF_FAILED"
    finally:
        client.close()


def test_mode_switch_mid_stream_demotes_late_commit_to_superseded(database_url: str) -> None:
    client, user_id, csrf = make_guest()
    unit_id = seed_unit_with_intro(user_id)
    make_classroom(client, csrf, unit_id)

    def exercise() -> str:
        async def run() -> str:
            engine = create_database_engine(TEST_DATABASE_URL)
            try:
                sessions = async_sessionmaker(engine, expire_on_commit=False)
                async with sessions() as db:
                    reservation = await reserve_classroom_speech(
                        db, owner_id=user_id, unit_id=unit_id,
                        idempotency_key="classroom-speech-race-0001",
                        text="为什么插入要保存后继？", scene_version=1, expected_revision=1,
                    )
                    operation_id = reservation.operation.id
                    session, created = await set_classroom_mode(
                        db, owner_id=user_id, unit_id=unit_id,
                        idempotency_key="classroom-mode-race-0001",
                        mode="interactive", enabled_roles=["beginner"], expected_revision=1,
                    )
                    assert created is True
                    assert session["revision"] == 2
                async with sessions() as db:
                    operation = await owned_classroom_operation(
                        db, owner_id=user_id, operation_id=operation_id
                    )
                    assert operation is not None
                    committed = await commit_classroom_speech(
                        db, owner_id=user_id, operation=operation,
                        student_text="为什么插入要保存后继？",
                        utterances=(("tutor", "先保存新节点的后继，再改前驱。"),),
                    )
                assert committed.published is False
                assert committed.superseded is True
                assert committed.messages == ()
                return str(operation_id)
            finally:
                await engine.dispose()

        return asyncio.run(run())

    operation_id = exercise()
    try:
        messages = client.get(f"/api/learning-units/{unit_id}/classroom/messages")
        assert messages.json()["last_message_cursor"] == 0
        assert messages.json()["messages"] == []
        operation = client.get(f"/api/classroom-operations/{operation_id}")
        assert operation.status_code == 200
        assert operation.json()["status"] == "superseded"
    finally:
        client.close()
