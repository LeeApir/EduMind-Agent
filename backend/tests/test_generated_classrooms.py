"""Private storage and projections for assembled embedded-engine slides."""

from hashlib import sha256
from html import unescape
from uuid import uuid4

import pytest
import test_free_course_api
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from test_account_isolation import register
from test_accounts import client as account_client
from test_free_course_api import dbwork

from app.main import app
from app.models.course_generation_job import CourseGenerationJob
from app.models.free_course import FreeCourse
from app.services.free_course_snapshots import SnapshotError
from app.services.generated_classrooms import (
    admit_generated_classroom,
    check_code_source,
    save_generated_classroom,
)
from app.services.playback_diagnostics import PlaybackCheckError


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv("EDUMIND_DATABASE_URL", test_free_course_api.database_url())
    monkeypatch.setenv("EDUMIND_PRODUCT_MODE", "catalog_only")
    clients = []

    def account():
        client = account_client()
        clients.append(client)
        return client, register(client), client.headers

    yield account
    for client in clients:
        client.close()


migrate = test_free_course_api.migrate


def artifact(course_id, title):
    return {
        "type": "result",
        "courseTitle": title,
        "languageDirective": "中文授课",
        "scene": {
            "id": "scene-a",
            "stageId": str(course_id),
            "outlineId": "slide-a",
            "order": 1,
            "type": "slide",
            "title": title,
            "content": {
                "type": "slide",
                "canvas": {
                    "id": "canvas-a",
                    "viewportSize": 1000,
                    "viewportRatio": 0.5625,
                    "theme": {"fontColor": "#222", "themeColors": ["#eef"]},
                    "elements": [
                        {
                            "id": "text-a",
                            "type": "text",
                            "left": 50,
                            "top": 50,
                            "width": 600,
                            "height": 60,
                            "content": f'<p style="color: blue">{title}</p>',
                        }
                    ],
                },
            },
            "actions": [
                {"id": "effect", "type": "spotlight", "elementId": "text-a"},
                {"id": "narration", "type": "speech", "text": f"讲解{title}"},
            ],
        },
    }


def test_native_code_keeps_source_as_data():
    course_id = uuid4()
    result = artifact(course_id, "头插 C 代码")
    canvas = result["scene"]["content"]["canvas"]
    lines = [
        {"id": "first", "content": "#include <stdio.h>"},
        {"id": "second", "content": 'printf("<script>literal</script>");'},
    ]
    code = dict(
        canvas["elements"][0],
        id="code-a",
        type="code",
        language="c",
        lines=lines,
        fileName="list.c",
        src="https://example.invalid",
    )
    canvas["elements"].append(code)
    admitted = admit_generated_classroom(course_id, result)
    checked = admitted["scene"]["content"]["canvas"]["elements"][1]
    assert checked["lines"] == lines and checked["fileName"] == "list.c"
    assert "src" not in checked
    lines[1]["id"] = lines[0]["id"]
    with pytest.raises(SnapshotError):
        admit_generated_classroom(course_id, result)


def test_native_table_checks_merges_and_escapes_plain_text():
    course_id = uuid4()
    result = artifact(course_id, "表格")
    elements = result["scene"]["content"]["canvas"]["elements"]
    table = dict(
        elements[0],
        id="table-a",
        type="table",
        colWidths=[0.5, 0.5],
        data=[
            [{"id": "header", "text": "<b>合并标题</b><script>hidden</script>", "colspan": 2}],
            [{"id": "left", "text": "左", "rowspan": 2}, {"id": "right", "text": "右"}],
            [{"id": "last", "text": "下"}],
        ],
    )
    elements.append(table)
    admitted = admit_generated_classroom(course_id, result)
    checked = admitted["scene"]["content"]["canvas"]["elements"][1]
    assert unescape(checked["data"][0][0]["text"]) == table["data"][0][0]["text"]
    assert "<script>" not in checked["data"][0][0]["text"]
    # Previously admitted HTML remains valid and is cleaned again on reads
    # before an existing checkpoint is published.
    historical = admit_generated_classroom(course_id, result, admitted_tables=True)
    old = historical["scene"]["content"]["canvas"]["elements"][1]
    assert old["data"][0][0]["text"] == "<b>合并标题</b>"
    assert admit_generated_classroom(
        course_id, {"type": "result", "courseTitle": result["courseTitle"],
                    "languageDirective": result["languageDirective"], "scene": historical["scene"]},
        admitted_tables=True,
    ) == historical
    assert checked["data"][1][0]["rowspan"] == 2
    table["data"][2][0]["colspan"] = 2
    with pytest.raises(SnapshotError):
        admit_generated_classroom(course_id, result)


def test_native_chart_checks_data_dimensions_and_palette():
    course_id = uuid4()
    result = artifact(course_id, "图表")
    elements = result["scene"]["content"]["canvas"]["elements"]
    data = {"labels": ["一", "二"], "legends": ["计数"], "series": [[4, 7]]}
    chart = dict(
        elements[0],
        id="chart-a",
        type="chart",
        chartType="bar",
        data=data,
        themeColors=["#39a"],
        options={"arbitrary": "ignored"},
    )
    elements.append(chart)
    admitted = admit_generated_classroom(course_id, result)
    checked = admitted["scene"]["content"]["canvas"]["elements"][1]
    assert checked["data"] == data and "options" not in checked
    chart["data"]["series"][0].append(9)
    with pytest.raises(SnapshotError):
        admit_generated_classroom(course_id, result)


def save(owner, course_id, goal, result):
    async def work(sessions):
        async with sessions.begin() as db:
            await save_generated_classroom(db, owner, course_id, goal, result)

    dbwork(work)


def test_local_workspace_merges_only_explicit_om_courses_and_jobs(api):
    from scripts.local_om_workspace import merge_saved_om_courses

    anchor, private, untouched = [uuid4() for _ in range(3)]
    target_client, target_owner, _ = api()
    source_client, source_owner, _ = api()
    for cid, owner in [(anchor, target_owner), (private, source_owner), (untouched, source_owner)]:
        save(owner, cid, "课程", artifact(cid, "课程"))

    async def seed(sessions):
        async with sessions.begin() as db:
            for cid, owner in [
                (anchor, target_owner), (private, source_owner), (untouched, source_owner),
            ]:
                db.add(CourseGenerationJob(
                    id=uuid4(), user_id=owner, course_id=cid, published_course_id=cid,
                    state="succeeded", goal="课程", idempotency_key=str(cid),
                    progress={"call_limit": 7, "calls_used": 3},
                ))

    async def move(sessions, *, apply):
        async with sessions.begin() as db:
            return await merge_saved_om_courses(db, anchor, [anchor, private], apply=apply)

    async def unaudited(sessions):
        async with sessions.begin() as db:
            await db.execute(
                update(FreeCourse).where(FreeCourse.id == private).values(user_id=target_owner)
            )

    dbwork(seed)
    with pytest.raises(IntegrityError, match="free course origin is immutable"):
        dbwork(unaudited)
    path = f"/api/free-courses/{private}"
    job_path = f"/api/om-course-jobs/{private}"
    original = source_client.get(path).json()
    job = source_client.get(job_path).json()
    assert dbwork(lambda sessions: move(sessions, apply=False))["owner"] == str(target_owner)
    assert target_client.get(path).status_code == 404
    assert len(dbwork(lambda sessions: move(sessions, apply=True))["changes"]) == 1
    assert target_client.get(path).json() == original
    assert target_client.get(job_path).json() == job
    assert source_client.get(path).status_code == 404
    assert source_client.get(job_path).status_code == 404
    assert source_client.get(f"/api/free-courses/{untouched}").status_code == 200
    assert dbwork(lambda sessions: move(sessions, apply=True))["changes"] == []


def test_latest_private_course_routes_read_independent_artifacts(api, monkeypatch):
    monkeypatch.setenv("EDUMIND_PRODUCT_MODE", "catalog_only")
    client, owner, _ = api()
    other, _, _ = api()
    ids = [uuid4(), uuid4()]
    titles = ["队首变化", "头插顺序"]
    for course_id, title in zip(ids, titles, strict=True):
        save(owner, course_id, title, artifact(course_id, title))

    with TestClient(app, base_url="https://testserver", cookies=dict(client.cookies)) as reopened:
        for course_id, title in zip(ids, titles, strict=True):
            response = reopened.get(f"/api/free-courses/{course_id}")
            assert response.status_code == 200
            assert response.headers["Cache-Control"] == "no-store"
            course = response.json()
            assert course["head"] is None and course["endorsement"] == "unendorsed"
            classroom = course["om_classroom"]
            assert classroom["title"] == title and classroom["scene"]["stageId"] == str(course_id)
            assert classroom["scene"]["actions"][1]["text"] == f"讲解{title}"
            assert other.get(f"/api/free-courses/{course_id}").status_code == 404

    result = client.get("/api/free-courses").json()
    assert {c["om_classroom_title"] for c in result["items"]} == set(titles)
    assert all("om_classroom" not in c for c in result["items"])
    assert other.get("/api/free-courses").json()["items"] == []


def test_import_sanitizes_html_and_refuses_write_conflicts(api):
    client, owner, _ = api()
    _, other, _ = api()
    course_id = uuid4()
    result = artifact(course_id, "队首变化")
    element = result["scene"]["content"]["canvas"]["elements"][0]
    element["content"] = (
        '<p style="color: blue" data-fixture="disallowed"><b>队首</b>'
        '<a href="/private">B</a><script>drop-me</script></p>'
    )
    save(owner, course_id, "观察队首", result)
    save(owner, course_id, "观察队首", result)
    with pytest.raises(SnapshotError, match="NOT_FOUND"):
        save(other, course_id, "观察队首", result)
    with pytest.raises(SnapshotError, match="OM_CLASSROOM_ALREADY_EXISTS"):
        save(owner, course_id, "观察队首", artifact(course_id, "另一门课"))

    stored = client.get(f"/api/free-courses/{course_id}").json()["om_classroom"]
    saved_content = stored["scene"]["content"]["canvas"]["elements"][0]["content"]
    assert saved_content == '<p style="color:blue"><b>队首</b>B</p>'


@pytest.mark.parametrize("defect", ["bad_binding", "external_image", "incomplete", "broken_action"])
def test_invalid_artifacts_create_no_course(api, defect):
    client, owner, _ = api()
    course_id = uuid4()
    result = artifact(course_id, "队首变化")
    if defect == "bad_binding":
        result["scene"]["stageId"] = str(uuid4())
    elif defect == "external_image":
        result["scene"]["content"]["canvas"]["elements"][0].update(
            type="image", src="/api/free-courses/other"
        )
    elif defect == "broken_action":
        result["scene"]["actions"][0]["elementId"] = "missing"
    else:
        result["type"] = "error"
    with pytest.raises(SnapshotError, match="INVALID_"):
        save(owner, course_id, "观察队首", result)
    assert client.get(f"/api/free-courses/{course_id}").status_code == 404


def widget_artifact(course_id, title, widget_type="code", data=None):
    scene = artifact(course_id, title)["scene"]
    scene.update(
        type="interactive",
        content={
            "type": "interactive",
            "widgetType": widget_type,
            "data": data or {"kind": "head_insertion", "values": [4, 7]},
        },
        actions=[{"id": "speech", "type": "speech", "text": "请选择指针赋值顺序。"}],
    )
    outline = {
        "id": scene["outlineId"], "type": scene["type"], "title": title,
        "order": 1, "widget_type": widget_type,
    }
    return {
        "type": "result", "courseTitle": title, "languageDirective": "中文授课",
        "outlines": [outline], "scenes": [scene],
    }


def test_interactive_admits_only_bound_data_and_speech(api):
    client, owner, _ = api()
    course_id = uuid4()
    result = widget_artifact(course_id, "头插顺序")
    save(owner, course_id, "头插顺序", result)
    stored = client.get(f"/api/free-courses/{course_id}").json()["om_classroom"]
    assert stored["scenes"] == result["scenes"]
    result["scenes"][0]["content"]["html"] = "<script>invalid</script>"
    with pytest.raises(SnapshotError):
        admit_generated_classroom(course_id, result)
    del result["scenes"][0]["content"]["html"]
    result["outlines"][0]["widget_type"] = "simulation"
    with pytest.raises(SnapshotError):
        admit_generated_classroom(course_id, result)


def test_simulation_checks_range_and_preset_bindings():
    course_id = uuid4()
    data = {
        "kind": "simulation", "concept": "角度", "description": "",
        "variables": [
            {"name": "angle", "label": "角度", "min": 0, "max": 90, "default": 45, "unit": "°"},
        ],
        "presets": [{"name": "低角度", "variables": {"angle": 30}}],
    }
    result = widget_artifact(course_id, "参数探索", "simulation", data)
    assert admit_generated_classroom(course_id, result)["scenes"][0]["content"]["data"] == data
    data["presets"][0]["variables"]["angle"] = 91
    with pytest.raises(SnapshotError):
        admit_generated_classroom(course_id, result)


def test_native_simulation_preserves_source_and_binds_actions(api):
    client, owner, _ = api()
    course_id = uuid4()
    data = {
        "kind": "simulation_html",
        "html": (
            '<html><body><button id="start">开始</button>'
            '<script>/* inline */</script></body></html>\n'
        ),
        "targets": ["start"],
        "eventHashes": [],
        "variables": [],
    }
    result = widget_artifact(course_id, "混沌摆", "simulation", data)
    actions = result["scenes"][0]["actions"]
    focus = {"id": "focus", "type": "widget_highlight", "target": "#start"}
    actions.append(focus)
    save(owner, course_id, "混沌摆", result)
    stored = client.get(f"/api/free-courses/{course_id}").json()["om_classroom"]
    assert stored["scenes"][0]["content"]["data"] == data
    focus["target"] = "#from-another-scene"
    with pytest.raises(SnapshotError):
        admit_generated_classroom(course_id, result)
    focus["target"] = "#start"
    actions.append({"id": "state", "type": "widget_setState", "state": {"undeclared": 1}})
    with pytest.raises(SnapshotError):
        admit_generated_classroom(course_id, result)


def test_diagram_requires_resolved_connected_edges_and_exact_reveal_order():
    course_id = uuid4()
    data = {
        "kind": "diagram",
        "nodes": [
            {"id": "first", "label": "起点", "icon": "", "details": "第一步"},
            {"id": "second", "label": "终点", "icon": "", "details": "第二步"},
        ],
        "edges": [{"from": "first", "to": "second", "label": "指向"}],
        "revealOrder": ["first", "second"],
    }
    result = widget_artifact(course_id, "流程图", "diagram", data)
    assert admit_generated_classroom(course_id, result)["scenes"][0]["content"]["data"] == data
    for target in ["missing", "first"]:
        data["edges"][0]["to"] = target
        with pytest.raises(SnapshotError):
            admit_generated_classroom(course_id, result)


def test_widget_actions_only_admit_bound_targets_and_state():
    course_id = uuid4()
    result = widget_artifact(course_id, "头插顺序")
    scene = result["scenes"][0]
    state = {"id": "state", "type": "widget_setState", "state": {"showHint": True}}
    target = {
        "id": "note", "type": "widget_annotation", "target": "#assign-next", "content": "先连接",
    }
    scene["actions"] += [state, target]
    assert admit_generated_classroom(course_id, result)["scenes"][0]["actions"] == scene["actions"]
    target["target"] = "#unknown"
    with pytest.raises(SnapshotError):
        admit_generated_classroom(course_id, result)
    target["target"] = "#assign-next"
    state["state"] = {"run": True}
    with pytest.raises(SnapshotError):
        admit_generated_classroom(course_id, result)


@pytest.mark.parametrize(("kind", "shown"), [("pie", 1), ("ring", 1), ("scatter", 2)])
def test_chart_rejects_series_that_the_bundled_renderer_would_discard(kind, shown):
    course_id = uuid4()
    result = artifact(course_id, "图表")
    data = {"labels": ["一", "二"], "legends": [], "series": []}
    elements = result["scene"]["content"]["canvas"]["elements"]
    elements.append(dict(
        elements[0], id="chart-a", type="chart", chartType=kind, data=data, themeColors=["#39a"],
    ))
    for _ in range(shown):
        data["legends"].append(f"序列{len(data['series']) + 1}")
        data["series"].append([4, 7])
    canvas = admit_generated_classroom(course_id, result)["scene"]["content"]["canvas"]
    assert canvas["elements"][1]["data"] == data
    data["legends"].append("额外序列")
    data["series"].append([1, 2])
    with pytest.raises(SnapshotError):
        admit_generated_classroom(course_id, result)


def test_simulation_choice_and_comparison_validate_presets_and_teacher_state():
    course_id = uuid4()
    data = {
        "kind": "simulation", "concept": "上下文切换", "description": "对照选项和次数。",
        "variables": [
            {"name": "count", "label": "次数", "min": 1, "max": 100, "default": 10, "unit": ""},
            {
                "name": "mode", "label": "切换类型", "default": "thread",
                "options": [
                    {"value": "process", "label": "进程"}, {"value": "thread", "label": "线程"},
                ],
            },
        ],
        "presets": [{"name": "进程", "variables": {"mode": "process"}}],
        "comparison": {
            "label": "示意开销", "unit": "单位", "note": "假设值。",
            "input": "count", "choice": "mode", "rates": [4, 1],
        },
    }
    result = widget_artifact(course_id, "切换开销", "simulation", data)
    actions = result["scenes"][0]["actions"]
    actions.extend([
        {"id": "state", "type": "widget_setState", "state": {"mode": "process"}},
        {"id": "focus", "type": "widget_highlight", "target": "#simulation-comparison"},
    ])
    checked = admit_generated_classroom(course_id, result)["scenes"][0]
    assert checked["content"]["data"] == data and checked["actions"] == actions
    for action_value in ["unknown", 1]:
        actions[1]["state"]["mode"] = action_value
        with pytest.raises(SnapshotError):
            admit_generated_classroom(course_id, result)
    actions[1]["state"]["mode"] = "process"
    data["comparison"]["input"] = "mode"
    with pytest.raises(SnapshotError):
        admit_generated_classroom(course_id, result)


def matrix_elements():
    """Fixed teaching values; matrix rows intentionally contain numeric JSON cells."""
    def table(name, rows, x, y, width=430, height=160):
        columns = len(rows[0])
        return {
            "type": "table", "id": name, "left": x, "top": y,
            "width": width, "height": height, "cellMinHeight": 32,
            "colWidths": [1 / columns] * columns,
            "data": [[{"id": f"{name}-{r}-{c}", "text": value,
                       **({"style": {"bold": True, "color": "#123456"}} if r == 0 else {})}
                      for c, value in enumerate(row)] for r, row in enumerate(rows)],
            "outline": {"width": 1, "style": "solid", "color": "#333"},
        }

    return [
        table("max", [["Max", "A", "B", "C"], ["P0", 7, 5, 3], ["P1", 3, 2, 2]], 40, 100),
        table("allocation", [["Allocation", "A", "B", "C"], ["P0", 0, 1, 0],
                             ["P1", 2, 0, 0]], 510, 100),
        table("need", [["Need", "A", "B", "C"], ["P0", 7, 4, 3], ["P1", 1, 2, 2]], 40, 300),
        table("available", [["Available", "A", "B", "C"], ["", 3, 3, 2]], 510, 300),
    ]


def test_table_template_requires_explicit_coverage_and_preserves_merges():
    from app.services.playback_diagnostics import PlaybackCheckError

    cid = uuid4()
    result = artifact(cid, "表格")
    template = {
        "id": "table_001", "type": "table", "left": 100, "top": 150,
        "width": 600, "height": 180, "colWidths": [.25] * 4,
        "data": [[{"id": "c1", "colspan": 1, "rowspan": 1, "text": "Header"}]],
        "outline": {"width": 2, "style": "solid", "color": "#eeece1"},
    }
    result["scene"]["content"]["canvas"]["elements"].append(template)
    with pytest.raises(PlaybackCheckError) as missing:
        admit_generated_classroom(cid, result)
    assert missing.value.diagnostic.reason == "TABLE_MISSING_COLUMNS"
    template["data"][0][0]["colspan"] = 4
    admitted = admit_generated_classroom(cid, result)
    cell = admitted["scene"]["content"]["canvas"]["elements"][1]["data"][0][0]
    assert cell == template["data"][0][0]
    template["data"][0][0]["colspan"] = 5
    with pytest.raises(PlaybackCheckError):
        admit_generated_classroom(cid, result)


def test_matrix_numbers_are_normalized_without_changing_cells_or_actions():
    cid = uuid4()
    result = artifact(cid, "资源矩阵")
    matrices = matrix_elements()
    scene = result["scene"]
    scene["content"]["canvas"]["elements"].extend(matrices)
    scene["actions"][0]["elementId"] = "need"
    admitted = admit_generated_classroom(cid, result)
    checked = admitted["scene"]["content"]["canvas"]["elements"][1:]
    assert admitted["scene"]["actions"] == scene["actions"]
    for original, saved in zip(matrices, checked, strict=True):
        assert original["colWidths"] == saved["colWidths"]
        for row, read in zip(original["data"], saved["data"], strict=True):
            assert [c["text"] for c in read] == [str(c["text"]) for c in row]
            assert [c["id"] for c in read] == [c["id"] for c in row]
            assert all(c["colspan"] == c["rowspan"] == 1 for c in read)
            assert read[0].get("style") == row[0].get("style")
    for invalid in (None, True, 2**53, {}):
        matrices[0]["data"][1][1]["text"] = invalid
        with pytest.raises(SnapshotError):
            admit_generated_classroom(cid, result)


def test_table_comparisons_and_literal_entities_survive_admission_and_publication():
    cid = uuid4()
    result = artifact(cid, "条件比较")
    values = ["a<b", "x<y && y<z", "a >= b", "A & B", "&lt;", "<img src=x onerror=alert(1)>"]
    element = dict(
        result["scene"]["content"]["canvas"]["elements"][0],
        id="table", type="table", colWidths=[1],
        data=[[{"id": f"cell-{i}", "text": text}] for i, text in enumerate(values)],
    )
    result["scene"]["content"]["canvas"]["elements"].append(element)
    artifact_value = admit_generated_classroom(cid, result)
    table = artifact_value["scene"]["content"]["canvas"]["elements"][1]
    assert [unescape(row[0]["text"]) for row in table["data"]] == values
    assert all("<" not in row[0]["text"] for row in table["data"])
    result["scene"] = artifact_value["scene"]
    assert admit_generated_classroom(cid, result, admitted_tables=True) == artifact_value


def test_native_widget_manifest_and_teacher_binding(api):
    import hashlib
    import json

    client, owner, _ = api()
    cid = uuid4()
    config = {"type": "diagram", "edges": [], "revealOrder": ["x"],
              "nodes": [{"id": "x", "label": "X", "details": "d", "icon": ""}]}
    html = ('<html><body><button id="node-x">X</button>'
            '<script type="application/json" id="widget-config">' + json.dumps(config)
            + '</script><script>document.querySelector("button").onclick = function(){'
            'this.textContent="d"}</script></body></html>')
    data = {
        "kind": "widget_html", "version": 1, "config": config, "html": html,
        "sha256": hashlib.sha256(html.encode()).hexdigest(), "messageProfile": "diagram-v1",
        "assetSet": "inline-v1", "targets": ["node-x"], "eventHashes": [],
    }
    result = widget_artifact(cid, "图解", "diagram", data)
    actions = result["scenes"][0]["actions"]
    actions.append({"type": "widget_setState", "id": "show", "state": {"x": True}})
    save(owner, cid, "图解", result)
    stored = client.get(f"/api/free-courses/{cid}").json()["om_classroom"]
    assert stored["scenes"][0]["content"]["data"] == data
    for key, bad in [
        ("html", html + " "), ("version", 2), ("targets", ["other"]),
        ("config", {**config, "type": "simulation"}), ("eventHashes", ["a"*43+"="]),
    ]:
        data[key], original = bad, data[key]
        with pytest.raises(SnapshotError):
            admit_generated_classroom(cid, result)
        data[key] = original
    actions[-1]["state"] = {"other": True}
    with pytest.raises(SnapshotError):
        admit_generated_classroom(cid, result)


@pytest.mark.parametrize("mode", ["listener", "bracket", "dynamic"])
def test_standalone_diagram_manifest_round_trip(api, mode):
    from hashlib import sha256

    client, owner, _ = api()
    cid = uuid4()
    markup = '<svg><text id="step">A</text></svg>'
    targets = ["step", "next"]
    draw = ""
    if mode == "dynamic":
        markup = "<svg></svg>"
        targets = ["next"]
        draw = (
            'const step = document.createElementNS("http://www.w3.org/2000/svg", "text");'
            'step.id="step";step.textContent="A";document.querySelector("svg").appendChild(step);'
        )
    event = 'document.getElementById("next")'
    effect = 'document.getElementById("step").textContent="B";'
    binding = (
        event + '.addEventListener("click", () => {' + effect + '});'
        if mode == "listener"
        else event + '["onclick"] = () => {' + effect + '};'
    )
    html = (
        '<html><body>' + markup + '<button id="next">下一步</button>'
        '<script id="widget-config" type="application/json">malformed optional data</script>'
        '<script>' + draw + binding + '</script></body></html>'
    )
    data = {
        "kind": "widget_html", "version": 1, "config": None, "html": html,
        "sha256": sha256(html.encode()).hexdigest(), "messageProfile": "diagram-v1",
        "assetSet": "inline-v1", "targets": targets, "eventHashes": [],
    }
    result = widget_artifact(cid, "独立图解", "diagram", data)
    save(owner, cid, "独立图解", result)
    stored = client.get(f"/api/free-courses/{cid}").json()["om_classroom"]["scenes"][0]
    assert stored["content"]["data"] == data
    assert [action["type"] for action in stored["actions"]] == ["speech"]
    for action in [
        {"type": "widget_highlight", "id": "show", "target": "#step"},
        {"type": "widget_setState", "id": "state", "state": {"step": True}},
    ]:
        result["scenes"][0]["actions"].append(action)
        with pytest.raises(SnapshotError):
            admit_generated_classroom(cid, result)
        result["scenes"][0]["actions"].pop()
    for bad in (
        {"targets": ["step"]},
        {"eventHashes": ["a" * 43 + "="]},
        {"sha256": "0" * 64},
        {"messageProfile": "game-v1"},
        {"assetSet": "three-0.160.0-inline-v1"},
        {"version": 2},
    ):
        result["scenes"][0]["content"]["data"] = {**data, **bad}
        with pytest.raises(SnapshotError):
            admit_generated_classroom(cid, result)
    for damaged in (
        html.replace("<svg>", "<iframe></iframe><svg>"),
        html.replace("<svg>", '<style>@import "/external";</style><svg>'),
        html.replace("</html>", ""),
        html.replace('id="next"', 'id="step"'),
        html.replace('<script>' + draw + binding + '</script>', ""),
    ):
        result["scenes"][0]["content"]["data"] = {
            **data, "html": damaged, "sha256": sha256(damaged.encode()).hexdigest(),
        }
        with pytest.raises(SnapshotError):
            admit_generated_classroom(cid, result)

@pytest.mark.parametrize(
    "starter, passes",
    [
        ("def solution(text, /):\n    return text", True),
        ("def solution(text, *extra):\n    return text", False),
        ("def solution(*, text):\n    return text", False),
        ("def solution(text=''):\n    return text", False),
        ("async def solution(text):\n    return text", False),
    ],
)
def test_code_lab_admits_only_an_unambiguous_python_entry(starter, passes):
    cid = uuid4()
    data = {
        "kind": "code_lab",
        "version": 1,
        "language": "python",
        "runtimeId": "pyodide-0.27.7",
        "sha256": "1" * 64,
        "description": "处理文本",
        "starterCode": starter,
        "hints": [],
        "tests": [{"id": "plain", "input": "", "expected": "", "description": "空输入"}],
    }
    result = widget_artifact(cid, "文本练习", "code", data)
    result["outlines"][0]["widget_language"] = "python"
    if passes:
        assert admit_generated_classroom(cid, result)["scenes"][0]["content"]["data"] == data
    else:
        with pytest.raises(SnapshotError):
            admit_generated_classroom(cid, result)


def test_code_lab_checks_final_guidance_for_private_reference():
    cid = uuid4()
    html = "<html><body>Private editor</body></html>"
    solution = "def solution(text):\n    return text.upper()"
    data = {
        "kind": "code_lab",
        "version": 1,
        "language": "python",
        "runtimeId": "pyodide-0.27.7",
        "sha256": sha256(html.encode()).hexdigest(),
        "description": "处理文本",
        "starterCode": "def solution(text):\n    pass",
        "hints": ["先处理空输入。"],
        "tests": [{"id": "plain", "input": "", "expected": "", "description": "空输入"}],
    }
    artifact = widget_artifact(cid, "文本练习", "code", data)
    artifact["outlines"][0]["widget_language"] = "python"
    scene = admit_generated_classroom(cid, artifact)["scenes"][0]
    source = {"html": html, "solution": solution}
    check_code_source(scene, source)
    scene["actions"].extend([
        {"id": "caption", "type": "speech", "text": "def solution(text):"},
        {
            "id": "hint", "type": "widget_annotation", "target": "#code-editor",
            "content": "return text.upper()",
        },
    ])
    with pytest.raises(PlaybackCheckError) as rejected:
        check_code_source(scene, source)
    assert rejected.value.diagnostic.model_dump(exclude_none=True) == {
        "reason": "INVALID_WIDGET", "field": "actions",
    }


def test_native_game_binds_source_subtype_and_teacher_targets():
    import json

    course_id = uuid4()
    config = {
        "type": "game",
        "gameType": "puzzle",
        "description": "交换数字以排序",
        "gameConfig": {"controls": ["swap"], "successCondition": "两个数升序"},
    }
    html = (
        '<html><body><button id="swap">交换</button>'
        '<script type="application/json" id="widget-config">'
        + json.dumps(config, ensure_ascii=False)
        + "</script>"
        '<script>document.getElementById("swap").onclick = () => {};'
        'window.addEventListener("message", event => {});</script></body></html>'
    )
    data = {
        "kind": "widget_html",
        "version": 1,
        "html": html,
        "sha256": sha256(html.encode()).hexdigest(),
        "assetSet": "inline-v1",
        "messageProfile": "game-v1",
        "config": config,
        "targets": ["swap"],
        "eventHashes": [],
    }
    result = widget_artifact(course_id, "排序", "game", data)
    outline, scene = result["outlines"][0], result["scenes"][0]
    outline["game_type"] = "puzzle"
    scene["actions"].append({"id": "guide", "type": "widget_highlight", "target": "#swap"})
    assert admit_generated_classroom(course_id, result)["scenes"][0]["content"]["data"] == data

    outline["game_type"] = "card"
    with pytest.raises(PlaybackCheckError):
        admit_generated_classroom(course_id, result)
    outline["game_type"] = "puzzle"
    data["config"] = {**config, "description": "和原件不一致"}
    with pytest.raises(PlaybackCheckError):
        admit_generated_classroom(course_id, result)
    data["config"] = config
    scene["actions"].append({"id": "score", "type": "widget_setState", "state": {"score": 1}})
    with pytest.raises(PlaybackCheckError):
        admit_generated_classroom(course_id, result)
