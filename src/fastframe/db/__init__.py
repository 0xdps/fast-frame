"""FastFrame's database glue around ``fastframe-orm``.

Importing this package registers a configuration provider, so the ORM reads
``DATABASE_URL``, ``DEFAULT_AUTO_FIELD`` and ``UUID_GENERATION`` from the
project's settings. An explicit ``configure()`` still takes precedence.
"""

from fastframe.db.settings_provider import install as _install_settings_provider
from fastframe_orm.config import ConfigurationError, configure
from fastframe_orm.session import atomic, get_current_session, get_session, session_scope

_install_settings_provider()

__all__ = ["ConfigurationError", "atomic", "configure", "get_current_session", "get_session", "session_scope"]
