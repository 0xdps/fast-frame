"""The ORM works without the framework: no settings, no FastAPI.

Guards the boundary that lets the ORM become its own distribution:
- ORM-core modules import only the stdlib, SQLAlchemy and each other;
- a plain script can configure(), define models, and run queries without
  loading FastAPI, Starlette, Pydantic or Alembic;
- configure() takes precedence over the framework's settings provider.
"""

from __future__ import annotations

import ast
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent.parent / "src" / "fastframe"

ORM_CORE = [
    "models/__init__.py",
    "models/base.py",
    "models/fields.py",
    "models/manager.py",
    "models/query.py",
    "models/exceptions.py",
    "models/options.py",
    "db/config.py",
    "db/engine.py",
    "db/session.py",
]

# Third-party packages the ORM itself depends on.
ALLOWED_THIRD_PARTY = {"sqlalchemy", "uuid_utils"}

ALLOWED_INTERNAL = (
    "fastframe.models",
    "fastframe.db.config",
    "fastframe.db.engine",
    "fastframe.db.session",
)


def _imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(), filename=str(path))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.append(node.module)
    return names


@pytest.mark.parametrize("relpath", ORM_CORE)
def test_orm_core_imports_no_framework_code(relpath):
    stdlib = sys.stdlib_module_names
    bad = []
    for name in _imports(SRC / relpath):
        top = name.split(".")[0]
        if top in stdlib or top in ALLOWED_THIRD_PARTY:
            continue
        if top == "fastframe" and name.startswith(ALLOWED_INTERNAL):
            continue
        bad.append(name)
    assert not bad, f"{relpath} imports outside the ORM: {bad}"


STANDALONE_SCRIPT = textwrap.dedent(
    """
    import sys

    from fastframe.models import Model, configure, fields, session_scope


    class Early(Model):  # defined before configure()
        name = fields.CharField(max_length=50)

        class Meta:
            db_table = "early"


    configure("sqlite://")


    class Book(Model):
        title = fields.CharField(max_length=100)
        pages = fields.IntegerField(default=0)

        class Meta:
            db_table = "books"
            ordering = ["title"]


    Model.metadata.create_all(__import__("fastframe.db.engine", fromlist=["x"]).get_engine())

    with session_scope():
        Early.objects.create(name="first")
        Book.objects.create(title="B", pages=10)
        Book.objects.create(title="A", pages=20)

    with session_scope():
        assert [b.title for b in Book.objects.all()] == ["A", "B"]
        assert Book.objects.filter(pages__gt=15).count() == 1
        assert Early.objects.get(name="first").id == 1
        Book.objects.filter(title="B").delete()
        assert Book.objects.count() == 1

    loaded = sorted(m for m in ("fastapi", "starlette", "pydantic", "alembic", "dotenv") if m in sys.modules)
    assert not loaded, loaded
    print("ok")
    """
)


def test_orm_runs_standalone_without_framework(tmp_path):
    script = tmp_path / "standalone.py"
    script.write_text(STANDALONE_SCRIPT)
    env = {"PATH": "", "PYTHONPATH": str(SRC.parent)}
    result = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env=env,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


@pytest.fixture
def isolated_config():
    """No provider, no explicit configuration; restored afterwards."""
    from fastframe.db import config
    from fastframe.db.settings_provider import install

    config.set_config_provider(None)
    config.reset()
    yield config
    config.reset()
    install()


def test_unconfigured_raises(isolated_config):
    with pytest.raises(isolated_config.ConfigurationError, match="configure"):
        isolated_config.get_config()


def test_model_options_fall_back_to_defaults(isolated_config):
    assert isolated_config.model_option("default_auto_field") == "AutoField"
    assert isolated_config.model_option("uuid_generation") == "python"


def test_configure_beats_provider(isolated_config):
    provided = isolated_config.DatabaseConfig(url="sqlite:///provided.db", default_auto_field="BigAutoField")
    isolated_config.set_config_provider(lambda: provided)
    assert isolated_config.get_config().url == "sqlite:///provided.db"
    assert isolated_config.model_option("default_auto_field") == "BigAutoField"

    isolated_config.configure("sqlite://", uuid_generation="database")
    assert isolated_config.get_config().url == "sqlite://"
    assert isolated_config.model_option("default_auto_field") == "AutoField"
    assert isolated_config.model_option("uuid_generation") == "database"


def test_invalid_values_are_rejected(isolated_config):
    with pytest.raises(isolated_config.ConfigurationError):
        isolated_config.configure("sqlite://", default_auto_field="SmallAutoField")
    with pytest.raises(isolated_config.ConfigurationError):
        isolated_config.configure("")


def test_invalid_provider_value_is_not_swallowed(isolated_config):
    def provider():
        return isolated_config.DatabaseConfig(url="sqlite://", default_auto_field="Nope")

    isolated_config.set_config_provider(provider)
    with pytest.raises(isolated_config.ConfigurationError):
        isolated_config.model_option("default_auto_field")


def test_engine_options_reach_the_engine(isolated_config):
    from fastframe.db.engine import get_engine

    isolated_config.configure("sqlite://", engine_options={"echo": True})
    engine = get_engine()
    assert engine.echo is True
    assert str(engine.url) == "sqlite://"

    isolated_config.configure("sqlite://")
    assert get_engine() is not engine  # reconfiguring replaces the engine
