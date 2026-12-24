"""Locate retired evidence without changing its frozen bytes or authorizing a run."""

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def verified_evidence_bytes(path: Path, expected_sha256: str, *, root: Path = ROOT) -> bytes:
    """Read approved bytes; only missing originals may use the pinned retirement source.

    Never fetch, restore, execute an attachment, or mask an existing changed file.
    Test checkouts must include the source commit named by the retirement index.
    """
    path = Path(path)
    absolute = path if path.is_absolute() else root / path
    relative = absolute.relative_to(root).as_posix()
    if ".." in Path(relative).parts:
        raise ValueError(f"EVIDENCE_PATH_INVALID: {relative}")
    try:
        raw = absolute.read_bytes()
    except FileNotFoundError:
        # A broken symlink is still an existing, invalid original, not a retired file.
        if absolute.is_symlink():
            raise ValueError(f"EVIDENCE_ORIGINAL_UNREADABLE: {relative}") from None
        index = root / "docs/maintenance/acceptance-retirement-trials-20261116.json"
        data = json.loads(index.read_bytes())
        matches = [row for row in data["files"] if row["original_path"] == relative]
        if len(matches) != 1:
            raise ValueError(f"EVIDENCE_SOURCE_UNREGISTERED: {relative}")
        row = matches[0]
        if row["sha256"] != expected_sha256:
            raise ValueError(f"EVIDENCE_INDEX_DIGEST_MISMATCH: {relative}")
        commit = data["source_commit"]
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ValueError("EVIDENCE_SOURCE_COMMIT_INVALID")
        try:
            raw = subprocess.run(
                ["git", "show", f"{commit}:{relative}"],
                cwd=root,
                env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_NO_REPLACE_OBJECTS": "1"},
                check=True,
                capture_output=True,
                timeout=30,
            ).stdout
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError(
                f"EVIDENCE_GIT_SOURCE_UNAVAILABLE: {commit}:{relative}; "
                "test/CI checkout must contain the indexed commit and blob "
                "(use full history, e.g. checkout fetch-depth: 0); no automatic fetch"
            ) from error
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError(f"EVIDENCE_DIGEST_MISMATCH: {relative}")
    return raw


def evidence_path(path: Path, *, root: Path = ROOT) -> Path:
    path = Path(path)
    absolute = path if path.is_absolute() else root / path
    if absolute.exists():
        return absolute
    try:
        relative = absolute.relative_to(root).as_posix()
    except ValueError:
        return absolute
    index = root / "docs/maintenance/acceptance-archive-20261021.json"
    if index.exists():
        data = json.loads(index.read_bytes())
        for row in data["files"]:
            if row["original_path"] == relative:
                return root / row["archive_path"]
        for row in data.get("preexisting_local_relocations", []):
            if row["original_path"] == relative:
                return root / row["current_path"]
    if relative.startswith("local-materials/phase-1"):
        relocated = root / "local-materials/phase-1" / relative.removeprefix("local-materials/")
        if relocated.exists():
            return relocated
    return absolute
