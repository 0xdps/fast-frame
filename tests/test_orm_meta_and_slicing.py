"""Meta options that used to be accepted and ignored (ordering, indexes,
unique_together, db_index) now take effect, and slicing runs in SQL."""

from __future__ import annotations

from contextlib import contextmanager

import pytest
from sqlalchemy.exc import IntegrityError

from fastframe.models import Index, Model, QuerySet, fields
from fastframe_orm.options import MAX_NAME_LENGTH, constraint_name
from fastframe_orm.session import session_scope


class Shelf(Model):
    label = fields.CharField(max_length=50)

    class Meta:
        db_table = "ms_shelves"


class Volume(Model):
    title = fields.CharField(max_length=100)
    year = fields.IntegerField(db_index=True)
    isbn = fields.CharField(max_length=20, unique=True, db_index=True)
    shelf_id = fields.ForeignKey("Shelf", related_name="volumes")
    position = fields.IntegerField(default=0)

    class Meta:
        db_table = "ms_volumes"
        ordering = ["-year", "title"]
        unique_together = ("shelf_id", "position")
        indexes = [Index(fields=["title", "-year"]), ("shelf_id", "year"), {"fields": ["position"], "name": "vol_pos"}]


@pytest.fixture
def db(miniproject_env):
    from fastframe_orm.engine import get_engine

    Model.metadata.create_all(bind=get_engine(), tables=[Shelf.__table__, Volume.__table__])
    with session_scope():
        Volume.objects.all().delete()
        Shelf.objects.all().delete()
        shelf = Shelf.objects.create(label="A")
        for position, (title, year) in enumerate([("b", 2001), ("a", 2001), ("c", 1999), ("d", 2010)]):
            Volume.objects.create(title=title, year=year, isbn=f"isbn-{title}", shelf_id=shelf.id, position=position)
        shelf_id = shelf.id
    return shelf_id


@contextmanager
def _statements():
    from sqlalchemy import event

    from fastframe_orm.engine import get_engine

    seen: list[str] = []

    def record(conn, cursor, statement, *args):
        seen.append(statement)

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", record)


# --- indexes and constraints ---------------------------------------------


def _indexes() -> dict[str, tuple[tuple[str, ...], bool]]:
    return {ix.name: (tuple(c.name for c in ix.columns), bool(ix.unique)) for ix in Volume.__table__.indexes}


def test_db_index_and_foreign_keys_are_indexed():
    indexes = _indexes()
    assert indexes["ix_ms_volumes_year"] == (("year",), False)
    assert indexes["ix_ms_volumes_shelf_id"] == (("shelf_id",), False)
    # unique=True already makes an index; no duplicate for db_index on top.
    assert not [name for name, (cols, _) in indexes.items() if cols == ("isbn",)]


def test_meta_indexes_become_real_indexes():
    indexes = _indexes()
    assert indexes["ix_ms_volumes_title_year"] == (("title", "year"), False)
    assert indexes["ix_ms_volumes_shelf_id_year"] == (("shelf_id", "year"), False)
    assert indexes["vol_pos"] == (("position",), False)


def test_indexes_exist_in_the_database(db):
    from sqlalchemy import inspect

    from fastframe_orm.engine import get_engine

    names = {ix["name"] for ix in inspect(get_engine()).get_indexes("ms_volumes")}
    assert {"ix_ms_volumes_year", "ix_ms_volumes_title_year", "ix_ms_volumes_shelf_id_year"} <= names


def test_unique_together_is_enforced(db):
    with pytest.raises(IntegrityError):
        with session_scope():
            Volume.objects.create(title="dup", year=1, isbn="isbn-dup", shelf_id=db, position=0)


def test_unique_index_option():
    class Tagged(Model):
        slug = fields.CharField(max_length=20)

        class Meta:
            db_table = "ms_tagged"
            indexes = [Index(fields=["slug"], unique=True, name="tagged_slug_uniq")]

    (index,) = Tagged.__table__.indexes
    assert (index.name, index.unique) == ("tagged_slug_uniq", True)


def test_unknown_field_in_meta_is_an_error():
    with pytest.raises(ValueError, match="unknown field"):

        class Broken(Model):  # pylint: disable=unused-variable
            name = fields.CharField(max_length=10)

            class Meta:
                db_table = "ms_broken"
                unique_together = [("name", "nope")]


def test_long_constraint_names_are_shortened_deterministically():
    name = constraint_name("ix", "a_really_long_table_name_for_testing", ["first_column", "second_column", "third"])
    assert len(name) <= MAX_NAME_LENGTH
    assert name == constraint_name(
        "ix", "a_really_long_table_name_for_testing", ["first_column", "second_column", "third"]
    )


# --- ordering -------------------------------------------------------------


def test_meta_ordering_is_the_default(db):
    with session_scope():
        assert [v.title for v in Volume.objects.all()] == ["d", "a", "b", "c"]
        assert Volume.objects.filter(year=2001).first().title == "a"


def test_order_by_replaces_meta_ordering(db):
    with session_scope():
        assert [v.title for v in Volume.objects.order_by("title")] == ["a", "b", "c", "d"]
        assert [v.title for v in Volume.objects.order_by("title").order_by("-position")] == ["d", "c", "a", "b"]


def test_order_by_without_fields_clears_ordering(db):
    with _statements() as seen, session_scope():
        list(Volume.objects.order_by())
    assert "ORDER BY" not in seen[-1]


def test_unknown_order_field_is_an_error():
    with pytest.raises(AttributeError, match="no field 'nope'"):
        Volume.objects.order_by("nope")


# --- slicing --------------------------------------------------------------


def test_index_runs_one_limited_query(db):
    with session_scope():
        with _statements() as seen:
            second = Volume.objects.all()[1]
        assert second.title == "a"
        assert len(seen) == 1 and "LIMIT" in seen[0] and "OFFSET" in seen[0]


def test_slice_is_a_lazy_limited_queryset(db):
    with session_scope():
        with _statements() as seen:
            page = Volume.objects.all()[1:3]
            assert isinstance(page, QuerySet)
            assert seen == []
            assert [v.title for v in page] == ["a", "b"]
        assert len(seen) == 1 and "LIMIT" in seen[0]
        assert [v.title for v in Volume.objects.all()[2:]] == ["b", "c"]
        assert list(Volume.objects.all()[10:20]) == []


def test_slicing_edge_cases(db):
    with session_scope():
        with pytest.raises(IndexError):
            Volume.objects.all()[99]  # pylint: disable=expression-not-assigned
        with pytest.raises(ValueError, match="Negative"):
            Volume.objects.all()[-1]  # pylint: disable=expression-not-assigned
        with pytest.raises(TypeError):
            Volume.objects.all()["a"]  # pylint: disable=expression-not-assigned
        assert [v.title for v in Volume.objects.all()[::2]] == ["d", "b"]  # step: sliced in Python
        assert [v.title for v in Volume.objects.all()[1:3][1:]] == ["b"]  # slice of a slice
        evaluated = Volume.objects.all()
        list(evaluated)
        assert evaluated[0].title == "d"  # served from the cache
