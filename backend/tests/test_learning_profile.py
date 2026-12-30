"""Exercise authorized profile facts from frozen quizzes and practice in isolated PG."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from test_basic_quiz_answers import paper  # noqa: F401
from test_basic_quiz_api import browsers  # noqa: F401
from test_course_mastery_evidence import _json, _mark
from test_course_topics import BANKER, STACK, material
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_mistake_book import revoked_course
from test_quiz_followup_variant import review_for

from app.services.basic_quiz_drafts import Answer
from app.services.basic_quiz_store import SCORING_RULE_VERSION
from app.services.course_analysis import analysis_work, read_attempt
from app.services.course_mastery import project_mastery
from app.services.course_mastery_evidence import SourceAttempt, normalize_attempt
from app.services.course_step_store import document_digest, one, query
from app.services.free_course_snapshots import SnapshotError
from app.services.generated_classrooms import save_generated_classroom
from app.services.learning_profile import _independent_attempts, read_profile_facts
from app.services.mastery_annotations import AnnotationKey, save_annotations
from app.services.profile_abilities import save_ability
from app.services.personalized_answers import _append, _index_mistake
from app.services.quiz_followup_common import append_attempt, load_original_source

ACTIONS = ("比较可行性", "确定收束条件", "回溯动作", "检验边界", "推导下一步", "验证不变量",
           "识别反例", "组合分支", "恢复初态", "计算末态")


def axis(profile, ability):
    return next(item for item in profile.summary()["dimensions"] if item["ability"] == ability)


def axis_counts(profile, ability):
    current = axis(profile, ability)
    return current["correct_count"], current["evidence_count"], current["plot_value"]


def counts(profile):
    return {key: entry["count"] for key, entry in profile.summary()["behaviors"].items()}


@pytest.mark.parametrize("paper", ["stack", "banker"], indirect=True)
def test_profile_reads_current_owner_facts_and_keeps_axes_independent(paper):  # noqa: F811
    _, _, _, _, _, binding, _ = paper
    _, review = review_for(paper)
    course, sid, pid = map(
        UUID, (binding["course_id"], review["submission_id"], binding["paper_id"]),
    )
    version = binding["course_version"]
    first_item = review["items"][0]
    first_question = first_item["question"]
    original_id = f"{sid}:{first_question['question_id']}"

    async def exercise(sessions):
        async with sessions.begin() as db:
            row = await one(db, """
                SELECT s.owner_id,s.submitted_at,k.items
                FROM basic_quiz_submissions s JOIN basic_quiz_scoring_keys k
                  ON k.paper_id=s.paper_id WHERE s.id=:sid
            """, sid=sid)
            owner, submitted_at = row["owner_id"], row["submitted_at"]
            work = await analysis_work(db, owner, course, designated=None)
            topic = next(t for t in work.manifest.topics if t.id == first_item["topics"][0]["id"])
            ability = "process_tracking" if work.source.goal == "栈" else "logical_reasoning"
            other_ability = "concept_understanding"

            async def profile():
                return await read_profile_facts(db, owner, course, designated=None)

            empty = await profile()
            assert counts(empty) == {"independent": 1, "hint": None, "redo": 0, "topics": 1}
            assert empty.summary()["behaviors"]["hint"]["state"] == "unavailable"
            assert all(item["plot_value"] is None for item in empty.summary()["dimensions"])
            assert empty.independent[0].basis.attempt_id == original_id
            assert empty.independent[0].basis.result == first_item["result"]
            assert empty.independent[0].primary_ability is None
            key = AnnotationKey(owner, course, version, "basic_quiz", pid,
                                first_question["question_id"], first_question["version"])
            await save_ability(db, key, first_question, row["items"][0], ability)
            assert axis_counts(await profile(), ability) == (0, 1, pytest.approx(1 / 3))


            mark = {
                **_mark(topic, "initial"), "primary_ability": ability,
                "scoring_ref": document_digest(first_question),
            }
            await save_annotations(db, AnnotationKey(
                owner, course, version, "basic_quiz", pid,
                first_question["question_id"], first_question["version"],
            ), row["items"][0], [mark])
            mastery_before = await project_mastery(db, owner, work)
            assert axis_counts(await profile(), ability) == (0, 1, pytest.approx(1 / 3))
            assert await project_mastery(db, owner, work) == mastery_before

            async def add(
                label, offset, *, right=True, hint=False, scope_version=version,
                mark_ability=ability, family=None, question_id=None, marked=True,
                mismatch_scoring=False,
            ):
                job, aid = uuid4(), uuid4()
                question_id = question_id or job.hex
                question = {
                    "question_id": question_id, "version": 1, "kind": "fill", "prompt": label,
                }
                scoring = {
                    **row["items"][0], "question_id": question_id, "reference": "1",
                    "topic_ids": [topic.id],
                }
                feedback = {
                    **first_item, "question": question, "response": "1" if right else "2",
                    "reference": "1", "result": "correct" if right else "incorrect",
                }
                await query(db, """
                    INSERT INTO personalized_jobs(id,course_id,owner_id,course_version,scope,
                        question,question_id,question_version,scoring_key,state)
                    VALUES (:job,:course,:owner,:version,'{}',CAST(:question AS jsonb),:qid,1,
                        CAST(:scoring AS jsonb),'submitted')
                """, job=job, course=course, owner=owner, version=scope_version,
                    question=_json(question), qid=question_id, scoring=_json(scoring))
                await query(db, """
                    INSERT INTO personalized_attempts(id,job_id,owner_id,course_id,course_version,
                        question_id,question_version,ordinal,feedback,digest,rule_version,
                        hint_seen,submitted_at)
                    VALUES (:id,:job,:owner,:course,:version,:qid,1,1,CAST(:feedback AS jsonb),
                        :digest,:rule,:hint,:at)
                """, id=aid, job=job, owner=owner, course=course, version=scope_version,
                    qid=question_id, feedback=_json(feedback), digest=document_digest(feedback),
                    rule=SCORING_RULE_VERSION, hint=hint,
                    at=submitted_at + timedelta(seconds=offset))
                if marked:
                    labels = {
                        **_mark(topic, family or label),
                        "primary_ability": mark_ability,
                        "scoring_ref": document_digest({"reviewed_candidate": question}),
                    }
                    await save_annotations(
                        db, AnnotationKey(owner, course, scope_version, "personalized", job,
                                          question_id, 1),
                        {**scoring, "reference": "3"} if mismatch_scoring else scoring,
                        [labels],
                    )
                return aid, job, feedback

            # Arrival order differs from persisted answer order.
            recent = {}
            for i in reversed(range(1, 10)):
                recent[i], _, _ = await add(ACTIONS[i - 1], i, right=i != 8)
            other, _, _ = await add("选择已知定义", 21, mark_ability=other_ability)
            current = await profile()
            assert axis_counts(current, ability) == (8, 10, 3 / 4)
            assert axis_counts(current, other_ability) == (1, 1, pytest.approx(2 / 3))
            assert axis(current, ability)["attempts"][0]["ref"]["attempt_id"] == original_id

            latest, _, _ = await add(ACTIONS[-1], 10)
            await add("同一判定路径", 23, family="initial")
            await add("缺失冻结归因", 24, marked=False)
            await add("早期版标注", 25, scope_version="0" * 64)
            await add("无法核实送达", 26, hint=None)
            no_ability, _, _ = await add("有目标而无能力", 27, mark_ability=None)
            bad_ref, _, _ = await add("冻结评分键不一致", 28, mismatch_scoring=True)
            duplicate_question, _, _ = await add(
                "重复题号的另一入口", 29, question_id=first_question["question_id"],
            )
            hinted, hinted_job, feedback = await add("看到提示后再答", 30, right=False, hint=True)
            await _index_mistake(db, owner, hinted, incorrect=1)
            job = await one(db, "SELECT * FROM personalized_jobs WHERE id=:id", id=hinted_job)
            for ordinal in (2, 3):
                await _append(db, job, feedback, ordinal, job_id=hinted_job)

            original = await load_original_source(
                db, owner_id=owner, course_id=course, submission_id=sid,
                question_id=first_question["question_id"],
            )
            await append_attempt(
                db, source=original, origin="original", kind="redo",
                answer=Answer(question_id=original.question_id, version=original.version,
                              value=first_item["reference"]),
            )

            current = await profile()
            assert counts(current) == {"independent": 14, "hint": None, "redo": 2, "topics": 1}
            assert len(current.redos) == 3
            assert axis_counts(current, ability) == (9, 10, pytest.approx(10 / 12))
            assert axis_counts(current, other_ability) == (1, 1, pytest.approx(2 / 3))
            assert [item["ref"]["attempt_id"] for item in axis(current, ability)["attempts"]] == [
                *[str(recent[i]) for i in range(1, 10)], str(latest),
            ]
            facts = {item.basis.attempt_id: item for item in current.independent}
            assert facts[str(no_ability)].primary_ability is None
            assert str(bad_ref) not in facts
            assert str(duplicate_question) not in facts
            assert str(hinted) not in facts
            assert str(other) in facts
            basis = axis(current, ability)["attempts"][-1]
            assert set(basis) == {"ref", "position", "submitted_at", "result"}
            assert basis["ref"] == (await read_attempt(
                db, owner, work, version, "personalized", str(latest),
            ))["ref"]
            assert current == await profile()

            await query(db, "DELETE FROM personalized_attempts WHERE id=:id", id=latest)
            await query(db, "DELETE FROM personalized_jobs WHERE id=:id", id=hinted_job)
            after = await profile()
            assert axis_counts(after, ability) == (8, 10, 3 / 4)
            assert counts(after) == {"independent": 13, "hint": None, "redo": 1, "topics": 1}
            another = uuid4()
            title, lessons = ("银行家算法", BANKER) if work.source.goal == "栈" else ("栈", STACK)
            await save_generated_classroom(
                db, owner, another, title, material(another, title, lessons),
            )
            separate = await read_profile_facts(db, owner, another, designated=None)
            assert counts(separate) == {"independent": 0, "hint": None, "redo": 0, "topics": 0}
            with pytest.raises(SnapshotError, match="NOT_FOUND"):
                await read_profile_facts(db, uuid4(), course, designated=None)

            async def designated(_db, course_id):
                assert course_id == course
                return version

            with pytest.raises(SnapshotError, match="NOT_FOUND"):
                await read_profile_facts(db, owner, course, designated=designated)
        return owner

    owner = dbwork(exercise)

    async def read_revoked(sessions):
        async with sessions.begin() as db:
            with pytest.raises(SnapshotError, match="NOT_FOUND"):
                await read_profile_facts(db, owner, course, designated=None)

    with revoked_course(course):
        dbwork(read_revoked)


@pytest.mark.parametrize("paper", ["banker"], indirect=True)
def test_multiple_independently_scored_targets_count_once_without_inferred_axis(paper):  # noqa: F811
    _, _, _, _, _, binding, _ = paper

    async def run(sessions):
        async with sessions.begin() as db:
            course = UUID(binding["course_id"])
            row = await one(db, "SELECT user_id FROM free_courses WHERE id=:course", course=course)
            owner = row["user_id"]
            work = await analysis_work(db, owner, course, designated=None)
            first, second = work.manifest.topics
            attempt = SourceAttempt(
                AnnotationKey(owner, course, work.source.version, "interaction", uuid4(), "q", 1),
                "same-operation", "same-operation", datetime(2026, 12, 27, tzinfo=UTC), 1,
                {"question": {"question_id": "q", "version": 1, "kind": "fill", "prompt": "双分项"},
                 "topics": [{"id": first.id}, {"id": second.id}], "response": ["3", "不安全"]},
                {}, True, False,
                {"need": ("correct", "verified-need"), "safe": ("incorrect", "verified-safe")},
            )
            marks = [
                {**_mark(first, "first", part="need"), "primary_ability": "process_tracking"},
                {**_mark(second, "second", part="safe"), "primary_ability": "logical_reasoning"},
            ]
            verified = normalize_attempt(attempt, work.manifest, marks)
            assert [record.part_id for record in verified] == ["need", "safe"]
            (multi,) = _independent_attempts([attempt, attempt], verified)
            assert {fact.topic_id for fact in multi.attributions} == {first.id, second.id}
            assert multi.primary_ability is None and multi.basis.result is None
            (partly_deduped,) = _independent_attempts([attempt], verified[:1])
            assert partly_deduped.primary_ability is None

            single = replace(attempt, part_scores={"need": ("correct", "verified-need")})
            (one_part,) = _independent_attempts(
                [single], normalize_attempt(single, work.manifest, marks[:1]),
            )
            assert one_part.primary_ability == "process_tracking"
            assert one_part.basis.result == "correct"

            second_target_same_part = {
                **marks[1], "part_id": "need", "scoring_ref": "verified-need",
                "primary_ability": "process_tracking",
            }
            (same_score,) = _independent_attempts(
                [single], normalize_attempt(single, work.manifest, [
                    marks[0], second_target_same_part,
                ]),
            )
            assert len(same_score.attributions) == 2
            assert same_score.primary_ability == "process_tracking"

    dbwork(run)
