"""BLS public API v1 (no key): the official CPI / jobs releases.

v1 allows 25 queries per day per IP, 10 series per query and 10 years, so the refresh job sends
ONE batched request for all series and only every few hours (see refresh.py). BLS reports quota
and other failures as HTTP 200 with status "REQUEST_NOT_PROCESSED", so the status is checked.
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Tuple

from app.core.http import make_client, request

URL = "https://api.bls.gov/publicAPI/v1/timeseries/data/"
SOURCE = "BLS (official release)"

# id: (label, transform). "index" -> MoM % and YoY %; "rate" -> change in pts; "level_k" -> change in thousands.
SERIES: Dict[str, Tuple[str, str]] = {
    "CUSR0000SA0": ("CPI-U all items (SA)", "index"),
    "CUSR0000SA0L1E": ("Core CPI (SA)", "index"),
    "LNS14000000": ("Unemployment rate", "rate"),
    "CES0000000001": ("Nonfarm payrolls (thousands)", "level_k"),
}
UNITS = {"index": "index", "rate": "%", "level_k": "thousands"}
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


class BlsError(RuntimeError):
    pass


def _monthly(data: List[Dict[str, Any]]) -> Dict[Tuple[int, int], float]:
    """(year, month) -> value; skips annual averages (M13) and '-' (no data, e.g. the 2025 lapse)."""
    out: Dict[Tuple[int, int], float] = {}
    for row in data or []:
        period = str(row.get("period", ""))
        if not (period.startswith("M") and period[1:].isdigit() and 1 <= int(period[1:]) <= 12):
            continue
        try:
            out[(int(row["year"]), int(period[1:]))] = float(str(row["value"]).replace(",", ""))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _prev_month(year: int, month: int) -> Tuple[int, int]:
    return (year - 1, 12) if month == 1 else (year, month - 1)


def item(series: str, data: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    label, transform = SERIES[series]
    values = _monthly(data)
    if not values:
        return None
    year, month = max(values)                       # the latest release, whatever order BLS sent
    value = values[(year, month)]
    prev = values.get(_prev_month(year, month))     # the month before exactly, never an older one
    change = None if prev is None else round(value - prev, 4)
    mom = yoy = None
    if transform == "index":
        if prev:
            mom = round((value / prev - 1) * 100, 4)
        year_ago = values.get((year - 1, month))
        if year_ago:
            yoy = round((value / year_ago - 1) * 100, 4)
    return {"id": series, "label": label, "group": "bls", "value": value, "prev": prev, "change": change,
            "mom": mom, "yoy": yoy, "as_of": f"{year:04d}-{month:02d}-01", "period": f"{MONTHS[month - 1]} {year}",
            "units": UNITS[transform], "kind": "print", "source": "BLS"}


def parse(payload: Any) -> List[Dict[str, Any]]:
    if not isinstance(payload, dict):
        raise BlsError("BLS returned a non-object payload")
    if payload.get("status") != "REQUEST_SUCCEEDED":
        msg = "; ".join(str(m) for m in payload.get("message") or []) or "no message"
        raise BlsError(f"BLS {payload.get('status') or 'unknown status'}: {msg}"[:200])
    by_id = {s.get("seriesID"): s.get("data") for s in (payload.get("Results") or {}).get("series") or []
             if isinstance(s, dict)}
    items = [it for sid in SERIES if (it := item(sid, by_id.get(sid) or []))]
    if not items:
        raise BlsError("BLS returned no usable observations")
    return items


async def fetch(now: Optional[float] = None) -> Dict[str, Any]:
    """One batched POST for every series. Raises on any failure (the caller keeps the old section)."""
    now = time.time() if now is None else now
    year = time.gmtime(now).tm_year
    body = {"seriesid": list(SERIES), "startyear": str(year - 2), "endyear": str(year)}
    async with make_client(timeout=30) as client:
        # attempts=1: a retry would spend another of the 25 daily queries.
        r = await request(client, "POST", URL, json=body, attempts=1, source="BLS")
        if r.status_code >= 400:
            raise BlsError(f"BLS HTTP {r.status_code}")
        try:
            payload = r.json()
        except ValueError as exc:
            raise BlsError("BLS returned non-JSON") from exc
    return {"items": parse(payload), "source": SOURCE, "kind": "print"}
