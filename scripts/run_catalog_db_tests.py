"""Use only a new isolated test database; never load server provider credentials."""

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

import asyncpg

ROOT = Path(__file__).resolve().parents[1]
CONTAINER = "edumind-test-postgres"
DATABASE = "edumind_catalog_20261002"
LIVE_WORKSPACE_DATABASE = "edumind_catalog_p15_t127_reuse"


def test_environment(database: str = DATABASE) -> dict[str, str]:
    if database == LIVE_WORKSPACE_DATABASE or not re.fullmatch(
        r"edumind_catalog_[a-z0-9_]{1,40}", database
    ):
        raise ValueError("Only dedicated catalog test databases are allowed")
    info = json.loads(
        subprocess.run(
            ["docker", "inspect", CONTAINER],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        ).stdout
    )[0]
    labels = info["Config"].get("Labels") or {}
    data_dir = "/var/lib/postgresql/data"
    if (
        labels.get("edumind.test-only") != "catalog"
        or data_dir not in (info["HostConfig"].get("Tmpfs") or {})
        or any(mount["Type"] != "tmpfs" for mount in info["Mounts"])
    ):
        raise ValueError("Dedicated test PostgreSQL with temporary storage required")
    bindings = info["NetworkSettings"]["Ports"].get("5432/tcp")
    if bindings != [{"HostIp": "127.0.0.1", "HostPort": "15437"}]:
        raise ValueError("Dedicated test PostgreSQL loopback binding required")
    settings = dict(line.split("=", 1) for line in info["Config"]["Env"] if "=" in line)
    username = settings["POSTGRES_USER"]
    password = settings["POSTGRES_PASSWORD"]
    port = int(bindings[0]["HostPort"])

    async def create() -> None:
        connection = await asyncpg.connect(
            user=username,
            password=password,
            host="127.0.0.1",
            port=port,
            database="postgres",
        )
        try:
            exists = await connection.fetchval(
                "SELECT 1 FROM pg_database WHERE datname=$1", database
            )
            if not exists:
                await connection.execute('CREATE DATABASE "' + database + '"')
        finally:
            await connection.close()

    asyncio.run(create())
    url = f"postgresql+asyncpg://{quote(username, safe='')}:{quote(password, safe='')}@127.0.0.1:{port}/{database}"
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("EDUMIND_PROVIDER", "EDUMIND_REVIEW_CANDIDATE"))
    }
    env.update(EDUMIND_DATABASE_URL=url, EDUMIND_TEST_DATABASE_URL=url)
    return env


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default=DATABASE)
    args, pytest_args = parser.parse_known_args()
    env = test_environment(args.database)
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT / "backend",
        env=env,
        check=True,
    )
    subprocess.run(
        [sys.executable, "-m", "pytest", "-q", *pytest_args],
        cwd=ROOT / "backend",
        env=env,
        check=True,
    )


if __name__ == "__main__":
    main()
