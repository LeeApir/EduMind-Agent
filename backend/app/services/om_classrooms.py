"""Admit a finished engine result to its private course record."""

import json
import re
from copy import deepcopy
from typing import Any
from uuid import UUID

from nh3 import Cleaner
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import User
from app.models.free_course import FreeCourse
from app.services.free_course_contract import validate
from app.services.free_course_snapshots import SnapshotError

MAX_RESULT_BYTES = 512 * 1024
INLINE_IMAGE = re.compile(r"data:image/(?:png|jpeg|gif|webp);base64,[A-Za-z0-9+/]+={0,2}")
RICH_TEXT = Cleaner(
    tags={
        "b",
        "br",
        "code",
        "div",
        "em",
        "i",
        "li",
        "ol",
        "p",
        "pre",
        "s",
        "small",
        "span",
        "strong",
        "sub",
        "sup",
        "u",
        "ul",
    },
    attributes={"*": {"style"}, "span": {"class"}},
    filter_style_properties={
        "background-color",
        "color",
        "display",
        "font-family",
        "font-size",
        "font-style",
        "font-weight",
        "height",
        "line-height",
        "margin-left",
        "margin-right",
        "min-width",
        "position",
        "text-align",
        "text-decoration",
        "top",
        "vertical-align",
        "white-space",
        "width",
    },
)


def _clean_text(value: Any) -> str:
    if not isinstance(value, str):
        raise SnapshotError("INVALID_OM_CLASSROOM")
    return RICH_TEXT.clean(value)


def admit_om_classroom(course_id: UUID, result: dict[str, Any]) -> dict[str, Any]:
    try:
        size = len(json.dumps(result, ensure_ascii=False, allow_nan=False).encode())
    except (TypeError, ValueError, RecursionError):
        raise SnapshotError("INVALID_OM_CLASSROOM") from None
    if size > MAX_RESULT_BYTES or result.get("type") != "result":
        raise SnapshotError("INVALID_OM_CLASSROOM")

    scene = deepcopy(result.get("scene"))
    artifact = {
        "title": result.get("courseTitle"),
        "language_directive": result.get("languageDirective"),
        "scene": scene,
    }
    validate("OmClassroom", artifact)
    if scene["stageId"] != str(course_id):
        raise SnapshotError("INVALID_OM_CLASSROOM")
    canvas = scene["content"]["canvas"]
    if canvas.get("background", {}).get("type") not in (None, "solid", "gradient"):
        raise SnapshotError("INVALID_OM_CLASSROOM")

    element_ids: set[str] = set()
    for element in canvas["elements"]:
        kind = element["type"]
        if element["id"] in element_ids:
            raise SnapshotError("INVALID_OM_CLASSROOM")
        element_ids.add(element["id"])
        if kind == "text":
            element["content"] = _clean_text(element.get("content"))
        elif kind == "shape" and "text" in element:
            if not isinstance(element["text"], dict):
                raise SnapshotError("INVALID_OM_CLASSROOM")
            element["text"]["content"] = _clean_text(element["text"].get("content"))
        elif kind == "latex" and "html" in element:
            element["html"] = _clean_text(element["html"])
        elif kind == "image" and (
            not isinstance(element.get("src"), str) or not INLINE_IMAGE.fullmatch(element["src"])
        ):
            raise SnapshotError("INVALID_OM_CLASSROOM")

    for action in scene["actions"]:
        if action["type"] == "speech":
            action.pop("audioRef", None)
        elif action["elementId"] not in element_ids:
            raise SnapshotError("INVALID_OM_CLASSROOM")
    if not any(
        action["type"] == "speech" and action["text"].strip() for action in scene["actions"]
    ):
        raise SnapshotError("INVALID_OM_CLASSROOM")
    return artifact


async def save_om_classroom(
    db: AsyncSession,
    owner_id: UUID,
    course_id: UUID,
    goal: str,
    result: dict[str, Any],
) -> None:
    """Insert the completed course atomically and allow an identical import to be replayed."""
    if not goal.strip() or len(goal) > 4000:
        raise SnapshotError("INVALID_OM_CLASSROOM")
    artifact = admit_om_classroom(course_id, result)
    if await db.scalar(select(User.id).where(User.id == owner_id)) is None:
        raise SnapshotError("NOT_FOUND")
    inserted = await db.scalar(
        insert(FreeCourse)
        .values(id=course_id, user_id=owner_id, original_goal=goal, om_classroom=artifact)
        .on_conflict_do_nothing(index_elements=[FreeCourse.id])
        .returning(FreeCourse.id)
    )
    if inserted is not None:
        return
    existing = await db.scalar(
        select(FreeCourse).where(FreeCourse.id == course_id, FreeCourse.user_id == owner_id)
    )
    if existing is None:
        raise SnapshotError("NOT_FOUND")
    if existing.original_goal != goal or existing.om_classroom != artifact:
        raise SnapshotError("OM_CLASSROOM_ALREADY_EXISTS")
