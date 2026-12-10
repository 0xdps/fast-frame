# Adding Admin to Your FastFrame Application

This guide shows you how to add the FastFrame admin interface to your application.

## Quick Start

### 1. Define Your Models

Create models in your app modules (Django-style structure recommended):

```python
# myapp/models.py
from fastframe.models import Model, fields


class Article(Model):
    title = fields.CharField(max_length=200)
    content = fields.TextField()
    published = fields.BooleanField(default=False)

    class Meta:
        db_table = "articles"
        verbose_name = "Article"
        verbose_name_plural = "Articles"
        app_label = "myapp"
```

### 2. Configure Admin Classes

Create admin configuration in a separate file:

```python
# myapp/admin.py
from fastframe.admin import ModelAdmin, admin_site
from .models import Article


class ArticleAdmin(ModelAdmin):
    list_display = ["title", "published"]
    search_fields = ["title", "content"]
    list_filter = ["published"]
    list_per_page = 25


# Register your models
admin_site.register(Article, ArticleAdmin)
```

### 3. Include Admin in Your App

If your project uses `get_asgi_application()`/`create_app()` (the default
for projects created with `fastframe startproject`), this is all you
need — add `"fastframe.admin"` to `INSTALLED_APPS`:

```python
# config/settings.py
INSTALLED_APPS = [
    "fastframe.contrib.auth",  # required: admin login uses the User model
    "fastframe.admin",
    "fastframe.docs",  # optional: /docs, /redoc, /openapi.json
    "myapp",
]
```

That's it. Visit `http://localhost:8000/admin/`. Nothing about the admin
is imported or mounted unless this app is listed — the same as any other
`INSTALLED_APPS` entry (see [app-contract.md](app-contract.md)). Swagger
is the same kind of switch: leave `"fastframe.docs"` out and `/docs` is
not mounted.

If you're building your own `FastAPI()` app by hand instead (not going
through either factory — see `examples/blog_app`), choose one or more of
the manual deployment options below.

## Manual deployment options

The admin UI is React-only (there is no server-rendered admin) — FastFrame
gives you two ways to serve it:

### Option 1: REST API Only (Recommended)

Use the REST API with the React admin frontend (separate dev server or built):

```python
# app.py
from fastapi import FastAPI
from fastframe.admin import get_admin_api_router
from fastframe.core.bootstrap import bootstrap

bootstrap()

# Import your admin modules to register models
from myapp import admin  # noqa: E402, F401

app = FastAPI()

# Include the REST API at /api/admin/
app.include_router(get_admin_api_router())
```

**Development**: Run the React admin dev server separately:

```bash
cd admin-ui
npm install
npm run dev
```

Visit http://localhost:5173

**Production**: Build and serve the React admin from your FastAPI app:

```bash
cd admin-ui
npm run build
```

```python
# app.py (add this)
from fastapi.staticfiles import StaticFiles
from pathlib import Path

admin_ui_dist = Path(__file__).parent / "admin-ui" / "dist"
if admin_ui_dist.exists():
    app.mount("/admin", StaticFiles(directory=admin_ui_dist, html=True), name="admin")
```

Visit http://localhost:8000/admin

Or use `get_admin_router()` directly — it serves the same pre-built React
bundle FastFrame ships with (no separate build step needed):

```python
from fastframe.admin import get_admin_api_router, get_admin_router

# React admin UI at /admin/ (serves the bundled build, or admin-ui/dist
# if ADMIN_MODE = "custom")
app.include_router(get_admin_router())

# REST API at /api/admin/
app.include_router(get_admin_api_router())
```

### Option 2: No Admin

Simply don't include any admin routers. Your models and business logic work fine without the admin.

## Project Structure

Recommended Django-like structure:

```
myproject/
├── app.py                 # FastAPI app
├── config/
│   └── settings.py       # Database and settings
├── myapp/
│   ├── __init__.py
│   ├── models.py         # Models
│   └── admin.py          # Admin configuration
└── admin-ui/             # React admin (optional)
    ├── src/
    ├── package.json
    └── vite.config.ts
```

## Admin Customization

### ModelAdmin Options

```python
class ArticleAdmin(ModelAdmin):
    list_display = ["title", "author", "published"]
    search_fields = ["title", "author__name"]
    list_filter = ["published", "status"]
    list_per_page = 25
    show_in_navigation = True
    fields = ["title", "content", "published"]
    readonly_fields = ["created_at"]

    has_add_permission = True
    has_change_permission = True
    has_delete_permission = True
    has_view_permission = True

    def get_queryset(self, request):
        return super().get_queryset(request).filter(published=True)

    def get_search_results(self, qs, search_term):
        return qs.filter(title__icontains=search_term)

    def get_ordering(self):
        return ["-created_at", "title"]
```

The list page shows `list_display` as columns. `search_fields` match with
`icontains`. A name can follow a relationship, such as `"author__name"`.

`list_filter` adds one control per field. A field with choices, a boolean,
or a foreign key is a menu. Any other field matches the value you type,
exactly. The list API also accepts those names as query parameters, for
example `GET /api/admin/article?status=draft`.

Filters are an allow-list. The list API accepts only names in
`list_filter`, plus `filter_fields` for API-only filters that get no control
on the list page (the audit log uses it for `object_id`). Only plain field
names are accepted: no relationship paths such as `author__name` and no
`__lookup` suffixes; each name is expanded server-side by field type (text
matches as a substring, numbers and dates take `from,to` ranges, choices
take several values). Any other query parameter gets `400` with the allowed
names. Write-only fields such as `password` are never filterable or
sortable, even if listed.

`list_per_page` defaults to 25.

`show_in_navigation = False` leaves the model out of the sidebar. It stays
registered, and a user who can view it can still open its URL. The audit
log uses this. Overview still links to that log when the current user can
view it.

`fields` lists the form fields. `exclude` lists the ones to leave out. Set
one of them, not both. `readonly_fields` stay on the form, and a create or
update that tries to change them is rejected.

### Field Options for Admin

```python
class Article(Model):
    # Exclude from admin responses (e.g., passwords)
    password = fields.CharField(max_length=255, write_only=True)

    # Read-only in forms
    created_at = fields.DateTimeField(auto_now_add=True)  # Auto read-only

    # Help text for forms
    title = fields.CharField(max_length=200, help_text="Article headline")

    # Choices appear as dropdowns
    status = fields.CharField(max_length=20, choices=[("draft", "Draft"), ("published", "Published")])
```

## Example: Blog App

See `examples/blog_app/` for a complete working example with:
- Multiple apps (`users/`, `blog/`)
- Models with relationships
- Custom admin classes
- React admin UI
- Both deployment options demonstrated

## CORS for Development

If running the React admin dev server separately, add CORS:

```python
from fastapi.middleware.cors import CORSMiddleware

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
```

## Next Steps

1. **React Admin UI**: Copy `examples/blog_app/admin-ui/` to your project and customize the theme
2. **Authentication**: Login is always required (no setting disables it) — see [docs/ADMIN_SECURITY_WARNING.md](ADMIN_SECURITY_WARNING.md) for how it works and its current limits (no fine-grained permissions yet)
3. **Actions**: Add bulk actions and custom endpoints
4. **Customization**: Override React admin components for your brand
