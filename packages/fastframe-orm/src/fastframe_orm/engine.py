from __future__ import annotations

from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.pool import StaticPool

from fastframe_orm.config import get_config

_engine: Engine | None = None


def get_engine() -> Engine:
    """The process-wide engine for the configured database, created on first use.

    Raises:
        fastframe_orm.config.ConfigurationError: No database configured.
    """
    global _engine
    if _engine is None:
        config = get_config()
        url = str(config.url)
        engine_kwargs: dict[str, Any] = dict(config.engine_options)
        connect_args: dict[str, Any] = dict(engine_kwargs.pop("connect_args", {}) or {})
        if url.startswith("sqlite"):
            # Requests run in a threadpool; one connection may serve several threads.
            connect_args.setdefault("check_same_thread", False)
        if url.endswith(":memory:"):
            engine_kwargs.setdefault("poolclass", StaticPool)
        _engine = create_engine(url, connect_args=connect_args, **engine_kwargs)
        if url.startswith("sqlite"):
            event.listen(_engine, "connect", _enable_sqlite_foreign_keys)
    return _engine


def _enable_sqlite_foreign_keys(dbapi_connection: Any, _connection_record: Any) -> None:
    """Turn on FK enforcement for every new SQLite connection.

    SQLite ignores FOREIGN KEY constraints (including ``ON DELETE CASCADE``
    / ``RESTRICT``) unless this pragma is set per connection, so without it
    the default development database silently disagrees with Postgres.
    """
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
    finally:
        cursor.close()


def reset_engine() -> None:
    global _engine
    if _engine is not None:
        _engine.dispose()
    _engine = None
