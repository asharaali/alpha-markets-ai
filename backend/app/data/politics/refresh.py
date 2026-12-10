"""Build the Politics page on the scheduler and cache it as JSON. /api/politics only reads it.

Races are kept in their own state file: a settled race (with its pre-election prices) never
changes, so it is fetched once. Unsettled races and the race list are re-checked at most every
few hours, within a per-run call budget so a cold start cannot hammer Kalshi.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.config import settings
from app.data.politics import kalshi_politics as kp
from app.data.politics import polls

DIR = Path(settings.CACHE_DIR) / "politics"
BLOB, STATE = DIR / "politics.json", DIR / "races.json"
CALL_BUDGET = 120
SERIES_REFRESH_S = 86400
OPEN_RECHECK_S = 3 * 3600
MARKETS = {  # name -> (series, event suffix or None, open_first)
    "control_house": ("CONTROLH", "-2026", False), "control_senate": ("CONTROLS", "-2026", False),
    "next_house": ("CONTROLH", "-2028", False), "next_senate": ("CONTROLS", "-2028", False),
    "president_party": ("KXPRESPARTY", "-2028", False), "nominee_d": ("KXPRESNOMD", "-28", False),
    "nominee_r": ("KXPRESNOMR", "-28", False), "president": ("KXPRESPERSON", "-28", False),
    "approval_market": ("KXVHAPRPOTUS", None, True), "senate_seats_d": ("KXSENATESEATSD", "-27", False),
    "house_won_d": ("KXDHOUSEWON", "-26NOV03", False), "house_won_r": ("KXRHOUSEWON", "-26NOV03", False),
}
LADDERS = {"senate_seats_d", "house_won_d", "house_won_r"}


def _err(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:200]


def _write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".part{os.getpid()}")
    tmp.write_text(json.dumps(data))
    tmp.replace(path)


def _load(path: Path) -> Dict[str, Any]:
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def due(state: Dict[str, Any], now: float) -> List[str]:
    """Race series to (re)fetch this run, never-tried first, then stale unsettled ones."""
    races, tried = state.get("races") or {}, state.get("tried") or {}
    fresh, stale = [], []
    for s in state.get("series") or []:
        mine = [r for r in races.values() if r.get("series") == s]
        if not mine and s not in tried:
            fresh.append(s)
        elif all(r.get("settled") and all(c.get("pre") is not None for c in r["candidates"]) for r in mine) and mine:
            continue
        elif now - tried.get(s, 0) >= OPEN_RECHECK_S:
            stale.append(s)
    return fresh + sorted(stale, key=lambda s: tried.get(s, 0))


async def update_races(k: kp.Kalshi, state: Dict[str, Any], now: float) -> List[str]:
    errors = []
    if now - state.get("series_at", 0) >= SERIES_REFRESH_S or not state.get("series"):
        try:
            state["series"] = await k.election_series()
            state["series_at"] = now
        except Exception as exc:  # noqa: BLE001
            errors.append(f"series: {_err(exc)}")
    state.setdefault("races", {})
    state.setdefault("tried", {})
    for s in due(state, now):
        if k.calls >= CALL_BUDGET:
            break
        try:
            for ticker, race in await kp.fetch_race(k, s):
                state["races"][ticker] = race
            state["tried"][s] = now
        except Exception as exc:  # noqa: BLE001 - one race failing never blocks the rest
            errors.append(f"{s}: {_err(exc)}")
            state["tried"][s] = now
    return errors


def _map(races: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Senate and governor results by state for the map. House seats are listed, not mapped."""
    out: Dict[str, Dict[str, Any]] = {"senate": {}, "governor": {}}
    for r in races:
        if r["kind"] not in out or not r.get("state"):
            continue
        fav = r["candidates"][0] if r["candidates"] else None
        out[r["kind"]].setdefault(r["state"], []).append({
            "event": r["event"], "settled": r["settled"], "winner_party": r["winner_party"],
            "winner": next((c["name"] for c in r["candidates"] if c["won"]), None),
            "leader_party": fav["party"] if fav else None, "candidates": r["candidates"], "url": r["url"]})
    return out


def build(state: Dict[str, Any], market_events: Dict[str, Any], approval: Any, generic: Any,
          errors: Dict[str, str], *, now: float) -> Dict[str, Any]:
    today = datetime.fromtimestamp(now, tz=timezone.utc).date()
    sections: Dict[str, Any] = {}

    if not isinstance(approval, BaseException):
        clean = polls.clean(approval, "approval")
        sections["approval"] = {**polls.summarize(clean, today=today, window=polls.APPROVAL_WINDOW),
                                "subject": clean[-1]["subject"] if clean else None, "source": polls.SOURCE,
                                "kind": "our_average", "polls": clean}
    if not isinstance(generic, BaseException):
        subject, clean_g = polls.latest_subject(polls.clean(generic, "generic-ballot"))
        sections["generic"] = {**polls.summarize(clean_g, today=today, window=polls.GENERIC_WINDOW),
                               "cycle": subject, "source": polls.SOURCE, "kind": "our_average", "polls": clean_g}
    sections["watch"] = polls.watch(sections.get("approval", {}).get("polls", []),
                                    sections.get("generic", {}).get("polls", []))
    for name in ("approval", "generic"):           # the full poll lists only fed the watcher
        sections.get(name, {}).pop("polls", None)

    mk = {}
    for name, ev in market_events.items():
        if name in LADDERS:
            mk[name] = kp.ladder(ev)
        elif name == "approval_market":
            mk[name] = kp.bracket(ev)
        else:
            mk[name] = kp.outcomes(ev)
    sections["markets"] = mk

    races = sorted((state.get("races") or {}).values(), key=lambda r: (r["kind"], r["state"] or "", r["district"] or ""))
    sections["races"] = {
        "cycle": 2026, "total": len(races), "settled": sum(1 for r in races if r["settled"]),
        "series_known": len(state.get("series") or []),
        "pending": len(due(state, now)) if state.get("series") else None,
        "map": _map(races),
        "house": [r for r in races if r["kind"] == "house"],
        "record": kp.track_record(races),
    }
    return {"ready": True, "built_at": now, "sections": sections, "errors": errors,
            "sources": {"polls": polls.SOURCE, "markets": kp.SOURCE}}


async def refresh() -> Dict[str, Any]:
    now = time.time()
    state = await asyncio.to_thread(_load, STATE)
    errors: Dict[str, str] = {}
    approval, generic = await asyncio.gather(polls.fetch("approval", "trump"), polls.fetch("generic-ballot"),
                                             return_exceptions=True)
    if isinstance(approval, BaseException):
        errors["approval"] = _err(approval)
    if isinstance(generic, BaseException):
        errors["generic"] = _err(generic)

    market_events: Dict[str, Optional[Dict[str, Any]]] = {}
    async with kp.client() as c:
        k = kp.Kalshi(c)
        by_series: Dict[str, Any] = {}
        for series in sorted({v[0] for v in MARKETS.values()}):
            try:
                by_series[series] = await k.events(series, limit=8)
            except Exception as exc:  # noqa: BLE001
                by_series[series] = exc
        for name, (series, suffix, open_first) in MARKETS.items():
            payload = by_series[series]
            if isinstance(payload, BaseException):
                errors[name] = _err(payload)
                continue
            market_events[name] = kp.pick(payload, suffix, open_first=open_first)
        race_errors = await update_races(k, state, now)
    if race_errors:
        errors["races"] = "; ".join(race_errors)[:600]

    def finish() -> Dict[str, Any]:
        # JSON serialisation of every race plus the board build: off the event loop.
        _write(STATE, state)
        blob = build(state, market_events, approval, generic, errors, now=now)
        _write(BLOB, blob)
        return blob

    blob = await asyncio.to_thread(finish)
    return {"races": blob["sections"]["races"]["total"], "pending": blob["sections"]["races"]["pending"],
            "calls": k.calls, "errors": list(errors)}


def read() -> Dict[str, Any]:
    blob = _load(BLOB)
    return blob if blob else {"ready": False}
