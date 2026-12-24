"""Historical head-goal fixture enqueue, outside the application package."""

import os
from typing import Any
from uuid import UUID

from sqlalchemy.engine import make_url

from app.core.database import get_database_url
from app.services import head_course_materials as m
from app.services.free_course_snapshots import SnapshotError, SnapshotRepository
from app.services.head_course_generation import require_development_database


def development_enabled() -> bool:
    if os.environ.get("EDUMIND_HEAD_GOAL_DEVELOPMENT") != "1":
        return False
    require_development_database()
    return True


async def enqueue(sessions, owner: UUID, body: dict[str, Any], key: str) -> dict[str, Any]:
    require_development_database()
    support = m.support_for_goal(body["goal"])
    if body.get("code_language", "c") != "c":
        raise SnapshotError("HEAD_GOAL_UNSUPPORTED")
    config = {"prompt_version": support["version"]}
    window_seconds = None
    if os.environ.get("EDUMIND_HEAD_DEEPSEEK_DEVELOPMENT") == "1":
        from scripts import head_course_deepseek_wire as direct

        db_name = make_url(get_database_url()).database
        if (db_name, body["goal"]) == (direct.DATABASE, m.FIXED_GOAL):
            config["policy_version"] = direct.BATCH
        elif db_name in direct.EMPTY_BATCH_BY_DATABASE and body["goal"] == m.EMPTY_GOAL:
            config["policy_version"] = direct.EMPTY_BATCH_BY_DATABASE[db_name]
        else:
            raise SnapshotError("HEAD_DIRECT_OPERATION_REQUIRED")
        window_seconds = direct.WINDOW_SECONDS
    elif body["goal"] == m.EMPTY_GOAL:
        raise SnapshotError("HEAD_DIRECT_OPERATION_REQUIRED")
    async with sessions() as db, db.begin():
        repo = SnapshotRepository(db, owner)
        result = await repo.create_course(
            body["goal"], key=key, config=config, operation_window_seconds=window_seconds
        )
        return result
