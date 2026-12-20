"""Open and verify stored course versions on the local test catalog."""

import argparse
import json
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))
WORK = Path("/tmp/edumind-t127")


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
    from scripts.live_demo_courses import loopback_audit, saved_course_bindings

    sys.addaudithook(loopback_audit)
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
                        db,
                        owner,
                        course.id,
                        version=binding["version"],
                        scene_id=UUID(binding["scene_id"]),
                    )
                    if (
                        scene["scene_version_id"] != binding["scene_version_id"]
                        or scene["generation_source"]["candidate_digest"]
                        != binding["candidate_digest"]
                    ):
                        raise RuntimeError("Saved course version changed")
                user = await db.get(User, owner)
                if user is None or not user.is_guest:
                    raise RuntimeError("Original development guest required")
                now = datetime.now(timezone.utc)
                token = token_urlsafe(32)
                db.add(
                    GuestSessionRecord(
                        token_hash=token_hash(token),
                        user_id=owner,
                        created_at=now,
                        expires_at=now + timedelta(seconds=SESSION_LIFETIME_SECONDS),
                    )
                )
            return str(owner), token, titles
        finally:
            await engine.dispose()

    owner, token, titles = asyncio.run(restore())
    entry = "http://127.0.0.1:5217/"
    with sync_playwright() as p:
        if verify_classroom:
            from web.tests.e2e.t131_classroom import verify

            verify(
                p,
                dict(
                    name=COOKIE_NAME,
                    value=token,
                    httpOnly=True,
                    sameSite="Lax",
                    expires=int(time.time()) + SESSION_LIFETIME_SECONDS,
                ),
                catalog_only=catalog_only,
            )
            return
        browser = p.chromium.launch(headless=headless)
        context = browser.new_context()
        context.add_cookies(
            [
                dict(
                    name=COOKIE_NAME,
                    value=token,
                    url=entry,
                    httpOnly=True,
                    sameSite="Lax",
                )
            ]
        )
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
                    expect(page.locator(".bs-panel [data-plates]")).to_have_attribute(
                        "data-plates", "1"
                    )
                else:
                    expect(page.locator(".bs-panel [data-frame]")).to_have_attribute(
                        "data-frame", "f0"
                    )
                page.get_by_role("button", name="随堂练习", exact=True).click()
                expect(
                    page.get_by_role("region", name="随堂练习").get_by_role("textbox")
                ).to_have_count(4)
                page.get_by_role("button", name="课堂", exact=True).click()
                pages.append(page)
                continue
            expect(page.locator(".course-workspace .scene-content")).to_be_visible()
            first_frame = "f00" if binding.get("topic") == "head" else "f0"
            expect(page.locator(".head-replay-frame")).to_have_attribute("data-frame", first_frame)
            expect(
                page.get_by_role("region", name="随堂练习").get_by_role("textbox")
            ).to_have_count(4)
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
            print(
                "Four courses are open. Use 学习记录 to switch. Close this browser to end.",
                flush=True,
            )
            while browser.is_connected() and context.pages:
                try:
                    context.pages[0].wait_for_timeout(1000)
                except Exception:
                    if not browser.is_connected() or not context.pages:
                        break
                    raise
            browser.close()


def environment(database_name="edumind_catalog_p15_t127_reuse", api_port=8197):
    from scripts import run_catalog_db_tests as database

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
        EDUMIND_API_PROXY_TARGET=f"http://127.0.0.1:{api_port}",
    )
    WORK.mkdir(exist_ok=True)
    WORK.chmod(0o700)
    path = WORK / "env.json"
    path.write_text(json.dumps(env))
    path.chmod(0o600)
    return env


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--profile", choices=["live-reuse"], default="live-reuse")
    p.add_argument(
        "--prepare", action="store_true", help="Apply migrations to the local test catalog"
    )
    p.add_argument("--start", action="store_true", help="Start the saved-course reader and Vue")
    p.add_argument(
        "--open-courses", action="store_true", help="Open the four original saved courses"
    )
    p.add_argument(
        "--verify-classroom",
        choices=["existing", "catalog-only"],
        help="Verify the saved-course journey in a browser",
    )
    a = p.parse_args()
    if a.verify_classroom and any((a.start, a.prepare, a.open_courses)):
        p.error("--verify-classroom is standalone")
    if a.open_courses and a.prepare:
        p.error("--open-courses cannot be combined with --prepare")
    if not any((a.prepare, a.start, a.open_courses, a.verify_classroom)):
        p.error("Choose action")
    api_port, web_port = 8197, 5217
    env = environment()
    if a.verify_classroom:
        if a.verify_classroom == "catalog-only":
            from web.tests.e2e.t131_classroom import catalog_servers

            with catalog_servers(ROOT, env):
                open_saved_courses(env, headless=True, verify_classroom=True, catalog_only=True)
        else:
            open_saved_courses(env, headless=True, verify_classroom=True)
        return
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
                        "from scripts.live_demo_courses import serve_saved_courses; "
                        f"serve_saved_courses({api_port})"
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
            f"{a.profile} saved-course entry http://127.0.0.1:{web_port}; "
            f"API{api_port}; zero Provider/worker"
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
                [
                    python,
                    "-c",
                    "import json; from pathlib import Path; "
                    "from scripts.run_head_course_goal_dev import open_saved_courses; "
                    f"open_saved_courses(json.loads(Path({str(WORK / 'env.json')!r}).read_text()))",
                ],
                cwd=ROOT,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        (WORK / "browser.pid").write_text(str(proc.pid))
        print("Opening head insertion, stack, queue and binary search in one private browser.")


if __name__ == "__main__":
    main()
