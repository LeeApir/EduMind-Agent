from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from test_basic_quiz_answers import paper  # noqa: F401
from test_basic_quiz_api import browsers  # noqa: F401
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_quiz_followup_variant import review_for

from app.services.basic_quiz_store import SCORING_RULE_VERSION
from app.services.course_mastery_evidence import (
    SourceAttempt,
    normalize_attempt,
    read_scoped_attempts,
    read_scoped_evidence,
)
from app.services.course_mastery_rules import CourseScope, Level, project_course_mastery
from app.services.course_step_store import document_bytes, document_digest, one, query
from app.services.course_topics import read_topic_work
from app.services.free_course_snapshots import SnapshotError
from app.services.mastery_annotations import AnnotationKey, save_annotations

pytestmark = pytest.mark.parametrize("paper", ["stack", "banker"], indirect=True)


def _mark(topic, family, *, part="whole", novelty="distinct"):
    return {
        "topic_id": topic.id,
        "target_id": topic.assessment_goal,
        "part_id": part,
        "scoring_ref": f"verified-{part}",
        "reviewed_family": family,
        "novelty_check": novelty,
        "review_version": "fixed",
    }


def _json(data):
    return document_bytes(data).decode()


def test_readable_versioned_sources_only_and_cross_source_deduplication(paper):  # noqa: F811
    _, _, _, _, _, body, _ = paper
    _, review = review_for(paper)
    course, version = UUID(body["course_id"]), body["course_version"]
    sid, pid = UUID(review["submission_id"]), UUID(body["paper_id"])
    item = review["items"][0]
    question = item["question"]

    async def run(sessions):
        async with sessions.begin() as db:
            row = await one(
                db,
                """
                SELECT s.owner_id,k.items FROM basic_quiz_submissions s
                JOIN basic_quiz_scoring_keys k ON k.paper_id=s.paper_id WHERE s.id=:sid
            """,
                sid=sid,
            )
            owner = row["owner_id"]
            work = await read_topic_work(db, owner, course)
            assert not await read_scoped_evidence(db, owner, work)
            with pytest.raises(SnapshotError, match="NOT_FOUND"):
                await read_topic_work(db, uuid4(), course)
            topic = next(t for t in work.manifest.topics if t.id == item["topics"][0]["id"])
            scope = CourseScope(str(owner), str(course), version)
            original_mark = _mark(topic, "first")
            original_key = AnnotationKey(
                owner, course, version, "basic_quiz", pid, question["question_id"], 1,
            )
            fallback = await read_scoped_evidence(db, owner, work, include_topic_only=True)
            assert len(fallback) == 1 and fallback[0].fact.target_id is None
            first = next(a for a in await read_scoped_attempts(db, owner, work)
                         if a.key == original_key)
            duplicate = replace(first, attempt_id="z-repeat", position=first.position + 1)
            hinted = replace(first, hint_seen=True, attempt_id="z-hinted")
            outside = replace(first, key=replace(first.key, owner_id=uuid4()))
            assert await read_scoped_evidence(
                db, owner, work, attempts=[duplicate, outside, first, hinted],
                include_topic_only=True,
            ) == fallback
            await save_annotations(
                db,
                original_key,
                row["items"][0],
                [original_mark],
            )

            marked = await read_scoped_evidence(db, owner, work, include_topic_only=True)
            assert len(marked) == 1 and marked[0].fact.target_id == topic.assessment_goal
            attempts = await read_scoped_attempts(db, owner, work)
            tampered = [
                replace(a, scoring={**a.scoring, "unrecognized_digest_field": True})
                if a.key == original_key else a for a in attempts
            ]
            assert not await read_scoped_evidence(
                db, owner, work, attempts=tampered, include_topic_only=True,
            )

            async def add(suffix, prompt, hint_seen, mark):
                job, aid = uuid4(), uuid4()
                qid = f"practice-{suffix}"
                q = {"question_id": qid, "kind": "fill", "version": 1, "prompt": prompt}
                feedback = {
                    **item,
                    "question": q,
                    "response": "1",
                    "reference": "1",
                    "result": "correct",
                    "topics": [item["topics"][0]],
                }
                scoring = {
                    **row["items"][0],
                    "question_id": qid,
                    "reference": "1",
                    "topic_ids": [topic.id],
                }
                await query(
                    db,
                    """
                    INSERT INTO personalized_jobs(id,course_id,owner_id,course_version,scope,
                        question,question_id,question_version,scoring_key,state)
                    VALUES (:job,:course,:owner,:version,'{}',CAST(:q AS jsonb),:qid,1,
                        CAST(:scoring AS jsonb),'submitted')
                """,
                    job=job,
                    course=course,
                    owner=owner,
                    version=version,
                    q=_json(q),
                    qid=qid,
                    scoring=_json(scoring),
                )
                await query(
                    db,
                    """
                    INSERT INTO personalized_attempts(id,job_id,course_id,owner_id,course_version,
                        question_id,question_version,ordinal,feedback,digest,rule_version,hint_seen)
                    VALUES (:id,:job,:course,:owner,:version,:qid,1,1,
                        CAST(:feedback AS jsonb),:digest,:rule,:hint_seen)
                """,
                    id=aid,
                    job=job,
                    course=course,
                    owner=owner,
                    version=version,
                    qid=qid,
                    feedback=_json(feedback),
                    digest=document_digest(feedback),
                    rule=SCORING_RULE_VERSION,
                    hint_seen=hint_seen,
                )
                await save_annotations(
                    db,
                    AnnotationKey(owner, course, version, "personalized", job, qid, 1),
                    scoring,
                    [mark],
                )
                return aid

            core = await add(
                "distinct", "第 1 轮中有多少个进程能进入下一阶段？", False, _mark(topic, "distinct")
            )
            await add(
                "numbers",
                "第 2 轮中有多少个进程能进入下一阶段？",
                False,
                _mark(topic, "different-label"),
            )
            await add("replay", "换情境但同组。请填整数。", False, _mark(topic, "first"))
            await add("seen", "尝试修改计算条件。请填整数。", True, _mark(topic, "seen"))
            await add("unknown", "另一个目标练习。请填整数。", None, _mark(topic, "unknown"))
            await add(
                "unconfirmed",
                "需要核实。请填整数。",
                False,
                _mark(topic, "unknown", novelty="unknown"),
            )
            facts = [record.fact for record in await read_scoped_evidence(db, owner, work)]
            (result,) = project_course_mastery(scope, [(topic.id, [topic.assessment_goal])], facts)
            (target,) = result.targets
            assert (target.level, target.correct_count, target.evidence_count) == (
                Level.INITIAL,
                1,
                2,
            )
            assert [e.source for e in target.evidence] == ["basic_quiz", "personalized"]
            assert target.evidence[-1].attempt_id == str(core)
            already_answered = await add(
                "prior-equivalent",
                "同一解法，另一入口。",
                None,
                _mark(topic, "first", novelty="equivalent"),
            )
            await query(
                db,
                """
                UPDATE personalized_attempts
                SET submitted_at=(SELECT submitted_at FROM basic_quiz_submissions WHERE id=:sid)
                    - interval '1 second'
                WHERE id=:id
            """,
                sid=sid,
                id=already_answered,
            )
            assert all(
                record.fact.source != "basic_quiz"
                for record in await read_scoped_evidence(db, owner, work)
            )
            await query(db, "DELETE FROM personalized_attempts WHERE id=:id", id=core)
            # A different deleted fact cannot survive the next read of the authorized source.
            assert all(
                record.fact.attempt_id != str(core)
                for record in await read_scoped_evidence(db, owner, work)
            )
            assert not await read_scoped_evidence(
                db, owner, replace(work, source=replace(work.source, version="0" * 64))
            )

    dbwork(run)


def test_only_verified_subparts_and_one_per_topic(paper):  # noqa: F811
    _, _, _, _, _, body, _ = paper
    course, version = UUID(body["course_id"]), body["course_version"]

    async def run(sessions):
        async with sessions() as db:
            row = await one(db, "SELECT user_id FROM free_courses WHERE id=:course", course=course)
            work = await read_topic_work(db, row["user_id"], course)
            first, second = work.manifest.topics
            key = AnnotationKey(row["user_id"], course, version, "interaction", uuid4(), "q", 1)
            attempt = SourceAttempt(
                key,
                "op-1",
                "op-1",
                datetime.now(UTC),
                1,
                {
                    "question": {
                        "question_id": "q",
                        "version": 1,
                        "kind": "fill",
                        "prompt": "分项",
                    },
                    "topics": [{"id": first.id}, {"id": second.id}],
                    "response": ["3", "安全"],
                },
                {},
                True,
                False,
                {"need": ("correct", "verified-need"), "safety": ("incorrect", "verified-safety")},
            )
            need, safety = (
                _mark(first, "first", part="need"),
                _mark(second, "second", part="safety"),
            )
            assert [
                e.fact.result for e in normalize_attempt(attempt, work.manifest, [need, safety])
            ] == [
                "correct",
                "incorrect",
            ]
            duplicate = {**need, "part_id": "other"}
            assert [
                e.fact.topic_id
                for e in normalize_attempt(
                    attempt,
                    work.manifest,
                    [need, safety, duplicate],
                )
            ] == [second.id]
            assert not normalize_attempt(
                replace(attempt, part_scores=None), work.manifest, [need, safety]
            )

    dbwork(run)
