"""Protocol-only fixtures exercise both branch versions without any worker."""

from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from test_course_generation_jobs import account
from test_free_course_api import database_url, dbwork, migrate  # noqa: F401

from app.main import app
from app.models.course_generation_job import CourseGenerationJob
from app.services.course_step_store import document_digest, query

BASE = "/api/om-course-jobs"
V2 = {"X-Course-Protocol": "2"}


def test_negotiation_and_original_revision_replay(monkeypatch):
    monkeypatch.setenv("EDUMIND_DATABASE_URL", database_url())
    monkeypatch.setenv("EDUMIND_PRODUCT_MODE", "dynamic")
    monkeypatch.setenv("EDUMIND_OM_GENERATION_DEV", "1")
    client = TestClient(app, base_url="https://testserver")
    auth = account(client)
    owner = UUID(client.get("/api/auth/me").json()["id"])
    course, split = uuid4(), uuid4()
    key = str(uuid4())

    async def seed(sessions):
        async with sessions.begin() as db:
            full = CourseGenerationJob(
                user_id=owner,
                course_id=course,
                idempotency_key="v2",
                goal="队列重试",
                state="failed",
                stage="scene-actions",
                failure_code="ARTIFACT_REJECTED",
                scheduler_version=2,
                class_policy="step",
                class_rev=45,
                progress={"calls_used": 28, "resume_blocker": None},
            )
            handout = CourseGenerationJob(
                user_id=owner,
                course_id=split,
                idempotency_key="split",
                goal="阅读讲义",
                state="failed",
                failure_code="INTERRUPTED",
                handout_scheduler_version=2,
                handout_policy="step",
                handout_rev=9,
                progress={
                    "handout": {
                        "status": "failed",
                        "error": "DRAFT_STRUCTURE",
                        "calls": 2,
                        "retry_allowed": True,
                    }
                },
            )
            db.add_all([full, handout])
            await db.flush()
            for job, operation, revision in (
                (full, "resume", 44),
                (handout, "handout_retry", 7),
            ):
                await query(
                    db,
                    """
                    INSERT INTO om_run_commands
                        (owner_id,job_id,operation,key_digest,params_digest,request_revision,receipt)
                    VALUES (:owner,:job,:op,:key,:params,:rev,'{}')
                """,
                    owner=owner,
                    job=job.id,
                    op=operation,
                    key=document_digest(key),
                    params=document_digest({"revision": revision}),
                    rev=revision,
                )

    dbwork(seed)
    for path in (BASE, f"{BASE}/{course}", f"{BASE}/{course}/classroom", f"{BASE}/{split}/handout"):
        result = client.get(path)
        assert result.status_code == 409 and result.json()["code"] == "CLIENT_UPGRADE_REQUIRED"
        assert result.headers["Vary"] == "X-Course-Protocol"
        assert result.headers["Cache-Control"] == "no-store"
    listing = client.get(BASE, headers=V2)
    assert {r["scheduler_version"] for r in listing.json()} == {1, 2}
    old = client.get(f"{BASE}/{split}").json()
    assert old["scheduler_version"] == 1 and old["progress"] is None
    latest = client.get(f"{BASE}/{course}/classroom", headers=V2).json()["job"]
    assert latest["revision"] == 45 and latest["budget"] is None
    assert latest["progress"]["calls_used"] == 28 and latest["progress"]["call_limit"] is None
    assert latest["resume_available"]
    handout = client.get(f"{BASE}/{split}/handout", headers=V2).json()
    assert handout["revision"] == 9 and handout["calls_used"] == 2 and handout["retry_available"]
    for path, prior, current in (
        (f"{BASE}/{course}/resume", 44, 45),
        (f"{BASE}/{split}/handout/retry", 7, 9),
    ):
        headers = {**auth, **V2, "Idempotency-Key": key}
        for _ in range(2):
            result = client.post(path, headers={**headers, "X-Course-Revision": str(prior)})
            assert result.status_code == 200 and result.json()["revision"] == current
        result = client.post(path, headers={**headers, "X-Course-Revision": str(current)})
        assert result.status_code == 409 and result.json()["code"] == "IDEMPOTENCY_CONFLICT"
        result = client.post(
            path,
            headers={
                **headers,
                "Idempotency-Key": str(uuid4()),
                "X-Course-Revision": str(prior),
            },
        )
        assert result.status_code == 409 and result.json()["code"] == "COURSE_REVISION_CONFLICT"
    schema = client.get("/openapi.json").json()
    parameters = schema["paths"][BASE + "/{course_id}/resume"]["post"]["parameters"]
    assert {"X-Course-Protocol", "X-Course-Revision"} <= {item["name"] for item in parameters}
