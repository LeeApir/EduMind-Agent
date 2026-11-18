import hashlib
import json
import subprocess

import pytest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from acceptance_support.archive_paths import evidence_path, verified_evidence_bytes


def index(root, **extra):
    p = root / "docs/maintenance/acceptance-archive-20261021.json"
    p.parent.mkdir(parents=True)
    p.write_text(
        json.dumps(
            dict(
                files=[
                    dict(
                        original_path="docs/acceptance/old/a.json",
                        archive_path="local-materials/archive/a.json",
                    )
                ],
                **extra,
            )
        )
    )


def test_archived_evidence_resolves_without_rewriting_source(tmp_path):
    index(tmp_path)
    assert (
        evidence_path(Path("docs/acceptance/old/a.json"), root=tmp_path)
        == tmp_path / "local-materials/archive/a.json"
    )


def test_present_original_never_silently_replaced(tmp_path):
    index(tmp_path)
    original = tmp_path / "docs/acceptance/old/a.json"
    original.parent.mkdir(parents=True)
    original.write_text("changed original; caller must reject hash mismatch")
    assert evidence_path(original, root=tmp_path) == original


def test_explicit_old_local_relocation_and_unregistered_path(tmp_path):
    index(
        tmp_path,
        preexisting_local_relocations=[
            dict(
                original_path="local-materials/old/a",
                current_path="local-materials/phase-1/old/a",
            )
        ],
    )
    assert (
        evidence_path(Path("local-materials/old/a"), root=tmp_path)
        == tmp_path / "local-materials/phase-1/old/a"
    )
    assert (
        evidence_path(Path("docs/acceptance/unlisted/a"), root=tmp_path)
        == tmp_path / "docs/acceptance/unlisted/a"
    )


def test_outside_workspace_not_redirected(tmp_path):
    index(tmp_path)
    outside = tmp_path.parent / "outside/a"
    assert evidence_path(outside, root=tmp_path) == outside


RELATIVE = "docs/acceptance/old/a.json"
RETIREMENT = "docs/maintenance/acceptance-retirement-trials-20261116.json"


def git(root, *args):
    return subprocess.check_output(
        ["git", "-C", str(root), *args], stderr=subprocess.PIPE
    )


@pytest.fixture
def retired(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    git(root, "init")
    git(root, "config", "user.name", "Archive Test")
    git(root, "config", "user.email", "archive-test@example.invalid")
    original = root / RELATIVE
    original.parent.mkdir(parents=True)
    raw = b'{"approved":true}\n'
    original.write_bytes(raw)
    git(root, "add", RELATIVE)
    git(root, "commit", "-m", "source")
    commit = git(root, "rev-parse", "HEAD").decode().strip()
    digest = hashlib.sha256(raw).hexdigest()
    original.unlink()
    index_path = root / RETIREMENT
    index_path.parent.mkdir(parents=True)
    index_path.write_text(
        json.dumps(
            dict(
                source_commit=commit,
                files=[dict(original_path=RELATIVE, sha256=digest)],
            )
        )
    )
    git(root, "add", RELATIVE, RETIREMENT)
    git(root, "commit", "-m", "retire")
    return root, raw, digest


def test_verified_missing_original_reads_git_without_restoring(retired):
    root, raw, digest = retired
    assert verified_evidence_bytes(Path(RELATIVE), digest, root=root) == raw
    assert not (root / RELATIVE).exists()


def test_verified_existing_bytes_never_consult_index_or_git(retired, monkeypatch):
    root, raw, digest = retired
    (root / RETIREMENT).unlink()
    (root / RELATIVE).write_bytes(raw)
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **k: pytest.fail("Git fallback forbidden")
    )
    assert verified_evidence_bytes(Path(RELATIVE), digest, root=root) == raw
    (root / RELATIVE).write_bytes(b"changed")
    with pytest.raises(ValueError, match="EVIDENCE_DIGEST_MISMATCH"):
        verified_evidence_bytes(Path(RELATIVE), digest, root=root)


def test_verified_unregistered_and_inconsistent_index_fail(retired):
    root, _, digest = retired
    with pytest.raises(ValueError, match="EVIDENCE_SOURCE_UNREGISTERED"):
        verified_evidence_bytes(Path("docs/acceptance/unknown"), digest, root=root)
    with pytest.raises(ValueError, match="EVIDENCE_INDEX_DIGEST_MISMATCH"):
        verified_evidence_bytes(Path(RELATIVE), "0" * 64, root=root)
    index_path = root / RETIREMENT
    data = json.loads(index_path.read_text())
    data["files"][0]["sha256"] = "0" * 64
    index_path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="EVIDENCE_DIGEST_MISMATCH"):
        verified_evidence_bytes(Path(RELATIVE), "0" * 64, root=root)


def test_real_shallow_clone_fails_and_full_history_clone_succeeds(retired, tmp_path):
    root, raw, digest = retired
    shallow, full = tmp_path / "shallow", tmp_path / "full"
    subprocess.run(
        ["git", "clone", "--depth", "1", root.as_uri(), str(shallow)],
        check=True,
        capture_output=True,
    )
    assert git(shallow, "rev-parse", "--is-shallow-repository").strip() == b"true"
    with pytest.raises(
        ValueError, match="EVIDENCE_GIT_SOURCE_UNAVAILABLE.*fetch-depth: 0"
    ):
        verified_evidence_bytes(Path(RELATIVE), digest, root=shallow)
    subprocess.run(
        ["git", "clone", root.as_uri(), str(full)], check=True, capture_output=True
    )
    assert verified_evidence_bytes(Path(RELATIVE), digest, root=full) == raw


def test_current_ui_and_record_read_approval_sources_are_available():
    root = Path(__file__).resolve().parents[2]
    for name in [
        "docs/design/phase-1.5-ui-approval-20261022.json",
        "docs/ADR/0028-approval-20261023.json",
    ]:
        record = json.loads((root / name).read_text())
        attachments = [
            (record["proposal_manifest"], record["proposal_manifest_sha256"])
        ]
        attachments.extend((f["path"], f["sha256"]) for f in record["files"])
        for path, digest in attachments:
            assert verified_evidence_bytes(Path(path), digest, root=root)
