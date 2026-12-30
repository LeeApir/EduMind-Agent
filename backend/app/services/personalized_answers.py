"""Score one frozen question and store the response, feedback and book entry together."""

from typing import Any
from uuid import UUID, uuid4

from pydantic import Field
from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.account_practice_output import allow_evaluation_signal
from app.services.basic_quiz_drafts import Answer, Draft, validate_draft
from app.services.basic_quiz_schema import TopicID
from app.services.basic_quiz_store import SCORING_RULE_VERSION
from app.services.basic_quiz_submissions import ScoringKey, _feedback
from app.services.course_step_store import document_bytes, document_digest, one, query
from app.services.course_topics import StrictModel, TopicManifest
from app.services.free_course_snapshots import SnapshotError
from app.services.mastery_annotations import AnnotationKey, read_annotations
from app.services.personalized_jobs import PracticeCommand, accepted, check_generation
from app.services.personalized_scope import PracticeScope


class SubmitPractice(PracticeCommand):
    answer: Answer


class MistakeBinding(StrictModel):
    course_id: TopicID
    course_version: TopicID
    question_id: TopicID
    version: int = Field(ge=1)
    revision: int = Field(ge=1)


class RedoPractice(MistakeBinding):
    answer: Answer


class MarkPractice(MistakeBinding):
    consolidated: bool


def feedback_for(job: RowMapping, answer: Answer) -> dict[str, Any]:
    question = job["question"]
    if question is None or job["scoring_key"] is None:
        raise SnapshotError("NOT_READY")
    draft = Draft(revision=0, focus=None, answers=[answer])
    validate_draft(draft, [question])
    scope = PracticeScope.model_validate(job["scope"])
    manifest = TopicManifest(
        course_version=job["course_version"], handout_digest=None, topics=scope.topics,
    )
    [feedback] = _feedback([question], [ScoringKey.model_validate(job["scoring_key"])],
                           draft, manifest)
    return feedback


async def _append(
    db: AsyncSession, job: RowMapping, feedback: dict[str, Any], ordinal: int, *, job_id: UUID
) -> UUID:
    ident = uuid4()
    hint_seen: bool | None = True if ordinal > 1 else None
    if ordinal == 1 and feedback["result"] in ("correct", "incorrect"):
        marks = await read_annotations(db, AnnotationKey(
            job["owner_id"], job["course_id"], job["course_version"], "personalized",
            job_id, job["question_id"], job["question_version"],
        ), job["scoring_key"])
        # The ready surface for a verified distinct question has no hint or feedback route.
        # Prior same-solution submissions are checked again when evidence is normalized.
        if marks and all(mark.get("novelty_check") == "distinct" for mark in marks):
            hint_seen = False
    await allow_evaluation_signal(db)
    await query(db, """
        INSERT INTO personalized_attempts
          (id,job_id,owner_id,course_id,course_version,question_id,question_version,ordinal,
           feedback,digest,rule_version,hint_seen)
        VALUES (:id,:job,:owner,:course,:version,:question,:question_version,:ordinal,
                CAST(:feedback AS jsonb),:digest,:rule,:hint)
    """, id=ident, job=job_id, owner=job["owner_id"], course=job["course_id"],
        version=job["course_version"], question=job["question_id"],
        question_version=job["question_version"], ordinal=ordinal,
        feedback=document_bytes(feedback).decode(), digest=document_digest(feedback),
        rule=SCORING_RULE_VERSION, hint=hint_seen)
    return ident


def checked_feedback(row: RowMapping) -> dict[str, Any]:
    feedback = row["feedback"]
    if document_digest(feedback) != row["digest"] or (
        feedback["question"]["question_id"], feedback["question"]["version"]
    ) != (row["question_id"], row["question_version"]):
        raise SnapshotError("UNAVAILABLE")
    return dict(feedback)


async def submit_attempt(
    db: AsyncSession, job: RowMapping, command: SubmitPractice
) -> dict[str, Any]:
    check_generation(job, command)
    if job["state"] == "submitted":
        raise SnapshotError("ALREADY_SUBMITTED")
    if job["state"] != "ready":
        raise SnapshotError("NOT_READY")
    feedback = feedback_for(job, command.answer)
    ident = await _append(db, job, feedback, 1, job_id=job["id"])
    if feedback["result"] == "incorrect":
        await _index_mistake(db, job["owner_id"], ident, incorrect=1)
    await query(db, """
        UPDATE personalized_jobs SET state='submitted',updated_at=clock_timestamp() WHERE id=:id
    """, id=job["id"])
    return {
        **accepted(job), "state": "submitted", "attempt_id": str(ident), "feedback": feedback,
        "preference_differences": _differences(job, feedback),
    }


def _differences(job: RowMapping, feedback: dict[str, Any]) -> list[str]:
    preferences = PracticeScope.model_validate(job["scope"]).preferences
    return [name for name, value in preferences.model_dump(exclude_none=True).items()
            if value != feedback["dimensions"][name]] if preferences else []


async def _index_mistake(db: AsyncSession, owner: UUID, attempt: UUID, *, incorrect: int) -> None:
    await query(db, """
        INSERT INTO personalized_mistakes(attempt_id,owner_id,incorrect_count)
        VALUES (:id,:owner,:incorrect) ON CONFLICT DO NOTHING
    """, id=attempt, owner=owner, incorrect=incorrect)


async def submitted_view(db: AsyncSession, job: RowMapping) -> dict[str, Any]:
    attempt = await one(db, """
        SELECT * FROM personalized_attempts WHERE job_id=:job AND owner_id=:owner AND ordinal=1
    """, job=job["id"], owner=job["owner_id"])
    if attempt is None:
        raise SnapshotError("UNAVAILABLE")
    feedback = checked_feedback(attempt)
    return {
        **accepted(job), "course_version": job["course_version"],
        "attempt_id": str(attempt["id"]), "feedback": feedback,
        "preference_differences": _differences(job, feedback),
    }


async def source_for(db: AsyncSession, owner: UUID, attempt: UUID) -> RowMapping:
    row = await one(db, """
        SELECT a.*,j.scoring_key,j.question,j.scope,j.state,j.generation
        FROM personalized_attempts a JOIN personalized_jobs j ON j.id=a.job_id
        WHERE a.id=:id AND a.owner_id=:owner AND a.ordinal=1 AND j.state='submitted'
    """, id=attempt, owner=owner)
    if row is None:
        raise SnapshotError("NOT_FOUND")
    return row


async def evidence_fact(db: AsyncSession, attempt: RowMapping) -> dict[str, Any]:
    """Called only for an authorized source row. Do not infer help status or validity."""
    feedback = checked_feedback(attempt)
    key = AnnotationKey(
        attempt["owner_id"], attempt["course_id"], attempt["course_version"], "personalized",
        attempt["job_id"], attempt["question_id"], attempt["question_version"],
    )
    annotations = await read_annotations(db, key, attempt["scoring_key"])
    result = feedback["result"]
    attributions = [] if result not in ("correct", "incorrect") else [
        {**annotation, "result": result, "scoring_ref": document_digest(attempt["scoring_key"])}
        for annotation in annotations
    ]
    return {
        "owner_id": str(attempt["owner_id"]), "course_id": str(attempt["course_id"]),
        "course_version": attempt["course_version"],
        "source": "personalized" if attempt["ordinal"] == 1 else "redo",
        "source_ref": {"id": str(attempt["id"]), "digest": attempt["digest"]},
        "question_id": attempt["question_id"], "question_version": attempt["question_version"],
        "position": 1, "attempt_id": str(attempt["id"]),
        "submitted_at": attempt["submitted_at"].isoformat(),
        "response": feedback["response"], "result": result,
        "rule_version": attempt["rule_version"], "first_attempt": attempt["ordinal"] == 1,
        "hint_seen": attempt["hint_seen"], "dimensions": feedback["dimensions"],
        "attributions": attributions,
    }


async def bookmark(db: AsyncSession, source: RowMapping) -> dict[str, Any]:
    if checked_feedback(source)["result"] != "self":
        raise SnapshotError("NOT_ELIGIBLE")
    await _index_mistake(db, source["owner_id"], source["id"], incorrect=0)
    return await mistake_entry(db, source)


async def mistake_entry(
    db: AsyncSession, source: RowMapping, *, lock: bool = False
) -> dict[str, Any]:
    row = await one(db, """
        SELECT * FROM personalized_mistakes WHERE owner_id=:owner AND attempt_id=:id
    """ + (" FOR UPDATE" if lock else ""), owner=source["owner_id"], id=source["id"])
    if row is None:
        raise SnapshotError("NOT_FOUND")
    return mistake_summary(source, row)


def mistake_summary(source: RowMapping, row: RowMapping) -> dict[str, Any]:
    feedback = checked_feedback(source)
    return {
        "origin": "personalized", "attempt_id": str(source["id"]),
        "course_id": str(source["course_id"]), "course_version": source["course_version"],
        "question_id": source["question_id"], "version": source["question_version"],
        "prompt": feedback["question"]["prompt"], "kind": feedback["question"]["kind"],
        "difficulty": feedback["dimensions"]["difficulty"],
        "topics": [{k: t[k] for k in ("id", "name")} for t in feedback["topics"]],
        **{field: row[field] for field in ("incorrect_count", "consolidated", "revision")},
    }


async def history(db: AsyncSession, source: RowMapping) -> dict[str, Any]:
    entry = await mistake_entry(db, source)
    records = await query(db, """
        SELECT * FROM personalized_attempts WHERE job_id=:job AND owner_id=:owner ORDER BY ordinal
    """, job=source["job_id"], owner=source["owner_id"])
    return {"entry": entry, "attempts": [
        {"source": "personalized" if row["ordinal"] == 1 else "redo",
         "at": row["submitted_at"].isoformat(), "feedback": checked_feedback(row)}
        for row in records.mappings()
    ]}


async def update_mistake(
    db: AsyncSession, source: RowMapping, command: RedoPractice | MarkPractice
) -> dict[str, Any]:
    if command.course_version != source["course_version"]:
        raise SnapshotError("STALE_VERSION")
    if (command.course_id, command.question_id, command.version) != (
        str(source["course_id"]), source["question_id"], source["question_version"],
    ):
        raise SnapshotError("NOT_FOUND")
    entry = await mistake_entry(db, source, lock=True)
    if command.revision != entry["revision"]:
        raise SnapshotError("REVISION_CONFLICT")
    if isinstance(command, MarkPractice):
        if command.consolidated != entry["consolidated"]:
            await query(db, """
                UPDATE personalized_mistakes SET consolidated=:value,revision=revision+1,
                    last_activity_at=clock_timestamp() WHERE attempt_id=:id
            """, id=source["id"], value=command.consolidated)
        return await mistake_entry(db, source)
    row = await one(db, """
        SELECT max(ordinal)+1 AS next FROM personalized_attempts WHERE job_id=:job
    """, job=source["job_id"])
    assert row is not None
    feedback = feedback_for(source, command.answer)
    # Source rows carry the original attempt ID; the append binds the actual job.
    await _append(db, source, feedback, row["next"], job_id=source["job_id"])
    wrong = feedback["result"] == "incorrect"
    await query(db, """
        UPDATE personalized_mistakes SET revision=revision+1,incorrect_count=incorrect_count+:wrong,
            consolidated=consolidated AND NOT :reopen,last_activity_at=clock_timestamp()
        WHERE attempt_id=:id
    """, id=source["id"], wrong=int(wrong), reopen=wrong)
    return await history(db, source)
