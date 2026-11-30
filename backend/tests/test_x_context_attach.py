"""X context on Board cards: each card carries its game's stored X snapshot as `x_context`.

Review focus: the snapshot is display context only. hit, edge_cents, stake, contracts,
evidence, reasons and warnings must be identical with and without it (and with hard news),
a missing snapshot is OFF with nothing invented, and an old one is STALE but still visible.
"""
import asyncio
import copy
import time
import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import auth, engine
from app.api import routes_trading
from app.config import settings
from app.main import app
from app.research import board as board_mod
from app.research import evidence, journal, x_context
from app.research import x_context_store as xs
from tests.test_board import FixedHit, ev, make_card, risk

GID = "2026_11_CIN_WAS"
OTHER = "2026_11_KC_DAL"
NOW = 1_800_000_000.0
MODEL_FIELDS = ("hit", "raw_hit", "edge_cents", "stake", "contracts", "capped_by", "sizing_note",
                "evidence", "reasons", "missing", "warnings", "price", "market_prob")

SUMMARY = "Bengals starting QB ruled out; beat reporters confirm backup will start."
POSTS = [{"url": "https://x.com/i/status/123", "posted_at": "2026-11-27T18:01:00+00:00"}]


def _features(hard_news=True):
    return {"injuries": [{"player": "Joe Burrow", "team": "CIN", "status": "out",
                          "position": "QB", "starter": True}],
            "lineup": [], "line_move_chatter": None, "sentiment": None,
            "hard_news": hard_news,
            "hard_news_text": "Bengals starting QB ruled out." if hard_news else ""}


def _row(age_s, *, game_id=GID, hard_news=True, now=NOW):
    as_of = now - age_s
    row = {"game_id": game_id, "as_of": as_of, "received_at": as_of, "summary": SUMMARY,
           "posts": copy.deepcopy(POSTS), "features": _features(hard_news)}
    row["status"] = xs.status_for(row, now)
    row["stale"] = row["status"] == "STALE"
    return row


@pytest.fixture
def caps(monkeypatch):
    monkeypatch.setattr(settings, "HARD_MAX_STAKE", 25.0)
    monkeypatch.setattr(settings, "HARD_DAILY_CAP", 100.0)


def _proven_cards():
    """Two real assembled PROVEN cards with a non-zero stake, on two games."""
    recs = [make_card(final_prob=0.40, cost=0.25),
            make_card(recommendation_id="r2", game_id=OTHER, ticker="KXNFLGAME-26NOV23KCDAL-KC",
                      selection="Chiefs", matchup="Chiefs at Cowboys", final_prob=0.62, cost=0.30)]
    ev_map = {(board_mod.BOARD_STRATEGY, "moneyline", "yes"): ev("PROVEN")}
    cal_map = {(board_mod.BOARD_STRATEGY, "moneyline", "yes"): FixedHit(0.36)}
    cards = board_mod.assemble(recs, evidence=ev_map, calibrators=cal_map, live_allowed=False,
                               risk=risk())
    assert len(cards) == 2 and all(c["stake"] > 0 for c in cards)
    return cards


def _model_view(card):
    return {k: card.get(k) for k in MODEL_FIELDS}


# ------------------------------------------------------------------ pure attach

def test_no_snapshot_is_off_and_invents_nothing(caps):
    [card] = [c for c in _proven_cards() if c["game_id"] == GID]
    [out] = x_context.attach([card], {}, now=NOW)
    assert out["x_context"] == {"status": "OFF", "as_of": None, "summary": "", "posts": [],
                                "features": {}, "hard_news": False, "hard_news_text": "",
                                "stale": False}
    assert _model_view(out) == _model_view(card)


def test_fresh_snapshot_is_live_and_model_numbers_are_unchanged(caps):
    cards = _proven_cards()
    before = copy.deepcopy(cards)
    out = x_context.attach(cards, {GID: _row(60)}, now=NOW)
    assert cards == before                       # inputs are not mutated
    live = next(c for c in out if c["game_id"] == GID)
    xc = live["x_context"]
    assert xc["status"] == "LIVE" and xc["stale"] is False
    assert xc["as_of"] == NOW - 60
    assert xc["summary"] == SUMMARY and xc["posts"] == POSTS
    assert xc["hard_news"] is True and xc["hard_news_text"] == "Bengals starting QB ruled out."
    assert xc["features"]["injuries"][0]["player"] == "Joe Burrow"
    # The other game has no row: OFF.
    assert next(c for c in out if c["game_id"] == OTHER)["x_context"]["status"] == "OFF"
    # Bit-for-bit: every field except x_context is identical.
    for b, a in zip(before, out):
        assert {k: v for k, v in a.items() if k != "x_context"} == b


def test_old_snapshot_is_stale_but_still_shows_its_content(caps):
    [card] = [c for c in _proven_cards() if c["game_id"] == GID]
    [out] = x_context.attach([card], {GID: _row(xs.STALE_AFTER_S + 1)}, now=NOW)
    xc = out["x_context"]
    assert xc["status"] == "STALE" and xc["stale"] is True
    assert xc["summary"] == SUMMARY and xc["posts"] == POSTS and xc["hard_news"] is True
    # Exactly 45 minutes is still LIVE; staleness is strictly "older than".
    [edge] = x_context.attach([card], {GID: _row(xs.STALE_AFTER_S)}, now=NOW)
    assert edge["x_context"]["status"] == "LIVE"


def test_hard_news_does_not_change_stake_evidence_reasons_or_warnings(caps):
    cards = _proven_cards()
    none = x_context.attach(cards, {}, now=NOW)
    quiet = x_context.attach(cards, {GID: _row(60, hard_news=False)}, now=NOW)
    loud = x_context.attach(cards, {GID: _row(60, hard_news=True)}, now=NOW)
    for a, b, c in zip(none, quiet, loud):
        assert _model_view(a) == _model_view(b) == _model_view(c)
        assert c["evidence"]["state"] == "PROVEN"
    hn = next(c for c in loud if c["game_id"] == GID)
    assert hn["x_context"]["hard_news"] is True
    assert not any("ruled out" in r for r in hn["reasons"] + hn["warnings"])


def test_snapshot_is_copied_per_card():
    """Two cards on one game share the values, not the objects (one can't edit the other)."""
    cards = [{"id": "a", "game_id": GID}, {"id": "b", "game_id": GID}]
    a, b = x_context.attach(cards, {GID: _row(60)}, now=NOW)
    assert a["x_context"] == b["x_context"]
    a["x_context"]["posts"].append({"url": "x"})
    assert b["x_context"]["posts"] == POSTS


def test_game_ids_are_unique_and_skip_cards_without_one():
    cards = [{"game_id": GID}, {"game_id": GID}, {"game_id": OTHER}, {"game_id": None}, {}]
    assert x_context.game_ids(cards) == sorted([GID, OTHER])


# ------------------------------------------------------------------ journal

def test_journal_snapshots_the_cards_x_context():
    user = f"jx{uuid.uuid4().hex[:10]}"
    card = {"id": "c1", "ticker": f"KX-{uuid.uuid4().hex[:6]}", "side": "yes", "venue": "kalshi",
            "game_id": GID, "hit": 0.31, "price": 0.25, "edge_cents": 4.2, "reasons": [],
            "evidence": {"state": "WATCHING"}}
    [card] = x_context.attach([card], {GID: _row(60)}, now=NOW)
    journal.record(user, card, price=0.25, contracts=1)
    [entry] = journal.entries(user)
    assert entry["card"]["x_context"] == card["x_context"]
    assert entry["card"]["x_context"]["status"] == "LIVE"
    assert entry["card"]["x_context"]["hard_news_text"] == "Bengals starting QB ruled out."


# ------------------------------------------------------------------ live /api/board path

def _stub_board(monkeypatch):
    recs = [make_card(final_prob=0.40, cost=0.25),
            make_card(recommendation_id="r2", game_id=OTHER, ticker="KXNFLGAME-26NOV23KCDAL-KC",
                      selection="Chiefs", final_prob=0.62, cost=0.30)]
    analysis = SimpleNamespace(season=2026, week=11, built_at=time.time(), warnings=[])

    async def cached(**_):
        return analysis

    async def cards(a, user):
        return recs, []

    async def ev_load():
        return {}, {(board_mod.BOARD_STRATEGY, "moneyline", "yes"): FixedHit(0.36)}

    monkeypatch.setattr(engine, "cached_analysis", cached)
    monkeypatch.setattr(routes_trading, "build_cards", cards)
    monkeypatch.setattr(evidence, "load", ev_load)


def test_board_payload_reads_the_real_store_in_one_lookup(monkeypatch, tmp_path):
    _stub_board(monkeypatch)
    monkeypatch.setattr(settings, "DB_PATH", str(tmp_path / "xboard.db"))
    now = time.time()
    xs.save(xs.validate({"schema": 1, "games": [
        {"game_id": GID, "as_of": now - 60, "summary": SUMMARY, "posts": POSTS,
         "features": _features(True)}]}, now=now), now=now)

    calls = []
    real = xs.latest_by_game_ids

    def spy(ids, **kw):
        calls.append(list(ids))
        return real(ids, **kw)

    monkeypatch.setattr(xs, "latest_by_game_ids", spy)
    payload = asyncio.run(routes_trading.board_payload(None))
    assert calls == [sorted([GID, OTHER])]       # one call for the whole board
    by_game = {c["game_id"]: c for c in payload["cards"]}
    assert by_game[GID]["x_context"]["status"] == "LIVE"
    assert by_game[GID]["x_context"]["summary"] == SUMMARY
    assert by_game[GID]["x_context"]["hard_news"] is True
    assert by_game[OTHER]["x_context"]["status"] == "OFF"
    assert payload["counts"]["WATCHING"] == 2    # evidence counting untouched


def test_board_stays_up_with_off_cards_when_the_lookup_fails(monkeypatch):
    _stub_board(monkeypatch)

    def boom(ids, **kw):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(xs, "latest_by_game_ids", boom)
    payload = asyncio.run(routes_trading.board_payload(None))
    assert payload["cards"]
    assert all(c["x_context"]["status"] == "OFF" for c in payload["cards"])


def test_api_board_cards_carry_x_context(monkeypatch):
    _stub_board(monkeypatch)
    monkeypatch.setattr(xs, "latest_by_game_ids",
                        lambda ids, **kw: {GID: _row(60, now=time.time())})
    name = f"xb{uuid.uuid4().hex[:10]}"
    auth.create_user(name, "board-password")
    try:
        client = TestClient(app)
        client.post("/api/login", json={"username": name, "password": "board-password"})
        r = client.get("/api/board")
        assert r.status_code == 200
        by_game = {c["game_id"]: c for c in r.json()["cards"]}
        assert by_game[GID]["x_context"]["status"] == "LIVE"
        assert by_game[GID]["x_context"]["posts"] == POSTS
        assert by_game[OTHER]["x_context"]["status"] == "OFF"
    finally:
        auth.disable_user(name)
