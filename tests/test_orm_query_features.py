"""aggregate/annotate, distinct, none, in_bulk, latest/earliest, first/last,
reverse and iterator."""

from __future__ import annotations

from datetime import date

import pytest

from fastframe_orm import Avg, Count, DoesNotExist, F, Max, Min, Model, Q, Sum, fields, get_engine, session_scope
from fastframe_orm import config as orm_config


class QfWriter(Model):
    name = fields.CharField(max_length=50, unique=True)

    class Meta:
        db_table = "qf_writers"


class QfTag(Model):
    label = fields.CharField(max_length=30)

    class Meta:
        db_table = "qf_tags"


class QfBook(Model):
    title = fields.CharField(max_length=100)
    pages = fields.IntegerField(default=0)
    price = fields.IntegerField(default=0)
    copies = fields.IntegerField(default=1)
    published = fields.DateField(null=True)
    writer_id = fields.ForeignKey("QfWriter", related_name="books", null=True)
    tags = fields.ManyToManyField("QfTag", related_name="books")

    class Meta:
        db_table = "qf_books"
        get_latest_by = "published"


@pytest.fixture
def db():
    """In-memory database configured with configure(), as a standalone user would."""
    orm_config.configure("sqlite://")
    Model.metadata.create_all(
        get_engine(), tables=[QfWriter.__table__, QfTag.__table__, QfBook.__table__, QfBook.tags.property.secondary]
    )
    with session_scope() as session:
        le_guin = QfWriter.objects.create(name="Le Guin")
        herbert = QfWriter.objects.create(name="Herbert")
        QfWriter.objects.create(name="Nobody")
        scifi = QfTag.objects.create(label="scifi")
        classic = QfTag.objects.create(label="classic")
        books = [
            ("Earthsea", 183, 10, 2, date(1968, 1, 1), le_guin),
            ("Dispossessed", 387, 15, 1, date(1974, 1, 1), le_guin),
            ("Lathe", 184, 12, 3, date(1971, 1, 1), le_guin),
            ("Dune", 412, 20, 4, date(1965, 1, 1), herbert),
            ("Orphan", 50, 5, 1, None, None),
        ]
        created = {}
        for title, pages, price, copies, published, writer in books:
            created[title] = QfBook.objects.create(
                title=title,
                pages=pages,
                price=price,
                copies=copies,
                published=published,
                writer_id=writer.id if writer else None,
            )
        created["Dune"].tags.extend([scifi, classic])
        created["Dispossessed"].tags.append(scifi)
        session.flush()
    yield
    orm_config.reset()


# -- aggregate ---------------------------------------------------------------


def test_aggregate_over_all_rows(db):
    with session_scope():
        result = QfBook.objects.aggregate(
            n=Count(), pages=Sum("pages"), longest=Max("pages"), shortest=Min("pages"), avg=Avg("price")
        )
    assert result == {"n": 5, "pages": 1216, "longest": 412, "shortest": 50, "avg": 12.4}


def test_aggregate_honors_filters_and_slices(db):
    with session_scope():
        assert QfBook.objects.filter(writer__name="Le Guin").aggregate(n=Count(), pages=Sum("pages")) == {
            "n": 3,
            "pages": 754,
        }
        # The two longest books only.
        assert QfBook.objects.order_by("-pages")[:2].aggregate(pages=Sum("pages")) == {"pages": 799}


def test_aggregate_of_nothing(db):
    with session_scope():
        assert QfBook.objects.none().aggregate(n=Count(), pages=Sum("pages")) == {"n": 0, "pages": None}


def test_aggregate_distinct_and_filter(db):
    with session_scope():
        result = QfBook.objects.aggregate(
            writers=Count("writer_id", distinct=True),
            long_books=Count(filter=Q(pages__gt=300)),
            long_pages=Sum("pages", filter=Q(pages__gt=300)),
        )
    assert result == {"writers": 2, "long_books": 2, "long_pages": 799}


def test_aggregate_rejects_bad_input(db):
    with session_scope():
        with pytest.raises(TypeError):
            QfBook.objects.aggregate()
        with pytest.raises(TypeError):
            QfBook.objects.aggregate(n=5)
        with pytest.raises(ValueError, match="annotate"):
            QfWriter.objects.aggregate(n=Sum("books__pages"))
        with pytest.raises(ValueError, match="no column"):
            QfBook.objects.aggregate(n=Sum("nope"))
        with pytest.raises(TypeError):
            Sum()


# -- annotate ----------------------------------------------------------------


def test_annotate_counts_related_rows(db):
    with session_scope():
        writers = QfWriter.objects.annotate(n=Count("books")).order_by("name")
        assert [(w.name, w.n) for w in writers] == [("Herbert", 1), ("Le Guin", 3), ("Nobody", 0)]


def test_annotate_aggregates_related_fields(db):
    with session_scope():
        writers = QfWriter.objects.annotate(
            longest=Max("books__pages"),
            pages=Sum("books__pages"),
            long_ones=Count("books", filter=Q(pages__gt=185)),
        ).order_by("name")
        assert [(w.name, w.longest, w.pages, w.long_ones) for w in writers] == [
            ("Herbert", 412, 412, 1),
            ("Le Guin", 387, 754, 1),
            ("Nobody", None, None, 0),
        ]


def test_annotate_many_to_many(db):
    with session_scope():
        books = QfBook.objects.annotate(n_tags=Count("tags"), scifi=Count("tags", filter=Q(label="scifi")))
        counts = {b.title: (b.n_tags, b.scifi) for b in books}
    assert counts["Dune"] == (2, 1)
    assert counts["Dispossessed"] == (1, 1)
    assert counts["Earthsea"] == (0, 0)

    with session_scope():
        tags = QfTag.objects.annotate(n=Count("books"), pages=Sum("books__pages")).order_by("label")
        assert [(t.label, t.n, t.pages) for t in tags] == [("classic", 1, 412), ("scifi", 2, 799)]


def test_annotation_in_filter_order_slice_and_values(db):
    with session_scope():
        prolific = QfWriter.objects.annotate(n=Count("books")).filter(n__gte=1).order_by("-n")
        assert [w.name for w in prolific] == ["Le Guin", "Herbert"]
        assert prolific.count() == 2
        assert prolific[0].n == 3
        assert list(prolific.values("name", "n")) == [{"name": "Le Guin", "n": 3}, {"name": "Herbert", "n": 1}]
        assert list(prolific.values_list("n", flat=True)) == [3, 1]
        assert QfWriter.objects.annotate(n=Count("books")).exclude(n=0).count() == 2
        assert QfWriter.objects.annotate(n=Count("books")).first().n == 3  # Le Guin has the lowest id


def test_annotate_f_expression(db):
    with session_scope():
        books = QfBook.objects.annotate(stock_value=F("price") * F("copies")).order_by("-stock_value")
        assert [(b.title, b.stock_value) for b in books][:2] == [("Dune", 80), ("Lathe", 36)]
        assert QfBook.objects.annotate(v=F("price") * F("copies")).filter(v__lt=10).count() == 1


def test_annotated_queryset_update_and_delete(db):
    with session_scope():
        idle = QfWriter.objects.annotate(n=Count("books")).filter(n=0)
        assert idle.delete() == 1
        assert QfWriter.objects.count() == 2


def test_annotate_rejects_bad_input(db):
    with session_scope():
        with pytest.raises(ValueError, match="clashes"):
            QfWriter.objects.annotate(name=Count("books"))
        with pytest.raises(ValueError, match="relationship"):
            QfBook.objects.annotate(n=Count("pages"))
        with pytest.raises(ValueError, match="needs a field"):
            QfWriter.objects.annotate(n=Sum("books"))
        with pytest.raises(ValueError, match="one relationship"):
            QfWriter.objects.annotate(n=Count("books__tags__label"))
        with pytest.raises(TypeError):
            QfWriter.objects.annotate(n=1)
        with pytest.raises(ValueError, match="Unknown lookup"):
            QfWriter.objects.annotate(n=Count("books")).filter(n__nope=1)


# -- distinct / none ----------------------------------------------------------


def test_distinct(db):
    with session_scope():
        writer_ids = list(QfBook.objects.order_by().distinct().values_list("writer_id", flat=True))
        assert len(writer_ids) == len(set(writer_ids)) == 3


def test_none_matches_nothing_and_stays_empty(db):
    with session_scope():
        empty = QfBook.objects.none()
        assert list(empty) == []
        assert empty.count() == 0
        assert not empty.exists()
        assert list(empty.filter(pages__gt=0)) == []
        assert empty.first() is None
        assert empty.update(pages=1) == 0
        assert empty.delete() == 0
        assert QfBook.objects.count() == 5


# -- in_bulk ----------------------------------------------------------------


def test_in_bulk(db):
    with session_scope():
        ids = list(QfBook.objects.order_by("pk").values_list("id", flat=True))
        found = QfBook.objects.in_bulk([ids[0], ids[2], 9999, ids[0]])
        assert set(found) == {ids[0], ids[2]}
        assert found[ids[0]].title == "Earthsea"
        assert QfBook.objects.in_bulk([]) == {}
        assert set(QfBook.objects.filter(pages__gt=300).in_bulk()) == {ids[1], ids[3]}
        by_name = QfWriter.objects.in_bulk(["Herbert"], field_name="name")
        assert list(by_name) == ["Herbert"]
        with pytest.raises(ValueError, match="unique"):
            QfBook.objects.in_bulk(["Dune"], field_name="title")


def test_in_bulk_batches_large_lists(db, monkeypatch):
    from fastframe_orm import manager

    monkeypatch.setattr(manager, "IN_BULK_BATCH", 2)
    with session_scope():
        ids = list(QfBook.objects.values_list("id", flat=True))
        assert set(QfBook.objects.in_bulk(ids)) == set(ids)


# -- latest / earliest / first / last / reverse -------------------------------


def test_latest_and_earliest(db):
    with session_scope():
        assert QfBook.objects.filter(published__isnull=False).latest().title == "Dispossessed"
        assert QfBook.objects.filter(published__isnull=False).earliest().title == "Dune"
        assert QfBook.objects.latest("pages").title == "Dune"
        assert QfBook.objects.earliest("pages").title == "Orphan"
        assert QfBook.objects.earliest("-pages").title == "Dune"
        with pytest.raises(DoesNotExist):
            QfBook.objects.none().latest()
        with pytest.raises(ValueError, match="get_latest_by"):
            QfWriter.objects.latest()


def test_first_last_reverse(db):
    with session_scope():
        assert QfBook.objects.first().title == "Earthsea"  # unordered: by primary key
        assert QfBook.objects.last().title == "Orphan"
        by_pages = QfBook.objects.order_by("pages", "title")
        assert by_pages.first().title == "Orphan"
        assert by_pages.last().title == "Dune"
        assert [b.title for b in by_pages.reverse()][:2] == ["Dune", "Dispossessed"]
        assert [b.title for b in by_pages.reverse().reverse()][:2] == ["Orphan", "Earthsea"]
        assert QfBook.objects.none().last() is None


# -- iterator ---------------------------------------------------------------


def test_iterator_streams_without_caching(db):
    with session_scope():
        qs = QfBook.objects.order_by("title")
        titles = [b.title for b in qs.iterator(chunk_size=2)]
        assert titles == ["Dispossessed", "Dune", "Earthsea", "Lathe", "Orphan"]
        assert qs._result_cache is None  # pylint: disable=protected-access
        counted = {w.name: w.n for w in QfWriter.objects.annotate(n=Count("books")).iterator(chunk_size=1)}
        assert counted == {"Le Guin": 3, "Herbert": 1, "Nobody": 0}
        with pytest.raises(ValueError):
            next(qs.iterator(chunk_size=0))
