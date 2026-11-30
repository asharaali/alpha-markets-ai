"""The "model + X" strategy family (strategy key ``"model_x"``).

Structured X research (app.research.x_context_store) is allowed to move a number only here,
only by a fixed, deterministic rule, and only as its OWN strategy family. That family is
recorded in the predictions table like any other strategy, graded against the market by the
evidence gate (by side: NO is mirrored for spread / total / team_total like the ensemble),
and is WATCHING — stake 0 — until it is PROVEN. The ensemble card's hit, edge, stake and
evidence never change because of X.

Rule (no LLM, no network; arithmetic only)
------------------------------------------
Start from the ensemble's probability for the contract's YES selection (``model_prob``, and
``fair_prob`` when the ensemble published one — both get the same shift). Then

    p_x = clamp(sigmoid(logit(p) + shift), 1e-4, 1 - 1e-4)

``shift`` is in log-odds and is the sum of:

Injuries / lineup (``features.injuries`` + ``features.lineup``; a player listed twice counts
once, at the more severe status). Magnitudes are AGAINST the injured player's team:

    starter QB  (position QB, and ``starter`` is not explicitly false)
        out -0.35   doubtful -0.20   questionable -0.08
    other starter (``starter`` is true, position not QB)
        out -0.10   doubtful -0.05   questionable -0.03
    anyone else, or any other status: 0

  * moneyline / spread: if the injured player is on the selection's team the magnitude
    applies as written (P(selection) falls); if on the opponent the sign flips (it rises).
    A player whose team is neither side of the game, or a selection with no team, adds 0.
  * total: only a QB ``out`` / ``doubtful`` on EITHER team counts, at the QB magnitudes, and
    lowers P(over). For an under selection the sign flips. The NO side of an over contract
    is the under; it is handled by the evidence gate's mirror (and the board's complement).
  * team_total: same as total, but only the selection's own team's QB counts.
  * The injury sum is clamped to +/-0.50 (INJURY_CAP).

``hard_news`` adds NOTHING by itself: the injury / lineup status already carries the news.
It stays a warning on ``x_context``.

Sentiment and line-move chatter (moneyline / spread only; they carry no over/under sense):

  * Convention: a positive ``score`` is bullish on the HOME team. ``direction`` is free text
    from the routine and is not interpreted. A home selection takes the sign as written, an
    away selection the opposite.
  * sentiment: only when ``|score| >= 0.5``: 0.03 * sign(score).
  * line_move_chatter: 0.03 * score (score in [-1, 1]).
  * sentiment + chatter together are clamped to +/-0.05 (SOFT_CAP).

The grand total is clamped again to +/-0.50 (TOTAL_CAP).

Only player-prop-free game lines are adjusted (MODEL_X_TYPES). Props are never written.

LIVE only
---------
An adjustment is made only for a game whose latest X snapshot is LIVE
(``x_context_store.status_for``: as_of no more than 45 minutes old). OFF (no snapshot) and
STALE snapshots produce no model_x row and no model_x number on the board: stale news must
not move a number as if it were current. A LIVE snapshot with nothing applicable still
produces a row (shift 0) — that is the family's honest call for that contract.

Each row freezes the features it used (``features`` column, JSON) and lists the applied
shifts in ``reasoning``, so later grading never depends on ``x_context_latest``.
"""
from __future__ import annotations

import copy
import math
import time
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from app.data import teams
from app.research import x_context_store

STRATEGY = "model_x"
MODEL_X_TYPES = frozenset({"moneyline", "spread", "total", "team_total"})

QB_SHIFT = {"out": 0.35, "doubtful": 0.20, "questionable": 0.08}
STARTER_SHIFT = {"out": 0.10, "doubtful": 0.05, "questionable": 0.03}
TOTAL_QB_STATUSES = ("out", "doubtful")
INJURY_CAP = 0.50
SENTIMENT_MIN_ABS = 0.5
SENTIMENT_STEP = 0.03
CHATTER_STEP = 0.03
SOFT_CAP = 0.05
TOTAL_CAP = 0.50
P_MIN, P_MAX = 1e-4, 1 - 1e-4

_SEVERITY = {"out": 3, "doubtful": 2, "questionable": 1}


# ------------------------------------------------------------------ arithmetic

def _clamp(x: float, lo: float, hi: float) -> float:
    return min(max(x, lo), hi)


def apply_shift(p: float, shift: float) -> float:
    """sigmoid(logit(p) + shift), clamped to (1e-4, 1 - 1e-4)."""
    p = _clamp(float(p), P_MIN, P_MAX)
    z = math.log(p / (1.0 - p)) + float(shift)
    return _clamp(1.0 / (1.0 + math.exp(-z)), P_MIN, P_MAX)


def _team(code: Any) -> Optional[str]:
    if not code:
        return None
    s = str(code).strip()
    return teams.resolve(s) or s.upper()


def _is_under(selection: Optional[str]) -> bool:
    return "under" in str(selection or "").lower()


def _players(features: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """injuries + lineup, one entry per (player, team), at the most severe status."""
    best: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for p in list(features.get("injuries") or []) + list(features.get("lineup") or []):
        if not isinstance(p, Mapping) or not p.get("player"):
            continue
        key = (str(p["player"]).strip().lower(), _team(p.get("team")) or "")
        cur = best.get(key)
        if cur is None or _SEVERITY.get(p.get("status") or "", 0) > _SEVERITY.get(cur.get("status") or "", 0):
            best[key] = dict(p)
    return list(best.values())


def _magnitude(p: Mapping[str, Any]) -> Tuple[float, bool]:
    """(magnitude against the player's team, is_qb)."""
    status = str(p.get("status") or "")
    is_qb = str(p.get("position") or "").upper() == "QB" and p.get("starter") is not False
    if is_qb:
        return QB_SHIFT.get(status, 0.0), True
    if p.get("starter") is True:
        return STARTER_SHIFT.get(status, 0.0), False
    return 0.0, False


def _fmt(x: float) -> str:
    return f"{x:+.2f} log-odds"


def shift_for(features: Mapping[str, Any], *, market_type: str, selection: Optional[str],
              team: Optional[str], home: Optional[str], away: Optional[str]
              ) -> Tuple[float, List[str]]:
    """(log-odds shift on P(selection), human reasons). See the module docstring."""
    features = features or {}
    mt = str(market_type or "")
    if mt not in MODEL_X_TYPES:
        return 0.0, []
    sel_team, home, away = _team(team), _team(home), _team(away)
    opponent = None
    if sel_team and home and away and sel_team in (home, away):
        opponent = away if sel_team == home else home
    reasons: List[str] = []
    injury = 0.0

    for p in _players(features):
        mag, is_qb = _magnitude(p)
        if mag == 0.0:
            continue
        p_team = _team(p.get("team"))
        status = p.get("status")
        who = "QB" if is_qb else "starter"
        name = f"{who} {status} on {p_team or '?'} ({p.get('player')})"
        if mt in ("total", "team_total"):
            if not is_qb or status not in TOTAL_QB_STATUSES:
                continue
            if mt == "total" and p_team not in {t for t in (home, away) if t}:
                continue
            if mt == "team_total" and (not sel_team or p_team != sel_team):
                continue
            s = mag if _is_under(selection) else -mag
        else:
            if not sel_team or not p_team:
                continue
            if p_team == sel_team:
                s = -mag
            elif opponent and p_team == opponent:
                s = mag
            else:
                continue
        injury += s
        reasons.append(f"{name}: {_fmt(s)}")

    if abs(injury) > INJURY_CAP:
        capped = _clamp(injury, -INJURY_CAP, INJURY_CAP)
        reasons.append(f"injury shifts {_fmt(injury)} clamped to {_fmt(capped)}")
        injury = capped

    soft = 0.0
    if mt in ("moneyline", "spread") and sel_team and home and sel_team in (home, away):
        toward = 1.0 if sel_team == home else -1.0     # positive score = bullish on home
        sent = features.get("sentiment") or {}
        score = sent.get("score") if isinstance(sent, Mapping) else None
        if score is not None and abs(float(score)) >= SENTIMENT_MIN_ABS:
            s = SENTIMENT_STEP * math.copysign(1.0, float(score)) * toward
            soft += s
            reasons.append(f"X sentiment {float(score):+.2f} (home-positive): {_fmt(s)}")
        chat = features.get("line_move_chatter") or {}
        score = chat.get("score") if isinstance(chat, Mapping) else None
        if score is not None and float(score) != 0.0:
            s = CHATTER_STEP * float(score) * toward
            soft += s
            reasons.append(f"line-move chatter {float(score):+.2f} (home-positive): {_fmt(s)}")
        if abs(soft) > SOFT_CAP:
            capped = _clamp(soft, -SOFT_CAP, SOFT_CAP)
            reasons.append(f"sentiment + chatter {_fmt(soft)} clamped to {_fmt(capped)}")
            soft = capped

    total = injury + soft
    if abs(total) > TOTAL_CAP:
        capped = _clamp(total, -TOTAL_CAP, TOTAL_CAP)
        reasons.append(f"total shift {_fmt(total)} clamped to {_fmt(capped)}")
        total = capped
    if not reasons:
        reasons.append("LIVE X context: no applicable injury, lineup or sentiment shift (0 log-odds)")
    return round(total, 6), reasons


# ------------------------------------------------------------------ snapshots

def live_snapshot(row: Optional[Mapping[str, Any]], *, now: float) -> Optional[Mapping[str, Any]]:
    """The row if it is LIVE at `now`, else None (OFF and STALE never adjust)."""
    if not row or x_context_store.status_for(dict(row), now) != "LIVE":
        return None
    return row


def _frozen(row: Mapping[str, Any], shift: float, reasons: List[str]) -> Dict[str, Any]:
    return {"x_as_of": float(row["as_of"]), "x_status": "LIVE", "shift": shift,
            "reasons": list(reasons), "features": copy.deepcopy(row.get("features") or {})}


def _game_teams(analysis: Any, game_id: str) -> Tuple[Optional[str], Optional[str]]:
    ctx = (getattr(analysis, "contexts", None) or {}).get(game_id)
    game = getattr(ctx, "game", None)
    return getattr(game, "home", None), getattr(game, "away", None)


def _ensemble_signals(analysis: Any) -> Iterable[Tuple[str, Any]]:
    for game_id, signals in (getattr(analysis, "ensemble", None) or {}).items():
        for s in signals:
            yield game_id, s


def _mt(signal: Any) -> str:
    mt = getattr(signal, "market_type", "")
    return str(getattr(mt, "value", mt))


# ------------------------------------------------------------------ recording

def rows(analysis: Any, snapshots: Mapping[str, Mapping[str, Any]], *,
         now: Optional[float] = None) -> List[Dict[str, Any]]:
    """model_x prediction rows: one per priced ensemble game-line signal whose game has a
    LIVE X snapshot. Same contract fields as the ensemble row; adjusted model/fair prob."""
    from app import engine

    now = time.time() if now is None else now
    out: List[Dict[str, Any]] = []
    for base in engine.prediction_rows(analysis):
        if base["market_type"] not in MODEL_X_TYPES:
            continue
        snap = live_snapshot(snapshots.get(base["game_id"]), now=now)
        if snap is None:
            continue
        home, away = _game_teams(analysis, base["game_id"])
        shift, reasons = shift_for(snap.get("features") or {}, market_type=base["market_type"],
                                   selection=base["selection"], team=base.get("team"),
                                   home=home, away=away)
        row = dict(base, strategy=STRATEGY)
        row["model_prob"] = apply_shift(base["model_prob"], shift)
        if base.get("fair_prob") is not None:
            row["fair_prob"] = apply_shift(base["fair_prob"], shift)
        p = row["fair_prob"] if row.get("fair_prob") is not None else row["model_prob"]
        mkt, cost = base.get("market_prob"), base.get("cost")
        row["edge"] = (p - float(mkt)) if mkt is not None else None
        row["ev_per_dollar"] = (p / float(cost) - 1.0) if cost and 0 < float(cost) < 1 else None
        row["reasoning"] = list(reasons)
        row["features"] = _frozen(snap, shift, reasons)
        out.append(row)
    return out


def record(analysis: Any, *, now: Optional[float] = None) -> int:
    """Snapshot-job entry point: one latest_by_game_ids for the slate, then write rows."""
    from app.tracking import store

    now = time.time() if now is None else now
    ids = list((getattr(analysis, "ensemble", None) or {}).keys())
    snapshots = x_context_store.latest_by_game_ids(ids, now=now) if ids else {}
    return store.record_predictions(rows(analysis, snapshots, now=now))


# ------------------------------------------------------------------ board

def views(analysis: Any, snapshots: Mapping[str, Mapping[str, Any]], *,
          now: Optional[float] = None) -> Dict[str, Dict[str, Any]]:
    """ticker -> the model_x shift for that contract's YES side (LIVE games only).
    Built from the same ensemble signals the board's cards come from."""
    now = time.time() if now is None else now
    out: Dict[str, Dict[str, Any]] = {}
    for game_id, s in _ensemble_signals(analysis):
        quote = getattr(s, "quote", None)
        ticker = getattr(quote, "ticker", None)
        mt = _mt(s)
        if not ticker or mt not in MODEL_X_TYPES or _is_under(s.selection):
            continue          # YES signals only; a NO card complements the YES shift
        snap = live_snapshot(snapshots.get(game_id), now=now)
        if snap is None:
            continue
        home, away = _game_teams(analysis, game_id)
        shift, reasons = shift_for(snap.get("features") or {}, market_type=mt,
                                   selection=s.selection, team=s.team, home=home, away=away)
        out[ticker] = {"shift": shift, "reasons": reasons, "x_as_of": float(snap["as_of"])}
    return out


def not_applied(evidence: Dict[str, Any]) -> Dict[str, Any]:
    """No LIVE snapshot or no model_x view: present, applied false, no invented numbers."""
    return {"strategy": STRATEGY, "applied": False, "hit": None, "raw_hit": None,
            "edge_cents": None, "evidence": evidence, "stake": 0.0, "contracts": 0,
            "adjustment": None, "reasons": []}
