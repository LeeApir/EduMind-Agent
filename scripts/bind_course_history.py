"""Offline history inventory and confirmed binding. Read the request from stdin."""

import argparse
import asyncio
import json
import os
import re
import sys
from hashlib import sha256
from uuid import UUID

import asyncpg
from sqlalchemy.engine import make_url

from app.core.accounts import normalize

ROLE = "edumind_history_maintenance"
SOURCE_TABLES = ("free_courses", "om_course_jobs")
METADATA = (
    "id",
    "course_id",
    "job_id",
    "state",
    "version",
    "stage",
    "failure_code",
    "scheduler_version",
    "handout_scheduler_version",
    "head_version_id",
    "published_course_id",
    "scene_id",
    "scene_version_id",
    "operation_id",
    "branch",
    "kind",
    "attempt_id",
    "grant_id",
    "course_pool",
    "pool_id",
    "dispatch_state",
    "released_at",
    "settled_at",
    "step_id",
    "used_calls",
    "used_bytes",
    "used_tokens",
    "calls",
    "input_bytes",
    "tokens",
    "profile_id",
    "profile_version",
)


def digest(value):
    return sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def parse_request(request):
    sources = {
        UUID(key): {UUID(cid) for cid in values}
        for key, values in request["sources"].items()
    }
    courses = set().union(*sources.values())
    require(
        sources and courses and len(courses) == sum(map(len, sources.values())),
        "Missing or duplicate courses",
    )
    target = UUID(request["target"]) if request.get("target") else None
    require(all(sources.values()), "Empty source inventory")
    require(target not in sources, "Target cannot be a source")
    identifier = normalize(request["identifier"])[1]
    require(re.fullmatch("[a-f0-9]{64}", request["backup"]), "Missing backup digest")
    snapshots = request["snapshots"]
    require(isinstance(snapshots, list), "Missing browser inventory")
    for item in snapshots:
        require(
            all(
                isinstance(item[key], str) and len(item[key]) <= 160
                for key in ("origin", "tab")
            ),
            "Invalid browser origin or tab",
        )
        require(
            UUID(item["course"]) in sources[UUID(item["source"])],
            "Unknown browser course",
        )
        require(re.fullmatch("[a-f0-9]{64}", item["digest"]), "Invalid browser digest")
        require(
            set(item)
            == {"source", "course", "origin", "tab", "digest", "available", "missing"},
            "Unexpected browser data",
        )
        require(
            all(isinstance(x, str) for x in item["available"] + item["missing"]),
            "Invalid browser inventory",
        )
    return sources, courses, target, identifier


async def runtime_owner_plan(db, runtime_owners, target, moved_from, conflicts):
    if not runtime_owners:
        return None
    owners = sorted(runtime_owners)
    bindings = {
        row["owner_id"]: row["pool_id"]
        for row in await db.fetch(
            "SELECT owner_id,pool_id FROM om_runtime_owners WHERE owner_id=ANY($1::uuid[])",
            owners + ([target] if target else []),
        )
    }
    if moved_from is not None:
        prior_owner = UUID(moved_from)
        if prior_owner in bindings or target not in bindings:
            conflicts.append("Runtime owner pool transfer changed")
        else:
            bindings[prior_owner] = bindings.pop(target)

    if any(owner not in bindings for owner in owners):
        conflicts.append("Missing runtime owner pool")
        return None
    pools = {
        row["id"]: dict(row)
        for row in await db.fetch(
            "SELECT id,scope,capacity,paused FROM om_run_pools WHERE id=ANY($1::uuid[])",
            list(bindings.values()),
        )
    }
    if any(
        pool not in pools or pools[pool]["scope"] != "owner"
        for pool in bindings.values()
    ):
        conflicts.append("Invalid runtime owner pool")
        return None
    # Reuse the target's quota if it has one. Otherwise transfer one drained pool.
    # Other source pools can remain as dormant associations, with no jobs or slots.
    move_from = min(owners, key=lambda u: (pools[bindings[u]]["capacity"], u))
    destination = bindings.get(target, bindings[move_from])
    destination_policy = pools[destination]
    if any(
        destination_policy["capacity"] > pools[pool]["capacity"]
        or (pools[pool]["paused"] and not destination_policy["paused"])
        for pool in bindings.values()
    ):
        conflicts.append("Runtime owner quota would be relaxed")
    return {
        "bindings": {str(owner): str(pool) for owner, pool in bindings.items()},
        "pools": {
            str(pool): {key: row[key] for key in ("capacity", "paused")}
            for pool, row in pools.items()
        },
        "destination": str(destination),
        "move_from": str(move_from) if target and target not in bindings else None,
    }


async def inventory(db, request, *, moved=False, moved_owner_pool_from=None):
    sources, courses, target, identifier = parse_request(request)
    owners = list(sources)
    revision = await db.fetchval("SELECT version_num FROM alembic_version")
    require(
        revision in ("0058_om_failure_events", "0059_accounts", "0060_history_binding"),
        "Unsupported schema",
    )
    final = target is not None and revision == "0060_history_binding"
    if revision != "0058_om_failure_events":
        rows = await db.fetch(
            "SELECT id,kind FROM users WHERE id=ANY($1::uuid[])", owners
        )
        require(
            len(rows) == len(owners) and all(row["kind"] == "legacy" for row in rows),
            "Unverified source identity",
        )
        actual = await db.fetchval(
            "SELECT id FROM users WHERE identifier_key=$1 AND kind='account'",
            identifier,
        )
        require(actual == target, "Target identity mismatch")
    else:
        require(
            await db.fetchval(
                "SELECT count(*) FROM users WHERE id=ANY($1::uuid[]) AND is_guest",
                owners,
            )
            == len(owners),
            "Unverified source identity",
        )
    conflicts = []
    records = []
    observed = {owner: set() for owner in owners}
    course_owners = {cid: owner for owner, ids in sources.items() for cid in ids}
    jobs = {}
    runtime_owners = set()
    runtime_course_pools = []
    keys = set()
    receipt_keys = set()
    target_keys = set()
    if target:
        target_keys = set(
            await db.fetchval(
                "SELECT ARRAY(SELECT idempotency_key FROM om_course_jobs WHERE user_id=$1 "
                "AND NOT course_id=ANY($2::uuid[]))",
                target,
                list(courses),
            )
        )
    tables = await db.fetch("""
        SELECT c.relname AS name, array_agg(a.attname ORDER BY a.attnum) AS columns,
          (SELECT array_agg(attname ORDER BY attnum) FROM pg_attribute
           WHERE attrelid=c.oid AND attnum IN
             (SELECT unnest(conkey) FROM pg_constraint WHERE conrelid=c.oid AND contype='p')) AS pk
        FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
        WHERE c.relnamespace='public'::regnamespace AND c.relkind='r'
          AND c.relname ~ '^(free_course|om_course|om_run|om_runtime|om_legacy)'
          AND a.attnum>0 AND NOT a.attisdropped GROUP BY c.oid ORDER BY c.relname
    """)
    for table in tables:
        name, columns, pk = table
        owner_column = next(
            (key for key in ("user_id", "owner_id") if key in columns), None
        )
        if not owner_column:
            continue
        if name == "om_runtime_owners":
            continue
        require(
            pk
            and (
                "course_id" in columns or "job_id" in columns or name == "free_courses"
            ),
            "Unrecognized course relation",
        )
        require(re.fullmatch(r"[a-z][a-z0-9_]*", name), "Unexpected relation name")
        course_column = "id" if name == "free_courses" else "course_id"
        job_join = ""
        if course_column not in columns:
            job_join = "LEFT JOIN om_course_jobs j ON j.id=t.job_id"
            course_expr = "j.course_id"
        else:
            course_expr = "t." + course_column
        sql = f"""
            SELECT {course_expr} AS course, t.{owner_column} AS owner, to_jsonb(t)::text AS data,
              encode(sha256(convert_to((to_jsonb(t)-'{owner_column}')::text,'UTF8')), 'hex') AS hash
            FROM public.{name} t {job_join}
            WHERE t.{owner_column}=ANY($1::uuid[]) OR {course_expr}=ANY($2::uuid[])
            ORDER BY {course_expr}, to_jsonb(t)::text
        """
        for row in await db.fetch(sql, owners, list(courses)):
            cid, owner = row["course"], row["owner"]
            source = course_owners.get(cid)
            if source is None or owner != (target if moved else source):
                conflicts.append(f"Unexpected owner or course in {name}")
                continue
            data = json.loads(row["data"])
            if name == "om_runtime_jobs":
                runtime_owners.add(source)
                runtime_course_pools.append(UUID(data["course_pool"]))
            if name in SOURCE_TABLES:
                observed[source].add(cid)
            if name == "om_course_jobs":
                jobs[cid] = data["id"]
                key = data["idempotency_key"]
                if key in keys or key in target_keys:
                    conflicts.append("Duplicate job request key")
                keys.add(key)
                progress = data["progress"]
                handout = progress.get("handout", {})
                if handout.get("status") == "running" or progress.get(
                    "request_pending"
                ):
                    conflicts.append("Unresolved dispatch")
            if (
                data.get("state") == "running"
                or data.get("holder")
                or data.get("lease_token")
            ):
                conflicts.append("Active lease")
            if name == "free_course_requests" and data.get("profile_id"):
                conflicts.append("Profile dependency requires separate verification")
            if name.startswith("free_course_evidence_"):
                conflicts.append(
                    "External learning evidence requires separate verification"
                )
            key = {k: data[k] for k in pk if k != owner_column}
            require(key, "Missing stable row key")
            if name == "free_course_receipts":
                receipt = (data["route"], data["idempotency_key"])
                if receipt in receipt_keys or (
                    target
                    and await db.fetchval(
                        "SELECT 1 FROM free_course_receipts WHERE user_id=$1 AND route=$2 "
                        "AND idempotency_key=$3 AND NOT course_id=ANY($4::uuid[])",
                        target,
                        *receipt,
                        list(courses),
                    )
                ):
                    conflicts.append("Duplicate course receipt key")
                receipt_keys.add(receipt)
            details = {k: data[k] for k in METADATA if k in data}
            if name == "om_course_jobs":
                details["usage"] = {
                    k: progress.get(k) for k in ("calls_used", "prompt_bytes")
                }
                details["handout"] = {
                    k: handout.get(k) for k in ("status", "calls", "bytes")
                }
            records.append(
                dict(
                    table=name,
                    key=key,
                    owner=str(source),
                    course=str(cid),
                    digest=row["hash"],
                    details=details,
                )
            )
    if observed != sources:
        conflicts.append("Incomplete source inventory")
    owner_plan = await runtime_owner_plan(
        db, runtime_owners, target, moved_owner_pool_from, conflicts
    )
    owner_pools = [UUID(pool) for pool in owner_plan["pools"]] if owner_plan else []
    accounting_scope = """
        WITH jobs AS (SELECT id FROM om_course_jobs WHERE course_id=ANY($1::uuid[])),
        linked_receipts AS (
            SELECT attempt_id FROM om_legacy_dispatches WHERE job_id IN (SELECT id FROM jobs)
            UNION SELECT settlement_ref FROM om_run_attempts WHERE job_id IN (SELECT id FROM jobs)
        ),
        grants AS (
            SELECT grant_id FROM om_runtime_jobs WHERE job_id IN (SELECT id FROM jobs)
            UNION SELECT grant_id FROM om_run_branches WHERE job_id IN (SELECT id FROM jobs)
            UNION SELECT grant_id FROM om_run_settlements
                  WHERE attempt_id IN (SELECT attempt_id FROM linked_receipts)
        ),
        receipts AS (
            SELECT attempt_id FROM om_run_settlements WHERE grant_id IN (SELECT grant_id FROM grants)
        )
    """
    for table, condition in (
        ("om_course_owner_transfers", "t.course_id=ANY($1::uuid[])"),
        ("om_run_failures", "t.job_id IN (SELECT id FROM jobs)"),
        ("om_run_grants", "t.id IN (SELECT grant_id FROM grants)"),
        ("om_run_settlements", "t.attempt_id IN (SELECT attempt_id FROM receipts)"),
        ("om_run_pools", "t.id=ANY($2::uuid[])"),
        (
            "om_run_slots",
            "t.attempt_id IN (SELECT attempt_id FROM receipts) OR t.pool_id=ANY($2::uuid[])",
        ),
    ):
        args = [list(courses)]
        if "$2" in condition:
            args.append(owner_pools + runtime_course_pools)
        for raw in await db.fetchval(
            accounting_scope
            + f"""
            SELECT ARRAY(SELECT to_jsonb(t)::text FROM {table} t WHERE {condition}
                         ORDER BY to_jsonb(t)::text)
            """,
            *args,
        ):
            data = json.loads(raw)
            if table == "om_run_settlements" and (
                data["dispatch_state"] not in ("returned", "unsent")
                or data["released_at"] is None
                or data["settled_at"] is None
            ):
                conflicts.append("Unsettled provider request")
            # Settlement rows keep the original reserved amounts after release.
            if table == "om_run_grants" and any(
                data[key]
                for key in ("reserved_calls", "reserved_bytes", "reserved_tokens")
            ):
                conflicts.append("Outstanding reservation")
            if table == "om_run_slots":
                conflicts.append("Active runtime slot")
            records.append(
                dict(
                    table=table,
                    digest=digest(data),
                    details={k: data[k] for k in METADATA if k in data},
                )
            )
    records.sort(key=lambda row: (row["table"], row["digest"]))
    reported = {(item["source"], item["course"]) for item in request["snapshots"]}
    missing = [
        {"source": str(source), "course": str(cid), "reason": "no snapshot"}
        for source, ids in sources.items()
        for cid in sorted(ids)
        if (str(source), str(cid)) not in reported
    ]
    manifest = dict(
        browser_missing=missing,
        stage="final" if final else "preliminary",
        backup=request["backup"],
        target=str(target) if target else None,
        identifier_digest=digest(identifier),
        sources={str(k): sorted(map(str, v)) for k, v in sources.items()},
        jobs={str(k): v for k, v in jobs.items()},
        records=records,
        confirmed_missing=request.get("confirmed_missing") is True,
        snapshots=request["snapshots"],
        conflicts=sorted(set(conflicts)),
        exclusions=[
            "other owners",
            "sessions",
            "credentials",
            "unrelated profiles",
            "provider settings",
            "test catalog authorization",
        ],
    )
    if owner_plan is not None:
        manifest["runtime_owners"] = owner_plan
    return manifest


async def execute(db, request, *, operation=None, confirmed=None):
    sources, courses, target, _ = parse_request(request)
    if operation is None:
        async with db.transaction(isolation="repeatable_read", readonly=True):
            preview = await inventory(db, request)
            return {"manifest": preview, "digest": digest(preview)}
    require(confirmed and target, "Final confirmation required")
    async with db.transaction(isolation="serializable"):
        require(
            await db.fetchval("SELECT current_user") == ROLE,
            "Maintenance role required",
        )
        await db.execute(
            "LOCK TABLE users,auth_sessions,history_bindings IN SHARE ROW EXCLUSIVE MODE"
        )
        await db.execute(
            "LOCK TABLE free_courses,om_course_jobs IN SHARE ROW EXCLUSIVE MODE"
        )
        await db.execute(
            "LOCK TABLE om_runtime_owners,om_runtime_jobs,om_run_branches,om_run_attempts,"
            "om_legacy_dispatches,om_run_grants,om_run_settlements,om_run_pools,om_run_slots "
            "IN SHARE ROW EXCLUSIVE MODE"
        )
        existing = await db.fetchrow(
            "SELECT * FROM history_bindings WHERE operation_id=$1", operation
        )
        if existing:
            require(
                existing["target_id"] == target
                and existing["manifest_digest"] == confirmed,
                "Operation mismatch",
            )
            require(
                digest(
                    await inventory(
                        db,
                        request,
                        moved=True,
                        moved_owner_pool_from=(
                            json.loads(existing["manifest"])
                            .get("runtime_owners", {})
                            .get("move_from")
                        ),
                    )
                )
                == confirmed,
                "History changed",
            )
            return {"operation": str(operation), "replayed": True}
        manifest = await inventory(db, request)
        require(
            manifest["stage"] == "final"
            and not manifest["conflicts"]
            and digest(manifest) == confirmed,
            "Final manifest mismatch or conflict",
        )
        require(
            manifest["confirmed_missing"]
            or (
                not manifest["browser_missing"]
                and not any(s["missing"] for s in manifest["snapshots"])
            ),
            "Confirm missing browser positions",
        )
        await db.execute("SET CONSTRAINTS ALL DEFERRED")
        await db.execute(
            "INSERT INTO history_bindings(operation_id,target_id,manifest_digest,manifest) "
            "VALUES($1,$2,$3,$4::jsonb)",
            operation,
            target,
            confirmed,
            json.dumps(manifest),
        )
        owner_plan = manifest.get("runtime_owners", {})
        move_from = owner_plan.get("move_from")
        if move_from:
            updated = await db.execute(
                "UPDATE om_runtime_owners SET owner_id=$1 WHERE owner_id=$2 AND pool_id=$3",
                target,
                UUID(move_from),
                UUID(owner_plan["destination"]),
            )
            require(updated == "UPDATE 1", "Runtime owner pool changed")
        for row in manifest["records"]:
            if "key" not in row:
                continue
            table = row["table"]
            owner = (
                "owner_id"
                if table.startswith(("om_run", "om_legacy", "om_runtime"))
                else "user_id"
            )
            key = json.dumps(row["key"])
            source = UUID(row["owner"])
            await db.execute(
                "INSERT INTO history_binding_rows VALUES($1,$2,$3::jsonb,$4,$5)",
                operation,
                table,
                key,
                source,
                row["digest"],
            )
            result = await db.execute(
                f"UPDATE public.{table} t SET {owner}=$1 WHERE {owner}=$2 AND to_jsonb(t) @> $3::jsonb",
                target,
                source,
                key,
            )
            require(result == "UPDATE 1", "Unexpected row count")
        await db.execute("SET CONSTRAINTS ALL IMMEDIATE")
        require(
            digest(
                await inventory(
                    db, request, moved=True, moved_owner_pool_from=move_from
                )
            )
            == confirmed,
            "Content changed",
        )
        await db.execute(
            "UPDATE auth_sessions SET revoked_at=now() WHERE revoked_at IS NULL "
            "AND user_id=ANY($1::uuid[])",
            [*sources, target],
        )
        return {"operation": str(operation), "replayed": False}


async def main(args):
    url = make_url(os.environ["EDUMIND_DATABASE_URL"])
    require(
        url.host == "127.0.0.1"
        and url.port == 15437
        and (url.database or "").startswith("edumind_catalog_p15_t020_"),
        "Isolated database required",
    )
    request = json.load(sys.stdin)
    db = await asyncpg.connect(
        host=url.host,
        port=url.port,
        user=url.username,
        password=url.password,
        database=url.database,
    )
    try:
        if args.apply:
            require(
                args.operation and args.confirmed,
                "Explicit operation and confirmation required",
            )
            await db.execute("SET ROLE edumind_history_maintenance")
        result = await execute(
            db,
            request,
            operation=args.operation if args.apply else None,
            confirmed=args.confirmed,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        await db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--operation", type=UUID)
    parser.add_argument("--confirmed")
    try:
        asyncio.run(main(parser.parse_args()))
    except (ValueError, KeyError, TypeError, asyncpg.PostgresError):
        sys.exit(
            "History binding refused. Check the inventory, confirmation and database permissions."
        )
