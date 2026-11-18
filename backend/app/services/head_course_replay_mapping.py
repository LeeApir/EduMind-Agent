"""Fixed C01/C02 replay mapping from ADR0051, without executing acceptance scripts.

Only the required pure T104/T107 functions live here. Frozen inputs and approval
examples remain historical data; shared contract and trace helpers are unchanged.
"""

import hashlib
import json
from copy import deepcopy
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from jsonschema import validate

from scripts.isolated_diagnostics import p15_minimal_contract as c
from scripts.isolated_diagnostics.p15_head_insertion_engine import digest

ROOT = Path(__file__).resolve().parents[3]
LIVE = ROOT / "docs/acceptance/phase-1.5-limited-c-live-r01"

VERSION = "limited-c-full-course-r01"
SPECS = {
    "C01": dict(
        version="head-insertion-spec-v1",
        variant="normal",
        initial_values=[9],
        insert_values=[1, 2],
        allocation_success=[True, True],
    ),
    "C02": dict(
        version="head-insertion-spec-v1",
        variant="normal",
        initial_values=[],
        insert_values=[-3, 5],
        allocation_success=[False, True],
    ),
}
BASE_KEYS = ("paragraphs", "questions")

CASES = {
    "C01": (
        "C01-generate",
        "e80a6cd201bb12add78fe74b973df432bdef544306b33c8ec63f312c3d4856f1",
    ),
    "C02": (
        "C02-repair",
        "94b98e3411cdffdce46a77387aac92d3333731e5bae340e2e886cad82596dea0",
    ),
}


def frames(catalog):
    rows = []
    for i, state in enumerate(catalog["example"]["trace"]["steps"]):
        rows.append(
            dict(
                frame_id=f"f{len(rows):02d}",
                state_index=i,
                line=state["code_line"],
                kind=state["phase"],
                fact_id=f"trace_step_{i:02d}",
            )
        )
        if state["phase"] == "allocate" and state["p"] is not None:
            rows.append(
                dict(
                    frame_id=f"f{len(rows):02d}",
                    state_index=i,
                    line=5,
                    kind="success_null_check",
                    fact_id=f"trace_step_{i:02d}",
                )
            )
    return rows


def schema():
    s = deepcopy(c.schema_for("C_content"))
    text = dict(type="string")
    s["properties"].update(
        prerequisites=text,
        learning_summary=text,
        lifecycle=text,
        failure_scope=text,
        step_notes=dict(
            type="array",
            items=dict(
                type="object",
                additionalProperties=False,
                properties=dict(frame_id=text, title=text, note=text),
                required=["frame_id", "title", "note"],
            ),
        ),
    )
    s["required"] = list(s["properties"])
    return s


def check_content(slot, value):
    validate(value, schema())
    catalog = c.make_catalog(SPECS[slot])
    c.validate("C_content", {k: value[k] for k in BASE_KEYS}, catalog=catalog)
    expected = [f["frame_id"] for f in frames(catalog)]
    assert [r["frame_id"] for r in value["step_notes"]] == expected, "FRAME_BINDING"
    for row in value["step_notes"]:
        c.bounded_text(row["title"], 100)
        c.bounded_text(row["note"], 2000)
    for key in ("prerequisites", "learning_summary", "lifecycle", "failure_scope"):
        c.bounded_text(value[key], 4000)
    return catalog


def artifact(slot, value, parent=None):
    catalog = check_content(slot, value)
    ident = c.identity("limited_c_r01", slot, "C", int(parent is not None), SPECS[slot], parent)
    ident["prompt_version"] = VERSION
    base = c.assemble({k: value[k] for k in BASE_KEYS}, ident, catalog)
    return dict(
        version=VERSION,
        slot=slot,
        raw_output=value,
        base_artifact=base,
        parent_digest=parent,
        artifact_digest=digest(
            dict(
                slot=slot,
                raw_output=value,
                parent_digest=parent,
                example_digest=catalog["example"]["payload_digest"],
            )
        ),
    )


def sha(data):
    return hashlib.sha256(data).hexdigest()


def ident(value):
    # Proposal identities only. Real owner/course/scene IDs will be assigned by repository.
    return str(uuid5(NAMESPACE_URL, "edumind:t107:proposal:" + value))


def map_case(slot):
    name, expected = CASES[slot]
    path = LIVE / (name + ".candidate.json")
    raw_bytes = path.read_bytes()
    frozen = json.loads((LIVE / "delivery-manifest.json").read_text())["files"]
    assert sha(raw_bytes) == frozen[path.name]
    candidate = json.loads(raw_bytes)
    assert candidate["artifact_digest"] == expected and candidate["slot"] == slot
    value = candidate["raw_output"]
    catalog = check_content(slot, value)
    assert artifact(slot, value, candidate["parent_digest"]) == candidate
    source = dict(
        mapping_version="head-replay-map-v1",
        origin="existing_real_candidate_replay",
        batch="PHASE-1.5-T106",
        slot=slot,
        candidate_digest=expected,
        candidate_file_sha256=sha(raw_bytes),
        parent_digest=candidate["parent_digest"],
        model="deepseek-flash",
        prompt_version=VERSION,
    )
    # Each model text leaf is mapped by a JSON pointer; text is never joined or paraphrased.
    blocks, links = [], []

    def prose(pointer, value):
        i = len(blocks)
        blocks.append(dict(kind="text", anchor_id=f"text-{i}", markdown=value))
        links.append(dict(source=pointer, target=f"/blocks/{i}/markdown"))

    prose("/raw_output/prerequisites", value["prerequisites"])
    for i, paragraph in enumerate(value["paragraphs"]):
        prose(f"/raw_output/paragraphs/{i}/text", paragraph["text"])
    blocks.append(
        dict(
            kind="code",
            anchor_id="head-code",
            language="c",
            source=catalog["example"]["code"]["source"],
        )
    )
    steps = []
    vi = len(blocks)
    for i, (frame, note) in enumerate(zip(frames(catalog), value["step_notes"], strict=True)):
        state = catalog["example"]["trace"]["steps"][frame["state_index"]]
        head = dict(
            **frame,
            title=note["title"],
            note=note["note"],
            code_anchor="head-code",
            locals_scope="inactive" if state["phase"] in ("initial", "caller") else "active",
            state=deepcopy(state),
        )
        steps.append(dict(caption=note["title"], head_frame=head))
        for key in ("title", "note"):
            links.append(
                dict(
                    source=f"/raw_output/step_notes/{i}/{key}",
                    target=f"/blocks/{vi}/steps/{i}/head_frame/{key}",
                )
            )
    blocks.append(
        dict(
            kind="visualization",
            anchor_id="head-state",
            visualization_type="head_insertion_replay_v1",
            text_alternative=value["learning_summary"],
            steps=steps,
        )
    )
    for key in ("failure_scope", "lifecycle", "learning_summary"):
        prose("/raw_output/" + key, value[key])
    items = []
    private_items = []
    ei = len(blocks)
    for i, (key, q) in enumerate(value["questions"].items()):
        answer = catalog["example"]["observation"][key]
        if key == "caller_head":
            answer = "none" if answer is None else answer
        elif not isinstance(answer, str):
            answer = json.dumps(answer, separators=(",", ":"))
        item = dict(
            question_id=key,
            question=q["stem"],
            input_type={
                "reachable_prefix": "json_integer_array",
                "allocation_failures": "integer",
            }.get(key, "short_text"),
        )
        items.append(item)
        private_items.append(dict(**item, answer_key=answer, solution=q["explanation"]))
        links.append(
            dict(
                source=f"/raw_output/questions/{key}/stem",
                target=f"/blocks/{ei}/items/{i}/question",
            )
        )
        links.append(
            dict(
                source=f"/raw_output/questions/{key}/explanation",
                private_target=f"/exercise/items/{i}/solution",
            )
        )
    eid = ident(slot + ":exercise")
    blocks.append(
        dict(
            kind="exercise",
            anchor_id="head-questions",
            exercise_id=eid,
            exercise_version_id=ident(slot + ":exercise-version"),
            question="随堂练习",
            items=items,
        )
    )
    public = dict(
        course_id=ident(slot + ":course"),
        course_version=1,
        scene_id=ident(slot + ":scene"),
        scene_version_id=ident(slot + ":scene-version"),
        replay_source=source,
        blocks=blocks,
        actions=[
            dict(type="show_step", anchor_id="head-state", step_index=i) for i in range(len(steps))
        ],
    )
    private = dict(
        status="proposal_not_imported",
        replay_source=source,
        original_candidate_utf8=raw_bytes.decode(),
        exercise=dict(exercise_key="head-questions", items=private_items),
        model_field_links=links,
        original_fact_bindings=dict(
            paragraphs=[dict(key=p["key"], fact_ids=p["fact_ids"]) for p in value["paragraphs"]],
            questions={k: q["fact_ids"] for k, q in value["questions"].items()},
        ),
    )
    return public, private
