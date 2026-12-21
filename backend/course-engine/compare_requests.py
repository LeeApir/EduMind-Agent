"""Offline HTTP parity for the classroom's default Responses transport."""

import argparse
import asyncio
import json
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from app.core.config import ProviderSettings
from app.core.provider_target import ProviderTargetGuard, TargetPolicy
from app.services.course_generation_jobs import course_text_request
from app.services.deepseek_responses import DeepSeekResponsesAdapter
from app.services.provider_gateway import ProviderGateway

ROOT = Path(__file__).resolve().parent
BASELINE = "32c65cdd00de383cf47a8e239f3ebaa7540e46dc"


async def capture(directory: Path, mode: str = "clean") -> list[tuple[str, bytes]]:
    raw = subprocess.check_output(["node", ROOT / "capture.mjs", directory, mode], timeout=30)
    bodies: list[bytes] = []

    def respond(request: httpx.Request) -> httpx.Response:
        bodies.append(request.content)
        return httpx.Response(
            200,
            json={
                "object": "response",
                "status": "completed",
                "model": "deepseek-flash",
                "output": [
                    {
                        "type": "message",
                        "status": "completed",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": "ok"}],
                    }
                ],
            },
        )

    settings = ProviderSettings(
        base_url="https://api.deepseek.test", api_key="offline", model="deepseek-flash"
    )
    guard = ProviderTargetGuard(settings.base_url, TargetPolicy(), resolver=lambda *_: ("8.8.8.8",))
    gateway = ProviderGateway(
        DeepSeekResponsesAdapter(settings, guard, transport=httpx.MockTransport(respond))
    )
    names = []
    for row in json.loads(raw):
        names.append(row["id"])
        await gateway.generate_text(
            course_text_request(row["system"], row["user"]), retry_safe=False
        )
    return list(zip(names, bodies, strict=True))


def compare(expected: list[tuple[str, bytes]], actual: list[tuple[str, bytes]]) -> None:
    if len(expected) != len(actual) or not actual:
        raise AssertionError(f"Request count: {len(expected)} vs {len(actual)}")
    for index, (before, after) in enumerate(zip(expected, actual, strict=True), 1):
        if before != after:
            raise AssertionError(f"Request {index}: {before[0]} vs {after[0]} differs")


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["baseline", "clean", "marked", "negative"])
    mode = parser.parse_args().mode
    if mode == "baseline":
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            lock = subprocess.check_output(
                ["git", "show", f"{BASELINE}:backend/course-engine/package-lock.json"], cwd=ROOT
            )
            if lock != (ROOT / "package-lock.json").read_bytes():
                raise AssertionError("Install the T115 lockfile before capturing the baseline")
            for name in ("engine", "capabilities", "simulation", "widgets"):
                filename = f"{name}.mjs"
                (directory / filename).write_bytes(
                    subprocess.check_output(
                        ["git", "show", f"{BASELINE}:backend/course-engine/{filename}"], cwd=ROOT
                    )
                )
            (directory / "node_modules").symlink_to(ROOT / "node_modules")
            records = await capture(directory)
            print(json.dumps([(name, body.hex()) for name, body in records]))
        return

    records = await capture(ROOT, mode)
    if mode == "marked":
        for name, body in records:
            markers = ["PROBE-" + name, "USER-" + name]
            if name == "quiz-content":
                markers.append("PROBE-snippet")
            if not all(marker.encode() in body for marker in markers):
                raise AssertionError(f"Missing HTTP marker: {name}")
        print(f"HTTP template and snippet markers OK ({len(records)} requests)")
        return

    expected = [(name, bytes.fromhex(body)) for name, body in json.load(sys.stdin)]
    if mode == "negative":
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for source in ROOT.glob("*.mjs"):
                shutil.copy(source, directory)
            shutil.copytree(ROOT / "prompts", directory / "prompts")
            (directory / "node_modules").symlink_to(ROOT / "node_modules")
            template = directory / "prompts/templates/requirements-to-outlines/system.md"
            original = template.read_bytes()
            template.write_bytes(b"X" + original)
            changed = await capture(directory)
            try:
                compare(expected, changed)
            except AssertionError as error:
                if not str(error).startswith("Request 1: requirements-to-outlines "):
                    raise
                print("Detected", error)
            else:
                raise AssertionError("Missed modified outline")
            template.write_bytes(original)
            compare(expected, await capture(directory))
    compare(expected, records)
    print(f"{len(records)} byte-identical requests:", ", ".join(name for name, _ in records))


if __name__ == "__main__":
    asyncio.run(main())
