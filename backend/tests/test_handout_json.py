"""Offline handout admission and content-free diagnostics."""

import json
from uuid import uuid4

import pytest

from app.services.course_handouts import diagnose, validate_draft
from app.services.handout_json import DraftError

OUTLINES = [{"id": "x", "order": 1, "type": "slide"}]


@pytest.fixture
def draft():
    return {
        "version": "edumind.course-handout.v1",
        "summary": "小结",
        "core": [{"title": "标题", "paragraphs": ["正文"], "outlineIds": ["x"]}],
        "reflection": {"question": "问题", "hint": "提示", "analysis": "分析"},
        "cases": [],
        "reading": [],
    }


def test_same_draft_after_cleanup(draft):
    text = json.dumps(draft, ensure_ascii=False)
    for response in [
        text,
        f"以下是讲义：\n```json\n{text}\n```\n以上。",
        "讲义：" + text.replace('"标题"', "“标题”")[:-1] + ",} 完毕。",
        text.replace('"summary"', "'summary'").replace(', "core"', ' "core"'),
    ]:
        assert validate_draft(response, OUTLINES) == draft


@pytest.mark.parametrize(
    ("text", "code", "path"),
    [
        ("no document", "JSON_PARSE", "$"),
        ('{"x": @"a" @ }', "JSON_REPAIR", "$"),
        ('{"x": "a" "y": {"z": "hello"}', "OUTPUT_TRUNCATED", "$"),
        ('{"summary":"unfinished', "OUTPUT_TRUNCATED", "$"),
        ("{} {}", "JSON_PARSE", "$"),
        ('{"core":[{"title":"a","title":"b",}]}', "DRAFT_STRUCTURE", "$.core[0].title"),
        ('{"core":[{"title":"a","titl\\u0065":"b"}]}', "DRAFT_STRUCTURE", "$.core[0].title"),
    ],
)
def test_reject(text, code, path):
    with pytest.raises(DraftError) as error:
        validate_draft(text, OUTLINES)
    assert (error.value.code, error.value.path) == (code, path)


def test_no_generated_values_or_unknown_keys_in_log(draft, caplog):
    draft["reflection"]["private-key-name"] = "private-value"
    with pytest.raises(DraftError) as error:
        validate_draft(json.dumps(draft), OUTLINES)
    assert diagnose(uuid4(), "attempt", error.value, None) == "DRAFT_STRUCTURE"
    assert "$.reflection.?" in caplog.text and "extra_forbidden" in caplog.text
    assert "private" not in caplog.text


@pytest.mark.parametrize("paragraphs", [[], [" "], None, ["\0"]])
def test_repair_cannot_supply_body(draft, paragraphs):
    draft["core"][0]["paragraphs"] = paragraphs
    with pytest.raises(DraftError) as error:
        validate_draft(json.dumps(draft)[:-1] + ",}", OUTLINES)
    assert error.value.code == "DRAFT_STRUCTURE"
    assert error.value.path.startswith("$.core[0].paragraphs")
