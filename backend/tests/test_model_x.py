"""The "model + X" family: LIVE X features shift the ensemble's log-odds by a fixed rule, the
result is recorded as strategy="model_x" with its features frozen, graded by side, and has
stake 0 until PROVEN. The ensemble card's hit / edge / stake / evidence never move.
"""
import copy
import json
import math
import time
import uuid
from types import SimpleNamespace

import pytest

from app.core.types import MarketType
from app.research import board as board_mod
from app.research import evidence, model_x
from app.research import x_context_store as xs
from app.tracking import store
from tests.conftest import make_game, make_signal
from tests.test_board import FixedHit, ev, make_card, risk

NOW = 1_800_000_000.0
ENSEMBLE_FIELDS = ("hit", "raw_hit", "edge_cents", "stake", "contracts", "capped_by",
                   "sizing_note", "evidence", "reasons", "missing", "warnings", "price")


def logit(p):
    return math.log(p / (1 - p))


def inj(player="QB One", team="KC", status="out", position="QB", starter=True):
    return {"player": player, "team": team, "status": status, "position": position,
            "starter": starter}


def feats(injuries=(), lineup=(), sentiment=None, chatter=None, hard_news=False):
    return {"injuries": list(injuries), "lineup": list(lineup), "sentiment": sentiment,
            "line_move_chatter": chatter, "hard_news": hard_news,
            "hard_news_text": "QB ruled out." if hard_news else ""}


def ml(features, team="KC", home="KC", away="BUF"):
    return model_x.shift_for(features, market_type="moneyline", selection=team, team=team,
                             home=home, away=away)


def snap(features, *, game_id, age_s=60.0, now=NOW):
    return {"game_id": game_id, "as_of": now - age_s, "received_at": now - age_s,
            "summary": "", "posts": [], "features": features}


# ------------------------------------------------------------------ 1. documented shifts

def test_qb_out_on_selected_team_lowers_and_on_opponent_raises():
    s_own, why = ml(feats([inj(team="KC")]), team="KC")
    s_opp, _ = ml(feats([inj(team="KC")]), team="BUF")
    assert s_own == pytest.approx(-0.35) and s_opp == pytest.approx(+0.35)
    assert "QB out on KC" in why[0] and "-0.35 log-odds" in why[0]
    p = 0.55
    assert model_x.apply_shift(p, s_own) < p < model_x.apply_shift(p, s_opp)
    assert logit(model_x.apply_shift(p, s_own)) == pytest.approx(logit(p) - 0.35)


@pytest.mark.parametrize("status,qb,other", [("out", 0.35, 0.10), ("doubtful", 0.20, 0.05),
                                             ("questionable", 0.08, 0.03), ("probable", 0, 0)])
def test_every_documented_constant(status, qb, other):
    assert ml(feats([inj(status=status)]))[0] == pytest.approx(-qb)
    assert ml(feats([inj(status=status, position="WR")]))[0] == pytest.approx(-other)
    # Not a starter, not a QB: nothing.
    assert ml(feats([inj(status=status, position="WR", starter=False)]))[0] == 0


def test_total_injury_shift_is_clamped():
    many = [inj(player=f"P{i}", position="WR") for i in range(4)] + [inj(), inj("QB2", status="doubtful")]
    shift, why = ml(feats(many))      # -0.35 -0.20 -0.40 = -0.95
    assert shift == pytest.approx(-model_x.INJURY_CAP)
    assert any("clamped" in r for r in why)
    assert model_x.apply_shift(0.9999999, 50) <= 1 - 1e-4
    assert model_x.apply_shift(0.0, -50) >= 1e-4


def test_totals_qb_out_or_doubtful_lowers_over_and_raises_under():
    f = feats([inj(team="BUF", status="doubtful"), inj("WR", team="KC", position="WR"),
               inj("QBq", team="KC", status="questionable")])
    over, _ = model_x.shift_for(f, market_type="total", selection="Over 47.5", team=None,
                                home="KC", away="BUF")
    under, _ = model_x.shift_for(f, market_type="total", selection="Under 47.5", team=None,
                                 home="KC", away="BUF")
    assert over == pytest.approx(-0.20) and under == pytest.approx(+0.20)


def test_injury_on_a_team_not_in_the_game_is_ignored():
    assert ml(feats([inj(team="DAL")]))[0] == 0


def test_stale_and_off_snapshots_produce_no_adjusted_row():
    analysis = _analysis()
    gid = analysis.gid
    f = feats([inj(team="KC")])
    assert model_x.rows(analysis, {}, now=NOW) == []
    stale = snap(f, game_id=gid, age_s=xs.STALE_AFTER_S + 1)
    assert model_x.rows(analysis, {gid: stale}, now=NOW) == []
    assert model_x.views(analysis, {gid: stale}, now=NOW) == {}
    assert len(model_x.rows(analysis, {gid: snap(f, game_id=gid)}, now=NOW)) == 2


# ------------------------------------------------------------------ 2. hard news

def test_hard_news_adds_no_shift_of_its_own():
    assert ml(feats([inj()], hard_news=True)) == ml(feats([inj()], hard_news=False))
    assert ml(feats(hard_news=True))[0] == 0


def test_player_in_injuries_and_lineup_counts_once_at_worst_status():
    f = feats([inj(status="questionable")], lineup=[inj(status="out")])
    assert ml(f)[0] == pytest.approx(-0.35)


# ------------------------------------------------------------------ 3. soft caps

def test_sentiment_threshold_and_home_positive_convention():
    assert ml(feats(sentiment={"score": 0.49}))[0] == 0
    assert ml(feats(sentiment={"score": 0.9}), team="KC")[0] == pytest.approx(0.03)   # home
    assert ml(feats(sentiment={"score": 0.9}), team="BUF")[0] == pytest.approx(-0.03)  # away
    assert ml(feats(sentiment={"score": -0.5}), team="KC")[0] == pytest.approx(-0.03)


def test_sentiment_plus_chatter_is_capped_and_ignored_on_totals():
    f = feats(sentiment={"score": 1.0}, chatter={"score": 1.0})   # 0.03 + 0.03
    assert ml(f)[0] == pytest.approx(model_x.SOFT_CAP)
    assert ml(feats(chatter={"score": 0.5}))[0] == pytest.approx(0.015)
    assert model_x.shift_for(f, market_type="total", selection="Over 40", team=None,
                             home="KC", away="BUF")[0] == 0


def test_grand_total_never_exceeds_cap():
    # 9 BUF WR starters out, from KC's side: +0.90 injury, clamped to INJURY_CAP 0.50.
    many = [inj(player=f"P{i}", team="BUF", position="WR") for i in range(9)]
    # Soft signals the same way as the injuries would push the total over TOTAL_CAP.
    same_way = feats(many, sentiment={"score": 1.0}, chatter={"score": 1.0})
    shift, why = ml(same_way, team="KC")
    assert shift == pytest.approx(model_x.TOTAL_CAP)
    assert any("clamped" in r for r in why)
    # Soft signals the other way stay under the cap (0.50 - 0.05 = 0.45).
    opposite = feats(many, sentiment={"score": -1.0}, chatter={"score": -1.0})
    assert ml(opposite, team="KC")[0] == pytest.approx(0.45)
    assert abs(ml(opposite, team="KC")[0]) <= model_x.TOTAL_CAP


# ------------------------------------------------------------------ 4. recording

def _analysis(gid=None):
    gid = gid or f"2026_13_BUF_KC_{uuid.uuid4().hex[:6]}"
    game = make_game(game_id=gid, home="KC", away="BUF")
    ml_sig = make_signal(f"KXML-{uuid.uuid4().hex[:6]}-KC", game_id=gid, team="KC",
                         label="Chiefs", model_prob=0.60, market_prob=0.56, cost=0.57)
    tot = make_signal(f"KXTOT-{uuid.uuid4().hex[:6]}", game_id=gid,
                      market_type=MarketType.TOTAL, line=47.5, label="Over 47.5",
                      model_prob=0.50, market_prob=0.50, cost=0.51)
    prop = make_signal(f"KXPY-{uuid.uuid4().hex[:6]}", game_id=gid,
                       market_type=MarketType.PASS_YARDS, team="KC", label="QB 250+")
    a = SimpleNamespace(season=2026, week=13, ensemble={gid: [ml_sig, tot, prop]},
                        contexts={gid: SimpleNamespace(game=game)})
    a.gid, a.ml, a.tot = gid, ml_sig, tot
    return a


def test_record_writes_model_x_rows_with_frozen_features(monkeypatch, tmp_path):
    from app.config import settings
    monkeypatch.setattr(settings, "DB_PATH", str(tmp_path / "mx.db"))
    a = _analysis()
    f = feats([inj(team="KC")], hard_news=True)
    xs.save(xs.validate({"schema": 1, "games": [
        {"game_id": a.gid, "as_of": NOW - 60, "features": f}]}, now=NOW), now=NOW)

    written = model_x.record(a, now=NOW)
    assert written == 2                                       # moneyline + total, never the prop
    rows = {r["market_type"]: r for r in store.connection().execute(
        "SELECT * FROM predictions WHERE game_id=? AND strategy='model_x'", (a.gid,))}
    assert set(rows) == {"moneyline", "total"}
    mlr = rows["moneyline"]
    assert mlr["ticker"] == a.ml.quote.ticker and mlr["selection"] == "Chiefs"
    assert mlr["market_prob"] == pytest.approx(0.56) and mlr["cost"] == pytest.approx(0.57)
    assert logit(mlr["model_prob"]) == pytest.approx(logit(0.60) - 0.35)
    assert logit(mlr["fair_prob"]) == pytest.approx(logit(0.60) - 0.35)
    assert logit(rows["total"]["model_prob"]) == pytest.approx(-0.35)   # QB out lowers over
    frozen = json.loads(mlr["features"])
    assert frozen["x_as_of"] == NOW - 60 and frozen["shift"] == pytest.approx(-0.35)
    assert frozen["features"]["injuries"][0]["player"] == "QB One"
    assert any("QB out on KC" in r for r in json.loads(mlr["reasoning"]))

    # Later X research does not rewrite what was frozen.
    xs.save(xs.validate({"schema": 1, "games": [
        {"game_id": a.gid, "as_of": NOW, "features": feats()}]}, now=NOW), now=NOW)
    again = store.connection().execute(
        "SELECT features FROM predictions WHERE id=?", (mlr["id"],)).fetchone()
    assert json.loads(again["features"])["shift"] == pytest.approx(-0.35)
    # Rows without features still insert (ensemble path) and store NULL.
    assert store.record_predictions([dict(mlr, strategy="ensemble", features=None,
                                          reasoning=[])]) == 1


# ------------------------------------------------------------------ 5. board

MX_FAM = ("model_x", "moneyline", "yes")
ENS_FAM = (board_mod.BOARD_STRATEGY, "moneyline", "yes")
VIEW = {"t": {"shift": 0.35, "reasons": ["QB out on BUF (QB One): +0.35 log-odds"],
              "x_as_of": NOW}}


def _board(ev_map, cal_map, views):
    rec = make_card(ticker="t", final_prob=0.40, cost=0.25)
    return board_mod.assemble([rec], evidence=ev_map, calibrators=cal_map, live_allowed=False,
                              risk=risk(), model_x_views=views)


def test_no_history_model_x_is_watching_with_zero_stake(caps):
    [card] = _board({ENS_FAM: ev("PROVEN")}, {ENS_FAM: FixedHit(0.36)}, VIEW)
    mx = card["model_x"]
    assert mx["applied"] is True and mx["strategy"] == "model_x"
    assert mx["evidence"]["state"] == "WATCHING" and mx["evidence"]["calls"] == 0
    assert mx["stake"] == 0 and mx["contracts"] == 0
    # No model_x calibrator: hit is the adjusted raw probability.
    assert logit(mx["raw_hit"]) == pytest.approx(logit(0.40) + 0.35, abs=1e-3)
    assert mx["hit"] == mx["raw_hit"]
    assert mx["adjustment"] == "QB out on BUF (QB One): +0.35 log-odds"


def test_no_view_is_present_but_not_applied(caps):
    [card] = _board({}, {ENS_FAM: FixedHit(0.36)}, {})
    mx = card["model_x"]
    assert mx["applied"] is False and mx["stake"] == 0
    assert mx["hit"] is None and mx["raw_hit"] is None and mx["edge_cents"] is None
    assert mx["adjustment"] is None


def test_proven_model_x_can_stake_while_ensemble_is_untouched(caps):
    base_ev, base_cal = {ENS_FAM: ev("PROVEN")}, {ENS_FAM: FixedHit(0.36)}
    [without] = board_mod.assemble([make_card(ticker="t", final_prob=0.40, cost=0.25)],
                                   evidence=base_ev, calibrators=base_cal, live_allowed=False,
                                   risk=risk())
    assert "model_x" not in without
    [card] = _board({**base_ev, MX_FAM: ev("PROVEN", family=MX_FAM)},
                    {**base_cal, MX_FAM: FixedHit(0.45)}, VIEW)
    mx = card["model_x"]
    assert mx["evidence"]["state"] == "PROVEN"
    assert mx["hit"] == 0.45 and mx["stake"] > 0
    assert {k: card[k] for k in ENSEMBLE_FIELDS} == {k: without[k] for k in ENSEMBLE_FIELDS}


def test_no_card_complements_the_yes_shift(caps):
    rec = make_card(ticker="t", side="no", market_type="spread", final_prob=0.60, cost=0.40,
                    market_prob=0.40)
    # The empty Calibrator shrinks a thin NO sample toward the market and can drop the card
    # (edge after fees <= 0). Pin the YES-side calibrator so the NO hit stays clearly +EV.
    cals = {(board_mod.BOARD_STRATEGY, "spread", "yes"): FixedHit(0.25)}
    [card] = board_mod.assemble([rec], evidence={}, calibrators=cals, live_allowed=False,
                                risk=risk(), model_x_views=VIEW)
    yes_x = model_x.apply_shift(0.40, 0.35)
    assert card["model_x"]["raw_hit"] == pytest.approx(1 - yes_x, abs=1e-4)


@pytest.fixture
def caps(monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "HARD_MAX_STAKE", 25.0)
    monkeypatch.setattr(settings, "HARD_DAILY_CAP", 100.0)


# ------------------------------------------------------------------ 6. NO side family

def test_model_x_gets_its_own_no_family_like_ensemble():
    rows = [{"strategy": "model_x", "market_type": "spread", "side": "yes", "game_id": f"g{i}",
             "selection": "KC -3.5", "model_prob": 0.6, "market_prob": 0.5, "cost": 0.52,
             "outcome": i % 2, "created_at": 1.0} for i in range(4)]
    groups = {("model_x", "spread", "yes"): rows, ("model_x", "moneyline", "yes"): rows,
              ("ensemble", "spread", "yes"): rows}
    out = evidence.with_no_sides(groups)
    assert ("model_x", "spread", "no") in out and ("ensemble", "spread", "no") in out
    assert ("model_x", "moneyline", "no") not in out
    no = out[("model_x", "spread", "no")]
    assert no is not rows and no[0]["side"] == "no"
    assert no[0]["model_prob"] == pytest.approx(0.4)
    assert evidence.assess(no).family == ("model_x", "spread", "no")
    assert evidence.assess(rows).family == ("model_x", "spread", "yes")


# ------------------------------------------------------------------ board_payload wiring

def test_board_payload_attaches_model_x_from_the_same_single_lookup(monkeypatch, tmp_path):
    import asyncio

    from app import engine
    from app.api import routes_trading
    from app.config import settings

    a = _analysis()
    a.built_at, a.warnings = time.time(), []
    rec = make_card(game_id=a.gid, ticker=a.ml.quote.ticker, final_prob=0.40, cost=0.25)

    async def cached(**_):
        return a

    async def cards(_a, _u):
        return [rec], []

    async def ev_load():
        return {}, {ENS_FAM: FixedHit(0.36)}

    monkeypatch.setattr(engine, "cached_analysis", cached)
    monkeypatch.setattr(routes_trading, "build_cards", cards)
    monkeypatch.setattr(evidence, "load", ev_load)
    monkeypatch.setattr(settings, "DB_PATH", str(tmp_path / "mxb.db"))
    now = time.time()
    xs.save(xs.validate({"schema": 1, "games": [
        {"game_id": a.gid, "as_of": now - 60, "features": feats([inj(team="KC")])}]},
        now=now), now=now)
    calls = []
    real = xs.latest_by_game_ids
    monkeypatch.setattr(xs, "latest_by_game_ids",
                        lambda ids, **kw: calls.append(list(ids)) or real(ids, **kw))

    payload = asyncio.run(routes_trading.board_payload(None))
    [card] = payload["cards"]
    assert calls == [[a.gid]]
    assert card["x_context"]["status"] == "LIVE"
    assert card["model_x"]["applied"] is True and card["model_x"]["stake"] == 0
    assert card["model_x"]["raw_hit"] < card["raw_hit"]        # QB out on the selection's team
    assert card["hit"] == 0.36                                 # ensemble unchanged
