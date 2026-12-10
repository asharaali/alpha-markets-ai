"""/api/health is Render's liveness check: in-memory only, answers instantly, GET and HEAD.

The deploy of 60d3832 never went live: the old /api/health awaited a schedule refresh that
could hit nflverse, and ran COUNT DISTINCTs over the predictions table on the event loop,
so not one health check was answered inside Render's 5-second window. The detailed payload
moved to /api/health/detail, behind a session.
"""
from __future__ import annotations

import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app import auth, engine
from app.api.privacy import PUBLIC_API_PATHS
from app.core import http as core_http
from app.data import feed
from app.main import app
from app.models import calibration
from app.tracking import store

LIVENESS_KEYS = {"status", "app", "version", "uptime_seconds"}


def _boom(name):
    def raiser(*args, **kwargs):
        raise AssertionError(f"/api/health must not call {name}")
    return raiser


def _async_boom(name):
    async def raiser(*args, **kwargs):
        raise AssertionError(f"/api/health must not call {name}")
    return raiser


@pytest.fixture
def slow_paths_forbidden(monkeypatch):
    """Every slow dependency raises if touched. Network blocked at the transport layer:
    TestClient rides its own in-process transport, so a real request is the only thing
    these patches can catch."""
    monkeypatch.setattr(engine, "current_week", _async_boom("engine.current_week"))
    monkeypatch.setattr(store, "stats_snapshot", _boom("store.stats_snapshot"))
    monkeypatch.setattr(calibration, "load", _boom("calibration.load"))
    monkeypatch.setattr(feed, "fetch_file", _async_boom("feed.fetch_file"))
    monkeypatch.setattr(core_http, "request", _async_boom("core.http.request"))
    monkeypatch.setattr(httpx.AsyncClient, "send", _async_boom("httpx.AsyncClient.send"))
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request",
                        _boom("httpx.HTTPTransport.handle_request"))
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request",
                        _async_boom("httpx.AsyncHTTPTransport.handle_async_request"))


@pytest.fixture
def slow_paths_slow(monkeypatch):
    """The same dependencies, but slow instead of failing: health must not wait on them."""
    import asyncio

    async def slow_week(*args, **kwargs):
        await asyncio.sleep(3)
        return 2026, 1

    def slow_sync(*args, **kwargs):
        time.sleep(3)
        return {}

    monkeypatch.setattr(engine, "current_week", slow_week)
    monkeypatch.setattr(store, "stats_snapshot", slow_sync)
    monkeypatch.setattr(calibration, "load", slow_sync)


def test_get_health_is_public_and_ok():
    response = TestClient(app).get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert set(body) == LIVENESS_KEYS
    assert body["status"] == "ok"


def test_head_health_is_200():
    response = TestClient(app).head("/api/health")
    assert response.status_code == 200
    assert response.content == b""


def test_health_touches_no_slow_path(slow_paths_forbidden):
    client = TestClient(app)
    assert client.get("/api/health").status_code == 200
    assert client.head("/api/health").status_code == 200


def test_health_answers_fast_even_when_dependencies_are_slow(slow_paths_slow):
    client = TestClient(app)
    client.get("/api/health")   # warm the client
    for method in ("GET", "HEAD"):
        started = time.perf_counter()
        response = client.request(method, "/api/health")
        elapsed = time.perf_counter() - started
        assert response.status_code == 200
        assert elapsed < 0.5, f"{method} /api/health took {elapsed:.2f}s"


def test_public_allowlist_unchanged_and_detail_private():
    assert PUBLIC_API_PATHS == frozenset(
        {"/api/health", "/api/login", "/api/logout", "/api/me"})
    assert "/api/health/detail" not in PUBLIC_API_PATHS


def test_detail_requires_a_session():
    assert TestClient(app).get("/api/health/detail").status_code == 401


@pytest.fixture
def account():
    name = f"hlth{int(time.time() * 1000) % 10**9}"
    auth.create_user(name, "health-password")
    yield name
    auth.disable_user(name)


def test_detail_with_session_returns_full_payload(account, monkeypatch):
    async def week(*args, **kwargs):
        return 2026, 14

    monkeypatch.setattr(engine, "current_week", week)
    monkeypatch.setattr(store, "stats_snapshot", lambda: {"predictions": 7})
    client = TestClient(app)
    assert client.post("/api/login", json={"username": account,
                                           "password": "health-password"}).status_code == 200
    response = client.get("/api/health/detail")
    assert response.status_code == 200
    body = response.json()
    for key in ("status", "season", "week", "model", "database", "jobs"):
        assert key in body, key
    assert (body["season"], body["week"]) == (2026, 14)
    assert body["database"] == {"predictions": 7}
    assert "calibrated" in body["model"]
