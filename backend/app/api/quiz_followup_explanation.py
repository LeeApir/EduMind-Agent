"""Per-question explanation routes. The integration task mounts this router."""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.api.quiz_followup_http import (
    Q_PATH,
    Sessions,
    canonical_uuid,
    command_payload,
    error_response,
    response,
)
from app.services.free_course_snapshots import SnapshotError
from app.services.quiz_followup_common import require_eligible, resolve_source
from app.services.quiz_followup_explanation import read_published_explanation
from app.services.quiz_followup_jobs import (
    Generate,
    get_job,
    project_job_status,
    request_generation,
)

router = APIRouter(prefix=Q_PATH, tags=["Quiz follow-up"])


@router.get("/explanation")
@router.post("/explanation", status_code=202)
async def explanation(
    request: Request, course_id: str, submission_id: str, question_id: str, sessions: Sessions
) -> JSONResponse:
    try:
        course = canonical_uuid(course_id)
        submission = canonical_uuid(submission_id)
        async with sessions.begin() as db:
            if request.method == "POST":
                payload = await command_payload(request, Generate, course_id)
                receipt = await request_generation(
                    db,
                    request,
                    course_id=course,
                    submission_id=submission,
                    question_id=question_id,
                    kind="explanation",
                    payload=payload,
                )
                return response(receipt.response, receipt.status)

            source = await resolve_source(
                db, request, course_id=course, submission_id=submission, question_id=question_id
            )
            require_eligible(source, "explanation")
            job = await get_job(db, source, "explanation")
            if job is not None and job["state"] == "ready":
                if job["published_generation"] != job["generation"]:
                    raise SnapshotError("UNAVAILABLE")
                return response(
                    {
                        "state": "ready",
                        "generation": job["generation"],
                        "text": read_published_explanation(job["public_content"]),
                    }
                )
            if job is not None and job["state"] not in ("running", "unknown", "failed"):
                raise SnapshotError("UNAVAILABLE")
            return response(await project_job_status(db, source, "explanation", job))
    except Exception as exc:
        return error_response(exc)
