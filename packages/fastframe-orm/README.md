# fastframe-orm

Django-style models and querysets on SQLAlchemy 2.

`fastframe-orm` is the ORM behind [FastFrame](https://github.com/0xdps/fast-frame),
packaged on its own. It depends only on SQLAlchemy. It doesn't need FastFrame,
FastAPI or a settings module, so you can use it in a script, a worker, or
alongside another web framework.

```bash
pip install fastframe-orm
```

## Quick start

```python
from fastframe_orm import Model, Q, configure, fields, get_engine, session_scope

configure("sqlite:///library.db")  # any SQLAlchemy URL


class Author(Model):
    name = fields.CharField(max_length=100, unique=True)

    class Meta:
        db_table = "authors"


class Book(Model):
    title = fields.CharField(max_length=200)
    pages = fields.IntegerField(default=0)
    author_id = fields.ForeignKey(Author, on_delete="CASCADE", related_name="books")  # also gives book.author

    class Meta:
        db_table = "books"
        ordering = ["title"]


Model.metadata.create_all(get_engine())

with session_scope():  # commits on success, rolls back on error
    le_guin = Author.objects.create(name="Ursula K. Le Guin")
    Book.objects.create(title="The Dispossessed", pages=387, author_id=le_guin.id)
    Book.objects.create(title="A Wizard of Earthsea", pages=183, author_id=le_guin.id)

with session_scope():
    long_or_wizard = Book.objects.filter(Q(pages__gt=300) | Q(title__icontains="wizard"))
    for book in long_or_wizard.select_related("author"):
        print(book.title, "by", book.author.name)
```

## Configuration

```python
configure(
    url,  # required: a SQLAlchemy database URL
    default_auto_field="AutoField",  # or "BigAutoField", "UUIDField"
    uuid_generation="python",  # or "database"
    engine_options={"echo": True},  # passed to sqlalchemy.create_engine
)
```

- **When to call it:** call `configure()` once at startup, before opening a session. To change `default_auto_field`, call it before importing your models.
- **Calling it again:** replaces the configuration and disposes of the engine.
- **Errors:** invalid values raise `ConfigurationError`, and so does opening a session when nothing is configured.

Frameworks can supply configuration with `fastframe_orm.config.set_config_provider()`. An explicit `configure()` always takes precedence. FastFrame uses this to read its settings.

## Sessions

The ORM keeps the current session in a context variable, so `Model.objects`
needs no session argument:

- `session_scope()`: opens a session, commits on success and rolls back on an exception.
- `atomic()`: an all-or-nothing block inside the current session (a savepoint).
- `get_current_session()`: the plain SQLAlchemy `Session`, for anything the ORM doesn't cover.

Instances expire when their session commits. Read what you need inside the
`with` block.

## What's included

- **Fields:** `CharField`, `TextField`, `IntegerField`, `BigIntegerField`,
  `FloatField`, `DecimalField`, `BooleanField`, `DateField`, `DateTimeField`,
  `UUIDField`, `EmailField`, `URLField`, `JSONField`, `ForeignKey` and
  `ManyToManyField`. Fields accept `null`, `blank`, `default`, `unique`, `db_index` and
  `choices`.
- **`Meta` options:** `db_table`, `ordering`, `indexes`, `unique_together`.
- **QuerySets:** `filter`, `exclude`, `get`, `order_by`, slicing (as SQL
  `LIMIT`/`OFFSET`), and `count`/`exists`/`first`/`last`. Also field lookups
  (`__gt`, `__in`, `__icontains`, ...) and filtering across relationships.
- **Expressions:** `Q` objects for AND/OR/NOT, and `F` expressions for
  column comparisons and atomic increments.
- **Loading related rows:** `select_related` and `prefetch_related`.
- **Partial loading:** `values`, `values_list`, `only` and `defer`.
- **Aggregation:** `aggregate()` and `annotate()` with `Count`, `Sum`, `Avg`,
  `Min` and `Max` (`Author.objects.annotate(n=Count("books"))`).
- **More helpers:** `distinct`, `none`, `in_bulk`, `latest`/`earliest`,
  `last`, `reverse` and `iterator`.
- **Bulk operations:** `bulk_create`, `bulk_update`, queryset `update` and
  `delete`, `get_or_create` and `update_or_create`.

Everything is plain SQLAlchemy underneath. `Model.metadata` and
`Model.__table__` work with Alembic, and `get_current_session()` gives
you the full SQLAlchemy API.

Full documentation: <https://fast-frame.readthedocs.io/> (see "Queries").

## License

MIT
