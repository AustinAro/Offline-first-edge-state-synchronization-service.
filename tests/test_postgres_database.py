import os
import unittest
from unittest.mock import AsyncMock, patch

import asyncpg

from server.postgres_database import PostgresDatabase


class FakeConnection:
    def __init__(self):
        self.statements = []

    async def execute(self, query, key):
        self.statements.append((query, key))


class FakeAcquire:
    def __init__(self, connection):
        self.connection = connection

    async def __aenter__(self):
        return self.connection

    async def __aexit__(self, *_):
        return False


class FakePool:
    def __init__(self):
        self.connection = FakeConnection()

    def acquire(self):
        return FakeAcquire(self.connection)


class TestPostgresDatabase(unittest.IsolatedAsyncioTestCase):
    async def test_database_url_does_not_require_separate_password(self):
        database = PostgresDatabase()
        data_pool = FakePool()
        lock_pool = FakePool()
        create_pool = AsyncMock(side_effect=[data_pool, lock_pool])
        with patch.dict(
            os.environ,
            {"DATABASE_URL": "postgresql://user:password@localhost/edge_sync"},
        ):
            os.environ.pop("DATABASE_URL_FILE", None)
            os.environ.pop("PG_PASSWORD", None)
            os.environ.pop("PG_PASSWORD_FILE", None)
            with patch.object(asyncpg, "create_pool", create_pool):
                with patch.object(database, "_initialize_schema", new=AsyncMock()):
                    await database.start()

        self.assertEqual(create_pool.await_count, 2)
        self.assertIs(database.pool, data_pool)
        self.assertIs(database.lock_pool, lock_pool)

    async def test_entity_lock_is_released_when_operation_raises(self):
        database = PostgresDatabase()
        pool = FakePool()
        database.pool = FakePool()
        database.lock_pool = pool

        with self.assertRaisesRegex(RuntimeError, "operation failed"):
            async with database.lock_entity("entity"):
                raise RuntimeError("operation failed")

        self.assertEqual(
            [query.split("(")[0] for query, _ in pool.connection.statements],
            ["SELECT pg_advisory_lock", "SELECT pg_advisory_unlock"],
        )

