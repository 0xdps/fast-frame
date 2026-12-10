from __future__ import annotations

from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.pool import StaticPool

from fastframe.core.settings import load_settings

_engine: Engine | None = None


def get_engine(settings_module: str | None = None) -> Engine:
    global _engine
    if _engine is None:
        settings = load_settings(settings_module)
        url = getattr(settings, "DATABASE_URL", "sqlite:///./db.sqlite3")
        connect_args: dict[str, object] = {}
        engine_kwargs: dict[str, object] = {}
        if url.startswith("sqlite"):
            connect_args["check_same_thread"] = False
        if url.endswith(":memory:"):
            engine_kwargs["poolclass"] = StaticPool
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
