"""Board cards: calibrated hit %, after-fee edge from that hit %, and no stake until PROVEN."""
import time

import pytest
from fastapi.testclient import TestClient

from app import auth
from app.main import app
from app.config import settings
from app.research.board import assemble, to_board_card
from app.research.calibration import Calibrator
from app.research.evidence import Evidence
from app.risk import fees
from app.risk.bankroll import RiskSettings
from app.strategies import pricing
from app.strategies.recommendation import Recommendation


def make_card(**over):
    base = dict(recommendation_id="r1", game_id="2026_11_CIN_WAS", kickoff="2026-11-24T01:15:00+00:00",
                matchup="Bengals at Commanders", ticker="KXNFLGAME-26NOV23CINWAS-CIN", market_type="moneyline",
                selection="Bengals", side="yes", settlement="Pays $1 if the Bengals win.",
                raw_model_prob=0.62, final_prob=0.30, market_prob=0.24, cost=0.25, quote_age_seconds=30,
                depth_usd=4000, ev_gross=0.2, ev_after_fees=0.15, breakeven_prob=0.26, estimated_fee=0.5,
                max_entry_price=0.28, recommended_stake=40.0, contracts=100, sizing_basis="quarter Kelly",
                limits_applied=[], supporting=["QB injury not priced", "line moved 2 pts our way"],
                missing=["No kickoff weather forecast was available."], warnings=[], confidence="medium",
                robust=True, value_rating="good", win_likelihood="unlikely")
    base.update(over)
    return Recommendation(**base)


def ev(state, **over):
    base = dict(family=("ensemble", "moneyline"), state=state, calls=212, clusters=60, model_log_loss=0.6,
                market_log_loss=0.62, difference=-0.02, ci95=(-0.03, -0.01), roi_after_fees=0.04,
                reason="Beats the market on 60 games.")
    base.update(over)
    return Evidence(**base)


class FixedHit:
    """A calibrator stub: every YES probability calibrates to `p`."""
    def __init__(self, p):
        self.p = p

    def apply(self, prob, market_prob=None):
        return self.p


def risk(bankroll=1000.0):
    return RiskSettings(bankroll=bankroll, kelly_fraction=0.25, max_stake_pct=0.05)


@pytest.fixture
def caps(monkeypatch):
    monkeypatch.setattr(settings, "HARD_MAX_STAKE", 25.0)
    monkeypatch.setattr(settings, "HARD_DAILY_CAP", 100.0)


def test_watching_family_gets_zero_stake(caps):
    card = to_board_card(make_card(), evidence=ev("WATCHING", reason="Only 14 games settled (needs 40)."),
                         calibrator=FixedHit(0.40), live_allowed=False, risk=risk())
    assert card["stake"] == 0
    assert card["contracts"] == 0
    assert card["evidence"]["state"] == "WATCHING"


def test_proven_stake_is_sized_on_the_calibrated_hit_not_the_raw_prob(caps):
    """Raw 0.60 at 25c is a huge Kelly; the calibrated 0.27 is a sliver of one."""
    card = to_board_card(make_card(final_prob=0.60), evidence=ev("PROVEN"), calibrator=FixedHit(0.27),
                         live_allowed=False, risk=risk())
    fee_each = fees.trading_fee(contracts=100, price=0.25) / 100
    expected = 1000.0 * 0.25 * pricing.kelly_fraction(0.27, 0.25 + fee_each)
    assert 0 < expected < 5
    assert card["stake"] == pytest.approx(round(expected, 2))
    assert card["contracts"] == int(card["stake"] / 0.25)
    assert card["capped_by"] is None


def test_proven_card_with_no_kelly_at_the_calibrated_hit_gets_zero(caps):
    card = to_board_card(make_card(final_prob=0.60), evidence=ev("PROVEN"), calibrator=FixedHit(0.24),
                         live_allowed=False, risk=risk())
    assert card["stake"] == 0 and card["contracts"] == 0


def test_per_trade_hard_cap_binds(caps):
    card = to_board_card(make_card(), evidence=ev("PROVEN"), calibrator=FixedHit(0.40),
                         live_allowed=False, risk=risk())      # quarter Kelly ~$45, 5% of bankroll = $50
    assert card["stake"] == 25.0
    assert card["contracts"] == 100
    assert card["capped_by"] == "per-trade cap"


def test_no_bankroll_means_no_stake(caps):
    card = to_board_card(make_card(), evidence=ev("PROVEN"), calibrator=FixedHit(0.40), live_allowed=False)
    assert card["stake"] == 0 and card["contracts"] == 0


def test_hit_is_calibrated_and_edge_uses_it():
    rows = [{"game_id": f"g{i}", "strategy": "ensemble", "market_type": "moneyline", "selection": "s",
             "created_at": 1.0, "outcome": int(i < 60), "fair_prob": 0.30, "model_prob": 0.30,
             "market_prob": 0.25} for i in range(300)]                       # 30% calls hit 20%
    cal = Calibrator().fit(rows)
    card = to_board_card(make_card(), evidence=ev("PROVEN"), calibrator=cal, live_allowed=False)
    expected_hit = cal.apply(0.30, 0.24)
    assert card["hit"] == pytest.approx(expected_hit, abs=1e-4)
    assert card["raw_hit"] == 0.30
    fee = fees.trading_fee(contracts=100, price=0.25) / 100
    assert card["edge_cents"] == pytest.approx(round((expected_hit - 0.25) * 100 - fee * 100, 1))
    assert card["edge_cents"] < (0.30 - 0.25) * 100


def test_no_card_uses_complement_of_yes_calibration():
    """The calibrator is fit on YES probabilities; a NO card must read the YES-side record, not the
    record of unrelated YES calls that happen to share the NO card's probability."""
    def rows(p, hits, n, tag):
        return [{"game_id": f"{tag}{i}", "strategy": "ensemble", "market_type": "total", "selection": "s",
                 "created_at": 1.0, "outcome": int(i < hits), "fair_prob": p, "model_prob": p,
                 "market_prob": p} for i in range(n)]
    cal = Calibrator().fit(rows(0.85, 120, 300, "hi") + rows(0.15, 45, 300, "lo"))  # 85% YES calls hit 40%
    common = dict(ticker="KXNFLTOTAL-26NOV23CINWAS-45", market_type="total", contracts=100)
    yes = to_board_card(make_card(side="yes", selection="Over 45.5", final_prob=0.15, market_prob=0.14,
                                  cost=0.15, **common), evidence=None, calibrator=cal, live_allowed=False)
    no = to_board_card(make_card(side="no", selection="Under 45.5", final_prob=0.85, market_prob=0.86,
                                 cost=0.86, **common), evidence=None, calibrator=cal, live_allowed=False)
    assert yes["hit"] == pytest.approx(cal.apply(0.15, 0.14), abs=1e-4)
    assert no["hit"] == pytest.approx(1 - yes["hit"], abs=1e-4)
    naive = cal.apply(0.85, 0.86)
    assert abs(no["hit"] - naive) > 0.3
    assert no["raw_hit"] == 0.85
    fee = fees.trading_fee(contracts=100, price=0.86) / 100
    assert no["edge_cents"] == pytest.approx(round((no["hit"] - 0.86) * 100 - fee * 100, 1))


def test_no_calibrator_falls_back_to_market_price():
    card = to_board_card(make_card(), evidence=None, calibrator=None, live_allowed=False)
    assert card["hit"] == pytest.approx(0.24)


def test_unknown_family_is_watching():
    card = to_board_card(make_card(market_type="win_margin"), evidence=None, calibrator=None, live_allowed=False)
    assert card["evidence"]["state"] == "WATCHING"
    assert card["evidence"]["reason"] == "No settled history for this kind of bet yet."
    assert card["stake"] == 0


def test_kalshi_link_from_series_and_trade_mode():
    card = to_board_card(make_card(), evidence=ev("PROVEN"), calibrator=None, live_allowed=True)
    assert card["series"] == "KXNFLGAME"
    assert card["trade"] == {"url": "https://kalshi.com/markets/kxnflgame", "in_app": True}


def test_daily_cap_trims_the_board_best_edge_first(caps, monkeypatch):
    monkeypatch.setattr(settings, "HARD_DAILY_CAP", 60.0)
    fam = ("ensemble", "moneyline", "yes")
    cal = {fam: FixedHit(0.40)}
    cards = [make_card(recommendation_id=f"r{i}", ticker=f"KXNFLGAME-26NOV23T{i}-T{i}", cost=cost)
             for i, cost in enumerate((0.25, 0.22, 0.28))]        # each one alone hits the $25 cap
    out = assemble(cards, evidence={fam: ev("PROVEN", family=fam)}, calibrators=cal,
                   live_allowed=False, risk=risk())
    assert [c["price"] for c in out] == [0.22, 0.25, 0.28]        # best edge first
    assert [c["stake"] for c in out] == [25.0, 25.0, 10.0]
    assert sum(c["stake"] for c in out) == pytest.approx(60.0)
    assert out[2]["capped_by"] == "daily cap"
    assert out[2]["contracts"] == int(10.0 / 0.28)


def test_no_card_reads_the_no_family_not_the_yes_family(caps):
    yes_fam, no_fam = ("ensemble", "spread", "yes"), ("ensemble", "spread", "no")
    evidence = {yes_fam: ev("PROVEN", family=yes_fam, roi_after_fees=0.12),
                no_fam: ev("WATCHING", family=no_fam, roi_after_fees=-0.03,
                           reason="Beats the market but loses money after fees.")}
    common = dict(ticker="KXNFLSPREAD-26NOV23CINWAS-CIN3", market_type="spread", final_prob=0.35,
                  market_prob=0.35, cost=0.25)          # uncalibrated hit = market price: positive edge
    cards = assemble([make_card(side="yes", selection="Bengals win by 3+", **common),
                      make_card(recommendation_id="r2", side="no", selection="Commanders +3", **common)],
                     evidence=evidence, calibrators={}, live_allowed=False, risk=risk())
    by_side = {c["side"]: c for c in cards}
    assert by_side["yes"]["evidence"]["state"] == "PROVEN" and by_side["yes"]["stake"] == 25.0
    assert by_side["no"]["evidence"]["state"] == "WATCHING"
    assert by_side["no"]["evidence"]["roi_after_fees"] == -0.03
    assert by_side["no"]["stake"] == 0


def test_board_endpoint_is_private():
    assert TestClient(app).get("/api/board").status_code == 401


def test_board_reports_the_analysis_build_time_and_its_warnings(monkeypatch):
    """A stale cached analysis must not look fresh: built_at is when it was built, not now."""
    import asyncio
    from types import SimpleNamespace

    from app import engine
    from app.api import routes_trading
    from app.research import evidence

    stale = "Showing the last successful analysis — the live refresh failed."
    old = time.time() - 3600
    analysis = SimpleNamespace(season=2026, week=11, built_at=old, warnings=[stale])

    async def cached(**_):
        return analysis

    async def cards(a, user):
        return [], []

    async def ev_load():
        return {}, {}

    monkeypatch.setattr(engine, "cached_analysis", cached)
    monkeypatch.setattr(routes_trading, "build_cards", cards)
    monkeypatch.setattr(evidence, "load", ev_load)
    payload = asyncio.run(routes_trading.board_payload(None))
    assert payload["built_at"] == old
    assert payload["warnings"] == [stale]


def test_build_cards_runs_on_an_empty_analysis():
    """Smoke: the extracted helper builds a real card (it lost an import once)."""
    import asyncio
    from types import SimpleNamespace

    from app.api import routes_trading
    from app import engine

    analysis = SimpleNamespace(contexts={}, quote_age_seconds=None, model_version="t")
    orig_best, orig_likely = engine.best_opportunities, engine.likely_candidates
    from tests.conftest import make_signal
    engine.best_opportunities = lambda a, limit=200: [make_signal("KXNFLGAME-26NOV23CINWAS-CIN")]
    engine.likely_candidates = lambda a: []
    try:
        value, likely = asyncio.run(routes_trading.build_cards(analysis, None))
        assert likely == [] and all(isinstance(c, Recommendation) for c in value)
    finally:
        engine.best_opportunities, engine.likely_candidates = orig_best, orig_likely
