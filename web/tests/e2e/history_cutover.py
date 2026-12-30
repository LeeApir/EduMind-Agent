"""Rehearse a 0058 copy, account binding, and browser position recovery on loopback."""

import asyncio
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from uuid import UUID, uuid4

import asyncpg
from account_workspace import ROOT, open_account, server
from playwright.sync_api import expect, sync_playwright
from sqlalchemy.engine import make_url

BASE = "http://127.0.0.1:5289"
API = "http://127.0.0.1:8201"
PREVIOUS = "0058_om_failure_events"
PASSWORD = "synthetic rehearsal password 43"


def migrate(env, revision):
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", revision],
        cwd=ROOT / "backend",
        env=env,
        check=True,
    )


def in_thread(action, *args):
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(action, *args).result()


async def connect(env):
    return await asyncpg.connect(env["EDUMIND_DATABASE_URL"].replace("+asyncpg", ""))


async def seed_jobs(env, source, course, job):
    db = await connect(env)
    try:
        draft = {
            "version": "edumind.course-handout.v1",
            "core": [
                {
                    "title": "安全序列",
                    "paragraphs": ["课件说明"],
                    "outlineIds": ["slide-a"],
                }
            ],
            "cases": [],
            "summary": "检查剩余需求",
            "reflection": {
                "question": "还能安全吗",
                "hint": "试探分配",
                "analysis": "按顺序检查",
            },
            "reading": [],
        }
        await db.execute(
            """
            INSERT INTO om_course_jobs
            (id,user_id,course_id,idempotency_key,goal,state,published_course_id,progress)
            VALUES($1,$2,$3,'old-key','历史课堂','succeeded',$3,$4::jsonb)
        """,
            job,
            source,
            course,
            json.dumps(
                {"handout": {"status": "ready", "draft": draft}, "calls_used": 3}
            ),
        )
    finally:
        await db.close()


async def transfer(env, request, operation):
    from scripts.bind_course_history import ROLE, execute

    db = await connect(env)
    try:
        await db.execute(f"""DO $$ BEGIN
          IF NOT EXISTS(SELECT FROM pg_roles WHERE rolname='{ROLE}') THEN
            CREATE ROLE {ROLE} NOLOGIN;
          END IF;
        END $$""")
        await db.execute(
            f"GRANT SELECT,UPDATE ON ALL TABLES IN SCHEMA public TO {ROLE}"
        )
        await db.execute(
            f"GRANT INSERT ON history_bindings,history_binding_rows TO {ROLE}"
        )
        preview = await execute(db, request)
        assert not preview["manifest"]["conflicts"], preview["manifest"]["conflicts"]
        await db.execute(f"SET ROLE {ROLE}")
        await execute(db, request, operation=operation, confirmed=preview["digest"])
    finally:
        await db.close()


def capture_file(page, course, source, job="", *, invalid=False):
    if invalid:
        page.evaluate(
            "key => { const v = JSON.parse(sessionStorage[key]); v.version += 1;"
            " sessionStorage[key] = JSON.stringify(v); }",
            f"edumind:free:reading:{source}:{course}",
        )
    page.goto(BASE + "/resume-positions.html")
    page.get_by_label("旧身份 UUID").fill(str(source))
    page.get_by_label("课程 UUID").fill(str(course))
    page.get_by_label("生成任务 UUID（如有）").fill(str(job))
    page.get_by_label("快照密码", exact=True).fill(PASSWORD)
    with page.expect_download() as event:
        page.get_by_role("button", name="加密并下载").click()
    payload = event.value.path().read_bytes()
    assert b"narration" not in payload and b"tutorQuestion" not in payload
    index = json.loads(page.get_by_label("清单条目").input_value())
    return (payload, index)


def select_file(page, data, operation):
    page.goto(BASE + "/resume-positions.html")
    page.get_by_label("加密快照").set_input_files(
        {
            "name": "snapshot.json",
            "mimeType": "application/json",
            "buffer": data,
        }
    )
    page.get_by_label("解密密码").fill(PASSWORD)
    page.get_by_role("button", name="预览位置").click()
    labels = page.locator("fieldset input")
    expect(labels.first).to_be_visible()
    for box in labels.all():
        box.check()
    page.get_by_label("已确认的绑定操作 UUID").fill(str(operation))


def apply(page):
    page.get_by_role("button", name="恢复所选位置").click()


def run():
    sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "backend/tests")]
    from scripts.bind_course_history import execute
    from scripts.run_catalog_db_tests import CONTAINER, test_environment
    from test_free_course_api import ready
    from test_generated_classrooms import artifact, save

    suffix = uuid4().hex[:8]
    source_name = "edumind_catalog_p15_t020_origin_" + suffix
    candidate_name = "edumind_catalog_p15_t020_copy_" + suffix
    original = test_environment(source_name)
    candidate = test_environment(candidate_name)
    database_user = make_url(original["EDUMIND_DATABASE_URL"]).username
    migrate(original, PREVIOUS)
    os.environ["EDUMIND_TEST_DATABASE_URL"] = original["EDUMIND_TEST_DATABASE_URL"]
    source, course, job, operation = (uuid4() for _ in range(4))
    username = "Learner" + suffix

    async def seed_user():
        db = await connect(original)
        try:
            await db.execute("INSERT INTO users(id,is_guest) VALUES($1,true)", source)
        finally:
            await db.close()

    asyncio.run(seed_user())
    save(source, course, "历史课堂", artifact(course, "历史课堂"))
    versioned, manifest, _, _ = ready(source)
    scene = manifest["scenes"][0]["scene_id"]
    asyncio.run(seed_jobs(original, source, course, job))
    env = {**candidate, "EDUMIND_API_PROXY_TARGET": API}
    web = ["pnpm", "dev", "--host", "127.0.0.1", "--port", "5289", "--strictPort"]
    api = [
        sys.executable,
        str(ROOT / "scripts/run_local_workspace.py"),
        "--rehearsal",
        candidate_name,
        "--api-port",
        "8201",
        "--web-port",
        "5289",
    ]
    with server(web, ROOT / "web", env, BASE), sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context()
        first = context.new_page()
        other = context.new_page()
        for page in (first, other):
            page.goto(BASE + "/resume-positions.html")
            page.evaluate(
                """([owner, course, job, versioned, version, scene]) => {
              localStorage['edumind:free:classroom-bookmark:' + owner] = JSON.stringify({course});
              const prefix = 'edumind:classroom:position:' + owner + ':' + course;
              localStorage[prefix] = JSON.stringify({job, scene:'scene-a'});
              localStorage[prefix + ':' + job + ':speech:scene-a'] =
                JSON.stringify({id:'narration',elapsed:93});
              localStorage[prefix + ':' + job + ':reading'] =
                JSON.stringify({anchor:'topic-0',offset:-6});
              sessionStorage['edumind:free:reading:' + owner + ':' + versioned] =
                JSON.stringify({version,scene,following:false,scroll:121,visited:[scene],
                                tutorQuestion:'exclude this'});
              sessionStorage['edumind:classroom:resume:' + owner + ':' + job] = '"exclude"';
            }""",
                list(map(str, (source, course, job, versioned)))
                + [manifest["version"], scene],
            )
        om, om_index = capture_file(first, course, source, job)
        # A second tab shares the classroom positions, but its capture has no bookmark.
        other.evaluate(
            "owner => localStorage.removeItem('edumind:free:classroom-bookmark:' + owner)",
            str(source),
        )
        second_om, second_om_index = capture_file(other, course, source, job)
        assert len(second_om_index["available"]) == 3
        reading, reading_index = capture_file(first, versioned, source)
        bad, bad_index = capture_file(other, versioned, source, invalid=True)
        assert len(om_index["available"]) == 4 and len(reading_index["available"]) == 1
        dump = subprocess.check_output(
            [
                "docker",
                "exec",
                CONTAINER,
                "pg_dump",
                "-Fc",
                "-U",
                database_user,
                source_name,
            ]
        )
        request = {
            "identifier": username,
            "target": None,
            "sources": {str(source): [str(course), str(versioned)]},
            "backup": sha256(dump).hexdigest(),
            "confirmed_missing": True,
            "snapshots": [om_index, second_om_index, reading_index, bad_index],
        }

        async def initial():
            db = await connect(original)
            try:
                return await execute(db, {**request, "target": None})
            finally:
                await db.close()

        preview = in_thread(asyncio.run, initial())
        assert preview["manifest"]["stage"] == "preliminary"
        subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                CONTAINER,
                "pg_restore",
                "--exit-on-error",
                "-U",
                database_user,
                "-d",
                candidate_name,
            ],
            input=dump,
            check=True,
        )
        migrate(candidate, "head")
        with server(api, ROOT, env, API + "/health"):
            context.add_cookies(
                [
                    {"name": name, "value": "a" * 43, "url": BASE}
                    for name in ("edumind_session", "edumind_local_session")
                ]
            )
            assert first.request.get(BASE + "/api/auth/session").status == 401
            assert (
                first.request.get(
                    API + "/health", headers={"X-Forwarded-For": "127.0.0.1"}
                ).status
                == 403
            )
            first.goto(BASE)
            open_account(first, "注册", username, PASSWORD, remember=True)
            target = first.request.get(BASE + "/api/auth/me").json()["id"]
            assert target != str(source)
            select_file(first, om, operation)
            apply(first)
            expect(first.get_by_role("alert")).to_contain_text("未获")
        request["target"] = target
        in_thread(asyncio.run, transfer(candidate, request, operation))
        with server(api, ROOT, env, API + "/health"):
            assert first.request.get(BASE + "/api/auth/session").status == 401
            first.goto(BASE)
            expect(first.get_by_role("dialog")).to_contain_text("会话已结束")
            first.keyboard.press("Escape")
            open_account(first, "登录", username, PASSWORD, remember=True)
            for page in (first, other):
                assert (
                    page.request.get(f"{BASE}/api/free-courses/{course}").status == 200
                )
            select_file(first, om, operation)
            first.evaluate("""() => {
              const set = Storage.prototype.setItem;
              Storage.prototype.setItem = function(key, value) {
                if (key.includes(':speech:')) throw new DOMException('Full','QuotaExceededError');
                return set.call(this,key,value);
              };
            }""")
            apply(first)
            expect(first.get_by_role("alert")).to_be_visible()
            bookmark = f"edumind:free:classroom-bookmark:{target}"
            position = f"edumind:classroom:position:{target}:{course}"
            assert first.evaluate(
                "keys => keys.every(key => localStorage.getItem(key) === null)",
                [bookmark, position],
            )
            select_file(first, om, operation)
            apply(first)
            expect(first.get_by_text("已恢复 4 处位置。")).to_be_visible()
            apply(first)
            expect(first.get_by_text("所选位置已存在。")).to_be_visible()
            first.get_by_role("button", name="撤回本次恢复").click()
            expect(first.get_by_text("已撤回本次写入。")).to_be_visible()
            assert first.evaluate("key => !localStorage.getItem(key)", bookmark)
            apply(first)
            expect(first.get_by_text("已恢复 4 处位置。")).to_be_visible()
            first.get_by_role("button", name="撤回本次恢复").click()
            expect(first.get_by_text("已撤回本次写入。")).to_be_visible()
            select_file(first, om, operation)
            first.get_by_label("讲稿位置 scene-a").uncheck()
            first.get_by_label("生成讲义锚点").uncheck()
            apply(first)
            expect(first.get_by_text("已恢复 2 处位置。")).to_be_visible()
            select_file(first, second_om, operation)
            apply(first)
            expect(first.get_by_text("已恢复 2 处位置。")).to_be_visible()
            first.get_by_role("button", name="撤回本次恢复").click()
            expect(first.get_by_text("已撤回本次写入。")).to_be_visible()
            assert first.evaluate(
                "keys => keys.every(key => localStorage.getItem(key) !== null)",
                [bookmark, position],
            )
            assert first.evaluate(
                "keys => keys.every(key => localStorage.getItem(key) === null)",
                [f"{position}:{job}:speech:scene-a", f"{position}:{job}:reading"],
            )
            select_file(first, om, operation)
            first.get_by_role("button", name="撤回本次恢复").click()
            expect(first.get_by_text("已撤回本次写入。")).to_be_visible()
            assert first.evaluate(
                "keys => keys.every(key => localStorage.getItem(key) === null)",
                [bookmark, position],
            )
            apply(first)
            expect(first.get_by_text("已恢复 4 处位置。")).to_be_visible()
            first.get_by_role("link", name="打开课堂").click()
            expect(first.get_by_role("heading", name="历史课堂")).to_be_visible()
            select_file(other, bad, operation)
            apply(other)
            expect(other.get_by_role("alert")).to_contain_text("当前版本不符")
            select_file(first, reading, operation)
            record = f"edumind:free:reading:{target}:{versioned}"
            other.evaluate("key => { sessionStorage[key] = 'existing'; }", record)
            first.evaluate("key => { sessionStorage[key] = 'existing'; }", record)
            apply(first)
            expect(first.get_by_role("alert")).to_contain_text("已有不同位置")
            first.evaluate("key => sessionStorage.removeItem(key)", record)
            apply(first)
            expect(first.get_by_text("已恢复 1 处位置。")).to_be_visible()
            value = first.evaluate("key => JSON.parse(sessionStorage[key])", record)
            assert value["scroll"] == 121 and "tutorQuestion" not in value
            assert other.evaluate("key => sessionStorage[key]", record) == "existing"
            first.get_by_role("link", name="打开课程讲义").click()
            expect(first.locator(".course-workspace")).to_be_visible()
            position = first.evaluate("key => JSON.parse(sessionStorage[key])", record)
            assert position["scene"] == scene and position["following"] is False

            other = browser.new_page()
            select_file(other, om, operation)
            apply(other)
            expect(other.get_by_role("alert")).to_be_visible()
            other.goto(BASE)
            open_account(other, "注册", "Other" + suffix, PASSWORD)
            select_file(other, om, operation)
            apply(other)
            expect(other.get_by_role("alert")).to_contain_text("未获")
            assert other.request.get(f"{BASE}/api/free-courses/{course}").status == 404
        with server(api, ROOT, env, API + "/health"):
            first.goto(BASE)
            expect(first.get_by_label(f"账号菜单：{username}")).to_be_visible()
            assert first.evaluate("key => !!localStorage.getItem(key)", bookmark)

            async def expire():
                db = await connect(candidate)
                try:
                    await db.execute(
                        "UPDATE auth_sessions SET expires_at=now() WHERE user_id=$1",
                        UUID(target),
                    )
                finally:
                    await db.close()

            in_thread(asyncio.run, expire())
            first.reload()
            expect(first.get_by_role("dialog")).to_contain_text("会话已结束")
            assert first.request.get(BASE + "/api/auth/session").status == 401

        browser.close()
        assert in_thread(asyncio.run, initial()) == preview
    print(
        "History cutover rehearsal passed: source unchanged, candidate binding, rollback and recovery"
    )


if __name__ == "__main__":
    run()
