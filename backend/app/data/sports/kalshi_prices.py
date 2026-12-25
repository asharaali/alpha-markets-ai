"""Kalshi's open winner markets for soccer and tennis, one entry per match (public data, no key)."""
from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, Dict, List, Optional

from app.config import settings
from app.core.http import get_json, make_client

# league key (app.data.sports.leagues) -> Kalshi series
SOCCER = {"epl": "KXEPLGAME", "efl": "KXEFLCHAMPIONSHIPGAME", "laliga": "KXLALIGAGAME", "seriea": "KXSERIEAGAME",
          "bundesliga": "KXBUNDESLIGAGAME", "ligue1": "KXLIGUE1GAME", "ucl": "KXUCLGAME",
          "saudi": "KXSAUDIPLGAME", "csl": "KXCHNSLGAME"}
TENNIS = {"ATP": "KXATPMATCH", "WTA": "KXWTAMATCH", "United Cup": "KXUNITEDCUPMATCH",
          "ATP Challenger": "KXATPCHALLENGERMATCH", "WTA Challenger": "KXWTACHALLENGERMATCH",
          "ITF Men": "KXITFMATCH", "ITF Women": "KXITFWMATCH"}
# Player props offered as parlay legs. Never picks: over 103 NFL games (Nov-Dec 2026) Kalshi's price
# was accurate and betting the gaps to DraftKings' line returned about -10%.
PROPS = {"KXNFLTD": "Touchdowns", "KXNFLPASSYDS": "Passing yards", "KXNFLPASSTDS": "Passing touchdowns",
         "KXNFLRSHYDS": "Rushing yards", "KXNFLRECYDS": "Receiving yards", "KXNFLREC": "Receptions"}
PROP_MIN_MID = 0.05         # touchdown props under 5c returned -53% (1,347 markets)
PROP_MAX_SPREAD = 0.05
# Kalshi publishes when it expects a match to END: scheduled start + 3h for both sports
# (checked against Premier League kickoffs, 2026-12-24).
END_OFFSET_S = 3 * 3600


def _num(v: Any) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _start(m: Dict[str, Any]) -> Optional[float]:
    iso = m.get("occurrence_datetime") or m.get("expected_expiration_time")
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp() - END_OFFSET_S
    except ValueError:
        return None


def parse(markets: List[Dict[str, Any]], league: str) -> List[Dict[str, Any]]:
    events: Dict[str, Dict[str, Any]] = {}
    for m in markets:
        start = _start(m)
        if start is None or not m.get("event_ticker"):
            continue
        e = events.setdefault(m["event_ticker"], {"event": m["event_ticker"], "league": league,
                                                  "start": start, "rules": m.get("rules_primary") or "", "sides": []})
        bid, ask = _num(m.get("yes_bid_dollars")), _num(m.get("yes_ask_dollars"))
        e["sides"].append({"ticker": m["ticker"], "name": m.get("yes_sub_title") or "",
                           "bid": bid if bid and 0 < bid < 1 else None, "ask": ask if ask and 0 < ask < 1 else None,
                           "volume": _num(m.get("volume_fp")) or 0.0})
    return sorted(events.values(), key=lambda e: e["start"])


async def fetch() -> Dict[str, Any]:
    """{"soccer": {league: [event]}, "tennis": {tour: [event]}, "errors": [...]}. Slow on purpose:
    Kalshi's public limit is a handful of calls a second."""
    out: Dict[str, Any] = {"soccer": {}, "tennis": {}, "errors": []}
    async with make_client(timeout=20) as client:
        for sport, table in (("soccer", SOCCER), ("tennis", TENNIS)):
            for key, series in table.items():
                try:
                    d = await get_json(client, f"{settings.KALSHI_BASE}/markets", source="kalshi",
                                       params={"series_ticker": series, "status": "open", "limit": 1000})
                    out[sport][key] = parse(d.get("markets") or [], key)
                except Exception as exc:  # noqa: BLE001 - one league down leaves the rest
                    out["errors"].append(f"{key}: {type(exc).__name__}")
                await asyncio.sleep(0.3)
    return out


def parse_props(markets: List[Dict[str, Any]], kind: str) -> Dict[str, List[Dict[str, Any]]]:
    """Game code (26DEC25GBCHI) -> props with a real two-sided price."""
    out: Dict[str, List[Dict[str, Any]]] = {}
    for m in markets:
        bid, ask = _num(m.get("yes_bid_dollars")), _num(m.get("yes_ask_dollars"))
        game = str(m.get("event_ticker") or "").split("-")[1:2]
        if not game or not bid or not ask or ask >= 1 or ask - bid > PROP_MAX_SPREAD + 1e-9 \
                or (bid + ask) / 2 < PROP_MIN_MID:
            continue
        out.setdefault(game[0], []).append({"ticker": m["ticker"], "kind": kind, "name": m.get("yes_sub_title") or "",
                                            "bid": bid, "price": ask})
    return out


async def fetch_props() -> Dict[str, Any]:
    """{"games": {game code: [prop]}, "errors": [...]}, likeliest first within each kind."""
    games: Dict[str, List[Dict[str, Any]]] = {}
    errors: List[str] = []
    async with make_client(timeout=20) as client:
        for series, kind in PROPS.items():
            cursor = ""
            try:
                for _ in range(8):
                    d = await get_json(client, f"{settings.KALSHI_BASE}/markets", source="kalshi",
                                       params={"series_ticker": series, "status": "open", "limit": 1000,
                                               **({"cursor": cursor} if cursor else {})})
                    for g, rows in parse_props(d.get("markets") or [], kind).items():
                        games.setdefault(g, []).extend(rows)
                    cursor = d.get("cursor") or ""
                    await asyncio.sleep(0.3)
                    if not cursor or not d.get("markets"):
                        break
            except Exception as exc:  # noqa: BLE001 - one prop type down leaves the rest
                errors.append(f"{kind}: {type(exc).__name__}")
    order = list(PROPS.values())
    for rows in games.values():
        rows.sort(key=lambda r: (order.index(r["kind"]), -r["bid"]))
    return {"games": games, "errors": errors}


async def settlement(client, ticker: str) -> Optional[float]:
    """What YES paid (0-1; a cancelled match pays a fair price in between), or None if not settled."""
    d = await get_json(client, f"{settings.KALSHI_BASE}/markets/{ticker}", source="kalshi")
    m = d.get("market") or {}
    if m.get("status") not in ("finalized", "settled"):
        return None
    value = _num(m.get("settlement_value_dollars"))
    return value if value is not None else {"yes": 1.0, "no": 0.0}.get(m.get("result"))
