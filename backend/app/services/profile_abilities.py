"""Independent reviewed ability labels bound to the exact public question and private key."""

from dataclasses import asdict
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.course_mastery_review import Ability
from app.services.course_step_store import document_digest, one, query
from app.services.mastery_annotations import AnnotationKey, _SCOPE


def agreed_ability(candidate: Any, review: Any) -> Ability | None:
    if candidate.kind == "essay" or candidate.primary_ability is None:
        return None
    if candidate.primary_ability != review.primary_ability:
        return None
    if any(
        mark and mark.primary_ability and mark.primary_ability != candidate.primary_ability
        for mark in (candidate.mastery, review.mastery)
    ):
        return None
    return candidate.primary_ability


async def save_ability(db: AsyncSession, key: AnnotationKey, question: dict, scoring: dict,
                       ability: Ability | None) -> None:
    if ability is None or question.get("kind") == "essay":
        return
    await query(db, """
        INSERT INTO profile_question_abilities
            (owner_id,course_id,course_version,source,source_id,question_id,question_version,
             scoring_digest,question_digest,ability)
        VALUES (:owner_id,:course_id,:course_version,:source,:source_id,:question_id,:question_version,
                :scoring,:question,:ability)
        ON CONFLICT DO NOTHING
    """, **asdict(key), scoring=document_digest(scoring), question=document_digest(question),
        ability=ability)


async def read_ability(db: AsyncSession, key: AnnotationKey, question: dict,
                       scoring: dict) -> Ability | None:
    row = await one(db, f"""
        SELECT ability FROM profile_question_abilities WHERE {_SCOPE}
          AND scoring_digest=:scoring AND question_digest=:question
    """, **asdict(key), scoring=document_digest(scoring), question=document_digest(question))
    return row["ability"] if row else None
