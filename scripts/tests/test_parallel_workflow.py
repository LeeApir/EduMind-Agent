"""Exercise the real workflow checker against isolated copies of the ledger."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "lanes,ready,authorized,allowed",
    [
        (["contract"], True, True, True),
        (["backend", "web"], True, True, True),
        (["backend", "backend"], True, True, False),
        (["web", "web"], True, True, False),
        (["review", "backend"], True, True, False),
        (["integration", "web"], True, True, False),
        (["backend", "web", "review"], True, True, False),
        (["web"], False, True, False),
        (["backend"], True, False, False),
        (["review"], True, False, True),
    ],
)
def test_parallel_workflow(tmp_path, lanes, ready, authorized, allowed):
    script = tmp_path / "scripts" / "check_catalog_workflow.py"
    script.parent.mkdir()
    script.write_bytes((ROOT / "scripts" / script.name).read_bytes())
    (tmp_path / "docs").symlink_to(ROOT / "docs", target_is_directory=True)
    ledger = json.loads((ROOT / "task.json").read_text())
    stage = "Phase 3"
    ledger["active_phase"] = stage
    ledger["execution_policy"] = {"max_in_progress": 2, "parallel_lanes": ["backend", "web"]}
    ledger["stage_scope"] = {"implementation_authorized": authorized}

    def task(name, lane, status, dependencies):
        return dict(id=name, phase=stage, lane=lane, status=status, depends_on=dependencies)

    ledger["tasks"] = [task("gate", "review", "done" if ready else "todo", [])]
    ledger["retired_tasks"] = []
    ledger["tasks"].extend(
        task(str(i), lane, "in_progress", ["gate"]) for i, lane in enumerate(lanes)
    )
    (tmp_path / "task.json").write_text(json.dumps(ledger))
    result = subprocess.run([sys.executable, str(script)], capture_output=True, text=True)
    assert (result.returncode == 0) == allowed, result.stderr
    if not allowed:
        assert "AssertionError" in result.stderr
