"""Variant routes keyed by the submitted original question."""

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
from app.services.quiz_followup_jobs import Generate, request_generation
from app.services.quiz_followup_variant import VariantAnswer, answer_variant, read_variant

router = APIRouter(prefix=Q_PATH, tags=["Quiz follow-up"])


@router.get("/variant")
@router.post("/variant", status_code=202)
async def variant(
    request: Request, course_id: str, submission_id: str, question_id: str, sessions: Sessions
) -> JSONResponse:
    try:
        course = canonical_uuid(course_id)
        submission = canonical_uuid(submission_id)
        async with sessions.begin() as db:
            if request.method == "GET":
                return response(
                    await read_variant(
                        db,
                        request,
                        course_id=course,
                        submission_id=submission,
                        question_id=question_id,
                    )
                )
            payload = await command_payload(request, Generate, course_id)
            receipt = await request_generation(
                db,
                request,
                course_id=course,
                submission_id=submission,
                question_id=question_id,
                kind="variant",
                payload=payload,
            )
            return response(receipt.response, receipt.status)
    except Exception as exc:
        return error_response(exc)


@router.post("/variant/answer")
async def answer(
    request: Request, course_id: str, submission_id: str, question_id: str, sessions: Sessions
) -> JSONResponse:
    try:
        course = canonical_uuid(course_id)
        submission = canonical_uuid(submission_id)
        async with sessions.begin() as db:
            payload = await command_payload(request, VariantAnswer, course_id)
            receipt = await answer_variant(
                db,
                request,
                course_id=course,
                submission_id=submission,
                question_id=question_id,
                payload=payload,
            )
            return response(receipt.response, receipt.status)
    except Exception as exc:
        return error_response(exc)
