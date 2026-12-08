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
from app.services.om_classrooms import MAX_RESULT_BYTES

MAX_WIRE_LINE = 2 * MAX_RESULT_BYTES
ENGINE_DIR = Path(__file__).resolve().parents[2] / "om-engine"
SIMULATION_OUTPUT_ERRORS = frozenset({
    "SIMULATION_HTML_INVALID",
    "SIMULATION_CONFIG_MISSING",
    "SIMULATION_CONFIG_INVALID",
    "SIMULATION_VARIABLE_INVALID",
    "SIMULATION_PRESET_INVALID",
    "SIMULATION_COMPARISON_INVALID",
})

ModelCallback = Callable[[str, int | None, str, str], Awaitable[str]]
Record = Callable[[dict[str, Any]], Awaitable[None]]


class OmEngineError(RuntimeError):
    """A content-free error from the engine boundary."""

    def __init__(self, code: str, stage: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.stage = stage


async def run_engine(
    goal: str,
    course_id: UUID,
    ask: ModelCallback,
    record_plan: Record,
    record_scene: Record,
    *,
    checkpoint: dict[str, Any] | None = None,
) -> None:
    node = which("node")
    if not node:
        raise OmEngineError("ENGINE_UNAVAILABLE")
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
        raise OmEngineError("ENGINE_UNAVAILABLE") from None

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
            raise OmEngineError("ENGINE_PROTOCOL_ERROR", stage) from None
        if not line:
            raise OmEngineError("ENGINE_EXITED", stage)
        if not isinstance(message, dict):
            raise OmEngineError("ENGINE_PROTOCOL_ERROR", stage)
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
                raise OmEngineError("ENGINE_PROTOCOL_ERROR", stage)
            if failure_stage == "scene-content" and message.get("code") == "unsupported_scene_type":
                raise OmEngineError("UNSUPPORTED_SCENE_TYPE", failure_stage)
            code = message.get("code")
            if failure_stage == "scene-content" and isinstance(code, str):
                if code in SIMULATION_OUTPUT_ERRORS:
                    raise OmEngineError(code, failure_stage)
            raise OmEngineError("ENGINE_REJECTED_OUTPUT", failure_stage)
        if message.get("type") != kind:
            raise OmEngineError("ENGINE_PROTOCOL_ERROR", stage)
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
            raise OmEngineError("ENGINE_PROTOCOL_ERROR", stage)
        text = await ask(stage, order, system, user)
        if not text.strip() or len(text.encode()) > MAX_RESULT_BYTES:
            raise OmEngineError("ENGINE_REJECTED_OUTPUT", stage)
        await send({"type": "model_response", "stage": stage, "sceneOrder": order, "text": text})

    try:
        await send({
            "type": "generate", "goal": goal, "stageId": str(course_id), "checkpoint": checkpoint,
        })
        if checkpoint is None:
            await exchange("outline", None)
        message = await receive("plan", "outline", None)
        plan = {
            "title": message.get("courseTitle"),
            "language_directive": message.get("languageDirective"),
            "outlines": message.get("outlines"),
            "generation_outlines": message.get("generationOutlines"),
            "issues": message.get("issues"),
        }
        try:
            validate("OmCoursePlan", plan)
        except SnapshotError:
            raise OmEngineError("ENGINE_REJECTED_OUTPUT", "outline") from None
        outlines = plan["outlines"]
        if len({out["id"] for out in outlines}) != len(outlines) or any(
            out["order"] != order for order, out in enumerate(outlines, 1)
        ):
            raise OmEngineError("ENGINE_PROTOCOL_ERROR", "outline")
        await record_plan(plan)
        if plan["issues"]:
            raise OmEngineError("UNSUPPORTED_SCENE_TYPE", "outline")
        start_order = checkpoint["startOrder"] if checkpoint else 1
        for order in range(start_order, len(outlines) + 1):
            await exchange("scene-content", order)
            await exchange("scene-actions", order)
            scene = (await receive("scene", "assembly", order)).get("scene")
            if not isinstance(scene, dict):
                raise OmEngineError("ENGINE_PROTOCOL_ERROR", "assembly")
            await record_scene(scene)
        complete = await receive("result", "assembly", len(outlines))
        stdin.close()
        if (
            complete.get("sceneCount") != len(outlines)
            or await stdout.read(1)
            or await process.wait() != 0
        ):
            raise OmEngineError("ENGINE_PROTOCOL_ERROR", "assembly")
    except (BrokenPipeError, ConnectionResetError):
        raise OmEngineError("ENGINE_PROTOCOL_ERROR") from None
    finally:
        stdin.close()
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.communicate()
