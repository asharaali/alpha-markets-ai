"""ESPN NFL injuries + live scores on Board cards (display only, never in the model).

Review focus:
1. Parsing: "Active" (back/healthy) is excluded, real statuses kept, notes truncated, team codes
   mapped (WSH->WAS, LAR->LA, JAC->JAX).
2. The job fails soft: 500 / malformed JSON / timeout -> error recorded, old data kept (and it
   goes STALE with age), nothing raised.
3. The missing-note: replaced only when ESPN has data for BOTH teams; "no data" never turns
   into "healthy"; stale data keeps the unknown note.
4. Request path: /api/health never touches the ESPN cache or network; the board reads the file.
"""
from __future__ import annotations

import asyncio
import copy
import json
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core import http as core_http
from app.data import espn_nfl
from app.jobs import scheduler
from app.main import app

FIX = Path(__file__).parent / "fixtures" / "feeds"
INJ_RAW = (FIX / "espn_nfl_injuries.json").read_bytes()
SB_RAW = (FIX / "espn_nfl_scoreboard.json").read_bytes()
NOW = 1_797_000_000.0          # 2026-12-11, between the fixture's Thursday and Sunday games


def inj_payload():
    return json.loads(INJ_RAW)


def sb_payload():
    return json.loads(SB_RAW)


@pytest.fixture
def cache_path(tmp_path, monkeypatch):
    p = tmp_path / "espn_nfl.json"
    monkeypatch.setattr(espn_nfl, "PATH", p)
    espn_nfl._memo.update(key=None, blob=None)
    return p


@pytest.fixture
def no_backoff(monkeypatch):
    real = asyncio.sleep

    async def fast(_delay, *a, **k):
        await real(0)
    monkeypatch.setattr(core_http.asyncio, "sleep", fast)


def client_for(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def ok_handler(calls=None, injuries=INJ_RAW, scoreboard=SB_RAW):
    def handler(req: httpx.Request):
        if calls is not None:
            calls.append(req.url.path)
        if req.url.path.endswith("/injuries"):
            return httpx.Response(200, content=injuries)
        if req.url.path.endswith("/scoreboard"):
            return httpx.Response(200, content=scoreboard)
        return httpx.Response(404)
    return handler


def run_refresh(handler, now=NOW):
    async def go():
        async with client_for(handler) as c:
            return await espn_nfl.refresh(now=now, client=c)
    return asyncio.run(go())


# ---- parsing --------------------------------------------------------------------------------

def test_injuries_parse_excludes_active_and_keeps_real_statuses():
    teams, unmapped = espn_nfl.parse_injuries(inj_payload())
    assert unmapped == []
    assert set(teams) == {"ARI", "ATL", "BAL"}
    statuses = {p["status"] for lst in teams.values() for p in lst}
    assert statuses == {"Out", "Questionable", "Injured Reserve"}
    assert "Active" not in statuses
    raw_active = sum(1 for t in inj_payload()["injuries"] for e in t["injuries"] if e["status"] == "Active")
    raw_total = sum(len(t["injuries"]) for t in inj_payload()["injuries"])
    assert raw_active == 3 and sum(map(len, teams.values())) == raw_total - raw_active
    p = teams["ARI"][0]
    assert set(p) == {"player", "short", "pos", "status", "note", "date", "injury"}
    assert p["status"] == "Out" and p["pos"] and p["short"].startswith(p["short"][0])
    # Most severe first: IR before Questionable for BAL.
    assert teams["BAL"][0]["status"] == "Injured Reserve"


def test_long_comment_is_truncated():
    payload = inj_payload()
    payload["injuries"][0]["injuries"][0]["shortComment"] = "word " * 200
    payload["injuries"][0]["injuries"][0]["status"] = "Out"
    teams, _ = espn_nfl.parse_injuries(payload)
    notes = [p["note"] for p in teams["ARI"]]
    assert max(len(n) for n in notes) == espn_nfl.NOTE_MAX
    assert any(n.endswith("…") for n in notes)


def test_team_with_only_active_players_is_present_with_an_empty_list():
    payload = inj_payload()
    for e in payload["injuries"][0]["injuries"]:
        e["status"] = "Active"
    teams, _ = espn_nfl.parse_injuries(payload)
    assert teams["ARI"] == []            # IN the feed, nobody injured: data, not absence


@pytest.mark.parametrize("espn,ours", [("WSH", "WAS"), ("LAR", "LA"), ("JAX", "JAX"), ("JAC", "JAX"),
                                       ("LAC", "LAC"), ("LV", "LV"), ("KC", "KC"), ("NE", "NE")])
def test_team_code_mapping(espn, ours):
    assert espn_nfl.team_code(espn) == ours


def test_team_code_falls_back_to_display_name_and_unknown_is_reported():
    assert espn_nfl.team_code(None, "Washington Commanders") == "WAS"
    assert espn_nfl.team_code(None, "Los Angeles Rams") == "LA"
    payload = inj_payload()
    payload["injuries"][0]["displayName"] = "Nowhere Nobodies"
    for e in payload["injuries"][0]["injuries"]:
        e["athlete"]["team"]["abbreviation"] = "ZZZ"
    teams, unmapped = espn_nfl.parse_injuries(payload)
    assert "ARI" not in teams and unmapped == ["Nowhere Nobodies"]


def test_scoreboard_states_pre_in_post():
    payload = sb_payload()
    pre = espn_nfl.parse_scoreboard(payload)
    assert pre["MIN@NE"]["state"] == "pre" and pre["MIN@NE"]["away_score"] is None
    assert pre["MIN@NE"]["detail"] == "12/10 - 8:15 PM EST"

    live = copy.deepcopy(payload)
    comp = live["events"][0]["competitions"][0]
    comp["status"].update(period=3, displayClock="4:12")
    comp["status"]["type"].update(state="in", name="STATUS_IN_PROGRESS", completed=False)
    for c in comp["competitors"]:
        c["score"] = "21" if c["homeAway"] == "home" else "17"
    g = espn_nfl.parse_scoreboard(live)["MIN@NE"]
    assert (g["state"], g["detail"], g["away_score"], g["home_score"]) == ("in", "Q3 4:12", 17, 21)

    comp["status"]["type"].update(name="STATUS_HALFTIME")
    assert espn_nfl.parse_scoreboard(live)["MIN@NE"]["detail"] == "Halftime"

    comp["status"]["type"].update(state="post", name="STATUS_FINAL", completed=True, shortDetail="Final")
    g = espn_nfl.parse_scoreboard(live)["MIN@NE"]
    assert g["state"] == "post" and g["completed"] is True and g["detail"] == "Final"
    assert (g["away_score"], g["home_score"]) == (17, 21)


def test_scoreboard_maps_espn_abbreviations():
    payload = sb_payload()
    comp = payload["events"][0]["competitions"][0]
    for c in comp["competitors"]:
        c["team"]["abbreviation"] = "WSH" if c["homeAway"] == "away" else "LAR"
    assert "WAS@LA" in espn_nfl.parse_scoreboard(payload)


# ---- the job --------------------------------------------------------------------------------

def test_refresh_writes_cache_and_respects_intervals(cache_path):
    calls = []
    out = run_refresh(ok_handler(calls))
    assert sorted(out["fetched"]) == ["injuries", "scoreboard"] and out["errors"] == {}
    blob = json.loads(cache_path.read_text())
    assert blob["injuries"]["as_of"] == NOW and set(blob["injuries"]["teams"]) == {"ARI", "ATL", "BAL"}
    assert blob["scoreboard"]["as_of"] == NOW and "MIN@NE" in blob["scoreboard"]["games"]
    assert blob["source"] == "ESPN (unofficial)" and blob["errors"] == {}
    assert len(calls) == 2

    # 5 min later on a non-game day: nothing is due (scoreboard relaxes to 30 min).
    calls.clear()
    out = run_refresh(ok_handler(calls), now=NOW + 300)
    assert out["fetched"] == [] and calls == [] and out["scoreboard_every_s"] == 1800

    # 30 min later: both due again.
    out = run_refresh(ok_handler(calls), now=NOW + 1800)
    assert sorted(out["fetched"]) == ["injuries", "scoreboard"]


def test_game_day_polls_scoreboard_every_run_but_injuries_every_30_min(cache_path):
    thursday = 1_796_920_000.0           # 2026-12-10 ~11:46 ET; MIN@NE kicks off 8:15 PM ET
    run_refresh(ok_handler(), now=thursday)
    calls = []
    out = run_refresh(ok_handler(calls), now=thursday + 300)
    assert out["fetched"] == ["scoreboard"] and out["scoreboard_every_s"] == 300
    assert [c.rsplit("/", 1)[1] for c in calls] == ["scoreboard"]


@pytest.mark.parametrize("failure", ["http500", "malformed", "timeout", "wrong_shape"])
def test_failing_source_records_error_keeps_old_data_and_never_raises(cache_path, no_backoff, failure):
    run_refresh(ok_handler())
    old = json.loads(cache_path.read_text())

    def bad(req: httpx.Request):
        if failure == "http500":
            return httpx.Response(500)
        if failure == "malformed":
            return httpx.Response(200, content=b"{not json")
        if failure == "wrong_shape":
            return httpx.Response(200, content=b"[1, 2, 3]")
        raise httpx.ReadTimeout("timed out", request=req)

    later = NOW + 1800
    out = run_refresh(bad, now=later)                       # must not raise
    assert out["fetched"] == [] and set(out["errors"]) == {"injuries", "scoreboard"}
    blob = json.loads(cache_path.read_text())
    assert blob["injuries"]["teams"] == old["injuries"]["teams"]
    assert blob["scoreboard"]["games"] == old["scoreboard"]["games"]
    assert blob["injuries"]["as_of"] == NOW                 # still the old time, not "now"
    assert blob["errors"]["injuries"]["at"] == later

    # The kept data goes STALE with age, rather than reading as current.
    card = {"game_id": "2026_14_ATL_ARI", "missing": [espn_nfl.INJURY_UNKNOWN_NOTE]}
    [c] = espn_nfl.attach([card], blob, now=NOW + espn_nfl.STALE_AFTER_S + 60)
    assert c["injuries"]["stale"] is True
    assert c["missing"][0] == espn_nfl.INJURY_UNKNOWN_NOTE


def test_scheduler_job_records_error_and_carries_on(monkeypatch):
    async def boom():
        raise RuntimeError("unexpected")
    calls = {"n": 0}

    async def fake_sleep(_s):
        calls["n"] += 1
        if calls["n"] > 1:
            raise asyncio.CancelledError

    monkeypatch.setattr(scheduler.asyncio, "sleep", fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(scheduler._loop("espn_nfl_refresh_test", 300, boom))
    assert scheduler._status["espn_nfl_refresh_test"]["errors"] == 1
    assert "unexpected" in scheduler._status["espn_nfl_refresh_test"]["last_error"]


def test_job_is_scheduled_on_its_own_start_slot():
    specs = {n: i for n, i, _ in scheduler.job_specs()}
    assert specs["espn_nfl_refresh"] == 300
    delays = [scheduler.start_delay(n) for n in specs]
    assert scheduler.start_delay("espn_nfl_refresh") >= 540 and len(set(delays)) == len(delays)


# ---- attaching to cards ---------------------------------------------------------------------

def _cache(teams, games=None, as_of=NOW):
    return {"source": "ESPN (unofficial)", "as_of": as_of,
            "injuries": {"as_of": as_of, "teams": teams},
            "scoreboard": {"as_of": as_of, "games": games or {}}, "errors": {}}


INJ = {"player": "Example QB", "short": "E. QB", "pos": "QB", "status": "Out",
       "note": "out", "date": None, "injury": None}
OTHER_NOTE = "No kickoff weather forecast was available."


def _card(gid="2026_14_ATL_ARI"):
    return {"game_id": gid, "hit": 0.6, "edge_cents": 3.0, "stake": 0.0,
            "missing": [espn_nfl.INJURY_UNKNOWN_NOTE, OTHER_NOTE]}


def test_both_teams_present_replaces_the_unknown_note():
    card = _card()
    before = copy.deepcopy(card)
    [c] = espn_nfl.attach([card], _cache({"ATL": [], "ARI": [INJ]}), now=NOW + 60)
    assert card == before                                   # input not mutated
    assert espn_nfl.INJURY_UNKNOWN_NOTE not in c["missing"]
    assert any(n.startswith("ESPN lists no injured players for the Falcons as of") for n in c["missing"])
    assert any("not in the model" in n for n in c["missing"])
    assert c["missing"][-1] == OTHER_NOTE
    inj = c["injuries"]
    assert inj["away"] == [] and inj["home"][0]["player"] == "Example QB"
    assert inj["stale"] is False and inj["source"] == "ESPN (unofficial)" and inj["as_of"] == NOW
    assert "not in the model" in inj["note"]
    # Model numbers untouched.
    assert {k: c[k] for k in ("hit", "edge_cents", "stake")} == {k: card[k] for k in ("hit", "edge_cents", "stake")}


def test_one_team_missing_keeps_unknown_wording_for_that_side():
    [c] = espn_nfl.attach([_card()], _cache({"ARI": []}), now=NOW + 60)
    assert c["injuries"]["away"] is None and c["injuries"]["home"] == []
    joined = " ".join(c["missing"])
    assert "No injury report reached this game for the Falcons. Availability is unknown, not assumed healthy." in joined
    assert "ESPN lists no injured players for the Cardinals" in joined
    assert "Falcons as of" not in joined                    # never "no injuries" for the missing side


def test_no_team_in_feed_leaves_card_unchanged():
    card = _card()
    [c] = espn_nfl.attach([card], _cache({"KC": [INJ]}), now=NOW + 60)
    assert c == card


def test_stale_cache_keeps_unknown_note_and_adds_stale_note():
    [c] = espn_nfl.attach([_card()], _cache({"ATL": [], "ARI": []}),
                          now=NOW + espn_nfl.STALE_AFTER_S + 1)
    assert c["missing"][0] == espn_nfl.INJURY_UNKNOWN_NOTE
    assert c["missing"][1].startswith("ESPN injury data is stale (as of ")
    assert c["injuries"]["stale"] is True


def test_card_without_the_note_keeps_its_missing_list():
    card = {"game_id": "2026_14_ATL_ARI", "missing": [OTHER_NOTE]}
    [c] = espn_nfl.attach([card], _cache({"ATL": [], "ARI": []}), now=NOW + 60)
    assert c["missing"] == [OTHER_NOTE] and "injuries" in c


def test_live_attached_by_matchup_and_marked_stale_when_old():
    games = {"ATL@ARI": {"away": "ATL", "home": "ARI", "state": "in", "completed": False,
                         "detail": "Q3 4:12", "away_score": 17, "home_score": 21, "start": NOW - 3600}}
    [c] = espn_nfl.attach([_card()], _cache({}, games), now=NOW + 60)
    assert c["live"]["state"] == "in" and c["live"]["detail"] == "Q3 4:12"
    assert (c["live"]["away_score"], c["live"]["home_score"]) == (17, 21) and c["live"]["stale"] is False
    assert "injuries" not in c                             # no injury data: field absent
    [old] = espn_nfl.attach([_card()], _cache({}, games), now=NOW + espn_nfl.LIVE_STALE_AFTER_S + 1)
    assert old["live"]["stale"] is True
    # A different week's meeting of the same pair is not attached.
    far = {**_card(), "kickoff": "2026-10-01T17:00:00+00:00"}
    [x] = espn_nfl.attach([far], _cache({}, games), now=NOW + 60)
    assert "live" not in x


def test_game_teams_from_context_win_and_no_cache_is_a_noop():
    card = {"game_id": "weird-id", "missing": []}
    [c] = espn_nfl.attach([card], _cache({"ATL": [], "ARI": []}),
                          game_teams={"weird-id": ("ATL", "ARI")}, now=NOW)
    assert c["injuries"]["away"] == []
    assert espn_nfl.attach([_card()], None, now=NOW) == [_card()]
    assert espn_nfl.attach([_card()], {"garbage": 1}, now=NOW) == [_card()]


def test_board_payload_reads_the_cache_and_attaches(cache_path, monkeypatch):
    from types import SimpleNamespace

    from app import engine
    from app.api import routes_trading
    from app.research import board as board_mod, evidence

    run_refresh(ok_handler(), now=time.time())        # board_payload stamps with the real clock
    analysis = SimpleNamespace(season=2026, week=14, built_at=NOW, warnings=[], contexts={})

    async def cached(**_):
        return analysis

    async def cards(a, user):
        return [], []

    async def ev_load():
        return {}, {}
    monkeypatch.setattr(engine, "cached_analysis", cached)
    monkeypatch.setattr(routes_trading, "build_cards", cards)
    monkeypatch.setattr(evidence, "load", ev_load)
    monkeypatch.setattr(board_mod, "assemble", lambda *a, **k: [
        {**_card(), "evidence": {"state": "WATCHING"}},
        {**_card("2026_14_KC_BUF"), "evidence": {"state": "WATCHING"}}])
    monkeypatch.setattr(core_http, "request", _forbidden)          # handlers never fetch
    payload = asyncio.run(routes_trading.board_payload(None))
    a, b = payload["cards"]
    assert a["injuries"]["home"] and espn_nfl.INJURY_UNKNOWN_NOTE not in a["missing"]
    assert "injuries" not in b and b["missing"][0] == espn_nfl.INJURY_UNKNOWN_NOTE


async def _forbidden(*a, **k):
    raise AssertionError("request path must not fetch")


def test_read_is_memoised_on_mtime_and_survives_garbage(cache_path):
    assert espn_nfl.read() is None
    cache_path.write_text("{oops")
    assert asyncio.run(espn_nfl.read_async()) is None
    cache_path.write_text(json.dumps(_cache({"ATL": []})))
    first = espn_nfl.read()
    assert first["injuries"]["teams"] == {"ATL": []} and espn_nfl.read() is first


def test_health_does_not_touch_espn_cache_or_network(cache_path, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("/api/health must not touch ESPN")

    async def aboom(*a, **k):
        raise AssertionError("/api/health must not touch ESPN")
    monkeypatch.setattr(espn_nfl, "read", boom)
    monkeypatch.setattr(espn_nfl, "read_async", aboom)
    monkeypatch.setattr(espn_nfl, "refresh", aboom)
    monkeypatch.setattr(espn_nfl, "_read_file", boom)
    monkeypatch.setattr(core_http, "request", aboom)
    r = TestClient(app).get("/api/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"
