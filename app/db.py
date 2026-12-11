"""PostgreSQL tilkoblingspool med trygg konteksthåndtering og dict_row."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

_pool: ConnectionPool | None = None


def init_db_pool(database_url: str) -> None:
    global _pool
    if _pool is not None:
        return
    _pool = ConnectionPool(
        conninfo=database_url,
        min_size=1,
        max_size=8,
        timeout=10.0,
        kwargs={"row_factory": dict_row},
    )


def close_db_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


@contextmanager
def get_db_conn() -> Generator[psycopg.Connection[dict[str, Any]], None, None]:
    if _pool is None:
        raise RuntimeError("Database-pool er ikke initialisert.")
    with _pool.connection() as conn:
        yield conn
