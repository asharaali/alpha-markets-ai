"""Builds the game sheets on the scheduler and caches them; /api/sheets only reads the file."""
from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.config import settings
from app.core.logging import get_logger
from app.data.sports import kalshi_prices, refresh as sports
from app.data.sports.leagues import LEAGUES
from app.research import alerts, paper, sheets

log = get_logger(__name__)
PATH = Path(settings.CACHE_DIR) / "sheets.json"
AHEAD_S = 4 * 86400
MAX_TENNIS = 60


def espn_nfl_lines(blob: Optional[Dict[str, Any]]) -> Dict[tuple, Dict[str, Any]]:
    """(away, home) -> the sportsbook prices ESPN shows, for games not started."""
    from app.data import teams
    out = {}
    for g in (blob or {}).get("slate") or []:
        if g.get("book") and g["state"] == "pre":
            pair = teams.resolve(g["away"]["abbr"]), teams.resolve(g["home"]["abbr"])
            if all(pair):
                out[pair] = g["book"]
    return out


def rated(blob: Dict[str, Any]) -> bool:
    b = blob.get("backfill") or {}
    return bool(b.get("total")) and b["done"] >= 0.8 * b["total"]


async def _nfl(now: float) -> List[Dict[str, Any]]:
    from app import engine
    from app.data import espn_nfl
    from app.models import calibration

    analysis = await engine.cached_analysis()
    art = calibration.load()
    lines = espn_nfl_lines(await asyncio.to_thread(sports.read_league, "nfl"))
    out = [sheets.nfl_sheet(ctx, analysis.book_consensus.get(gid), art.market_margin_profile(), art.total_profile(),
                            espn=lines.get((ctx.game.away, ctx.game.home)))
           for gid, ctx in analysis.contexts.items()]
    try:        # injuries + score: display only
        cache = await espn_nfl.read_async()
        extra = espn_nfl.attach([{"game_id": s["id"], "kickoff": s["kickoff"]} for s in out], cache, now=now) if cache else []
        for s, e in zip(out, extra):
            s["injuries"], s["live"] = e.get("injuries"), e.get("live")
            s["started"] = s["started"] or bool(s["live"] and s["live"]["state"] != "pre")
    except Exception as exc:  # noqa: BLE001
        log.warning("sheets: espn attach skipped: %s", exc)
    return out


async def build(now: Optional[float] = None) -> Dict[str, Any]:
    now = time.time() if now is None else now
    errors: List[str] = []
    graded = await paper.grade(now=now)
    states = {k: v["state"] for k, v in (await asyncio.to_thread(paper.report))["sports"].items()}
    raw: List[Dict[str, Any]] = []
    try:
        raw += await _nfl(now)
    except Exception as exc:  # noqa: BLE001 - one sport down leaves the others
        errors.append(f"NFL: {type(exc).__name__}: {exc}"[:200])
    prices = await kalshi_prices.fetch()
    errors += prices["errors"]
    props = await kalshi_prices.fetch_props()
    errors += props["errors"]
    for s in raw:
        code = next((r["ticker"].split("-")[1] for r in s["rows"] if r["ticker"].count("-") >= 2), None)
        s["props"] = props["games"].get(code, []) if s["start"] and now < s["start"] < now + AHEAD_S and not s["started"] else []
    soon = lambda e: now - 3 * 3600 < e["start"] < now + AHEAD_S  # noqa: E731
    for key, events in prices["soccer"].items():
        blob = await asyncio.to_thread(sports.read_league, key) or {}
        raw += [sheets.soccer_sheet(e, blob.get("slate") or [], LEAGUES[key].label, rated=rated(blob)) for e in events if soon(e)]
    tennis = [(sum(s["volume"] for s in e["sides"]), tour, e)
              for tour, events in prices["tennis"].items() for e in events if now < e["start"] < now + AHEAD_S]
    tennis.sort(key=lambda t: -t[0])
    raw += [sheets.tennis_sheet(e, tour) for _, tour, e in tennis[:MAX_TENNIS]]

    done = [sheets.finish(s, state=states.get(s["sport"], "WATCHING"), now=now) for s in raw]
    # Picks first, then games we can actually price, then the ones with nothing to compare.
    done.sort(key=lambda s: (s["pick"] is None, all(r["fair"] is None for r in s["rows"]), s["start"] or 0))
    recorded = await asyncio.to_thread(paper.record, done, now=now)
    parlay = alerts.value_parlay(done)
    pick_alerts = await alerts.notify_picks(done, now=now)
    alerted = await alerts.notify(parlay, now=now)
    out = {"ready": True, "parlay": parlay, "alerts_on": bool(settings.NTFY_TOPIC), "built_at": now, "sheets": done, "record": await asyncio.to_thread(paper.report),
           "rule": {"min_edge_cents": sheets.MIN_EDGE * 100, "min_picks": paper.MIN_PICKS}, "errors": errors}
    PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = PATH.with_suffix(f".part{os.getpid()}")
    tmp.write_text(json.dumps(out, separators=(",", ":")))
    tmp.replace(PATH)
    return {"sheets": len(done), "picks": sum(1 for s in done if s["pick"]), "recorded": recorded,
            "graded": graded, "alerted": alerted, "pick_alerts": pick_alerts, "errors": len(errors)}


def read() -> Dict[str, Any]:
    try:
        return json.loads(PATH.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {"ready": False, "sheets": []}
