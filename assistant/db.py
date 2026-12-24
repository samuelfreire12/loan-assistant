"""Database connections. The assistant's SQL only ever runs through `reader`."""

import atexit
from functools import cache

from psycopg_pool import ConnectionPool

from assistant.config import DATABASE_URL, READER_DATABASE_URL


def _open(url: str, name: str) -> ConnectionPool:
    if not url:
        raise RuntimeError(f"{name} is missing. Run: python -m scripts.setup_database")
    # Neon sleeps when idle and closes connections; "check" discards those.
    return ConnectionPool(url, min_size=0, max_size=4, open=True, check=ConnectionPool.check_connection)


@cache
def owner() -> ConnectionPool:
    return _open(DATABASE_URL, "DATABASE_URL")


@cache
def reader() -> ConnectionPool:
    return _open(READER_DATABASE_URL, "READER_DATABASE_URL")


@atexit.register
def close() -> None:
    for pool in (owner, reader):
        if pool.cache_info().currsize:
            pool().close()
            pool.cache_clear()
