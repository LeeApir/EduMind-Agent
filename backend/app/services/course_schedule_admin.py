"""Local operator CLI for the course scheduler. Run with the intended database configured."""

import argparse
import asyncio
from uuid import UUID

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.database import create_database_engine
from app.services.course_history import (
    HistoryApproval,
    preflight_history,
    rollback_history,
    switch_history,
)
from app.services.course_runtime import activate_dispatch
from app.services.course_step_store import JobScope


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    activate = commands.add_parser("activate")
    activate.add_argument("--old-workers-drained", required=True, action="store_true")
    for name in ("preflight", "switch", "rollback"):
        command = commands.add_parser(name)
        command.add_argument("--owner", type=UUID, required=True)
        command.add_argument("--job", type=UUID, required=True)
        if name != "rollback":
            command.add_argument("--branch", choices=("classroom", "handout"), required=True)
        else:
            command.add_argument("--transition", type=UUID, required=True)
        if name == "switch":
            command.add_argument("--source-digest", required=True)
            command.add_argument("--approval", required=True)
            command.add_argument("--key", required=True)
            command.add_argument("--grant", type=UUID, required=True)
    return parser.parse_args()


async def main(args: argparse.Namespace) -> str:
    engine = create_database_engine()
    try:
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with sessions.begin() as db:
            if args.command == "activate":
                await activate_dispatch(db, drained=args.old_workers_drained)
                return "Common dispatch enabled."
            scope = JobScope(args.owner, args.job)
            if args.command == "preflight":
                return await preflight_history(db, scope, args.branch)
            if args.command == "switch":
                return str(
                    await switch_history(
                        db,
                        HistoryApproval(
                            scope,
                            args.branch,
                            args.source_digest,
                            args.approval,
                            args.key,
                            args.grant,
                        ),
                    )
                )
            await rollback_history(db, scope, args.transition)
            return "Legacy strategy restored."
    finally:
        await engine.dispose()


if __name__ == "__main__":
    print(asyncio.run(main(arguments())))
