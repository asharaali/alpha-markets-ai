"""Game sheets: BET / PASS rules, matching, and the paper record."""
import asyncio

import pytest
from fastapi.testclient import TestClient

from app.data.sports import kalshi_prices
from app.main import app
from app.research import paper, sheets, sheets_job
from app.risk import fees
from app.tracking import store

NOW = 1_800_000_000.0


def r(ask=0.50, bid=0.49, model=0.60, book=0.60, **kw):
    return sheets.row(selection="A to win", ticker="T-A", side="yes", market="winner", bid=bid, ask=ask,
                      model=model, book=book, **kw)


def sheet(*rows, start=NOW + 7200, **kw):
    return {"id": "E1", "sport": "soccer", "league": "Premier League", "matchup": "A vs B", "start": start,
            "started": False, "rows": list(rows), **kw}


def test_max_price_leaves_the_margin_after_fees_and_one_cent_more_does_not():
    p = sheets.max_price(0.60)
    assert 0.60 - p - fees.fee_per_contract(p) >= sheets.MIN_EDGE
    q = p + 0.01
    assert 0.60 - q - fees.fee_per_contract(q) < sheets.MIN_EDGE
    assert sheets.max_price(0.02) is None and sheets.max_price(None) is None


def test_both_opinions_must_beat_the_price():
    assert r()["clears"]
    assert not r(book=0.51)["clears"] and not r(model=0.51)["clears"]
    assert r(book=None)["fair"] is None and not r(book=None)["clears"]
    assert not r(model=None)["clears"]


def test_a_wide_or_one_sided_market_is_never_a_pick():
    assert not r(bid=0.40)["clears"]
    assert not r(bid=None)["clears"]


def test_bet_needs_a_proven_record_otherwise_it_is_a_paper_pick():
    paper_only = sheets.finish(sheet(r()), state="WATCHING", now=NOW)
    assert (paper_only["verdict"], paper_only["paper"]) == ("PASS", True)
    proven = sheets.finish(sheet(r()), state="PROVEN", now=NOW)
    assert (proven["verdict"], proven["paper"]) == ("BET", False)


@pytest.mark.parametrize("over", [{"start": NOW - 60}, {"start": NOW + 60}, {"start": None}, {"started": True}])
def test_no_pick_once_the_game_starts_or_is_about_to(over):
    out = sheets.finish({**sheet(r()), **over}, state="PROVEN", now=NOW)
    assert out["verdict"] == "PASS" and out["pick"] is None and not out["paper"]


def test_the_reason_does_not_claim_a_game_started_early():
    f = lambda **o: sheets.finish({**sheet(r()), **o}, state="PROVEN", now=NOW)["reason"]  # noqa: E731
    assert f(start=NOW + 60).startswith("About to start") and f(start=NOW - 60).startswith("Game started")
    assert f(start=None).startswith("Start time unknown")


def game(h, a, start=NOW, **kw):
    return {"id": h, "start": start, "state": "pre", "home": {"name": h, "short": h}, "away": {"name": a, "short": a},
            "book": {"home": 0.5, "draw": 0.25, "away": 0.25}, "elo": {"home": 0.6, "draw": 0.2, "away": 0.2}, **kw}


def event(*names, start=NOW):
    return {"event": "KX-1", "league": "epl", "start": start, "rules": "",
            "sides": [{"ticker": f"KX-1-{n}", "name": n, "bid": 0.3, "ask": 0.31, "volume": 1.0} for n in names]}


def test_home_and_away_come_from_the_fixture_not_the_order_kalshi_lists():
    s = sheets.soccer_sheet(event("Tie", "Leeds United", "Aston Villa"), [game("Aston Villa", "Leeds United")], "EPL")
    by = {x["selection"]: x for x in s["rows"]}
    assert by["Aston Villa to win"]["book"] == 0.5 and by["Leeds United to win"]["book"] == 0.25
    assert by["Draw"]["model"] == 0.2


def test_doubtful_match_gets_no_odds():
    ev = event("Tie", "Manchester United", "Arsenal")
    assert sheets.match_event(ev, [game("Manchester City", "Arsenal")]) is None
    assert sheets.match_event(ev, [game("Manchester United", "Arsenal", start=NOW + 86400)]) is None
    s = sheets.soccer_sheet(ev, [], "EPL")
    assert s["notes"] and all(x["book"] is None for x in s["rows"])


@pytest.mark.parametrize("a,b,same", [
    ("Manchester United", "Manchester City", False), ("Real Madrid", "Atletico Madrid", False),
    ("Sheffield United", "Sheffield Wednesday", False), ("Inter", "Inter Milan", True),
    ("Atletico Madrid", "Atlético Madrid", True), ("Aston Villa", "Aston Villa", True)])
def test_clubs_from_one_city_are_told_apart(a, b, same):
    assert (sheets.similarity(a, {"name": b, "short": b}) >= 0.72) is same


def test_espn_line_is_used_for_the_nfl_winner_only_before_kickoff():
    g = {"state": "pre", "book": {"home": 0.26}, "home": {"abbr": "PHI"}, "away": {"abbr": "HOU"}}
    assert sheets_job.espn_nfl_lines({"slate": [g]}) == {("HOU", "PHI"): 0.26}
    assert sheets_job.espn_nfl_lines({"slate": [{**g, "state": "in"}]}) == {}
    assert sheets_job.espn_nfl_lines(None) == {}


def test_unloaded_ratings_are_not_an_opinion():
    s = sheets.soccer_sheet(event("Tie", "Leeds", "Villa"), [game("Villa", "Leeds")], "EPL", rated=False)
    assert all(x["model"] is None and not x["clears"] for x in s["rows"])
    assert not sheets_job.rated({"backfill": {"done": 7, "total": 10}})
    assert sheets_job.rated({"backfill": {"done": 8, "total": 10}})


def test_tennis_longshot_carries_the_measured_warning():
    ev = event("Big Dog", "Favourite")
    ev["sides"][0].update(bid=0.10, ask=0.11)
    s = sheets.tennis_sheet(ev, "ATP")
    assert "Longshot trap" in s["rows"][0]["why"] and "Longshot" not in s["rows"][1]["why"]


def test_kalshi_start_time_is_three_hours_before_the_expected_end():
    e = kalshi_prices.parse([{"ticker": "X-A", "event_ticker": "X", "yes_sub_title": "A", "yes_bid_dollars": "0.0000",
                              "yes_ask_dollars": "0.4000", "occurrence_datetime": "2026-12-21T23:00:00Z"}], "epl")[0]
    assert e["start"] == 1797883200.0          # 20:00 UTC kickoff
    assert e["sides"][0]["bid"] is None and e["sides"][0]["ask"] == 0.4


@pytest.fixture
def clean():
    paper._conn().execute("DELETE FROM paper_picks")
    yield
    with store.transaction() as c:
        c.execute("DELETE FROM paper_picks")


def test_first_price_is_locked_and_grading_pays_the_side_bought(clean, monkeypatch):
    no = sheets.row(selection="Under", ticker="T", side="no", market="total", bid=0.49, ask=0.50, model=0.6, book=0.6)
    s = sheets.finish(sheet(no), state="WATCHING", now=NOW)
    assert paper.record([s], now=NOW) == 1
    s["pick"] = {**s["pick"], "price": 0.10}
    assert paper.record([s], now=NOW + 60) == 0
    assert paper.report()["recent"][0]["price"] == 0.50

    async def settled(client, ticker):
        return 0.0
    monkeypatch.setattr(kalshi_prices, "settlement", settled)
    assert asyncio.run(paper.grade(now=NOW + 7200)) == 0            # still playing
    assert asyncio.run(paper.grade(now=NOW + 5 * 3600)) == 1
    rec = paper.report()["sports"]["soccer"]
    assert rec["won"] == 1 and rec["roi"] == pytest.approx((1 - 0.5 - fees.fee_per_contract(0.5)) / 0.5, abs=1e-3)


def test_proven_needs_enough_picks_and_an_interval_above_zero():
    win, lose = {"price": 0.5, "payout": 1.0}, {"price": 0.5, "payout": 0.0}
    assert paper.assess([win] * 100 + [lose] * 30)["state"] == "WATCHING"      # great, but only 130
    assert paper.assess([win] * 110 + [lose] * 50)["state"] == "PROVEN"
    assert paper.assess([win] * 85 + [lose] * 75)["state"] == "WATCHING"       # could be luck
    assert paper.assess([win] * 10 + [lose] * 40)["state"] == "FAILING"


def test_endpoint_is_private():
    assert TestClient(app).get("/api/sheets").status_code == 401
