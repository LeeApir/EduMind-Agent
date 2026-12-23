"""Talk to the installed classroom generator over its bounded, text-only protocol."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from shutil import which
from typing import Any
from uuid import UUID

from app.services.free_course_contract import validate
from app.services.free_course_snapshots import SnapshotError
from app.services.generated_classrooms import MAX_RESULT_BYTES
from app.services.playback_diagnostics import PlaybackDiagnostic, safe_diagnostic

MAX_WIRE_LINE = 2 * MAX_RESULT_BYTES
ENGINE_DIR = Path(__file__).resolve().parents[2] / "course-engine"
SIMULATION_REPAIR_GUIDANCE = {
    "SIMULATION_HTML_INVALID": (
        "The old validator did not record an exact cause. Return a complete, self-contained "
        "HTML page with working inline JavaScript."
    ),
    "SIMULATION_HTML_INCOMPLETE": (
        "The previous HTML was missing or ended inside an unfinished tag, comment, or script. "
        "Return the whole document, including closed script tags."
    ),
    "SIMULATION_INLINE_SCRIPT_MISSING": (
        "The previous HTML contained no executable inline script or event handler. "
        "Put the complete student interaction in an inline script."
    ),
    "SIMULATION_JS_SYNTAX_ERROR": (
        "The previous inline JavaScript had a syntax error. Check each script or handler "
        "for valid JavaScript, including balanced syntax and quoting."
    ),
    "SIMULATION_OUTPUT_TRUNCATED": (
        "The previous response reached the output token limit. Return shorter complete HTML "
        "with the required controls and interaction."
    ),
    "SIMULATION_SCRIPT_IMPORT_UNSUPPORTED": (
        "The previous inline module imported another resource. Write the code inline "
        "without imports or external dependencies."
    ),
    "SIMULATION_HTML_LIMIT_EXCEEDED": (
        "The previous HTML had too many named elements or inline event handlers. "
        "Use no more than 256 element IDs and 128 distinct inline handlers."
    ),
    "SIMULATION_CONFIG_MISSING": "Include the required widget-config if using teacher state.",
    "SIMULATION_CONFIG_INVALID": "Correct the simulation widget-config and use valid JSON.",
    "SIMULATION_VARIABLE_INVALID": (
        "The previous widget-config had invalid variables or defaults. Use one to eight "
        "short ASCII variable names and in-range defaults, or omit widget-config and make "
        "the student controls work entirely in the HTML."
    ),
    "SIMULATION_PRESET_INVALID": "Use declared variables and in-range values in the presets.",
    "SIMULATION_COMPARISON_INVALID": "Fix the comparison variable references or rates.",
}
SIMULATION_OUTPUT_ERRORS = frozenset(SIMULATION_REPAIR_GUIDANCE)

ModelCallback = Callable[[str, int | None, str, str], Awaitable[str]]
Record = Callable[[dict[str, Any]], Awaitable[None]]


class CourseEngineError(RuntimeError):
    """A content-free error from the engine boundary."""

    def __init__(
        self, code: str, stage: str | None = None, diagnostic: PlaybackDiagnostic | None = None
    ) -> None:
        super().__init__(code)
        self.code = code
        self.stage = stage
        self.diagnostic = diagnostic


async def run_engine(
    goal: str,
    course_id: UUID,
    ask: ModelCallback,
    record_plan: Record,
    record_scene: Record,
    *,
    checkpoint: dict[str, Any] | None = None,
    task_engine_mode: bool = False,
) -> None:
    node = which("node")
    if not node:
        raise CourseEngineError("ENGINE_UNAVAILABLE")
    try:
        process = await asyncio.create_subprocess_exec(
            node,
            "--permission",
            f"--allow-fs-read={ENGINE_DIR}",
            str(ENGINE_DIR / "engine.mjs"),
            "generate",
            env={},
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=MAX_WIRE_LINE,
        )
    except OSError:
        raise CourseEngineError("ENGINE_UNAVAILABLE") from None

    stdin, stdout = process.stdin, process.stdout
    assert stdin is not None and stdout is not None

    async def send(message: dict[str, object]) -> None:
        stdin.write(json.dumps(message, ensure_ascii=False).encode() + b"\n")
        await stdin.drain()

    async def receive(kind: str, stage: str, order: int | None) -> dict[str, Any]:
        try:
            line = await stdout.readline()
            message = json.loads(line) if line else None
        except ValueError:
            raise CourseEngineError("ENGINE_PROTOCOL_ERROR", stage) from None
        if not line:
            raise CourseEngineError("ENGINE_EXITED", stage)
        if not isinstance(message, dict):
            raise CourseEngineError("ENGINE_PROTOCOL_ERROR", stage)
        if message.get("type") == "error":
            failure_stage = message.get("stage")
            previous_stage = {"scene-actions": "scene-content", "assembly": "scene-actions"}.get(
                stage
            )
            if (
                failure_stage not in (stage, previous_stage)
                or failure_stage is None
                or message.get("sceneOrder") != order
            ):
                raise CourseEngineError("ENGINE_PROTOCOL_ERROR", stage)
            if (
                failure_stage == "outline"
                and message.get("code") == "required_template_unavailable"
            ):
                raise CourseEngineError("REQUIRED_TEMPLATE_UNAVAILABLE", failure_stage)
            if failure_stage == "scene-content" and message.get("code") == "unsupported_scene_type":
                raise CourseEngineError("UNSUPPORTED_SCENE_TYPE", failure_stage)
            code = message.get("code")
            if failure_stage == "scene-content" and isinstance(code, str):
                if code in SIMULATION_OUTPUT_ERRORS:
                    raise CourseEngineError(code, failure_stage)
            raise CourseEngineError(
                "ENGINE_REJECTED_OUTPUT", failure_stage, safe_diagnostic(message.get("diagnostic"))
            )
        if message.get("type") != kind:
            raise CourseEngineError("ENGINE_PROTOCOL_ERROR", stage)
        return message

    async def exchange(stage: str, order: int | None) -> None:
        message = await receive("model_request", stage, order)
        system, user = message.get("system"), message.get("user")
        if (
            message.get("stage") != stage
            or message.get("sceneOrder") != order
            or not isinstance(system, str)
            or not isinstance(user, str)
            or not system.strip()
            or not user.strip()
        ):
            raise CourseEngineError("ENGINE_PROTOCOL_ERROR", stage)
        text = await ask(stage, order, system, user)
        if not text.strip() or len(text.encode()) > MAX_RESULT_BYTES:
            raise CourseEngineError("ENGINE_REJECTED_OUTPUT", stage)
        await send({"type": "model_response", "stage": stage, "sceneOrder": order, "text": text})

    try:
        await send(
            {
                "type": "generate",
                "goal": goal,
                "stageId": str(course_id),
                "checkpoint": checkpoint,
                "taskEngineMode": task_engine_mode,
            }
        )
        if checkpoint is None:
            await exchange("outline", None)
        message = await receive("plan", "outline", None)
        plan = {
            "title": message.get("courseTitle"),
            "language_directive": message.get("languageDirective"),
            "outlines": message.get("outlines"),
            "generation_outlines": message.get("generationOutlines"),
            **(
                {"diagram_profile": message["diagramProfile"]}
                if "diagramProfile" in message
                else {}
            ),
            **({"skill_profile": message["skillProfile"]} if "skillProfile" in message else {}),
            **({"three_profile": message["threeProfile"]} if "threeProfile" in message else {}),
            **({"game_profile": message["gameProfile"]} if "gameProfile" in message else {}),
            **({"code_profile": message["codeProfile"]} if "codeProfile" in message else {}),
            "issues": message.get("issues"),
        }
        try:
            validate("OmCoursePlan", plan)
        except SnapshotError:
            raise CourseEngineError("ENGINE_REJECTED_OUTPUT", "outline") from None
        outlines = plan["outlines"]
        if len({out["id"] for out in outlines}) != len(outlines) or any(
            out["order"] != order for order, out in enumerate(outlines, 1)
        ):
            raise CourseEngineError("ENGINE_PROTOCOL_ERROR", "outline")
        await record_plan(plan)
        if plan["issues"]:
            raise CourseEngineError("UNSUPPORTED_SCENE_TYPE", "outline")
        start_order = checkpoint["startOrder"] if checkpoint else 1
        for order in range(start_order, len(outlines) + 1):
            await exchange("scene-content", order)
            await exchange("scene-actions", order)
            message = await receive("scene", "assembly", order)
            scene = message.get("scene")
            if not isinstance(scene, dict):
                raise CourseEngineError("ENGINE_PROTOCOL_ERROR", "assembly")
            if "codeSource" in message:
                scene = {**scene, "_code_source": message["codeSource"]}
            await record_scene(scene)
        complete = await receive("result", "assembly", len(outlines))
        stdin.close()
        if (
            complete.get("sceneCount") != len(outlines)
            or await stdout.read(1)
            or await process.wait() != 0
        ):
            raise CourseEngineError("ENGINE_PROTOCOL_ERROR", "assembly")
    except (BrokenPipeError, ConnectionResetError):
        raise CourseEngineError("ENGINE_PROTOCOL_ERROR") from None
    finally:
        stdin.close()
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.communicate()
