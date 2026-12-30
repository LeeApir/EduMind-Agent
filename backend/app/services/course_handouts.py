"""Owner-scoped handout branch of a private classroom job."""

import asyncio
import hashlib
import json
import logging
from datetime import datetime, timedelta
from shutil import which
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from sqlalchemy import Select, func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm.attributes import flag_modified

from app.core import provider_factory
from app.core.product_mode import course_generation_enabled
from app.models.auth import User
from app.models.course_generation_job import CourseGenerationJob as Job
from app.services import course_generation_jobs as jobs
from app.services.course_engine import ENGINE_DIR
from app.services.course_runtime import (
    enter_legacy,
    finish_legacy,
    legacy_blocked,
    legacy_scope,
    reserve_legacy,
)
from app.services.course_step_settlement import TerminalReceipt, settle_dispatch
from app.services.course_step_store import StepConflict, document_digest
from app.services.free_course_snapshots import SnapshotError
from app.services.handout_json import DraftError, parse_response
from app.services.provider_gateway import OutputFailureReason, ProviderError, ProviderGateway

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]
Sessions = async_sessionmaker[AsyncSession]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Section(Strict):
    title: Text
    paragraphs: list[Text] = Field(min_length=1)
    outlineIds: list[Text] = Field(min_length=1)


class Case(Strict):
    outlineId: Text
    question: Text


class Reflection(Strict):
    question: Text
    hint: Text
    analysis: Text


class Draft(Strict):
    version: Literal["edumind.course-handout.v1"]
    core: list[Section] = Field(min_length=1)
    cases: list[Case]
    summary: Text
    reflection: Reflection
    reading: list[dict[str, str]]


HandoutBlocker = Literal[
    "CALL_BUDGET",
    "INPUT_BUDGET",
    "BUDGET",
    "TRIAL_AUTHORIZATION_UNAVAILABLE",
    "TRIAL_CALL_LIMIT",
    "TRIAL_INPUT_LIMIT",
    "TRIAL_TOKEN_LIMIT",
    "RETRY_AFTER",
]


class Handout(Strict):
    scheduler_version: Literal[1, 2] = 1
    policy: Literal["limited", "step"] | None = None
    revision: int | None = None
    course_id: UUID
    status: Literal["waiting", "queued", "running", "ready", "failed", "unavailable"]
    error: str | None = None
    retry_available: bool = False
    auto_recovering: bool = False
    calls_used: int = 0
    retry_blocker: HandoutBlocker | None = None
    draft: Draft | None = None


def validate_draft(text: str, outlines: list[dict[str, Any]]) -> dict[str, Any]:
    return validate_saved_draft(parse_response(text), outlines)


def validate_saved_draft(raw: Any, outlines: list[dict[str, Any]]) -> dict[str, Any]:
    try:
        draft = Draft.model_validate(raw)
    except ValidationError as exc:
        issue = exc.errors(include_input=False, include_context=False, include_url=False)[0]
        raise DraftError("DRAFT_STRUCTURE", issue["type"], issue["loc"]) from None
    # No authorized reference catalog in v1. Never expose model-supplied sources.
    draft.reading = []
    order = {item["id"]: item["order"] for item in outlines}
    seen: set[str] = set()
    for i, section in enumerate(draft.core):
        previous = None
        for j, key in enumerate(section.outlineIds):
            path = ("core", i, "outlineIds", j)
            if key not in order:
                raise DraftError("CORE_MAPPING", "unknown_id", path)
            if key in seen:
                raise DraftError("CORE_MAPPING", "duplicate_id", path)
            if previous is not None and order[key] < previous:
                raise DraftError("CORE_MAPPING", "out_of_order", path)
            previous = order[key]
            seen.add(key)
    for i, item in enumerate(outlines):
        if item["id"] not in seen:
            raise DraftError("CORE_MAPPING", "missing_id", ("outlines", i))
    eligible = {o["id"] for o in outlines if o["type"] != "quiz"}
    seen.clear()
    previous = None
    for i, case in enumerate(draft.cases):
        key = case.outlineId
        case_path = ("cases", i, "outlineId")
        if key not in eligible:
            reason = "quiz" if key in order else "unknown_id"
            raise DraftError("CASE_MAPPING", "Invalid case mapping: " + reason, case_path)
        if key in seen or (previous is not None and order[key] < previous):
            reason = "duplicate_id" if key in seen else "out_of_order"
            raise DraftError("CASE_MAPPING", "Invalid case mapping: " + reason, case_path)
        seen.add(key)
        previous = order[key]
    return draft.model_dump(mode="json")


def diagnose(job_id: UUID, attempt: str, failure: DraftError, usage: Any) -> str:
    logging.getLogger(__name__).warning(
        "Handout rejected job=%s attempt=%s code=%s reason=%s path=%s offset=%s output_tokens=%s",
        job_id,
        attempt,
        failure.code,
        failure.reason,
        failure.path,
        failure.offset,
        getattr(usage, "output_tokens", None),
    )
    return failure.code


def save(job: Job, branch: dict[str, Any]) -> None:
    job.progress = {**job.progress, "handout": branch}
    # Handout writes must not move the classroom's own update timestamp.
    flag_modified(job, "updated_at")


def view(job: Job, now: datetime) -> Handout:
    branch = job.progress.get("handout", {})
    state = branch.get("status", "waiting" if job.state in ("running", "queued") else "unavailable")
    error = branch.get("error")
    if job.handout_scheduler_version == 1 and state == "running" and (
        branch["deadline"] <= now.timestamp()
    ):
        state, error = "failed", "UNKNOWN_RESULT"
    budget = None if job.handout_policy == "step" else jobs.shared_budget(job)
    retry_blocker: HandoutBlocker | None = (
        branch.get("retry_blocker") if job.handout_policy == "step" else None
    )
    local = job.handout_scheduler_version == 2 and branch.get("local_candidate_step")
    if budget is not None and state == "failed" and not local:
        if budget["remaining_calls"] < budget["classroom_minimum_calls"] + 1:
            retry_blocker = "CALL_BUDGET"
        elif budget["remaining_prompt_bytes"] == 0:
            retry_blocker = "INPUT_BUDGET"
        elif error == "BUDGET":
            retry_blocker = "BUDGET"
    if (
        job.handout_scheduler_version == 2
        and state == "failed"
        and branch.get("retry_allowed") is True
        and retry_blocker is None
        and branch.get("retry_after", 0) > now.timestamp()
    ):
        retry_blocker = "RETRY_AFTER"
    return Handout.model_validate(
        dict(
            scheduler_version=job.handout_scheduler_version,
            policy=job.handout_policy,
            revision=job.handout_rev if job.handout_scheduler_version == 2 else None,
            course_id=job.course_id,
            status=state,
            error=error,
            draft=branch.get("draft"),
            calls_used=branch.get("calls", 0),
            retry_blocker=retry_blocker,
            retry_available=state == "failed"
            and course_generation_enabled()
            and branch.get("retry_after", 0) <= now.timestamp()
            and error != "UNKNOWN_RESULT"
            and (job.handout_policy == "step" or error != "BUDGET")
            and (job.handout_scheduler_version == 1 or branch.get("retry_allowed") is True)
            and retry_blocker is None
            and (
                job.handout_policy == "step" or len(branch.get("keys", [])) < jobs.MAX_RESUME_KEYS
            ),
        )
    )


async def retry(db: AsyncSession, owner: UUID, course: UUID, key: str) -> Handout:
    job = await db.scalar(
        select(Job).where(Job.course_id == course, Job.user_id == owner).with_for_update()
    )
    if job is None:
        raise SnapshotError("NOT_FOUND")
    now = await db.scalar(select(func.clock_timestamp()))
    assert now
    state = view(job, now)
    branch = job.progress.get("handout", {})
    keys = branch.get("keys", [])
    if key in keys:
        return state
    unresolved = await legacy_blocked(db, job, "handout")
    if unresolved or not state.retry_available:
        if unresolved or state.error == "UNKNOWN_RESULT":
            reason = "UNKNOWN_RESULT"
        elif state.status != "failed":
            reason = "NOT_FAILED"
        elif not course_generation_enabled():
            reason = "GENERATION_DISABLED"
        else:
            reason = state.retry_blocker or (
                "BUDGET" if state.error == "BUDGET" else "RESUME_LIMIT"
            )
        jobs.log_usage(db, job, "handout_retry", "rejected", reason, original=state.error)
        raise SnapshotError("OM_RESUME_UNAVAILABLE")
    save(job, {**branch, "status": "queued", "attempt": None, "keys": [*keys, key], "error": None})
    jobs.log_usage(db, job, "handout_retry", "accepted", original=state.error)
    return view(job, now)


_CORE_MAPPING_GUIDANCE = {
    "unknown_id": "Use only outline IDs from the supplied outline.",
    "duplicate_id": "Do not repeat an outline ID across core sections or within a section.",
    "out_of_order": "Keep each section's outline IDs in the order of the supplied outline.",
    "missing_id": "Include every supplied outline ID exactly once across the core sections.",
}


def mapping_failure(job: Job, error: DraftError) -> dict[str, Any]:
    """Keep an outline-bound diagnostic without retaining the rejected response."""
    if error.code != "CORE_MAPPING" or error.reason not in _CORE_MAPPING_GUIDANCE:
        return {}
    return {
        "outline_digest": document_digest(job.progress["plan"]["outlines"]),
        "kind": error.reason,
        "path": error.path,
    }


def mapping_guidance(job: Job) -> str:
    branch = job.progress["handout"]
    if not branch.get("repair_core_mapping"):
        return ""
    instruction = (
        "\n\nThe previous handout failed outline mapping. "
        "Check core outlineIds against the current outline before completing the response."
    )
    diagnostic = branch.get("mapping_failure")
    if isinstance(diagnostic, dict) and diagnostic.get("outline_digest") == document_digest(
        job.progress["plan"]["outlines"]
    ):
        kind = diagnostic.get("kind")
        if isinstance(kind, str) and kind in _CORE_MAPPING_GUIDANCE:
            instruction += " " + _CORE_MAPPING_GUIDANCE[kind]
    return instruction


async def render(job: Job) -> dict[str, str]:
    plan = job.progress["plan"]
    data = json.dumps(
        dict(
            goal=job.goal,
            outlines=plan["outlines"],
            languageDirective=plan["language_directive"],
            sources=[],
        ),
        ensure_ascii=False,
        sort_keys=True,
    ).encode()
    node = which("node")
    if not node:
        raise RuntimeError("Missing engine")
    proc = await asyncio.create_subprocess_exec(
        node,
        "--permission",
        f"--allow-fs-read={ENGINE_DIR}",
        str(ENGINE_DIR / "handout.mjs"),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={},
    )
    try:
        async with asyncio.timeout(5):
            stdout, _ = await proc.communicate(data)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    if proc.returncode:
        raise RuntimeError("Handout template unavailable")
    return {**json.loads(stdout), "input": hashlib.sha256(data).hexdigest()}


def handout_gateway() -> ProviderGateway:
    return provider_factory.build_default_provider_gateway()


def _queued_account_handouts() -> Select[tuple[Job]]:
    return (
        select(Job)
        .join(User, User.id == Job.user_id)
        .where(
            User.kind == "account",
            Job.handout_scheduler_version == 1,
            Job.progress["handout"]["status"].astext == "queued",
        )
    )


async def dispatch(sessions: Sessions) -> bool:
    candidate_query = _queued_account_handouts()
    # A held owner slot or a stale queued retry must not starve unrelated jobs.
    cursor = None
    while True:
        page = candidate_query.with_only_columns(Job.created_at, Job.id)
        if cursor is not None:
            page = page.where(tuple_(Job.created_at, Job.id) > cursor)
        async with sessions() as db:
            rows = (await db.execute(page.order_by(Job.created_at, Job.id).limit(32))).all()
        if not rows:
            return False
        for created, job_id in rows:
            cursor = (created, job_id)
            async with sessions() as db:
                candidate = await db.scalar(candidate_query.where(Job.id == job_id))
                if candidate is None or await legacy_blocked(db, candidate, "handout"):
                    continue
            try:
                if await _dispatch_candidate(sessions, candidate):
                    return True
            except StepConflict:
                continue
        if len(rows) < 32:
            return False


async def _dispatch_candidate(sessions: Sessions, candidate: Job) -> bool:
    progress = candidate.progress
    plan = progress.get("plan")
    if (
        not isinstance(plan, dict)
        or not isinstance(plan.get("outlines"), list)
        or not plan["outlines"]
        or not isinstance(plan.get("language_directive"), str)
        or any(
            type(progress.get(key)) is not int or progress[key] < 0
            for key in ("calls_used", "prompt_bytes", "call_limit", "prompt_byte_limit")
        )
    ):
        # Incomplete legacy rows require reconciliation, never a guessed budget.
        return False
    dispatch_scope = await legacy_scope(sessions, candidate)
    prompt = None
    try:
        prompt = await render(candidate)
    except (OSError, RuntimeError, ValueError, TimeoutError):
        pass
    size = len(prompt["system"].encode()) + len(prompt["user"].encode()) if prompt else 0
    gateway = None
    provider_error = None
    if dispatch_scope and prompt:
        try:
            gateway = handout_gateway()
        except ProviderError as exc:
            provider_error = exc.code.value

    try:
        async with sessions.begin() as db:
            reservation = (
                await reserve_legacy(db, dispatch_scope, size)
                if dispatch_scope is not None and size and provider_error is None
                else None
            )
            # Rendering ran outside this transaction. Recheck and lock both rows
            # until the claim and any dispatch intent are committed together.
            job = await db.scalar(
                _queued_account_handouts()
                .where(Job.id == candidate.id, Job.user_id == candidate.user_id)
                .with_for_update(skip_locked=True)
            )
            if job is None or job.progress.get("plan") != candidate.progress.get("plan"):
                raise StepConflict("legacy handout changed before claim")
            p = job.progress
            branch = p["handout"]
            if prompt is None:
                save(job, {**branch, "status": "failed", "error": "TEMPLATE"})
                jobs.log_usage(db, job, "handout", "failed", "TEMPLATE")
                return True
            if provider_error:
                save(job, {**branch, "status": "failed", "error": provider_error})
                jobs.log_usage(db, job, "handout", "failed", provider_error)
                return True
            outlines = p["plan"]["outlines"]
            remaining = jobs.remaining_scene_calls(job)
            calls, limit = jobs._effective_limits(p)
            if p["calls_used"] + max(0, remaining) + 1 > calls or p["prompt_bytes"] + size > limit:
                if reservation:
                    await settle_dispatch(
                        db, reservation.attempt, TerminalReceipt("cancelled_reservation", 0, 0, 0)
                    )
                save(job, {**branch, "status": "failed", "error": "BUDGET"})
                reason = "INPUT_BUDGET" if p["prompt_bytes"] + size > limit else "CALL_BUDGET"
                jobs.log_usage(db, job, "handout", "blocked", reason, denied_bytes=size)
                return True
            attempt = str(uuid4())
            job_id = job.id
            now = await db.scalar(select(func.clock_timestamp()))
            assert now
            deadline = now + timedelta(seconds=jobs.RUN_SECONDS + 5)
            if reservation:
                await enter_legacy(db, job, "handout", "handout", deadline, reservation)
            save(
                job,
                {
                    **branch,
                    "status": "running",
                    "attempt": attempt,
                    "deadline": deadline.timestamp(),
                    "calls": branch.get("calls", 0) + 1,
                    "bytes": branch.get("bytes", 0) + size,
                    "template_digest": prompt["template"],
                    "input_digest": prompt["input"],
                },
            )
    except StepConflict:
        return False

    usage = draft = error = None
    try:
        async with asyncio.timeout(jobs.RUN_SECONDS):
            answer = await (gateway or handout_gateway()).generate_text(
                jobs.course_text_request(prompt["system"], prompt["user"]), retry_safe=False
            )
            usage = answer.usage
            await finish_legacy(sessions, reservation, usage)
            draft = await asyncio.to_thread(validate_draft, answer.text, outlines)
    except ProviderError as exc:
        usage, error = exc.usage, exc.code.value
        if reservation:
            from app.services.course_step_worker import terminal_failure

            refusal = terminal_failure(exc)
            await finish_legacy(
                sessions,
                reservation,
                usage,
                unknown=refusal is None,
                reason=refusal.code if refusal else None,
            )
            if refusal is None:
                error = "UNKNOWN_RESULT"
        if exc.output_failure_reason in (
            OutputFailureReason.OUTPUT_TOKEN_LIMIT,
            OutputFailureReason.RESPONSE_INCOMPLETE,
        ):
            failure = DraftError("OUTPUT_TRUNCATED", exc.output_failure_reason.value)
            error = diagnose(job_id, attempt, failure, usage)
    except DraftError as exc:
        error = diagnose(job_id, attempt, exc, usage)
    except (TimeoutError, asyncio.CancelledError) as exc:
        error = "UNKNOWN_RESULT"
        await finish_legacy(sessions, reservation, None, unknown=True)
        if isinstance(exc, asyncio.CancelledError):
            await finish(sessions, job_id, attempt, None, error, None)
            raise
    except Exception:
        await finish_legacy(sessions, reservation, None, unknown=True)
        error = "UNKNOWN_RESULT" if reservation else "GENERATION_FAILED"
    await finish(sessions, job_id, attempt, draft, error, usage)
    return True


async def finish(
    sessions: Sessions, job_id: UUID, attempt: str, draft: Any, error: str | None, usage: Any
) -> None:
    async with sessions.begin() as db:
        job = await db.get(Job, job_id, with_for_update=True)
        if job is None:
            return
        branch = job.progress["handout"]
        now = await db.scalar(select(func.clock_timestamp()))
        assert now
        if (
            branch.get("attempt") != attempt
            or branch["status"] != "running"
            or branch["deadline"] <= now.timestamp()
        ):
            return
        result = {
            **branch,
            "status": "failed" if error else "ready",
            "draft": draft,
            "error": error,
        }
        if usage is not None:
            for field in ("input_tokens", "output_tokens"):
                value = getattr(usage, field)
                if value is not None:
                    result[field] = branch.get(field, 0) + value
        save(job, result)
        jobs.log_usage(db, job, "handout", result["status"], error)


async def worker(sessions: Sessions) -> None:
    while True:
        try:
            if course_generation_enabled() and await dispatch(sessions):
                continue
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "Handout queue unavailable (%s)", type(exc).__name__
            )
        await asyncio.sleep(jobs.POLL_SECONDS)
