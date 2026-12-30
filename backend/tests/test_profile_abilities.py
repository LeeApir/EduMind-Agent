from uuid import UUID

import pytest
from test_basic_quiz_answers import paper  # noqa: F401
from test_basic_quiz_api import browsers  # noqa: F401
from test_basic_quiz_product import product_publication
from test_basic_quiz_worker import FixedQuizGateway, dispatch, grant, publication, passing_item_audit
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_personalized_generation import Fixed
from test_quiz_followup_variant import APPROVED, STACK, http, review_for, surface, url_for  # noqa: F401

from app.services.basic_quiz_store import read_paper, read_quiz_context
from app.services.course_step_store import one
from app.services.profile_abilities import read_ability
from app.services.mastery_annotations import AnnotationKey
from app.services.provider_gateway import ProviderGateway, StructuredResult
from app.services.personalized_worker import dispatch_practice
from app.services.personalized_jobs import new_job, POLICY_ENV
from app.services.personalized_scope import StartPractice, practice_material, select_scope

ABILITY = "process_tracking"


def test_basic_label_independent_of_mastery():
    async def run(sessions):
        owner, course, version = await publication(sessions, automatic=True)
        for stage in ("topics", "questions", "review"):
            await grant(sessions, owner, course, version, stage)
        generator = FixedQuizGateway()
        items = generator.questions["questions"]
        generator.questions = {"questions": [
            {**item, "primary_ability": ABILITY} if i == 0 else item
            for i, item in enumerate(items)
        ]}
        def audit(request):
            data = passing_item_audit(request)
            data["items"][0]["primary_ability"] = ABILITY
            return data

        generator.review_response = audit
        for _ in range(3):
            assert await dispatch(sessions, generator)
        async with sessions() as db:
            context = await read_quiz_context(db, owner, course)
            paper = await read_paper(db, owner, context)
            assert "primary_ability" not in paper.questions[0]
            label = await one(db, "SELECT ability FROM profile_question_abilities WHERE source_id=:id", id=paper.id)
            assert label["ability"] == ABILITY
            scoring = (await one(db, "SELECT items FROM basic_quiz_scoring_keys WHERE paper_id=:id", id=paper.id))["items"][0]
            question = paper.questions[0]
            key = AnnotationKey(owner, course, version, "basic_quiz", paper.id,
                                question["question_id"], question["version"])
            assert await read_ability(db, key, question, scoring) == ABILITY
            assert await read_ability(db, key, question, {**scoring, "reference": "wrong"}) is None

    dbwork(run)


def test_variant_independent_label(paper, http):
    first, _, _, _, _, body, questions = paper
    submission, review = review_for(paper)
    original = questions[0]
    url = url_for(submission, original["question_id"])
    with http(first) as student:
        surface(student, url, body, original, {**STACK, "primary_ability": ABILITY},
                {**APPROVED, "primary_ability": ABILITY})
    async def inspect(sessions):
        async with sessions() as db:
            row = await one(db, "SELECT ability FROM profile_question_abilities WHERE course_id=:id AND source='variant'",
                            id=UUID(body["course_id"]))
            assert row["ability"] == ABILITY
    dbwork(inspect)


def test_personalized_independent_label(browsers, monkeypatch):
    owner, _, _, _ = browsers
    monkeypatch.setenv(POLICY_ENV, '{"generate":{"calls":2,"input_bytes":100000,"tokens":200000},"review":{"calls":2,"input_bytes":100000,"tokens":200000}}')

    class Labeled(Fixed):
        async def generate_structured(self, request):
            result = await super().generate_structured(request)
            value = result.value
            if request.stage == "generate":
                value["primary_ability"] = ABILITY
            else:
                value["items"][0]["primary_ability"] = ABILITY
            return StructuredResult(value, result.model_id, result.usage)

    async def run(sessions):
        course, version, _ = await product_publication(sessions, owner, automatic=False)
        async with sessions.begin() as db:
            work = await practice_material(db, owner, course)
            scope = await select_scope(db, owner, course, work, StartPractice(course_version=version, mode="smart"))
            job = await new_job(db, owner, course, version, scope)
        adapter = Labeled("success")
        for _ in range(2):
            assert await dispatch_practice(sessions, lambda: ProviderGateway(adapter))
        async with sessions() as db:
            row = await one(db, "SELECT ability FROM profile_question_abilities WHERE source_id=:id", id=UUID(job["exercise_id"]))
            assert row["ability"] == ABILITY

    dbwork(run)


@pytest.mark.parametrize("paper", ["stack", "banker"], indirect=True)
def test_historical_ability_labels_keep_original_scoring(paper):
    from app.services.profile_ability_backfill import Labels, apply_history, prepare_history
    from app.services.learning_profile import read_profile_facts
    from app.services.free_course_snapshots import SnapshotError

    _, _, _, _, _, binding, _ = paper
    _, review = review_for(paper)
    course, sid = UUID(binding["course_id"]), UUID(review["submission_id"])
    version = binding["course_version"]

    async def run(sessions):
        async with sessions.begin() as db:
            owner = (await one(db, "SELECT owner_id FROM basic_quiz_submissions WHERE id=:id", id=sid))["owner_id"]
            before = await one(db, "SELECT review,review_digest FROM basic_quiz_submissions WHERE id=:id", id=sid)
            batch = await prepare_history(db, owner, course, version)
            assert len(batch.attempts) == 1
            assert set(batch.payload()[0]) == {"number", "prompt", "options", "reference", "scoring_explanation"}
            assert batch.request().stage == "profile_ability_classify"
            proposed = Labels.model_validate({"batch_digest": batch.digest(), "items": [{"number": 1, "primary_ability": ABILITY}]})
            rejected = Labels.model_validate({"batch_digest": batch.digest(), "items": [{"number": 1, "primary_ability": None}]})
            assert batch.request(proposed).stage == "profile_ability_review"
            with pytest.raises(SnapshotError, match="STALE_VERSION"):
                await apply_history(db, batch, proposed, proposed.model_copy(update={"batch_digest": "0" * 64}))
            assert await apply_history(db, batch, proposed, rejected) == 0
            assert await apply_history(db, batch, proposed, proposed) == 1
            assert await apply_history(db, batch, proposed, proposed) == 0
            assert not (await prepare_history(db, owner, course, version)).attempts
            assert await one(db, "SELECT review,review_digest FROM basic_quiz_submissions WHERE id=:id", id=sid) == before
            profile = await read_profile_facts(db, owner, course, designated=None)
            assert profile.independent[0].primary_ability == ABILITY
            with pytest.raises(SnapshotError, match="STALE_VERSION"):
                await prepare_history(db, owner, course, "0" * 64)

    dbwork(run)
