"""Monthly credit guard for The Odds API.

The plan is metered: every /odds call costs (markets x regions) credits, 3 by default. The
snapshot job alone is ~6,500 credits a month, but user page loads, restarts and retries all
add calls on top, and nothing used to stop a bad config (a 300 s TTL, a second region) from
draining the plan in two weeks. This module decides, before every upstream call, whether a
call is allowed and how long the last result should be reused.

Policy (all thresholds in app.config, overridable by env):
  * Spend is tracked per UTC calendar month in a small state file under CACHE_DIR, so it
    survives restarts. Each response's `x-requests-last` header is what it cost; when the
    header is missing the cost model (markets x regions) is charged instead.
  * Pace: by this point of the month we may have spent budget x elapsed-fraction + an
    allowance. Ahead of pace doubles the cache TTL; more than 25% ahead quadruples it
    (capped at ODDS_MAX_TTL).
  * Off-hours: when no game the engine has asked about kicks off within the next 36 h (and
    none is in progress), the TTL stretches to >= 2 h. If any kickoff is unknown, no stretch.
  * Exhausted: spend >= ODDS_MONTHLY_BUDGET, or the provider's own `x-requests-remaining`
    header says fewer than (PLAN_TOTAL - BUDGET) credits are left. No /odds calls at all; the
    last good value is served while it is inside the stale window, else nothing. The header
    is authoritative because the billing period need not be a calendar month: while blocked
    by it, the free /sports endpoint is probed every 6 h to notice the reset.

This module never sees the API key. It stores counts and timestamps only.
"""
from __future__ import annotations

import asyncio
import calendar
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple

from app.config import settings
from app.core.logging import get_logger

log = get_logger(__name__)

PATH = Path(settings.CACHE_DIR) / "odds_budget.json"

MARKETS = "h2h,spreads,totals"
BACKOFF_STEEP_RATIO = 1.25        # spend > 1.25 x allowed pace -> x4 instead of x2
COLD_START_GAP_S = 300            # a restart may refetch, but not more than once per 5 min
PROBE_EVERY_S = 6 * 3600          # header-exhausted: free /sports probe this often
EXHAUSTED_LOG_EVERY_S = 3600      # one warning per hour while paused
GAME_LENGTH_S = 4.5 * 3600        # a game that kicked off less than this ago is in progress
KICKOFF_FORGET_S = 8 * 86400

_state: Optional[Dict[str, Any]] = None
# game_id -> kickoff epoch (None = unknown, which disables the off-hours stretch)
_kickoffs: Dict[str, Optional[float]] = {}
_last_exhausted_log = 0.0
_lock: Optional[asyncio.Lock] = None
_lock_loop: Any = None
_attempted = False


# ---------------------------------------------------------------- cost model

def cost_per_call(markets: str = MARKETS, regions: Optional[str] = None) -> int:
    """Credits one /odds call costs: number of markets x number of regions."""
    regions = settings.ODDS_REGIONS if regions is None else regions
    n_markets = len([m for m in markets.split(",") if m.strip()])
    n_regions = len([r for r in regions.split(",") if r.strip()])
    return max(1, n_markets) * max(1, n_regions)


# ---------------------------------------------------------------- calendar

def month_key(now: float) -> str:
    return datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m")


def month_bounds(now: float) -> Tuple[float, float]:
    d = datetime.fromtimestamp(now, tz=timezone.utc)
    start = datetime(d.year, d.month, 1, tzinfo=timezone.utc)
    days = calendar.monthrange(d.year, d.month)[1]
    return start.timestamp(), start.timestamp() + days * 86400


def _fmt(ts: Optional[float]) -> Optional[str]:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


# ---------------------------------------------------------------- state file

def _fresh(now: float) -> Dict[str, Any]:
    return {"month": month_key(now), "spent": 0, "calls": 0,
            "remaining": None, "used": None, "last": None, "headers_at": None,
            "last_call_at": None, "last_probe_at": None}


def _clean(raw: Any, now: float) -> Dict[str, Any]:
    out = _fresh(now)
    if not isinstance(raw, Mapping):
        return out
    if isinstance(raw.get("month"), str):
        out["month"] = raw["month"]
    for k in ("spent", "calls", "remaining", "used", "last"):
        v = raw.get(k)
        if isinstance(v, int) and not isinstance(v, bool):
            out[k] = v
    for k in ("headers_at", "last_call_at", "last_probe_at"):
        v = raw.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            out[k] = float(v)
    return out


def loaded() -> bool:
    return _state is not None


def load(now: Optional[float] = None) -> Dict[str, Any]:
    """The state, read from disk once per process (tiny file), rolled to the current month."""
    global _state
    now = time.time() if now is None else now
    if _state is None:
        raw = None
        try:
            raw = json.loads(PATH.read_text())
        except (OSError, ValueError):
            raw = None
        _state = _clean(raw, now)
    _rollover(_state, now)
    return _state


def _rollover(st: Dict[str, Any], now: float) -> None:
    key = month_key(now)
    if st["month"] != key:
        log.info("Odds API budget: new month %s (last month spent %s credits in %s calls)",
                 key, st["spent"], st["calls"])
        st.update(month=key, spent=0, calls=0)


def save() -> None:
    """Atomic write of the state file. Never raises: a read-only disk only costs persistence."""
    if _state is None:
        return
    try:
        PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = PATH.with_suffix(f".part{os.getpid()}")
        tmp.write_text(json.dumps(_state, separators=(",", ":")))
        tmp.replace(PATH)
    except OSError as exc:
        log.warning("Odds API budget state not saved: %s", exc)


def reset_for_tests() -> None:
    global _state, _last_exhausted_log, _lock, _lock_loop, _attempted
    _state = None
    _attempted = False
    _kickoffs.clear()
    _last_exhausted_log = 0.0
    _lock = None
    _lock_loop = None


def lock() -> asyncio.Lock:
    """One in-flight decision+fetch at a time (bound to the running loop)."""
    global _lock, _lock_loop
    loop = asyncio.get_running_loop()
    if _lock is None or _lock_loop is not loop:
        _lock, _lock_loop = asyncio.Lock(), loop
    return _lock


# ---------------------------------------------------------------- accounting

def parse_headers(headers: Mapping[str, Any]) -> Dict[str, Optional[int]]:
    out: Dict[str, Optional[int]] = {}
    for header, key in (("x-requests-remaining", "remaining"),
                        ("x-requests-used", "used"),
                        ("x-requests-last", "last")):
        value = headers.get(header)
        if value is None:
            out[key] = None
            continue
        try:
            out[key] = int(float(str(value).strip()))
        except ValueError:
            out[key] = None
    return out


def begin_attempt(now: Optional[float] = None) -> None:
    """Stamp an /odds attempt before it goes out, so even a timeout waits a full TTL."""
    global _attempted
    st = load(now)
    st["last_call_at"] = time.time() if now is None else now
    _attempted = True


def attempted() -> bool:
    """Whether THIS process has made an /odds attempt (False only right after a restart)."""
    return _attempted


def record_response(status: int, headers: Mapping[str, Any], *, probe: bool = False,
                    now: Optional[float] = None) -> Dict[str, Optional[int]]:
    """Account one upstream response (error responses included). Returns parsed headers."""
    now = time.time() if now is None else now
    st = load(now)
    parsed = parse_headers(headers)
    used = parsed["used"]
    if used is not None and st["used"] is not None and used < st["used"]:
        # The provider's counter went down: a new billing period started.
        log.info("Odds API budget: provider usage counter reset (%s -> %s)", st["used"], used)
        st.update(spent=0, calls=0)
    if parsed["last"] is not None:
        cost = max(0, parsed["last"])
    else:
        # No header: charge the cost model, except on the probe endpoint, which is free.
        cost = 0 if probe else cost_per_call()
    st["spent"] += cost
    if probe:
        st["last_probe_at"] = now
    else:
        st["calls"] += 1
    if any(v is not None for v in parsed.values()):
        st["headers_at"] = now
        for k in ("remaining", "used", "last"):
            if parsed[k] is not None:
                st[k] = parsed[k]
    return parsed


# ---------------------------------------------------------------- off-hours

def _epoch(kickoff: Any) -> Optional[float]:
    if not kickoff:
        return None
    try:
        dt = datetime.fromisoformat(str(kickoff).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def note_games(games: Iterable[Any], now: Optional[float] = None) -> None:
    """Remember the kickoffs of every game the engine asked about (union across callers)."""
    now = time.time() if now is None else now
    for g in games:
        gid = getattr(g, "game_id", None)
        if gid:
            _kickoffs[gid] = _epoch(getattr(g, "kickoff", None))
    for gid, k in list(_kickoffs.items()):
        if k is not None and k < now - KICKOFF_FORGET_S:
            del _kickoffs[gid]


def off_hours(now: float) -> bool:
    """True only when we KNOW no game is in progress or starting within the window."""
    if not _kickoffs or any(k is None for k in _kickoffs.values()):
        return False
    window = settings.ODDS_OFF_HOURS_WINDOW_H * 3600
    return not any(now - GAME_LENGTH_S <= k <= now + window
                   for k in _kickoffs.values() if k is not None)


# ---------------------------------------------------------------- policy

def decide(now: Optional[float] = None) -> Dict[str, Any]:
    now = time.time() if now is None else now
    st = load(now)
    budget, plan = settings.ODDS_MONTHLY_BUDGET, settings.ODDS_PLAN_TOTAL
    start, end = month_bounds(now)
    elapsed = max(0.0, now - start)
    frac = elapsed / (end - start)
    allowed = budget * frac + settings.ODDS_PACE_ALLOWANCE
    spent = st["spent"]
    headroom = max(0, plan - budget)
    # A header from before this calendar month may describe an already-reset period.
    header_fresh = st["headers_at"] is not None and st["headers_at"] >= start
    header_low = (st["remaining"] is not None and header_fresh
                  and st["remaining"] < headroom)

    base = int(settings.ODDS_CACHE_TTL)
    factor = 1
    if spent > allowed * BACKOFF_STEEP_RATIO:
        factor = 4
    elif spent > allowed:
        factor = 2
    ttl = base
    if factor > 1:
        ttl = max(base, min(base * factor, settings.ODDS_MAX_TTL))
    relaxed = off_hours(now)
    if relaxed:
        ttl = max(ttl, settings.ODDS_OFF_HOURS_TTL)

    reason = None
    if spent >= budget:
        mode, reason = "exhausted", "budget"
        reset_note = (f"budget exhausted until {_fmt(end)} "
                      f"({spent:,} of {budget:,} credits spent this month)")
        next_allowed = end
    elif header_low:
        mode, reason = "exhausted", "remaining"
        reset_note = (f"budget exhausted until the Odds API billing period resets: "
                      f"{st['remaining']:,} credits left is under the {headroom:,} headroom "
                      f"(re-checked every {PROBE_EVERY_S // 3600} h at no cost)")
        next_allowed = None
    else:
        mode = "backoff" if factor > 1 else ("off_hours" if relaxed else "normal")
        reset_note = f"budget resets {_fmt(end)}"
        last = st["last_call_at"]
        next_allowed = (last + ttl) if last is not None else now

    projected = None
    if elapsed >= 6 * 3600:
        projected = int(round(spent + spent / elapsed * max(0.0, end - now)))

    return {"mode": mode, "exhausted_by": reason, "effective_ttl_s": int(ttl),
            "backoff_factor": factor, "next_allowed_at": next_allowed,
            "reset_note": reset_note, "pace_allowed": int(allowed),
            "projected_month_end": projected, "month_end": end}


def may_call(now: float, decision: Mapping[str, Any], *, cold: bool) -> bool:
    """Whether an /odds call is allowed right now under `decision`.

    `cold` = a fresh process with nothing cached: it may refetch 5 min after the last call
    (a deploy should not cost a whole TTL of cross-check), not sooner (a crash loop must not
    burn a call per restart). Otherwise one call per effective TTL, failures included.
    """
    if decision["mode"] == "exhausted":
        return False
    last = load(now)["last_call_at"]
    if last is None:
        return True
    gap = (min(COLD_START_GAP_S, decision["effective_ttl_s"]) if cold
           else decision["effective_ttl_s"])
    return now - last >= gap


def probe_due(now: float) -> bool:
    last = load(now)["last_probe_at"]
    return last is None or now - last >= PROBE_EVERY_S


def note_exhausted(now: float, decision: Mapping[str, Any]) -> None:
    """Warn about a paused feed at most once an hour."""
    global _last_exhausted_log
    if now - _last_exhausted_log >= EXHAUSTED_LOG_EVERY_S:
        _last_exhausted_log = now
        log.warning("Odds API polling paused: %s", decision["reset_note"])


def summary(now: Optional[float] = None) -> Dict[str, Any]:
    """Budget block for quota(): counts, timestamps and policy, from memory/the state file."""
    now = time.time() if now is None else now
    st = load(now)
    d = decide(now)
    return {
        "plan_total": settings.ODDS_PLAN_TOTAL,
        "monthly_budget": settings.ODDS_MONTHLY_BUDGET,
        "month": st["month"],
        "spent_this_month": st["spent"],
        "calls_this_month": st["calls"],
        "cost_per_call": cost_per_call(),
        "pace_allowed": d["pace_allowed"],
        "projected_month_end": d["projected_month_end"],
        "mode": d["mode"],
        "exhausted_by": d["exhausted_by"],
        "backoff_factor": d["backoff_factor"],
        "effective_ttl_s": d["effective_ttl_s"],
        "next_allowed_at": d["next_allowed_at"],
        "last_call_at": st["last_call_at"],
        "reset_note": d["reset_note"],
        "state_remaining": st["remaining"],
        "state_used": st["used"],
    }
