"""A disposable database for course-library tests that change the schema."""

import asyncio
import re
from contextlib import asynccontextmanager
from uuid import uuid4

import asyncpg
import pytest
from sqlalchemy.engine import make_url
from test_free_course_api import database_url
from test_quiz_followup_common import alembic


@pytest.fixture
def library_migration_db(monkeypatch):
    shared = make_url(database_url())
    assert shared.database is not None
    namespace = re.match(r"edumind_catalog_p15_t020_(?:f[ab]_)?", shared.database)
    assert namespace is not None
    name = f"{namespace[0]}library_ddl_{uuid4().hex[:12]}"

    @asynccontextmanager
    async def admin_connection():
        connection = await asyncpg.connect(
            user=shared.username, password=shared.password, host=shared.host, port=shared.port,
            database="postgres",
        )
        try:
            yield connection
        finally:
            await connection.close()

    async def create():
        async with admin_connection() as connection:
            await connection.execute(f'CREATE DATABASE "{name}"')

    async def drop():
        async with admin_connection() as connection:
            await connection.execute(f'DROP DATABASE "{name}"')

    asyncio.run(create())
    try:
        url = shared.set(database=name).render_as_string(hide_password=False)
        monkeypatch.setenv("EDUMIND_TEST_DATABASE_URL", url)
        monkeypatch.setenv("EDUMIND_DATABASE_URL", url)
        result = alembic("upgrade", "head")
        assert result.returncode == 0, result.stderr
        yield
    finally:
        asyncio.run(drop())
