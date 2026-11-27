"""Poll watcher and our own polling averages, from VoteHub's free public poll list.

The average is deliberately simple and written down here so it can be checked by hand:
  * window: polls whose field period ended in the last WINDOW days (generic ballot: wider);
  * one poll per pollster: its most recent (ties: bigger sample);
  * internal / partisan-sponsored polls are dropped;
  * weight = sqrt(min(n, 3000)) * 0.5 ** (age_days / HALF_LIFE).
It is OUR average, not VoteHub's, RCP's or Silver Bulletin's, so it will not match the number a
Kalshi approval market settles on; the page labels it that way.
"""
from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.core.http import make_client

BASE = "https://api.votehub.com/polls"
SOURCE = "VoteHub"
HALF_LIFE = 7.0
APPROVAL_WINDOW, GENERIC_WINDOW = 14, 30
SERIES_DAYS = 180
WATCH_LIMIT = 25
DORMANT_DAYS = 14
MAX_N = 3000

# VoteHub's answer labels per poll type -> our two sides.
SIDES = {"approval": ("Approve", "Disapprove"), "generic-ballot": ("Dem", "Rep")}


def _d(s: Any) -> Optional[date]:
    try:
        return date.fromisoformat(str(s)[:10])
    except ValueError:
        return None


def clean(polls: Iterable[Dict[str, Any]], poll_type: str) -> List[Dict[str, Any]]:
    """Normalise VoteHub rows; drop internals, partisan polls and rows missing either side."""
    a_key, b_key = SIDES[poll_type]
    out = []
    for p in polls or []:
        if not isinstance(p, dict) or p.get("internal") or p.get("partisan"):
            continue
        end = _d(p.get("end_date"))
        ans = {str(x.get("choice")): x.get("pct") for x in p.get("answers") or [] if isinstance(x, dict)}
        a, b = ans.get(a_key), ans.get(b_key)
        if end is None or a is None or b is None:
            continue
        out.append({"id": p.get("id"), "type": poll_type, "pollster": p.get("pollster") or "?",
                    "start": p.get("start_date"), "end": end.isoformat(), "n": p.get("sample_size"),
                    "pop": p.get("population"), "a": float(a), "b": float(b), "subject": p.get("subject"),
                    "url": p.get("url")})
    out.sort(key=lambda p: (p["end"], p["n"] or 0))
    return out


def average(polls: List[Dict[str, Any]], on: date, window: int) -> Optional[Dict[str, Any]]:
    """Weighted average of the latest poll per pollster ended in (on - window, on]."""
    latest: Dict[str, Dict[str, Any]] = {}
    for p in polls:
        end = date.fromisoformat(p["end"])
        if not (on - timedelta(days=window) < end <= on):
            continue
        cur = latest.get(p["pollster"])
        if cur is None or (p["end"], p["n"] or 0) > (cur["end"], cur["n"] or 0):
            latest[p["pollster"]] = p
    if not latest:
        return None
    tw = ta = tb = 0.0
    for p in latest.values():
        age = (on - date.fromisoformat(p["end"])).days
        w = math.sqrt(min(p["n"] or 400, MAX_N)) * 0.5 ** (age / HALF_LIFE)
        tw += w
        ta += w * p["a"]
        tb += w * p["b"]
    a, b = ta / tw, tb / tw
    return {"date": on.isoformat(), "a": round(a, 2), "b": round(b, 2), "net": round(a - b, 2),
            "pollsters": len(latest)}


def series(polls: List[Dict[str, Any]], *, today: date, window: int, days: int = SERIES_DAYS) -> List[Dict[str, Any]]:
    out = []
    for i in range(days, -1, -1):
        avg = average(polls, today - timedelta(days=i), window)
        if avg:
            out.append(avg)
    return out


def summarize(polls: List[Dict[str, Any]], *, today: date, window: int) -> Dict[str, Any]:
    pts = series(polls, today=today, window=window)
    now = pts[-1] if pts and pts[-1]["date"] == today.isoformat() else None
    month_ago = next((p for p in pts if p["date"] == (today - timedelta(days=30)).isoformat()), None)
    last_poll = polls[-1]["end"] if polls else None
    # No poll in two weeks (e.g. the generic ballot after election day): show the average as of
    # the last poll and say so, instead of passing one stale poll off as today's number.
    dormant = last_poll is None or (today - date.fromisoformat(last_poll)).days > DORMANT_DAYS
    final = average(polls, date.fromisoformat(last_poll), window) if last_poll else None
    return {"current": None if dormant else now, "final": final, "dormant": dormant,
            "change_30d": round(now["net"] - month_ago["net"], 2) if now and month_ago and not dormant else None,
            "series": pts, "last_poll": last_poll, "n_polls": len(polls), "window_days": window,
            "gaps": gaps(pts)}


def gaps(pts: List[Dict[str, Any]], min_days: int = 7) -> List[Dict[str, str]]:
    """Stretches with no average at all — VoteHub's list is thin in places (Jul–Oct 2026)."""
    out = []
    for a, b in zip(pts, pts[1:]):
        if (date.fromisoformat(b["date"]) - date.fromisoformat(a["date"])).days > min_days:
            out.append({"from": a["date"], "to": b["date"]})
    return out


def latest_subject(polls: List[Dict[str, Any]]) -> Tuple[Optional[str], List[Dict[str, Any]]]:
    """Generic ballot polls are tagged by cycle ('2026'); use the newest cycle only."""
    if not polls:
        return None, []
    subject = polls[-1]["subject"]
    return subject, [p for p in polls if p["subject"] == subject]


def watch(*groups: List[Dict[str, Any]], limit: int = WATCH_LIMIT) -> List[Dict[str, Any]]:
    rows = sorted((p for g in groups for p in g), key=lambda p: (p["end"], p["n"] or 0), reverse=True)
    return rows[:limit]


async def fetch(poll_type: str, subject: Optional[str] = None) -> List[Dict[str, Any]]:
    params = {"poll_type": poll_type}
    if subject:
        params["subject"] = subject
    async with make_client(timeout=30) as c:
        r = await c.get(BASE, params=params)
        r.raise_for_status()
        data = r.json()
    if not isinstance(data, list):
        raise RuntimeError("VoteHub returned an unexpected shape")
    return data
