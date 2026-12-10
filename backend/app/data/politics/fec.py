"""FEC (Federal Election Commission) fundraising for the races the Politics page already tracks.

Scheduler-only. `refresh()` runs on the `fec_refresh` job, reads the tracked races from the
politics state file (races.json), asks api.open.fec.gov for candidate totals one (office, state)
at a time, and writes a compact per-race summary atomically to CACHE_DIR/politics/fec.json.
/api/politics only reads that file (`section()`).

Rate limits: a key gets 1,000 requests/hour. A full refresh happens at most once per 24 h, a run
spends at most CALL_BUDGET requests (spaced), pagination is followed only when the API says there
is more than one page (capped at MAX_PAGES), and an HTTP 429 stops the run immediately: the old
data stays, marked stale, and the next run resumes where this one stopped.

The key: read from settings.FEC_API_KEY, sent only as the `api_key` query parameter, never put
into a URL string we build, and scrubbed (`scrub`) from every error string that is logged,
stored in the cache file, or returned to /api/status/jobs. No key => no network at all.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.config import settings
from app.core import http as core_http
from app.core.errors import RateLimited
from app.core.logging import get_logger
from app.data.politics import kalshi_politics as kp

log = get_logger(__name__)

# httpx logs every request URL (query string included) at INFO. Our requests carry the key in the
# query string, so never let that logger speak below WARNING, whatever the root level is.
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(max(logging.getLogger(_name).level, logging.WARNING))

URL = "https://api.open.fec.gov/v1/candidates/totals/"
SOURCE = "FEC (official filings, may lag)"
FILE = Path(settings.CACHE_DIR) / "politics" / "fec.json"
RACES_FILE = Path(settings.CACHE_DIR) / "politics" / "races.json"

CALL_BUDGET = 120          # requests per run (a full refresh needs ~ one per tracked office+state)
FULL_REFRESH_S = 86400     # a full refresh at most once a day
MAX_PAGES = 3              # per (office, state); per_page=100 makes >1 page rare
SPACING_S = 0.5            # pause between requests
PER_PAGE = 100
TOP_N = 4
KEY_MISSING = "FEC_API_KEY not set"

_SUFFIXES = {"JR", "JR.", "SR", "SR.", "II", "III", "IV", "V"}
_KEY_PARAM = re.compile(r"(api_key=)[^&\s'\"]+", re.I)


class FecError(RuntimeError):
    pass


# ---- key hygiene -----------------------------------------------------------------------------

def scrub(text: Any, key: Optional[str] = None) -> str:
    """Remove the API key from any text: the literal value, and any `api_key=...` parameter."""
    s = str(text)
    k = settings.FEC_API_KEY if key is None else key
    if k:
        s = s.replace(k, "***")
    return _KEY_PARAM.sub(r"\1***", s)


def _err(exc: BaseException) -> str:
    # AlphaError.detail (e.g. the wrapped httpx exception text) can quote a request URL: scrubbed too.
    detail = getattr(exc, "detail", None)
    return scrub(f"{type(exc).__name__}: {exc}" + (f" ({detail})" if detail else ""))[:240]


# ---- parsing ---------------------------------------------------------------------------------

def _cap(token: str) -> str:
    up = token.upper().rstrip(".")
    if up in ("JR", "SR"):
        return up.capitalize() + "."
    if token.upper() in _SUFFIXES:
        return up
    t = token.lower()
    t = "-".join("'".join(p[:1].upper() + p[1:] for p in part.split("'")) for part in t.split("-"))
    if len(t) > 2 and t.startswith("Mc"):
        t = "Mc" + t[2:3].upper() + t[3:]
    return t


def display_name(raw: Any) -> str:
    """FEC's "LAST, FIRST MIDDLE SUFFIX" -> "First Middle Last Suffix"."""
    s = " ".join(str(raw or "").split())
    if not s:
        return ""
    last, _, first = s.partition(",")
    tokens = first.split()
    suffix = [t for t in tokens if t.upper() in _SUFFIXES]
    given = [t for t in tokens if t.upper() not in _SUFFIXES]
    words = given + last.split() + suffix
    return " ".join(_cap(w) for w in words)


def money(v: Any) -> Optional[float]:
    if v is None or v == "":
        return None
    try:
        return round(float(str(v).replace(",", "")), 2)
    except (TypeError, ValueError):
        return None


def _district(office: str, d: Any) -> Optional[str]:
    """FEC district code ("00" at-large, "07"); None for Senate."""
    if office != "H":
        return None
    s = str(d or "").strip().upper()
    if s in ("", "AL", "0", "00"):
        return "00"
    return s.zfill(2) if s.isdigit() else s


def race_key(office: str, state: str, district: Optional[str]) -> str:
    return f"H-{state}-{district}" if office == "H" else f"S-{state}"


def parse(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """FEC candidates/totals results -> compact candidate rows (with office/state/district)."""
    rows = []
    for r in (payload or {}).get("results") or []:
        office = str(r.get("office") or "").upper()
        state = str(r.get("state") or "").upper()
        if office not in ("H", "S") or len(state) != 2:
            continue
        rows.append({
            "office": office, "state": state, "district": _district(office, r.get("district")),
            "name": display_name(r.get("name")), "party": str(r.get("party") or "").upper() or None,
            "incumbent": str(r.get("incumbent_challenge") or "").upper() == "I",
            "receipts": money(r.get("receipts")), "disbursements": money(r.get("disbursements")),
            "cash_on_hand": money(r.get("cash_on_hand_end_period")),
            "coverage_end_date": r.get("coverage_end_date") or None,
            "fec_id": r.get("candidate_id"),
        })
    return rows


def top(cands: Iterable[Dict[str, Any]], n: int = TOP_N) -> List[Dict[str, Any]]:
    out = sorted(cands, key=lambda c: (c.get("receipts") or 0.0), reverse=True)[:n]
    return [{k: v for k, v in c.items() if k not in ("office", "state", "district")} for c in out]


# ---- which races -----------------------------------------------------------------------------

def cycle_year() -> int:
    """The election year of the races we track (kalshi_politics.CYCLE "26" -> 2026)."""
    c = str(kp.CYCLE)
    return 2000 + int(c) if len(c) == 2 else int(c)


def targets(races_state: Dict[str, Any]) -> Dict[Tuple[str, str], List[Dict[str, Any]]]:
    """(office, state) -> the tracked races in it, each {key, office, state, district}.

    Only House and Senate races (FEC does not cover governors). One FEC request per
    (office, state) returns every district of that state.
    """
    out: Dict[Tuple[str, str], Dict[str, Dict[str, Any]]] = {}
    for r in (races_state.get("races") or {}).values():
        kind, state = r.get("kind"), str(r.get("state") or "").upper()
        if kind not in ("house", "senate") or len(state) != 2:
            continue
        office = "H" if kind == "house" else "S"
        district = _district(office, r.get("district"))
        key = race_key(office, state, district)
        out.setdefault((office, state), {})[key] = {"key": key, "office": office, "state": state, "district": district}
    return {g: sorted(v.values(), key=lambda x: x["key"]) for g, v in sorted(out.items())}


def group_id(office: str, state: str) -> str:
    return f"{office}-{state}"


def summarize(wanted: List[Dict[str, Any]], rows: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Attach FEC candidates to our tracked races by office + state + district (never by name)."""
    out = {}
    for race in wanted:
        mine = [c for c in rows if c["office"] == race["office"] and c["state"] == race["state"]
                and c["district"] == race["district"]]
        cands = top(mine)
        if not cands:
            continue
        dates = [c["coverage_end_date"] for c in cands if c.get("coverage_end_date")]
        out[race["key"]] = {**race, "candidates": cands,
                            "total_receipts": round(sum(c.get("receipts") or 0.0 for c in mine), 2),
                            "coverage_end_date": max(dates) if dates else None}
    return out


# ---- cache file ------------------------------------------------------------------------------

def _write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".part{os.getpid()}")
    tmp.write_text(json.dumps(data))
    tmp.replace(path)


def _load(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


# ---- fetching --------------------------------------------------------------------------------

class Fec:
    """Counts every request against the run's budget. The key lives only in `params`."""

    def __init__(self, client, key: str, budget: int):
        self.c, self.key, self.budget, self.calls = client, key, budget, 0

    async def page(self, office: str, state: str, page: int, year: int) -> Dict[str, Any]:
        if self.calls >= self.budget:
            raise BudgetSpent()
        if self.calls:
            await asyncio.sleep(SPACING_S)
        self.calls += 1
        params = {"api_key": self.key, "election_year": year, "office": office, "state": state,
                  "per_page": PER_PAGE, "page": page, "is_active_candidate": "true",
                  "sort": "-receipts"}
        # One attempt: a 429 raises RateLimited straight away (we stop the run), and anything
        # transient is simply retried by the next run.
        resp = await core_http.request(self.c, "GET", URL, attempts=1, source="FEC", params=params)
        if resp.status_code in (401, 403):
            raise KeyRejected(f"FEC rejected the request (HTTP {resp.status_code}); check FEC_API_KEY")
        if resp.status_code >= 400:
            raise FecError(f"FEC returned HTTP {resp.status_code}")
        try:
            return await asyncio.to_thread(json.loads, resp.content)
        except ValueError as exc:
            raise FecError("FEC returned non-JSON") from exc

    async def totals(self, office: str, state: str, year: int) -> List[Dict[str, Any]]:
        first = await self.page(office, state, 1, year)
        payloads = [first]
        try:
            pages = int(((first or {}).get("pagination") or {}).get("pages") or 1)
        except (TypeError, ValueError):
            pages = 1
        for p in range(2, min(pages, MAX_PAGES) + 1):
            payloads.append(await self.page(office, state, p, year))
        return await asyncio.to_thread(lambda: [row for pl in payloads for row in parse(pl)])


class BudgetSpent(Exception):
    pass


class KeyRejected(FecError):
    pass


def _due(groups: Iterable[str], state: Dict[str, Any], now: float) -> Tuple[List[str], bool]:
    """Groups to fetch this run, and whether this is a run in progress (or a new one).

    A full refresh starts when the last one completed >= 24 h ago. Until every group has been
    fetched since that start, each run resumes with the groups still missing. Newly tracked
    groups (never fetched) are always due.
    """
    groups = list(groups)
    done = state.get("done") or {}
    started = state.get("run_started")
    in_progress = started is not None and any(done.get(g, 0) < started for g in groups)
    if not in_progress and now - (state.get("completed_at") or 0) >= FULL_REFRESH_S:
        state["run_started"] = started = now
        in_progress = True
    if in_progress:
        due = [g for g in groups if done.get(g, 0) < started]
    else:
        due = [g for g in groups if g not in done]
    # Oldest first, so a budget-limited run always advances the stalest data.
    return sorted(due, key=lambda g: done.get(g, 0)), in_progress


async def refresh(now: Optional[float] = None) -> Dict[str, Any]:
    """The fec_refresh job body. Never raises for upstream trouble; returns a status summary."""
    now = time.time() if now is None else now
    key = settings.FEC_API_KEY
    state = await asyncio.to_thread(_load, FILE)
    if not key:
        # Off, not broken: no network. Keep any earlier data but say why nothing is updating.
        if state.get("status") != "key_missing":
            state.update(status="key_missing", message=KEY_MISSING)
            await asyncio.to_thread(_write, FILE, state)
        return {"status": KEY_MISSING, "calls": 0}

    races_state = await asyncio.to_thread(_load, RACES_FILE)
    wanted = targets(races_state)
    if not wanted:
        return {"status": "no tracked House/Senate races yet", "calls": 0}

    by_group = {group_id(o, s): (o, s, races) for (o, s), races in wanted.items()}
    due, _ = _due(by_group, state, now)
    if not due:
        return {"status": "fresh", "calls": 0, "next_full_in_h": round(
            (FULL_REFRESH_S - (now - (state.get("completed_at") or 0))) / 3600, 1)}

    year = cycle_year()
    races: Dict[str, Any] = dict(state.get("races") or {})
    done: Dict[str, float] = dict(state.get("done") or {})
    errors: List[str] = []
    stop: Optional[str] = None
    fetched = 0
    async with core_http.make_client(timeout=20) as client:
        fec = Fec(client, key, CALL_BUDGET)
        for gid in due:
            office, st, group_races = by_group[gid]
            try:
                rows = await fec.totals(office, st, year)
            except BudgetSpent:
                stop = "budget"
                break
            except RateLimited:
                stop = "rate_limited"
                errors.append(f"{gid}: FEC rate limit (HTTP 429); run stopped, old data kept")
                break
            except KeyRejected as exc:
                stop = "key_rejected"
                errors.append(_err(exc))
                break
            except Exception as exc:  # noqa: BLE001 - one state failing never blocks the rest
                errors.append(f"{gid}: {_err(exc)}")
                log.warning("FEC %s failed: %s", gid, errors[-1])
                continue
            for r in group_races:
                races.pop(r["key"], None)
            races.update(summarize(group_races, rows))
            done[gid] = now
            fetched += 1
        calls = fec.calls

    # Races no longer tracked drop out.
    tracked = {r["key"] for rs in wanted.values() for r in rs}
    races = {k: v for k, v in races.items() if k in tracked}
    remaining = [g for g in by_group if g in due and done.get(g, 0) < now]
    started = state.get("run_started")
    complete = not remaining
    if complete and started is not None:
        state["completed_at"] = now
    status = ("rate_limited" if stop == "rate_limited" else "error" if stop == "key_rejected"
              else "ok" if complete and not errors else "partial")
    error = scrub("; ".join(errors))[:600] or None
    state.update(
        status=status, message=None if status == "ok" else (
            error or f"{len(remaining)} of {len(by_group)} states still to fetch (per-run budget)"),
        cycle=year, races=races, done=done, error=error,
        stale=bool(errors) or (stop is not None and stop != "budget"),
        fetched_at=now if fetched else state.get("fetched_at"),
        calls_last_run=calls, groups=len(by_group), remaining=len(remaining),
    )
    if error:
        log.warning("FEC refresh: %s", error)
    await asyncio.to_thread(_write, FILE, state)
    return {"status": status, "calls": calls, "fetched": fetched, "remaining": len(remaining),
            "races": len(races), "error": error}


# ---- request path ----------------------------------------------------------------------------

def section() -> Optional[Dict[str, Any]]:
    """The display section for /api/politics, from the cache file only. None when there is none."""
    st = _load(FILE)
    if not st:
        return None
    races = sorted((st.get("races") or {}).values(), key=lambda r: r.get("total_receipts") or 0.0, reverse=True)
    for r in races:
        r["label"] = (f"{r['state']}-{'AL' if r.get('district') == '00' else r.get('district')}"
                      if r.get("office") == "H" else f"{r['state']} Senate")
    return {"status": st.get("status"), "message": scrub(st.get("message") or "") or None,
            "source": SOURCE, "cycle": st.get("cycle") or cycle_year(),
            "fetched_at": st.get("fetched_at"), "completed_at": st.get("completed_at"),
            "stale": bool(st.get("stale")), "races": races}
