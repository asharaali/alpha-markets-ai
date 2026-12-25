"""Paper record for game-sheet picks: price locked when first seen, graded by Kalshi's own settlement.

One pick per game, never edited, so the games are independent and nothing can be cherry-picked.
PROVEN needs MIN_PICKS settled picks AND a 95% interval on profit per dollar that is above zero.
"""
from __future__ import annotations

import math
import time
from typing import Any, Dict, Iterable, List, Optional

from app.risk import fees
from app.tracking import store

MIN_PICKS = 150
MIN_FAIL = 40
_DDL = """CREATE TABLE IF NOT EXISTS paper_picks (
    event TEXT PRIMARY KEY, sport TEXT NOT NULL, league TEXT, matchup TEXT, selection TEXT NOT NULL,
    ticker TEXT NOT NULL, side TEXT NOT NULL, price REAL NOT NULL, model REAL, book REAL, max_price REAL,
    start REAL NOT NULL, created_at REAL NOT NULL, payout REAL, settled_at REAL)"""


def _conn():
    store.init()
    c = store.connection()
    c.execute(_DDL)
    return c


def record(sheets: Iterable[Dict[str, Any]], *, now: Optional[float] = None) -> int:
    now = time.time() if now is None else now
    _conn()
    n = 0
    with store.transaction() as conn:
        for s in sheets:
            p = s.get("pick")
            if not p or not s.get("start") or s["start"] <= now:
                continue
            n += conn.execute(
                "INSERT OR IGNORE INTO paper_picks (event,sport,league,matchup,selection,ticker,side,price,model,"
                "book,max_price,start,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (s["id"], s["sport"], s["league"], s["matchup"], p["selection"], p["ticker"], p["side"], p["price"],
                 p["model"], p["book"], p["max_price"], s["start"], now)).rowcount
    return n


def profit_per_dollar(price: float, payout: float) -> float:
    return (payout - price - fees.fee_per_contract(price)) / price


async def grade(*, now: Optional[float] = None, limit: int = 30) -> int:
    from app.core.http import make_client
    from app.data.sports import kalshi_prices

    now = time.time() if now is None else now
    due = [dict(r) for r in _conn().execute(
        "SELECT event, ticker, side FROM paper_picks WHERE payout IS NULL AND start < ? ORDER BY start LIMIT ?",
        (now - 2 * 3600, limit))]
    done = 0
    async with make_client(timeout=20) as client:
        for d in due:
            try:
                yes = await kalshi_prices.settlement(client, d["ticker"])
            except Exception:  # noqa: BLE001 - try again next run
                continue
            if yes is None:
                continue
            with store.transaction() as conn:
                conn.execute("UPDATE paper_picks SET payout=?, settled_at=? WHERE event=?",
                             (yes if d["side"] == "yes" else 1.0 - yes, now, d["event"]))
            done += 1
    return done


def assess(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    r = [profit_per_dollar(x["price"], x["payout"]) for x in rows if x["payout"] is not None]
    n = len(r)
    out: Dict[str, Any] = {"picks": len(rows), "settled": n, "won": sum(1 for x in rows if (x["payout"] or 0) > 0.5),
                           "needed": MIN_PICKS, "roi": None, "ci95": None, "state": "WATCHING"}
    if not n:
        return out
    mean = sum(r) / n
    out["roi"] = round(mean, 4)
    if n > 1:
        half = 1.96 * math.sqrt(sum((x - mean) ** 2 for x in r) / (n - 1) / n)
        out["ci95"] = [round(mean - half, 4), round(mean + half, 4)]
        if n >= MIN_PICKS and mean - half > 0:
            out["state"] = "PROVEN"
        elif n >= MIN_FAIL and mean + half < 0:
            out["state"] = "FAILING"
    return out


def report(recent: int = 25) -> Dict[str, Any]:
    rows = [dict(r) for r in _conn().execute("SELECT * FROM paper_picks ORDER BY created_at DESC")]
    return {"sports": {s: assess([r for r in rows if r["sport"] == s]) for s in ("nfl", "soccer", "tennis")},
            "recent": rows[:recent]}
