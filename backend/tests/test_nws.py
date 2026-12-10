"""Feed 4b: National Weather Service client (backend building block, no UI / job yet).

Review focus: parsing the real-shape fixtures, the descriptive User-Agent (configurable, no personal
data), fail-soft (None + warning, never raises) on 500 / 403 / timeout / malformed, and the TTL cache.
"""
from __future__ import annotations

import asyncio
import importlib
import json
from pathlib import Path

import httpx
import pytest

from app.config import settings
from app.core import http as core_http
from app.data import nws

FIX = Path(__file__).parent / "fixtures" / "feeds"
POINTS_RAW = (FIX / "nws_points.json").read_bytes()
HOURLY_RAW = (FIX / "nws_forecast_hourly.json").read_bytes()
LAT, LON = 42.3601, -71.0589


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    nws.clear_cache()
    monkeypatch.setattr(nws, "MIN_INTERVAL", 0.0)
    real = asyncio.sleep

    async def fast(_delay, *a, **k):
        await real(0)
    monkeypatch.setattr(core_http.asyncio, "sleep", fast)
    yield
    nws.clear_cache()


def install(monkeypatch, handler):
    calls = []

    def wrapped(req):
        calls.append(req)
        return handler(req)

    def mk(*, timeout=None, headers=None, **_):
        return httpx.AsyncClient(transport=httpx.MockTransport(wrapped),
                                 headers={"User-Agent": core_http.USER_AGENT, **(headers or {})})
    monkeypatch.setattr(nws, "make_client", mk)
    return calls


def ok(req):
    if req.url.path.startswith("/points/"):
        return httpx.Response(200, content=POINTS_RAW)
    if req.url.path.endswith("/forecast/hourly"):
        return httpx.Response(200, content=HOURLY_RAW)
    return httpx.Response(404)


def test_point_and_hourly_parse_from_fixtures(monkeypatch):
    calls = install(monkeypatch, ok)
    p = asyncio.run(nws.point(LAT, LON))
    assert p["grid_id"] == "BOX" and (p["grid_x"], p["grid_y"]) == (71, 101)
    assert p["city"] == "Boston" and p["state"] == "MA"
    assert p["forecast_hourly"].endswith("/gridpoints/BOX/71,101/forecast/hourly")
    periods = asyncio.run(nws.hourly_forecast(LAT, LON))
    first = periods[0]
    assert first["start"] == "2026-12-09T23:00:00-05:00" and first["temperature"] == 39
    assert first["wind_speed"] == "2 mph" and first["wind_direction"] == "W" and first["short_forecast"] == "Clear"
    assert first["precip_probability"] == 0 and first["humidity"] == 73
    assert len(calls) == 2                                    # the /points lookup was a cache hit


def test_descriptive_user_agent_is_sent_and_has_no_personal_data(monkeypatch):
    calls = install(monkeypatch, ok)
    asyncio.run(nws.point(LAT, LON))
    ua = calls[0].headers["User-Agent"]
    assert ua == settings.NWS_USER_AGENT and "AlphaMarkets" in ua and "@" not in ua


def test_user_agent_is_overridable_by_env(monkeypatch):
    from app import config
    monkeypatch.delenv("NWS_USER_AGENT", raising=False)
    assert config.nws_user_agent() == config.NWS_DEFAULT_USER_AGENT
    monkeypatch.setenv("NWS_USER_AGENT", "TestAgent/1.0 (ops)")
    assert config.nws_user_agent() == "TestAgent/1.0 (ops)"
    monkeypatch.setattr(settings, "NWS_USER_AGENT", "TestAgent/1.0 (ops)")
    calls = install(monkeypatch, ok)
    asyncio.run(nws.point(LAT, LON))
    assert calls[0].headers["User-Agent"] == "TestAgent/1.0 (ops)"


def test_cache_hit_avoids_a_second_request(monkeypatch):
    calls = install(monkeypatch, ok)
    a = asyncio.run(nws.hourly_forecast(LAT, LON))
    b = asyncio.run(nws.hourly_forecast(LAT, LON))
    assert a == b and len(calls) == 2


@pytest.mark.parametrize("handler", [
    lambda req: httpx.Response(500),
    lambda req: httpx.Response(403, json={"title": "Forbidden"}),
    lambda req: (_ for _ in ()).throw(httpx.ReadTimeout("slow", request=req)),
    lambda req: httpx.Response(200, content=b"<html>not json"),
    lambda req: httpx.Response(200, json={"properties": {"nope": 1}}),
], ids=["500", "403", "timeout", "not-json", "malformed"])
def test_fail_soft_returns_none_and_warns(monkeypatch, handler):
    warned = []
    monkeypatch.setattr(nws.log, "warning", lambda msg, *a, **k: warned.append(msg % a))
    install(monkeypatch, handler)
    assert asyncio.run(nws.point(LAT, LON)) is None
    assert asyncio.run(nws.hourly_forecast(LAT, LON)) is None
    assert len(warned) >= 2 and all("NWS" in w for w in warned)


def test_bad_hourly_payload_fails_soft_but_point_is_still_cached(monkeypatch):
    def handler(req):
        if req.url.path.startswith("/points/"):
            return httpx.Response(200, content=POINTS_RAW)
        return httpx.Response(200, json={"properties": {"periods": "nope"}})
    calls = install(monkeypatch, handler)
    assert asyncio.run(nws.hourly_forecast(LAT, LON)) is None
    assert asyncio.run(nws.point(LAT, LON))["grid_id"] == "BOX"
    assert len(calls) == 2


def test_import_has_no_side_effects():
    mod = importlib.reload(nws)
    assert mod._cache == {} and mod._lock is None
    json.dumps(mod.parse_point(json.loads(POINTS_RAW)))     # parsers are pure
