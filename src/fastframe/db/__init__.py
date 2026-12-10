from fastframe.db.config import ConfigurationError, configure
from fastframe.db.session import atomic, get_current_session, get_session, session_scope
from fastframe.db.settings_provider import install as _install_settings_provider

# Under FastFrame, the ORM is configured from project settings. Explicit
# configure() calls still take precedence. (Framework glue: moves out of
# the ORM package when the ORM becomes its own distribution.)
_install_settings_provider()

__all__ = ["ConfigurationError", "atomic", "configure", "get_current_session", "get_session", "session_scope"]
