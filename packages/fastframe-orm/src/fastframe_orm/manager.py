from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from sqlalchemy import false, func, select
from sqlalchemy.sql import Select

from fastframe_orm.exceptions import DoesNotExist, MultipleObjectsReturned
from fastframe_orm.session import get_current_session

if TYPE_CHECKING:
    from sqlalchemy.sql.elements import ColumnElement

T = TypeVar("T")

#: Rows per query for in_bulk(), under every backend's bound-parameter limit.
IN_BULK_BATCH = 900


def _chained_load_option(model_class: type, path: str, loader: Any) -> Any:
    """Build a (possibly nested) SQLAlchemy loader option from a Django-style
    ``a__b__c`` relationship path, e.g. ``joinedload(Post.author).joinedload(Author.profile)``.
    """
    parts = path.split("__")
    current_cls = model_class
    attr = getattr(current_cls, parts[0])
    option = loader(attr)
    current_cls = attr.property.mapper.class_
    for part in parts[1:]:
        attr = getattr(current_cls, part)
        # Chain onto the same Load option (e.g. joinedload(A.b).joinedload(B.c))
        # via the method of the same name as the loader function.
        option = getattr(option, loader.__name__)(attr)
        current_cls = attr.property.mapper.class_
    return option


def _pk_attr(model_class: type) -> Any:
    """The mapped attribute of the model's (single-column) primary key."""
    from sqlalchemy import inspect as sa_inspect

    mapper = sa_inspect(model_class)
    pk_cols = mapper.primary_key
    if len(pk_cols) != 1:
        raise ValueError(f"{model_class.__name__} has a composite primary key; name the fields instead of 'pk'.")
    return getattr(model_class, mapper.get_property_by_column(pk_cols[0]).key)


def _order_clauses(
    model_class: type, fields: tuple[str, ...] | list[str], annotations: dict[str, Any] | None = None
) -> list[Any]:
    """``["-created_at", "id"]`` -> ``[Model.created_at.desc(), Model.id]``.

    ``"pk"`` means the primary key; annotation names order by the annotation.
    """
    clauses = []
    for field in fields:
        name = field[1:] if field.startswith("-") else field
        if annotations and name in annotations:
            column = annotations[name]
        elif name == "pk":
            column = _pk_attr(model_class)
        else:
            column = getattr(model_class, name, None)
        if column is None:
            raise AttributeError(f"{model_class.__name__} has no field {name!r} to order by")
        clauses.append(column.desc() if field.startswith("-") else column)
    return clauses


def _reverse_field(field: str) -> str:
    return field[1:] if field.startswith("-") else f"-{field}"


class QuerySet(Generic[T]):
    """Lazy, chainable query builder that acts like a list.

    A new QuerySet is ordered by the model's ``Meta.ordering``, if any, until
    :meth:`order_by` replaces it.
    """

    def __init__(
        self,
        model_class: type[T],
        stmt: Select[tuple[T]] | None = None,
        *,
        annotations: dict[str, ColumnElement[Any]] | None = None,
        ordering: tuple[str, ...] | None = None,
    ) -> None:
        self.model_class = model_class
        if stmt is None:
            stmt = select(model_class)
            ordering = tuple((getattr(model_class, "_meta", None) or {}).get("ordering") or ())
            if ordering:
                stmt = stmt.order_by(*_order_clauses(model_class, ordering))
        self._stmt = stmt
        #: name -> SQL expression, added to the SELECT by annotate().
        self._annotations: dict[str, ColumnElement[Any]] = dict(annotations or {})
        #: The current ordering as field names, so reverse()/last() can flip it.
        self._ordering: tuple[str, ...] = ordering or ()
        self._result_cache: list[T] | None = None

    @property
    def session(self):
        return get_current_session()

    def _clone(self) -> QuerySet[T]:
        """Create a copy of this queryset with the same statement."""
        return QuerySet(self.model_class, self._stmt, annotations=self._annotations, ordering=self._ordering)

    def _objects(self, rows: Iterable[Any]) -> Iterator[T]:
        """Model instances from result rows, with annotation values set on them."""
        names = list(self._annotations)
        for row in rows:
            obj = row[0]
            for name, value in zip(names, row[1:], strict=True):
                setattr(obj, name, value)
            yield obj

    def _execute(self, stmt: Any) -> list[T]:
        if not self._annotations:
            return list(self.session.scalars(stmt).all())
        return list(self._objects(self.session.execute(stmt).all()))

    def _fetch_all(self) -> list[T]:
        """Execute query and cache results."""
        if self._result_cache is None:
            self._result_cache = self._execute(self._stmt)
        return self._result_cache

    def _condition(self, key: str, value: Any) -> Any:
        """A ``field__lookup=value`` condition; the field may be an annotation."""
        from fastframe_orm.query import _LOOKUPS, _apply_lookup, lookup_expr, resolve_value

        value = resolve_value(value, self.model_class)
        name, _, lookup = key.partition("__")
        if name in self._annotations:
            if lookup and lookup not in _LOOKUPS:
                raise ValueError(f"Unknown lookup {lookup!r} on annotation {name!r}")
            return _apply_lookup(self._annotations[name], lookup or "exact", value)
        return lookup_expr(self.model_class, key, value)

    def filter(self, *args: Any, **kwargs: Any) -> QuerySet[T]:
        """Filter by field conditions. Returns a new QuerySet for chaining.

        Supports:
        - Simple equality: .filter(name="Alice")
        - Field lookups: .filter(age__gte=18, name__icontains="alice")
        - Q objects: .filter(Q(published=True) | Q(featured=True))
        - F() values, to compare two columns: .filter(karma__gt=F("num_posts"))

        Field lookups:
            - exact: field == value (default)
            - iexact: case-insensitive exact
            - contains, icontains: substring matching
            - gt, gte, lt, lte: comparisons
            - in: field in list
            - isnull: field is NULL
            - startswith, istartswith, endswith, iendswith: string matching
        """
        from fastframe_orm.query import Q

        clone = self._clone()

        # Handle Q objects
        for q_obj in args:
            if isinstance(q_obj, Q):
                clone._stmt = clone._stmt.where(q_obj.to_sqlalchemy(self.model_class))

        for key, value in kwargs.items():
            clone._stmt = clone._stmt.where(self._condition(key, value))

        return clone

    def exclude(self, *args: Any, **kwargs: Any) -> QuerySet[T]:
        """Exclude rows matching all of the given conditions. Returns a new
        QuerySet for chaining.

        Mirrors `.filter()`: accepts the same field lookups (`age__gte=18`),
        `Q()` objects, and `F()` values. Conditions passed to one `.exclude()`
        call are combined with AND, then the whole group is negated —
        `.exclude(a=1, b=2)` drops rows where `a=1 AND b=2`, not rows where
        `a=1 OR b=2` (matching Django).
        """
        from sqlalchemy import and_, not_

        from fastframe_orm.query import Q

        clone = self._clone()

        conditions: list[Any] = [q_obj.to_sqlalchemy(self.model_class) for q_obj in args if isinstance(q_obj, Q)]
        conditions.extend(self._condition(key, value) for key, value in kwargs.items())

        if conditions:
            combined = and_(*conditions) if len(conditions) > 1 else conditions[0]
            clone._stmt = clone._stmt.where(not_(combined))

        return clone

    def order_by(self, *fields: str) -> QuerySet[T]:
        """Order by one or more fields. Prefix with '-' for descending.

        Replaces any earlier ordering, including ``Meta.ordering``; with no
        fields, the result is unordered. Example: ``.order_by('-created_at', 'id')``
        """
        clone = self._clone()
        clone._stmt = clone._stmt.order_by(None)
        clone._ordering = tuple(fields)
        if fields:
            clone._stmt = clone._stmt.order_by(*_order_clauses(self.model_class, fields, self._annotations))
        return clone

    def reverse(self) -> QuerySet[T]:
        """Flip the current ordering. An unordered QuerySet stays unordered."""
        if not self._ordering:
            return self._clone()
        return self.order_by(*(_reverse_field(field) for field in self._ordering))

    def distinct(self) -> QuerySet[T]:
        """Drop duplicate rows (``SELECT DISTINCT``)."""
        clone = self._clone()
        clone._stmt = clone._stmt.distinct()
        return clone

    def none(self) -> QuerySet[T]:
        """A QuerySet that matches nothing. Chaining keeps it empty."""
        clone = self._clone()
        clone._stmt = clone._stmt.where(false())
        return clone

    def annotate(self, **annotations: Any) -> QuerySet[T]:
        """Add a computed value to each object, as an attribute.

        Values are aggregates over a relationship, or ``F()`` expressions on
        the object's own columns::

            authors = Author.objects.annotate(
                book_count=Count("books"),
                longest=Max("books__pages"),
                recent=Count("books", filter=Q(year__gte=2020)),
            )
            authors.filter(book_count__gt=2).order_by("-book_count")
            Book.objects.annotate(total=F("price") * F("quantity"))

        Annotations work in ``filter()``/``exclude()`` keyword lookups,
        ``order_by()``, ``values()`` and ``values_list()``. Each aggregate is a
        correlated subquery, so there is no ``GROUP BY`` and results aren't
        duplicated.
        """
        from fastframe_orm.aggregates import Aggregate
        from fastframe_orm.query import F, FExpression

        clone = self._clone()
        for name, value in annotations.items():
            if name in clone._annotations or hasattr(self.model_class, name):
                raise ValueError(f"annotate() name {name!r} clashes with an existing field or annotation.")
            if isinstance(value, Aggregate):
                expr = value.resolve_related(self.model_class)
            elif isinstance(value, (F, FExpression)):
                expr = value.resolve(self.model_class)
            else:
                raise TypeError(f"annotate({name}=...) takes an aggregate such as Count('books') or an F() expression.")
            clone._annotations[name] = expr
            clone._stmt = clone._stmt.add_columns(expr.label(name))
        return clone

    def aggregate(self, **aggregates: Any) -> dict[str, Any]:
        """Summarize the matching rows in one query, as a dict::

            Book.objects.filter(published=True).aggregate(
                n=Count(), pages=Sum("pages"), longest=Max("pages")
            )
            # {"n": 12, "pages": 3738, "longest": 912}

        Honors filters and slicing. With no rows, ``Count`` gives 0 and the
        other aggregates give ``None``.
        """
        from fastframe_orm.aggregates import Aggregate

        if not aggregates:
            raise TypeError("aggregate() needs at least one aggregate, e.g. aggregate(n=Count()).")
        columns = []
        for name, agg in aggregates.items():
            if not isinstance(agg, Aggregate):
                raise TypeError(f"aggregate({name}=...) takes an aggregate such as Count() or Sum('field').")
            columns.append(agg.resolve(self.model_class).label(name))
        stmt = self._restrict_to_matches(select(*columns).select_from(self.model_class))
        row = self.session.execute(stmt).one()
        return dict(row._mapping)  # pylint: disable=protected-access

    def select_related(self, *fields: str) -> QuerySet[T]:
        """Eager-load related objects via a SQL JOIN (one query total).

        For ForeignKey / one-to-one style relationships — anything where
        each row has exactly one related object. Without this, accessing
        a relationship attribute on each result (e.g. ``post.author`` in a
        loop) issues one extra query *per row* (the classic N+1 problem).

        Supports Django-style ``__`` nesting for related-of-related
        access: ``.select_related("author__profile")``.

        Example: ``Post.objects.select_related("author")``
        """
        from sqlalchemy.orm import joinedload

        clone = self._clone()
        for field in fields:
            clone._stmt = clone._stmt.options(_chained_load_option(self.model_class, field, joinedload))
        return clone

    def prefetch_related(self, *fields: str) -> QuerySet[T]:
        """Eager-load related objects via a separate, batched query.

        For reverse-FK / many-to-many style relationships — anything where
        each row can have *many* related objects, where a JOIN would
        duplicate rows. Uses ``SELECT ... WHERE fk IN (...)`` under the
        hood instead, avoiding N+1 the same way ``select_related`` does,
        with a strategy suited to collections.

        Supports Django-style ``__`` nesting: ``.prefetch_related("posts__tags")``.

        Example: ``Author.objects.prefetch_related("posts")``
        """
        from sqlalchemy.orm import selectinload

        clone = self._clone()
        for field in fields:
            clone._stmt = clone._stmt.options(_chained_load_option(self.model_class, field, selectinload))
        return clone

    def only(self, *fields: str) -> QuerySet[T]:
        """Load only these columns eagerly; every other column is fetched
        lazily on first access (one extra query each, the first time
        it's touched).

        Still returns full model instances, unlike :meth:`values`/
        :meth:`values_list` — use this to shrink a SELECT for large
        columns you don't always need while keeping the normal object API.

        Example: ``Post.objects.only("id", "title")``
        """
        from sqlalchemy.orm import load_only

        clone = self._clone()
        columns = [getattr(self.model_class, field) for field in fields]
        clone._stmt = clone._stmt.options(load_only(*columns))
        return clone

    def defer(self, *fields: str) -> QuerySet[T]:
        """Skip loading these columns eagerly; they're fetched lazily on
        first access instead. The inverse of :meth:`only` — use this to
        exclude a couple of large/rarely-needed columns instead of
        listing every other one.

        Example: ``Post.objects.defer("body")``
        """
        from sqlalchemy.orm import defer as sa_defer

        clone = self._clone()
        for field in fields:
            column = getattr(self.model_class, field)
            clone._stmt = clone._stmt.options(sa_defer(column))
        return clone

    def limit(self, n: int) -> QuerySet[T]:
        """Limit results to n rows."""
        clone = self._clone()
        clone._stmt = clone._stmt.limit(n)
        return clone

    def offset(self, n: int) -> QuerySet[T]:
        """Skip first n rows."""
        clone = self._clone()
        clone._stmt = clone._stmt.offset(n)
        return clone

    def _restrict_to_matches(self, stmt: Any) -> Any:
        """Limit an UPDATE/DELETE to exactly the rows this QuerySet selects.

        Without ``limit()``/``offset()`` the WHERE clause is enough. With
        them, SQL has no portable ``UPDATE ... LIMIT``, so the statement is
        restricted to the primary keys of the selected rows (same filters,
        ordering, limit and offset), read through a derived table so MySQL
        accepts a subquery on the table being changed.
        """
        from sqlalchemy import inspect as sa_inspect
        from sqlalchemy import tuple_

        where = self._stmt.whereclause
        limit, offset = self._stmt._limit_clause, self._stmt._offset_clause  # pylint: disable=protected-access
        if limit is None and offset is None:
            return stmt if where is None else stmt.where(where)

        pk_cols = list(sa_inspect(self.model_class).primary_key)
        picked = select(*pk_cols)
        if where is not None:
            picked = picked.where(where)
        picked = picked.order_by(*self._stmt._order_by_clauses)  # pylint: disable=protected-access
        picked = picked.limit(limit).offset(offset).subquery()
        matching = select(*picked.c)
        if len(pk_cols) == 1:
            return stmt.where(pk_cols[0].in_(matching))
        return stmt.where(tuple_(*pk_cols).in_(matching))

    def update(self, **kwargs: Any) -> int:
        """Update every row matching this QuerySet in a single UPDATE
        statement — without loading matching objects into Python first.

        Supports F() values for atomic column-to-column updates, e.g.
        ``Post.objects.filter(author_id=1).update(views=F("views") + 1)``.

        Honors ``limit()``/``offset()`` (with ``order_by()``), like the
        SELECT would. Returns the number of matched rows. Bypasses
        per-instance ORM events/hooks (there's no ``instance.save()`` call
        per row) — use
        a loop with ``.save()`` instead if you rely on those.
        """
        from sqlalchemy import update as sa_update

        from fastframe_orm.query import resolve_value

        resolved = {key: resolve_value(value, self.model_class) for key, value in kwargs.items()}
        stmt = self._restrict_to_matches(sa_update(self.model_class).values(**resolved))

        # Executed directly (not queued like session.add()) — no separate
        # flush() needed, and one would risk also flushing unrelated
        # pending changes on other objects tracked by this session.
        result = self.session.execute(stmt)
        self._result_cache = None
        return result.rowcount

    def delete(self) -> int:
        """Delete every row matching this QuerySet in a single DELETE
        statement — without loading matching objects into Python first.

        Honors ``limit()``/``offset()`` (with ``order_by()``), like the
        SELECT would. Returns the number of matched rows. Bypasses
        per-instance ORM events/hooks (there's no ``instance.delete()`` call
        per row) — use
        a loop with ``.delete()`` instead if you rely on those (e.g.
        cascades modeled only at the ORM level, not via ``ondelete=``).
        """
        from sqlalchemy import delete as sa_delete

        stmt = self._restrict_to_matches(sa_delete(self.model_class))

        result = self.session.execute(stmt)
        self._result_cache = None
        return result.rowcount

    def values(self, *fields: str) -> ValuesQuerySet:
        """Return dicts instead of model instances, keeping the same
        filters/ordering — the query only ever fetches these columns,
        never instantiating a full model object.

        No fields given -> every column. Example:
            Post.objects.filter(published=True).values("id", "title")
            # -> [{"id": 1, "title": "..."}, ...]
        """
        return ValuesQuerySet(self, fields, flat=False, as_tuple=False)

    def values_list(self, *fields: str, flat: bool = False) -> ValuesQuerySet:
        """Return tuples instead of model instances (or bare scalars if
        ``flat=True``, which requires exactly one field) — same rationale
        as :meth:`values`.

        Example:
            Post.objects.values_list("id", "title")   # -> [(1, "..."), ...]
            Post.objects.values_list("id", flat=True)  # -> [1, 2, 3, ...]
        """
        if flat and len(fields) != 1:
            raise TypeError("flat=True requires exactly one field in values_list().")
        return ValuesQuerySet(self, fields, flat=flat, as_tuple=True)

    def get(self, **kwargs: Any) -> T:
        """Get a single object matching kwargs. Raises DoesNotExist or MultipleObjectsReturned."""
        matches = self.filter(**kwargs)._fetch_all()
        if not matches:
            raise DoesNotExist(f"{self.model_class.__name__} matching {kwargs!r} does not exist.")
        if len(matches) > 1:
            raise MultipleObjectsReturned(
                f"{self.model_class.__name__} matching {kwargs!r} returned {len(matches)} rows."
            )
        return matches[0]

    def first(self) -> T | None:
        """The first object, or ``None``. Unordered querysets are ordered by primary key."""
        qs = self if self._ordering else self.order_by("pk")
        rows = qs._execute(qs._stmt.limit(1))
        return rows[0] if rows else None

    def last(self) -> T | None:
        """The last object, or ``None``. Unordered querysets are ordered by primary key."""
        qs = self.reverse() if self._ordering else self.order_by("-pk")
        rows = qs._execute(qs._stmt.limit(1))
        return rows[0] if rows else None

    def latest(self, *fields: str) -> T:
        """The object that sorts last by ``fields``, or by ``Meta.get_latest_by``.

        Raises ``DoesNotExist`` when nothing matches. Example:
        ``Post.objects.latest("published_at")``.
        """
        return self._extreme(fields, reverse=True)

    def earliest(self, *fields: str) -> T:
        """The object that sorts first by ``fields``, or by ``Meta.get_latest_by``."""
        return self._extreme(fields, reverse=False)

    def _extreme(self, fields: tuple[str, ...], *, reverse: bool) -> T:
        if not fields:
            configured = (getattr(self.model_class, "_meta", None) or {}).get("get_latest_by")
            if not configured:
                raise ValueError(f"Pass field names, or set Meta.get_latest_by on {self.model_class.__name__}.")
            fields = (configured,) if isinstance(configured, str) else tuple(configured)
        order = [_reverse_field(field) for field in fields] if reverse else list(fields)
        obj = self.order_by(*order).first()
        if obj is None:
            raise DoesNotExist(f"{self.model_class.__name__} matching query does not exist.")
        return obj

    def in_bulk(self, id_list: Iterable[Any] | None = None, *, field_name: str = "pk") -> dict[Any, T]:
        """Objects keyed by ``field_name`` (a unique field, the primary key by default).

        ``id_list`` restricts the result to those values; leave it out for
        every matching object. Large lists are fetched in batches.
        """
        column = _pk_attr(self.model_class) if field_name == "pk" else getattr(self.model_class, field_name, None)
        if column is None:
            raise AttributeError(f"{self.model_class.__name__} has no field {field_name!r}")
        if field_name != "pk":
            field = (getattr(self.model_class, "_meta", None) or {}).get("fields", {}).get(field_name)
            if not (getattr(field, "unique", False) or getattr(field, "primary_key", False)):
                raise ValueError(f"in_bulk() needs a unique field; {field_name!r} isn't.")
        key = column.key
        if id_list is None:
            return {getattr(obj, key): obj for obj in self}
        values = list(dict.fromkeys(id_list))
        result: dict[Any, T] = {}
        for start in range(0, len(values), IN_BULK_BATCH):
            batch = values[start : start + IN_BULK_BATCH]
            for obj in self._execute(self._stmt.where(column.in_(batch))):
                result[getattr(obj, key)] = obj
        return result

    def iterator(self, chunk_size: int = 2000) -> Iterator[T]:
        """Stream results ``chunk_size`` rows at a time, without caching them.

        For large result sets: memory stays flat because rows are fetched
        as you iterate. ``select_related()`` of collections isn't supported
        here (use ``prefetch_related()``).
        """
        if chunk_size < 1:
            raise ValueError("chunk_size must be at least 1.")
        stmt = self._stmt.execution_options(yield_per=chunk_size)
        if not self._annotations:
            yield from self.session.scalars(stmt)
        else:
            yield from self._objects(self.session.execute(stmt))

    def exists(self) -> bool:
        """Return True if the query matches any rows."""
        stmt = select(func.count()).select_from(self._stmt.subquery())
        result = self.session.scalar(stmt)
        return int(result or 0) > 0

    def count(self) -> int:
        """Return the count of matching rows."""
        stmt = select(func.count()).select_from(self._stmt.subquery())
        result = self.session.scalar(stmt)
        return int(result or 0)

    # List-like interface for backward compatibility
    def __iter__(self):
        return iter(self._fetch_all())

    def __len__(self) -> int:
        return len(self._fetch_all())

    def __getitem__(self, key):
        """``qs[i]`` and ``qs[start:stop]`` run as ``LIMIT``/``OFFSET`` queries.

        ``qs[i]`` returns one object (``IndexError`` if there's none);
        ``qs[start:stop]`` returns a new, lazy QuerySet. Already-evaluated
        querysets, slices with a step, and querysets that already have a
        limit or offset are sliced in Python. Negative indexes aren't
        supported, as in Django: they'd need the whole result.
        """
        if self._result_cache is not None:
            return self._result_cache[key]
        if isinstance(key, bool) or not isinstance(key, (int, slice)):
            raise TypeError(f"QuerySet indices must be integers or slices, not {type(key).__name__}")
        if isinstance(key, int):
            if key < 0:
                raise ValueError("Negative indexing is not supported.")
        elif (key.start is not None and key.start < 0) or (key.stop is not None and key.stop < 0):
            raise ValueError("Negative indexing is not supported.")
        already_limited = (
            self._stmt._limit_clause is not None  # pylint: disable=protected-access
            or self._stmt._offset_clause is not None  # pylint: disable=protected-access
        )
        if already_limited or (isinstance(key, slice) and key.step not in (None, 1)):
            return self._fetch_all()[key]

        if isinstance(key, int):
            rows = self._execute(self._stmt.offset(key).limit(1))
            if not rows:
                raise IndexError("QuerySet index out of range")
            return rows[0]
        start = key.start or 0
        clone = self._clone()
        if start:
            clone._stmt = clone._stmt.offset(start)
        if key.stop is not None:
            clone._stmt = clone._stmt.limit(max(key.stop - start, 0))
        return clone

    def __repr__(self) -> str:
        return f"<QuerySet: {self._fetch_all()!r}>"


class ValuesQuerySet:
    """Lazy, list-like result of :meth:`QuerySet.values`/:meth:`QuerySet.values_list`.

    Carries the same filtering/ordering as the ``QuerySet`` it came from,
    but the underlying SELECT only fetches the requested columns and never
    instantiates full model objects — cheaper than ``QuerySet`` when you
    only need a few fields (e.g. building a dropdown of ``(id, name)``
    pairs) or want plain, JSON-serializable dicts.
    """

    def __init__(self, queryset: QuerySet[Any], fields: tuple[str, ...], *, flat: bool, as_tuple: bool) -> None:
        self._queryset = queryset
        self._fields = fields
        self._flat = flat
        self._as_tuple = as_tuple
        self._result_cache: list[Any] | None = None

    def _columns_and_names(self) -> tuple[list[Any], list[str]]:
        model_class = self._queryset.model_class
        annotations = self._queryset._annotations  # pylint: disable=protected-access
        if self._fields:
            names = list(self._fields)
            columns = [annotations[name] if name in annotations else getattr(model_class, name) for name in names]
        else:
            columns = list(model_class.__table__.columns)
            names = [col.name for col in columns]
        return columns, names

    def _fetch_all(self) -> list[Any]:
        if self._result_cache is None:
            columns, names = self._columns_and_names()
            # Keep the model's table in FROM even when only annotations are selected.
            stmt = self._queryset._stmt.with_only_columns(*columns, maintain_column_froms=True)
            rows = self._queryset.session.execute(stmt).all()
            if self._as_tuple:
                if self._flat:
                    self._result_cache = [row[0] for row in rows]
                else:
                    self._result_cache = [tuple(row) for row in rows]
            else:
                self._result_cache = [dict(zip(names, row, strict=True)) for row in rows]
        return self._result_cache

    def __iter__(self):
        return iter(self._fetch_all())

    def __len__(self) -> int:
        return len(self._fetch_all())

    def __getitem__(self, key):
        return self._fetch_all()[key]

    def __repr__(self) -> str:
        return f"<ValuesQuerySet: {self._fetch_all()!r}>"


class Manager(Generic[T]):
    def __init__(self, model_class: type[T]) -> None:
        self.model_class = model_class

    @property
    def session(self):
        return get_current_session()

    def all(self) -> QuerySet[T]:
        """Return a QuerySet for all objects."""
        return QuerySet(self.model_class)

    def filter(self, *args: Any, **kwargs: Any) -> QuerySet[T]:
        """Return a QuerySet filtered by field conditions."""
        return self.all().filter(*args, **kwargs)

    def exclude(self, *args: Any, **kwargs: Any) -> QuerySet[T]:
        """Return a QuerySet excluding objects matching the given conditions."""
        return self.all().exclude(*args, **kwargs)

    def order_by(self, *fields: str) -> QuerySet[T]:
        """Return a QuerySet ordered by fields."""
        return self.all().order_by(*fields)

    def select_related(self, *fields: str) -> QuerySet[T]:
        """Return a QuerySet with related objects eager-loaded via JOIN."""
        return self.all().select_related(*fields)

    def prefetch_related(self, *fields: str) -> QuerySet[T]:
        """Return a QuerySet with related objects eager-loaded via a batched query."""
        return self.all().prefetch_related(*fields)

    def only(self, *fields: str) -> QuerySet[T]:
        """Return a QuerySet loading only these columns eagerly. See :meth:`QuerySet.only`."""
        return self.all().only(*fields)

    def defer(self, *fields: str) -> QuerySet[T]:
        """Return a QuerySet skipping these columns eagerly. See :meth:`QuerySet.defer`."""
        return self.all().defer(*fields)

    def values(self, *fields: str) -> ValuesQuerySet:
        """Return dicts of every object's fields. See :meth:`QuerySet.values`."""
        return self.all().values(*fields)

    def values_list(self, *fields: str, flat: bool = False) -> ValuesQuerySet:
        """Return tuples of every object's fields. See :meth:`QuerySet.values_list`."""
        return self.all().values_list(*fields, flat=flat)

    def annotate(self, **annotations: Any) -> QuerySet[T]:
        """Shortcut for ``all().annotate(...)``."""
        return self.all().annotate(**annotations)

    def aggregate(self, **aggregates: Any) -> dict[str, Any]:
        """Shortcut for ``all().aggregate(...)``."""
        return self.all().aggregate(**aggregates)

    def distinct(self) -> QuerySet[T]:
        """Shortcut for ``all().distinct()``."""
        return self.all().distinct()

    def none(self) -> QuerySet[T]:
        """An empty QuerySet."""
        return self.all().none()

    def in_bulk(self, id_list: Iterable[Any] | None = None, *, field_name: str = "pk") -> dict[Any, T]:
        """Shortcut for ``all().in_bulk(...)``."""
        return self.all().in_bulk(id_list, field_name=field_name)

    def latest(self, *fields: str) -> T:
        """Shortcut for ``all().latest(...)``."""
        return self.all().latest(*fields)

    def earliest(self, *fields: str) -> T:
        """Shortcut for ``all().earliest(...)``."""
        return self.all().earliest(*fields)

    def last(self) -> T | None:
        """Shortcut for ``all().last()``."""
        return self.all().last()

    def iterator(self, chunk_size: int = 2000) -> Iterator[T]:
        """Shortcut for ``all().iterator(...)``."""
        return self.all().iterator(chunk_size)

    def get(self, **kwargs: Any) -> T:
        """Get a single object. Raises DoesNotExist or MultipleObjectsReturned."""
        return self.all().get(**kwargs)

    def first(self) -> T | None:
        """Return the first object or None."""
        return self.all().first()

    def exists(self) -> bool:
        """Return True if any objects exist."""
        return self.all().exists()

    def count(self) -> int:
        """Return the count of all objects."""
        return self.all().count()

    def create(self, **kwargs: Any) -> T:
        """Create and flush a new object."""
        instance = self.model_class(**kwargs)
        self.session.add(instance)
        self.session.flush()
        return instance

    def get_or_create(self, defaults: dict[str, Any] | None = None, **kwargs: Any) -> tuple[T, bool]:
        """Look up an object matching ``kwargs``; create it if missing.

        ``defaults`` supplies extra fields used only when creating (not
        part of the lookup). Returns ``(object, created)`` — ``created``
        is ``True`` if a new row was inserted.

        Not race-safe under concurrent writers without a matching unique
        constraint: a row inserted concurrently, between the lookup and
        the create, can still raise an ``IntegrityError`` here — catch
        that and retry ``get()`` if you need to handle it.
        """
        try:
            return self.get(**kwargs), False
        except DoesNotExist:
            return self.create(**kwargs, **(defaults or {})), True

    def update_or_create(self, defaults: dict[str, Any] | None = None, **kwargs: Any) -> tuple[T, bool]:
        """Look up an object matching ``kwargs``; update it with
        ``defaults`` if found, else create it (with ``kwargs`` + ``defaults``).

        Returns ``(object, created)``. Same race-condition caveat as
        :meth:`get_or_create`.
        """
        defaults = defaults or {}
        try:
            instance = self.get(**kwargs)
            for key, value in defaults.items():
                setattr(instance, key, value)
            instance.save()
            return instance, False
        except DoesNotExist:
            return self.create(**kwargs, **defaults), True

    def update(self, **kwargs: Any) -> int:
        """Update every row of this model in a single UPDATE statement.

        Shorthand for ``.all().update(...)`` — see :meth:`QuerySet.update`.
        """
        return self.all().update(**kwargs)

    def delete(self) -> int:
        """Delete every row of this model in a single DELETE statement.

        Shorthand for ``.all().delete()`` — see :meth:`QuerySet.delete`.
        """
        return self.all().delete()

    def bulk_create(self, objects: list[T], batch_size: int | None = None) -> list[T]:
        """Insert many objects in as few round-trips as possible.

        Uses SQLAlchemy's own multi-row INSERT batching (``add_all`` +
        ``flush``) — far fewer round-trips than calling ``.save()`` in a
        loop (one INSERT per object) — while still populating
        auto-generated primary keys back onto each object afterward.

        ``batch_size`` splits ``objects`` into chunks of that size (bounds
        memory / a single statement's parameter count for very large
        lists); ``None`` (the default) flushes everything at once.
        """
        if not objects:
            return []
        chunks = (
            [objects] if not batch_size else [objects[i : i + batch_size] for i in range(0, len(objects), batch_size)]
        )
        for chunk in chunks:
            self.session.add_all(chunk)
            self.session.flush()
        return objects

    def bulk_update(self, objects: list[T], fields: list[str], batch_size: int | None = None) -> int:
        """Update specific fields on many existing objects in as few
        round-trips as possible.

        Unlike calling ``.save()`` per object (one UPDATE per object),
        this issues a single batched UPDATE per chunk, using SQLAlchemy's
        "ORM bulk UPDATE by primary key" — every object in ``objects``
        must already have a primary key set. ``fields`` lists which
        attributes to write, same shape as Django's ``bulk_update`` — same
        rationale as ``bulk_create``'s ``batch_size``.

        Returns the number of objects given (not rows actually matched —
        use plain ``QuerySet.update()`` if you need that).

        Only ``fields`` are written to the database. Any *other* attribute
        you've changed on these same objects in memory is discarded (each
        object is fully expired afterward) rather than silently persisted
        by some later, unrelated flush — call ``.save()`` on those
        separately if you need them written too.
        """
        from sqlalchemy import inspect as sa_inspect
        from sqlalchemy import update as sa_update

        if not objects:
            return 0
        pk_columns = list(sa_inspect(self.model_class).primary_key)
        if len(pk_columns) != 1:
            raise ValueError("bulk_update() requires a model with a single-column primary key.")
        pk_name = pk_columns[0].name

        chunks = (
            [objects] if not batch_size else [objects[i : i + batch_size] for i in range(0, len(objects), batch_size)]
        )
        stmt = sa_update(self.model_class)
        # no_autoflush: otherwise any *other* pending change on these (or
        # other) tracked objects would flush first via the normal
        # per-instance UPDATE path, silently writing more than `fields`
        # before our own statement even runs.
        with self.session.no_autoflush:
            for chunk in chunks:
                params = [{pk_name: getattr(obj, pk_name), **{f: getattr(obj, f) for f in fields}} for obj in chunk]
                self.session.execute(stmt, params)
                for obj in chunk:
                    self.session.expire(obj)
        return len(objects)
