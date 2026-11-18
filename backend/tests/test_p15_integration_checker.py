"""Validate current-run output separately from approval/migration integrity."""

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "p15_integration_check", ROOT / "scripts/check_p15_free_course_integration.py"
)
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)


@pytest.fixture
def evidence(tmp_path, monkeypatch):
    xml = tmp_path / "group-0.xml"
    xml.write_text(
        '<testsuites><testsuite tests="1" failures="0" errors="0" skipped="0">'
        '<testcase name="closed_loop"/></testsuite></testsuites>'
    )
    log = tmp_path / "group-0.log"
    log.write_text("1 passed\n")
    group = dict(
        test="fixture.py",
        prefix="t020",
        database="edumind_catalog_p15_t020_t035_r01_0",
        exit_code=0,
        counts=dict(tests=1, failures=0, errors=0, skipped=0),
        xml=str(xml),
        log=str(log),
        xml_sha256=checker.sha(xml),
        log_sha256=checker.sha(log),
    )
    path = tmp_path / "summary.json"
    data = dict(
        run_id="r01",
        real_provider_calls=0,
        production_mode="catalog_only",
        test_mode="isolated dynamic fixtures only",
        transport="synthetic FakeAdapter; real ASGI HTTP and PostgreSQL",
        integrity={"approved": 41, "migrations": 46},
        groups=[group],
        passed=1,
    )
    monkeypatch.setattr(checker, "GROUPS", [("fixture.py", "t020")])
    monkeypatch.setattr(checker, "integrity", lambda: {"approved": 41, "migrations": 46})

    def forbidden(*a, **k):
        pytest.fail("Offline checker executed an external command")

    monkeypatch.setattr(checker.subprocess, "run", forbidden)
    return path, data, xml, log


def test_valid_offline_evidence_uses_no_subprocess(evidence):
    path, data, _, _ = evidence
    path.write_text(json.dumps(data))
    checker.check_run(path.parent, "r01")


@pytest.mark.parametrize(
    "change",
    [
        "skip",
        "failure",
        "exit",
        "real_call",
        "production_mode",
        "missing_group",
        "total",
        "tampered_log",
        "tampered_xml",
        "missing_xml",
        "missing_log",
        "missing_summary",
        "xml_counts",
        "xml_case_failure",
        "wrong_run",
        "other_output",
    ],
)
def test_broken_or_incomplete_evidence_is_rejected(evidence, change):
    path, data, xml, log = evidence
    if change in ["skip", "failure"]:
        data["groups"][0]["counts"]["skipped" if change == "skip" else "failures"] = 1
    elif change == "exit":
        data["groups"][0]["exit_code"] = 1
    elif change == "real_call":
        data["real_provider_calls"] = 1
    elif change == "production_mode":
        data["production_mode"] = "dynamic"
    elif change == "missing_group":
        data["groups"] = []
    elif change == "total":
        data["passed"] = 2
    elif change == "tampered_log":
        log.write_text("tampered")
    elif change == "tampered_xml":
        xml.write_text("<testsuites/>")
    elif change == "missing_xml":
        xml.unlink()
    elif change == "missing_log":
        log.unlink()
    elif change == "xml_counts":
        xml.write_text(xml.read_text().replace('tests="1"', 'tests="2"'))
        data["groups"][0]["xml_sha256"] = checker.sha(xml)
    elif change == "xml_case_failure":
        xml.write_text(
            xml.read_text().replace(
                '<testcase name="closed_loop"/>',
                '<testcase name="closed_loop"><failure/></testcase>',
            )
        )
        data["groups"][0]["xml_sha256"] = checker.sha(xml)
    elif change == "wrong_run":
        data["run_id"] = "r02"
    elif change == "other_output":
        data["groups"][0]["log"] = str(log.parent / "other.log")
    if change != "missing_summary":
        path.write_text(json.dumps(data))
    with pytest.raises((AssertionError, FileNotFoundError)):
        checker.check_run(path.parent, "r01")


def test_check_only_reports_integrity(monkeypatch, capsys):
    monkeypatch.setattr(checker, "integrity", lambda: {"approved": 41, "migrations": 46})
    monkeypatch.setattr(Path, "read_text", lambda *a, **k: pytest.fail("must not read old results"))
    monkeypatch.setattr(
        checker, "check_run", lambda *a, **k: pytest.fail("must not validate a run")
    )
    checker.check()
    text = capsys.readouterr().out
    assert "approval attachments (41) and migration integrity (46) ONLY" in text
    assert "product regressions NOT RUN" in text
    assert "historical batch results NOT VERIFIED" in text


@pytest.mark.parametrize("change", [None, "missing_log", "tampered_log", "exit", "skip"])
def test_run_validates_its_own_output_without_writing_history(tmp_path, monkeypatch, change):
    output = tmp_path / "run"
    original_path = Path
    # Map only the CLI's fixed output location into this test's temporary directory.
    monkeypatch.setattr(
        checker,
        "Path",
        lambda p: output if str(p) == "/tmp/edumind-p15-t035-r98" else original_path(p),
    )
    monkeypatch.setattr(checker, "ROOT", tmp_path)
    monkeypatch.setattr(checker, "GROUPS", [("fixture.py", "t020")])
    monkeypatch.setattr(checker, "integrity", lambda: {"approved": 41, "migrations": 46})
    monkeypatch.setitem(
        sys.modules,
        "run_catalog_db_tests",
        SimpleNamespace(test_environment=lambda db: {"EDUMIND_PROVIDER_API_KEY": "must-remove"}),
    )
    old = tmp_path / "docs/acceptance/phase-1.5-integration-t035/results.json"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"historical original")
    calls = []

    def subprocess_run(args, **kwargs):
        calls.append(args)
        assert not any(k.startswith("EDUMIND_PROVIDER") for k in kwargs["env"])
        kwargs["stdout"].write("synthetic output\n")
        if "pytest" in args:
            xml = Path(next(a.split("=", 1)[1] for a in args if a.startswith("--junitxml=")))
            xml.write_text(
                '<testsuites><testsuite tests="1" failures="0" errors="0" skipped="'
                + ("1" if change == "skip" else "0")
                + '"><testcase name="synthetic"/></testsuite></testsuites>'
            )
        return SimpleNamespace(returncode=1 if change == "exit" and "pytest" in args else 0)

    monkeypatch.setattr(checker.subprocess, "run", subprocess_run)
    original_check = checker.check_run
    checked = []

    def verify_current(directory, run_id):
        checked.append((directory, run_id))
        if change == "missing_log":
            (directory / "group-0.log").unlink()
        elif change == "tampered_log":
            (directory / "group-0.log").write_text("tampered")
        return original_check(directory, run_id)

    monkeypatch.setattr(checker, "check_run", verify_current)
    if change:
        with pytest.raises((AssertionError, FileNotFoundError, SystemExit)):
            checker.run("r98", output)
    else:
        checker.run("r98", output)
        assert json.loads((output / "summary.json").read_text())["passed"] == 1
    if change not in {"exit", "skip"}:
        assert checked == [(output, "r98")]
    assert len(calls) == 2  # One synthetic migration and one synthetic pytest invocation.
    assert old.read_bytes() == b"historical original"
