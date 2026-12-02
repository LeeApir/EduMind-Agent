"""Talk to the installed slide generator over its bounded, text-only protocol."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from shutil import which
from typing import Any, cast
from uuid import UUID

from app.services.om_classrooms import MAX_RESULT_BYTES

MODEL_STAGES = ("outline", "scene-content", "scene-actions")
MAX_WIRE_LINE = 2 * MAX_RESULT_BYTES
ENGINE_DIR = Path(__file__).resolve().parents[2] / "om-engine"
ModelCallback = Callable[[str, str, str], Awaitable[str]]


class OmEngineError(RuntimeError):
    """A content-free error from the engine boundary."""

    def __init__(self, code: str, stage: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.stage = stage


async def run_engine(goal: str, course_id: UUID, ask: ModelCallback) -> dict[str, Any]:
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

    try:
        await send({"type": "generate", "goal": goal, "stageId": str(course_id)})
        for stage in (*MODEL_STAGES, "assembly"):
            line = await stdout.readline()
            if not line:
                raise OmEngineError("ENGINE_EXITED")
            message = json.loads(line)
            if not isinstance(message, dict):
                raise OmEngineError("ENGINE_PROTOCOL_ERROR")
            if message.get("type") == "error":
                failure_stage = message.get("stage")
                if failure_stage not in (*MODEL_STAGES, "assembly"):
                    failure_stage = None
                raise OmEngineError("ENGINE_REJECTED_OUTPUT", failure_stage)
            if stage == "assembly":
                if message.get("type") != "result":
                    raise OmEngineError("ENGINE_PROTOCOL_ERROR")
                stdin.close()
                if await stdout.read(1) or await process.wait() != 0:
                    raise OmEngineError("ENGINE_PROTOCOL_ERROR")
                return cast(dict[str, Any], message)
            system, user = message.get("system"), message.get("user")
            if (
                message.get("type") != "model_request"
                or message.get("stage") != stage
                or not isinstance(system, str)
                or not isinstance(user, str)
                or not system.strip()
                or not user.strip()
            ):
                raise OmEngineError("ENGINE_PROTOCOL_ERROR")
            text = await ask(stage, system, user)
            if not text.strip() or len(text.encode()) > MAX_RESULT_BYTES:
                raise OmEngineError("ENGINE_REJECTED_OUTPUT", stage)
            await send({"type": "model_response", "stage": stage, "text": text})
        raise AssertionError("Unreachable engine state")
    except (ValueError, BrokenPipeError, ConnectionResetError):
        raise OmEngineError("ENGINE_PROTOCOL_ERROR") from None
    finally:
        stdin.close()
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.communicate()
