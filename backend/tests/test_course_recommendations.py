"""Approved two-course examples and standalone owner-scoped ADR0082 API."""

import json
from collections import defaultdict
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from catalog_fixtures import approval_fixture, package_fixture
from fastapi import FastAPI
from test_accounts import client as auth_client
from test_accounts import guest
from test_basic_quiz_answers import paper  # noqa: F401
from test_basic_quiz_api import browsers  # noqa: F401
from test_course_analysis import browser, read
from test_course_topics import STACK as STACK_LESSONS
from test_course_topics import material
from test_free_course_api import dbwork, migrate  # noqa: F401
from test_mistake_book import revoked_course
from test_quiz_followup_variant import review_for

from app.api.course_recommendations import RecommendationSources, router
from app.services.catalog_package import validate_package
from app.services.catalog_publication import publish_catalog, revoke_catalog
from app.services.course_extensions import (
    CourseBinding,
    ExistingCourse,
    Extension,
    choose_extension,
)
from app.services.course_recommendations import (
    AdviceFact,
    AttemptRef,
    EvaluationRead,
    ReviewedClaim,
    ReviewedEvaluation,
    TargetEvidence,
    select_advice,
)
from app.services.course_step_store import query
from app.services.course_topics import TopicSource, TopicWork, read_topic_work
from app.services.free_course_snapshots import SnapshotError
from app.services.generated_classrooms import save_generated_classroom

FIXTURE = json.loads((
    Path(__file__).parents[2] / "docs/api/course-recommendation.examples.json"
).read_text())
OWNER, STACK, BANKER = (UUID(int=i) for i in range(1, 4))
NOW = datetime(2026, 12, 27, tzinfo=UTC)
COURSES = {"banker": BANKER, "stack": STACK}


def reference(name):
    record = FIXTURE["evidence"][name]["ref"]
    return AttemptRef(COURSES[record["course_id"]], str(record["course_version"]),
                      record["source"], record["attempt_id"])


@pytest.mark.parametrize(
    "case", [case for case in FIXTURE["advice_cases"] if case.get("course_readable", True)],
    ids=lambda case: case["id"],
)
def test_approved_advice_cases(case):
    course = COURSES[case["course"]]
    work = TopicWork(TopicSource(course, "1", "", {}, None), None)
    facts, targets, omissions = [], defaultdict(list), defaultdict(list)
    for index, key in enumerate(case["available"], 1):
        record = FIXTURE["evidence"][key]
        ref = reference(key)
        answer = record["answer"] or {}
        facts.append(AdviceFact(ref, NOW + timedelta(seconds=index), index, {
            "question": {"kind": "fill"}, "result": record["result"],
            "response": answer.get("selected", "作答"), "reference": answer.get("expected", "答案"),
        }, review_only=record["role"] in ("assisted", "equivalent", "redo")))
        if record["role"] == "counted" and (ref.course_id, ref.course_version) == (course, "1"):
            target = record["target"]
            targets[target].append((ref.key, record["result"]))
            if record["detail"] == "scored_step":
                omissions[target].append((ref.key, "试分配后的安全性检查"))

    raw = case["evaluation"]
    evaluation = None
    if raw is not None and raw["reviewed"]:
        evaluation = ReviewedEvaluation(
            raw["id"], OWNER, COURSES[raw["course"]], str(raw["version"]), raw["snapshot"],
            (ReviewedClaim(raw["claim"], tuple(reference(key) for key in raw["refs"])),),
        )
    expected = case["expected"]
    evidence = [
        TargetEvidence("topic", target, "安全性判断", "initial", tuple(items), True,
                       tuple(omissions[target])) for target, items in targets.items()
    ]
    evaluation_read = EvaluationRead(case["current_snapshot"], evaluation)
    result = select_advice(OWNER, work, facts, evidence, evaluation_read)
    assert result["refs"] == [reference(key).public() for key in expected["refs"]]
    assert result["evaluation_id"] == expected["evaluation_id"]
    assert ("遗漏了" in result["summary"]) == expected["claim_same_omitted_step"]
    if expected["action"] == "none":
        assert result["next_step"] is None
        assert "待评估" in result["summary"]
    else:
        assert result["next_step"]["kind"] == expected["action"]
        if expected["action"] == "targeted_practice":
            deferred = select_advice(
                OWNER, work, facts, evidence, evaluation_read, practice_available=False,
            )
            assert deferred["next_step"]["kind"] == "open_original"
            assert deferred["refs"] == result["refs"]


@pytest.mark.parametrize(
    "case", [case for case in FIXTURE["choice_cases"] if case["action"] in
             ("review", "confirm_choice") and not case["expected"].get("requires_fresh_choice")],
    ids=lambda case: case["id"],
)
def test_approved_extension_choices(case):
    definition = FIXTURE["extensions"][case["extension_key"]]
    ids = {match["id"]: UUID(int=index) for index, match in enumerate(case["matches"], 1)}
    available = []
    for match in case["matches"]:
        if not match["readable"] or not match["exact"]:
            continue
        binding = CourseBinding(ids[match["id"]], "1", match["kind"])
        position = match["position"]
        timestamp = datetime.fromisoformat(position["accepted_at"]) if position else None
        available.append(ExistingCourse(binding, position, timestamp))
    extension = Extension(COURSES[definition["course"]], "1", "topic", "target",
                          case["extension_key"], "comparison", definition["title"], "目标",
                          definition["relation"], definition["outcome"])
    result = choose_extension(extension, available, generation_enabled=case["generation_enabled"])
    expected = case["expected"]
    assert result["kind"] == expected["kind"]
    if "id" in expected:
        assert result["target"]["course_id"] == str(ids[expected["id"]])
    else:
        assert "target" not in result


@pytest.mark.parametrize("paper", ["stack", "banker"], indirect=True)
def test_owner_api_existing_course_position_and_revocation(paper, monkeypatch):  # noqa: F811
    actor, other, _, _, _, body, _ = paper
    course = UUID(body["course_id"])
    owner = UUID(actor.get("/api/auth/session").json()["user"]["id"])
    version = body["course_version"]
    path = f"/api/courses/{course}/analysis"
    params = {"course_version": version}
    site = FastAPI()
    site.include_router(router)
    client = browser(site, actor)
    monkeypatch.setenv("EDUMIND_PRODUCT_MODE", "dynamic")
    monkeypatch.setenv("EDUMIND_OM_GENERATION_DEV", "1")
    read(browser(site), path + "/recommendations", params=params, status=401, code="UNAUTHORIZED")
    with auth_client() as visitor:
        guest(visitor)
        read(browser(site, visitor), path + "/recommendations", params=params,
             status=403, code="LOGIN_REQUIRED")
    read(browser(site, other), path + "/recommendations", params=params,
         status=404, code="NOT_FOUND")
    read(client, path + "/recommendations", params={"course_version": "f" * 64},
         status=409, code="STALE_VERSION")
    empty = read(client, path + "/recommendations", params=params)
    assert empty["advice"]["refs"] == [] and empty["extensions"] == []
    _, review = review_for(paper)

    existing = uuid4()

    async def seed(sessions):
        async with sessions.begin() as db:
            work = await read_topic_work(db, owner, course)
            term = work.manifest.topics[0]
            await save_generated_classroom(
                db, owner, existing, "拓展课程", material(existing, "拓展课程", STACK_LESSONS),
            )
            candidate = await read_topic_work(db, owner, existing)
            fixed = package_fixture()
            fixed.manifest["package_id"] = "t100-" + uuid4().hex[:20]
            package = validate_package(fixed.payload())
            publication = await publish_catalog(
                db, package, approval=approval_fixture(package), trusted_digest=package.digest,
            )
            return term, candidate.source, publication.id, package.digest

    topic, candidate, release, digest = dbwork(seed)
    shared = CourseBinding(release, digest, "shared", "linked-list-insertion")
    source_binding = CourseBinding(existing, candidate.version, "private")
    spec = Extension(course, version, topic.id, topic.assessment_goal, "review-topic",
                     "comparison", "拓展", "拓展学习目标", "当前目标相关", "比较学习",
                     (shared, source_binding), open_comparison=True)
    advanced = replace(spec, key="advanced-topic", kind="advanced")

    async def evaluation(db, learner, work):
        feedback = next(item for item in review["items"] if item["result"] == "incorrect")
        identifier = f"{review['submission_id']}:{feedback['question']['question_id']}"
        ref = AttemptRef(course, version, "basic_quiz", identifier)
        approved = ReviewedEvaluation("reviewed", learner, course, version, "snapshot",
                                      (ReviewedClaim("single_error", (ref,)),))
        return EvaluationRead("snapshot", approved)

    site.state.course_recommendation_sources = RecommendationSources((spec, advanced), evaluation)
    result = read(client, path + "/recommendations", params=params)
    assert result["advice"]["refs"][0]["attempt_id"].startswith(review["submission_id"] + ":")
    assert result["advice"]["basis"] == "reviewed_evaluation"
    assert result["extensions"] == [{"extension_key": "review-topic", "title": "拓展"}]

    async def evaluation_unavailable(*args):
        raise SnapshotError("UNAVAILABLE")

    site.state.course_recommendation_sources = RecommendationSources(
        (spec, advanced), evaluation_unavailable,
    )
    fallback = read(client, path + "/recommendations", params=params)["advice"]
    assert fallback["basis"] == "verified_facts" and fallback["evaluation_id"] is None
    assert fallback["refs"] == result["advice"]["refs"]
    detail = path + "/extensions/review-topic"
    initial = read(client, detail, params=params)
    assert initial["kind"] == "open_existing"
    assert initial["target"] == source_binding.public()

    async def position(sessions):
        async with sessions.begin() as db:
            first_scene = candidate.classroom["scenes"][0]["id"]
            await query(db, """
                INSERT INTO learning_positions
                  (owner_id,course_id,private_course_id,course_version,kind,revision,locator,
                   accepted_at)
                VALUES (:owner,:course,:course,:version,'classroom',1,
                        jsonb_build_object('kind','classroom','scene',CAST(:scene AS text)),now())
            """, owner=owner, course=existing, version=candidate.version, scene=first_scene)
            return first_scene

    saved_scene = dbwork(position)
    resumed = read(client, detail, params=params)
    assert resumed["kind"] == "resume_existing" and resumed["position"]["scene"] == saved_scene
    async def withdraw_shared(sessions):
        async with sessions.begin() as db:
            await revoke_catalog(db, release)

    with revoked_course(existing):
        fallback = read(client, detail, params=params)
        assert fallback["kind"] == "open_existing" and fallback["target"] == shared.public()
        dbwork(withdraw_shared)
        result = read(client, detail, params=params)
        assert result["kind"] == "propose_generation"
        assert result["goal"] == "拓展学习目标" and "target" not in result
        monkeypatch.setenv("EDUMIND_PRODUCT_MODE", "catalog_only")
        unavailable = read(client, detail, params=params)
        assert unavailable["kind"] == "unavailable" and "goal" not in unavailable
    with revoked_course(course):
        read(client, path + "/recommendations", params=params, status=404, code="NOT_FOUND")
        read(client, detail, params=params, status=404, code="NOT_FOUND")

    async def no_dispatch(sessions):
        async with sessions() as db:
            for table in ("om_course_jobs", "learning_position_leases"):
                result = await query(db, f"SELECT 1 FROM {table} WHERE course_id=:course",
                                     course=existing)
                assert result.first() is None
    dbwork(no_dispatch)
