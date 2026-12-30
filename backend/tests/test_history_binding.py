"""Verify candidate-only course binding and the guarded owner changes."""

import asyncio
from uuid import UUID, uuid4

import asyncpg
import pytest
from sqlalchemy.engine import make_url
from test_account_isolation import register
from test_accounts import client, credentials, guest
from test_free_course_api import database_url, dbwork, ready
from test_generated_classrooms import artifact, save

from app.services.course_runtime import read_dispatch_scope
from app.services.course_step_store import JobScope
from scripts.bind_course_history import ROLE, execute, inventory


@pytest.mark.parametrize("existing", [False, True])
def test_history_binding(monkeypatch, existing):
    url = database_url()
    monkeypatch.setenv("EDUMIND_DATABASE_URL", url)
    name = uuid4().hex
    first, second, unrelated = uuid4(), uuid4(), uuid4()
    a, b, c, other = (uuid4() for _ in range(4))
    source_pools = {first: uuid4(), second: uuid4(), unrelated: uuid4()}
    existing_pool = uuid4()
    grants = {cid: uuid4() for cid in (a, b, other)}
    course_pools = {cid: uuid4() for cid in grants}
    attempt = uuid4()
    runtime_jobs = {cid: uuid4() for cid in (*grants, c)}

    async def seed_runtime(db):
        control_pools = [(uuid4(), "deployment"), (uuid4(), "provider")]
        await db.executemany(
            "INSERT INTO om_run_pools(id,scope,capacity) VALUES($1,$2,2)", control_pools
        )
        await db.execute(
            """
            INSERT INTO om_runtime_control(deployment_pool,provider_pool) VALUES($1,$2)
            ON CONFLICT DO NOTHING
        """,
            *(pool for pool, _ in control_pools),
        )
        bindings = dict(source_pools)
        if existing:
            bindings[target] = existing_pool
        await db.executemany(
            "INSERT INTO om_run_pools(id,scope,capacity) VALUES($1,'owner',2)",
            [(pool,) for pool in bindings.values()],
        )
        await db.executemany(
            "INSERT INTO om_runtime_owners(owner_id,pool_id) VALUES($1,$2)", list(bindings.items())
        )
        for cid in grants:
            await db.execute(
                "INSERT INTO om_run_pools(id,scope,capacity) VALUES($1,'course',2)",
                course_pools[cid],
            )
            await db.execute(
                """
                INSERT INTO om_run_grants
                (id,expires_at,authorization_kind,used_calls,used_bytes,used_tokens)
                VALUES($1,'infinity','product',$2,$3,$4)
            """,
                grants[cid],
                *([1, 20, 5] if cid == a else [0, 0, 0]),
            )
            await db.execute(
                """
                INSERT INTO om_runtime_jobs
                SELECT user_id,id,$1,$2 FROM om_course_jobs WHERE course_id=$3
            """,
                grants[cid],
                course_pools[cid],
                cid,
            )
        await db.execute(
            """
            INSERT INTO om_run_settlements
                (attempt_id,grant_id,reserved_bytes,reserved_tokens,dispatch_state,dispatched_at,
                 released_at,settled_at,end_evidence,receipt_digest,calls,input_bytes,tokens)
            VALUES($1,$2,20,100,'returned',now(),now(),now(),'provider_terminal',
                   repeat('a',64),1,20,5)
        """,
            attempt,
            grants[a],
        )
        await db.execute(
            """
            INSERT INTO om_legacy_dispatches
            (attempt_id,owner_id,job_id,branch,stage,deadline_at)
            VALUES($1,$2,$3,'classroom','outline',now())
        """,
            attempt,
            first,
            runtime_jobs[a],
        )

    async def setup():
        parsed = make_url(url)
        db = await asyncpg.connect(
            host=parsed.host,
            port=parsed.port,
            user=parsed.username,
            password=parsed.password,
            database=parsed.database,
        )
        try:
            await db.execute(f"""DO $$ BEGIN
              IF NOT EXISTS(SELECT FROM pg_roles WHERE rolname='{ROLE}') THEN
                CREATE ROLE {ROLE} NOLOGIN;
              END IF;
            END $$""")
            await db.execute(f"GRANT SELECT,UPDATE ON ALL TABLES IN SCHEMA public TO {ROLE}")
            await db.execute(f"GRANT INSERT ON history_bindings,history_binding_rows TO {ROLE}")
            await db.executemany(
                "INSERT INTO users(id,kind,is_guest) VALUES($1,'legacy',true)",
                [(first,), (second,), (unrelated,)],
            )
        finally:
            await db.close()

    asyncio.run(setup())
    for owner, cid in ((first, a), (unrelated, other)):
        save(owner, cid, "课堂", artifact(cid, "课堂"))
    versioned, *_ = ready(first)
    with client() as person, client() as stranger:
        outsider = register(stranger)
        guest(person)
        target = None
        if existing:
            response = person.post("/api/auth/register", json=credentials(name))
            target = UUID(response.json()["user"]["id"])
            person.headers["X-CSRF-Token"] = response.json()["csrf_token"]
            assert person.post("/api/auth/logout").status_code == 204
            guest(person)
            assert person.post("/api/auth/login", json=credentials(name)).status_code == 200
        request = {
            "identifier": name,
            "sources": {
                str(first): list(map(str, (a, versioned))),
                str(second): list(map(str, (b, c))),
            },
            "target": str(target) if target else None,
            "backup": "a" * 64,
            "snapshots": [],
            "confirmed_missing": True,
        }

        async def connect():
            parsed = make_url(url)
            return await asyncpg.connect(
                host=parsed.host,
                port=parsed.port,
                user=parsed.username,
                password=parsed.password,
                database=parsed.database,
            )

        async def preview():
            db = await connect()
            try:
                for owner, cid, state, published, reason in (
                    (first, a, "succeeded", a, None),
                    (second, b, "failed", None, "REJECTED"),
                    (second, c, "queued", None, None),
                    (unrelated, other, "succeeded", other, None),
                ):
                    await db.execute(
                        """INSERT INTO om_course_jobs
                        (id,user_id,course_id,idempotency_key,goal,state,published_course_id,
                         failure_code,progress)
                        VALUES($1,$2,$3,$4,'课程',$5,$6,$7,
                          '{"calls_used":3,"handout":{"status":"ready","calls":1}}')""",
                        runtime_jobs[cid],
                        owner,
                        cid,
                        str(cid),
                        state,
                        published,
                        reason,
                    )
                await seed_runtime(db)
                result = await execute(db, request)
                assert len(result["manifest"]["browser_missing"]) == 4
                assert not result["manifest"]["conflicts"]
                assert await db.fetchval("SELECT user_id FROM free_courses WHERE id=$1", a) == first
                return result
            finally:
                await db.close()

        initial = asyncio.run(preview())
        if not existing:
            assert initial["manifest"]["stage"] == "preliminary"
            response = person.post("/api/auth/register", json=credentials(name))
            assert response.status_code == 201, response.text
            target = UUID(response.json()["user"]["id"])
            request["target"] = str(target)
        assert person.get(f"/api/free-courses/{a}").status_code == 404

        async def bind():
            db = await connect()
            try:
                operation = uuid4()
                incomplete = {
                    **request,
                    "sources": {str(first): [str(a)], str(second): [str(b), str(c)]},
                }
                assert (await execute(db, incomplete))["manifest"]["conflicts"]
                for state in ("reserved", "dispatching", "unknown", "returned"):
                    tx = db.transaction()
                    await tx.start()
                    try:
                        # Even a released return with partial usage is still unresolved.
                        await db.execute(
                            """
                            UPDATE om_run_settlements SET dispatch_state=$1,settled_at=NULL,
                            receipt_digest=NULL,calls=NULL WHERE attempt_id=$2
                        """,
                            state,
                            attempt,
                        )
                        assert (
                            "Unsettled provider request"
                            in (await inventory(db, request))["conflicts"]
                        )
                    finally:
                        await tx.rollback()
                await db.execute(
                    "UPDATE om_run_grants SET reserved_tokens=1 WHERE id=$1", grants[a]
                )
                assert (
                    "Outstanding reservation"
                    in (await execute(db, request))["manifest"]["conflicts"]
                )
                await db.execute(
                    "UPDATE om_run_grants SET reserved_tokens=0 WHERE id=$1", grants[a]
                )

                latest = await execute(db, request)
                assert not latest["manifest"]["conflicts"]
                assert latest["manifest"]["stage"] == "final"
                with pytest.raises(ValueError, match="Maintenance role"):
                    await execute(db, request, operation=operation, confirmed=latest["digest"])
                await db.execute(f"SET ROLE {ROLE}")
                for rejected in (None, "0" * 64):
                    with pytest.raises(ValueError, match="confirmation|mismatch"):
                        await execute(db, request, operation=operation, confirmed=rejected)
                with pytest.raises(ValueError, match="Target identity"):
                    await execute(
                        db,
                        {**request, "target": str(outsider)},
                        operation=operation,
                        confirmed=latest["digest"],
                    )
                if not existing:
                    with pytest.raises(ValueError, match="mismatch"):
                        await execute(db, request, operation=operation, confirmed=initial["digest"])
                await db.execute("UPDATE om_course_jobs SET stage='outline' WHERE course_id=$1", b)
                with pytest.raises(ValueError, match="mismatch"):
                    await execute(db, request, operation=operation, confirmed=latest["digest"])
                latest = await execute(db, request)
                await db.execute("RESET ROLE")
                await db.execute(f"REVOKE UPDATE ON om_course_jobs FROM {ROLE}")
                await db.execute(f"SET ROLE {ROLE}")
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    await execute(db, request, operation=operation, confirmed=latest["digest"])
                assert await db.fetchval("SELECT user_id FROM free_courses WHERE id=$1", a) == first
                assert not await db.fetchval(
                    "SELECT 1 FROM history_bindings WHERE operation_id=$1", operation
                )
                await db.execute("RESET ROLE")
                await db.execute(f"GRANT UPDATE ON om_course_jobs TO {ROLE}")
                await db.execute(f"REVOKE INSERT ON history_binding_rows FROM {ROLE}")
                await db.execute(f"SET ROLE {ROLE}")
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    await execute(db, request, operation=operation, confirmed=latest["digest"])
                assert (
                    await db.fetchval(
                        "SELECT pool_id FROM om_runtime_owners WHERE owner_id=$1", first
                    )
                    == source_pools[first]
                )
                assert (
                    await db.fetchval(
                        "SELECT pool_id FROM om_runtime_owners WHERE owner_id=$1", second
                    )
                    == source_pools[second]
                )
                assert await db.fetchval(
                    "SELECT pool_id FROM om_runtime_owners WHERE owner_id=$1", target
                ) == (existing_pool if existing else None)
                assert not await db.fetchval(
                    "SELECT 1 FROM history_bindings WHERE operation_id=$1", operation
                )
                await db.execute("RESET ROLE")
                await db.execute(f"GRANT INSERT ON history_binding_rows TO {ROLE}")
                await db.execute(f"SET ROLE {ROLE}")
                assert not (
                    await execute(db, request, operation=operation, confirmed=latest["digest"])
                )["replayed"]
                assert (
                    await execute(db, request, operation=operation, confirmed=latest["digest"])
                )["replayed"]
                assert (
                    await db.fetchval("SELECT user_id FROM free_courses WHERE id=$1", a) == target
                )
                assert (
                    await db.fetchval("SELECT user_id FROM free_courses WHERE id=$1", other)
                    == unrelated
                )
                assert (
                    await db.fetchval("SELECT state FROM om_course_jobs WHERE course_id=$1", c)
                    == "queued"
                )
            finally:
                await db.close()

        asyncio.run(bind())

        async def verify_dispatch(sessions):
            destination = existing_pool if existing else source_pools[min(first, second)]
            async with sessions() as db:
                for cid, owner, pool in (
                    (a, target, destination),
                    (b, target, destination),
                    (other, unrelated, source_pools[unrelated]),
                ):
                    dispatch = await read_dispatch_scope(db, JobScope(owner, runtime_jobs[cid]))
                    assert dispatch is not None and dispatch.grant == grants[cid]
                    assert dispatch.pools[2:] == (pool, course_pools[cid])
                for cid, owner in ((a, first), (b, second)):
                    assert await read_dispatch_scope(db, JobScope(owner, runtime_jobs[cid])) is None

        dbwork(verify_dispatch)

        assert person.get("/api/auth/session").status_code == 401
        guest(person)
        assert person.post("/api/auth/login", json=credentials(name)).status_code == 200
        assert person.get(f"/api/free-courses/{a}").status_code == 200
        assert person.get(f"/api/free-courses/{versioned}").status_code == 200
        assert person.get(f"/api/free-courses/{other}").status_code == 404
        assert stranger.get(f"/api/free-courses/{a}").status_code == 404
