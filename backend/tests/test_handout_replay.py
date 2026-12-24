"""Replay saved outline summaries only. All handout answers are fixed examples."""

import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services.course_handouts import render, validate_draft
from app.services.handout_json import DraftError

HERE = Path(__file__).resolve().parent
OUTLINES = json.loads((HERE / "fixtures/handout_outlines.json").read_text())


def melody():
    return {
        "version": "edumind.course-handout.v1",
        "core": [
            {
                "title": "音高和节奏如何配合？",
                "paragraphs": ["音阶提供音高材料，音高的先后形成轮廓，时值决定节奏。"],
                "outlineIds": [f"scene_{i}" for i in range(1, 6)],
            },
            {
                "title": "乐句怎样展开和收束？",
                "paragraphs": ["短小动因可以反复出现，乐句的终止会带来不同程度的停顿感。"],
                "outlineIds": [f"scene_{i}" for i in range(6, 10)],
            },
        ],
        "cases": [{"outlineId": "scene_3", "question": "同样音高换节奏会怎样？"}],
        "summary": "先听轮廓，再比较节奏和乐句的停顿。",
        "reflection": {
            "question": "怎样改变一句旋律的结束感？",
            "hint": "关注末音。",
            "analysis": "试着延长末音，再比较停顿感。",
        },
        "reading": [],
    }


def sample(name):
    if name == "melody":
        return melody()
    examples = (HERE.parents[1] / "docs/design/phase-2-learning/course-handout.md").read_text()
    samples = [json.loads(block) for block in re.findall(r"```json\n(.*?)\n```", examples, re.S)]
    return samples[{"insertion": 1, "threads": 2}[name]]


@pytest.mark.parametrize("name", OUTLINES)
def test_replay_from_rendered_plan(name):
    outlines = OUTLINES[name]
    job = SimpleNamespace(
        goal=outlines[0]["title"],
        progress={"plan": {"outlines": outlines, "language_directive": "中文"}},
    )
    prompt = asyncio.run(render(job))
    user = prompt["user"]
    sent = json.loads(user[user.index("{") :])["outlines"]
    assert sent == outlines
    assert "测验（quiz）也必须归入" in prompt["system"]
    assert "不得选 type 为 quiz" in prompt["system"]
    draft = sample(name)
    text = json.dumps(draft, ensure_ascii=False)
    assert validate_draft(text, sent) == draft
    wrapped = "讲义如下\n```json\n" + text.replace('"summary"', "“summary”")[:-1] + ",}\n```"
    assert validate_draft(wrapped, sent) == draft
    draft["cases"] = []
    assert validate_draft(json.dumps(draft), sent)["cases"] == []


@pytest.mark.parametrize(("section", "quiz"), [(0, 5), (1, 8)])
def test_quiz_required_in_core_and_excluded_from_cases(section, quiz):
    draft = melody()
    draft["core"][section]["outlineIds"].remove(f"scene_{quiz}")
    with pytest.raises(DraftError) as error:
        validate_draft(json.dumps(draft)[:-1] + ",}", OUTLINES["melody"])
    assert error.value.code == "CORE_MAPPING"
    assert error.value.path == f"$.outlines[{quiz - 1}]"
    draft = melody()
    draft["cases"][0]["outlineId"] = f"scene_{quiz}"
    with pytest.raises(DraftError) as error:
        validate_draft(json.dumps(draft)[:-1] + ",}", OUTLINES["melody"])
    assert error.value.code == "CASE_MAPPING"
    assert error.value.path == "$.cases[0].outlineId"


@pytest.mark.parametrize("ids", [["scene_3", "scene_3"], ["scene_7", "scene_3"], ["unknown"]])
def test_bad_associations_after_repair(ids):
    for field, code in [("core", "CORE_MAPPING"), ("cases", "CASE_MAPPING")]:
        draft = melody()
        if field == "core":
            draft["core"][0]["outlineIds"][:2] = ids
        else:
            draft["cases"] = [{"outlineId": key, "question": "问题"} for key in ids]
        with pytest.raises(DraftError) as error:
            validate_draft(json.dumps(draft)[:-1] + ",}", OUTLINES["melody"])
        assert error.value.code == code


@pytest.mark.parametrize("name", OUTLINES)
def test_preserve_escaped_content_and_reject_lossy_edits(name):
    draft = sample(name)
    draft["core"][0]["paragraphs"] = [
        r"匹配 \d+ 与 \w+，比较 \sqrt{4}。",
        '示例：printf("Hello")。',
        r"路径 D:\music\score，括号 [] {} 和 ```json 都是正文。",
    ]
    raw = json.dumps(draft, ensure_ascii=False)
    wrapped = "说明：\n```json\n" + raw.replace('"summary"', "“summary”")[:-1] + ",}\n```"
    assert validate_draft(wrapped, OUTLINES[name]) == draft
    for original, broken in [
        (r"\\d+", r"\d+"),
        (r"\\sqrt", r"\sqrt"),
        (r"D:\\music", r"D:\music"),
        (r"printf(\"Hello\")", 'printf("Hello")'),
        ("scene_", r"scene\_"),
        ("scene_", 'scene" + "_'),
        ("Hello", 'a" "b'),
    ]:
        assert original in raw
        with pytest.raises(DraftError) as error:
            validate_draft(raw.replace(original, broken, 1), OUTLINES[name])
        assert error.value.code == "JSON_REPAIR"


@pytest.mark.parametrize("name", OUTLINES)
def test_do_not_choose_between_documents(name):
    draft = sample(name)
    first = json.dumps(draft, ensure_ascii=False)
    draft["summary"] = "第二份讲义"
    second = json.dumps(draft, ensure_ascii=False)
    fenced = f"```json\n{second}\n```"
    assert validate_draft(f"以下是讲义：\n{fenced}\n以上。", OUTLINES[name]) == draft
    for a, b in [(first, fenced), (fenced, first), (fenced, fenced), (first[:-1] + ",}", fenced)]:
        with pytest.raises(DraftError) as error:
            validate_draft(f"版本一：{a}\n版本二：{b}", OUTLINES[name])
        assert error.value.code == "JSON_PARSE"
