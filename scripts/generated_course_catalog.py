"""Register admitted OpenMAIC artifacts for the loopback test catalog."""

import argparse
import json
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID

from app.services.free_course_snapshots import SnapshotError
from app.services.generated_classrooms import (
    MAX_COURSE_BYTES,
    admit_generated_classroom,
)

DIRECTORY = Path(__file__).resolve().parents[1] / "data" / "test-courses"
REVIEWS = ("pending", "passed", "teaching_failed")


def read_json(path: Path) -> dict:
    with path.open("rb") as file:
        contents = file.read(MAX_COURSE_BYTES + 1)
    if len(contents) > MAX_COURSE_BYTES:
        raise ValueError("Test course exceeds the artifact size limit")
    value = json.loads(contents)
    if not isinstance(value, dict):
        raise ValueError("Expected a test course object")
    return value


def shared_view(course_id: UUID, artifact: dict, review: str) -> dict:
    if review not in REVIEWS:
        raise ValueError("Unknown teaching review status")
    admitted = admit_generated_classroom(
        course_id,
        {
            "type": "result",
            "courseTitle": artifact.get("title"),
            "languageDirective": artifact.get("language_directive"),
            **{
                key: artifact[key]
                for key in ("scene", "outlines", "scenes")
                if key in artifact
            },
        },
    )
    return {
        "item": {
            "topic": str(course_id),
            "course_id": str(course_id),
            "title": admitted["title"],
            "version": 1,
            "review": review,
        },
        "om_classroom": admitted,
    }


def read_shared_classroom(course_id: UUID, digest: str | None = None) -> dict | None:
    path = DIRECTORY / f"{course_id}.json"
    if path.is_symlink():
        return None
    try:
        if digest is not None:
            with path.open("rb") as file:
                raw = file.read(MAX_COURSE_BYTES + 1)
            if len(raw) > MAX_COURSE_BYTES or sha256(raw).hexdigest() != digest:
                return None
            saved = json.loads(raw)
        else:
            saved = read_json(path)
        return shared_view(course_id, saved["om_classroom"], saved["review"])
    except (OSError, ValueError, SnapshotError, KeyError, AttributeError):
        return None


def test_manifest() -> dict[UUID, str]:
    path = DIRECTORY / "manifest.json"
    if path.is_symlink() or not path.is_file():
        return {}
    try:
        entries = read_json(path)
        if any(
            str(UUID(key)) != key or not isinstance(value, str) or len(value) != 64
            for key, value in entries.items()
        ):
            return {}
        return {UUID(key): value for key, value in entries.items()}
    except (ValueError, OSError):
        return {}


def list_shared_classrooms():
    for path in sorted(DIRECTORY.glob("*.json")):
        try:
            course_id = UUID(path.stem)
        except ValueError:
            continue
        if path.stem == str(course_id) and (view := read_shared_classroom(course_id)):
            yield view["item"]


def register(course_id: UUID, artifact: dict, review: str) -> None:
    if not isinstance(artifact, dict):
        raise ValueError("Expected a saved OpenMAIC classroom")
    view = shared_view(course_id, artifact, review)
    saved = json.dumps(
        {"review": review, "om_classroom": view["om_classroom"]},
        ensure_ascii=False,
        allow_nan=False,
    ).encode()
    if len(saved) > MAX_COURSE_BYTES:
        raise ValueError("Test course exceeds the artifact size limit")
    DIRECTORY.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=DIRECTORY, delete=False) as file:
        staged = Path(file.name)
        try:
            file.write(saved)
            file.close()
            staged.replace(DIRECTORY / f"{course_id}.json")
        finally:
            staged.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("course", type=Path, help="Saved private course JSON response")
    parser.add_argument("--review", required=True, choices=REVIEWS)
    args = parser.parse_args()
    try:
        source = read_json(args.course)
        course_id = UUID(source["course_id"])
        register(course_id, source["om_classroom"], args.review)
    except (OSError, ValueError, SnapshotError, KeyError, AttributeError) as error:
        parser.error(str(error))
    print(f"/courses/{course_id}/classroom")


if __name__ == "__main__":
    main()
