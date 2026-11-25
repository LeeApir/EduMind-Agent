"""Reproduce only T108 local development lifecycle; no workers, Provider or .env."""

import argparse
import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))
WORK = Path("/tmp/edumind-t108")


def saved_course_bindings():
    package = ROOT / "docs/acceptance"
    sources = {
        "head": "phase-1.5-shared-live-reuse-t127/head-browser-verification.json",
        "stack": "phase-1.5-shared-live-reuse-t127/stack-browser-verification.json",
        "queue": "phase-1.5-shared-live-reuse-t127/queue-browser-verification.json",
        "binary-search": "phase-1.5-binary-search-program-frames-t130/browser-verification.json",
    }
    return [
        {**json.loads((package / path).read_bytes())["binding"], "topic": topic}
        for topic, path in sources.items()
    ]


def open_saved_courses(env, *, headless=False, verify_classroom=False, catalog_only=False):
    """Local OS access restores the original guest only for four fixed saved versions."""
    import asyncio
    from datetime import datetime, timedelta, timezone
    from secrets import token_urlsafe
    from uuid import UUID

    from playwright.sync_api import expect, sync_playwright
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.core.auth import COOKIE_NAME, SESSION_LIFETIME_SECONDS, token_hash
    from app.models.auth import GuestSessionRecord, User
    from app.models.free_course import FreeCourse
    from app.services.free_scene_availability import read_ready_scene
    from scripts.head_course_goal import raw_io_audit

    sys.addaudithook(raw_io_audit)
    bindings = saved_course_bindings()

    async def restore():
        engine = create_async_engine(env["EDUMIND_DATABASE_URL"])
        try:
            async with async_sessionmaker(engine).begin() as db:
                owner = None
                titles = []
                for binding in bindings:
                    course = await db.get(FreeCourse, UUID(binding["course_id"]))
                    if course is None or (owner is not None and course.user_id != owner):
                        raise RuntimeError("Saved courses missing or owners differ")
                    owner = course.user_id
                    titles.append(course.original_goal)
                    scene = await read_ready_scene(
                        db, owner, course.id, version=binding["version"],
                        scene_id=UUID(binding["scene_id"]),
                    )
                    if (
                        scene["scene_version_id"] != binding["scene_version_id"]
                        or scene["generation_source"]["candidate_digest"] != binding["candidate_digest"]
                    ):
                        raise RuntimeError("Saved course version changed")
                user = await db.get(User, owner)
                if user is None or not user.is_guest:
                    raise RuntimeError("Original development guest required")
                now = datetime.now(timezone.utc)
                token = token_urlsafe(32)
                db.add(GuestSessionRecord(
                    token_hash=token_hash(token), user_id=owner, created_at=now,
                    expires_at=now + timedelta(seconds=SESSION_LIFETIME_SECONDS),
                ))
            return str(owner), token, titles
        finally:
            await engine.dispose()

    owner, token, titles = asyncio.run(restore())
    entry = "http://127.0.0.1:5217/"
    with sync_playwright() as p:
        if verify_classroom:
            from web.tests.e2e.t131_classroom import verify
            verify(p, dict(name=COOKIE_NAME, value=token, httpOnly=True, sameSite="Lax",
                           expires=int(time.time()) + SESSION_LIFETIME_SECONDS), catalog_only=catalog_only)
            return
        browser = p.chromium.launch(headless=headless)
        context = browser.new_context()
        context.add_cookies([dict(
            name=COOKIE_NAME, value=token, url=entry, httpOnly=True, sameSite="Lax",
        )])
        pages = []
        for binding in bindings:
            page = context.new_page()
            page.goto(entry)
            page.wait_for_load_state("networkidle")
            page.evaluate(
                """({owner,b}) => sessionStorage.setItem('edumind:free:location:'+owner,
                JSON.stringify({page:'course',course:b.course_id,operation:b.operation_id,
                    version:b.version,scene:b.scene_id}))""",
                dict(owner=owner, b=binding),
            )
            page.reload()
            if binding["topic"] in {"stack", "binary-search"}:
                if binding.get("topic") == "stack":
                    expect(page.locator(".bs-panel [data-plates]")).to_have_attribute("data-plates", "1")
                else:
                    expect(page.locator(".bs-panel [data-frame]")).to_have_attribute("data-frame", "f0")
                page.get_by_role("button", name="随堂练习", exact=True).click()
                expect(page.get_by_role("region", name="随堂练习").get_by_role("textbox")).to_have_count(4)
                page.get_by_role("button", name="课堂", exact=True).click()
                pages.append(page)
                continue
            expect(page.locator(".course-workspace .scene-content")).to_be_visible()
            first_frame = "f00" if binding.get("topic") == "head" else "f0"
            expect(page.locator(".head-replay-frame")).to_have_attribute("data-frame", first_frame)
            expect(page.get_by_role("region", name="随堂练习").get_by_role("textbox")).to_have_count(4)
            pages.append(page)
        history = context.new_page()
        history.goto(entry)
        history.get_by_role("button", name="学习记录", exact=True).click()
        for title in titles:
            expect(history.get_by_role("button", name=title, exact=True).first).to_be_visible()
        history.bring_to_front()
        if headless:
            print("Four exact saved courses opened with the original guest; four exercises each.")
            browser.close()
        else:
            print("Four courses are open. Use 学习记录 to switch. Close this browser to end.", flush=True)
            while browser.is_connected() and context.pages:
                try:
                    context.pages[0].wait_for_timeout(1000)
                except Exception:
                    if not browser.is_connected() or not context.pages:
                        break
                    raise
            browser.close()


def environment(database_name="edumind_catalog_p15_t108_dev", api_port=8178):
    import run_catalog_db_tests as database

    database.CONTAINER = "edumind-phase1-t037-pg"
    raw = database.test_environment(database_name)
    env = {
        k: raw[k]
        for k in (
            "PATH",
            "HOME",
            "USER",
            "LANG",
            "TMPDIR",
            "EDUMIND_DATABASE_URL",
            "EDUMIND_TEST_DATABASE_URL",
        )
        if k in raw
    }
    env.update(
        PYTHONPATH=str(ROOT / "backend") + ":" + str(ROOT),
        EDUMIND_PRODUCT_MODE="dynamic",
        EDUMIND_HEAD_GOAL_DEVELOPMENT="1",
        EDUMIND_API_PROXY_TARGET=f"http://127.0.0.1:{api_port}",
    )
    WORK.mkdir(exist_ok=True)
    WORK.chmod(0o700)
    path = WORK / "env.json"
    path.write_text(json.dumps(env))
    path.chmod(0o600)
    return env


def main():
    global WORK
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--profile",
        choices=[
            "t108", "fixed", "archive", "direct", "aiapi", "empty", "empty-r02", "stack",
            "trial-replay", "queue", "binary-search", "live-reuse",
        ],
        default="t108",
    )
    p.add_argument("--prepare", action="store_true")
    p.add_argument("--start", action="store_true")
    p.add_argument("--test", action="store_true")
    p.add_argument("--check-migration", action="store_true")
    p.add_argument("--open-courses", action="store_true", help="Open the four saved live-reuse courses")
    p.add_argument("--verify-classroom", choices=["existing", "catalog-only"],
                   help="Verify the T131 journey on the local live-reuse development entry")
    a = p.parse_args()
    if a.verify_classroom and (a.profile != "live-reuse" or any((a.start,a.prepare,a.test,a.open_courses,a.check_migration))):
        p.error("--verify-classroom is standalone and requires --profile live-reuse")
    if a.open_courses and (a.profile != "live-reuse" or a.prepare or a.test or a.check_migration):
        p.error("--open-courses requires --profile live-reuse and supports only --start")
    if not any((a.prepare, a.start, a.test, a.check_migration, a.open_courses, a.verify_classroom)):
        p.error("Choose action")
    if a.profile == "fixed":
        if a.check_migration or a.test:
            p.error("Use the T111 checks listed in its execution package")
        WORK = Path("/tmp/edumind-t111-live")
    database_name, api_port, web_port = "edumind_catalog_p15_t108_dev", 8178, 5198
    if a.profile == "fixed":
        database_name = "edumind_catalog_p15_t108_t111_live"
    elif a.profile == "archive":
        if a.check_migration or a.test:
            p.error("Use the T112 checks listed in its delivery record")
        WORK = Path("/tmp/edumind-t112")
        database_name, api_port, web_port = "edumind_catalog_p15_t108_t112", 8182, 5202
    elif a.profile == "direct":
        if a.check_migration or a.test:
            p.error("Use the T114 checks listed in its execution package")
        WORK = Path("/tmp/edumind-t114")
        database_name, api_port, web_port = "edumind_catalog_p15_t108_t114", 8184, 5204
    elif a.profile == "empty":
        if a.check_migration or a.test:
            p.error("Use the T118 checks listed in its execution package")
        WORK = Path("/tmp/edumind-t118")
        database_name, api_port, web_port = "edumind_catalog_p15_t108_t118", 8188, 5208
    elif a.profile == "empty-r02":
        if a.check_migration or a.test:
            p.error("Use the T118 checks listed in its execution package")
        WORK = Path("/tmp/edumind-t118-r02")
        database_name, api_port, web_port = (
            "edumind_catalog_p15_t108_t118_r02",
            8190,
            5210,
        )
    elif a.profile == "stack":
        if a.check_migration or a.test:
            p.error("Use the targeted T119 checks")
        from app.services.stack_course_publication import DATABASE

        WORK = Path("/tmp/edumind-t119")
        database_name, api_port, web_port = DATABASE, 8192, 5212
    elif a.profile == "queue":
        if a.check_migration or a.test:
            p.error("Use the targeted T121 checks")
        from app.services.course_trial_publication import QUEUE

        WORK = Path("/tmp/edumind-t121")
        database_name, api_port, web_port = QUEUE.database, 8194, 5214
    elif a.profile == "binary-search":
        if a.check_migration or a.test:
            p.error("Use the targeted T122 checks")
        from app.services.course_trial_publication import BINARY_SEARCH

        WORK = Path("/tmp/edumind-t122")
        database_name, api_port, web_port = BINARY_SEARCH.database, 8196, 5216
    elif a.profile == "live-reuse":
        if a.check_migration or a.test:
            p.error("Use the targeted T127 checks")
        from app.services.course_trial_publication import LIVE_REUSE

        WORK = Path("/tmp/edumind-t127")
        database_name, api_port, web_port = LIVE_REUSE["head"].database, 8197, 5217
    elif a.profile == "trial-replay":
        if a.check_migration or a.test:
            p.error("Use the targeted T120 checks")
        from app.services.course_trial_replay import DATABASE

        WORK = Path("/tmp/edumind-t120")
        database_name, api_port, web_port = DATABASE, 8193, 5213
    elif a.profile == "aiapi":
        if a.check_migration or a.test:
            p.error("Use the targeted AIAPI batch checks")
        WORK = Path("/tmp/edumind-head-aiapi-content-r01")
        database_name, api_port, web_port = (
            "edumind_catalog_p15_t108_aiapi_content",
            8186,
            5206,
        )
    env = environment(database_name, api_port)
    if a.verify_classroom:
        if a.verify_classroom == "catalog-only":
            from web.tests.e2e.t131_classroom import catalog_servers
            with catalog_servers(ROOT, env):
                open_saved_courses(env, headless=True, verify_classroom=True, catalog_only=True)
        else:
            open_saved_courses(env, headless=True, verify_classroom=True)
        return
    if a.profile in ("direct", "empty", "empty-r02"):
        env["EDUMIND_HEAD_DEEPSEEK_DEVELOPMENT"] = "1"
        (WORK / "env.json").write_text(json.dumps(env))
    python = str(ROOT / "backend/.venv/bin/python")
    if a.prepare:
        subprocess.run(
            [python, "-m", "alembic", "upgrade", "head"],
            cwd=ROOT / "backend",
            env=env,
            check=True,
        )
    if a.start:
        for port in (api_port, web_port):
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", port)) == 0:
                    p.error(f"Port {port} already in use")
        for name, cmd, cwd in [
            (
                "api",
                [
                    python,
                    "-c",
                    (
                        "from scripts.head_course_goal import serve; "
                        f"serve({api_port}, stack_only={a.profile == 'stack'}, "
                        f"replay_only={a.profile == 'trial-replay'}, queue_only={a.profile == 'queue'}, "
                        f"binary_search_only={a.profile == 'binary-search'}, "
                        f"live_reuse={a.profile == 'live-reuse'})"
                    ),
                ],
                ROOT,
            ),
            (
                "web",
                [
                    shutil.which("pnpm"),
                    "dev",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(web_port),
                    "--strictPort",
                ],
                ROOT / "web",
            ),
        ]:
            with (WORK / f"{name}.log").open("a") as log:
                proc = subprocess.Popen(
                    cmd,
                    cwd=cwd,
                    env=env,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            (WORK / f"{name}.pid").write_text(str(proc.pid))
        print(
            f"{a.profile} development entry http://127.0.0.1:{web_port}; API{api_port}; zero Provider/worker"
        )
    if a.open_courses:
        for port in (api_port, web_port):
            for _ in range(50):
                with socket.socket() as probe:
                    if probe.connect_ex(("127.0.0.1", port)) == 0:
                        break
                time.sleep(0.2)
            else:
                p.error("Start the live-reuse environment with --start first")
        with (WORK / "browser.log").open("a") as log:
            proc = subprocess.Popen(
                [python, "-c",
                 "import json; from pathlib import Path; "
                 "from scripts.run_head_course_goal_dev import open_saved_courses; "
                 f"open_saved_courses(json.loads(Path({str(WORK / 'env.json')!r}).read_text()))"],
                cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
            )
        (WORK / "browser.pid").write_text(str(proc.pid))
        print("Opening head insertion, stack, queue and binary search in one private browser.")
    if a.check_migration:
        import run_catalog_db_tests as database

        database.CONTAINER = "edumind-phase1-t037-pg"
        raw = database.test_environment("edumind_catalog_p15_t108_migration")
        migration_env = dict(
            env,
            EDUMIND_DATABASE_URL=raw["EDUMIND_DATABASE_URL"],
            EDUMIND_TEST_DATABASE_URL=raw["EDUMIND_TEST_DATABASE_URL"],
        )
        for revision in ("head", "0049_head_course_replay", "head"):
            command = (
                "downgrade" if revision == "0049_head_course_replay" else "upgrade"
            )
            subprocess.run(
                [python, "-m", "alembic", command, revision],
                cwd=ROOT / "backend",
                env=migration_env,
                check=True,
                capture_output=True,
            )
        refusal = subprocess.run(
            [python, "-m", "alembic", "downgrade", "0049_head_course_replay"],
            cwd=ROOT / "backend",
            env=env,
            text=True,
            capture_output=True,
        )
        if (
            refusal.returncode == 0
            or "New generation audit exists" not in refusal.stderr
        ):
            raise RuntimeError("Audit downgrade was not refused")
        (WORK / "migration-refusal.txt").write_text(refusal.stdout + refusal.stderr)
        (WORK / "migration-result.json").write_text(
            json.dumps(
                dict(
                    empty_upgrade_down_upgrade=True,
                    audit_downgrade_refused=True,
                    provider_calls=0,
                )
            )
            + "\n"
        )
        print("Migration empty roundtrip and existing new audit refusal passed.")
    if a.test:
        subprocess.run(
            [python, "-m", "pytest", "-q", "tests/test_head_course_goal.py"],
            cwd=ROOT / "backend",
            env=env,
            check=True,
        )


if __name__ == "__main__":
    main()
