"""fastframe-orm works without the framework: no settings, no FastAPI.

- Its modules import only the stdlib, its declared dependencies and itself.
- A plain script can configure(), define models and run queries with every
  framework import blocked.
- configure() takes precedence over FastFrame's settings provider, and
  fastframe.models is the same API.
"""

from __future__ import annotations

import ast
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
ORM_SRC = ROOT / "packages" / "fastframe-orm" / "src"
ORM_MODULES = sorted(p.name for p in (ORM_SRC / "fastframe_orm").glob("*.py"))

# Third-party packages the ORM itself depends on (see its pyproject.toml).
ALLOWED_THIRD_PARTY = {"sqlalchemy", "uuid_utils"}


def _imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(), filename=str(path))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.append(node.module)
    return names


def test_orm_package_found():
    assert "base.py" in ORM_MODULES and "session.py" in ORM_MODULES


@pytest.mark.parametrize("module", ORM_MODULES)
def test_orm_imports_only_its_dependencies(module):
    stdlib = sys.stdlib_module_names
    bad = [
        name
        for name in _imports(ORM_SRC / "fastframe_orm" / module)
        if name.split(".")[0] not in stdlib | ALLOWED_THIRD_PARTY | {"fastframe_orm"}
    ]
    assert not bad, f"fastframe_orm/{module} imports outside the ORM: {bad}"


STANDALONE_SCRIPT = textwrap.dedent(
    """
    import sys

    FRAMEWORK = {"fastframe", "fastapi", "starlette", "pydantic", "alembic", "dotenv"}


    class BlockFramework:  # importing any of these fails the script
        def find_spec(self, name, path=None, target=None):
            if name.split(".")[0] in FRAMEWORK:
                raise ImportError(f"the ORM imported {name}")


    sys.meta_path.insert(0, BlockFramework())

    from fastframe_orm import Model, configure, fields, get_engine, session_scope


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


    Model.metadata.create_all(__import__("fastframe_orm.engine", fromlist=["x"]).get_engine())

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

    loaded = sorted(m for m in sys.modules if m.split(".")[0] in FRAMEWORK)
    assert not loaded, loaded
    print("ok")
    """
)


def test_orm_runs_standalone_without_framework(tmp_path):
    script = tmp_path / "standalone.py"
    script.write_text(STANDALONE_SCRIPT)
    env = {"PATH": "", "PYTHONPATH": str(ORM_SRC)}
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
    from fastframe.db.settings_provider import install
    from fastframe_orm import config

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
    from fastframe_orm.engine import get_engine

    isolated_config.configure("sqlite://", engine_options={"echo": True})
    engine = get_engine()
    assert engine.echo is True
    assert str(engine.url) == "sqlite://"

    isolated_config.configure("sqlite://")
    assert get_engine() is not engine  # reconfiguring replaces the engine


def test_fastframe_models_is_the_orm():
    import fastframe.models
    import fastframe_orm
    from fastframe_orm import config

    for name in fastframe.models.__all__:
        assert getattr(fastframe.models, name) is getattr(fastframe_orm, name), name
    # Importing fastframe.models wires the ORM to project settings.
    assert config._provider is not None
