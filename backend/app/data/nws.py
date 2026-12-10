"""National Weather Service (api.weather.gov) client — a building block for weather markets.

No key, but NWS requires a descriptive User-Agent (settings.NWS_USER_AGENT). Calls are
serialised (one at a time per process) with a small minimum gap, /points lookups are cached for
days and hourly forecasts for ~30 minutes. Fail-soft: every public function returns None on any
error and logs a warning; nothing here raises. Importing the module has no side effects.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional, Tuple

from app.config import settings
from app.core.http import make_client, request
from app.core.logging import get_logger

log = get_logger(__name__)

BASE = "https://api.weather.gov"
POINT_TTL = 3 * 24 * 3600
FORECAST_TTL = 30 * 60
MIN_INTERVAL = 1.0           # seconds between NWS calls from this process
TIMEOUT = 15.0

_cache: Dict[Tuple[str, str], Tuple[float, Any]] = {}
_lock: Optional[asyncio.Lock] = None    # created lazily so import never touches an event loop
_lock_loop: Any = None
_last_call = 0.0


def _key(lat: float, lon: float) -> str:
    # NWS itself rounds /points to 4 decimals; so does the cache key.
    return f"{round(float(lat), 4)},{round(float(lon), 4)}"


def clear_cache() -> None:
    _cache.clear()


def _cached(kind: str, key: str) -> Any:
    hit = _cache.get((kind, key))
    if hit and hit[0] > time.monotonic():
        return hit[1]
    return None


def _store(kind: str, key: str, value: Any, ttl: float) -> None:
    _cache[(kind, key)] = (time.monotonic() + ttl, value)


async def _get_json(url: str) -> Any:
    """One GET, serialised and spaced. Raises on any failure (public callers catch)."""
    global _lock, _lock_loop, _last_call
    loop = asyncio.get_running_loop()
    if _lock is None or _lock_loop is not loop:     # a Lock must not cross event loops
        _lock, _lock_loop = asyncio.Lock(), loop
    async with _lock:
        wait = MIN_INTERVAL - (time.monotonic() - _last_call)
        if wait > 0:
            await asyncio.sleep(wait)
        try:
            async with make_client(timeout=TIMEOUT, headers={"User-Agent": settings.NWS_USER_AGENT,
                                                             "Accept": "application/geo+json"}) as client:
                r = await request(client, "GET", url, attempts=2, source="NWS")
        finally:
            _last_call = time.monotonic()
    if r.status_code >= 400:
        raise RuntimeError(f"NWS HTTP {r.status_code}")
    return r.json()


def parse_point(payload: Any) -> Dict[str, Any]:
    p = payload["properties"]
    rel = ((p.get("relativeLocation") or {}).get("properties")) or {}
    if not p.get("forecastHourly") or not p.get("gridId"):
        raise ValueError("NWS point has no hourly forecast URL")
    return {"grid_id": p["gridId"], "grid_x": int(p["gridX"]), "grid_y": int(p["gridY"]),
            "forecast_hourly": p["forecastHourly"], "city": rel.get("city"), "state": rel.get("state"),
            "time_zone": p.get("timeZone")}


def _qv(obj: Any) -> Optional[float]:
    return obj.get("value") if isinstance(obj, dict) else None


def parse_hourly(payload: Any) -> List[Dict[str, Any]]:
    periods = payload["properties"]["periods"]
    if not isinstance(periods, list):
        raise ValueError("NWS hourly forecast has no periods")
    return [{"start": p["startTime"], "end": p["endTime"], "temperature": p.get("temperature"),
             "temperature_unit": p.get("temperatureUnit"), "wind_speed": p.get("windSpeed"),
             "wind_direction": p.get("windDirection"), "short_forecast": p.get("shortForecast"),
             "precip_probability": _qv(p.get("probabilityOfPrecipitation")),
             "humidity": _qv(p.get("relativeHumidity"))} for p in periods]


async def point(lat: float, lon: float) -> Optional[Dict[str, Any]]:
    """Grid info for a lat/lon (cached for days), or None on any failure."""
    try:
        key = _key(lat, lon)
        hit = _cached("point", key)
        if hit is not None:
            return hit
        info = parse_point(await _get_json(f"{BASE}/points/{key}"))
        _store("point", key, info, POINT_TTL)
        return info
    except Exception as exc:   # noqa: BLE001 - fail soft by contract
        log.warning("NWS point(%s, %s) failed: %s: %s", lat, lon, type(exc).__name__, str(exc)[:200])
        return None


async def hourly_forecast(lat: float, lon: float) -> Optional[List[Dict[str, Any]]]:
    """Compact hourly periods for a lat/lon (cached ~30 min), or None on any failure."""
    try:
        key = _key(lat, lon)
        hit = _cached("hourly", key)
        if hit is not None:
            return hit
        info = await point(lat, lon)
        if info is None:
            return None
        periods = parse_hourly(await _get_json(info["forecast_hourly"]))
        _store("hourly", key, periods, FORECAST_TTL)
        return periods
    except Exception as exc:   # noqa: BLE001 - fail soft by contract
        log.warning("NWS hourly_forecast(%s, %s) failed: %s: %s", lat, lon, type(exc).__name__, str(exc)[:200])
        return None
