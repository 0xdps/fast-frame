# Settings

Project settings are a Python module named by `FASTFRAME_SETTINGS_MODULE`
(default in generated projects: `config.settings`). Uppercase names override
`fastframe.conf.global_settings`.

Read them with:

```python
from fastframe.conf import settings

settings.ADMIN_API_PREFIX
```

`bootstrap()` and `get_asgi_application()` reload this object after the
environment variable is set.

## Enabling admin, auth, the REST API, health, and background jobs

These ship inside `fastframe` but are **opt-in apps**, not
always-on settings flags — add their dotted path to `INSTALLED_APPS` to
turn each on (and nothing more is needed; `get_asgi_application()` mounts
their routers automatically for whatever's installed):

```python
INSTALLED_APPS = [
    "fastframe.health",  # GET /health
    "fastframe.contrib.auth",  # User/Group models + general session auth
    "fastframe.admin",  # admin UI + API (requires the line above)
    "fastframe.api",  # token-authenticated generic REST API
    "fastframe.tasks",  # Celery worker; needs pip install "fast-frame[tasks]"
    "myapp",
]
```

A freshly generated project's `INSTALLED_APPS` includes
`"fastframe.health"` by default (so `GET /health` works immediately) and
none of the others — add what you want. The settings below configure an
*already-installed* app; they don't turn it on by themselves.

## Background jobs

Off unless `"fastframe.tasks"` is in `INSTALLED_APPS`. Install Celery with
`pip install "fast-frame[tasks]"`. Tasks are Celery's `@shared_task`. See
[tasks.md](tasks.md).

| Setting | Default | Meaning |
| --- | --- | --- |
| `CELERY_BROKER_URL` | `"redis://localhost:6379/0"` | Broker URL. Redis is the documented default. |
| `CELERY_RESULT_BACKEND` | `None` | Optional Celery result backend. |
| `CELERY_TASK_ALWAYS_EAGER` | `False` | When `True`, `.delay()` runs the task in-process. Tests use this. |
| `CELERY_BEAT_SCHEDULE` | `{}` | Periodic tasks. Beat enqueues them. A worker runs them. |

`python manage.py work` starts a worker. `python manage.py beat` starts Beat. Run one Beat process. `python manage.py showtasks` lists the schedule and the registered tasks.

## Health check

| Setting | Default | Meaning |
| --- | --- | --- |
| `HEALTH_PATH` | `"/health"` | URL path for the health-check endpoint. |
| `HEALTH_CHECK` | `None` | A dotted path (`"module.callable"`) or callable returning a JSON-serializable body. `None` uses the built-in `{"status": "ok"}`. |

Overriding `HEALTH_CHECK` replaces the entire response body — point it at
your own function (e.g. one that also reports a DB ping) and it wins over
the default.

## Admin

| Setting | Default | Meaning |
| --- | --- | --- |
| `ENABLE_ADMIN_DOCS` | `True` | Include admin API operations in the OpenAPI schema. |
| `ADMIN_MODE` | `"static"` | `"static"` serves the compiled React UI shipped with FastFrame. `"custom"` serves `admin-ui/dist` (built via `manage.py startadmin`). The admin UI is React-only — there is no server-rendered mode. |
| `ADMIN_PREFIX` | `"/admin"` | UI URL prefix. |
| `ADMIN_API_PREFIX` | `"/api/admin"` | REST API prefix. |
| `ADMIN_SITE_TITLE` | `"FastFrame Admin"` | Browser tab title, login page heading, and the small line under the sidebar brand. The admin UI reads this from `GET /api/admin/schema`. |
| `ADMIN_SITE_HEADER` | `"Administration"` | Sidebar brand. The admin UI reads this from the same schema response. |

Admin authentication is always required — there is no setting to disable
it. See [ADMIN_SECURITY_WARNING.md](ADMIN_SECURITY_WARNING.md). Per-model
permission enforcement (`ModelAdmin.enforce_permissions`) is opt-in — see
[permissions.md](permissions.md).

## REST API

Token-authenticated CRUD over the same models registered with
`admin_site` — see [rest-api.md](rest-api.md).

| Setting | Default | Meaning |
| --- | --- | --- |
| `ENABLE_REST_API_DOCS` | `True` | Include REST API operations in the OpenAPI schema. |
| `API_PREFIX` | `"/api/v1"` | CRUD API prefix (token auth lives at `/api/auth/token` regardless). |
| `API_TOKEN_DEFAULT_EXPIRY_DAYS` | `None` | Default lifetime for new tokens, in days. `None` = tokens never expire unless `expires_in_days` (or the `expiresInDays` field on `POST /api/auth/token`) is passed explicitly. |

## General-purpose auth API

Session-cookie login for any app route, independent of `can_access_admin`
— shares the same cookie as the admin. See
[auth.md](auth.md#general-purpose-session-auth-outside-admin).

| Setting | Default | Meaning |
| --- | --- | --- |
| `PASSWORD_MIN_LENGTH` | `8` | Minimum length enforced by `User.set_password()` (skip with `validate=False`). |
| `PASSWORD_HASH_ITERATIONS` | `600_000` | PBKDF2-HMAC-SHA256 rounds for new hashes. Raising it is safe; hashes are upgraded at next login. |

## Rate limiting

In-memory, single-process sliding-window limiter applied to
`/api/admin/login`, `/api/auth/login`, and `/api/auth/token`. Not shared
across processes/instances — meant to blunt naive brute-forcing, not as a
distributed production rate limiter (front a multi-instance deployment
with a real backend, e.g. Redis, behind a load balancer, for that).

| Setting | Default | Meaning |
| --- | --- | --- |
| `RATE_LIMIT_LOGIN_ENABLED` | `True` | Set `False` to disable entirely. |
| `RATE_LIMIT_LOGIN_MAX_ATTEMPTS` | `5` | Failed attempts allowed per window before lockout. |
| `RATE_LIMIT_LOGIN_WINDOW_SECONDS` | `60` | Sliding window length. |
| `RATE_LIMIT_LOGIN_LOCKOUT_SECONDS` | `300` | How long a bucket stays locked out after hitting the max. |
| `RATE_LIMIT_LOGIN_IP_MAX_ATTEMPTS` | `30` | Failed attempts per window from one client IP, across all usernames. |
| `RATE_LIMIT_LOGIN_USERNAME_MAX_ATTEMPTS` | `20` | Failed attempts per window on one username, across all IPs. |
| `RATE_LIMIT_MAX_KEYS` | `10_000` | Buckets kept in memory per bucket type; expired, then least recently used, are dropped first. |

Locked-out requests get `429` with a `Retry-After` header. A successful
login clears the username + client IP bucket and isn't counted against
the IP or username limits. Details:
[ADMIN_SECURITY_WARNING.md](ADMIN_SECURITY_WARNING.md#rate-limiting).

## CSRF

| Setting | Default | Meaning |
| --- | --- | --- |
| `CSRF_PROTECTION` | `True` | Reject unsafe cross-origin browser requests (`Sec-Fetch-Site`/`Origin` check). |
| `CSRF_TRUSTED_ORIGINS` | `[]` | Origins allowed anyway, e.g. `["https://app.example.com"]`. Explicit `CORS_ALLOWED_ORIGINS` entries are trusted too. |

Details: [ADMIN_SECURITY_WARNING.md](ADMIN_SECURITY_WARNING.md#csrf-protection).

## CORS and security headers

| Setting | Default | Meaning |
| --- | --- | --- |
| `CORS_ALLOWED_ORIGINS` | `[]` | Empty = CORS disabled entirely (no headers added). Non-empty enables Starlette's `CORSMiddleware` with these origins. |
| `CORS_ALLOW_CREDENTIALS` | `False` | Passed through to `CORSMiddleware`. |
| `CORS_ALLOW_METHODS` | `["*"]` | Passed through to `CORSMiddleware`. |
| `CORS_ALLOW_HEADERS` | `["*"]` | Passed through to `CORSMiddleware`. |
| `SECURE_HEADERS` | `True` | Adds `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy` on every response; adds `Strict-Transport-Security` too, but only when `DEBUG = False`. |
| `MIDDLEWARE` | `[]` | Dotted paths (`"module.ClassName"`) to your own Starlette-compatible middleware, applied in list order. Added before the built-in CORS/security-headers middleware, so those two end up wrapping your custom middleware (CORS outermost). |

## Docs

| App | What it mounts |
| --- | --- |
| `fastframe.docs` | FastAPI's `/docs`, `/redoc`, and `/openapi.json` |

Not installed means those routes do not exist. There is no
`ENABLE_OPENAPI` setting. The schema title is `APP_NAME`, or
`"FastFrame API"` when that is unset.

`ENABLE_ADMIN_DOCS` and `ENABLE_REST_API_DOCS` only matter once
`fastframe.docs` is installed. They choose whether those batteries
appear in the schema. They do not create `/docs` by themselves.

## Auth and primary keys

| Setting | Default |
| --- | --- |
| `AUTH_USER_MODEL` | `"auth.User"` |
| `DEFAULT_AUTO_FIELD` | `"AutoField"` |
| `UUID_GENERATION` | `"python"` |

Details: [auth.md](auth.md).

## Sessions

| Setting | Default | Meaning |
| --- | --- | --- |
| `SESSION_COOKIE_AGE` | `1209600` (14 days) | Lifetime of a sign-in session, in seconds. |

Sessions are stored server-side in `auth_sessions`; see
[auth.md](auth.md#sessions).

## Database and apps

| Setting | Default |
| --- | --- |
| `DATABASE_URL` | `"sqlite:///./db.sqlite3"` |
| `INSTALLED_APPS` | `[]` |
| `SECRET_KEY` | development placeholder (rejected when `DEBUG` is off) |
| `DEBUG` | `False` |

With `DEBUG` off, the app refuses to start if `SECRET_KEY` is empty or a
publicly known default (`ImproperlyConfigured`): every session cookie,
including the admin's, is signed with it. `fastframe startproject` writes a
git-ignored `.env` with a freshly generated `SECRET_KEY` and `DEBUG=true` for
local development; the generated `config/settings.py` reads both from the
environment. In production, set `SECRET_KEY` to a long random value and leave
`DEBUG` unset. `python manage.py check --deploy` reviews the rest.
