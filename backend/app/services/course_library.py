"""Bounded card projections of the private and published course catalogs."""

import logging
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from unicodedata import normalize
from uuid import UUID

from sqlalchemy import RowMapping, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthFailure
from app.core.product_mode import course_generation_enabled
from app.models.catalog import CatalogRelease
from app.services import course_library_covers as covers
from app.services.basic_quiz_preparation import can_prepare, preparation, retry_stage
from app.services.catalog_package import CatalogError
from app.services.catalog_publication import release_package
from app.services.course_continuation import continuation_available
from app.services.course_generation_jobs import read_job, resume_blocker
from app.services.course_step_commands import check_step_resume, classroom_resume
from app.services.course_step_store import one, query
from app.services.course_topic_publication import course_version
from app.services.free_course_snapshots import SnapshotError
from app.services.knowledge_graph_versions import catalog_knowledge_graph_repository
from app.services.learning_history import position_detail
from app.services.learning_positions import Designated, learning_material

logger = logging.getLogger(__name__)
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
_UNAVAILABLE_QUIZ = {"state": "unavailable", "generation": None, "retryable": False}

# Project publication bindings and committed progress, without transferring scene bodies.
# Check the unscoped counterpart as well so an inconsistent owner cannot inherit an ID.
PERSONAL_CANDIDATES = """
    WITH owned AS (
        SELECT id AS course_id FROM free_courses
        WHERE user_id=:owner AND (CAST(:course AS uuid) IS NULL OR id=:course)
        UNION
        SELECT course_id FROM om_course_jobs
        WHERE user_id=:owner AND (CAST(:course AS uuid) IS NULL OR course_id=:course)
    )
    SELECT o.course_id, c.original_goal, c.created_at AS course_created,
           settings.display_title, settings.folder_id,
           coalesce(settings.revision,0) AS settings_revision,
           c.om_classroom->>'title' AS course_title,
           c.om_classroom IS NOT NULL AS has_classroom,
           c.om_classroom->'scene'->>'stageId' AS single_scene_course,
           c.om_classroom->'scene'->>'id' AS single_scene_id,
           CASE WHEN jsonb_typeof(c.om_classroom->'scenes')='array'
               THEN jsonb_array_length(c.om_classroom->'scenes') END AS edition_count,
           CASE WHEN jsonb_typeof(c.om_classroom->'outlines')='array'
               THEN jsonb_array_length(c.om_classroom->'outlines') END AS outline_count,
           jsonb_typeof(c.om_classroom->'scenes') AS edition_kind,
           jsonb_path_query_array(c.om_classroom, '$.outlines[*].id') AS published_outlines,
           jsonb_path_query_array(c.om_classroom, '$.scenes[*].outlineId') AS published_scenes,
           jsonb_path_query_array(c.om_classroom, '$.scenes[*].stageId') AS published_scopes,
           jsonb_path_query_array(c.om_classroom, '$.scenes[*].id') AS published_ids,
           v.version AS head_version, v.manifest_json->'scenes' AS head_scenes,
           plan.plan_json->>'title' AS head_title,
           j.state AS job_state, j.scheduler_version, j.created_at AS job_created, j.goal,
           j.prefix_count, j.progress->'scenes_completed' AS scenes_completed,
           j.progress->'plan' IS NOT NULL AND j.progress->'plan'<>'null' AS has_plan,
           j.progress->'plan'->>'title' AS plan_title,
           jsonb_typeof(j.progress->'scenes') AS prefix_kind,
           CASE WHEN jsonb_typeof(j.progress->'scenes')='array'
               THEN jsonb_array_length(j.progress->'scenes') END AS prefix_size,
           CASE WHEN jsonb_typeof(j.progress->'plan'->'outlines')='array'
               THEN jsonb_array_length(j.progress->'plan'->'outlines') END AS plan_size,
           jsonb_path_query_array(j.progress, '$.plan.outlines[*].id') AS planned_outlines,
           jsonb_path_query_array(j.progress, '$.scenes[*].outlineId') AS saved_scenes,
           jsonb_path_query_array(j.progress, '$.scenes[*].stageId') AS saved_scopes,
           jsonb_path_query_array(j.progress, '$.scenes[*].id') AS saved_ids,
           GREATEST(activity.occurred_at, position.accepted_at) AS last_studied,
           notice.version AS om_version,
           position.accepted_at IS NOT NULL AS has_position,
           coalesce(c.user_id<>:owner,false) OR coalesce(j.user_id<>:owner,false) AS owner_conflict,
           EXISTS (SELECT 1 FROM catalog_releases r WHERE r.id=o.course_id) AS release_conflict
    FROM owned o
    LEFT JOIN free_courses c ON c.id=o.course_id
    LEFT JOIN om_course_jobs j ON j.course_id=o.course_id
    LEFT JOIN course_library_settings settings
      ON settings.owner_id=:owner AND settings.course_id=o.course_id
    LEFT JOIN free_course_versions v
      ON v.id=c.head_version_id AND v.user_id=:owner AND v.course_id=c.id
    LEFT JOIN free_course_plans plan
      ON plan.id=v.plan_id AND plan.user_id=:owner AND plan.course_id=c.id
    LEFT JOIN LATERAL (
        SELECT min(m.course_version) AS version
        FROM basic_quiz_topic_manifests m WHERE m.course_id=c.id
        HAVING count(*)=1
    ) notice ON true
    LEFT JOIN LATERAL (
        SELECT a.occurred_at FROM learning_activity_index a
        WHERE a.owner_id=:owner AND a.course_id=c.id AND a.private_course_id=c.id
          AND a.occurred_at<=transaction_timestamp()
          AND (a.source<>'position'
               OR a.occurred_at>transaction_timestamp()-interval '8760 hours')
        ORDER BY a.occurred_at DESC,a.ingest_seq DESC LIMIT 1
    ) activity ON true
    LEFT JOIN LATERAL (
        SELECT max(p.accepted_at) AS accepted_at FROM learning_positions p
        WHERE p.owner_id=:owner AND p.course_id=c.id AND p.private_course_id=c.id
          AND p.accepted_at<=transaction_timestamp()
          AND p.course_version=notice.version
    ) position ON true
"""


def name_key(value: str) -> str:
    return normalize("NFC", value.strip()).translate(_ASCII_LOWER)


@dataclass(frozen=True)
class Card:
    course_id: UUID
    source_title: str
    display_title: str | None
    folder_id: UUID | None
    revision: int
    generated_at: datetime | None
    last_studied: datetime | None
    classroom: dict[str, Any]
    job_state: str | None
    has_position: bool
    edition: int | str | None
    om_version: str | None

    @property
    def title(self) -> str:
        return self.display_title if self.display_title is not None else self.source_title

    @property
    def recent_at(self) -> datetime | None:
        return max((d for d in (self.last_studied, self.generated_at) if d), default=None)


def _binding_ok(
    course: UUID, planned: list[Any], saved: list[Any], scopes: list[Any], ids: list[Any],
) -> bool:
    return (
        bool(planned) and len(saved) <= len(planned)
        and all(isinstance(ident, str) and ident for ident in (*planned, *ids))
        and len(set(planned)) == len(planned) and len(set(ids)) == len(ids)
        and len(ids) == len(saved) == len(scopes)
        and saved == planned[:len(saved)]
        and all(ident == str(course) for ident in scopes)
    )


def _card(row: RowMapping) -> Card:
    course = row["course_id"]
    planned = row["planned_outlines"] or []
    saved = row["saved_scenes"] or []
    published = row["published_scenes"] or []
    state, playable, done, total, edition = "unavailable", False, None, None, None
    if row["has_classroom"]:
        if (
            row["edition_count"] == row["outline_count"] == len(published) and published
            and _binding_ok(course, row["published_outlines"] or [], published,
                            row["published_scopes"] or [], row["published_ids"] or [])
            and len(published) == len(row["published_outlines"])
            and (row["scheduler_version"] != 2 or row["prefix_count"] == len(published))
        ):
            state, playable, edition = "ready", True, "om"
            done = total = len(published)
        elif (row["edition_kind"] is None and row["single_scene_id"]
              and row["single_scene_course"] == str(course)):
            state, playable, done, total, edition = "ready", True, 1, 1, "om_single"
    elif row["head_version"] is not None:
        scenes = row["head_scenes"]
        if isinstance(scenes, list) and any(
            isinstance(s, dict) and s.get("scene_id") and s.get("scene_version_id")
            for s in scenes
        ):
            state, playable, edition = "ready", True, row["head_version"]
    elif row["job_state"] in ("queued", "running", "failed"):
        if (
            row["has_plan"] and row["prefix_kind"] in (None, "array")
            and row["plan_size"] == len(planned) and (row["prefix_size"] or 0) == len(saved)
            and _binding_ok(course, planned, saved,
                            row["saved_scopes"] or [], row["saved_ids"] or [])
            and (row["scenes_completed"] == len(saved)
                 or not saved and row["scenes_completed"] is None)
            and (row["scheduler_version"] != 2 or row["prefix_count"] == len(saved))
        ):
            state, playable, done, total = row["job_state"], bool(saved), len(saved), len(planned)
        elif (
            not row["has_plan"] and not saved and row["prefix_kind"] in (None, "array")
            and (row["prefix_size"] or 0) == 0
            and row["scenes_completed"] in (None, 0) and row["prefix_count"] == 0
        ):
            state, done = row["job_state"], 0

    titles = (
        row["course_title"] if edition else None,
        row["head_title"] if isinstance(edition, int) else None,
        row["plan_title"] if state != "unavailable" else None,
        row["original_goal"], row["goal"],
    )
    title = next((v.strip() for v in titles if isinstance(v, str) and v.strip()), "未命名课程")
    generated = max((t for t in (row["course_created"], row["job_created"]) if t), default=None)
    return Card(
        course_id=course, source_title=title, display_title=row["display_title"],
        folder_id=row["folder_id"], revision=row["settings_revision"], generated_at=generated,
        last_studied=row["last_studied"] if edition else None,
        classroom=dict(state=state, saved_scenes=done, planned_scenes=total, playable=playable),
        job_state=row["job_state"], has_position=row["has_position"], edition=edition,
        om_version=row["om_version"],
    )


async def _is_test(db: AsyncSession, course: UUID, designated: Designated | None) -> bool:
    if designated is None:
        return False
    try:
        return await designated(db, course) is not None
    except SnapshotError as error:
        if error.code != "NOT_FOUND":
            raise
        return True


async def personal_candidates(
    db: AsyncSession, owner: UUID, designated: Designated | None, *,
    course: UUID | None = None, folder: UUID | None = None, grouped_only: bool = False,
) -> list[Card]:
    statement = PERSONAL_CANDIDATES
    if folder is not None:
        statement += " WHERE settings.folder_id=:folder"
    elif grouped_only:
        statement += " WHERE settings.folder_id IS NOT NULL"
    result = await query(db, statement, owner=owner, course=course, folder=folder)
    cards = []
    for row in result.mappings():
        if row["owner_conflict"] or row["release_conflict"]:
            logger.warning("Course library ignored inconsistent source scope")
            continue
        if not await _is_test(db, row["course_id"], designated):
            cards.append(_card(row))
    return cards


async def update_course_settings(
    db: AsyncSession, owner: UUID, course: UUID, samples: Designated | None,
    *, changes: dict[str, Any], revision: int,
) -> Card:
    # The caller holds the session and user locks. Match publication's job-first
    # order so a job can become a classroom without losing its display setting.
    await query(db, """
        SELECT id FROM om_course_jobs WHERE user_id=:owner AND course_id=:course FOR SHARE
    """, owner=owner, course=course)
    await query(db, """
        SELECT id FROM free_courses WHERE user_id=:owner AND id=:course FOR SHARE
    """, owner=owner, course=course)
    cards = await personal_candidates(db, owner, samples, course=course)
    if not cards:
        raise SnapshotError("NOT_FOUND")
    card = cards[0]
    if card.revision != revision:
        raise SnapshotError("STALE_REVISION")
    title = changes.get("display_title", card.display_title)
    folder = changes.get("folder_id", card.folder_id)
    if folder is not None:
        target = await one(db, """
            SELECT id FROM course_library_folders WHERE owner_id=:owner AND id=:folder FOR SHARE
        """, owner=owner, folder=folder)
        if target is None:
            raise SnapshotError("NOT_FOUND")
    if card.display_title == title and card.folder_id == folder:
        return card

    new_revision = revision + 1
    await query(db, """
        INSERT INTO course_library_settings(owner_id,course_id,display_title,folder_id,revision)
        VALUES (:owner,:course,:title,:folder,:revision)
        ON CONFLICT (owner_id,course_id) DO UPDATE SET display_title=excluded.display_title,
            folder_id=excluded.folder_id,revision=excluded.revision
    """, owner=owner, course=course, title=title, folder=folder, revision=new_revision)
    return replace(card, display_title=title, folder_id=folder, revision=new_revision)


async def _quiz_state(db: AsyncSession, owner: UUID, course: UUID, version: str) -> dict[str, Any]:
    state = await one(db, """
        SELECT m.manifest IS NOT NULL AS has_manifest, p.id AS paper_id,
               EXISTS (SELECT 1 FROM basic_quiz_submissions s
                       WHERE s.owner_id=:owner AND s.paper_id=p.id) AS submitted
        FROM (SELECT CAST(:course AS uuid) AS course_id) c
        LEFT JOIN basic_quiz_topic_manifests m
          ON m.course_id=c.course_id AND m.course_version=:version
        LEFT JOIN basic_quiz_papers p ON p.course_id=c.course_id AND p.course_version=:version
    """, owner=owner, course=course, version=version)
    row = await preparation(db, course, version)
    if row is not None and row["owner_id"] != owner:
        return _UNAVAILABLE_QUIZ
    generation = row["generation"] if row is not None else None
    if state["has_manifest"] and state["paper_id"] is not None:
        return dict(state="submitted" if state["submitted"] else "ready",
                    generation=generation or 1, retryable=False)
    if row is not None:
        if row["state"] in ("unknown", "preparing"):
            return dict(state=row["state"], generation=generation, retryable=False)
        if row["state"] != "failed":
            return _UNAVAILABLE_QUIZ
        stage = await retry_stage(db, row) if course_generation_enabled() else None
        allowed = stage is not None and await can_prepare(db, owner, course, version, stage)
        return dict(state="failed", generation=generation, retryable=allowed)
    if course_generation_enabled() and await can_prepare(
        db, owner, course, version, "questions" if state["has_manifest"] else "topics",
    ):
        return dict(state="not_started", generation=0, retryable=True)
    return _UNAVAILABLE_QUIZ


def _date(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


async def _edition(
    db: AsyncSession, owner: UUID, card: Card,
) -> int | str | None:
    if not isinstance(card.edition, str):
        return card.edition
    course = card.course_id
    # Publication notices already store the immutable whole-course digest. A legacy
    # imported OM artifact may not have a notice; only then read its selected body.
    if card.edition == "om" and card.om_version is not None:
        return card.om_version
    row = await one(db, """
        SELECT original_goal, om_classroom FROM free_courses WHERE user_id=:owner AND id=:course
    """, owner=owner, course=course)
    return course_version(course, row["original_goal"], row["om_classroom"])


async def _position(
    db: AsyncSession, owner: UUID, course: UUID, version: str,
) -> dict[str, Any] | None:
    result = await query(db, """
        SELECT * FROM learning_positions
        WHERE owner_id=:owner AND private_course_id=:course AND course_version=:version
          AND accepted_at<=transaction_timestamp()
        ORDER BY accepted_at DESC,kind
    """, owner=owner, course=course, version=version)
    rows = result.mappings().all()
    if not rows:
        return None
    try:
        material = await learning_material(db, owner, course, None, lock=False)
    except (SnapshotError, ValueError, TypeError, KeyError):
        return None
    for row in rows:
        try:
            locator = position_detail(row, material)["locator"]
        except ValueError:
            continue
        if locator is not None:
            return {
                "locator": locator, "accepted_at": _date(row["accepted_at"]),
                "course_version": version,
            }
    return None


async def _resume_reason(db: AsyncSession, owner: UUID, card: Card) -> str | None:
    if card.classroom["state"] != "failed":
        return "not_safe"
    if not course_generation_enabled():
        return "paused"
    try:
        job, _ = await read_job(db, owner, card.course_id)
        from app.services.account_course_output import enabled as account_mode, rebind_candidate

        if account_mode() and await rebind_candidate(db, job, "classroom"):
            return None
        if continuation_available(job) or (account_mode() and job.scheduler_version == 2):
            state, _ = await classroom_resume(db, job)
            return None if state.ready else "not_safe"
        if job.progress.get("request_pending"):
            return "not_safe"
        if job.scheduler_version == 2:
            await check_step_resume(db, job, "classroom")
        elif resume_blocker(job) is not None:
            return "not_safe"
    except (AuthFailure, SnapshotError, KeyError, TypeError, ValueError):
        return "not_safe"
    return None


async def personal_cover(db: AsyncSession, owner: UUID, card: Card) -> covers.Cover | None:
    if not card.classroom["playable"]:
        return None
    return await covers.personal_cover(
        db, owner, card.course_id, card.edition, await _edition(db, owner, card),
    )


async def personal_row(db: AsyncSession, owner: UUID, card: Card) -> dict[str, Any]:
    course = card.course_id
    version = await _edition(db, owner, card)
    position = quiz = None
    if card.edition == "om" and isinstance(version, str):
        if card.has_position:
            position = await _position(db, owner, course, version)
        try:
            quiz = await _quiz_state(db, owner, course, version)
        except (SnapshotError, KeyError, TypeError, ValueError):
            pass
    cover = None
    if card.classroom["playable"]:
        cover = await covers.personal_cover(db, owner, course, card.edition, version)
    actions = []
    if card.classroom["playable"]:
        actions.append("open_course")
    if not card.edition and card.job_state in ("queued", "running", "failed"):
        actions.append("view_progress")
    reason = None
    if card.job_state == "failed" and not card.edition:
        reason = await _resume_reason(db, owner, card)
        if reason is None:
            actions.append("resume_generation")
    if quiz and quiz["state"] != "unavailable":
        actions.append("open_practice")
    return {
        "course_id": str(course), "display_title": card.title,
        "generated_at": _date(card.generated_at), "last_studied_at": _date(card.last_studied),
        "recent_at": _date(card.recent_at), "course_version": version, "position": position,
        "classroom": card.classroom, "quiz": quiz or _UNAVAILABLE_QUIZ,
        "actions": [*actions, "rename", "move"],
        "resume_reason": reason, "folder_id": str(card.folder_id) if card.folder_id else None,
        "revision": card.revision,
        "cover": cover.descriptor() if cover else covers.DEFAULT,
    }


async def shared_rows(db: AsyncSession, designated: Designated | None) -> list[dict[str, Any]]:
    graph = catalog_knowledge_graph_repository()
    releases = await db.scalars(select(CatalogRelease).where(CatalogRelease.status == "approved"))
    names = {node.id: node.name for node in graph.all_nodes()}
    cards = []
    for release in releases:
        conflict = await one(db, """
            SELECT 1 WHERE EXISTS (SELECT 1 FROM free_courses WHERE id=:id)
                OR EXISTS (SELECT 1 FROM om_course_jobs WHERE course_id=:id)
        """, id=release.id)
        if conflict is not None or await _is_test(db, release.id, designated):
            continue
        try:
            package = release_package(release)
        except (CatalogError, ValueError, TypeError, KeyError):
            continue
        for node in package.nodes.keys() & names.keys():
            cards.append({
                "release_id": str(release.id), "node_id": node, "course_version": package.digest,
                "display_title": names[node], "approved_at": _date(release.approved_at),
                "actions": ["open_shared"], "cover": {"kind": "default"},
            })
    return cards
