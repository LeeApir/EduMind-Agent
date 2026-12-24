"""Import the final JSON result from the embedded engine for an existing student."""

import argparse
import asyncio
import json
from pathlib import Path
from uuid import UUID

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.database import create_database_engine
from app.services.free_course_snapshots import SnapshotError
from app.services.generated_classrooms import MAX_RESULT_BYTES, save_generated_classroom


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner-id", required=True, type=UUID)
    parser.add_argument("--course-id", required=True, type=UUID)
    parser.add_argument("--goal", required=True)
    parser.add_argument("artifact", type=Path)
    args = parser.parse_args()
    with args.artifact.open("rb") as file:
        raw = file.read(MAX_RESULT_BYTES + 1)
    if len(raw) > MAX_RESULT_BYTES:
        parser.error("Engine result exceeds the import size limit")
    try:
        result = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError):
        parser.error("Expected a single UTF-8 engine result object")
    if not isinstance(result, dict):
        parser.error("Expected a single engine result object")

    engine = create_database_engine()
    try:
        async with async_sessionmaker(engine).begin() as db:
            await save_generated_classroom(db, args.owner_id, args.course_id, args.goal, result)
    except SnapshotError as error:
        parser.error(error.code)
    finally:
        await engine.dispose()
    print(f"/courses/{args.course_id}/classroom")


if __name__ == "__main__":
    asyncio.run(main())
