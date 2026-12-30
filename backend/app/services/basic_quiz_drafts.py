"""Validate and replace a complete draft under the caller's course transaction lock."""

import json
from typing import Any
from uuid import UUID

from pydantic import Field, StrictInt
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.basic_quiz_schema import TopicID
from app.services.course_step_store import document_digest, one, query
from app.services.course_topics import StrictModel
from app.services.free_course_snapshots import SnapshotError


class Answer(StrictModel):
    question_id: TopicID
    version: StrictInt = Field(ge=1)
    value: str | list[TopicID]


class Draft(StrictModel):
    revision: StrictInt = Field(ge=0)
    focus: TopicID | None
    answers: list[Answer] = Field(max_length=32)


class PaperCommand(StrictModel):
    course_id: TopicID
    course_version: TopicID
    paper_id: TopicID
    revision: StrictInt = Field(ge=0)


class Save(PaperCommand):
    focus: TopicID | None
    answers: list[Answer] = Field(max_length=32)


def validate_draft(draft: Draft, questions: list[dict[str, Any]]) -> None:
    by_id = {q["question_id"]: q for q in questions}
    if draft.focus is not None and draft.focus not in by_id:
        raise SnapshotError("INVALID_INPUT")
    seen: set[str] = set()
    for answer in draft.answers:
        question = by_id.get(answer.question_id)
        if question is None or answer.question_id in seen:
            raise SnapshotError("INVALID_INPUT")
        seen.add(answer.question_id)
        if answer.version != question["version"]:
            raise SnapshotError("STALE_VERSION")
        value = answer.value
        if question["kind"] in ("fill", "essay"):
            if (
                not isinstance(value, str)
                or not value.strip()
                or len(value) > 4000
                or "\x00" in value
            ):
                raise SnapshotError("INVALID_INPUT")
        elif (
            not isinstance(value, list)
            or not value
            or len(set(value)) != len(value)
            or not set(value) <= {option["id"] for option in question["options"]}
            or (question["kind"] != "multiple" and len(value) != 1)
        ):
            raise SnapshotError("INVALID_INPUT")


async def read_draft(
    db: AsyncSession, owner: UUID, paper: UUID, questions: list[dict[str, Any]]
) -> Draft:
    row = await one(
        db,
        """
        SELECT revision,focus,answers FROM basic_quiz_drafts
        WHERE owner_id=:owner AND paper_id=:paper
        """,
        owner=owner,
        paper=paper,
    )
    if row is None:
        return Draft(revision=0, focus=None, answers=[])
    draft = Draft.model_validate(dict(row))
    try:
        validate_draft(draft, questions)
    except SnapshotError:
        raise SnapshotError("UNAVAILABLE") from None
    return draft


async def save_draft(
    db: AsyncSession,
    owner: UUID,
    paper: UUID,
    questions: list[dict[str, Any]],
    payload: Save,
    key: str,
) -> Draft:
    scope = {"owner": owner, "paper": paper, "key": document_digest(key)}
    digest = document_digest(payload.model_dump())
    previous = await one(
        db,
        """
        SELECT request_digest,receipt FROM basic_quiz_draft_receipts
        WHERE owner_id=:owner AND paper_id=:paper AND key_digest=:key
        """,
        **scope,
    )
    if previous is not None:
        if previous["request_digest"] != digest:
            raise SnapshotError("KEY_REUSED")
        return Draft.model_validate(previous["receipt"])
    if await one(
        db,
        "SELECT id FROM basic_quiz_submissions WHERE owner_id=:owner AND paper_id=:paper",
        owner=owner,
        paper=paper,
    ):
        raise SnapshotError("ALREADY_SUBMITTED")
    draft = Draft(revision=payload.revision + 1, focus=payload.focus, answers=payload.answers)
    validate_draft(draft, questions)
    current = await read_draft(db, owner, paper, questions)
    if current.revision != payload.revision:
        raise SnapshotError("DRAFT_CONFLICT")
    await query(
        db,
        """
        INSERT INTO basic_quiz_drafts(owner_id,paper_id,revision,focus,answers)
        VALUES (:owner,:paper,:revision,:focus,CAST(:answers AS jsonb))
        ON CONFLICT (owner_id,paper_id) DO UPDATE SET
            revision=excluded.revision,focus=excluded.focus,answers=excluded.answers
        """,
        owner=owner,
        paper=paper,
        revision=draft.revision,
        focus=draft.focus,
        answers=json.dumps(draft.model_dump()["answers"]),
    )
    await query(
        db,
        """
        INSERT INTO basic_quiz_draft_receipts
            (owner_id,paper_id,key_digest,request_digest,receipt)
        VALUES (:owner,:paper,:key,:digest,CAST(:receipt AS jsonb))
        """,
        **scope,
        digest=digest,
        receipt=draft.model_dump_json(),
    )
    return draft
