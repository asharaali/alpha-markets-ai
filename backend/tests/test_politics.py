"""Module 6 Politics: poll averages, Kalshi race parsing, the market's 2026 track record,
the incremental race refresh, and the private read path.

Review focus:
1. The track record uses prices from BEFORE polls opened, never the settled price.
2. Our poll average is reproducible by hand and never passes a stale poll off as current.
3. Settled races are fetched once; the per-run call budget holds; one bad race never blocks others.
4. The request path reads files only, and is private.
"""
import asyncio
import json
import time
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import auth
from app.data.politics import kalshi_politics as kp
from app.data.politics import polls, refresh
from app.jobs import scheduler
from app.main import app

FIX = Path(__file__).parent / "fixtures" / "politics"


def load(name):
    return json.loads((FIX / name).read_text())


EVENTS = load("kalshi_events.json")
CANDLES = load("kalshi_candles.json")


def event(series, suffix):
    return next(e for e in EVENTS[series]["events"] if e["event_ticker"].endswith(suffix))


# ---- polls ------------------------------------------------------------------------------------

def poll(pollster, end, a, b, n=1000, **kw):
    return {"pollster": pollster, "end_date": end, "start_date": end, "sample_size": n, "population": "rv",
            "answers": [{"choice": "Approve", "pct": a}, {"choice": "Disapprove", "pct": b}],
            "internal": False, "partisan": None, "subject": "Donald Trump", **kw}


def test_clean_drops_partisan_internal_and_incomplete_polls():
    rows = polls.clean([poll("A", "2026-11-20", 40, 55), poll("B", "2026-11-20", 45, 50, partisan="REP"),
                        poll("C", "2026-11-20", 45, 50, internal=True),
                        {**poll("D", "2026-11-20", 40, 55), "answers": [{"choice": "Approve", "pct": 40}]}],
                       "approval")
    assert [r["pollster"] for r in rows] == ["A"]


def test_average_keeps_latest_poll_per_pollster_and_decays_by_age():
    rows = polls.clean([poll("A", "2026-11-01", 50, 50), poll("A", "2026-11-20", 40, 56),
                        poll("B", "2026-11-13", 30, 60)], "approval")
    avg = polls.average(rows, date(2026, 11, 20), 14)
    # A's older poll is replaced; B is a week old so it carries half A's weight (same n).
    assert avg["pollsters"] == 2
    assert avg["a"] == pytest.approx((40 + 0.5 * 30) / 1.5, abs=0.01)
    assert avg["net"] == pytest.approx(avg["a"] - avg["b"], abs=0.02)
    assert polls.average(rows, date(2026, 12, 20), 14) is None


def test_real_votehub_approval_summary():
    rows = polls.clean(load("votehub_approval.json"), "approval")
    s = polls.summarize(rows, today=date(2026, 11, 24), window=polls.APPROVAL_WINDOW)
    assert s["dormant"] is False and s["current"]["pollsters"] >= 3
    assert 25 < s["current"]["a"] < 50 and s["current"]["b"] > s["current"]["a"]
    assert s["gaps"], "VoteHub's thin Jul-Oct stretch should be reported as a gap"


def test_generic_ballot_after_election_day_is_shown_as_final_not_current():
    subject, rows = polls.latest_subject(polls.clean(load("votehub_generic.json"), "generic-ballot"))
    assert subject == "2026"
    s = polls.summarize(rows, today=date(2026, 11, 26), window=polls.GENERIC_WINDOW)
    assert s["dormant"] is True and s["current"] is None and s["change_30d"] is None
    assert s["final"]["date"] == "2026-11-02" and s["final"]["a"] > s["final"]["b"]


def test_poll_watcher_is_newest_first_across_types():
    a = polls.clean(load("votehub_approval.json"), "approval")
    g = polls.clean(load("votehub_generic.json"), "generic-ballot")
    w = polls.watch(a, g, limit=10)
    assert len(w) == 10 and [r["end"] for r in w] == sorted((r["end"] for r in w), reverse=True)


# ---- Kalshi races -------------------------------------------------------------------------------

def test_race_series_are_recognised():
    got = kp.race_series([{"ticker": t} for t in ("SENATENE", "GOVPARTYMI", "KXGOVPARTYAK", "HOUSEMI8",
                                                   "HOUSEAKAL", "KXSENATE", "SENATEPARTY-MT", "KXPRESNOMD")])
    assert got == ["GOVPARTYMI", "HOUSEAKAL", "HOUSEMI8", "KXGOVPARTYAK", "SENATENE"]
    assert kp.describe("HOUSEMI8") == {"kind": "house", "state": "MI", "district": "8"}
    assert kp.describe("KXGOVPARTYAK")["kind"] == "governor"


def test_pre_price_uses_the_last_candle_before_polls_opened():
    assert kp.pre_price(CANDLES["SENATENE-26-R"]) == pytest.approx(0.67)
    # A candle after the cutoff is ignored even though it is the latest one.
    late = {"candlesticks": CANDLES["SENATENE-26-R"]["candlesticks"] +
            [{"end_period_ts": kp.CUTOFF + 3600, "price": {"close_dollars": "0.9990"}}]}
    assert kp.pre_price(late) == pytest.approx(0.67)
    # No trade in the hour: fall back to the bid/ask midpoint.
    quiet = {"candlesticks": [{"end_period_ts": kp.CUTOFF, "price": {},
                               "yes_bid": {"close_dollars": "0.40"}, "yes_ask": {"close_dollars": "0.50"}}]}
    assert kp.pre_price(quiet) == pytest.approx(0.45)


def test_parse_race_with_an_independent_and_pre_election_odds():
    ev = event("SENATENE", "-26")
    pre = {t: kp.pre_price(c) for t, c in CANDLES.items()}
    race = kp.parse_race("SENATENE", ev, pre)
    assert race["kind"] == "senate" and race["state"] == "NE" and race["settled"]
    parties = {c["name"]: c["party"] for c in race["candidates"]}
    assert parties["Dan Osborn"] == "I" and parties["Pete Ricketts"] == "R"
    assert race["winner_party"] == "R"
    assert sum(c["pre"] for c in race["candidates"]) == pytest.approx(1.0, abs=1e-3)
    assert race["candidates"][0]["name"] == "Pete Ricketts"           # sorted by pre-election odds


def test_unsettled_or_unpriced_race_is_not_scored():
    ev = event("SENATENE", "-26")
    race = kp.parse_race("SENATENE", ev, {})
    assert all(c["pre"] is None for c in race["candidates"])
    assert kp.track_record([race])["all"]["n"] == 0


def _race(pre_winner, pre_loser, won=True, series="X"):
    return {"series": series, "kind": "house", "state": "MI", "district": "1", "settled": True,
            "candidates": [{"name": "W", "party": "D", "won": won, "pre": pre_winner},
                           {"name": "L", "party": "R", "won": not won, "pre": pre_loser}]}


def test_track_record_separates_safe_seats_from_competitive_ones():
    races = [_race(0.98, 0.02) for _ in range(8)] + [_race(0.6, 0.4), _race(0.3, 0.7, series="UPSET")]
    rec = kp.track_record(races)
    assert rec["all"]["n"] == 10 and rec["all"]["favorite_won"] == pytest.approx(0.9)
    assert rec["competitive"]["n"] == 2 and rec["competitive"]["favorite_won"] == pytest.approx(0.5)
    assert rec["upsets"][0]["series"] == "UPSET" and rec["upsets"][0]["pre"] == 0.3
    top = next(b for b in rec["buckets"] if b["lo"] == 0.9)
    assert top["n"] == 8 and top["won"] == 1.0


def test_market_summaries():
    ctl = kp.outcomes(event("CONTROLH", "-2026"))
    assert ctl["settled"] and ctl["rows"][0]["prob"] == 1.0
    nom = kp.outcomes(event("KXPRESNOMD", "-28"), top=3)
    assert len(nom["rows"]) == 3 and nom["rows"][0]["prob"] >= nom["rows"][1]["prob"]
    seats = kp.ladder(event("KXSENATESEATSD", "-27"))
    assert seats["at_least"] >= 46 and seats["settled"] is False
    won = kp.ladder(event("KXDHOUSEWON", "-26NOV03"))
    assert won["at_least"] > 200
    br = kp.bracket(kp.pick(EVENTS["KXVHAPRPOTUS"], open_first=True))
    assert br and sum(r["prob"] for r in br["rows"]) == pytest.approx(1.0, abs=1e-3)
    assert [r["order"] for r in br["rows"]] == sorted(r["order"] for r in br["rows"])


# ---- refresh -----------------------------------------------------------------------------------

class FakeKalshi:
    def __init__(self, fail=()):
        self.calls, self.fail, self.seen = 0, set(fail), []

    async def election_series(self):
        self.calls += 1
        return ["SENATENE", "GOVPARTYMI", "HOUSEMI8"]

    async def events(self, series, limit=6):
        self.calls += 1
        self.seen.append(series)
        if series in self.fail:
            raise RuntimeError("Kalshi 503")
        return EVENTS[series]

    async def candles(self, series, ticker, cutoff=kp.CUTOFF):
        self.calls += 1
        return CANDLES.get(ticker) or {"candlesticks": [{"end_period_ts": kp.CUTOFF, "price": {"close_dollars": "0.5"}}]}


def run(coro):
    return asyncio.run(coro)


def test_races_fetch_once_isolate_failures_and_respect_budget(monkeypatch):
    state = {}
    k = FakeKalshi(fail={"GOVPARTYMI"})
    errors = run(refresh.update_races(k, state, now=1000.0))
    assert any("GOVPARTYMI" in e for e in errors)
    assert {r["series"] for r in state["races"].values()} == {"SENATENE", "HOUSEMI8"}
    # Settled + priced races are never fetched again; the failed one waits for the recheck window.
    k2 = FakeKalshi()
    run(refresh.update_races(k2, state, now=1000.0 + 60))
    assert k2.seen == []
    k3 = FakeKalshi()
    run(refresh.update_races(k3, state, now=1000.0 + refresh.OPEN_RECHECK_S + 1))
    assert k3.seen == ["GOVPARTYMI"]
    # Budget: a cold start stops once the call budget is spent.
    monkeypatch.setattr(refresh, "CALL_BUDGET", 2)
    k4 = FakeKalshi()
    run(refresh.update_races(k4, {}, now=1000.0))
    assert len(k4.seen) == 1


def test_build_blob_shape():
    state = {}
    run(refresh.update_races(FakeKalshi(), state, now=1000.0))
    now = time.mktime((2026, 11, 24, 12, 0, 0, 0, 0, -1))
    mev = {"control_house": event("CONTROLH", "-2026"), "senate_seats_d": event("KXSENATESEATSD", "-27"),
           "approval_market": kp.pick(EVENTS["KXVHAPRPOTUS"], open_first=True), "nominee_r": None}
    blob = refresh.build(state, mev, load("votehub_approval.json"), RuntimeError("down"), {"generic": "down"}, now=now)
    s = blob["sections"]
    assert blob["ready"] and "generic" not in s and blob["errors"] == {"generic": "down"}
    assert "polls" not in s["approval"] and len(s["watch"]) > 0
    assert s["markets"]["senate_seats_d"]["at_least"] >= 46 and s["markets"]["nominee_r"] == {}
    assert s["races"]["total"] == 3 and "NE" in s["races"]["map"]["senate"]
    assert s["races"]["map"]["governor"]["MI"][0]["winner_party"] == "D"
    assert [r["series"] for r in s["races"]["house"]] == ["HOUSEMI8"]
    assert s["races"]["record"]["all"]["n"] == 3


def test_politics_api_is_private_and_reads_files(tmp_path, monkeypatch):
    monkeypatch.setattr(refresh, "BLOB", tmp_path / "politics.json")
    name = f"po{int(time.time() * 1000) % 10**9}"
    auth.create_user(name, "politics-pw")
    client = TestClient(app)
    try:
        assert client.get("/api/politics").status_code == 401
        client.post("/api/login", json={"username": name, "password": "politics-pw"})

        async def boom(*a, **k):
            raise AssertionError("the request path fetched upstream")
        monkeypatch.setattr(polls, "fetch", boom)
        assert client.get("/api/politics").json() == {"ready": False}
        (tmp_path / "politics.json").write_text(json.dumps({"ready": True, "sections": {}}))
        assert client.get("/api/politics").json()["ready"] is True
    finally:
        auth.disable_user(name)


def test_politics_refresh_is_scheduled_on_its_own_start_slot():
    names = [n for n, _, _ in scheduler.job_specs()]
    assert "politics_refresh" in names
    delays = [scheduler.start_delay(n) for n in names]
    assert len(set(delays)) == len(delays)
