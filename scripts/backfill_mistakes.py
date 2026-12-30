"""Verify and backfill the original mistake index on an explicitly selected database."""

import argparse
import asyncio
import os
import sys

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.database import create_database_engine
from app.services.mistake_entries import (
    BackfillError,
    BackfillResult,
    backfill_original_mistakes,
)


async def run(database: str, batch_size: int) -> BackfillResult:
    engine = create_database_engine(database)
    try:
        sessions = async_sessionmaker(engine)
        async with sessions.begin() as db:
            return await backfill_original_mistakes(db, batch_size=batch_size)
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--batch-size", type=int, choices=range(1, 1001), default=100, metavar="1-1000"
    )
    args = parser.parse_args()
    database = os.getenv("EDUMIND_DATABASE_URL")
    if not database:
        parser.error("Set EDUMIND_DATABASE_URL to the intended database.")
    try:
        report = asyncio.run(run(database, args.batch_size))
    except BackfillError as error:
        print(f"Backfill rolled back. {error}", file=sys.stderr)
        return 1
    print(
        f"Verified {report.submissions} submissions and {report.mistakes} mistakes. Inserted {report.inserted}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
