from uuid import uuid4

from test_basic_quiz_answers import paper  # noqa: F401
from test_basic_quiz_api import browsers  # noqa: F401
from test_free_course_api import dbwork
from test_quiz_followup_common import alembic, submitted

from app.services.course_step_store import one, query
from app.services.mastery_annotations import AnnotationKey, read_annotations, save_annotations


def test_single_head_roundtrip_and_preserves_legacy_data(paper):  # noqa: F811
    prior = "0070_followup_repair_revision"
    assert alembic("downgrade", prior).returncode == 0
    _, _, submission, question, _ = submitted(paper)

    async def snapshot(sessions):
        async with sessions() as db:
            return dict(await one(db, """
                SELECT s.review,s.review_digest,d.answers,p.questions,k.items,s.owner_id,
                       p.course_id,p.course_version,
                       (SELECT count(*) FROM mistake_entries WHERE submission_id=s.id) AS mistakes
                FROM basic_quiz_submissions s JOIN basic_quiz_papers p ON p.id=s.paper_id
                JOIN basic_quiz_drafts d ON d.paper_id=p.id
                JOIN basic_quiz_scoring_keys k ON k.paper_id=p.id WHERE s.id=:submission
            """, submission=submission))

    before = dbwork(snapshot)
    assert before["mistakes"] == 1
    assert alembic("upgrade", "head").returncode == 0
    assert dbwork(snapshot) == before

    async def verify(sessions):
        async with sessions.begin() as db:
            revision = await one(db, "SELECT version_num FROM alembic_version")
            assert revision["version_num"] == "0071_personalized_practice"
            key = AnnotationKey(
                before["owner_id"], before["course_id"], before["course_version"],
                "basic_quiz", submission, question["question_id"], question["version"],
            )
            assert await read_annotations(db, key, before["items"]) == []
            attributions = [{"part_id": "whole", "target_id": "pop-order"}]
            await save_annotations(db, key, before["items"], attributions)
            await save_annotations(db, key, before["items"], attributions)
            assert await read_annotations(db, key, before["items"]) == attributions
            assert await read_annotations(db, key, []) == []
            await query(db, """
                INSERT INTO personalized_jobs(id,owner_id,course_id,course_version,scope)
                VALUES (:id,:owner,:course,:version,'{}')
            """, id=uuid4(), owner=before["owner_id"], course=before["course_id"],
                version=before["course_version"])

    dbwork(verify)
    refused = alembic("downgrade", prior)
    assert refused.returncode != 0 and "prevents downgrade" in refused.stderr
    assert dbwork(snapshot) == before
