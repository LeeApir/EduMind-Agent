"""Read authorized ADR0082 course recommendations and extension choices."""

import re
from dataclasses import dataclass

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from app.api.course_analysis import _FAILURES, _account, _params
from app.api.personalized_practice import designated
from app.api.quiz_followup_http import Sessions, canonical_uuid, error_response, response
from app.core.product_mode import course_generation_enabled
from app.services.course_analysis import analysis_work
from app.services.course_extensions import Extension, eligible_extensions, read_extension_choice
from app.services.course_recommendations import EvaluationReader, read_advice_facts, select_advice
from app.services.free_course_snapshots import SnapshotError
from app.services.personalized_jobs import policy as practice_policy

router = APIRouter(prefix="/api/courses/{course_id}/analysis", tags=["Course analysis"])


@dataclass(frozen=True, slots=True)
class RecommendationSources:
    """T103 supplies the approved seed mappings and A's authorized evaluation adapter."""

    mappings: tuple[Extension, ...] = ()
    evaluation: EvaluationReader | None = None


async def _read(
    request: Request, course_id: str, sessions: Sessions, extension_key: str | None = None,
) -> JSONResponse:
    try:
        async with sessions.begin() as db:
            current = await _account(db, request)
            owner = current.user.id
            version = _params(request, {"course_version"}).get("course_version", "")
            if not re.fullmatch(r"[0-9a-f]{64}", version):
                raise SnapshotError("INVALID_INPUT")
            if extension_key is not None and not re.fullmatch(r"[a-z0-9-]{1,80}", extension_key):
                raise SnapshotError("NOT_FOUND")
            test_course = designated(request)
            course = canonical_uuid(course_id)
            work = await analysis_work(db, owner, course, designated=test_course,
                                       include_handout=extension_key is None)
            if work.source.version != version:
                raise SnapshotError("STALE_VERSION")
            feeds = getattr(
                request.app.state, "course_recommendation_sources", RecommendationSources(),
            )
            facts, targets = await read_advice_facts(db, owner, work)
            extensions = eligible_extensions(work, targets, feeds.mappings)
            if extension_key is not None:
                candidate = next(
                    (entry for entry in extensions if entry.key == extension_key), None,
                )
                if candidate is None:
                    raise SnapshotError("NOT_FOUND")
                return response(await read_extension_choice(
                    db, owner, candidate, test_course,
                    generation_enabled=course_generation_enabled(),
                ))
            try:
                evaluation = await feeds.evaluation(db, owner, work) if feeds.evaluation else None
            except SnapshotError as error:
                if error.code != "UNAVAILABLE":
                    raise
                evaluation = None
            advice = select_advice(owner, work, facts, targets, evaluation)
            if (advice["next_step"] or {}).get("kind") == "targeted_practice":
                try:
                    await practice_policy(db, owner, course)
                except SnapshotError as error:
                    if error.code != "GENERATION_DISABLED":
                        raise
                    advice = select_advice(
                        owner, work, facts, targets, evaluation, practice_available=False,
                    )
            return response({
                "course_id": str(course), "course_version": version, "advice": advice,
                "extensions": [
                    {"extension_key": item.key, "title": item.title} for item in extensions
                ],
            })
    except ValidationError:
        return response({"code": "UNAVAILABLE"}, 503)
    except _FAILURES as error:
        return error_response(error)


@router.get("/recommendations", operation_id="readCourseRecommendations")
async def recommendations(request: Request, course_id: str, sessions: Sessions) -> JSONResponse:
    return await _read(request, course_id, sessions)


@router.get("/extensions/{extension_key}", operation_id="readCourseExtension")
async def extension(
    request: Request, course_id: str, extension_key: str, sessions: Sessions,
) -> JSONResponse:
    return await _read(request, course_id, sessions, extension_key)
