"""FastFrame ORM: Django-style models and querysets on SQLAlchemy 2.

Works on its own; FastFrame is not required::

    from fastframe_orm import Model, configure, fields, session_scope

    configure("sqlite:///app.db")


    class Book(Model):
        title = fields.CharField(max_length=200)

        class Meta:
            db_table = "books"
"""

from fastframe_orm import fields
from fastframe_orm.aggregates import Avg, Count, Max, Min, Sum
from fastframe_orm.base import Model
from fastframe_orm.config import ConfigurationError, DatabaseConfig, configure
from fastframe_orm.engine import get_engine
from fastframe_orm.exceptions import DoesNotExist, MultipleObjectsReturned, ValidationError
from fastframe_orm.manager import QuerySet
from fastframe_orm.options import Index
from fastframe_orm.query import F, Q
from fastframe_orm.session import atomic, get_current_session, session_scope

__all__ = [
    "Avg",
    "Count",
    "Max",
    "Min",
    "Sum",
    "ConfigurationError",
    "DatabaseConfig",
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
    "get_current_session",
    "get_engine",
    "session_scope",
]
