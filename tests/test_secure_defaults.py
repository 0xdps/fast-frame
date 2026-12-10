"""Secure-by-default settings: startup guard, empty-key refusal, scaffolded
``.env``, and ``check`` / ``check --deploy``."""

from __future__ import annotations

import argparse
import stat
import sys
from pathlib import Path
from types import ModuleType

import pytest

from fastframe.cli.commands.startproject import run_startproject
from fastframe.core.apps import AppConfig, AppsRegistry
from fastframe.core.checks import ERROR, WARNING, run_checks
from fastframe.core.security import (
    ImproperlyConfigured,
    assert_secure_settings,
    is_debug,
    secret_key_problem,
)

GOOD_KEY = "k" * 64


def _settings(**values: object) -> ModuleType:
    module = ModuleType("fake_settings")
    module.INSTALLED_APPS = ["fake_app"]
    module.DATABASE_URL = "sqlite:///:memory:"
    for key, value in values.items():
        setattr(module, key, value)
    return module


def _ids(settings: ModuleType, **kwargs: bool) -> dict[str, int]:
    registry = AppsRegistry(settings=settings, app_configs=[AppConfig()])
    return {m.id: m.level for m in run_checks(registry, **kwargs) if m.id}


# --- rules -----------------------------------------------------------------


@pytest.mark.parametrize("key", ["", "   ", None, "dev-secret-key-change-in-production", "change-me"])
def test_secret_key_problem_flags_empty_and_known_keys(key: object) -> None:
    assert secret_key_problem(key)


def test_secret_key_problem_accepts_random_key() -> None:
    assert secret_key_problem(GOOD_KEY) is None


def test_debug_defaults_off_when_unset() -> None:
    assert is_debug(_settings()) is False


def test_guard_refuses_default_key_with_debug_off() -> None:
    # No SECRET_KEY in the module: falls back to the published global default.
    with pytest.raises(ImproperlyConfigured, match="publicly known"):
        assert_secure_settings(_settings())
    with pytest.raises(ImproperlyConfigured, match="empty"):
        assert_secure_settings(_settings(SECRET_KEY=""))


def test_guard_allows_good_key_or_debug() -> None:
    assert_secure_settings(_settings(SECRET_KEY=GOOD_KEY))
    assert_secure_settings(_settings(DEBUG=True))


def test_asgi_app_refuses_to_start_with_default_key(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastframe.http.asgi import get_asgi_application

    monkeypatch.setitem(sys.modules, "insecure_settings_mod", _settings(INSTALLED_APPS=[]))
    with pytest.raises(ImproperlyConfigured):
        get_asgi_application("insecure_settings_mod")


def test_session_signing_refuses_empty_key(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastframe.conf import settings
    from fastframe.contrib.auth import session

    monkeypatch.setattr(settings, "SECRET_KEY", "", raising=False)
    with pytest.raises(ImproperlyConfigured):
        session._secret_key()  # pylint: disable=protected-access


# --- startproject ----------------------------------------------------------


def test_startproject_writes_private_env_with_random_key(tmp_path: Path) -> None:
    first, second = tmp_path / "one", tmp_path / "two"
    run_startproject("one", str(first))
    run_startproject("two", str(second))

    def key_of(project: Path) -> str:
        env = (project / ".env").read_text(encoding="utf-8")
        assert "DEBUG=true" in env
        return next(line.split("=", 1)[1] for line in env.splitlines() if line.startswith("SECRET_KEY="))

    assert len(key_of(first)) >= 50
    assert key_of(first) != key_of(second)
    assert stat.S_IMODE((first / ".env").stat().st_mode) == 0o600
    assert ".env" in (first / ".gitignore").read_text(encoding="utf-8").splitlines()


def test_project_settings_read_key_from_env_and_default_debug_off(tmp_path: Path) -> None:
    run_startproject("demo", str(tmp_path / "demo"))
    text = (tmp_path / "demo" / "config" / "settings.py").read_text(encoding="utf-8")
    assert 'SECRET_KEY = os.environ.get("SECRET_KEY", "")' in text
    assert 'os.environ.get("DEBUG", "false")' in text


def test_write_local_env_keeps_existing_file(tmp_path: Path) -> None:
    from fastframe.cli.scaffold import write_local_env

    env = tmp_path / ".env"
    env.write_text("SECRET_KEY=mine\n", encoding="utf-8")
    write_local_env(env)
    assert env.read_text(encoding="utf-8") == "SECRET_KEY=mine\n"


# --- check -----------------------------------------------------------------


def test_check_errors_when_app_would_refuse_to_start() -> None:
    ids = _ids(_settings())
    assert ids.get("fastframe.E007") == ERROR


def test_check_quiet_with_good_key_or_debug() -> None:
    assert "fastframe.E007" not in _ids(_settings(SECRET_KEY=GOOD_KEY))
    assert "fastframe.E007" not in _ids(_settings(DEBUG=True))


def test_check_deploy_reports_production_risks() -> None:
    ids = _ids(
        _settings(
            DEBUG=True,
            SECRET_KEY="dev-secret-key-change-in-production",
            SECURE_HEADERS=False,
            CORS_ALLOWED_ORIGINS=["*"],
            CORS_ALLOW_CREDENTIALS=True,
            RATE_LIMIT_LOGIN_ENABLED=False,
        ),
        include_deploy=True,
    )
    assert ids["fastframe.E007"] == ERROR
    for code in ("W101", "W103", "W104", "W105"):
        assert ids[f"fastframe.{code}"] == WARNING


def test_check_deploy_warns_on_short_key_and_is_clean_otherwise() -> None:
    assert _ids(_settings(SECRET_KEY="x" * 20), include_deploy=True).get("fastframe.W102") == WARNING
    clean = _ids(_settings(SECRET_KEY=GOOD_KEY), include_deploy=True)
    assert not [i for i in clean if i.startswith("fastframe.W10") or i == "fastframe.E007"]


def test_check_command_deploy_flag(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from fastframe.cli.commands import check

    registry = AppsRegistry(settings=_settings(SECRET_KEY=GOOD_KEY, DEBUG=True), app_configs=[AppConfig()])
    monkeypatch.setattr(sys.modules["fastframe.core.bootstrap"], "bootstrap", lambda _: registry)
    check.execute(argparse.Namespace(database=False, deploy=True))
    assert "DEBUG is on" in capsys.readouterr().out
