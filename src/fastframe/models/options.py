"""Table-level options declared in a model's ``Meta``: indexes and
multi-column unique constraints, turned into SQLAlchemy ``__table_args__``.

    class Book(Model):
        title = fields.CharField(max_length=200)
        author_id = fields.ForeignKey("Author")

        class Meta:
            indexes = [Index(fields=["author_id", "title"])]
            unique_together = [("author_id", "title")]
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Sequence
from typing import Any

#: Postgres truncates identifiers at 63 bytes; stay under it everywhere.
MAX_NAME_LENGTH = 63


class Index:
    """A (possibly multi-column, possibly unique) index on a model's table.

    Args:
        fields: Field names, in index order. Prefix one with ``-`` for a
            descending column.
        name: Index name; generated from the table and fields if omitted.
        unique: Make it a unique index.
    """

    def __init__(self, *, fields: Sequence[str], name: str | None = None, unique: bool = False) -> None:
        if not fields:
            raise ValueError("Index needs at least one field.")
        self.fields = list(fields)
        self.name = name
        self.unique = unique

    def __repr__(self) -> str:
        return f"Index(fields={self.fields!r}, name={self.name!r}, unique={self.unique})"


def constraint_name(prefix: str, table: str, columns: Iterable[str]) -> str:
    """Deterministic ``<prefix>_<table>_<cols>`` name, hashed if too long."""
    name = "_".join([prefix, table, *columns])
    if len(name) <= MAX_NAME_LENGTH:
        return name
    digest = hashlib.sha256(name.encode()).hexdigest()[:8]
    return f"{name[: MAX_NAME_LENGTH - 9]}_{digest}"


def _normalize_groups(value: Any) -> list[list[str]]:
    """``unique_together`` accepts ``("a", "b")`` or ``[("a", "b"), ...]``."""
    if not value:
        return []
    groups = list(value)
    if all(isinstance(item, str) for item in groups):
        groups = [groups]
    return [list(group) for group in groups]


def build_table_args(table: str, meta: dict[str, Any], field_names: set[str]) -> list[Any]:
    """SQLAlchemy ``Index``/``UniqueConstraint`` objects for ``Meta`` options.

    Raises:
        ValueError: An index or constraint names a field the model lacks.
    """
    from sqlalchemy import Index as SAIndex
    from sqlalchemy import UniqueConstraint, column

    def check(fields: list[str], option: str) -> list[str]:
        columns = [f.lstrip("-") for f in fields]
        unknown = [c for c in columns if c not in field_names]
        if unknown:
            raise ValueError(f"Meta.{option} on {table!r} names unknown field(s): {', '.join(unknown)}")
        return columns

    args: list[Any] = []
    for group in _normalize_groups(meta.get("unique_together")):
        columns = check(group, "unique_together")
        args.append(UniqueConstraint(*columns, name=constraint_name("uq", table, columns)))

    for index in meta.get("indexes") or []:
        if isinstance(index, dict):
            index = Index(**index)
        elif not isinstance(index, Index):
            index = Index(fields=[index] if isinstance(index, str) else list(index))
        columns = check(index.fields, "indexes")
        expressions = [column(c).desc() if f.startswith("-") else c for f, c in zip(index.fields, columns, strict=True)]
        name = index.name or constraint_name("uix" if index.unique else "ix", table, columns)
        args.append(SAIndex(name, *expressions, unique=index.unique))
    return args


__all__ = ["Index", "build_table_args", "constraint_name"]
