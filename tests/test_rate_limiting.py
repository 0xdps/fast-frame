"""Tests for login/token-obtain rate limiting (fastframe.core.ratelimit)."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fastframe.contrib.auth.models import User
from fastframe.contrib.auth.views import get_auth_router
from fastframe.core.ratelimit import RateLimiter, reset_rate_limiters
from fastframe.models import Model
from fastframe_orm.session import session_scope


@pytest.fixture
def app(miniproject_env, monkeypatch):
    monkeypatch.setattr("fastframe.conf.settings.RATE_LIMIT_LOGIN_MAX_ATTEMPTS", 3)
    monkeypatch.setattr("fastframe.conf.settings.RATE_LIMIT_LOGIN_WINDOW_SECONDS", 60)
    monkeypatch.setattr("fastframe.conf.settings.RATE_LIMIT_LOGIN_LOCKOUT_SECONDS", 60)
    reset_rate_limiters()

    from fastframe_orm.engine import get_engine

    Model.metadata.create_all(bind=get_engine())

    fastapi_app = FastAPI()
    fastapi_app.include_router(get_auth_router())

    with session_scope():
        for user in list(User.objects.all()):
            user.delete()
        user = User(username="dana", email="dana@example.com", password="")
        user.set_password("correct-pass")
        user.save()

    return fastapi_app


@pytest.fixture
def client(app):
    return TestClient(app)


def test_repeated_failed_logins_get_blocked(client):
    for _ in range(3):
        resp = client.post("/api/auth/login", json={"username": "dana", "password": "wrong-pass"})
        assert resp.status_code == 401

    blocked = client.post("/api/auth/login", json={"username": "dana", "password": "wrong-pass"})
    assert blocked.status_code == 429
    assert "Retry-After" in blocked.headers


def test_correct_password_still_blocked_during_lockout(client):
    """Once locked out, even the *correct* password is blocked until the
    lockout window passes — this is a request-rate limit, not just a
    failed-attempt counter."""
    for _ in range(3):
        client.post("/api/auth/login", json={"username": "dana", "password": "wrong-pass"})

    resp = client.post("/api/auth/login", json={"username": "dana", "password": "correct-pass"})
    assert resp.status_code == 429


def test_successful_login_resets_the_counter(client):
    client.post("/api/auth/login", json={"username": "dana", "password": "wrong-pass"})
    client.post("/api/auth/login", json={"username": "dana", "password": "wrong-pass"})

    success = client.post("/api/auth/login", json={"username": "dana", "password": "correct-pass"})
    assert success.status_code == 200

    # The failed attempts before the successful login shouldn't count
    # against this user going forward.
    for _ in range(2):
        resp = client.post("/api/auth/login", json={"username": "dana", "password": "wrong-pass"})
        assert resp.status_code == 401


def test_different_usernames_have_independent_buckets(client):
    for _ in range(3):
        client.post("/api/auth/login", json={"username": "dana", "password": "wrong-pass"})

    # "dana" is now locked out, but a different username isn't affected.
    resp = client.post("/api/auth/login", json={"username": "someone-else", "password": "wrong-pass"})
    assert resp.status_code == 401  # not 429 — unrelated bucket


def test_rate_limiting_can_be_disabled(client, monkeypatch):
    monkeypatch.setattr("fastframe.conf.settings.RATE_LIMIT_LOGIN_ENABLED", False)
    reset_rate_limiters()

    for _ in range(10):
        resp = client.post("/api/auth/login", json={"username": "dana", "password": "wrong-pass"})
        assert resp.status_code == 401  # never 429


# ----------------------------------------------------------------------
# RateLimiter unit tests (no HTTP layer)
# ----------------------------------------------------------------------


def test_rate_limiter_blocks_after_max_attempts():
    limiter = RateLimiter(max_attempts=2, window_seconds=60, lockout_seconds=30)
    assert limiter.hit("k") == (False, 0.0)
    assert limiter.hit("k") == (False, 0.0)
    blocked, retry_after = limiter.hit("k")
    assert blocked is True
    assert retry_after > 0


def test_rate_limiter_reset_clears_state():
    limiter = RateLimiter(max_attempts=1, window_seconds=60, lockout_seconds=30)
    limiter.hit("k")
    blocked, _ = limiter.hit("k")
    assert blocked is True

    limiter.reset("k")
    blocked, _ = limiter.hit("k")
    assert blocked is False


def test_rate_limiter_keys_are_independent():
    limiter = RateLimiter(max_attempts=1, window_seconds=60, lockout_seconds=30)
    limiter.hit("a")
    blocked_a, _ = limiter.hit("a")
    blocked_b, _ = limiter.hit("b")
    assert blocked_a is True
    assert blocked_b is False


# ----------------------------------------------------------------------
# Per-IP and per-username buckets, bounded memory
# ----------------------------------------------------------------------


def _client_from(app, ip: str) -> TestClient:
    return TestClient(app, client=(ip, 50000))


def test_password_spraying_from_one_ip_is_blocked(app, monkeypatch):
    """One IP trying a different username each time never trips the
    per-(IP, username) bucket, but does trip the per-IP one."""
    monkeypatch.setattr("fastframe.conf.settings.RATE_LIMIT_LOGIN_IP_MAX_ATTEMPTS", 4)
    reset_rate_limiters()
    spray = _client_from(app, "10.0.0.1")
    for i in range(4):
        resp = spray.post("/api/auth/login", json={"username": f"user{i}", "password": "x"})
        assert resp.status_code == 401
    resp = spray.post("/api/auth/login", json={"username": "user99", "password": "x"})
    assert resp.status_code == 429
    # Another IP is unaffected.
    other = _client_from(app, "10.0.0.2")
    assert other.post("/api/auth/login", json={"username": "user99", "password": "x"}).status_code == 401


def test_one_username_from_many_ips_is_blocked(app, monkeypatch):
    monkeypatch.setattr("fastframe.conf.settings.RATE_LIMIT_LOGIN_USERNAME_MAX_ATTEMPTS", 4)
    reset_rate_limiters()
    for i in range(4):
        resp = _client_from(app, f"10.0.1.{i}").post(
            "/api/auth/login", json={"username": "dana", "password": "wrong-pass"}
        )
        assert resp.status_code == 401
    resp = _client_from(app, "10.0.1.200").post("/api/auth/login", json={"username": "DANA", "password": "wrong-pass"})
    assert resp.status_code == 429


def test_successful_logins_do_not_add_up_per_ip(app, monkeypatch):
    """Many genuine logins behind one NAT never lock the IP out."""
    monkeypatch.setattr("fastframe.conf.settings.RATE_LIMIT_LOGIN_IP_MAX_ATTEMPTS", 2)
    reset_rate_limiters()
    spray = _client_from(app, "10.0.2.1")
    for _ in range(5):
        resp = spray.post("/api/auth/login", json={"username": "dana", "password": "correct-pass"})
        assert resp.status_code == 200


def test_blocked_requests_do_not_count_in_other_buckets(app, monkeypatch):
    """Once the (IP, username) pair is locked, hammering it doesn't push the
    username toward a lockout for everyone else."""
    monkeypatch.setattr("fastframe.conf.settings.RATE_LIMIT_LOGIN_USERNAME_MAX_ATTEMPTS", 5)
    reset_rate_limiters()
    attacker = _client_from(app, "10.0.3.1")
    for _ in range(20):
        attacker.post("/api/auth/login", json={"username": "dana", "password": "wrong-pass"})
    genuine = _client_from(app, "10.0.3.2")
    assert genuine.post("/api/auth/login", json={"username": "dana", "password": "correct-pass"}).status_code == 200


def test_rate_limiter_memory_is_bounded():
    limiter = RateLimiter(max_attempts=3, window_seconds=60, lockout_seconds=30, max_keys=100)
    for i in range(10_000):
        limiter.hit(f"random-user-{i}")
    assert len(limiter) <= 100


def test_rate_limiter_drops_stale_buckets_before_live_ones(monkeypatch):
    import fastframe.core.ratelimit as ratelimit

    now = [1000.0]
    monkeypatch.setattr(ratelimit.time, "monotonic", lambda: now[0])
    limiter = RateLimiter(max_attempts=1, window_seconds=10, lockout_seconds=100, max_keys=3)
    limiter.hit("locked")
    limiter.hit("locked")  # now locked out for 100s
    limiter.hit("stale")
    now[0] += 50  # "stale" has left its window; "locked" is still locked
    limiter.hit("fresh")
    limiter.hit("newer")  # full: must evict "stale", not "locked"
    assert limiter.is_blocked("locked")[0] is True
    assert len(limiter) == 3


def test_rate_limiter_forgive_uncounts_one_attempt():
    limiter = RateLimiter(max_attempts=1, window_seconds=60, lockout_seconds=30)
    limiter.hit("k")
    limiter.forgive("k")
    assert limiter.hit("k") == (False, 0.0)
    assert limiter.hit("k")[0] is True


def test_rate_limit_key_truncates_and_normalizes_identifier():
    from fastframe.core.ratelimit import MAX_IDENTIFIER_LENGTH, rate_limit_key

    key = rate_limit_key("1.2.3.4", "  " + "A" * 10_000)
    assert key == "1.2.3.4:" + "a" * MAX_IDENTIFIER_LENGTH
