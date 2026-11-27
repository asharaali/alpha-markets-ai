"""Kalshi political markets: 2026 race results with the market's last pre-election odds, chamber
control and seat counts, 2028 markets, and the VoteHub approval bracket market. Public data.

Race series are SENATE{ST}, GOVPARTY{ST} (KXGOVPARTY{ST} for a few), HOUSE{ST}{district}; the 2026
event is `{series}-26`. A candidate market's ticker ends in D or R for the major parties; anything
else (initials, e.g. SENATENE-26-DOSB) is an independent or third-party candidate.

The pre-election price is the last hourly candle at or before CUTOFF (5am ET on election day,
before any polls opened), so the track record below is the market's call, not hindsight.
These are market prices, not our forecast.
"""
from __future__ import annotations

import asyncio
import math
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from app.config import settings
from app.core.http import make_client
from app.data.browse_market import to_price
from app.data.macro.kalshi_macro import _mid

SOURCE = "Kalshi"
CUTOFF = 1793700000          # 2026-11-03 10:00 UTC
CYCLE = "26"
COMPETITIVE = 0.85           # races whose favourite was below this are the ones worth scoring
RACE_RE = re.compile(r"^(?:(SENATE)([A-Z]{2})|(?:KX)?(GOVPARTY)([A-Z]{2})|(HOUSE)([A-Z]{2})(\d+|AL))$")
KIND = {"SENATE": "senate", "GOVPARTY": "governor", "HOUSE": "house"}
SETTLED = {"finalized", "settled", "determined"}


def race_series(series: List[Dict[str, Any]]) -> List[str]:
    return sorted({s["ticker"] for s in series if isinstance(s, dict) and RACE_RE.match(str(s.get("ticker", "")))})


def describe(series: str) -> Optional[Dict[str, Any]]:
    m = RACE_RE.match(series)
    if not m:
        return None
    if m.group(1):
        return {"kind": "senate", "state": m.group(2), "district": None}
    if m.group(3):
        return {"kind": "governor", "state": m.group(4), "district": None}
    d = m.group(7)
    return {"kind": "house", "state": m.group(6), "district": "AL" if d == "AL" else str(int(d))}


def cycle_events(payload: Dict[str, Any], cycle: str = CYCLE) -> List[Dict[str, Any]]:
    """The 2026 event(s) of a series: `-26`, plus specials such as `-26S` if Kalshi lists them."""
    pat = re.compile(rf"-{cycle}[A-Z]*$")
    return [e for e in payload.get("events") or [] if pat.search(str(e.get("event_ticker", "")))]


def _party(m: Dict[str, Any], known: Dict[str, str]) -> str:
    suffix = str(m.get("ticker", "")).rsplit("-", 1)[-1]
    if suffix in ("D", "R"):
        return suffix
    pid = (m.get("custom_strike") or {}).get("political_party") if isinstance(m.get("custom_strike"), dict) else None
    return known.get(pid or "", "I")


def pre_price(candles: Dict[str, Any], cutoff: float = CUTOFF) -> Optional[float]:
    """Last traded close at or before the cutoff; else that candle's bid/ask midpoint."""
    rows = [c for c in candles.get("candlesticks") or [] if (c.get("end_period_ts") or 0) <= cutoff]
    for c in reversed(rows):
        price = c.get("price") or {}
        close = to_price(price.get("close_dollars"))
        if close is not None:
            return close
        bid, ask = (c.get("yes_bid") or {}).get("close_dollars"), (c.get("yes_ask") or {}).get("close_dollars")
        try:
            b, a = float(bid), float(ask)
            if 0 <= b <= a <= 1 and a > 0:
                return (b + a) / 2
        except (TypeError, ValueError):
            pass
        prev = to_price(price.get("previous_dollars"))
        if prev is not None:
            return prev
    return None


def parse_race(series: str, event: Dict[str, Any], pre: Dict[str, Optional[float]]) -> Dict[str, Any]:
    """One race. `pre` maps candidate ticker -> pre-election price (may be missing)."""
    info = describe(series) or {"kind": "other", "state": None, "district": None}
    markets = [m for m in event.get("markets") or [] if isinstance(m, dict)]
    known = {}
    for m in markets:
        pid = (m.get("custom_strike") or {}).get("political_party") if isinstance(m.get("custom_strike"), dict) else None
        suffix = str(m.get("ticker", "")).rsplit("-", 1)[-1]
        if pid and suffix in ("D", "R"):
            known[pid] = suffix
    raw = {m["ticker"]: pre.get(m["ticker"]) for m in markets}
    total = sum(v for v in raw.values() if v is not None)
    have_all = markets and all(v is not None for v in raw.values()) and total > 0
    cands = []
    for m in markets:
        cands.append({"name": m.get("yes_sub_title") or m.get("ticker"), "party": _party(m, known),
                      "ticker": m["ticker"], "won": m.get("result") == "yes",
                      "pre": round(raw[m["ticker"]] / total, 4) if have_all else None,
                      "now": _mid(m)})
    cands.sort(key=lambda c: (-(c["pre"] or 0), -(c["now"] or 0)))
    settled = bool(markets) and all(m.get("status") in SETTLED for m in markets) and any(c["won"] for c in cands)
    winner = next((c for c in cands if c["won"]), None) if settled else None
    return {"series": series, "event": event.get("event_ticker"), **info, "title": event.get("title"),
            "settled": settled, "winner_party": winner["party"] if winner else None,
            "candidates": cands, "url": f"https://kalshi.com/markets/{series.lower()}"}


def _brier(cands: List[Dict[str, Any]]) -> float:
    return sum((c["pre"] - (1.0 if c["won"] else 0.0)) ** 2 for c in cands)


def track_record(races: List[Dict[str, Any]]) -> Dict[str, Any]:
    """How the market's 5am election-day odds did. Safe seats inflate any record, so the
    competitive subset (favourite under 85%) is reported beside the full one."""
    scored = [r for r in races if r.get("settled") and r["candidates"] and all(c["pre"] is not None for c in r["candidates"])]

    def stats(rs: List[Dict[str, Any]]) -> Dict[str, Any]:
        if not rs:
            return {"n": 0, "favorite_won": None, "brier": None, "logloss": None}
        fav_won = sum(1 for r in rs if max(r["candidates"], key=lambda c: c["pre"])["won"])
        ll = [-math.log(max(next(c["pre"] for c in r["candidates"] if c["won"]), 1e-4)) for r in rs]
        return {"n": len(rs), "favorite_won": round(fav_won / len(rs), 4),
                "brier": round(sum(_brier(r["candidates"]) for r in rs) / len(rs), 4),
                "logloss": round(sum(ll) / len(rs), 4)}

    competitive = [r for r in scored if max(c["pre"] for c in r["candidates"]) < COMPETITIVE]
    buckets = []
    for lo in (0.5, 0.6, 0.7, 0.8, 0.9):
        hi = lo + 0.1
        rs = [r for r in scored if lo <= max(c["pre"] for c in r["candidates"]) < (hi if hi < 1 else 1.01)]
        if rs:
            won = sum(1 for r in rs if max(r["candidates"], key=lambda c: c["pre"])["won"])
            mean = sum(max(c["pre"] for c in r["candidates"]) for r in rs) / len(rs)
            buckets.append({"lo": lo, "hi": round(hi, 1), "n": len(rs), "priced": round(mean, 4), "won": round(won / len(rs), 4)})
    upsets = []
    for r in scored:
        w = next(c for c in r["candidates"] if c["won"])
        if w["pre"] < 0.5:
            upsets.append({"series": r["series"], "kind": r["kind"], "state": r["state"], "district": r["district"],
                           "winner": w["name"], "party": w["party"], "pre": w["pre"]})
    upsets.sort(key=lambda u: u["pre"])
    return {"all": stats(scored), "competitive": stats(competitive), "buckets": buckets, "upsets": upsets,
            "unscored": sum(1 for r in races if r.get("settled")) - len(scored), "cutoff": CUTOFF}


# --- whole-event summaries ------------------------------------------------------------------

def outcomes(event: Optional[Dict[str, Any]], top: int = 8) -> Dict[str, Any]:
    """A multi-outcome market (nominee, party, control) as label/probability rows, best first."""
    if not event:
        return {}
    rows = []
    for m in event.get("markets") or []:
        settled = m.get("status") in SETTLED
        p = (1.0 if m.get("result") == "yes" else 0.0) if settled and m.get("result") in ("yes", "no") else _mid(m)
        if p is not None:
            rows.append({"label": m.get("yes_sub_title") or m.get("ticker"), "prob": round(p, 4), "ticker": m.get("ticker")})
    rows.sort(key=lambda r: -r["prob"])
    series = event.get("series_ticker") or str(event.get("event_ticker", "")).split("-")[0]
    return {"event": event.get("event_ticker"), "title": event.get("title"), "rows": rows[:top],
            "settled": bool(rows) and all(m.get("status") in SETTLED for m in event.get("markets") or []),
            "url": f"https://kalshi.com/markets/{series.lower()}", "kind": "market", "source": SOURCE}


def ladder(event: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """'At least N' ladders -> the highest N that resolved yes (or trades above 50% if open)."""
    if not event:
        return None
    best, settled = None, True
    for m in event.get("markets") or []:
        strike = m.get("floor_strike")
        if strike is None:
            continue
        done = m.get("status") in SETTLED
        settled &= done
        yes = m.get("result") == "yes" if done else (_mid(m) or 0) >= 0.5
        if yes and (best is None or strike > best):
            best = strike
    if best is None:
        return None
    return {"at_least": int(best), "settled": settled, "event": event.get("event_ticker"), "title": event.get("title")}


def bracket(event: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Approval bracket market (e.g. KXVHAPRPOTUS): rows in bracket order and the modal bracket."""
    if not event:
        return None
    rows = []
    for m in event.get("markets") or []:
        p = _mid(m)
        if p is None:
            continue
        t = str(m.get("ticker", "")).rsplit("-", 1)[-1]
        try:
            order = float(t[1:]) + (-100 if t[0] == "U" else 100 if t[0] == "T" else 0)
        except (ValueError, IndexError):
            order = 0.0
        rows.append({"label": m.get("yes_sub_title") or t, "prob": round(p, 4), "order": order})
    if not rows:
        return None
    total = sum(r["prob"] for r in rows) or 1.0
    for r in rows:
        r["prob"] = round(r["prob"] / total, 4)
    rows.sort(key=lambda r: r["order"])
    mode = max(rows, key=lambda r: r["prob"])
    return {"event": event.get("event_ticker"), "title": event.get("title"), "rows": rows, "mode": mode,
            "url": "https://kalshi.com/markets/kxvhaprpotus", "kind": "market", "source": SOURCE}


def pick(payload: Dict[str, Any], suffix: Optional[str] = None, *, open_first: bool = False) -> Optional[Dict[str, Any]]:
    events = payload.get("events") or []
    if suffix:
        events = [e for e in events if str(e.get("event_ticker", "")).endswith(suffix)]
    if open_first:
        live = [e for e in events if any(m.get("status") == "active" for m in e.get("markets") or [])]
        events = sorted(live, key=lambda e: e.get("event_ticker", "")) or events
    return events[0] if events else None


# --- fetching ---------------------------------------------------------------------------------

class Kalshi:
    """Polite public-API client: a few requests at a time, spaced, with backoff on 429."""

    def __init__(self, client, *, concurrency: int = 3, spacing: float = 0.25):
        self.c = client
        self.sem = asyncio.Semaphore(concurrency)
        self.spacing = spacing
        self.calls = 0

    async def get(self, path: str, **params) -> Dict[str, Any]:
        async with self.sem:
            for attempt in range(4):
                self.calls += 1
                r = await self.c.get(f"{settings.KALSHI_BASE}{path}", params=params)
                await asyncio.sleep(self.spacing)
                if r.status_code == 429 and attempt < 3:
                    await asyncio.sleep(2 ** (attempt + 1))
                    continue
                r.raise_for_status()
                return r.json()
        raise RuntimeError("unreachable")

    async def events(self, series: str, limit: int = 6) -> Dict[str, Any]:
        return await self.get("/events", series_ticker=series, with_nested_markets="true", limit=limit)

    async def candles(self, series: str, ticker: str, cutoff: float = CUTOFF) -> Dict[str, Any]:
        return await self.get(f"/series/{series}/markets/{ticker}/candlesticks",
                              start_ts=int(cutoff - 3 * 86400), end_ts=int(cutoff), period_interval=60)

    async def election_series(self) -> List[str]:
        return race_series((await self.get("/series", category="Elections")).get("series") or [])


def client():
    return make_client(timeout=30)


async def fetch_race(k: Kalshi, series: str) -> List[Tuple[str, Dict[str, Any]]]:
    """Every 2026 race in a series, parsed, with pre-election prices once the race has settled."""
    out = []
    for event in cycle_events(await k.events(series)):
        pre: Dict[str, Optional[float]] = {}
        if all(m.get("status") in SETTLED for m in event.get("markets") or []):
            for m in event.get("markets") or []:
                try:
                    pre[m["ticker"]] = pre_price(await k.candles(series, m["ticker"]))
                except Exception:   # noqa: BLE001 - a missing candle leaves that race unscored
                    pre[m["ticker"]] = None
        out.append((event["event_ticker"], parse_race(series, event, pre)))
    return out


def now() -> float:
    return time.time()
