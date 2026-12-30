"""Owner-scoped, versioned learning positions and accepted activity observations."""

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from pydantic import Field, StringConstraints
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.catalog import CatalogRelease
from app.services.catalog_package import CatalogError
from app.services.catalog_publication import release_package
from app.services.course_analysis import AnalysisManifest
from app.services.course_handouts import validate_draft
from app.services.course_step_store import document_bytes, document_digest, one, query
from app.services.course_topics import StrictModel, TopicWork, read_topic_work
from app.services.free_course_snapshots import SnapshotError

Kind = Literal["classroom", "handout"]
Designated = Callable[[AsyncSession, UUID], Awaitable[str | None]]
Identifier = Annotated[str, StringConstraints(min_length=1, max_length=160)]


class ClassroomLocator(StrictModel):
    kind: Literal["classroom"]
    scene: Identifier
    speech_id: Identifier | None = None
    speech_elapsed_ms: int | None = Field(default=None, ge=0, le=3_600_000)


class HandoutLocator(StrictModel):
    kind: Literal["handout"]
    anchor: Identifier
    offset: int | None = Field(default=None, ge=0, le=100_000)


class PositionCommand(StrictModel):
    course_version: Identifier
    lease: UUID
    position_revision: int = Field(ge=0)
    action: Literal["scene_playback", "chapter_selected", "read_anchor"]
    locator: Annotated[ClassroomLocator | HandoutLocator, Field(discriminator="kind")]


@dataclass(frozen=True)
class Material:
    version: str
    shared: bool
    scenes: dict[str, set[str]]
    anchors: frozenset[str]
    title: str
    work: TopicWork | None = None

    def binding(self, course: UUID) -> dict[str, Any]:
        return {
            "course": course, "version": self.version,
            "private": None if self.shared else course, "shared": course if self.shared else None,
        }


async def learning_material(
    db: AsyncSession, owner: UUID, course: UUID, designated: Designated | None, *,
    lock: bool = True,
) -> Material:
    if designated is not None and await designated(db, course) is not None:
        raise SnapshotError("NOT_FOUND")
    release = await db.get(CatalogRelease, course, with_for_update={"read": True} if lock else None)
    if release is not None:
        if await one(db, "SELECT 1 FROM free_courses WHERE id=:course", course=course):
            raise SnapshotError("NOT_FOUND")
        try:
            package = release_package(release)
        except (CatalogError, ValueError, TypeError, KeyError):
            raise SnapshotError("NOT_FOUND") from None
        # Fixed catalog reads use admitted node resources and the published preset.
        return Material(package.digest, True, {},
                        frozenset({*package.nodes, "preset-demo"}), release.package_id)

    owned = await one(db, """
        SELECT c.id FROM free_courses c JOIN users u ON u.id=c.user_id
        WHERE c.id=:course AND c.user_id=:owner AND u.kind='account'
          AND c.om_classroom IS NOT NULL
    """ + (" FOR SHARE OF c" if lock else ""), course=course, owner=owner)
    if owned is None:
        raise SnapshotError("NOT_FOUND")
    try:
        work = await read_topic_work(db, owner, course, manifest_schema=AnalysisManifest)
    except (SnapshotError, ValueError):
        raise SnapshotError("NOT_FOUND") from None
    raw_scenes = work.source.classroom["scenes"]
    scenes = {
        scene["id"]: {
            action["id"] for action in scene.get("actions", [])
            if action.get("type") == "speech" and isinstance(action.get("id"), str)
        }
        for scene in raw_scenes
    }

    # read_topic_work only loads the handout while it needs to extract topics.
    handout = await one(db, """
        SELECT progress->'handout'->'draft' AS draft FROM om_course_jobs
        WHERE published_course_id=:course AND user_id=:owner AND state='succeeded'
          AND progress->'handout'->>'status'='ready'
    """, course=course, owner=owner)
    anchors: set[str] = set()
    if handout and handout["draft"] is not None:
        try:
            draft = validate_draft(json.dumps(handout["draft"]), work.source.classroom["outlines"])
        except ValueError:
            pass
        else:
            anchors.update({"title", "core", "cases", "summary"})
            anchors.update(f"topic-{i}" for i in range(len(draft["core"])))
            anchors.update(f"case-{item['outlineId']}" for item in draft["cases"])
            if draft["reading"]:
                anchors.add("reading")
    return Material(work.source.version, False, scenes, frozenset(anchors),
                    work.source.classroom["title"], work)


def locator_valid(material: Material, locator: ClassroomLocator | HandoutLocator) -> bool:
    if isinstance(locator, ClassroomLocator):
        return (
            locator.scene in material.scenes
            and (locator.speech_id is None or locator.speech_id in material.scenes[locator.scene])
            and (locator.speech_elapsed_ms is None or locator.speech_id is not None)
        )
    return locator.anchor in material.anchors


async def open_position(
    db: AsyncSession, owner: UUID, session_key: str, course: UUID, material: Material, kind: Kind,
) -> dict[str, Any]:
    saved = await one(db, """
        SELECT locator,revision,accepted_at,course_version FROM learning_positions
        WHERE owner_id=:owner AND course_id=:course AND kind=:kind
    """, owner=owner, course=course, kind=kind)
    lease = uuid4()
    await query(db, """
        INSERT INTO learning_position_leases
          (owner_id,course_id,private_course_id,shared_release_id,course_version,
           lease_id,session_key,kind,expires_at)
        VALUES (:owner,:course,:private,:shared,:version,:lease,:session_key,:kind,
                clock_timestamp()+interval '24 hours')
    """, **material.binding(course), owner=owner, lease=lease, session_key=session_key, kind=kind)
    visible = saved is not None and saved["course_version"] == material.version
    locator = saved["locator"] if visible and saved is not None else None
    if locator is not None:
        model = ClassroomLocator if kind == "classroom" else HandoutLocator
        shaped = model.model_validate(locator)
        if not locator_valid(material, shaped):
            locator = None
    return {
        "course_id": str(course), "course_version": material.version,
        "position_revision": saved["revision"] if saved is not None else 0,
        "locator": locator,
        "accepted_at": saved["accepted_at"].isoformat() if locator and saved else None,
        "lease": str(lease),
    }


def _receipt(
    row: Any, locator: ClassroomLocator | HandoutLocator,
) -> dict[str, Any]:
    return {
        "locator": locator.model_dump(exclude_none=True),
        "activity_id": str(row["activity_id"]), "position_revision": row["position_revision"],
        "accepted_at": row["accepted_at"].isoformat(),
    }


async def save_position(
    db: AsyncSession, owner: UUID, session_key: str, course: UUID, material: Material,
    command: PositionCommand, idempotency_key: str,
) -> dict[str, Any]:
    kind = command.locator.kind
    if command.course_version != material.version:
        raise SnapshotError("STALE_VERSION")
    if (command.action == "scene_playback") != (kind == "classroom"):
        raise SnapshotError("INVALID_INPUT")
    if not locator_valid(material, command.locator):
        raise SnapshotError("INVALID_INPUT")
    scope = {"owner": owner, "course": course, "kind": kind}
    key = document_digest(idempotency_key)
    digest = document_digest(command.model_dump(mode="json", exclude={"lease"}))
    await query(db, "SELECT pg_advisory_xact_lock(hashtextextended(:scope,72))",
                scope=f"{owner}:{course}:{kind}")
    prior = await one(db, """
        SELECT * FROM learning_position_receipts WHERE owner_id=:owner AND course_id=:course
          AND kind=:kind AND key_digest=:key AND expires_at>clock_timestamp()
    """, **scope, key=key)
    lease = await one(db, """
        SELECT expires_at>clock_timestamp() AS active FROM learning_position_leases
        WHERE lease_id=:lease AND owner_id=:owner AND course_id=:course AND kind=:kind
          AND course_version=:version AND session_key=:session_key
    """, **scope, lease=command.lease, version=material.version, session_key=session_key)
    if lease is None:
        raise SnapshotError("POSITION_CHANGED")
    if prior is not None and (lease["active"] or prior["lease_id"] == command.lease):
        if prior["request_digest"] != digest:
            raise SnapshotError("KEY_REUSED")
        return _receipt(prior, command.locator)
    if not lease["active"]:
        raise SnapshotError("POSITION_CHANGED")
    latest = await one(db, """
        SELECT revision FROM learning_positions
        WHERE owner_id=:owner AND course_id=:course AND kind=:kind
    """, **scope)
    revision = latest["revision"] if latest else 0
    if revision != command.position_revision:
        raise SnapshotError("POSITION_CHANGED")

    locator = document_bytes(command.locator.model_dump(exclude_none=True)).decode()
    result = await one(db, """
        INSERT INTO learning_activity_index
          (owner_id,course_id,private_course_id,shared_release_id,course_version,
           source,source_id,kind,occurred_at,ingest_seq,locator)
        VALUES (:owner,:course,:private,:shared,:version,'position',:activity,:kind,
                clock_timestamp(),learning_activity_next_seq(:owner),CAST(:locator AS jsonb))
        RETURNING occurred_at,source_id
    """, **material.binding(course), owner=owner, kind=kind, activity=uuid4(), locator=locator)
    assert result is not None
    accepted_at = result["occurred_at"]
    data = dict(
        activity_id=result["source_id"], position_revision=revision + 1, accepted_at=accepted_at,
    )
    await query(db, """
        INSERT INTO learning_positions
          (owner_id,course_id,private_course_id,shared_release_id,course_version,
           kind,revision,locator,accepted_at)
        VALUES (:owner,:course,:private,:shared,:version,:kind,:revision,
                CAST(:locator AS jsonb),:accepted)
        ON CONFLICT (owner_id,course_id,kind) DO UPDATE SET
          course_version=EXCLUDED.course_version, revision=EXCLUDED.revision,
          locator=EXCLUDED.locator, accepted_at=EXCLUDED.accepted_at
    """, **material.binding(course), owner=owner, kind=kind,
        revision=revision + 1, locator=locator, accepted=accepted_at)
    # Expire the receipt and lease separately. The receipt is bound to the owner
    # and expires 24 hours after acceptance even if the original page lease ages out.
    await query(db, """
        INSERT INTO learning_position_receipts
          (owner_id,course_id,kind,lease_id,key_digest,request_digest,activity_id,
           position_revision,accepted_at,expires_at)
        VALUES (:owner,:course,:kind,:lease,:key,:digest,:activity_id,
                :position_revision,:accepted_at,
                CAST(:accepted_at AS timestamptz)+interval '24 hours')
        ON CONFLICT (owner_id,course_id,kind,key_digest) DO UPDATE SET
            lease_id=EXCLUDED.lease_id,request_digest=EXCLUDED.request_digest,
            activity_id=EXCLUDED.activity_id,position_revision=EXCLUDED.position_revision,
            accepted_at=EXCLUDED.accepted_at,expires_at=EXCLUDED.expires_at
    """, **scope, lease=command.lease, key=key, digest=digest, **data)
    return _receipt(data, command.locator)
