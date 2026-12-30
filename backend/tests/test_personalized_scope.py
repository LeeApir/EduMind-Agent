from uuid import uuid4

import pytest
from test_course_topics import BANKER, STACK, FixedAdapter, candidate, material, user
from test_free_course_api import dbwork, migrate  # noqa: F401

from app.services.course_topics import extract_topics, save_topics
from app.services.free_course_snapshots import SnapshotError
from app.services.generated_classrooms import save_generated_classroom
from app.services.personalized_scope import (
    MODES,
    StartPractice,
    available_topics,
    practice_material,
    select_scope,
)
from app.services.provider_gateway import ProviderGateway


def test_practice_scope_before_quiz_across_two_courses():
    async def run(sessions):
        owner, other = uuid4(), uuid4()
        async with sessions.begin() as db:
            db.add_all([user(owner), user(other)])
        for lessons in (STACK, BANKER):
            course = uuid4()
            async with sessions.begin() as db:
                result = material(course, "课", lessons)
                await save_generated_classroom(db, owner, course, "目标", result)
                work = await practice_material(db, owner, course)
                with pytest.raises(SnapshotError, match="NOT_FOUND"):
                    await practice_material(db, other, course)
                assert not available_topics(work)
                for mode in MODES:
                    req = StartPractice(
                        course_version=work.source.version, mode=mode,
                        accept_course_basics=mode == "weak",
                    )
                    scope = await select_scope(db, owner, course, work, req)
                    assert scope.primary.scenes and scope.primary.name == lessons[0][0]
                with pytest.raises(SnapshotError, match="NOT_READY"):
                    await select_scope(db, owner, course, work, StartPractice(
                        mode="weak", course_version=work.source.version,
                    ))
                seed = FixedAdapter([candidate(*lesson, scene=f"scene-{i}")
                                     for i, lesson in enumerate(lessons, 1)])
                manifest = await extract_topics(work.source, ProviderGateway(seed))
                await save_topics(db, owner, work.source, manifest)
                work = await practice_material(db, owner, course)
                first, second = available_topics(work)
                custom = StartPractice.model_validate({
                    "course_version": work.source.version, "mode": "custom",
                    "topic_id": second.id, "preferences": {"difficulty": "深入推理",
                        "importance": "拓展", "novelty": "条件变式", "breadth": "综合应用"},
                })
                assert (await select_scope(db, owner, course, work, custom)).primary == second
                reset = custom.model_copy(update={"topic_id": None})
                assert (await select_scope(db, owner, course, work, reset)).primary == first
                with pytest.raises(SnapshotError, match="STALE_VERSION"):
                    await select_scope(db, owner, uuid4(), work, custom)
                with pytest.raises(SnapshotError, match="INVALID_INPUT"):
                    await select_scope(db, owner, course, work,
                                       custom.model_copy(update={"topic_id": "other-topic"}))

    dbwork(run)
