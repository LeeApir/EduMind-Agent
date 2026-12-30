"""Admit a finished engine result to its private course record."""

import ast
import json
import math
import re
from copy import deepcopy
from hashlib import sha256
from html import escape, unescape
from typing import Any, get_args
from uuid import UUID, uuid5

from jsonschema.exceptions import best_match  # type: ignore[import-untyped]
from nh3 import Cleaner
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import User
from app.models.free_course import FreeCourse
from app.services.course_topic_publication import notify_topic_publication
from app.services.free_course_contract import contract_validator, validate
from app.services.free_course_snapshots import SnapshotError
from app.services.native_widget import check_native_widget
from app.services.playback_diagnostics import FieldName, PlaybackCheckError

MAX_RESULT_BYTES = 512 * 1024
MAX_COURSE_BYTES = 8 * 1024 * 1024
CODE_LAB_TARGETS = {"#code-editor", "#code-input", "#code-tests", "#code-hints", "#code-output"}
CODE_RUNTIMES = {"python": "pyodide-0.27.7", "javascript": "browser-js-v1"}
INLINE_IMAGE = re.compile(r"data:image/(?:png|jpeg|gif|webp);base64,[A-Za-z0-9+/]+={0,2}")
CHART_TYPES = ("bar", "column", "line", "pie", "ring", "area", "radar", "scatter")
CHART_COLOR = re.compile(r"#(?:[0-9A-Fa-f]{3}|[0-9A-Fa-f]{6}|[0-9A-Fa-f]{8})")
RICH_TEXT = Cleaner(
    tags={
        "b",
        "br",
        "code",
        "div",
        "em",
        "i",
        "li",
        "ol",
        "p",
        "pre",
        "s",
        "small",
        "span",
        "strong",
        "sub",
        "sup",
        "u",
        "ul",
    },
    attributes={"*": {"style"}, "span": {"class"}},
    filter_style_properties={
        "background-color",
        "color",
        "display",
        "font-family",
        "font-size",
        "font-style",
        "font-weight",
        "height",
        "line-height",
        "margin-left",
        "margin-right",
        "min-width",
        "position",
        "text-align",
        "text-decoration",
        "top",
        "vertical-align",
        "white-space",
        "width",
    },
)


def _clean_text(value: Any) -> str:
    if not isinstance(value, str):
        raise SnapshotError("INVALID_OM_CLASSROOM")
    return RICH_TEXT.clean(value)


def _check_size(value: dict[str, Any], limit: int) -> None:
    try:
        size = len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode())
    except (TypeError, ValueError, RecursionError):
        raise SnapshotError("INVALID_OM_CLASSROOM") from None
    if size > limit:
        raise PlaybackCheckError("SIZE_LIMIT")


def _admit_quiz(scene: dict[str, Any]) -> None:
    ids: set[str] = set()
    questions = []
    for raw in scene["content"]["questions"]:
        if raw["id"] in ids or raw["id"] in {"__proto__", "constructor", "prototype"}:
            raise SnapshotError("INVALID_OM_CLASSROOM")
        ids.add(raw["id"])
        question = {key: raw[key] for key in ("id", "type", "points") if key in raw}
        for key in ("question", "analysis"):
            if key in raw:
                cleaned = _clean_text(raw[key])
                if cleaned.strip():
                    question[key] = cleaned
        if "question" not in question:
            raise SnapshotError("INVALID_OM_CLASSROOM")
        if raw["type"] != "short_answer":
            options = [
                {"value": option["value"], "label": _clean_text(option["label"])}
                for option in raw["options"]
            ]
            values = {option["value"] for option in options}
            answer = raw["answer"]
            if (
                len(values) != len(options)
                or not set(answer) <= values
                or not all(option["label"].strip() for option in options)
                or (len(answer) == 1) != (raw["type"] == "single")
            ):
                raise SnapshotError("INVALID_OM_CLASSROOM")
            question.update(options=options, answer=answer)
        questions.append(question)
    scene["content"] = {"type": "quiz", "questions": questions}


def _admit_slide(scene: dict[str, Any], *, admitted_tables: bool = False) -> set[str]:
    canvas = scene["content"]["canvas"]
    if canvas.get("background", {}).get("type") not in (None, "solid", "gradient"):
        raise SnapshotError("INVALID_OM_CLASSROOM")

    element_ids: set[str] = set()
    for index, element in enumerate(canvas["elements"]):
        kind = element["type"]
        if element["id"] in element_ids:
            raise PlaybackCheckError("DUPLICATE_ELEMENT_ID", element=index + 1, field="id")
        element_ids.add(element["id"])
        if kind == "text":
            element["content"] = _clean_text(element.get("content"))
        elif kind == "shape" and "text" in element:
            if not isinstance(element["text"], dict):
                raise SnapshotError("INVALID_OM_CLASSROOM")
            element["text"]["content"] = _clean_text(element["text"].get("content"))
        elif kind == "latex" and "html" in element:
            element["html"] = _clean_text(element["html"])
        elif kind == "code":
            try:
                canvas["elements"][index] = _admit_code(element)
            except SnapshotError:
                raise PlaybackCheckError("INVALID_CODE", element=index + 1) from None
        elif kind == "table":
            canvas["elements"][index] = _admit_table(element, index + 1, admitted=admitted_tables)
        elif kind == "chart":
            try:
                canvas["elements"][index] = _admit_chart(element)
            except SnapshotError:
                raise PlaybackCheckError("INVALID_CHART", element=index + 1) from None
        elif kind == "image" and (
            not isinstance(element.get("src"), str) or not INLINE_IMAGE.fullmatch(element["src"])
        ):
            raise PlaybackCheckError("INVALID_IMAGE", element=index + 1, field="src")
    return element_ids


def _element_box(element: dict[str, Any]) -> dict[str, Any]:
    if not all(
        type(element.get(key)) in (int, float) and 0 < element[key] <= 10_000
        for key in ("width", "height")
    ) or not all(abs(element[key]) <= 10_000 for key in ("top", "left")):
        raise SnapshotError("INVALID_OM_CLASSROOM")
    return {key: element[key] for key in ("id", "type", "left", "top", "width", "height")}


def _admit_code(element: dict[str, Any]) -> dict[str, Any]:
    language, lines = element.get("language"), element.get("lines")
    if (
        not isinstance(language, str)
        or not re.fullmatch(r"[A-Za-z0-9_+#-]{1,24}", language)
        or not isinstance(lines, list)
        or not 1 <= len(lines) <= 200
    ):
        raise SnapshotError("INVALID_OM_CLASSROOM")
    clean_lines: list[dict[str, str]] = []
    ids = set()
    for line in lines:
        if not isinstance(line, dict):
            raise SnapshotError("INVALID_OM_CLASSROOM")
        line_id, content = line.get("id"), line.get("content")
        if (
            not isinstance(line_id, str)
            or not line_id.strip()
            or len(line_id) > 256
            or line_id in ids
            or not isinstance(content, str)
            or len(content) > 2000
            or any(char in content for char in "\r\n\x00")
        ):
            raise SnapshotError("INVALID_OM_CLASSROOM")
        ids.add(line_id)
        clean_lines.append({"id": line_id, "content": content})
    result = {**_element_box(element), "language": language, "lines": clean_lines}
    file_name, numbers, font_size = (
        element.get(key) for key in ("fileName", "showLineNumbers", "fontSize")
    )
    if isinstance(file_name, str) and 0 < len(file_name) <= 128:
        result["fileName"] = file_name
    if isinstance(numbers, bool):
        result["showLineNumbers"] = numbers
    if type(font_size) in (int, float) and 8 <= font_size <= 64:
        result["fontSize"] = font_size
    return result


def _admit_table(
    element: dict[str, Any], position: int, *, admitted: bool = False
) -> dict[str, Any]:
    rows, widths = element.get("data"), element.get("colWidths")
    height = element.get("cellMinHeight", 32)
    if (
        not isinstance(rows, list)
        or not 1 <= len(rows) <= 24
        or not isinstance(widths, list)
        or not 1 <= len(widths) <= 16
        or not all(type(value) in (int, float) and 0 < value <= 1 for value in widths)
        or abs(sum(widths) - 1) > 0.02
        or type(height) not in (int, float)
        or not 8 <= height <= 256
    ):
        raise PlaybackCheckError("INVALID_TABLE_LAYOUT", element=position, field="colWidths")
    occupied: set[tuple[int, int]] = set()
    ids: set[str] = set()
    data = []
    for row_order, row in enumerate(rows):
        if not isinstance(row, list) or len(row) > len(widths):
            raise PlaybackCheckError(
                "INVALID_TABLE_LAYOUT", element=position, row=row_order + 1, field="data"
            )
        output = []
        col = 0
        for cell_order, cell in enumerate(row, 1):
            if not isinstance(cell, dict):
                raise PlaybackCheckError(
                    "INVALID_CELL", element=position, row=row_order + 1, cell=cell_order
                )
            while (row_order, col) in occupied:
                col += 1
            cell_id, text = cell.get("id"), cell.get("text")
            down, across = cell.get("rowspan", 1), cell.get("colspan", 1)
            # The native table renderer consumes text. A finite, safely
            # representable JSON number has an unambiguous textual value.
            if type(text) in (int, float) and abs(text) <= 2**53 - 1 and math.isfinite(text):
                text = str(text)
            if isinstance(cell_id, str) and cell_id in ids:
                raise PlaybackCheckError(
                    "DUPLICATE_CELL_ID",
                    element=position,
                    row=row_order + 1,
                    cell=cell_order,
                    field="id",
                )
            if (
                not isinstance(cell_id, str)
                or not cell_id.strip()
                or len(cell_id) > 128
                or not isinstance(text, str)
                or len(text) > (12000 if admitted else 2000)
                or (admitted and len(unescape(text)) > 2000)
                or type(down) is not int
                or not 1 <= down <= len(rows) - row_order
                or type(across) is not int
                or not 1 <= across <= len(widths) - col
            ):
                raise PlaybackCheckError(
                    "INVALID_CELL", element=position, row=row_order + 1, cell=cell_order
                )
            cells = {
                (r, c) for r in range(row_order, row_order + down) for c in range(col, col + across)
            }
            if cells & occupied:
                raise PlaybackCheckError(
                    "TABLE_OVERLAP", element=position, row=row_order + 1, cell=cell_order
                )
            occupied.update(cells)
            ids.add(cell_id)
            # OM's table cells are plain text. Escape it before the existing
            # HTML cleaner, since its standalone renderer consumes HTML.
            # A persisted prefix already contains cleaned HTML; never escape
            # it again or reinterpret historical rich-text cells.
            cleaned = _clean_text(text if admitted else escape(text, quote=False))
            if not admitted and (unescape(cleaned) != text or "\r" in text or "\x00" in text):
                raise PlaybackCheckError(
                    "INVALID_CELL",
                    element=position,
                    row=row_order + 1,
                    cell=cell_order,
                    field="text",
                )
            admitted_cell = {
                "id": cell_id,
                "text": cleaned,
                "rowspan": down,
                "colspan": across,
            }
            style = cell.get("style")
            if isinstance(style, dict):
                safe_style = {
                    key: value
                    for key, value in style.items()
                    if (key == "bold" and type(value) is bool)
                    or (
                        key in ("color", "backcolor")
                        and isinstance(value, str)
                        and CHART_COLOR.fullmatch(value)
                    )
                    or (key == "fontsize" and type(value) in (int, float) and 8 <= value <= 64)
                    or (key == "align" and value in ("left", "center", "right"))
                }
                if safe_style:
                    admitted_cell["style"] = safe_style
            output.append(admitted_cell)
            col += across
        if any((row_order, c) not in occupied for c in range(len(widths))):
            raise PlaybackCheckError(
                "TABLE_MISSING_COLUMNS", element=position, row=row_order + 1, field="data"
            )
        data.append(output)
    return {
        **_element_box(element),
        "data": data,
        "colWidths": widths,
        "cellMinHeight": height,
        "outline": {"color": "#64748b", "width": 1, "style": "solid"},
    }


def _admit_chart(element: dict[str, Any]) -> dict[str, Any]:
    kind, data, colors = (element.get(key) for key in ("chartType", "data", "themeColors"))
    if (
        kind not in CHART_TYPES
        or not isinstance(data, dict)
        or not isinstance(colors, list)
        or not 1 <= len(colors) <= 16
        or not all(isinstance(color, str) and CHART_COLOR.fullmatch(color) for color in colors)
    ):
        raise SnapshotError("INVALID_OM_CLASSROOM")
    labels, legends, series = (data.get(key) for key in ("labels", "legends", "series"))
    series_limit = {"pie": 1, "ring": 1, "scatter": 2}.get(kind, 12)
    if (
        not isinstance(labels, list)
        or not 1 <= len(labels) <= 80
        or not isinstance(legends, list)
        or not 1 <= len(legends) <= series_limit
        or not isinstance(series, list)
        or len(series) != len(legends)
        or not all(isinstance(text, str) and 0 < len(text) <= 160 for text in labels + legends)
    ):
        raise SnapshotError("INVALID_OM_CLASSROOM")
    minimum = 0 if kind in ("pie", "ring") else -1_000_000_000
    for values in series:
        if (
            not isinstance(values, list)
            or len(values) != len(labels)
            or not all(
                type(value) in (int, float) and minimum <= value <= 1_000_000_000
                for value in values
            )
        ):
            raise SnapshotError("INVALID_OM_CLASSROOM")
    return {
        **_element_box(element),
        "chartType": kind,
        "themeColors": colors,
        "data": {"labels": labels, "legends": legends, "series": series},
    }


def _admit_widget(content: dict[str, Any]) -> None:
    data = content["data"]
    expected = {"code": "head_insertion"}.get(content["widgetType"], content["widgetType"])
    if expected == "head_insertion" and data["kind"] == "code_lab":
        _check_code_lab(data)
        return
    if expected == "simulation" and data["kind"] == "simulation_html":
        _check_simulation(data)
        return
    if data["kind"] == "widget_html":
        if (expected, data["messageProfile"]) not in (
            ("diagram", "diagram-v1"),
            ("game", "game-v1"),
            ("visualization3d", "three-v1"),
            ("procedural-skill", "skill-v1"),
        ):
            raise SnapshotError("INVALID_OM_CLASSROOM")
        check_native_widget(data)
        if expected == "diagram" and data["config"] is not None:
            _check_diagram(data["config"])
        return
    if data["kind"] != expected:
        raise SnapshotError("INVALID_OM_CLASSROOM")
    if expected == "diagram":
        _check_diagram(data)
    elif expected == "simulation":
        _check_simulation(data)


def _check_code_lab(data: dict[str, Any]) -> None:
    if (
        data["runtimeId"] != CODE_RUNTIMES[data["language"]]
        or len({test["id"] for test in data["tests"]}) != len(data["tests"])
        or any("\r" in test["input"] or "\n" in test["input"] for test in data["tests"])
    ):
        raise SnapshotError("INVALID_OM_CLASSROOM")
    if data["language"] != "python":
        return
    try:
        tree = ast.parse(data["starterCode"])
    except (SyntaxError, ValueError, RecursionError):
        raise SnapshotError("INVALID_OM_CLASSROOM") from None
    definitions = [
        node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        and node.name == "solution"
    ]
    if len(definitions) != 1 or not isinstance(definitions[0], ast.FunctionDef):
        raise SnapshotError("INVALID_OM_CLASSROOM")
    function = definitions[0]
    args = function.args
    if (
        len(args.posonlyargs) + len(args.args) != 1
        or args.defaults
        or args.vararg
        or args.kwarg
        or args.kwonlyargs
        or function.decorator_list
    ):
        raise SnapshotError("INVALID_OM_CLASSROOM")


def check_code_source(scene: dict[str, Any], source: object) -> None:
    data = scene["content"].get("data", {})
    if data.get("kind") != "code_lab":
        if source is not None:
            raise PlaybackCheckError("INVALID_WIDGET", field="content")
        return
    if (
        not isinstance(source, dict)
        or set(source) != {"html", "solution"}
        or any(not isinstance(value, str) or not value.strip() for value in source.values())
    ):
        raise PlaybackCheckError("INVALID_WIDGET", field="content")
    if sha256(source["html"].encode()).hexdigest() != data["sha256"]:
        raise PlaybackCheckError("INVALID_WIDGET", field="content")
    reference = " ".join(source["solution"].split())
    public_text = [
        scene["title"],
        data["starterCode"],
        data["description"],
        *data["hints"],
        "\n".join(data["hints"]),
        *(value for test in data["tests"] for value in test.values()),
    ]
    if any(reference in " ".join(value.split()) for value in public_text):
        raise PlaybackCheckError("INVALID_WIDGET", field="content")
    guidance = [
        action[key] for action in scene["actions"] for key in ("text", "content") if key in action
    ]
    if any(reference in " ".join(value.split()) for value in [*guidance, " ".join(guidance)]):
        raise PlaybackCheckError("INVALID_WIDGET", field="actions")
    _check_size({"scene": scene, "source": source}, MAX_RESULT_BYTES)


def check_generated_course_size(artifact: dict[str, Any], sources: dict[str, Any]) -> None:
    if sources:
        _check_size({"artifact": artifact, "sources": sources}, MAX_COURSE_BYTES)


def _check_diagram(data: dict[str, Any]) -> None:
    ids = {node["id"] for node in data["nodes"]}
    if len(ids) != len(data["nodes"]) or ids != set(data["revealOrder"]):
        raise SnapshotError("INVALID_OM_CLASSROOM")
    connected = {node_id: set() for node_id in ids}
    edges: set[tuple[str, str]] = set()
    for edge in data["edges"]:
        start, end = edge["from"], edge["to"]
        if start not in ids or end not in ids or start == end or (start, end) in edges:
            raise SnapshotError("INVALID_OM_CLASSROOM")
        edges.add((start, end))
        connected[start].add(end)
        connected[end].add(start)
    pending = [data["revealOrder"][0]]
    seen: set[str] = set()
    while pending:
        node_id = pending.pop()
        if node_id not in seen:
            seen.add(node_id)
            pending.extend(connected[node_id] - seen)
    if seen != ids:
        raise SnapshotError("INVALID_OM_CLASSROOM")


def _valid_simulation_value(variable: dict[str, Any] | None, value: Any) -> bool:
    if variable is None:
        return False
    if "options" in variable:
        return any(value == option["value"] for option in variable["options"])
    return type(value) in (int, float) and variable["min"] <= value <= variable["max"]


def _check_simulation(data: dict[str, Any]) -> None:
    variables = {item["name"]: item for item in data["variables"]}
    if len(variables) != len(data["variables"]):
        raise SnapshotError("INVALID_OM_CLASSROOM")
    for variable in variables.values():
        if "options" in variable:
            options = variable["options"]
            if len({option["value"] for option in options}) != len(options):
                raise SnapshotError("INVALID_OM_CLASSROOM")
        elif variable["min"] >= variable["max"]:
            raise SnapshotError("INVALID_OM_CLASSROOM")
        if not _valid_simulation_value(variable, variable["default"]):
            raise SnapshotError("INVALID_OM_CLASSROOM")
    for preset in data.get("presets", []):
        if not all(
            _valid_simulation_value(variables.get(name), value)
            for name, value in preset["variables"].items()
        ):
            raise SnapshotError("INVALID_OM_CLASSROOM")
    comparison = data.get("comparison")
    if comparison is not None:
        source = variables.get(comparison["input"])
        choice = variables.get(comparison["choice"])
        if (
            not source
            or "options" in source
            or source["min"] < 0
            or not choice
            or "options" not in choice
            or len(comparison["rates"]) != len(choice["options"])
        ):
            raise SnapshotError("INVALID_OM_CLASSROOM")


def _check_widget_action(data: dict[str, Any], action: dict[str, Any]) -> None:
    kind = data["kind"]
    variables = {item["name"]: item for item in data.get("variables", [])}
    if kind == "widget_html" and data["messageProfile"] == "diagram-v1" and data["config"] is None:
        raise SnapshotError("INVALID_OM_CLASSROOM")
    if kind == "code_lab":
        if (
            action["type"] not in ("widget_highlight", "widget_annotation")
            or action["target"] not in CODE_LAB_TARGETS
        ):
            raise SnapshotError("INVALID_OM_CLASSROOM")
        return
    if kind in ("simulation_html", "widget_html"):
        targets = {f"#{target}" for target in data["targets"]}
    elif kind == "simulation":
        targets = {f"#{prefix}-{name}" for name in variables for prefix in ("variable", "value")}
        if "comparison" in data:
            targets.add("#simulation-comparison")
    elif kind == "diagram":
        targets = {f"#node-{node_id}" for node_id in data["revealOrder"]}
    else:
        targets = {"#assign-next", "#assign-head", "#chain", "#pointer-hint"}

    if action["type"] != "widget_setState":
        if action["target"] not in targets:
            raise SnapshotError("INVALID_OM_CLASSROOM")
        return
    state = action["state"]
    if kind == "head_insertion":
        valid = all(
            key in ("showHint", "reset") and type(value) is bool for key, value in state.items()
        )
    elif kind == "widget_html":
        valid = data["messageProfile"] == "diagram-v1" and all(
            key in data["config"]["revealOrder"] and type(value) is bool
            for key, value in state.items()
        )
    elif kind == "diagram":
        valid = set(state) == {"node"} and state["node"] in data["revealOrder"]
    else:
        valid = all(
            _valid_simulation_value(variables.get(name), value) for name, value in state.items()
        )
    if not valid:
        raise SnapshotError("INVALID_OM_CLASSROOM")


def admit_generated_scene(
    course_id: UUID, raw: dict[str, Any], *, admitted_tables: bool = False
) -> dict[str, Any]:
    _check_size(raw, MAX_RESULT_BYTES)
    # Select the scene variant first so an unrelated oneOf branch cannot
    # obscure the failing element/action. Only report schema-owned field names.
    validator = contract_validator("OmGeneratedScene")
    scene_type = raw.get("type")
    if scene_type == "slide":
        root = contract_validator("OmClassroom")
        validator = root.evolve(schema=root.schema["properties"]["scene"])
    elif scene_type == "quiz":
        validator = contract_validator("OmQuizScene")
    elif scene_type == "interactive":
        validator = contract_validator("OmInteractiveScene")
    error = best_match(validator.iter_errors(raw))
    if error is not None:
        path = list(error.absolute_path)
        location: dict[str, Any] = {}
        for target, name in (("elements", "element"), ("actions", "action")):
            if target in path:
                next_index = path.index(target) + 1
                if next_index < len(path) and type(path[next_index]) is int:
                    location[name] = path[next_index] + 1
        if path and path[-1] in get_args(FieldName):
            location["field"] = path[-1]
        raise PlaybackCheckError("INVALID_FIELDS", **location)
    scene = deepcopy(raw)
    if scene["stageId"] != str(course_id):
        raise PlaybackCheckError("SCENE_BINDING", field="stageId")
    if scene["type"] == "slide":
        element_ids = _admit_slide(scene, admitted_tables=admitted_tables)
    else:
        if scene["type"] == "quiz":
            _admit_quiz(scene)
        else:
            try:
                _admit_widget(scene["content"])
            except SnapshotError:
                raise PlaybackCheckError("INVALID_WIDGET", field="content") from None
        element_ids = set()
    for index, action in enumerate(scene["actions"], 1):
        if action["type"] == "speech":
            action.pop("audioRef", None)
        elif scene["type"] == "interactive":
            try:
                _check_widget_action(scene["content"]["data"], action)
            except SnapshotError:
                is_state = action["type"] == "widget_setState"
                raise PlaybackCheckError(
                    "INVALID_ACTION_STATE" if is_state else "INVALID_ACTION_TARGET",
                    action=index,
                    field="state" if is_state else "target",
                    action_type=action["type"],
                ) from None
        elif action["elementId"] not in element_ids:
            raise PlaybackCheckError("INVALID_ACTION_TARGET", action=index, field="elementId")
    if not any(
        action["type"] == "speech" and action["text"].strip() for action in scene["actions"]
    ):
        raise PlaybackCheckError("MISSING_NARRATION", field="actions")
    _check_size(scene, MAX_RESULT_BYTES)
    return scene


def bind_generated_scene(outline: dict[str, Any], scene: dict[str, Any]) -> None:
    for field, expected in (
        ("outlineId", outline["id"]),
        *((key, outline[key]) for key in ("order", "type", "title")),
    ):
        if scene[field] != expected:
            raise PlaybackCheckError("SCENE_BINDING", field=field)
    if (
        scene["type"] == "interactive"
        and outline.get("widget_type") != scene["content"]["widgetType"]
    ):
        raise PlaybackCheckError("SCENE_BINDING", field="widgetType")
    if scene["type"] == "interactive":
        data = scene["content"]["data"]
        if (
            data["kind"] == "code_lab"
            and data["language"] != str(outline.get("widget_language")).lower()
        ):
            raise PlaybackCheckError("SCENE_BINDING", field="language")
        if (
            data["kind"] == "widget_html"
            and data["messageProfile"] == "game-v1"
            and data["config"]["gameType"] != outline.get("game_type")
        ):
            raise PlaybackCheckError("SCENE_BINDING", field="widgetType")
        if (
            data["kind"] == "widget_html"
            and data["messageProfile"] == "three-v1"
            and data["config"]["visualizationType"] != outline.get("visualization_type")
        ):
            raise PlaybackCheckError("SCENE_BINDING", field="widgetType")


def diagram_explanation_id(course_id: UUID, outline: dict[str, Any]) -> str:
    return uuid5(course_id, f"diagram-explanation:{outline['id']}").hex


def diagram_explanation(
    course_id: UUID, outline: dict[str, Any], source: dict[str, Any],
) -> dict[str, Any]:
    title = outline["title"]
    material = [source.get("description"), *(source.get("keyPoints") or [])]
    points = list(dict.fromkeys(
        " ".join(point.split()) for point in material if isinstance(point, str) and point.strip()
    ))
    points = [point for point in points if point != title][:5]
    if not points:
        raise PlaybackCheckError("EMPTY_CONTENT", field="content")
    partial = [point[:170] for point in points]
    markup = "".join(f"<p>{escape(point)}</p>" for point in partial)
    ident = diagram_explanation_id(course_id, outline)
    return {
        "scene": {
            "id": ident, "stageId": str(course_id), "outlineId": outline["id"],
            "type": "slide", "order": outline["order"], "title": title,
            "content": {"type": "slide", "canvas": {
                "id": ident, "viewportSize": 1000, "viewportRatio": 0.5625,
                "theme": {"fontColor": "#222222", "themeColors": ["#4f46e5"]},
                "elements": [
                    {"id": "heading", "type": "text", "left": 54, "top": 38,
                     "width": 892, "height": 95, "content": f"<h2>讲解版 · {escape(title)}</h2>"},
                    {"id": "explanation", "type": "text", "left": 54, "top": 146,
                     "width": 892, "height": 376, "content": markup},
                ],
            }},
            "actions": [{"id": "narration", "type": "speech",
                         "text": "。".join((title, *partial))}],
        }
    }


def explanation_outline(outline: dict[str, Any]) -> dict[str, Any]:
    result = {key: value for key, value in outline.items() if key != "widget_type"}
    return {**result, "type": "slide"}


def delivered_outline(
    course_id: UUID, outline: dict[str, Any], scene: dict[str, Any],
) -> dict[str, Any]:
    if (
        outline.get("widget_type") == "diagram" and outline["type"] == "interactive"
        and scene.get("type") == "slide"
        and scene["id"] == diagram_explanation_id(course_id, outline)
    ):
        return explanation_outline(outline)
    return outline


def generated_classroom_prefix(
    course_id: UUID, plan: dict[str, Any], scenes: list[dict[str, Any]]
) -> dict[str, Any]:
    """Project the durable, admitted scene prefix without publishing a complete course."""
    validate("OmCoursePlan", plan)
    outlines = plan["outlines"]
    if (
        len(scenes) > len(outlines)
        or len({outline["id"] for outline in outlines}) != len(outlines)
        or any(outline["order"] != order for order, outline in enumerate(outlines, 1))
        or len({scene["id"] for scene in scenes}) != len(scenes)
    ):
        raise PlaybackCheckError("COURSE_STRUCTURE")
    projected = list(outlines)
    for index, (outline, scene) in enumerate(zip(outlines, scenes)):
        if scene["stageId"] != str(course_id):
            raise PlaybackCheckError("SCENE_BINDING", field="stageId")
        projected[index] = delivered_outline(course_id, outline, scene)
        bind_generated_scene(projected[index], scene)
    artifact = {
        "title": plan["title"],
        "language_directive": plan["language_directive"],
        "outlines": projected,
        "scenes": scenes,
    }
    _check_size(artifact, MAX_COURSE_BYTES)
    return artifact


def admit_generated_classroom(
    course_id: UUID, result: dict[str, Any], *, admitted_tables: bool = False
) -> dict[str, Any]:
    whole = "scenes" in result or "outlines" in result
    _check_size(result, MAX_COURSE_BYTES if whole else MAX_RESULT_BYTES)
    if result.get("type") != "result" or (whole and "scene" in result):
        raise SnapshotError("INVALID_OM_CLASSROOM")
    artifact = {
        "title": result.get("courseTitle"),
        "language_directive": result.get("languageDirective"),
        **(
            {"outlines": result.get("outlines"), "scenes": result.get("scenes")}
            if whole
            else {"scene": result.get("scene")}
        ),
    }
    validate("OmClassroom", artifact)
    if not whole:
        artifact["scene"] = admit_generated_scene(
            course_id, artifact["scene"], admitted_tables=admitted_tables
        )
        return artifact
    outlines, scenes = artifact["outlines"], artifact["scenes"]
    if len(outlines) != len(scenes) or len({outline["id"] for outline in outlines}) != len(
        outlines
    ):
        raise SnapshotError("INVALID_OM_CLASSROOM")
    if len({scene["id"] for scene in scenes}) != len(scenes):
        raise SnapshotError("INVALID_OM_CLASSROOM")
    for order, (outline, scene) in enumerate(zip(outlines, scenes, strict=True), start=1):
        if outline["order"] != order:
            raise SnapshotError("INVALID_OM_CLASSROOM")
        bind_generated_scene(outline, scene)
    artifact["scenes"] = [
        admit_generated_scene(course_id, scene, admitted_tables=admitted_tables) for scene in scenes
    ]
    return artifact


async def save_generated_classroom(
    db: AsyncSession,
    owner_id: UUID,
    course_id: UUID,
    goal: str,
    result: dict[str, Any],
    *,
    admitted_tables: bool = False,
    prepare_quiz: bool = False,
) -> None:
    """Insert the completed course atomically and allow an identical import to be replayed."""
    if not goal.strip() or len(goal) > 4000:
        raise SnapshotError("INVALID_OM_CLASSROOM")
    artifact = admit_generated_classroom(course_id, result, admitted_tables=admitted_tables)
    if await db.scalar(select(User.id).where(User.id == owner_id)) is None:
        raise SnapshotError("NOT_FOUND")
    inserted = await db.scalar(
        insert(FreeCourse)
        .values(id=course_id, user_id=owner_id, original_goal=goal, generated_classroom=artifact)
        .on_conflict_do_nothing(index_elements=[FreeCourse.id])
        .returning(FreeCourse.id)
    )
    if inserted is not None:
        await notify_topic_publication(db, course_id, goal, artifact, auto_prepare=prepare_quiz)
        return
    existing = await db.scalar(
        select(FreeCourse).where(FreeCourse.id == course_id, FreeCourse.user_id == owner_id)
    )
    if existing is None:
        raise SnapshotError("NOT_FOUND")
    if existing.original_goal != goal or existing.generated_classroom != artifact:
        raise SnapshotError("OM_CLASSROOM_ALREADY_EXISTS")
    await notify_topic_publication(db, course_id, goal, artifact)
