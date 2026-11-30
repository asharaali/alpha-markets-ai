"""Trade Board cards: a recommendation re-stated with a calibrated hit %, the after-fee edge
that hit % implies, and the evidence state that decides whether it may be sized at all."""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

from app.config import settings
from app.research.calibration import Calibrator
from app.research.evidence import Evidence
from app.risk import fees
from app.risk.bankroll import RiskSettings
from app.strategies import pricing
from app.strategies.recommendation import Recommendation

BOARD_STRATEGY = "ensemble"     # board cards come from the ensemble's signals
_NO_HISTORY = "No settled history for this kind of bet yet."


def _evidence_dict(e: Optional[Evidence]) -> Dict[str, Any]:
    if e is None:
        return {"state": "WATCHING", "calls": 0, "clusters": 0, "reason": _NO_HISTORY,
                "model_log_loss": None, "market_log_loss": None, "roi_after_fees": None}
    return {"state": e.state, "calls": e.calls, "clusters": e.clusters, "reason": e.reason,
            "model_log_loss": e.model_log_loss, "market_log_loss": e.market_log_loss,
            "roi_after_fees": e.roi_after_fees}


def _size(hit: float, price: float, fee_each: float, risk: Optional[RiskSettings]):
    """Fractional Kelly on the calibrated hit at the after-fee price, capped per trade.
    Returns (stake, capped_by, note)."""
    if risk is None or risk.bankroll <= 0 or price <= 0:
        return 0.0, None, "No bankroll set."
    full = pricing.kelly_fraction(hit, price + fee_each)
    if full <= 0:
        return 0.0, None, "Kelly at the calibrated hit % says not to bet this."
    stake = risk.bankroll * full * risk.kelly_fraction
    note = f"{risk.kelly_fraction:.0%} Kelly on the calibrated hit % (full Kelly {full:.1%} of bankroll)"
    capped_by = None
    for name, limit in (("per-bet % of bankroll", risk.bankroll * risk.max_stake_pct),
                        ("per-trade cap", settings.HARD_MAX_STAKE)):
        if limit < stake:
            stake, capped_by = limit, name
    return stake, capped_by, note


def _contracts(stake: float, price: float) -> int:
    return int(stake / price + 1e-9) if price > 0 else 0


def to_board_card(card: Recommendation, *, evidence: Optional[Evidence],
                  calibrator: Optional[Calibrator], live_allowed: bool,
                  risk: Optional[RiskSettings] = None) -> Dict[str, Any]:
    price = float(card.cost)
    cal = calibrator or Calibrator()
    if card.side == "no":       # calibrators are fit on P(YES): calibrate the YES side, then flip
        yes_market = None if card.market_prob is None else 1.0 - card.market_prob
        hit = 1.0 - cal.apply(1.0 - card.final_prob, yes_market)
    else:
        hit = cal.apply(card.final_prob, card.market_prob)
    contracts = max(int(card.contracts or 0), 1)
    fee_each = fees.trading_fee(contracts=contracts, price=price) / contracts
    ev = _evidence_dict(evidence)
    if ev["state"] == "PROVEN":
        stake, capped_by, sizing_note = _size(hit, price, fee_each, risk)
    else:
        stake, capped_by, sizing_note = 0.0, None, "No stake until this kind of bet is PROVEN."
    stake = round(stake, 2)
    series = (card.ticker or "").split("-")[0]
    return {
        "id": card.recommendation_id, "venue": "kalshi", "ticker": card.ticker, "series": series,
        "game_id": card.game_id, "matchup": card.matchup, "kickoff": card.kickoff,
        "selection": card.selection, "side": card.side, "market_type": card.market_type,
        "settlement": card.settlement,
        "price": round(price, 4), "hit": round(hit, 4), "raw_hit": round(card.final_prob, 4),
        "market_prob": card.market_prob,
        "edge_cents": round((hit - price) * 100 - fee_each * 100, 1),
        "max_entry_price": card.max_entry_price, "robust": card.robust,
        "reasons": list(card.supporting), "missing": list(card.missing), "warnings": list(card.warnings),
        "evidence": ev,
        "stake": stake, "contracts": _contracts(stake, price),
        "capped_by": capped_by, "sizing_note": sizing_note, "model_version": card.model_version,
        "trade": {"url": f"https://kalshi.com/markets/{series.lower()}", "in_app": bool(live_allowed)},
    }


def model_x_card(card: Recommendation, *, view: Optional[Dict[str, Any]],
                 evidence: Optional[Evidence], calibrator: Optional[Calibrator],
                 risk: Optional[RiskSettings] = None) -> Dict[str, Any]:
    """The card's "model + X" view (app.research.model_x), separate from the ensemble's.

    Always present. Without a LIVE X view `applied` is false and no number is invented.
    The hit is calibrated by the model_x family's own calibrator when one exists, else it is
    the adjusted raw probability. Stake is 0 unless the model_x family (this side) is PROVEN.
    """
    from app.research import model_x

    ev = _evidence_dict(evidence)
    if not view:
        return model_x.not_applied(ev)
    price = float(card.cost)
    yes_ens = card.final_prob if card.side != "no" else 1.0 - card.final_prob
    yes_x = model_x.apply_shift(yes_ens, view["shift"])
    raw = yes_x if card.side != "no" else 1.0 - yes_x
    if calibrator is None:
        hit = raw
    elif card.side == "no":       # calibrators are fit on P(YES): calibrate YES, then flip
        yes_market = None if card.market_prob is None else 1.0 - card.market_prob
        hit = 1.0 - calibrator.apply(yes_x, yes_market)
    else:
        hit = calibrator.apply(yes_x, card.market_prob)
    contracts = max(int(card.contracts or 0), 1)
    fee_each = fees.trading_fee(contracts=contracts, price=price) / contracts
    if ev["state"] == "PROVEN":
        stake, capped_by, note = _size(hit, price, fee_each, risk)
    else:
        stake, capped_by, note = 0.0, None, "No stake until model + X is PROVEN for this kind of bet."
    stake = round(stake, 2)
    return {"strategy": model_x.STRATEGY, "applied": True,
            "hit": round(hit, 4), "raw_hit": round(raw, 4),
            "edge_cents": round((hit - price) * 100 - fee_each * 100, 1),
            "evidence": ev, "stake": stake, "contracts": _contracts(stake, price),
            "capped_by": capped_by, "sizing_note": note,
            "shift": view["shift"], "x_as_of": view.get("x_as_of"),
            "adjustment": "; ".join(view["reasons"]), "reasons": list(view["reasons"])}


def assemble(cards: Iterable[Recommendation], *, evidence: Dict, calibrators: Dict,
             live_allowed: bool, risk: Optional[RiskSettings] = None,
             model_x_views: Optional[Dict[str, Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """Board cards, one per ticker+side (best edge kept), positive edge only, best first.
    Stakes are trimmed best edge first so the board's total never exceeds the daily cap.

    With `model_x_views` (ticker -> shift, from app.research.model_x.views) every card also
    gets a separate `model_x` object. The ensemble fields are computed exactly as without it,
    and the daily-cap trim below applies to the ensemble stake only.
    """
    from app.research.model_x import STRATEGY as MODEL_X

    best: Dict[str, Dict[str, Any]] = {}
    for c in cards:
        side = "no" if c.side == "no" else "yes"
        # Evidence is per side (a NO card must earn its own record); calibration is YES-only
        # and to_board_card complements it for NO cards.
        b = to_board_card(c, evidence=evidence.get((BOARD_STRATEGY, c.market_type, side)),
                          calibrator=calibrators.get((BOARD_STRATEGY, c.market_type, "yes")),
                          live_allowed=live_allowed, risk=risk)
        if model_x_views is not None:
            b["model_x"] = model_x_card(
                c, view=model_x_views.get(c.ticker or ""),
                evidence=evidence.get((MODEL_X, c.market_type, side)),
                calibrator=calibrators.get((MODEL_X, c.market_type, "yes")), risk=risk)
        key = f"{b['ticker']}|{b['side']}"
        if key not in best or b["edge_cents"] > best[key]["edge_cents"]:
            best[key] = b
    out = sorted((b for b in best.values() if b["edge_cents"] > 0),
                 key=lambda b: -b["edge_cents"])
    left = settings.HARD_DAILY_CAP
    for b in out:
        if b["stake"] > left:
            b["stake"] = round(max(left, 0.0), 2)
            b["contracts"] = _contracts(b["stake"], b["price"])
            b["capped_by"] = "daily cap"
        left -= b["stake"]
    return out
