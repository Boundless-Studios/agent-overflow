from __future__ import annotations

import os
import re
from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from sessionbus.models import Base

DEFAULT_DB_URL = "sqlite+aiosqlite:///./sessionbus.db"
LEGACY_STATUS_CHECK_RE = re.compile(
    r"status\s+IN\s*\(\s*'PENDING'\s*,\s*'ANSWERED'\s*\)",
    flags=re.IGNORECASE,
)
CREATE_INPUT_REQUESTS_RE = re.compile(
    r"CREATE TABLE\s+([\"`]?input_requests[\"`]?)",
    flags=re.IGNORECASE,
)

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None
_database_url: str = os.getenv("SESSIONBUS_DB_URL", DEFAULT_DB_URL)


def configure_database(database_url: str | None = None) -> str:
    global _engine, _session_factory, _database_url

    _database_url = database_url or os.getenv("SESSIONBUS_DB_URL", DEFAULT_DB_URL)
    _engine = create_async_engine(_database_url, future=True)
    _session_factory = async_sessionmaker(_engine, expire_on_commit=False)
    return _database_url


def get_database_url() -> str:
    return _database_url


def get_engine() -> AsyncEngine:
    if _engine is None:
        configure_database()
    assert _engine is not None
    return _engine


async def _migrate_legacy_input_requests_status(conn) -> None:
    dialect_name = conn.engine.dialect.name
    if dialect_name != "sqlite":
        return

    table_sql_result = await conn.exec_driver_sql(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='input_requests'"
    )
    row = table_sql_result.first()
    if row is None or not row[0]:
        return

    table_sql = str(row[0])
    if "DISMISSED" in table_sql.upper():
        return
    if LEGACY_STATUS_CHECK_RE.search(table_sql) is None:
        return

    migrated_table_sql = LEGACY_STATUS_CHECK_RE.sub(
        "status IN ('PENDING', 'ANSWERED', 'DISMISSED')",
        table_sql,
        count=1,
    )
    migrated_table_sql = CREATE_INPUT_REQUESTS_RE.sub(
        "CREATE TABLE input_requests__migrated",
        migrated_table_sql,
        count=1,
    )

    indexes_result = await conn.exec_driver_sql(
        "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name='input_requests' AND sql IS NOT NULL"
    )
    index_sql_statements = [str(index_row[0]) for index_row in indexes_result.all() if index_row[0]]

    columns_result = await conn.exec_driver_sql("PRAGMA table_info(input_requests)")
    column_names = [str(col_row[1]) for col_row in columns_result.all()]
    if not column_names:
        return
    column_list = ", ".join(f'"{name}"' for name in column_names)

    await conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
    try:
        await conn.exec_driver_sql("DROP TABLE IF EXISTS input_requests__migrated")
        await conn.exec_driver_sql(migrated_table_sql)
        await conn.exec_driver_sql(
            f"INSERT INTO input_requests__migrated ({column_list}) SELECT {column_list} FROM input_requests"
        )
        await conn.exec_driver_sql("DROP TABLE input_requests")
        await conn.exec_driver_sql("ALTER TABLE input_requests__migrated RENAME TO input_requests")
        for index_sql in index_sql_statements:
            await conn.exec_driver_sql(index_sql)
    finally:
        await conn.exec_driver_sql("PRAGMA foreign_keys=ON")


async def create_tables() -> None:
    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await _migrate_legacy_input_requests_status(conn)


async def dispose_engine() -> None:
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _session_factory = None


async def get_session() -> AsyncIterator[AsyncSession]:
    if _session_factory is None:
        configure_database()

    assert _session_factory is not None
    async with _session_factory() as session:
        yield session


configure_database()
