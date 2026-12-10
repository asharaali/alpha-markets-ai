"""Cleveland Fed inflation nowcast (public chart JSON, no key).

The month file is ~7.7 MB and the quarter file ~5 MB: arrays of chart objects, one per period,
the LAST one being the current period. They are downloaded by the refresh job only (every few
hours), json-parsed and reduced in a worker thread, and only the compact result is kept.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, Optional

from app.core.http import make_client, request

BASE = "https://www.clevelandfed.org/-/media/files/webcharts/inflationnowcasting"
MONTH_URL = f"{BASE}/nowcast_month.json"
QUARTER_URL = f"{BASE}/nowcast_quarter.json"
SOURCE = "Cleveland Fed inflation nowcast"
SERIES = {"CPI Inflation": "cpi", "Core CPI Inflation": "core_cpi",
          "PCE Inflation": "pce", "Core PCE Inflation": "core_pce"}


class NowcastError(RuntimeError):
    pass


def _last_value(data: Any) -> Optional[float]:
    for point in reversed(data if isinstance(data, list) else []):
        raw = point.get("value") if isinstance(point, dict) else None
        if raw in (None, ""):
            continue
        try:
            return float(raw)
        except (TypeError, ValueError):
            continue
    return None


def parse_chart(charts: Any) -> Dict[str, Any]:
    """The current (last) chart -> {period, updated, date, cpi, core_cpi, pce, core_pce}."""
    if not isinstance(charts, list) or not charts or not isinstance(charts[-1], dict):
        raise NowcastError("Cleveland Fed nowcast is not a non-empty chart array")
    last = charts[-1]
    meta = last.get("chart") or {}
    try:
        cats = last["categories"][0]["category"]
    except (KeyError, IndexError, TypeError):
        cats = []
    # vline entries ("CPI Oct", "PCE Jul") mark release days; they are not dates and carry no data point.
    dates = [c.get("label") for c in cats if isinstance(c, dict) and str(c.get("vline", "")).lower() != "true"]
    out: Dict[str, Any] = {"period": meta.get("subcaption"), "updated": meta.get("_comment"),
                           "date": dates[-1] if dates else None}
    for ds in last.get("dataset") or []:
        key = SERIES.get(ds.get("seriesname")) if isinstance(ds, dict) else None
        if key:
            out[key] = _last_value(ds.get("data"))
    if not out["period"] or all(out.get(k) is None for k in SERIES.values()):
        raise NowcastError("Cleveland Fed nowcast has no current period values")
    return out


def parse_bytes(raw: bytes) -> Dict[str, Any]:
    """Runs in a worker thread: the multi-MB json.loads never touches the event loop."""
    try:
        charts = json.loads(raw)
    except ValueError as exc:
        raise NowcastError("Cleveland Fed returned malformed JSON") from exc
    return parse_chart(charts)


async def _get(client, url: str) -> Dict[str, Any]:
    r = await request(client, "GET", url, attempts=2, source="Cleveland Fed")
    if r.status_code >= 400:
        raise NowcastError(f"Cleveland Fed HTTP {r.status_code}")
    return await asyncio.to_thread(parse_bytes, r.content)


def combine(month: Any, quarter: Any) -> Dict[str, Any]:
    """Flat inflation-nowcast section. A failed half is None with its reason; both failed raises."""
    if isinstance(month, BaseException) and isinstance(quarter, BaseException):
        raise NowcastError(f"month: {month}; quarter: {quarter}"[:200])
    out: Dict[str, Any] = {"source": SOURCE, "units_month": "% m/m", "units_quarter": "% q/q annualised",
                           "errors": {}}
    for name, part, suffix in (("month", month, "mom"), ("quarter", quarter, "qoq_ann")):
        ok = not isinstance(part, BaseException)
        out[f"period_{name}"] = part["period"] if ok else None
        out[f"updated_{name}"] = part["updated"] if ok else None
        for key in SERIES.values():
            out[f"{key}_{suffix}"] = part.get(key) if ok else None
        if not ok:
            out["errors"][name] = f"{type(part).__name__}: {part}"[:200]
    out["as_of"] = max(filter(None, (out["updated_month"], out["updated_quarter"])), default=None)
    return out


async def fetch() -> Dict[str, Any]:
    async with make_client(timeout=60) as client:
        month, quarter = await asyncio.gather(_get(client, MONTH_URL), _get(client, QUARTER_URL),
                                              return_exceptions=True)
    return combine(month, quarter)
