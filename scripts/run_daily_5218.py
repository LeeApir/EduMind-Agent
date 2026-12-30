"""Launch the pinned daily workspace. Dispatch requires explicit opt-in."""

import argparse
import asyncio
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from asyncpg import InterfaceError, PostgresError
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]

REVISION = "0082_account_practice_bindings"
ALLOWED_ENV = ("PATH", "HOME", "USER", "LANG", "TMPDIR", "SYSTEMROOT")
DATABASE_FAILURES = (OSError, SQLAlchemyError, PostgresError, InterfaceError, ValueError, TimeoutError)
PRACTICE_COMMAND = re.compile(
    r"/api/courses/[^/]+/(?:basic-quiz/submissions/[^/]+/items/[^/]+/(?:explanation|variant)"
    r"|personalized-practice(?:/[^/]+/continue)?)"
)
FORWARDED = {
    "forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto",
    "x-real-ip", "x-forwarded-port",
}


def private_json(path: Path) -> dict:
    stat = path.stat()
    if path.is_symlink() or not path.is_file() or stat.st_uid != os.getuid() or stat.st_mode & 0o077:
        raise ValueError("Expected a private configuration file owned by this user")
    if stat.st_size > 65536:
        raise ValueError("Configuration file is too large")
    return json.loads(path.read_bytes())


def validate_database(config: dict, *, rehearsal: bool) -> None:
    url = make_url(config["database_url"])
    if url.drivername != "postgresql+asyncpg" or url.host != "127.0.0.1" or url.query:
        raise ValueError("Expected the dedicated loopback PostgreSQL database")
    if rehearsal:
        if url.port != 15437 or not (url.database or "").startswith("edumind_catalog_p15_t020_fa_"):
            raise ValueError("Expected an A-line isolated rehearsal database")
    elif (url.port, url.database) != (15438, "edumind_demo_5218"):
        raise ValueError("Expected the original 5218 database")
    UUID(config["anchor_owner"])


def verify_runtime(config: dict) -> None:
    revision = config["revision"]
    if not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ValueError("Expected a complete pinned revision")
    runtime = ("backend", "web", "scripts", "data", "docker-compose.yml", "pnpm-lock.yaml", "package.json")
    subprocess.run(["git", "diff", "--quiet", revision, "--", *runtime], cwd=ROOT, check=True)
    untracked = subprocess.check_output(
        ["git", "status", "--short", "--untracked-files=all", "--", *runtime], cwd=ROOT,
    )
    if untracked:
        raise ValueError("Runtime files differ from the pinned revision")


def verify_volume() -> None:
    raw = subprocess.check_output(["docker", "inspect", "edumind-demo-5218"], text=True)
    (container,) = json.loads(raw)
    bindings = container["HostConfig"]["PortBindings"]
    mounts = container["Mounts"]
    if bindings.get("5432/tcp") != [{"HostIp": "127.0.0.1", "HostPort": "15438"}] or not any(
        m["Type"] == "volume" and m["Name"] == "edumind-demo-5218-data"
        and m["Destination"] == "/var/lib/postgresql/data"
        for m in mounts
    ):
        raise ValueError("Expected the original 5218 volume and port mapping")


def read_shared(directory: Path, checks: dict) -> tuple[bytes, dict[str, bytes]]:
    def read(name: str) -> bytes:
        path = directory / name
        if path.is_symlink():
            raise ValueError("Shared asset must be a regular local file")
        value = path.read_bytes()
        if hashlib.sha256(value).hexdigest() != checks.get(name):
            raise ValueError("Shared asset digest mismatch")
        return value

    index = read("index.json")
    ids = [str(UUID(entry["release_id"])) for entry in json.loads(index)]
    if len(ids) != 4 or len(set(ids)) != 4:
        raise ValueError("Expected the four approved shared copies")
    entries = {}
    for ident in ids:
        raw = read(ident + ".json")
        if set(json.loads(raw)) != {"artifact", "draft", "questions"}:
            raise ValueError("Invalid shared copy")
        entries[ident] = raw
    return index, entries


async def checked_database(engine: AsyncEngine, config: dict) -> None:
    from sqlalchemy import text

    try:
        async with asyncio.timeout(3), engine.connect() as conn:
            await conn.execute(text("SET TRANSACTION READ ONLY"))
            actual = await conn.execute(text("""
                SELECT current_database(), (SELECT version_num FROM alembic_version),
                  EXISTS (SELECT 1 FROM users WHERE id=:owner AND kind='account')
            """), {"owner": UUID(config["anchor_owner"])})
            expected = make_url(config["database_url"]).database, REVISION, True
            if tuple(actual.one()) != expected:
                raise ValueError("Wrong database identity, revision or account anchor")
    except TimeoutError:
        raise ValueError("Database is temporarily unavailable") from None


async def run_account_queue(runtime, config, *, parent_pid):
    from app.services.account_evaluation_worker import dispatch_account_evaluation
    from app.services.account_probe_worker import dispatch_probe
    from app.services.basic_quiz_worker import dispatch_next as quiz_turn
    from app.services.course_runtime import dispatch_next as course_turn
    from app.services.course_step_store import StepConflict
    from app.services.free_course_snapshots import SnapshotError
    from app.services.personalized_worker import dispatch_practice
    from app.services.quiz_followup_explanation import ExplanationHandler
    from app.services.quiz_followup_variant_generation import VariantHandler
    from app.services.quiz_followup_worker import dispatch_next as followup_turn

    def no_default():
        raise RuntimeError("An account task must select its own provider")

    handlers = {"explanation": ExplanationHandler(), "variant": VariantHandler()}
    while os.getppid() == parent_pid:
        try:
            await checked_database(runtime.engine, config)
            await dispatch_probe(runtime.factory)
            await course_turn(runtime.factory)
            await quiz_turn(runtime.factory, gateway_factory=no_default)
            await followup_turn(runtime.factory, handlers=handlers, gateway_factory=no_default)
            await dispatch_practice(runtime.factory, no_default)
            await dispatch_account_evaluation(runtime.factory)
        except (*DATABASE_FAILURES, StepConflict, SnapshotError):
            pass
        await asyncio.sleep(0.5)


async def dispatch_process(config, parent_pid):
    from app.core.database import DatabaseRuntime, create_database_engine
    from sqlalchemy.ext.asyncio import async_sessionmaker

    engine = create_database_engine(config["database_url"])
    try:
        runtime = DatabaseRuntime(engine=engine, factory=async_sessionmaker(engine, expire_on_commit=False))
        await run_account_queue(runtime, config, parent_pid=parent_pid)
    finally:
        await engine.dispose()


def make_app(config: dict, shared, *, web_port: int, api_port: int, start_worker=None):
    from contextlib import asynccontextmanager

    from fastapi import Request
    from fastapi.responses import JSONResponse, Response

    from app.core import provider_factory
    from app.services.account_practice_output import evaluation_online
    from app.core.database import create_database_engine, database_lifespan
    from sqlalchemy.ext.asyncio import async_sessionmaker

    def disabled(*_args, **_kwargs):
        raise RuntimeError("Model dispatch is disabled in the daily launcher")

    provider_factory.build_default_provider_gateway = disabled
    provider_factory.build_server_provider_gateway = disabled
    from app.main import app

    end_hosts = {f"127.0.0.1:{port}" for port in (web_port, api_port)}

    worker = None

    @asynccontextmanager
    async def lifespan(application):
        nonlocal worker
        async with database_lifespan(application) as state:
            runtime = state["database_runtime"]
            runtime.engine = create_database_engine()
            runtime.factory = async_sessionmaker(runtime.engine, expire_on_commit=False)
            if start_worker is not None:
                worker = start_worker()
            try:
                yield state
            finally:
                if worker is not None:
                    if worker.poll() is None:
                        worker.terminate()
                        try:
                            await asyncio.to_thread(worker.wait, 5)
                        except subprocess.TimeoutExpired:
                            worker.kill()
                            await asyncio.to_thread(worker.wait)
                    worker = None

    app.router.lifespan_context = lifespan

    @app.middleware("http")
    async def protect(request: Request, call_next):
        if (not request.client or request.client.host != "127.0.0.1"
                or request.headers.get("host") not in end_hosts
                or FORWARDED.intersection(request.headers.keys())):
            return JSONResponse({"code": "LOCAL_WORKSPACE_ONLY"}, 403)
        path = request.url.path
        if path == "/api/local-editions" or path.startswith("/api/local-editions/"):
            if request.method not in ("GET", "HEAD"):
                return JSONResponse({"code": "METHOD_NOT_ALLOWED"}, 405)
            if shared is None:
                return JSONResponse({"code": "SHARED_RESOURCES_UNAVAILABLE"}, 503)
            index, entries = shared
            body = index if path == "/api/local-editions" else entries.get(path.split("/")[-1])
            if body is None:
                return JSONResponse({"code": "NOT_FOUND"}, 404)
            return Response(body, media_type="application/json")
        if path.startswith("/api/") or path == "/ready":
            runtime = request.state.database_runtime
            try:
                await checked_database(runtime.engine, config)
            except DATABASE_FAILURES:
                return JSONResponse({"code": "DATABASE_UNAVAILABLE"}, 503)
            online = worker is not None and worker.poll() is None
            if path == "/ready":
                return JSONResponse({"status": "ready", "generation": online, "shared": shared is not None})
            if start_worker is not None and not online:
                if path == "/api/runtime" and request.method == "GET":
                    return JSONResponse({"mode": "dynamic", "om_generation_available": False})
                if request.method == "POST" and (
                    path.startswith("/api/om-course-jobs") or PRACTICE_COMMAND.fullmatch(path) or
                    (path.startswith("/api/settings/providers/") and path.endswith("/test"))
                ):
                    return JSONResponse({"code": "GENERATION_DISABLED"}, 409)
            token = evaluation_online.set(online)
            try:
                return await call_next(request)
            finally:
                evaluation_online.reset(token)
        return await call_next(request)

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--rehearsal", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--enable-account-dispatch", action="store_true")
    mode.add_argument("--account-worker", type=int, metavar="PARENT_PID", help=argparse.SUPPRESS)
    mode.add_argument("--web", action="store_true", help="Start the pinned Vue front end")
    mode.add_argument("--status", action="store_true", help="Read owner-local settings and use")
    mode.add_argument("--stop", action="store_true", help="Persist account-wide dispatch stop")
    args = parser.parse_args()
    api, web = (8207, 5297) if args.rehearsal else (8198, 5218)
    config = private_json(args.config)
    validate_database(config, rehearsal=args.rehearsal)
    if not args.rehearsal:
        verify_runtime(config)
    if not args.rehearsal:
        verify_volume()
    if args.stop:
        from app.core.database import create_database_engine
        from app.services import account_model_settings as settings
        from app.services.account_dispatch_scope import SINGLETON
        from sqlalchemy.ext.asyncio import async_sessionmaker

        async def stop_account():
            engine = create_database_engine(config["database_url"])
            try:
                await checked_database(engine, config)
                owner = UUID(config["anchor_owner"])
                sessions = async_sessionmaker(engine)
                async with sessions.begin() as db:
                    if not await settings.lock_account(db, owner):
                        raise ValueError("Invalid account")
                    row = await settings.get(db, owner, "budget", SINGLETON)
                    data = row["data"] if row else {"limits": []}
                    await settings.save(db, owner, "budget", SINGLETON,
                                        row["version"] + 1 if row else 2,
                                        {**data, "paused": True})
            finally:
                await engine.dispose()

        try:
            asyncio.run(stop_account())
        except DATABASE_FAILURES:
            parser.exit(1, "Database unavailable or identity mismatch\n")
        return
    if args.status:
        from app.core.database import create_database_engine
        from scripts.daily_5218_catalog import active_price, confirmation_id
        from scripts.daily_5218_policy import PreferenceStore, owner_usage
        from sqlalchemy.ext.asyncio import AsyncSession

        owner = UUID(config["anchor_owner"])
        preferences = PreferenceStore(args.config.parent).read(owner)

        async def read_status() -> dict:
            engine = create_database_engine(config["database_url"])
            try:
                await checked_database(engine, config)
                async with AsyncSession(engine) as db:
                    return await owner_usage(db, owner)
            finally:
                await engine.dispose()

        try:
            usage = asyncio.run(read_status())
        except DATABASE_FAILURES:
            parser.exit(1, "Database unavailable or identity mismatch\n")
        now = datetime.now(UTC)
        catalog = {}
        for route, state in preferences.catalog.items():
            active = active_price(state, now)
            catalog[route] = {
                "active": active.model_dump(mode="json") if active else None,
                "recheck_required": state.recheck_required,
                "confirmation_id": confirmation_id(state.pending) if state.pending and state.source_available else None,
            }
        preferences_status = {
            "spending_limit_micros": preferences.monthly_budget_micros,
            "reminder_micros": preferences.reminder_micros,
            "current_cost_micros": None,
        }
        print(json.dumps({"settings": preferences.model_dump(mode="json"), "usage": usage,
                          "catalog": catalog, "budget": preferences_status,
                          "dispatch_enabled": False}, default=int))
        return
    env = {key: os.environ[key] for key in ALLOWED_ENV if key in os.environ}
    if args.web:
        # The Vite plugin preserves the existing checked shared-course submission path.
        env.update(EDUMIND_DAILY_5218="1", EDUMIND_API_PROXY_TARGET=f"http://127.0.0.1:{api}")
        web_root = ROOT / "web"
        os.chdir(web_root)
        os.execvpe("node", ["node", str(web_root / "node_modules/vite/bin/vite.js"),
                            "--host", "127.0.0.1", "--port", str(web), "--strictPort"], env)
    try:
        shared = read_shared(args.config.parent / "shared", config["shared_sha256"])
    except (OSError, ValueError, TypeError, KeyError):
        shared = None
        print("Shared resources unavailable", file=sys.stderr)
    if args.account_worker is not None and (
        args.account_worker <= 1 or os.getppid() != args.account_worker
    ):
        parser.error("Worker must be started by the daily API supervisor")
    dispatch = args.enable_account_dispatch or args.account_worker is not None
    for name in ("EDUMIND_CREDENTIAL_KEYRING_JSON", "EDUMIND_CREDENTIAL_ACTIVE_KEY_ID",
                 "EDUMIND_ACCOUNT_OUTPUT_CAPABILITIES", "EDUMIND_LOCAL_MODEL_PRICES"):
        if name in os.environ:
            env[name] = os.environ[name]
    if dispatch:
        from app.core.credential_crypto import CredentialKeyring
        from app.services.course_output import load_course_output

        CredentialKeyring.from_environment()
        if load_course_output("EDUMIND_ACCOUNT_OUTPUT_CAPABILITIES", account_catalog=True) is None:
            parser.error("Account output evidence is required")
    os.environ.clear()
    os.environ.update(env, EDUMIND_DATABASE_URL=config["database_url"],
                      EDUMIND_LOOPBACK_HTTP="1", EDUMIND_PRODUCT_MODE="dynamic",
                      EDUMIND_OM_GENERATION_DEV="0", EDUMIND_ACCOUNT_PROBES_STOPPED="1",
                      EDUMIND_PUBLIC_ORIGIN=f"http://127.0.0.1:{web}")
    if dispatch:
        os.environ.update(EDUMIND_OM_GENERATION_DEV="1", EDUMIND_OM_SCHEDULER="step",
                          EDUMIND_ACCOUNT_DAILY_DISPATCH="1", EDUMIND_OM_CLASSROOM_CONTINUATION="1",
                          EDUMIND_ACCOUNT_PROBES_STOPPED="0", EDUMIND_ACCOUNT_WORKER_READY="1")
    from scripts.live_demo_courses import loopback_audit

    if args.account_worker is not None:
        # Only the separate worker reaches pinned provider transports. Rehearsal
        # mode retains the loopback boundary even in the worker.
        if args.rehearsal:
            sys.addaudithook(loopback_audit)
        asyncio.run(dispatch_process(config, args.account_worker))
        return

    def start_worker():
        argv = [sys.executable, str(Path(__file__).resolve()), str(args.config.resolve()), "--account-worker", str(os.getpid())]
        if args.rehearsal:
            argv.append("--rehearsal")
        return subprocess.Popen(argv, cwd=ROOT)

    import uvicorn

    sys.addaudithook(loopback_audit)
    uvicorn.run(make_app(config, shared, web_port=web, api_port=api,
                         start_worker=start_worker if dispatch else None),
                host="127.0.0.1", port=api, proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
