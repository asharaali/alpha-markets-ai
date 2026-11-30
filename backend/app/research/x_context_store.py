"""X-context pushes: the scheduled routine's per-game X research, validated and stored.

POST /api/research/x-context hands a payload here. `validate` turns it into a clean dict
against a strict whitelist; `save` writes it to the app's SQLite database (settings.DB_PATH,
the same alpha.db as everything else) as:

  x_context_latest   one row per game_id: the current snapshot. A push whose as_of is OLDER
                     than the stored one does not replace it (out-of-order delivery).
  x_context_history  append-only copy of every accepted push per game, for later evaluation.
                     Capped at HISTORY_KEEP_PER_GAME rows per game and HISTORY_MAX_AGE_S.

Nothing here touches predictions or probabilities. Unknown keys are dropped at every level so
an account id or any extra field cannot be stored, and a newer routine sending extra fields
does not break an older server. Strings are capped, numbers must be finite (booleans are not
numbers), X post URLs must be https status URLs on x.com / twitter.com and are stored in a
canonical form without query string or fragment.

as_of resolution: a game's own `as_of` wins; if omitted, the payload-level `as_of` is used; if
both are missing the push is rejected. Server receive time is never substituted, because that
would make old research look fresh. as_of more than MAX_FUTURE_SKEW_S in the future is rejected
(it would never go stale).

Staleness: a snapshot is STALE when now - as_of > STALE_AFTER_S (45 minutes). as_of (when the
research was current), not received_at, drives it.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import time
from contextlib import closing
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import urlsplit

from app.tracking import store

SCHEMA = 1
MAX_BODY_BYTES = 256_000
STALE_AFTER_S = 45 * 60
MAX_FUTURE_SKEW_S = 600

MAX_GAMES = 64
MAX_POSTS = 25
MAX_PLAYERS = 40
MAX_GAME_ID = 64
MAX_SUMMARY = 2000
MAX_URL = 300
MAX_POSTED_AT = 40
MAX_PLAYER = 80
MAX_TEAM = 8
MAX_POSITION = 8
MAX_NOTE = 300
MAX_HARD_NEWS_TEXT = 500

HISTORY_KEEP_PER_GAME = 200
HISTORY_MAX_AGE_S = 30 * 86400

X_HOSTS = {"x.com", "www.x.com", "twitter.com", "www.twitter.com", "mobile.x.com",
           "mobile.twitter.com"}
# /<handle>/status/<id>, /i/status/<id>, /i/web/status/<id>; optional trailing slash.
_STATUS_PATH = re.compile(r"^/(?:i/web|i|[A-Za-z0-9_]{1,15})/status/[0-9]{1,25}/?$")
# Short lowercase token: status ("out", "questionable", ...) and direction ("toward_opponent").
_TOKEN = re.compile(r"^[a-z][a-z0-9_]{0,31}$")

DDL = """
CREATE TABLE IF NOT EXISTS x_context_latest (
    game_id        TEXT PRIMARY KEY,
    as_of          REAL NOT NULL,
    received_at    REAL NOT NULL,
    summary        TEXT NOT NULL DEFAULT '',
    posts_json     TEXT NOT NULL,
    features_json  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS x_context_history (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id        TEXT NOT NULL,
    as_of          REAL NOT NULL,
    received_at    REAL NOT NULL,
    summary        TEXT NOT NULL DEFAULT '',
    posts_json     TEXT NOT NULL,
    features_json  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_x_context_history_game ON x_context_history(game_id, id);
CREATE INDEX IF NOT EXISTS idx_x_context_history_received ON x_context_history(received_at);
"""


class InvalidXContext(ValueError):
    """The push does not match the schema; the message is safe to return to the caller."""


# ------------------------------------------------------------------ validation

def _num(v: Any, field: str, *, lo: Optional[float] = None,
         hi: Optional[float] = None) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise InvalidXContext(f"{field} must be a number")
    f = float(v)
    if not math.isfinite(f):
        raise InvalidXContext(f"{field} must be finite")
    if (lo is not None and f < lo) or (hi is not None and f > hi):
        raise InvalidXContext(f"{field} must be between {lo} and {hi}")
    return f


def _text(v: Any, field: str, cap: int, *, required: bool = False) -> str:
    if v is None:
        if required:
            raise InvalidXContext(f"{field} is required")
        return ""
    if not isinstance(v, str):
        raise InvalidXContext(f"{field} must be a string")
    s = v.strip()
    if required and not s:
        raise InvalidXContext(f"{field} must be non-empty")
    if len(s) > cap:
        raise InvalidXContext(f"{field} is longer than {cap} characters")
    return s


def _token(v: Any, field: str) -> Optional[str]:
    """Optional short lowercase token. Case/spaces/hyphens are normalised; anything else is 422."""
    if v is None:
        return None
    if not isinstance(v, str):
        raise InvalidXContext(f"{field} must be a string")
    t = re.sub(r"[\s\-]+", "_", v.strip().lower())
    if not t:
        return None
    if not _TOKEN.match(t):
        raise InvalidXContext(f"{field} must be a short lowercase token")
    return t


def _obj(v: Any, field: str) -> Dict[str, Any]:
    if not isinstance(v, dict):
        raise InvalidXContext(f"{field} must be an object")
    return v


def _list(v: Any, field: str, cap: int) -> List[Any]:
    if v is None:
        return []
    if not isinstance(v, list):
        raise InvalidXContext(f"{field} must be a list")
    if len(v) > cap:
        raise InvalidXContext(f"{field} may hold at most {cap} items")
    return v


def _as_of(v: Any, field: str, now: float) -> float:
    f = _num(v, field, lo=0.0)
    if f <= 0:
        raise InvalidXContext(f"{field} must be a positive UNIX timestamp")
    if f > now + MAX_FUTURE_SKEW_S:
        raise InvalidXContext(f"{field} is in the future")
    return f


def _post_url(v: Any, field: str) -> str:
    raw = _text(v, field, MAX_URL, required=True)
    if any(c.isspace() or ord(c) < 32 for c in raw):
        raise InvalidXContext(f"{field} must not contain whitespace")
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError as exc:
        raise InvalidXContext(f"{field} is not a valid URL") from exc
    if parts.scheme.lower() != "https":
        raise InvalidXContext(f"{field} must be an https URL")
    host = (parts.hostname or "").lower()
    if parts.username or parts.password or port is not None or host not in X_HOSTS:
        raise InvalidXContext(f"{field} must be an x.com or twitter.com post URL")
    if not _STATUS_PATH.match(parts.path):
        raise InvalidXContext(f"{field} must be an X post (status) URL")
    return f"https://{host}{parts.path.rstrip('/')}"   # canonical: no query, no fragment


def _post(p: Any, field: str) -> Dict[str, Any]:
    p = _obj(p, field)
    out: Dict[str, Any] = {"url": _post_url(p.get("url"), f"{field}.url")}
    posted_at = _text(p.get("posted_at"), f"{field}.posted_at", MAX_POSTED_AT)
    if posted_at:
        out["posted_at"] = posted_at
    return out


def _player(p: Any, field: str) -> Dict[str, Any]:
    p = _obj(p, field)
    out: Dict[str, Any] = {"player": _text(p.get("player"), f"{field}.player", MAX_PLAYER,
                                           required=True)}
    team = _text(p.get("team"), f"{field}.team", MAX_TEAM)
    if team:
        out["team"] = team.upper()
    status = _token(p.get("status"), f"{field}.status")
    if status:
        out["status"] = status
    position = _text(p.get("position"), f"{field}.position", MAX_POSITION)
    if position:
        out["position"] = position.upper()
    if "starter" in p and p["starter"] is not None:
        if not isinstance(p["starter"], bool):
            raise InvalidXContext(f"{field}.starter must be a boolean")
        out["starter"] = p["starter"]
    return out


def _signal(v: Any, field: str, *, with_note: bool) -> Optional[Dict[str, Any]]:
    if v is None:
        return None
    v = _obj(v, field)
    out: Dict[str, Any] = {}
    direction = _token(v.get("direction"), f"{field}.direction")
    if direction:
        out["direction"] = direction
    if v.get("score") is not None:
        out["score"] = round(_num(v["score"], f"{field}.score", lo=-1.0, hi=1.0), 4)
    if with_note:
        note = _text(v.get("note"), f"{field}.note", MAX_NOTE)
        if note:
            out["note"] = note
    return out or None


def _features(v: Any, field: str) -> Dict[str, Any]:
    f = _obj(v, field) if v is not None else {}
    hard_news = f.get("hard_news", False)
    if hard_news is None:
        hard_news = False
    if not isinstance(hard_news, bool):
        raise InvalidXContext(f"{field}.hard_news must be a boolean")
    hard_news_text = _text(f.get("hard_news_text"), f"{field}.hard_news_text",
                           MAX_HARD_NEWS_TEXT)
    if hard_news and not hard_news_text:
        raise InvalidXContext(f"{field}.hard_news_text is required when hard_news is true")
    return {
        "injuries": [_player(p, f"{field}.injuries[{i}]") for i, p in
                     enumerate(_list(f.get("injuries"), f"{field}.injuries", MAX_PLAYERS))],
        "lineup": [_player(p, f"{field}.lineup[{i}]") for i, p in
                   enumerate(_list(f.get("lineup"), f"{field}.lineup", MAX_PLAYERS))],
        "line_move_chatter": _signal(f.get("line_move_chatter"),
                                     f"{field}.line_move_chatter", with_note=True),
        "sentiment": _signal(f.get("sentiment"), f"{field}.sentiment", with_note=False),
        "hard_news": hard_news,
        "hard_news_text": hard_news_text,
    }


def _game(g: Any, i: int, default_as_of: Optional[float], now: float) -> Dict[str, Any]:
    field = f"games[{i}]"
    g = _obj(g, field)
    game_id = _text(g.get("game_id"), f"{field}.game_id", MAX_GAME_ID, required=True)
    if g.get("as_of") is not None:
        as_of = _as_of(g["as_of"], f"{field}.as_of", now)
    elif default_as_of is not None:
        as_of = default_as_of
    else:
        raise InvalidXContext(f"{field}.as_of is required when the payload has no as_of")
    return {
        "game_id": game_id,
        "as_of": as_of,
        "summary": _text(g.get("summary"), f"{field}.summary", MAX_SUMMARY),
        "posts": [_post(p, f"{field}.posts[{j}]") for j, p in
                  enumerate(_list(g.get("posts"), f"{field}.posts", MAX_POSTS))],
        "features": _features(g.get("features"), f"{field}.features"),
    }


def validate(payload: Any, *, now: Optional[float] = None) -> Dict[str, Any]:
    """Clean copy of a push, or InvalidXContext. Unknown keys are dropped at every level."""
    now = time.time() if now is None else now
    if not isinstance(payload, dict):
        raise InvalidXContext("body must be a JSON object")
    if isinstance(payload.get("schema"), bool) or payload.get("schema") != SCHEMA:
        raise InvalidXContext(f"schema must be {SCHEMA}")
    games = payload.get("games")
    if not isinstance(games, list) or not games:
        raise InvalidXContext("games must be a non-empty list")
    if len(games) > MAX_GAMES:
        raise InvalidXContext(f"games may hold at most {MAX_GAMES} items")
    top_as_of = (_as_of(payload["as_of"], "as_of", now)
                 if payload.get("as_of") is not None else None)
    clean = [_game(g, i, top_as_of, now) for i, g in enumerate(games)]
    ids = [g["game_id"] for g in clean]
    if len(set(ids)) != len(ids):
        raise InvalidXContext("each game_id may appear once per push")
    out: Dict[str, Any] = {"schema": SCHEMA, "games": clean}
    if top_as_of is not None:
        out["as_of"] = top_as_of
    return out


# --------------------------------------------------------------------- storage

def _connect() -> sqlite3.Connection:
    """A short-lived connection to settings.DB_PATH with the x-context tables present.

    Deliberately not the thread-local store.connection(): pushes are rare, and a fresh
    connection always follows the configured DB_PATH (tests point it at a temp file). The
    CREATE ... IF NOT EXISTS script is cheap enough to run on every connect.
    """
    conn = store._connect()
    try:
        conn.executescript(DDL)
    except Exception:
        conn.close()
        raise
    return conn


def save(clean: Dict[str, Any], *, now: Optional[float] = None) -> Dict[str, Any]:
    """Write a validated push: upsert latest (newer-or-equal as_of wins), append history, trim."""
    now = time.time() if now is None else now
    rows = [(g["game_id"], g["as_of"], now, g["summary"],
             json.dumps(g["posts"], separators=(",", ":")),
             json.dumps(g["features"], separators=(",", ":")))
            for g in clean["games"]]
    with closing(_connect()) as conn:
        with conn:   # one transaction for the whole push
            conn.executemany(
                "INSERT INTO x_context_history (game_id, as_of, received_at, summary, "
                "posts_json, features_json) VALUES (?, ?, ?, ?, ?, ?)", rows)
            conn.executemany(
                "INSERT INTO x_context_latest (game_id, as_of, received_at, summary, "
                "posts_json, features_json) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(game_id) DO UPDATE SET as_of=excluded.as_of, "
                "received_at=excluded.received_at, summary=excluded.summary, "
                "posts_json=excluded.posts_json, features_json=excluded.features_json "
                "WHERE excluded.as_of >= x_context_latest.as_of", rows)
            for r in rows:
                conn.execute(
                    "DELETE FROM x_context_history WHERE game_id = ? AND id NOT IN ("
                    "SELECT id FROM x_context_history WHERE game_id = ? "
                    "ORDER BY id DESC LIMIT ?)", (r[0], r[0], HISTORY_KEEP_PER_GAME))
            conn.execute("DELETE FROM x_context_history WHERE received_at < ?",
                         (now - HISTORY_MAX_AGE_S,))
    return {"stored": True, "games": len(rows), "received_at": now}


def status_for(row: Optional[Dict[str, Any]], now: Optional[float] = None) -> str:
    """"LIVE" or "STALE" for a stored row (callers map a missing row to "OFF")."""
    now = time.time() if now is None else now
    if not row or row.get("as_of") is None:
        return "STALE"
    return "STALE" if now - float(row["as_of"]) > STALE_AFTER_S else "LIVE"


def _decode(r: sqlite3.Row, now: float) -> Dict[str, Any]:
    row = {"game_id": r["game_id"], "as_of": r["as_of"], "received_at": r["received_at"],
           "summary": r["summary"], "posts": json.loads(r["posts_json"]),
           "features": json.loads(r["features_json"])}
    row["age_s"] = round(now - row["as_of"], 1)
    row["status"] = status_for(row, now)
    row["stale"] = row["status"] == "STALE"
    return row


def latest_by_game_ids(ids: Iterable[str], *, now: Optional[float] = None
                       ) -> Dict[str, Dict[str, Any]]:
    """Latest snapshot per requested game_id; ids with no row are simply absent."""
    now = time.time() if now is None else now
    wanted = sorted({i for i in ids if isinstance(i, str) and i})
    if not wanted:
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    with closing(_connect()) as conn:
        for start in range(0, len(wanted), 500):   # stay under SQLite's variable limit
            chunk = wanted[start:start + 500]
            marks = ",".join("?" * len(chunk))
            for r in conn.execute(
                    f"SELECT * FROM x_context_latest WHERE game_id IN ({marks})", chunk):
                out[r["game_id"]] = _decode(r, now)
    return out


def latest(game_id: str, *, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    return latest_by_game_ids([game_id], now=now).get(game_id)


def history(game_id: str, *, limit: int = 50) -> List[Dict[str, Any]]:
    """Accepted pushes for one game, newest first (for evaluation and tests)."""
    with closing(_connect()) as conn:
        rows = conn.execute(
            "SELECT * FROM x_context_history WHERE game_id = ? ORDER BY id DESC LIMIT ?",
            (game_id, int(limit))).fetchall()
    return [{"game_id": r["game_id"], "as_of": r["as_of"], "received_at": r["received_at"],
             "summary": r["summary"], "posts": json.loads(r["posts_json"]),
             "features": json.loads(r["features_json"])} for r in rows]
