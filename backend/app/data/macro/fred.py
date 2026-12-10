"""FRED (St. Louis Fed) series.

With FRED_API_KEY set, uses the official JSON API (fast, built for apps). Without it, or if
the API call fails, falls back to the public CSV download, which needs no key but can take
8-9s a series and throttles bursts. Concurrency is capped so a refresh of ~16 series never
fires them all at once.
"""
from __future__ import annotations

import asyncio
import csv
import io
import logging
import os
from dataclasses import asdict, dataclass
from typing import List, Optional, Tuple

from app.core.http import make_client

CSV_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"
API_URL = "https://api.stlouisfed.org/fred/series/observations"
API_ROWS = 40          # newest-first window; YoY needs 13 monthly rows, daily series skip "." days
MAX_CONCURRENT = 4

log = logging.getLogger(__name__)

# httpx logs every request URL (query string included) at INFO, and the API key rides in the
# query string, so keep those loggers at WARNING whatever the root level is (same as politics/fec).
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(max(logging.getLogger(_name).level, logging.WARNING))
_sem: Optional[asyncio.Semaphore] = None
_sem_loop = None


def _semaphore() -> asyncio.Semaphore:
    """One semaphore per event loop (refresh can run under different loops, e.g. tests)."""
    global _sem, _sem_loop
    loop = asyncio.get_running_loop()
    if _sem is None or _sem_loop is not loop:
        _sem, _sem_loop = asyncio.Semaphore(MAX_CONCURRENT), loop
    return _sem

# id: (label, group, transform) — "index" series report MoM and YoY %, "level" report change.
SERIES = {
    "DGS3MO": ("3-Month", "rates", "level"), "DGS2": ("2-Year", "rates", "level"),
    "DGS5": ("5-Year", "rates", "level"), "DGS10": ("10-Year", "rates", "level"),
    "DGS30": ("30-Year", "rates", "level"), "DFEDTARU": ("Fed funds (upper)", "rates", "level"),
    "CPIAUCSL": ("CPI", "inflation", "index"), "CPILFESL": ("Core CPI", "inflation", "index"),
    "PCEPI": ("PCE", "inflation", "index"), "PCEPILFE": ("Core PCE", "inflation", "index"),
    "PPIFIS": ("PPI", "inflation", "index"),
    "UNRATE": ("Unemployment", "jobs_growth", "level"),
    "A191RL1Q225SBEA": ("Real GDP growth (q/q ann.)", "jobs_growth", "level"),
    "SP500": ("S&P 500 (FRED close)", "fallback", "level"),
    "DCOILWTICO": ("WTI crude (FRED close)", "fallback", "level"),
    # Atlanta Fed GDPNow: quarterly; the last row is the current-quarter nowcast dated the quarter's first day.
    "GDPNOW": ("GDPNow", "nowcast", "level"),
}


def quarter_label(date: str) -> str:
    """'2026-10-01' -> 'Q4 2026'."""
    year, month = int(date[:4]), int(date[5:7])
    return f"Q{(month - 1) // 3 + 1} {year}"


def gdpnow(ind: "Indicator") -> dict:
    """The GDPNOW indicator as a labelled nowcast (a model estimate, not a print)."""
    q = quarter_label(ind.as_of)
    return {**ind.to_dict(), "label": f"GDPNow {q} (annualised real GDP growth)", "quarter": q,
            "units": "% q/q annualised", "kind": "nowcast", "source": "Atlanta Fed GDPNow via FRED"}


@dataclass
class Indicator:
    id: str
    label: str
    group: str
    value: float
    prev: Optional[float]
    change: Optional[float]
    mom: Optional[float]
    yoy: Optional[float]
    as_of: str
    kind: str = "print"
    source: str = "FRED"

    def to_dict(self):
        return asdict(self)


def parse_csv(text: str) -> List[Tuple[str, float]]:
    rows = []
    for rec in list(csv.reader(io.StringIO(text)))[1:]:
        if len(rec) < 2:
            continue
        try:
            rows.append((rec[0], float(rec[1])))
        except ValueError:
            continue          # FRED writes "." for days with no observation
    return rows


def indicator(series: str, rows: List[Tuple[str, float]]) -> Indicator:
    label, group, transform = SERIES[series]
    date, value = rows[-1]
    prev = rows[-2][1] if len(rows) > 1 else None
    mom = yoy = None
    if transform == "index":
        if prev:
            mom = round((value / prev - 1) * 100, 4)
        if len(rows) > 12 and rows[-13][1]:
            yoy = round((value / rows[-13][1] - 1) * 100, 4)
    return Indicator(id=series, label=label, group=group, value=value, prev=prev,
                     change=None if prev is None else round(value - prev, 4),
                     mom=mom, yoy=yoy, as_of=date)


def parse_api(payload: dict) -> List[Tuple[str, float]]:
    """FRED API observations (any order) -> oldest-first (date, value), skipping "." days."""
    rows = []
    for obs in payload.get("observations") or []:
        try:
            rows.append((obs["date"], float(obs["value"])))
        except (KeyError, TypeError, ValueError):
            continue
    rows.sort(key=lambda r: r[0])
    return rows


async def _fetch_api(series: str, key: str) -> List[Tuple[str, float]]:
    async with make_client(timeout=20) as client:
        try:
            r = await client.get(API_URL, params={
                "series_id": series, "api_key": key, "file_type": "json",
                "sort_order": "desc", "limit": API_ROWS})
        except Exception as exc:
            # Never let the request URL (it carries the key) reach logs or the UI.
            raise RuntimeError(f"FRED API {type(exc).__name__}") from None
        if r.status_code != 200:
            raise RuntimeError(f"FRED API HTTP {r.status_code}")
        return parse_api(r.json())


async def _fetch_csv(series: str) -> List[Tuple[str, float]]:
    # FRED rejects some custom User-Agents; a browser-like one is accepted.
    async with make_client(timeout=30, headers={"User-Agent": "Mozilla/5.0"}) as client:
        r = await client.get(CSV_URL, params={"id": series})
        r.raise_for_status()
        return parse_csv(r.text)


async def fetch(series: str) -> Indicator:
    async with _semaphore():
        key = os.getenv("FRED_API_KEY", "").strip()
        rows: List[Tuple[str, float]] = []
        if key:
            try:
                rows = await _fetch_api(series, key)
            except Exception as exc:
                log.warning("FRED API failed for %s (%s); falling back to CSV", series, exc)
        if not rows:
            rows = await _fetch_csv(series)
        if not rows:
            raise RuntimeError(f"FRED returned no observations for {series}")
        return indicator(series, rows)
