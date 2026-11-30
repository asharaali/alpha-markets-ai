"""The evidence gate.

A signal family (strategy x market type x side) earns PROVEN only by beating the market price, on
log loss, over enough independent games that the difference cannot be luck, and by making
money after fees doing it. FAILING is the mirror image: significantly worse than the price.
Everything else is WATCHING, which the board shows but never sizes.

The numbers are deliberately strict and live in config so the Research page can print them.
They are never lowered to put something on the board: "nothing is proven" is an answer.
"""
from __future__ import annotations

import math
import threading
import time
from collections import defaultdict
from dataclasses import asdict, dataclass
from typing import Any, Dict, Iterable, List, Literal, Optional, Tuple

from app.config import settings
from app.evaluation import protocol
from app.risk import fees

Family = Tuple[str, str, str]          # (strategy, market_type, side)
State = Literal["PROVEN", "WATCHING", "FAILING"]
_EPS = 1e-4
# Market types the board also offers as NO cards (app.strategies.sides.MIRRORED), and the
# strategies whose signals get mirrored there: the board's ensemble, and "model + X"
# (app.research.model_x), a view on the same board contracts that is also graded by side.
MIRRORED_TYPES = frozenset({"spread", "total", "team_total"})
MIRRORED_STRATEGY = "ensemble"
MIRRORED_STRATEGIES = frozenset({MIRRORED_STRATEGY, "model_x"})


def family_key(row: Dict[str, Any]) -> Family:
    return (str(row.get("strategy") or ""), str(row.get("market_type") or ""),
            str(row.get("side") or "yes"))


def _log_loss(p: float, outcome: int) -> float:
    p = min(max(float(p), _EPS), 1 - _EPS)
    return -math.log(p if outcome else 1 - p)


def _prob(row: Dict[str, Any]) -> Optional[float]:
    p = row.get("fair_prob")
    return float(p) if p is not None else (float(row["model_prob"]) if row.get("model_prob") is not None else None)


@dataclass
class Evidence:
    family: Family
    state: State
    calls: int
    clusters: int
    model_log_loss: Optional[float]
    market_log_loss: Optional[float]
    difference: Optional[float]
    ci95: Optional[Tuple[float, float]]
    roi_after_fees: Optional[float]
    reason: str

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["strategy"], d["market_type"], d["side"] = self.family
        d["family"] = list(self.family)
        return d


def _no_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """A settled YES row restated as the NO bet on the same contract.

    The predictions table stores only the YES side: cost is the YES ask, market_prob the YES
    mid. Buying NO costs 1 - YES bid, and the bid was not stored, so it is backed out of the mid
    (bid = 2*mid - ask). The half-spread is never allowed below zero, so the NO price is never
    cheaper than the NO mid. Without a YES price there is no NO price, and no ROI.
    """
    out = dict(row, side="no", clv=None)
    for col in ("fair_prob", "model_prob", "market_prob"):
        if row.get(col) is not None:
            out[col] = 1.0 - float(row[col])
    if row.get("outcome") is not None:
        out["outcome"] = 1 - int(row["outcome"])
    cost, mid, p = row.get("cost"), row.get("market_prob"), _prob(out)
    no_cost = None
    if cost is not None and mid is not None:
        no_cost = 1.0 - float(mid) + max(float(cost) - float(mid), 0.0)
        if not 0 < no_cost < 1:
            no_cost = None
    out["cost"] = no_cost
    out["ev_per_dollar"] = (p / no_cost - 1.0) if no_cost is not None and p is not None else None
    return out


def no_side_rows(rows: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [_no_row(r) for r in rows]


def with_no_sides(groups: Dict[Family, List[Dict[str, Any]]]) -> Dict[Family, List[Dict[str, Any]]]:
    """YES families as grouped, plus a NO family for every mirrored (board) YES family."""
    out = dict(groups)
    for (strategy, market_type, side), rows in groups.items():
        if side == "yes" and strategy in MIRRORED_STRATEGIES and market_type in MIRRORED_TYPES:
            out[(strategy, market_type, "no")] = no_side_rows(rows)
    return out


def _roi_after_fees(rows: List[Dict[str, Any]]) -> Optional[float]:
    """Flat $1 on every call the family said had value, net of the taker fee."""
    staked = returned = 0.0
    for r in rows:
        cost, ev = r.get("cost"), r.get("ev_per_dollar")
        if cost is None or ev is None or not (0 < float(cost) < 1) or float(ev) <= 0:
            continue
        cost = float(cost)
        staked += 1.0
        returned -= fees.fee_per_contract(cost) / cost      # $1 buys 1/cost contracts
        if r.get("outcome"):
            returned += 1.0 / cost
    return None if staked == 0 else round((returned - staked) / staked, 4)


def assess(rows: Iterable[Dict[str, Any]]) -> Evidence:
    """One family's settled rows → its evidence state. Refreshes are collapsed first."""
    rows = list(rows)
    family = family_key(rows[0]) if rows else ("", "", "yes")
    deduped = [r for r in protocol.deduplicate(rows)
               if r.get("outcome") is not None and _prob(r) is not None
               and r.get("market_prob") is not None]
    for r in deduped:
        r["_ll_model"] = _log_loss(_prob(r), int(r["outcome"]))
        r["_ll_market"] = _log_loss(float(r["market_prob"]), int(r["outcome"]))
    calls = len(deduped)
    n_clusters = len({protocol.cluster_key(r) for r in deduped})
    paired = protocol.paired_difference(deduped, "_ll_model", "_ll_market") if deduped else None
    ci = tuple(paired["ci95"]) if paired and "ci95" in paired else None
    roi = _roi_after_fees(deduped)

    def mean(col):
        return round(sum(r[col] for r in deduped) / calls, 4) if calls else None

    min_calls, min_clusters = settings.EVIDENCE_MIN_CALLS, settings.EVIDENCE_MIN_CLUSTERS
    if ci and ci[0] > 0:
        state, reason = "FAILING", "Significantly worse than the market price."
    elif n_clusters < min_clusters:
        state, reason = "WATCHING", f"Only {n_clusters} games settled (needs {min_clusters})."
    elif calls < min_calls:
        state, reason = "WATCHING", f"Only {calls} calls (needs {min_calls})."
    elif not ci or ci[1] >= 0:
        state, reason = "WATCHING", "Not distinguishable from the market yet."
    elif roi is None or roi <= 0:
        state, reason = "WATCHING", "Beats the market but loses money after fees."
    else:
        state, reason = "PROVEN", f"Beats the market on {n_clusters} games."
    return Evidence(family=family, state=state, calls=calls, clusters=n_clusters,
                    model_log_loss=mean("_ll_model"), market_log_loss=mean("_ll_market"),
                    difference=round(paired["difference"], 5) if paired else None,
                    ci95=(round(ci[0], 5), round(ci[1], 5)) if ci else None,
                    roi_after_fees=roi, reason=reason)


def dedupe_by_family(rows: Iterable[Dict[str, Any]]) -> Dict[Family, List[Dict[str, Any]]]:
    """Stream settled rows and keep only the latest forecast per contract, per family.

    Never materialise the raw rows: on 2026-11-23 holding all ~300k of them (each refresh is a
    row) OOM-killed the 512MB Render instance. Memory is bounded by distinct forecasts, which
    is all assess() and Calibrator.fit() ever use (both dedupe the same way).
    """
    best: Dict[Family, Dict[str, Dict[str, Any]]] = defaultdict(dict)
    for row in rows:
        fam, key = family_key(row), protocol.forecast_key(row)
        current = best[fam].get(key)
        if current is None or protocol._ordering(row) >= protocol._ordering(current):
            best[fam][key] = row
    return {fam: list(rows_.values()) for fam, rows_ in best.items()}


_GROUP_LOCK = threading.Lock()
_GROUPS: Dict[str, Any] = {"at": 0.0, "value": None}


def group_settled(*, force: bool = False) -> Dict[Family, List[Dict[str, Any]]]:
    """Deduped settled rows per family, computed once per CACHE_SECONDS and shared by the
    evidence gate and calibration. The lock stops concurrent page loads each running the scan."""
    from app.tracking import store
    with _GROUP_LOCK:
        if not force and _GROUPS["value"] is not None and time.time() - _GROUPS["at"] < CACHE_SECONDS:
            return _GROUPS["value"]
        value = dedupe_by_family(store.latest_settled_forecasts())
        _GROUPS.update(at=time.time(), value=value)
        return value


_CACHE: Dict[str, Any] = {"at": 0.0, "value": None}
CACHE_SECONDS = 1800


def assess_all(*, force: bool = False) -> Dict[Family, Evidence]:
    if not force and _CACHE["value"] is not None and time.time() - _CACHE["at"] < CACHE_SECONDS:
        return _CACHE["value"]
    value = {fam: assess(rows) for fam, rows in with_no_sides(group_settled(force=force)).items()}
    _CACHE.update(at=time.time(), value=value)
    return value


def thresholds() -> Dict[str, int]:
    return {"min_calls": settings.EVIDENCE_MIN_CALLS, "min_clusters": settings.EVIDENCE_MIN_CLUSTERS}


# ── off-process scan (see tests/test_evidence_offprocess.py) ──────────────────

def snapshot() -> Dict[str, Any]:
    """Evidence and calibration for every family, as plain JSON. Runs in the child process.
    Calibration is YES-only: calibrators are fit on P(YES) and the board complements for NO."""
    from app.research.calibration import Calibrator
    out = []
    for fam, rows in with_no_sides(group_settled(force=True)).items():
        e = assess(rows)
        cal = Calibrator().fit(rows).to_state() if fam[2] == "yes" else None
        out.append({"evidence": asdict(e), "calibration": cal})
    return {"families": out, "computed_at": time.time()}


def from_snapshot(snap: Dict[str, Any]):
    from app.research.calibration import Calibrator
    ev_map: Dict[Family, Evidence] = {}
    cal_map: Dict[Family, Calibrator] = {}
    for item in snap.get("families", []):
        d = dict(item["evidence"])
        fam = tuple(d["family"])
        if len(fam) == 2:                   # written before families carried a side
            fam = (*fam, "yes")
        d["family"] = fam
        d["ci95"] = tuple(d["ci95"]) if d.get("ci95") else None
        ev_map[fam] = Evidence(**d)
        if item.get("calibration") is not None:
            cal_map[fam] = Calibrator.from_state(item["calibration"])
    return ev_map, cal_map


_LOADED: Dict[int, Any] = {}


async def load():
    """(evidence, calibrators) for the current 30-minute bucket, computed in a niced child
    process and cached on disk + in memory. The web process never runs the scan itself."""
    from app.jobs import research
    bucket = int(time.time() // CACHE_SECONDS)
    if bucket not in _LOADED:
        snap = await research.cached("evidence", bucket=bucket)
        _LOADED.clear()
        _LOADED[bucket] = from_snapshot(snap)
    return _LOADED[bucket]
