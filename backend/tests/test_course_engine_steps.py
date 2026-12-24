"""Run the real step subprocess with fixed replies and exercise malformed frames."""

import asyncio
import json
import sys
from uuid import uuid4

import pytest

from app.services import course_engine
from app.services.course_engine import (
    CourseEngineError,
    EngineStep,
    run_engine,
    run_engine_step,
    validate_engine_plan,
)

GOAL = "比较有序数组与链表的插入操作"
SLIDE = {
    "elements": [
        {
            "type": "text",
            "left": 80,
            "top": 80,
            "width": 500,
            "height": 80,
            "content": "<p>移动后续数据</p>",
            "defaultFontName": "Arial",
            "defaultColor": "#333333",
        }
    ],
}


def test_step_prompts_and_stable_assembly():
    async def check():
        course, job = uuid4(), uuid4()
        prompts = {}
        speech = ["先确认插入位置。", "再移动后续数据。"]
        outlines = [
            {
                "id": f"p{i}",
                "type": "slide",
                "title": f"第{i}幕",
                "description": GOAL,
                "keyPoints": ["插入前检查容量"],
            }
            for i in (1, 2)
        ]

        def callback(records, *, invalid=False):
            async def ask(stage, order, system, user):
                records[(stage, order)] = system, user
                if stage == "outline":
                    payload = {
                        "courseTitle": GOAL,
                        "outlines": outlines,
                        "languageDirective": "用中文讲解。",
                    }
                elif stage == "scene-content":
                    payload = SLIDE
                else:
                    payload = [{"type": "text", "content": sentence} for sentence in speech]
                    if invalid:
                        element = user.split('- id: "')[1].split('"')[0]
                        payload.insert(
                            0,
                            {
                                "type": "action",
                                "name": "play_video",
                                "params": {"elementId": element},
                            },
                        )
                return json.dumps(payload, ensure_ascii=False)

            return ask

        async def ignore(_):
            pass

        await run_engine(GOAL, course, callback(prompts), ignore, ignore)
        new_prompts = {}
        base = {"goal": GOAL, "taskEngineMode": False}

        async def execute(kind, order, inputs, ask=None):
            return await run_engine_step(
                EngineStep(
                    job, course, 1, 1, order, f"p{order}" if order else None, kind, 1, uuid4()
                ),
                {**base, **inputs},
                ask,
            )

        plan = await execute("outline", 0, {}, callback(new_prompts))
        assert validate_engine_plan(plan)["title"] == GOAL
        content = await execute("content", 2, {"plan": plan}, callback(new_prompts))
        inputs = {"plan": plan, "content": content, "previousSpeeches": speech}
        with pytest.raises(CourseEngineError) as failure:
            await execute("actions", 2, inputs, callback(new_prompts, invalid=True))
        assert failure.value.stage == "assembly"
        assert failure.value.diagnostic.reason == "INVALID_ACTION_TARGET"
        actions = await execute("actions", 2, inputs, callback(new_prompts))
        assert [action["text"] for action in actions["actions"]] == speech
        element = content["content"]["elements"][0]["id"]
        legacy_user = prompts[("scene-actions", 2)][1]
        legacy_element = legacy_user.split('- id: "')[1].split('"')[0]
        assert new_prompts[("scene-actions", 2)] == (
            prompts[("scene-actions", 2)][0],
            legacy_user.replace(legacy_element, element),
        )
        assert new_prompts[("outline", None)] == prompts[("outline", None)]
        assert new_prompts[("scene-content", 2)] == prompts[("scene-content", 2)]
        assembly = {**inputs, **actions, "timestamp": 123}
        first = await execute("assemble", 2, assembly)
        assert first == await execute("assemble", 2, assembly)
        assert first["scene"]["content"]["canvas"]["elements"][0]["id"] == element

    asyncio.run(check())


@pytest.mark.parametrize(
    "fault",
    [
        "mismatch",
        "second_callback",
        "missing",
        "extra",
        "images",
        "oversize",
        "exit",
    ],
)
def test_step_rejects_malformed_output(monkeypatch, fault):
    code = """
import json, sys
fault = sys.argv[1]
request = json.loads(sys.stdin.readline())
binding = {k: v for k, v in request.items() if k not in ('inputs', 'seq', 'type')}
reply = dict(binding, type='model_request', seq=1, stage='outline', sceneOrder=None,
             system='system', user='user')
if fault == 'mismatch': reply['epoch'] = 99
if fault == 'images': reply['images'] = ['image']
if fault == 'oversize': reply['user'] = 'a' * 1048576
print(json.dumps(reply), flush=True)
if fault not in ('mismatch', 'images', 'oversize'):
    sys.stdin.readline()
    if fault != 'missing':
        if fault == 'second_callback':
            print(json.dumps(dict(reply, seq=3)), flush=True)
        else:
            print(json.dumps(dict(binding, type='result', seq=3, artifact={})), flush=True)
    if fault == 'extra': print('{}', flush=True)
    if fault == 'exit': sys.exit(1)
"""

    async def child(command, limit):
        assert command == "step"
        return await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            code,
            fault,
            limit=limit,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )

    monkeypatch.setattr(course_engine, "_start_engine", child)

    async def check():
        seen = []

        async def ask(*args):
            seen.append(args)
            return "{}"

        binding = EngineStep(uuid4(), uuid4(), 1, 1, 0, None, "outline", 1, uuid4())
        with pytest.raises(CourseEngineError, match="ENGINE_PROTOCOL_ERROR"):
            await run_engine_step(binding, {"goal": GOAL, "taskEngineMode": False}, ask)
        assert len(seen) == int(fault not in {"mismatch", "images", "oversize"})

    asyncio.run(check())
