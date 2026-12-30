"""Exercise topic extraction with fixed provider responses and published classroom rows."""

import asyncio
import json
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy import func, select, update
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_generated_classrooms import artifact

from app.models.auth import User
from app.models.course_generation_job import CourseGenerationJob
from app.models.free_course import FreeCourse
from app.services.course_topic_publication import topic_manifests
from app.services.course_topics import extract_topics, read_topic_work, save_topics
from app.services.free_course_snapshots import SnapshotError
from app.services.generated_classrooms import admit_generated_classroom, save_generated_classroom
from app.services.provider_gateway import ProviderGateway, StructuredResult


class FixedAdapter:
    def __init__(self, topics):
        self.topics = topics
        self.calls = []

    async def generate_structured(self, request):
        self.calls.append(json.loads(request.prompt.messages[-1].content))
        assert request.stage == "topics"
        return StructuredResult({"topics": self.topics}, "fixed-topics")


def user(owner, *, guest=False):
    if guest:
        return User(id=owner, kind="guest", is_guest=True)
    return User(
        id=owner,
        kind="account",
        is_guest=False,
        identifier=str(owner),
        identifier_key=f"user:{owner}",
        password_hash="fixture",
    )


def material(course, title, lessons):
    result = artifact(course, title)
    result.pop("scene")
    result["outlines"], result["scenes"] = [], []
    for order, (name, speech) in enumerate(lessons, 1):
        scene = artifact(course, name)["scene"]
        scene.update(id=f"scene-{order}", outlineId=f"outline-{order}", order=order)
        scene["actions"][-1]["text"] = speech
        result["scenes"].append(scene)
        result["outlines"].append(
            {"id": scene["outlineId"], "type": "slide", "title": name, "order": order}
        )
    return result


def draft(lessons):
    return {
        "version": "edumind.course-handout.v1",
        "core": [
            {"title": name, "paragraphs": [speech], "outlineIds": [f"outline-{i}"]}
            for i, (name, speech) in enumerate(lessons, 1)
        ],
        "summary": lessons[0][1],
        "cases": [],
        "reflection": {"question": "如何解释这个过程？", "hint": "看课堂", "analysis": "固定讲义"},
        "reading": [],
    }


def candidate(name, speech, *, scene="scene-1", importance="核心"):
    return {
        "name": name,
        "summary": speech,
        "assessment_goal": f"追踪{name}的步骤",
        "importance": importance,
        "scenes": [{"scene_id": scene, "quote": speech}],
        "handout_sections": [1, 2, 999],
    }


BANKER = [
    ("剩余需求", "剩余需求等于最大需求减去已分配量。"),
    ("安全序列", "完成进程后把已分配资源归还给工作向量。"),
]
STACK = [
    ("栈的进出顺序", "最后入栈的元素最先出栈。"),
    ("栈顶下标", "弹出元素后更新栈顶下标。"),
]


@pytest.mark.parametrize(
    "title,lessons,handout_status,historical",
    [
        ("银行家算法", BANKER, "ready", False),
        ("栈", STACK, "failed", False),
        ("栈", STACK, "running", False),
        ("栈", STACK, None, True),
        ("栈", STACK, "invalid", False),
    ],
)
def test_extract_from_published_material(title, lessons, handout_status, historical):
    async def run(sessions):
        owner, course = uuid4(), uuid4()
        goal = f"能够解释{title}"
        result = material(course, title, lessons)
        valid = candidate(*lessons[0])
        # Real ID with another scene's quote, plus a scene ID that does not exist.
        valid["scenes"] += [
            {"scene_id": "scene-2", "quote": lessons[0][1]},
            {"scene_id": "invented", "quote": lessons[0][1]},
        ]
        unrelated = candidate("无依据的结论", "这一段从未出现在课堂中。", importance="拓展")
        adapter = FixedAdapter([valid, candidate(*lessons[1], scene="scene-2"), unrelated])
        async with sessions.begin() as db:
            db.add(user(owner))
            await db.flush()
            if historical:
                db.add(
                    FreeCourse(
                        id=course,
                        user_id=owner,
                        original_goal=goal,
                        generated_classroom=admit_generated_classroom(course, result),
                    )
                )
            else:
                await save_generated_classroom(db, owner, course, goal, result)
                await save_generated_classroom(db, owner, course, goal, result)
                branch = {"status": handout_status, "draft": draft(lessons)}
                if handout_status == "invalid":
                    branch = {"status": "ready", "draft": {"core": []}}
                db.add(
                    CourseGenerationJob(
                        id=uuid4(),
                        user_id=owner,
                        course_id=course,
                        published_course_id=course,
                        idempotency_key=str(course),
                        state="succeeded",
                        goal=goal,
                        progress={"handout": branch},
                    )
                )

        def records():
            return (
                select(func.count())
                .select_from(topic_manifests)
                .where(topic_manifests.c.course_id == course)
            )

        async with sessions() as db:
            assert await db.scalar(records()) == (0 if historical else 1)
            work = await read_topic_work(db, owner, course)
        assert work.manifest is None
        manifest = await extract_topics(work.source, ProviderGateway(adapter))
        assert adapter.calls[0]["goal"] == goal
        assert adapter.calls[0]["scenes"][0]["content"]["canvas"]["elements"]
        assert adapter.calls[0]["scenes"][0]["narration"] == [lessons[0][1]]
        assert [topic.name for topic in manifest.topics] == [lesson[0] for lesson in lessons]
        assert [ref.scene_id for ref in manifest.topics[0].scenes] == ["scene-1"]
        assert manifest.topics[0].assessment_goal == f"追踪{lessons[0][0]}的步骤"
        has_handout = handout_status == "ready"
        assert [t.handout_sections for t in manifest.topics] == (
            [[1], [2]] if has_handout else [[], []]
        )
        assert (
            bool(manifest.handout_digest)
            == bool(adapter.calls[0]["handout_sections"])
            == has_handout
        )

        # Two deliveries of the same result may race. Only one checkpoint is stored.
        async def save():
            async with sessions.begin() as db:
                return await save_topics(db, owner, work.source, manifest)

        assert await asyncio.gather(save(), save()) == [manifest, manifest]
        if not historical:
            async with sessions.begin() as db:
                await db.execute(
                    update(CourseGenerationJob)
                    .where(CourseGenerationJob.course_id == course)
                    .values(progress={"handout": {"status": "ready", "draft": draft(lessons)}})
                )
        async with sessions() as db:
            replay = await read_topic_work(db, owner, course)
            assert replay.manifest == manifest
            assert replay.source.version == work.source.version
            assert await db.scalar(records()) == 1
        assert len(adapter.calls) == 1

    dbwork(run)


def test_incomplete_missing_and_unauthorized_material_has_no_work():
    async def run(sessions):
        owner, other, guest, incomplete, legacy, broken, rolled_back = [uuid4() for _ in range(7)]
        async with sessions.begin() as db:
            db.add_all([user(owner), user(other), user(guest, guest=True)])
            await db.flush()
            await save_generated_classroom(db, guest, legacy, "旧课", artifact(legacy, "旧课"))
            partial = admit_generated_classroom(broken, material(broken, "栈", STACK))
            partial["scenes"].pop()
            db.add(
                FreeCourse(
                    id=broken, user_id=owner, original_goal="栈", generated_classroom=partial
                )
            )
        async with sessions() as db:
            await save_generated_classroom(
                db, owner, rolled_back, "栈", material(rolled_back, "栈", STACK)
            )
            await db.rollback()
        async with sessions() as db:
            db.add(
                CourseGenerationJob(
                    id=uuid4(),
                    user_id=owner,
                    course_id=incomplete,
                    idempotency_key=str(incomplete),
                    goal="生成中",
                    state="queued",
                )
            )
            await db.flush()
            for actor, course, code in [
                (owner, incomplete, "INCOMPLETE_CLASSROOM"),
                (owner, broken, "CLASSROOM_MATERIAL_UNAVAILABLE"),
                (guest, legacy, "NOT_FOUND"),
                (other, incomplete, "NOT_FOUND"),
                (owner, rolled_back, "NOT_FOUND"),
            ]:
                with pytest.raises(SnapshotError, match=code):
                    await read_topic_work(db, actor, course)
            assert (
                await db.scalar(
                    select(topic_manifests.c.course_id).where(
                        topic_manifests.c.course_id.in_([incomplete, legacy, broken, rolled_back])
                    )
                )
                is None
            )

    dbwork(run)


def test_reject_unanchored_core_malformed_and_mismatched_version():
    async def run(sessions):
        owner, course = uuid4(), uuid4()
        async with sessions.begin() as db:
            db.add(user(owner))
            await db.flush()
            await save_generated_classroom(db, owner, course, "栈", material(course, "栈", STACK))
        async with sessions() as db:
            source = (await read_topic_work(db, owner, course)).source
        weak = candidate(*STACK[0], importance="重点")
        malformed = deepcopy(weak)
        malformed["handout_sections"] = ["1"]
        for topics, code in [
            ([candidate("虚构知识点", "讲稿没有这句话。"), weak], "NO_GROUNDED_CORE_TOPIC"),
            ([malformed], "INVALID_COURSE_TOPICS"),
            ([candidate(*STACK[0]), candidate(*STACK[0])], "INVALID_COURSE_TOPICS"),
        ]:
            with pytest.raises(SnapshotError, match=code):
                await extract_topics(source, ProviderGateway(FixedAdapter(topics)))
        manifest = await extract_topics(
            source, ProviderGateway(FixedAdapter([candidate(*STACK[0])]))
        )
        async with sessions.begin() as db:
            with pytest.raises(SnapshotError, match="STALE_COURSE_VERSION"):
                await save_topics(
                    db, owner, source, manifest.model_copy(update={"course_version": "old"})
                )
            assert (
                await db.scalar(
                    select(topic_manifests.c.manifest).where(topic_manifests.c.course_id == course)
                )
                is None
            )

    dbwork(run)
