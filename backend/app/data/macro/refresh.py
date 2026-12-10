"""Build the Macro page's data on the scheduler and cache it as one JSON file.

The request path (/api/macro) only reads this file. Every source is fetched concurrently with
its failure isolated to its own section, so Yahoo rate-limiting never blanks the yields.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

from app.config import settings
from app.core.logging import get_logger
from app.data.macro import bls, cleveland, fred, kalshi_macro, quotes, sentiment

log = get_logger(__name__)

PATH = Path(settings.CACHE_DIR) / "macro.json"
RATES = ("DGS3MO", "DGS2", "DGS5", "DGS10", "DGS30", "DFEDTARU")
INFLATION = ("CPIAUCSL", "CPILFESL", "PCEPI", "PCEPILFE", "PPIFIS")
JOBS_GROWTH = ("UNRATE", "A191RL1Q225SBEA")
FALLBACK = ("SP500", "DCOILWTICO")
NOWCAST = ("GDPNOW",)

# Slow feeds (BLS: 25 queries/day/IP; Cleveland: multi-MB files) are fetched at most every
# SLOW_EVERY seconds and otherwise re-used from the previous blob. A failed attempt is not
# retried for SLOW_RETRY seconds, so even a permanent outage costs at most 12 calls/day.
SLOW_EVERY = 6 * 3600
SLOW_RETRY = 2 * 3600


def _err(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:200]


def _iso(ts: Optional[float]) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ts)) if ts else "never"


async def _slow_feed(name: str, fetch: Callable[[], Awaitable[Dict[str, Any]]], prev_value: Optional[Dict[str, Any]],
                     prev_meta: Dict[str, Any], now: float) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any], Optional[str]]:
    """Fetch a rate-limited feed only when due; otherwise re-use the previous blob's value.

    Returns (value or None, meta for blob["feeds"][name], error or None). On a failed refetch the
    previous value is kept but marked stale, never shown as live.
    """
    fetched_at = prev_meta.get("fetched_at") or 0
    attempted_at = prev_meta.get("attempted_at") or 0
    due = (prev_value is None or now - fetched_at >= SLOW_EVERY) and now - attempted_at >= SLOW_RETRY
    if not due:
        return prev_value, dict(prev_meta), prev_meta.get("error")
    try:
        value = await fetch()
    except Exception as exc:   # noqa: BLE001 - a feed never raises into the job
        log.warning("%s refresh failed: %s", name, _err(exc))
        if prev_value:
            err = f"refetch failed, showing data fetched {_iso(fetched_at)}: {_err(exc)}"[:300]
            value = {**prev_value, "stale": True}
        else:
            err, value = _err(exc), None
        return value, {"fetched_at": fetched_at or None, "attempted_at": now, "error": err}, err
    value = {**value, "fetched_at": now, "stale": False}
    return value, {"fetched_at": now, "attempted_at": now, "error": None}, None


async def build(prev: Optional[Dict[str, Any]] = None, now: Optional[float] = None) -> Dict[str, Any]:
    now = time.time() if now is None else now
    if prev is None:
        prev = await asyncio.to_thread(read)
    prev_sections = prev.get("sections") or {}
    prev_feeds = prev.get("feeds") or {}

    series = RATES + INFLATION + JOBS_GROWTH + FALLBACK + NOWCAST
    fred_res = dict(zip(series, await asyncio.gather(*(fred.fetch(s) for s in series), return_exceptions=True)))
    (bls_val, bls_meta, bls_err), (cle_val, cle_meta, cle_err) = await asyncio.gather(
        _slow_feed("bls", bls.fetch, prev_sections.get("bls"), prev_feeds.get("bls") or {}, now),
        _slow_feed("cleveland", cleveland.fetch, (prev_sections.get("nowcasts") or {}).get("inflation"),
                   prev_feeds.get("cleveland") or {}, now))
    symbols = list(quotes.SYMBOLS)
    quote_res = await asyncio.gather(*(quotes.fetch_yahoo(s) for s in symbols), quotes.fetch_btc(),
                                     return_exceptions=True)
    rec_res, fng_res = await asyncio.gather(kalshi_macro.fetch_recession(), sentiment.fetch(), return_exceptions=True)

    sections: Dict[str, Any] = {}
    errors: Dict[str, str] = {}

    def group(name, ids):
        items = [fred_res[s].to_dict() for s in ids if not isinstance(fred_res[s], BaseException)]
        failed = [f"{s}: {_err(fred_res[s])}" for s in ids if isinstance(fred_res[s], BaseException)]
        sections[name] = {"items": items, "source": "FRED", "kind": "print"}
        if failed:
            errors[name] = "; ".join(failed)

    group("rates", RATES)
    group("inflation", INFLATION)
    group("jobs_growth", JOBS_GROWTH)

    upper = fred_res["DFEDTARU"]
    if isinstance(upper, BaseException):
        errors["fed"] = "Fed odds need today's upper bound from FRED, which failed."
    else:
        try:
            sections["fed"] = (await kalshi_macro.fetch_fed(upper.value)).to_dict()
        except Exception as exc:   # noqa: BLE001 - isolate to this section
            errors["fed"] = _err(exc)

    good = [q.to_dict() for q in quote_res if not isinstance(q, BaseException)]
    bad = [f"{s}: {_err(q)}" for s, q in zip(symbols + ["BTC"], quote_res) if isinstance(q, BaseException)]
    fallback = [fred_res[s].to_dict() for s in FALLBACK if not isinstance(fred_res[s], BaseException)]
    sections["markets"] = {"quotes": good, "fallback": fallback if bad else []}
    if bad:
        errors["markets"] = "; ".join(bad)

    if isinstance(rec_res, BaseException):
        errors["recession"] = _err(rec_res)
    else:
        sections["recession"] = rec_res.to_dict()
    if isinstance(fng_res, BaseException):
        errors["sentiment"] = _err(fng_res)
    else:
        sections["sentiment"] = fng_res.to_dict()

    if bls_val:
        sections["bls"] = bls_val
    if bls_err:
        errors["bls"] = bls_err

    nowcasts: Dict[str, Any] = {}
    nc_errors = []
    gdp = fred_res["GDPNOW"]
    if isinstance(gdp, BaseException):
        nc_errors.append(f"GDPNow: {_err(gdp)}")
    else:
        try:
            nowcasts["gdpnow"] = {**fred.gdpnow(gdp), "fetched_at": now}
        except Exception as exc:   # noqa: BLE001
            nc_errors.append(f"GDPNow: {_err(exc)}")
    if cle_val:
        nowcasts["inflation"] = cle_val
    if cle_err:
        nc_errors.append(f"Cleveland Fed: {cle_err}")
    if nowcasts:
        sections["nowcasts"] = nowcasts
    if nc_errors:
        errors["nowcasts"] = "; ".join(nc_errors)

    return {"ready": True, "built_at": now, "sections": sections, "errors": errors,
            "feeds": {"bls": bls_meta, "cleveland": cle_meta},
            "bls_fetched_at": bls_meta.get("fetched_at"), "cleveland_fetched_at": cle_meta.get("fetched_at")}


async def refresh() -> Dict[str, Any]:
    """Scheduler job: build and write atomically. Returns a short summary for /api/status/jobs."""
    blob = await build()
    PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = PATH.with_suffix(f".part{os.getpid()}")
    tmp.write_text(json.dumps(blob))
    tmp.replace(PATH)
    return {"sections": len(blob["sections"]), "errors": list(blob["errors"])}


def read() -> Dict[str, Any]:
    try:
        return json.loads(PATH.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {"ready": False}
