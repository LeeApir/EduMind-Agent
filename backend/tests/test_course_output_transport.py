"""Exercise byte limits through the restricted Node engine and stored classroom."""

import asyncio
import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_course_generation_jobs import (
    GOAL,
    account,
    configure_widget_repair,
    setup,  # noqa: F401
    submit,
)
from test_course_output import configure
from test_course_runtime import PROTOCOL, drain_classroom, runtime  # noqa: F401
from test_free_course_api import dbwork, migrate  # noqa: F401

from app.main import app
from app.services.course_engine import (
    MAX_WIRE_LINE,
    CourseEngineError,
    EngineStep,
    _step_line,
    run_engine_step,
)
from app.services.course_runtime import dispatch_next
from app.services.generated_classrooms import MAX_RESULT_BYTES


def test_bound_step_round_trips_escape_heavy_model_response():
    step = EngineStep(uuid4(), uuid4(), 1, 1, 0, None, "outline", 1, uuid4())
    text = json.dumps({
        "courseTitle": "栈",
        "languageDirective": "中文讲授",
        "outlines": [{
            "id": "s1", "type": "slide", "title": "栈操作",
            "description": "核对操作顺序", "keyPoints": ["后进先出"],
        }],
    }, ensure_ascii=False)
    # A valid response can have extensive JSON whitespace. The old frame
    # escaped the newlines again and rejected legal decoded bytes.
    at_limit = ("\n" * (MAX_RESULT_BYTES - len(text.encode()))) + text
    bound = step.binding(b"")
    line = _step_line(bound, "model_response", 2, "text", at_limit)
    assert len(line) <= MAX_WIRE_LINE
    assert "textBase64" in json.loads(line)

    async def run(answer):
        async def ask(*_):
            return answer
        return await run_engine_step(step, {"goal": GOAL, "taskEngineMode": False}, ask)

    plan = asyncio.run(run(at_limit))
    assert plan["outlines"][0]["title"] == "栈操作"
    with pytest.raises(CourseEngineError, match="OUTPUT_SIZE_LIMIT"):
        asyncio.run(run(at_limit + " "))

    with pytest.raises(CourseEngineError, match="INPUT_SIZE_LIMIT"):
        _step_line(bound, "step", 0, "inputs", "字" * MAX_WIRE_LINE)


def test_pg_long_simulation_and_handout_survive_reopen(runtime, monkeypatch):  # noqa: F811
    adapter, _ = runtime
    configure_widget_repair(adapter)
    adapter.failure = ""
    adapter.scene_types = ["slide", "interactive"]
    content = "切换开销" * 3100
    adapter.simulation_html = "<!--" + content + "-->" + adapter.simulation_html
    captured = configure(monkeypatch, adapter)
    client = TestClient(app, base_url="https://testserver")
    headers = {**account(client), **PROTOCOL}
    created = submit(client, headers)
    assert created.status_code == 202, created.text
    course = created.json()["course_id"]

    async def run(sessions):
        assert await drain_classroom(sessions)
        assert await dispatch_next(sessions, "handout")

    dbwork(run)
    root = f"/api/om-course-jobs/{course}"
    classroom = client.get(root + "/classroom", headers=PROTOCOL).json()
    assert classroom["job"]["status"] == "succeeded"
    html = classroom["classroom"]["scenes"][1]["content"]["data"]["html"]
    assert html == adapter.simulation_html
    assert len(html.encode()) > 32768
    assert client.get(root + "/handout", headers=PROTOCOL).json()["status"] == "ready"
    assert submit(client, headers).json()["course_id"] == course
    assert captured
