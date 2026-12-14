from __future__ import annotations

from psycopg_pool import ConnectionPool


def create_pool(conninfo: str, min_size: int = 2, max_size: int = 16) -> ConnectionPool:
    return ConnectionPool(
        conninfo=conninfo,
        min_size=min_size,
        max_size=max_size,
        open=True,
    )
