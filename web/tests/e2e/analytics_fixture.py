"""Isolated fourth-batch inputs for the existing learning_analytics browser check."""

from datetime import datetime
from uuid import UUID, uuid4


def policy():
    from app.services.learning_evaluation_policy import EvaluationLimit, EvaluationPolicy
    from os import environ

    stage = EvaluationLimit(input_bytes=12000, tokens=18000, cost_micros=100)
    return EvaluationPolicy(
        approved_at=datetime.fromisoformat(environ["ANALYTICS_APPROVED_AT"]),
        provider="fixed", model="fixed", draft=stage, review=stage,
        account_daily_micros=10000, account_monthly_micros=20000,
        instance_daily_micros=30000, instance_monthly_micros=60000,
    )


def configure(app, gateway):
    from app.api.course_recommendations import RecommendationSources
    from app.services.course_extensions import CourseBinding, Extension
    from app.services.course_topic_publication import course_version
    from app.services.evaluation_result import reviewed_evaluation
    from app.services.evaluation_worker import EvaluationGateway
    from app.services.generated_classrooms import admit_generated_classroom
    from app.services.profile_runtime import EvaluationRuntime
    from test_course_topics import BANKER, STACK, material

    app.state.evaluation_runtime = EvaluationRuntime(policy(), EvaluationGateway(
        "fixed", "fixed", gateway,
    ))

    def binding(title, lessons):
        course = course_id(title)
        artifact = admit_generated_classroom(course, material(course, title, lessons))
        return CourseBinding(course, course_version(course, title, artifact), "private")

    stack = binding("栈", STACK)
    banker = binding("银行家算法", BANKER)
    # Isolated reviewed anchors, bound to the exact fixture publications.
    mappings = (
        Extension(
            stack.course_id, stack.course_version, "topic-1", "追踪栈的进出顺序的步骤",
            "stack-comparison", "comparison", "数组栈与链式栈", "比较数组栈与链式栈的实现",
            "两种实现都遵循后进先出。", "比较入栈和出栈的存储变化。", open_comparison=True,
        ),
        Extension(
            banker.course_id, banker.course_version, "topic-1", "追踪剩余需求的步骤",
            "banker-prerequisite", "prerequisite", "栈与状态回退", "用栈保留试分配前的状态",
            "用栈保存试分配前的状态。", "学习按相反顺序撤销修改。", (stack,),
        ),
    )
    app.state.course_recommendation_sources = RecommendationSources(mappings, reviewed_evaluation)


def course_id(title):
    from os import environ

    return UUID(environ["ANALYTICS_BANKER" if title == "银行家算法" else "ANALYTICS_STACK"])


def evaluate(data):
    if "draft" in data:
        return {"passed": True, "digest": data["digest"]}
    items = data["items"]
    assert all(set(i) == {"number", "correct", "primary_ability"} for i in items)
    claims = [
        {"kind": "bounded_strength" if i["correct"] else "single_error", "numbers": [i["number"]]}
        for i in items
    ]
    return {
        "summary": claims[:1],
        "strengths": [c for c in claims if c["kind"] == "bounded_strength"][:2],
        "next_steps": [c for c in claims if c["kind"] == "single_error"][:2],
    }


def prepare(owner, course, banker):
    from app.services.course_step_store import one, query
    from app.services.course_topics import read_topic_work
    from app.services.mastery_annotations import AnnotationKey, save_annotations
    from quiz_followup_smoke import background_dbwork
    from test_course_mastery_evidence import _mark

    async def seed(sessions):
        async with sessions.begin() as db:
            await query(db, """
                INSERT INTO profile_evaluation_consents (id,owner_id,policy_digest,expires_at)
                VALUES (:id,:owner,:policy,clock_timestamp()+interval '1 hour')
                ON CONFLICT DO NOTHING
            """, id=uuid4(), owner=owner, policy=policy().binding())
            work = await read_topic_work(db, owner, course)
            paper = await one(db, """
                SELECT p.id,p.questions,k.items FROM basic_quiz_papers p
                JOIN basic_quiz_scoring_keys k ON k.paper_id=p.id WHERE p.course_id=:course
            """, course=course)
            index = 1 if banker else 0
            question = paper["questions"][index]
            scoring = paper["items"][index]
            topic = next(t for t in work.manifest.topics if t.id == scoring["topic_ids"][0])
            await save_annotations(db, AnnotationKey(
                owner, course, work.source.version, "basic_quiz", paper["id"],
                question["question_id"], question["version"],
            ), scoring, [{**_mark(topic, "fixture-family"), "primary_ability": (
                "logical_reasoning" if banker else "process_tracking"
            )}])

    background_dbwork(seed)
