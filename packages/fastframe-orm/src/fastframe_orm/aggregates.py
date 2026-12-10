"""Aggregates for :meth:`QuerySet.aggregate` and :meth:`QuerySet.annotate`.

``aggregate()`` summarizes the rows a QuerySet matches::

    Book.objects.filter(pages__gt=100).aggregate(total=Count(), avg_pages=Avg("pages"))
    # {"total": 12, "avg_pages": 311.5}

``annotate()`` adds a per-row value computed over a relationship::

    Author.objects.annotate(book_count=Count("books"), longest=Max("books__pages"))

Each annotation is a correlated subquery, not a ``GROUP BY``, so annotated
querysets keep working with ``filter()``, ``order_by()``, slicing and
``values()``.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.orm import RelationshipProperty
from sqlalchemy.sql.elements import ColumnElement


class Aggregate:
    """An SQL aggregate over a field, or over related rows.

    Args:
        field: A column on the model (``"pages"``) for :meth:`QuerySet.aggregate`.
            For :meth:`QuerySet.annotate`, a relationship (``"books"``) or a
            column on it (``"books__pages"``).
        distinct: Aggregate distinct values only.
        filter: A ``Q`` object; only rows matching it are aggregated.
    """

    function: str = ""
    #: Whether the field may be omitted (``Count()`` counts rows).
    field_optional = False

    def __init__(self, field: str | None = None, *, distinct: bool = False, filter: Any = None) -> None:  # pylint: disable=redefined-builtin
        if field is None and not self.field_optional:
            raise TypeError(f"{type(self).__name__}() needs a field name.")
        self.field = field
        self.distinct = distinct
        self.filter = filter

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.field!r})"

    # -- building SQL --------------------------------------------------

    def _call(self, column: Any, condition: Any = None) -> ColumnElement[Any]:
        """``func.<function>(column)``, with ``distinct``/``filter`` applied.

        ``filter`` becomes ``CASE WHEN condition THEN column END``: aggregates
        skip NULLs, and it works on every backend (unlike ``FILTER (WHERE ...)``).
        """
        if column is None:  # COUNT(*)
            if condition is None:
                return func.count()
            column = case((condition, 1))
        elif condition is not None:
            column = case((condition, column))
        if self.distinct:
            column = column.distinct()
        return getattr(func, self.function)(column)

    def resolve(self, model_class: type) -> ColumnElement[Any]:
        """An aggregate over ``model_class``'s own rows (for ``aggregate()``)."""
        if self.field is not None and "__" in self.field:
            raise ValueError(
                f"aggregate() takes a field on {model_class.__name__}, not a path: {self.field!r}. "
                "To aggregate related rows per object, use annotate()."
            )
        column = None if self.field is None else _column(model_class, self.field)
        condition = None if self.filter is None else self.filter.to_sqlalchemy(model_class)
        return self._call(column, condition)

    def resolve_related(self, model_class: type) -> ColumnElement[Any]:
        """A correlated subquery aggregating related rows (for ``annotate()``)."""
        if self.field is None:
            raise ValueError(f"annotate() needs a relationship: {type(self).__name__}('<relationship>').")
        relation, _, rest = self.field.partition("__")
        attr = getattr(model_class, relation, None)
        prop = getattr(attr, "property", None)
        if not isinstance(prop, RelationshipProperty):
            raise ValueError(
                f"annotate() aggregates a relationship of {model_class.__name__}; {relation!r} isn't one. "
                "For a per-row expression on its own columns, use F()."
            )
        if "__" in rest:
            raise ValueError(f"annotate() follows one relationship; {self.field!r} goes further.")
        target = prop.mapper.class_
        if rest:
            column: Any = _column(target, rest)
        elif type(self) is Count:
            column = None  # count related rows
        else:
            raise ValueError(f"{type(self).__name__}({self.field!r}) needs a field: '{relation}__<field>'.")
        condition = None if self.filter is None else self.filter.to_sqlalchemy(target)

        expr = self._call(column, condition)
        if prop.secondary is not None:  # many-to-many
            stmt = select(expr).select_from(prop.secondary)
            if column is not None or condition is not None:
                stmt = stmt.join(target, prop.secondaryjoin)
        else:
            stmt = select(expr).select_from(target)
        stmt = stmt.where(prop.primaryjoin).correlate(model_class)
        return stmt.scalar_subquery()


class Count(Aggregate):
    """Number of rows (``Count()``), of non-null values, or of related rows.

    ``Count()`` and ``Count("books")`` return 0, never ``None``.
    """

    function = "count"
    field_optional = True

    def resolve_related(self, model_class: type) -> ColumnElement[Any]:
        return func.coalesce(super().resolve_related(model_class), 0)


class Sum(Aggregate):
    """Sum of a field. ``None`` when there are no rows."""

    function = "sum"


class Avg(Aggregate):
    """Average of a field. ``None`` when there are no rows."""

    function = "avg"


class Min(Aggregate):
    """Smallest value of a field. ``None`` when there are no rows."""

    function = "min"


class Max(Aggregate):
    """Largest value of a field. ``None`` when there are no rows."""

    function = "max"


def _column(model_class: type, name: str) -> Any:
    column = getattr(model_class, name, None)
    prop = getattr(column, "property", None)
    if column is None or isinstance(prop, RelationshipProperty) or not hasattr(column, "expression"):
        raise ValueError(f"{model_class.__name__} has no column {name!r}")
    return column


__all__ = ["Aggregate", "Avg", "Count", "Max", "Min", "Sum"]
