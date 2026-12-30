"""Select reviewed extension topics and freshly authorized existing material."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.course_recommendations import TargetEvidence
from app.services.course_step_store import query
from app.services.course_topics import TopicWork
from app.services.free_course_snapshots import SnapshotError
from app.services.learning_history import position_detail
from app.services.learning_positions import Designated, Material, learning_material


@dataclass(frozen=True, slots=True)
class CourseBinding:
    course_id: UUID
    course_version: str
    kind: Literal["private", "shared"]
    node_id: str | None = None

    def public(self) -> dict[str, str]:
        target = {"kind": self.kind, "course_id": str(self.course_id),
                  "course_version": self.course_version}
        if self.kind == "shared" and self.node_id is not None:
            target["node_id"] = self.node_id
        return target


@dataclass(frozen=True, slots=True)
class Extension:
    source_course: UUID
    source_version: str
    topic_id: str
    target_id: str
    key: str
    kind: Literal["advanced", "prerequisite", "comparison", "implementation"]
    title: str
    goal: str
    relation: str
    outcome: str
    bindings: tuple[CourseBinding, ...] = ()
    open_comparison: bool = False


def eligible_extensions(
    work: TopicWork, targets: Iterable[TargetEvidence], mappings: tuple[Extension, ...],
) -> tuple[Extension, ...]:
    source = work.source
    manifest_targets = {
        (topic.id, target) for topic in work.manifest.topics if topic.scenes
        for target in topic.target_ids()
    } if work.manifest else set()
    by_key = {(target.topic_id, target.target_id): target.level for target in targets}
    candidates = []
    for extension in mappings:
        key = extension.topic_id, extension.target_id
        if (extension.source_course, extension.source_version) != (
            source.course_id, source.version,
        ):
            continue
        if key not in manifest_targets:
            continue
        if extension.kind in ("advanced", "implementation") and by_key.get(key) not in (
            "basic", "proficient",
        ):
            continue
        if extension.kind == "comparison" and not extension.open_comparison and (
            by_key.get(key) not in ("basic", "proficient")
        ):
            continue
        if extension.kind == "prerequisite" and by_key.get(key) in ("basic", "proficient"):
            continue
        candidates.append(extension)
    return tuple(sorted(candidates, key=lambda item: item.key))


@dataclass(frozen=True, slots=True)
class ExistingCourse:
    binding: CourseBinding
    position: dict[str, Any] | None = None
    accepted_at: datetime | None = None


def choose_extension(
    extension: Extension, existing: Iterable[ExistingCourse], *, generation_enabled: bool,
) -> dict[str, Any]:
    base = {"extension_key": extension.key, "title": extension.title,
            "relation": extension.relation, "outcome": extension.outcome}
    candidates = sorted(
        existing, key=lambda row: (str(row.binding.course_id), row.binding.node_id or ""),
    )
    selected = max(
        candidates, default=None,
        key=lambda row: (row.accepted_at is not None, row.accepted_at,
                         row.binding.kind == "private"),
    )
    if selected is not None:
        target = selected.binding.public()
        if selected.position is not None:
            return {**base, "kind": "resume_existing", "target": target,
                    "position": selected.position}
        return {**base, "kind": "open_existing", "target": target}
    if generation_enabled:
        return {**base, "kind": "propose_generation", "goal": extension.goal}
    return {**base, "kind": "unavailable"}


async def _read_material(
    db: AsyncSession, owner: UUID, binding: CourseBinding, designated: Designated | None,
) -> Material | None:
    try:
        # The caller uses a read-only, repeatable-read transaction. No lease is created.
        material = await learning_material(db, owner, binding.course_id, designated, lock=False)
    except SnapshotError as error:
        if error.code == "NOT_FOUND":
            return None
        raise
    if material.version != binding.course_version or material.shared != (binding.kind == "shared"):
        return None
    if binding.kind == "shared" and (
        binding.node_id is None or binding.node_id == "preset-demo"
        or binding.node_id not in material.anchors
    ):
        return None
    return material


async def read_extension_choice(
    db: AsyncSession, owner: UUID, extension: Extension, designated: Designated | None,
    *, generation_enabled: bool,
) -> dict[str, Any]:
    existing = []
    for binding in extension.bindings:
        material = await _read_material(db, owner, binding, designated)
        if material is None:
            continue
        rows = await query(db, """
            SELECT kind, locator, course_version, accepted_at
            FROM learning_positions
            WHERE owner_id=:owner AND course_id=:course AND course_version=:version
            ORDER BY accepted_at DESC, kind
        """, owner=owner, course=binding.course_id, version=material.version)
        for row in rows.mappings():
            try:
                position = position_detail(row, material)["locator"]
            except ValidationError:
                continue
            if position is None or (material.shared and position.get("anchor") != binding.node_id):
                continue
            existing.append(ExistingCourse(binding, position, row["accepted_at"]))
            break
        else:
            existing.append(ExistingCourse(binding))
    return choose_extension(extension, existing, generation_enabled=generation_enabled)
