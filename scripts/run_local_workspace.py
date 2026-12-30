"""Start the account-based workspace API on loopback, without automatic migrations."""

import argparse
import asyncio
import os
import sys
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[1]
FORWARDED = frozenset(
    {
        "forwarded",
        "x-forwarded-for",
        "x-forwarded-host",
        "x-real-ip",
        "x-forwarded-proto",
        "x-forwarded-port",
    }
)


def api_environment(args) -> dict[str, str]:
    env = {
        key: os.environ[key]
        for key in ("PATH", "HOME", "USER", "LANG", "TMPDIR")
        if key in os.environ
    }
    if args.rehearsal:
        from scripts.run_catalog_db_tests import test_environment

        if not args.rehearsal.startswith("edumind_catalog_p15_t020_"):
            raise ValueError("Use a dedicated rehearsal database")
        env["EDUMIND_DATABASE_URL"] = test_environment(args.rehearsal)[
            "EDUMIND_DATABASE_URL"
        ]
        env["EDUMIND_PRODUCT_MODE"] = "catalog_only"
        env["EDUMIND_TEST_CATALOG_USER_ID"] = os.getenv(
            "EDUMIND_TEST_CATALOG_USER_ID", ""
        )
    else:
        settings = dotenv_values(ROOT / ".env", interpolate=False)
        value = settings.get("EDUMIND_WORKSPACE_DATABASE_URL")
        if not value:
            raise ValueError("Configure the approved workspace database first")
        url = make_url(value)
        if (
            url.drivername != "postgresql+asyncpg"
            or url.host != "127.0.0.1"
            or not url.database
        ):
            raise ValueError("Use a loopback PostgreSQL workspace")
        env["EDUMIND_TEST_CATALOG_USER_ID"] = (
            settings.get("EDUMIND_TEST_CATALOG_USER_ID") or ""
        )
        env["EDUMIND_DATABASE_URL"] = value
        env["EDUMIND_PRODUCT_MODE"] = "catalog_only"
    env["EDUMIND_LOOPBACK_HTTP"] = "1"
    env["EDUMIND_PUBLIC_ORIGIN"] = f"http://127.0.0.1:{args.web_port}"
    return env


async def verify_schema() -> None:
    from sqlalchemy import text

    from app.core.database import create_database_engine

    engine = create_database_engine()
    try:
        async with engine.connect() as connection:
            revision = await connection.scalar(
                text("SELECT version_num FROM alembic_version")
            )
            if revision != "0060_history_binding":
                raise ValueError(
                    "Prepare and verify the candidate schema before starting"
                )
    finally:
        await engine.dispose()


def serve(args) -> None:
    import uvicorn
    from fastapi import Request
    from fastapi.responses import JSONResponse
    from starlette.middleware.base import RequestResponseEndpoint

    from app.api.history_recovery import router as history_recovery
    from app.core import provider_factory
    from app.core.auth import LOCAL_COOKIE_NAME
    from app.main import app
    from scripts.live_demo_courses import loopback_audit, mount_test_catalog

    asyncio.run(verify_schema())
    web_host = f"127.0.0.1:{args.web_port}"
    api_host = f"127.0.0.1:{args.api_port}"

    @app.middleware("http")
    async def loopback_only(request: Request, call_next: RequestResponseEndpoint):
        if (
            request.client is None
            or request.client.host != "127.0.0.1"
            or request.headers.get("host") not in {web_host, api_host}
            or any(field in request.headers for field in FORWARDED)
        ):
            return JSONResponse({"code": "LOCAL_WORKSPACE_ONLY"}, status_code=403)
        response = await call_next(request)
        if not args.rehearsal and request.headers.get("host") == web_host:
            for name in ("edumind_session", LOCAL_COOKIE_NAME):
                if name in request.cookies:
                    response.delete_cookie(name, path="/", httponly=True, samesite="lax")
        return response

    if args.rehearsal:
        app.include_router(history_recovery)
        app.state.history_recovery_enabled = True
        sys.addaudithook(loopback_audit)

        def forbidden(*_args, **_kwargs):
            raise RuntimeError("Provider disabled during rehearsal")

        provider_factory.build_default_provider_gateway = forbidden
        provider_factory.build_server_provider_gateway = forbidden
    mount_test_catalog(app)
    uvicorn.run(
        app, host="127.0.0.1", port=args.api_port, access_log=False, proxy_headers=False
    )


if __name__ == "__main__":
    sys.path[:0] = [str(ROOT), str(ROOT / "backend")]
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--rehearsal", metavar="TEST_DATABASE")
    mode.add_argument("--open-confirmed", action="store_true")
    parser.add_argument("--api-port", type=int, default=8197)
    parser.add_argument("--web-port", type=int, default=5217)
    args = parser.parse_args()
    if not all(1024 <= port <= 65535 for port in (args.api_port, args.web_port)):
        parser.error("Use unprivileged loopback ports")
    try:
        environment = api_environment(args)
        os.environ.clear()
        os.environ.update(environment)
        serve(args)
    except (KeyError, ValueError) as failure:
        parser.error(str(failure))
