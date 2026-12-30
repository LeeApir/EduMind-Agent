"""T036 isolation tests for checked originals, immutable receipts and atomic attempts."""

import asyncio
import os
import subprocess
import sys
from uuid import UUID, uuid4

import pytest
from fastapi import Request
from sqlalchemy.exc import IntegrityError
from test_basic_quiz_answers import answer, paper  # noqa: F401, F811
from test_basic_quiz_api import browsers, check  # noqa: F401
from test_free_course_api import database_url, dbwork, migrate  # noqa: F401

from app.core.auth import AuthFailure
from app.main import app
from app.services.basic_quiz_drafts import Answer
from app.services.course_step_store import document_bytes, one, query
from app.services.free_course_snapshots import SnapshotError
from app.services.quiz_followup_common import (
    Evidence,
    Receipt,
    SourceBinding,
    append_attempt,
    freeze_source,
    require_eligible,
    resolve_source,
    run_command,
)


def alembic(command, revision):
    return subprocess.run(
        [sys.executable, "-m", "alembic", command, revision],
        env={**os.environ, "EDUMIND_DATABASE_URL": database_url()},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def submitted(paper_data):
    browser, other, _, _, path, body, questions = paper_data
    q = questions[0]
    selected = answer(q, [q["options"][0]["id"]])
    r = browser.put(
        path + "/draft",
        json={**body, "revision": 0, "focus": None, "answers": [selected]},
        headers={"Idempotency-Key": uuid4().hex},
    )
    assert r.status_code == 200, r.text
    review = check(
        browser.post(
            path + "/submissions",
            json={**body, "revision": 1, "confirm_blanks": True},
            headers={"Idempotency-Key": uuid4().hex},
        ),
        200,
    )
    assert review["items"][0]["result"] == "incorrect"
    binding = SourceBinding(**body, version=q["version"])
    return browser, other, UUID(review["submission_id"]), q, binding


def req(browser, path, method="GET", key=None, *, origin=None):
    headers = {
        "host": "testserver",
        "cookie": "; ".join(f"{k}={v}" for k, v in browser.cookies.items()),
        "origin": origin or "https://testserver",
        "x-csrf-token": browser.headers.get("X-CSRF-Token", ""),
    }
    if key:
        headers["idempotency-key"] = key
    return Request(
        {
            "type": "http",
            "scheme": "https",
            "method": method,
            "path": path,
            "app": app,
            "headers": [(k.encode(), v.encode()) for k, v in headers.items()],
        }
    )


def test_0067_existing_submission_preserved_and_nonempty_downgrade_blocked(paper):  # noqa: F811
    old = "0067_basic_quiz_product_prepare"
    assert alembic("downgrade", old).returncode == 0
    browser, _, submission, question, _ = submitted(paper)

    async def snapshot(sessions):
        async with sessions() as db:
            row = await one(
                db,
                """
                SELECT to_jsonb(s) AS original,
                  (SELECT jsonb_agg(to_jsonb(e) ORDER BY question_id,version)
                   FROM basic_quiz_evidence e WHERE e.submission_id=s.id) AS evidence
                FROM basic_quiz_submissions s WHERE s.id=:id
                """,
                id=submission,
            )
            return dict(row)

    before = dbwork(snapshot)
    upgraded = alembic("upgrade", "head")
    assert upgraded.returncode == 0, upgraded.stderr
    assert dbwork(snapshot) == before
    assert alembic("downgrade", old).returncode == 0
    assert alembic("upgrade", "head").returncode == 0
    assert dbwork(snapshot) == before

    async def index(sessions):
        async with sessions.begin() as db:
            source = await resolve_source(
                db, req(browser, "/"), submission_id=submission, question_id=question["question_id"]
            )
            await freeze_source(db, source=source)
            await freeze_source(db, source=source)

    dbwork(index)
    refused = alembic("downgrade", old)
    assert refused.returncode != 0 and "Follow-up data prevents downgrade" in refused.stderr
    assert dbwork(snapshot) == before


def test_source_access_binding_and_original_digest(paper, monkeypatch):  # noqa: F811
    browser, other, submission, question, binding = submitted(paper)
    qid = question["question_id"]
    course = UUID(binding.course_id)

    async def run(sessions):
        async with sessions.begin() as db:
            source = await resolve_source(
                db,
                req(browser, "/"),
                submission_id=submission,
                question_id=qid,
                course_id=course,
            )
            assert source.binding() == binding and source.feedback["result"] == "incorrect"
            require_eligible(source, "variant")
            with pytest.raises(SnapshotError, match="NOT_ELIGIBLE"):
                require_eligible(source, "bookmark")
            for actor, sid, cid, q in [
                (other, submission, course, qid),
                (browser, uuid4(), course, qid),
                (browser, submission, uuid4(), qid),
                (browser, submission, course, "q9"),
            ]:
                with pytest.raises(SnapshotError, match="NOT_FOUND"):
                    await resolve_source(
                        db,
                        req(actor, "/"),
                        submission_id=sid,
                        question_id=q,
                        course_id=cid,
                    )
            with pytest.raises(AuthFailure, match="Cross-origin"):
                await resolve_source(
                    db,
                    req(browser, "/", "POST", origin="https://other"),
                    submission_id=submission,
                    question_id=qid,
                    binding=binding,
                )
            with pytest.raises(SnapshotError, match="STALE_VERSION"):
                await resolve_source(
                    db,
                    req(browser, "/", "POST"),
                    submission_id=submission,
                    question_id=qid,
                    binding=binding.model_copy(update={"version": 2}),
                )
            with monkeypatch.context() as patch:
                patch.setattr(
                    "app.services.quiz_followup_common.course_version", lambda *args: "new"
                )
                assert (
                    await resolve_source(
                        db, req(browser, "/"), submission_id=submission, question_id=qid
                    )
                    == source
                )
                with pytest.raises(SnapshotError, match="STALE_VERSION"):
                    await resolve_source(
                        db,
                        req(browser, "/", "POST"),
                        submission_id=submission,
                        question_id=qid,
                        binding=binding,
                    )
            async with db.begin_nested() as corruption:
                await query(
                    db,
                    "UPDATE basic_quiz_submissions SET review_digest='broken' WHERE id=:id",
                    id=submission,
                )
                with pytest.raises(SnapshotError, match="UNAVAILABLE"):
                    await resolve_source(
                        db, req(browser, "/"), submission_id=submission, question_id=qid
                    )
                await corruption.rollback()
            assert (
                await resolve_source(
                    db, req(browser, "/"), submission_id=submission, question_id=qid
                )
                == source
            )

    dbwork(run)


def test_redo_receipt_concurrency_rollback_and_session_revocation(paper):  # noqa: F811
    browser, _, submission, question, binding = submitted(paper)
    qid = question["question_id"]
    path = f"/api/mistakes/{submission}/{qid}/original/redo"
    payload = {
        **binding.model_dump(),
        "revision": 1,
        "answer": answer(question, [question["options"][1]["id"]]),
    }
    key = uuid4().hex

    async def run(sessions):
        async with sessions.begin() as db:
            source = await resolve_source(
                db, req(browser, "/"), submission_id=submission, question_id=qid
            )
            entry = await one(
                db,
                """
                SELECT owner_id,course_id,course_version,collection,incorrect_count,
                       consolidated,revision,last_activity_at
                FROM mistake_entries
                WHERE owner_id=:owner AND submission_id=:submission AND question_id=:question
                  AND version=:version AND origin='original'
                """,
                **source.key(),
            )
            assert entry is not None
            assert dict(entry) == {
                "owner_id": source.owner_id,
                "course_id": source.course_id,
                "course_version": source.course_version,
                "collection": "automatic",
                "incorrect_count": 1,
                "consolidated": False,
                "revision": 1,
                "last_activity_at": source.submitted_at,
            }

        async def send(data, token, *, fail=False):
            async with sessions.begin() as db:

                async def execute(source):
                    attempt = await append_attempt(
                        db,
                        source=source,
                        origin="original",
                        kind="redo",
                        answer=Answer.model_validate(data["answer"]),
                    )
                    assert not attempt.first_independent
                    if fail:
                        raise RuntimeError("transaction failure")
                    return Receipt(
                        200, {"at": attempt.at.isoformat(), "feedback": attempt.feedback}
                    )

                return await run_command(
                    db,
                    req(browser, path, "POST", token),
                    submission_id=submission,
                    question_id=qid,
                    operation="redo",
                    binding=binding,
                    payload=data,
                    execute=execute,
                )

        with pytest.raises(RuntimeError, match="transaction failure"):
            await send(payload, key, fail=True)
        one_receipt, replay = await asyncio.gather(send(payload, key), send(payload, key))
        assert one_receipt == replay and one_receipt.response["feedback"]["result"] == "correct"
        with pytest.raises(SnapshotError, match="KEY_REUSED"):
            await send({**payload, "revision": 2}, key)
        async with sessions.begin() as db:
            assert (
                await one(
                    db,
                    """
                SELECT count(*) AS total FROM followup_attempts WHERE submission_id=:id
                """,
                    id=submission,
                )
            )["total"] == 1
            assert (
                await one(
                    db,
                    """
                SELECT count(*) AS total FROM followup_receipts WHERE submission_id=:id
                """,
                    id=submission,
                )
            )["total"] == 1
            for table in ("followup_receipts", "followup_attempts"):
                with pytest.raises(IntegrityError):
                    async with db.begin_nested():
                        await query(
                            db,
                            f"UPDATE {table} SET version=version WHERE submission_id=:id",
                            id=submission,
                        )
            await query(
                db,
                "UPDATE auth_sessions SET revoked_at=clock_timestamp() WHERE user_id=:owner",
                owner=source.owner_id,
            )
        with pytest.raises(AuthFailure) as denied:
            await send(payload, key)
        assert denied.value.code == "UNAUTHORIZED"

    dbwork(run)


def test_variant_attempt_can_index_wrong_answer_and_cannot_award_redo_evidence(paper):  # noqa: F811
    browser, _, submission, question, binding = submitted(paper)
    qid = question["question_id"]
    path = f"/api/courses/{binding.course_id}/basic-quiz/submissions/{submission}/items/{qid}"
    variant = {**question, "question_id": "variant-01"}
    selection = answer(variant, [variant["options"][0]["id"]])
    payload = {**binding.model_dump(), "generation": 1, "answer": selection}

    async def run(sessions):
        async with sessions.begin() as db:
            source = await resolve_source(
                db,
                req(browser, "/"),
                submission_id=submission,
                question_id=qid,
            )
            await freeze_source(db, source=source)
            scoring = {
                key: source.feedback[key]
                for key in ("reference", "explanation", "topics", "dimensions")
            }
            scoring["private_review"] = "internal"
            await query(
                db,
                """
                INSERT INTO followup_jobs
                  (id,owner_id,submission_id,question_id,version,kind,generation,state,
                   step,published_generation,published_question_id,published_question_version,
                   public_content,scoring_key)
                VALUES (:id,:owner,:submission,:question,:version,'variant',1,'ready',
                        'review',1,:actual,:actual_version,
                        CAST(:question_body AS jsonb),CAST(:scoring AS jsonb))
                """,
                **source.key(),
                id=uuid4(),
                actual=variant["question_id"],
                actual_version=variant["version"],
                question_body=document_bytes(variant).decode(),
                scoring=document_bytes(scoring).decode(),
            )

        async with sessions.begin() as db:

            async def write(source):
                evidence = Evidence(
                    reviewed_family="stack-family-1",
                    novelty_check="distinct",
                    hint_seen=False,
                    topic_id=source.feedback["topics"][0]["id"],
                    target="识别栈顶",
                    review_version="fixed-contract-test",
                )
                attempt = await append_attempt(
                    db,
                    source=source,
                    origin="variant",
                    kind="variant",
                    answer=Answer.model_validate(payload["answer"]),
                    evidence=evidence,
                )
                assert attempt.first_independent and attempt.ordinal == 1
                assert "private_review" not in attempt.feedback
                await query(
                    db,
                    """
                    INSERT INTO mistake_entries
                      (owner_id,submission_id,question_id,version,origin,course_id,course_version,
                       collection,variant_attempt_id,incorrect_count,last_activity_at)
                    VALUES (:owner,:submission,:question,:version,'variant',:course,:cv,
                            'automatic',:attempt,1,:at)
                    """,
                    **source.key(),
                    course=source.course_id,
                    cv=source.course_version,
                    attempt=attempt.id,
                    at=attempt.at,
                )
                redo = await append_attempt(
                    db,
                    source=source,
                    origin="variant",
                    kind="redo",
                    answer=Answer.model_validate(answer(variant, [variant["options"][1]["id"]])),
                    evidence=evidence,
                )
                assert redo.ordinal == 2 and redo.feedback["result"] == "correct"
                assert not redo.first_independent and redo.at >= attempt.at
                return Receipt(200, {"feedback": attempt.feedback})

            for index in range(2):
                try:
                    receipt = await run_command(
                        db,
                        req(browser, path + "/variant/answer", "POST", uuid4().hex),
                        submission_id=submission,
                        question_id=qid,
                        operation="variant/answer",
                        binding=binding,
                        payload=payload,
                        execute=write,
                    )
                except SnapshotError as error:
                    assert index == 1 and error.code == "ALREADY_SUBMITTED"
                else:
                    assert index == 0 and receipt.response["feedback"]["result"] == "incorrect"

    dbwork(run)
