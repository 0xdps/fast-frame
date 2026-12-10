"""FastFrame's models API: the ``fastframe-orm`` package, configured from
project settings.

Everything here comes from :mod:`fastframe_orm`. Importing this module also
installs the settings provider (see :mod:`fastframe.db`), so models defined
in a project pick up ``DEFAULT_AUTO_FIELD`` and ``UUID_GENERATION``.
"""

import fastframe.db  # noqa: F401 - installs the settings provider before models are defined
from fastframe_orm import (
    ConfigurationError,
    DoesNotExist,
    F,
    Index,
    Model,
    MultipleObjectsReturned,
    Q,
    QuerySet,
    ValidationError,
    atomic,
    configure,
    fields,
    session_scope,
)

__all__ = [
    "ConfigurationError",
    "DoesNotExist",
    "F",
    "Index",
    "Model",
    "MultipleObjectsReturned",
    "Q",
    "QuerySet",
    "ValidationError",
    "atomic",
    "configure",
    "fields",
    "session_scope",
]
