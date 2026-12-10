# ADR 0015: Standalone ORM package and a wider query surface

## Status

Accepted. Partially implemented: the package split and the query features in the first list under "Accepted additions" are done. The rest of that list is not done yet.

Supersedes [ADR 0003](0003-thin-orm-with-sqlalchemy-escape-hatch.md).

## Context

ADR 0003 kept the ORM to a thin manager over SQLAlchemy and turned away `annotate()`, locking and similar features until an ADR superseded it. Two things have changed:

- **Standalone use.** The ORM should work without the rest of FastFrame, in scripts, workers and other web frameworks. To do that it can't import settings or FastAPI, and it has to be installable on its own.
- **Common needs fall short.** CRUD apps routinely need per-row counts ("authors with their number of books"), totals, row locking for read-modify-write, and model hooks. Sending each of these to raw SQLAlchemy pushes users out of the API for everyday work. It is no longer the rare advanced case ADR 0003 assumed.

ADR 0003's principle still holds: models are SQLAlchemy mapped classes, and SQLAlchemy stays one import away for anything the manager doesn't cover.

## Decision

### The ORM is its own distribution

- `fastframe-orm` (import `fastframe_orm`) lives in `packages/fastframe-orm/`. It depends on SQLAlchemy only, and it never imports `fastframe`. `tests/test_orm_standalone.py` enforces this.
- It is configured with `configure(url, ...)`, or by a provider that a framework registers. FastFrame registers one that reads project settings.
- `fast-frame` depends on `fastframe-orm` at the same version. `fastframe.models` is the same API, with settings already wired in.

### Accepted additions to the manager

Implemented:

- `aggregate()` and `annotate()`, with `Count`, `Sum`, `Avg`, `Min` and `Max`. These accept `distinct=` and `filter=Q(...)`.
- `annotate()` takes a relationship one hop away (`Count("books")`, `Max("books__pages")`) or an `F()` expression. Each annotation is a correlated subquery, not a `GROUP BY`, so annotated querysets keep working with `filter()`, `order_by()`, slicing, `values()`, `update()` and `delete()`.
- `distinct()`, `none()`, `in_bulk()`, `latest()` / `earliest()` (with `Meta.get_latest_by`), `last()`, `reverse()` and `iterator()`.

Accepted, not yet implemented:

- `select_for_update()` and `Model.refresh_from_db()`.
- `OneToOneField`, abstract models (`Meta.abstract`), and a default `__str__`.
- `pre_save` / `post_save` / `pre_delete` / `post_delete` hooks on the model.
- Explicit sessions (`.using(session)`), then an async API.

### Still not accepted

- Window functions.
- Subquery composition beyond what `annotate()` builds itself.
- `annotate()` across more than one relationship hop.
- `GROUP BY` through `values(...).annotate(...)`.
- `ManyToManyField(through=...)`.
- A FastFrame-branded `select()`.

Use SQLAlchemy for these. A new method outside the lists above still needs an ADR.

## Consequences

- **A bigger API.** It has to stay Django-shaped and small. Each method needs tests, and the SQL it generates has to work on SQLite, PostgreSQL and MySQL.
- **Annotation performance.** Correlated subqueries are simple and composable. On very large tables a `GROUP BY` join can be faster. The escape hatch covers that case.
- **Lockstep releases.** The two distributions are released together. A release builds both, and the publish workflow checks that the versions match.
- **Feature pages.** `docs/orm-features.md` lists what exists. This ADR, not that page, decides what belongs.
