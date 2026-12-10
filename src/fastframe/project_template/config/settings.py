"""FastFrame project settings."""

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

APP_NAME = "{{PROJECT_TITLE}}"
# Both come from the environment. `fastframe startproject` wrote a random
# SECRET_KEY and DEBUG=true to `.env` (git-ignored) for local development.
# In production set SECRET_KEY for real and leave DEBUG unset (off): with
# DEBUG off the app refuses to start without a proper SECRET_KEY.
DEBUG = os.environ.get("DEBUG", "false").lower() in {"1", "true", "yes"}
SECRET_KEY = os.environ.get("SECRET_KEY", "")

INSTALLED_APPS = [
    "fastframe.health",
]

ROOT_URLCONF = "config.urls"
ASGI_APPLICATION = "config.asgi.application"

DATABASE_URL = os.environ.get("DATABASE_URL", f"sqlite:///{BASE_DIR / 'db.sqlite3'}")

SHELL_AUTO_IMPORT_MODELS = True
# SHELL_IMPORTS = ["from myapp import utils"]
# SHELL_STARTUP = "config/shell_startup.py"  # optional; auto-loads if file exists

# "auto" (default) tries ptpython, then IPython, then the standard library
# REPL — whichever is installed (`pip install fast-frame[shell]`). Pin to
# "ptpython", "ipython", or "python" to force one.
# SHELL_INTERFACE = "auto"
