"""Read the current course's profile and its paged behavior evidence."""

from typing import Any, Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.basic_quiz_store import QuizContext, read_paper
from app.services.course_analysis_quizzes import read_quizzes
from app.services.course_mastery_evidence import objective_result, read_scoped_attempts
from app.services.course_topics import TopicWork
from app.services.evaluation_result import read_evaluation
from app.services.free_course_snapshots import SnapshotError
from app.services.learning_profile import AttemptBasis, project_profile_facts

Behavior = Literal["independent", "hint", "redo", "topics"]


async def read_learning_profile(db: AsyncSession, owner: UUID, work: TopicWork) -> dict[str, Any]:
    facts = await project_profile_facts(db, owner, work)
    quizzes = await read_quizzes(db, owner, work, current_only=True)
    evaluation, _ = await read_evaluation(db, owner, work, facts)
    practice = False
    if work.manifest and work.manifest.topics:
        context = QuizContext(
            work.source.course_id, work.source.goal, work.source.classroom["title"],
            work.source.classroom["language_directive"], work.manifest,
        )
        practice = await read_paper(db, owner, context) is not None
    return {
        **facts.summary(),
        "state": "ready" if quizzes else "before_first_quiz",
        "practice_entry": "practice" if practice else "my_learning",
        "quiz": quizzes[0].summary(work) if quizzes else None,
        "evaluation": evaluation,
    }


async def read_profile_behavior(
    db: AsyncSession, owner: UUID, work: TopicWork, kind: Behavior,
) -> list[tuple[tuple[str, ...], dict[str, Any]]]:
    attempts = await read_scoped_attempts(db, owner, work)
    facts = await project_profile_facts(db, owner, work, attempts=attempts)
    scope = facts.scope

    def item(basis: AttemptBasis, role: str) -> tuple[tuple[str, ...], dict[str, Any]]:
        data = basis.public(scope)
        return (data["submitted_at"], basis.source, basis.attempt_id), {**data, "role": role}

    if kind == "topics":
        names = {t.id: t.name for t in work.manifest.topics} if work.manifest else {}
        return [((topic,), {"topic_id": topic, "name": names[topic]}) for topic in facts.topic_ids]
    if kind == "independent":
        rows = [item(entry.basis, "counted") for entry in facts.independent]
    elif kind == "redo":
        rows = []
        for entry in facts.redos:
            key, data = item(entry.basis, "redo")
            rows.append((key, {**data, "origin_ref": entry.original.ref(scope)}))
    else:
        rows = []
        for attempt in attempts:
            if attempt.hint_seen is not True:
                continue
            try:
                result = objective_result(attempt)
            except (KeyError, TypeError, ValueError, SnapshotError):
                continue
            if result is not None:
                rows.append(item(AttemptBasis(
                    attempt.key.source, attempt.attempt_id, attempt.position, attempt.submitted_at,
                    result,
                ), "assisted"))
    return sorted(rows, key=lambda row: row[0])
