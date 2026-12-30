"""Folder operations run under the authenticated account's write lock."""

from collections import Counter
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.course_library import name_key, personal_candidates
from app.services.course_step_store import document_digest, one, query
from app.services.free_course_snapshots import SnapshotError
from app.services.learning_positions import Designated

_FIELDS = "id::text AS id,name,color,icon,revision"


async def require_folder(db: AsyncSession, owner: UUID, folder: UUID) -> None:
    if not await one(db, """
        SELECT id FROM course_library_folders WHERE owner_id=:owner AND id=:folder
    """, owner=owner, folder=folder):
        raise SnapshotError("NOT_FOUND")


async def with_counts(
    db: AsyncSession, owner: UUID, samples: Designated | None, folders: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if not folders:
        return []
    # Apply the same exclusions as the unfiltered library, including test and conflicting IDs.
    cards = await personal_candidates(db, owner, samples, grouped_only=True)
    counts = Counter(str(card.folder_id) for card in cards)
    return [dict(folder, course_count=counts[folder["id"]]) for folder in folders]


async def list_folders(db: AsyncSession, owner: UUID) -> list[dict[str, Any]]:
    rows = await query(db, f"""
        SELECT {_FIELDS} FROM course_library_folders
        WHERE owner_id=:owner ORDER BY name_key,id
    """, owner=owner)
    return [dict(row) for row in rows.mappings()]


async def _folder(db: AsyncSession, owner: UUID, folder: UUID) -> dict[str, Any]:
    row = await one(db, f"""
        SELECT {_FIELDS} FROM course_library_folders
        WHERE owner_id=:owner AND id=:folder FOR UPDATE
    """, owner=owner, folder=folder)
    if row is None:
        raise SnapshotError("NOT_FOUND")
    return dict(row)


async def create_folder(
    db: AsyncSession, owner: UUID, key: str, values: dict[str, Any],
) -> tuple[dict[str, Any], int]:
    key_digest = document_digest(key)
    request_digest = document_digest(values)
    receipt = await one(db, """
        SELECT folder_id,request_digest FROM course_library_folder_receipts
        WHERE owner_id=:owner AND key_digest=:key
    """, owner=owner, key=key_digest)
    if receipt is not None:
        if receipt["request_digest"] != request_digest:
            raise SnapshotError("KEY_REUSED")
        return await _folder(db, owner, receipt["folder_id"]), 200

    folder = uuid4()
    row = await one(db, f"""
        INSERT INTO course_library_folders (owner_id,id,name,name_key,color,icon,revision)
        VALUES (:owner,:folder,:name,:name_key,:color,:icon,1)
        ON CONFLICT (owner_id,name_key) DO NOTHING
        RETURNING {_FIELDS}
    """, owner=owner, folder=folder, name_key=name_key(values["name"]), **values)
    if row is None:
        raise SnapshotError("NAME_TAKEN")
    await query(db, """
        INSERT INTO course_library_folder_receipts (owner_id,key_digest,request_digest,folder_id)
        VALUES (:owner,:key,:digest,:folder)
    """, owner=owner, key=key_digest, digest=request_digest, folder=folder)
    return dict(row), 201


async def _current(
    db: AsyncSession, owner: UUID, folder: UUID, revision: int,
) -> dict[str, Any]:
    current = await _folder(db, owner, folder)
    if current["revision"] != revision:
        raise SnapshotError("STALE_REVISION")
    return current


async def edit_folder(
    db: AsyncSession, owner: UUID, folder: UUID, revision: int, changes: dict[str, Any],
) -> dict[str, Any]:
    current = await _current(db, owner, folder, revision)
    if all(current[k] == value for k, value in changes.items()):
        return current
    values = {key: changes.get(key, current[key]) for key in ("name", "color", "icon")}
    row = await one(db, f"""
        UPDATE course_library_folders SET name=:name,name_key=:name_key,
            color=:color,icon=:icon,revision=revision+1
        WHERE owner_id=:owner AND id=:folder AND NOT EXISTS (
            SELECT 1 FROM course_library_folders
            WHERE owner_id=:owner AND name_key=:name_key AND id<>:folder
        )
        RETURNING {_FIELDS}
    """, owner=owner, folder=folder, name_key=name_key(values["name"]), **values)
    if row is None:
        raise SnapshotError("NAME_TAKEN")
    return dict(row)


async def delete_folder(
    db: AsyncSession, owner: UUID, folder: UUID, revision: int,
) -> dict[str, Any]:
    await _current(db, owner, folder, revision)
    detached = await query(db, """
        UPDATE course_library_settings SET folder_id=NULL,revision=revision+1
        WHERE owner_id=:owner AND folder_id=:folder RETURNING course_id
    """, owner=owner, folder=folder)
    await query(db, """
        DELETE FROM course_library_folders WHERE owner_id=:owner AND id=:folder
    """, owner=owner, folder=folder)
    return {"folder_id": str(folder), "detached_count": len(detached.all())}
