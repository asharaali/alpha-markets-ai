"""ESPN's public NFL injuries + scoreboard feeds (unofficial, no key), for Board card display.

DISPLAY ONLY. Nothing here feeds the model, the ensemble, the strategies or the evidence record:
the Board shows these next to a card, and the card's probabilities are computed exactly as
without them.

Shape of the work:
- `refresh()` is the scheduler job (`espn_nfl_refresh`, every 5 minutes). It decides what is
  due, fetches it through app.core.http, parses it in a worker thread (the injuries feed is
  ~9 MB raw) and writes one small atomic JSON file. A failed source keeps its previous data
  and records the error; the job never raises for a source failure.
- `read_async()` is the request path: a file read + parse in a worker thread, memoised on the
  file's mtime/size, so a handler never fetches and never parses on the event loop.
- `attach()` is pure: card dicts in, card dicts out with `injuries` / `live` added and the
  "no injury report" missing-note rewritten only where ESPN actually has data.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple
from zoneinfo import ZoneInfo

import httpx

from app.config import settings
from app.core.http import make_client, request
from app.data import teams
from app.data.sports.espn import BASE, SOURCE, UA, _epoch, _int

INJURIES_URL = f"{BASE}/football/nfl/injuries"
SCOREBOARD_URL = f"{BASE}/football/nfl/scoreboard"
PATH = Path(settings.CACHE_DIR) / "espn_nfl.json"
ET = ZoneInfo("America/New_York")

INJURIES_EVERY_S = 1800          # the 9 MB feed: at most every 30 min
SCOREBOARD_LIVE_EVERY_S = 300    # a game today or in progress: every job run (5 min)
SCOREBOARD_IDLE_EVERY_S = 1800   # no game today: relax to 30 min
STALE_AFTER_S = 12 * 3600        # injuries (and non-live scoreboard rows) older than this: STALE
LIVE_STALE_AFTER_S = 900         # an in-progress score older than 15 min is not "live"
MAX_BYTES = 30 * 1024 * 1024     # refuse to parse anything bigger than this
NOTE_MAX = 160
MAX_PER_TEAM = 60
DISPLAY_ONLY = "Display only, not in the model."

# The note build_cards adds when the game context has no injury report. Matched exactly here.
INJURY_UNKNOWN_NOTE = ("No injury report reached this game. Availability is unknown, not "
                       "assumed healthy.")

# "Active" in ESPN's injuries feed means the player is back / healthy: NOT injured. Listing him
# would be wrong, so Active is excluded. Every other status is kept, most severe first.
EXCLUDED_STATUSES = {"active"}
_SEVERITY = {"out": 0, "injured reserve": 1, "doubtful": 2, "questionable": 3}


def _err(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:200]


def _short(text: Any, limit: int = NOTE_MAX) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[: limit - 1].rstrip() + "…"


def team_code(abbr: Any = None, name: Any = None) -> Optional[str]:
    """ESPN abbreviation / display name -> our canonical code (WSH->WAS, LAR->LA, JAC->JAX)."""
    return teams.resolve(abbr) or teams.resolve(name)


# ---- parsing (pure; called inside a worker thread) ----------------------------------------

def parse_injuries(payload: Mapping[str, Any]) -> Tuple[Dict[str, List[Dict[str, Any]]], List[str]]:
    """{team_code: [player...]} for every team IN the feed (an empty list means ESPN lists no
    injured players for that team), plus display names that did not map to a team code."""
    out: Dict[str, List[Dict[str, Any]]] = {}
    unmapped: List[str] = []
    for t in payload.get("injuries") or []:
        if not isinstance(t, dict):
            continue
        entries = [e for e in t.get("injuries") or [] if isinstance(e, dict)]
        abbr = next((((e.get("athlete") or {}).get("team") or {}).get("abbreviation")
                     for e in entries if ((e.get("athlete") or {}).get("team") or {}).get("abbreviation")),
                    None)
        code = team_code(abbr, t.get("displayName"))
        if code is None:
            unmapped.append(str(t.get("displayName") or abbr or "?")[:60])
            continue
        players = []
        for e in entries:
            status = str(e.get("status") or "").strip()
            if not status or status.lower() in EXCLUDED_STATUSES:
                continue
            a = e.get("athlete") or {}
            details = e.get("details") if isinstance(e.get("details"), dict) else {}
            players.append({
                "player": _short(a.get("displayName") or a.get("shortName") or "?", 60),
                "short": _short(a.get("shortName") or a.get("displayName") or "?", 40),
                "pos": _short((a.get("position") or {}).get("abbreviation") or "", 6),
                "status": _short(status, 24),
                "note": _short(e.get("shortComment") or ""),
                "date": e.get("date") if isinstance(e.get("date"), str) else None,
                "injury": _short(details.get("type") or "", 30) or None,
            })
        players.sort(key=lambda p: (_SEVERITY.get(p["status"].lower(), 9), p["player"]))
        out.setdefault(code, []).extend(players[:MAX_PER_TEAM])
    return out, unmapped


def _detail(st: Mapping[str, Any], state: str) -> str:
    t = st.get("type") or {}
    short = str(t.get("shortDetail") or t.get("detail") or "")
    if state == "in":
        name = str(t.get("name") or "")
        period = _int(st.get("period")) or 0
        clock = str(st.get("displayClock") or "")
        if name == "STATUS_HALFTIME":
            return "Halftime"
        if name == "STATUS_END_PERIOD" or not clock or period < 1:
            return short[:40]
        return (f"Q{period} {clock}" if period <= 4 else f"OT {clock}")[:40]
    if state == "post":
        return (short or "Final")[:40]
    return short[:40]


def parse_scoreboard(payload: Mapping[str, Any]) -> Dict[str, Dict[str, Any]]:
    """{"AWAY@HOME": live row} keyed by our team codes."""
    games: Dict[str, Dict[str, Any]] = {}
    for e in payload.get("events") or []:
        if not isinstance(e, dict):
            continue
        comp = (e.get("competitions") or [None])[0]
        if not isinstance(comp, dict):
            continue
        sides = {c.get("homeAway"): c for c in comp.get("competitors") or [] if isinstance(c, dict)}
        if "home" not in sides or "away" not in sides:
            continue
        away = team_code(((sides["away"].get("team") or {}).get("abbreviation")),
                         (sides["away"].get("team") or {}).get("displayName"))
        home = team_code(((sides["home"].get("team") or {}).get("abbreviation")),
                         (sides["home"].get("team") or {}).get("displayName"))
        if not away or not home:
            continue
        st = comp.get("status") or e.get("status") or {}
        state = str((st.get("type") or {}).get("state") or "pre")
        if state not in ("pre", "in", "post"):
            state = "pre"
        scored = state != "pre"   # ESPN sends "0" before kickoff; that is not a score
        games[f"{away}@{home}"] = {
            "away": away, "home": home, "state": state,
            "completed": bool((st.get("type") or {}).get("completed")),
            "detail": _detail(st, state),
            "away_score": _int(sides["away"].get("score")) if scored else None,
            "home_score": _int(sides["home"].get("score")) if scored else None,
            "start": _epoch(e.get("date") or comp.get("date")),
        }
    return games


def _decode(raw: bytes, kind: str) -> Any:
    if len(raw) > MAX_BYTES:
        raise ValueError(f"{kind} payload too large ({len(raw)} bytes)")
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError(f"{kind} payload is not a JSON object")
    if kind == "injuries":
        if not isinstance(payload.get("injuries"), list):
            raise ValueError("injuries payload has no injuries list")
        return parse_injuries(payload)
    if not isinstance(payload.get("events"), list):
        raise ValueError("scoreboard payload has no events list")
    return parse_scoreboard(payload)


# ---- fetching ------------------------------------------------------------------------------

async def _get(client: httpx.AsyncClient, url: str) -> bytes:
    r = await request(client, "GET", url, attempts=3, source="espn")
    r.raise_for_status()
    return r.content


async def fetch_injuries(client: httpx.AsyncClient):
    raw = await _get(client, INJURIES_URL)
    return await asyncio.to_thread(_decode, raw, "injuries")


async def fetch_scoreboard(client: httpx.AsyncClient):
    raw = await _get(client, SCOREBOARD_URL)
    return await asyncio.to_thread(_decode, raw, "scoreboard")


# ---- cache file ----------------------------------------------------------------------------

def _empty() -> Dict[str, Any]:
    return {"source": SOURCE, "as_of": None,
            "injuries": {"as_of": None, "attempted_at": None, "teams": {}, "unmapped": []},
            "scoreboard": {"as_of": None, "attempted_at": None, "games": {}},
            "errors": {}}


def _read_file() -> Optional[Dict[str, Any]]:
    try:
        blob = json.loads(PATH.read_text())
    except (FileNotFoundError, json.JSONDecodeError, OSError, UnicodeDecodeError):
        return None
    return blob if isinstance(blob, dict) else None


def _write(blob: Dict[str, Any]) -> None:
    PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = PATH.with_suffix(f".part{os.getpid()}")
    tmp.write_text(json.dumps(blob, separators=(",", ":")))
    tmp.replace(PATH)


_memo: Dict[str, Any] = {"key": None, "blob": None}


def read() -> Optional[Dict[str, Any]]:
    """The cached blob, or None. Synchronous: call it via read_async from a handler."""
    try:
        st = PATH.stat()
    except OSError:
        return None
    key = (str(PATH), st.st_mtime_ns, st.st_size)
    if _memo["key"] == key:
        return _memo["blob"]
    blob = _read_file()
    _memo.update(key=key, blob=blob)
    return blob


async def read_async() -> Optional[Dict[str, Any]]:
    """Request-path read: never fetches, never blocks the loop, never raises."""
    try:
        return await asyncio.to_thread(read)
    except Exception:  # noqa: BLE001 - display-only data must not break a page
        return None


# ---- the job -------------------------------------------------------------------------------

def _game_day(games: Mapping[str, Mapping[str, Any]], now: float) -> bool:
    today = datetime.fromtimestamp(now, ET).date()
    for g in games.values():
        if g.get("state") == "in":
            return True
        start = g.get("start")
        if g.get("state") == "pre" and start and datetime.fromtimestamp(start, ET).date() == today:
            return True
    return False


def _due(last_attempt: Optional[float], every: float, now: float) -> bool:
    return last_attempt is None or now - last_attempt >= every


async def refresh(now: Optional[float] = None, client: Optional[httpx.AsyncClient] = None) -> Dict[str, Any]:
    """Scheduler job. Fetches what is due, keeps old data for any source that fails, writes the
    cache atomically, and returns a short summary for /api/status/jobs. Source failures are
    recorded in the summary and the cache, never raised."""
    now = time.time() if now is None else now
    blob = await asyncio.to_thread(_read_file) or _empty()
    for k, v in _empty().items():
        if v is not None and not isinstance(blob.get(k), type(v)):
            blob[k] = v
        elif isinstance(v, dict):
            for kk, vv in v.items():
                blob[k].setdefault(kk, vv)
    inj, sb, errors = blob["injuries"], blob["scoreboard"], blob["errors"]

    sb_every = (SCOREBOARD_LIVE_EVERY_S if _game_day(sb.get("games") or {}, now)
                else SCOREBOARD_IDLE_EVERY_S)
    # Due is measured from the last ATTEMPT, so a failing 9 MB feed is not retried every run.
    want_sb = _due(sb.get("attempted_at"), sb_every - 5, now)
    want_inj = _due(inj.get("attempted_at"), INJURIES_EVERY_S - 5, now)
    fetched: List[str] = []
    if not (want_sb or want_inj):
        return {"fetched": [], "errors": {k: v.get("error") for k, v in errors.items()},
                "scoreboard_every_s": sb_every}

    own = client is None
    c = client or make_client(timeout=httpx.Timeout(30.0, connect=10.0), headers=UA)
    try:
        if want_sb:
            sb["attempted_at"] = now
            try:
                sb["games"] = await fetch_scoreboard(c)
                sb["as_of"] = now
                errors.pop("scoreboard", None)
                fetched.append("scoreboard")
            except Exception as exc:  # noqa: BLE001 - keep the old games, record the error
                errors["scoreboard"] = {"error": _err(exc), "at": now}
        if want_inj:
            inj["attempted_at"] = now
            try:
                inj["teams"], inj["unmapped"] = await fetch_injuries(c)
                inj["as_of"] = now
                errors.pop("injuries", None)
                fetched.append("injuries")
            except Exception as exc:  # noqa: BLE001
                errors["injuries"] = {"error": _err(exc), "at": now}
    finally:
        if own:
            await c.aclose()

    blob["as_of"] = now
    blob["source"] = SOURCE
    await asyncio.to_thread(_write, blob)
    return {"fetched": fetched, "teams": len(inj.get("teams") or {}),
            "games": len(sb.get("games") or {}),
            "errors": {k: v.get("error") for k, v in errors.items()},
            "scoreboard_every_s": sb_every}


# ---- attaching to Board cards (display only) -----------------------------------------------

def fmt_time(ts: Optional[float]) -> str:
    if not ts:
        return "unknown time"
    d = datetime.fromtimestamp(ts, ET)
    return f"{d.strftime('%b')} {d.day} {d.strftime('%I:%M %p').lstrip('0')} ET"


def teams_from_game_id(game_id: Optional[str]) -> Optional[Tuple[str, str]]:
    """nflverse ids are SEASON_WEEK_AWAY_HOME ("2026_14_MIN_NE")."""
    parts = str(game_id or "").split("_")
    if len(parts) != 4:
        return None
    away, home = teams.resolve(parts[2]), teams.resolve(parts[3])
    return (away, home) if away and home else None


def _kickoff_epoch(kickoff: Any) -> Optional[float]:
    if isinstance(kickoff, (int, float)):
        return float(kickoff)
    return _epoch(kickoff) if isinstance(kickoff, str) else None


def _live_for(sb: Mapping[str, Any], away: str, home: str, kickoff: Any, now: float):
    g = (sb.get("games") or {}).get(f"{away}@{home}")
    as_of = sb.get("as_of")
    if not isinstance(g, dict) or not as_of:
        return None
    ko, start = _kickoff_epoch(kickoff), g.get("start")
    if ko and start and abs(ko - start) > 3 * 86400:   # another week's meeting of the pair
        return None
    age = now - as_of
    stale = age > (LIVE_STALE_AFTER_S if g.get("state") == "in" else STALE_AFTER_S)
    return {"state": g.get("state"), "completed": bool(g.get("completed")),
            "detail": g.get("detail") or "", "away_score": g.get("away_score"),
            "home_score": g.get("home_score"), "as_of": as_of, "stale": stale,
            "source": SOURCE}


def _injury_notes(away: str, home: str, block: Dict[str, Any]) -> List[str]:
    """The replacement for INJURY_UNKNOWN_NOTE. No data never becomes 'healthy'."""
    when = fmt_time(block["as_of"])
    if block["stale"]:
        return [INJURY_UNKNOWN_NOTE, f"ESPN injury data is stale (as of {when})."]
    sides = [(away, block["away"]), (home, block["home"])]
    if all(lst is None for _, lst in sides):
        return [INJURY_UNKNOWN_NOTE]
    notes = []
    for code, lst in sides:
        name = teams.display(code)
        if lst is None:
            notes.append(f"No injury report reached this game for the {name}. Availability is "
                         "unknown, not assumed healthy.")
        elif not lst:
            notes.append(f"ESPN lists no injured players for the {name} as of {when}.")
    notes.append(f"Injury report from ESPN (unofficial) as of {when}: {DISPLAY_ONLY}")
    return notes


def attach(cards: Iterable[Mapping[str, Any]], cache: Optional[Mapping[str, Any]], *,
           game_teams: Optional[Mapping[str, Tuple[str, str]]] = None,
           now: Optional[float] = None) -> List[Dict[str, Any]]:
    """New card dicts with optional `injuries` and `live`. Every model field is untouched; only
    the injury missing-note may be rewritten, and only where ESPN has data for that team."""
    now = time.time() if now is None else now
    game_teams = game_teams or {}
    inj = (cache or {}).get("injuries") if isinstance(cache, Mapping) else None
    sb = (cache or {}).get("scoreboard") if isinstance(cache, Mapping) else None
    inj = inj if isinstance(inj, Mapping) else {}
    sb = sb if isinstance(sb, Mapping) else {}
    by_team = inj.get("teams") if isinstance(inj.get("teams"), Mapping) else {}
    inj_as_of = inj.get("as_of")
    out: List[Dict[str, Any]] = []
    for card in cards:
        c = dict(card)
        gid = c.get("game_id")
        pair = game_teams.get(gid or "") or teams_from_game_id(gid)
        if not pair:
            out.append(c)
            continue
        away, home = pair
        if by_team and inj_as_of and (away in by_team or home in by_team):
            block = {"as_of": inj_as_of, "stale": now - inj_as_of > STALE_AFTER_S,
                     "source": SOURCE, "note": DISPLAY_ONLY,
                     "away_team": away, "home_team": home,
                     "away": [dict(p) for p in by_team[away]] if away in by_team else None,
                     "home": [dict(p) for p in by_team[home]] if home in by_team else None}
            c["injuries"] = block
            missing = list(c.get("missing") or [])
            if INJURY_UNKNOWN_NOTE in missing:
                i = missing.index(INJURY_UNKNOWN_NOTE)
                missing[i:i + 1] = _injury_notes(away, home, block)
                c["missing"] = missing
        live = _live_for(sb, away, home, c.get("kickoff"), now)
        if live:
            c["live"] = live
        out.append(c)
    return out
