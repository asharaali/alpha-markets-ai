"""Feed 3: FEC fundraising for the races the Politics page already tracks.

Review focus:
1. Parsing the real-shape fixture: "LAST, FIRST" -> "First Last", string cash -> float, top 4 by receipts.
2. Matching is by office + state + district only (never by candidate name); governors are skipped.
3. No FEC_API_KEY => zero HTTP calls and a "not set" status (off, not broken).
4. Rate limits: per-run call budget resumes next run, 24 h full-refresh gate, pagination cap,
   HTTP 429 stops the run and keeps the old data marked stale.
5. The key never appears in error text, the cache file, or the scheduler's job status.
6. Atomic cache writes; /api/politics merges the section from the cache only; /api/health ignores it.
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

from app import auth
from app.config import settings
from app.core import http as core_http
from app.data.politics import fec, refresh
from app.jobs import scheduler
from app.main import app

FIX = json.loads((Path(__file__).parent / "fixtures" / "feeds" / "fec_candidate_totals.json").read_text())
KEY = "TESTKEY-not-real-0123456789abcdef"
T0 = 1_797_000_000.0
H = 3600.0


def run(coro):
    return asyncio.run(coro)


def races_state(*specs):
    """specs: (kind, state, district) -> a minimal races.json like the politics job writes."""
    races = {}
    for i, (kind, st, d) in enumerate(specs):
        races[f"EV{i}"] = {"kind": kind, "state": st, "district": d, "series": f"S{i}", "candidates": []}
    return {"races": races}


def senate_payload(state="NE"):
    p = copy.deepcopy(FIX)
    for r in p["results"]:
        r.update(office="S", state=state, district="00")
    return p


class Upstream:
    """MockTransport handler: records every request, answers per (office, state)."""

    def __init__(self, answers=None, default=None):
        self.answers = answers or {}
        self.default = default
        self.seen = []

    def __call__(self, request: httpx.Request):
        q = request.url.params
        self.seen.append((q.get("office"), q.get("state"), q.get("page"), q.get("api_key")))
        ans = self.answers.get((q.get("office"), q.get("state")), self.default)
        if callable(ans):
            return ans(request)
        if isinstance(ans, int):
            return httpx.Response(ans, json={"error": "nope"})
        return httpx.Response(200, json=ans if ans is not None else FIX)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(fec, "FILE", tmp_path / "fec.json")
    monkeypatch.setattr(fec, "RACES_FILE", tmp_path / "races.json")
    monkeypatch.setattr(fec, "SPACING_S", 0)
    monkeypatch.setattr(settings, "FEC_API_KEY", KEY)
    real_sleep = asyncio.sleep

    async def fast(_d, *a, **k):
        await real_sleep(0)
    monkeypatch.setattr(core_http.asyncio, "sleep", fast)

    def use(handler, races=None):
        if races is not None:
            (tmp_path / "races.json").write_text(json.dumps(races))

        def mk(*, timeout=None, headers=None, **_):
            return httpx.AsyncClient(transport=httpx.MockTransport(handler))
        monkeypatch.setattr(core_http, "make_client", mk)
        return handler
    use.dir = tmp_path
    return use


# ---- parsing ---------------------------------------------------------------------------------

def test_parse_fixture_names_money_and_top4():
    rows = fec.parse(FIX)
    assert len(rows) == len(FIX["results"])
    names = {r["fec_id"]: r["name"] for r in rows}
    assert names["H6AK01084"] == "Matthew Damian Schultz"
    assert "Jim C McDermott" in names.values()
    assert "David Ambrose II" in names.values()
    hill = next(r for r in rows if r["name"] == "Bill Hill")
    assert hill["cash_on_hand"] == 133267.15 and isinstance(hill["cash_on_hand"], float)
    assert hill["receipts"] == 3031789.37 and hill["disbursements"] == 2898522.22
    assert hill["district"] == "00" and hill["office"] == "H" and hill["incumbent"] is False
    assert hill["coverage_end_date"] == "2026-11-23"
    best = fec.top(rows)
    assert len(best) == 4 and best[0]["name"] == "Bill Hill"
    assert [c["receipts"] for c in best] == sorted((c["receipts"] for c in best), reverse=True)
    assert set(best[0]) == {"name", "party", "incumbent", "receipts", "disbursements", "cash_on_hand",
                            "coverage_end_date", "fec_id"}


def test_display_name_edge_cases():
    assert fec.display_name("O'BRIEN, MARY-KATE") == "Mary-Kate O'Brien"
    assert fec.display_name("SMITH, JOHN JR.") == "John Smith Jr."
    assert fec.display_name("") == ""
    assert fec.money("1,234.50") == 1234.5 and fec.money(None) is None and fec.money("n/a") is None


# ---- matching --------------------------------------------------------------------------------

def test_targets_group_by_office_and_state_and_skip_governors():
    t = fec.targets(races_state(("house", "AK", "AL"), ("house", "NJ", "7"), ("house", "NJ", "11"),
                                ("senate", "NE", None), ("governor", "MI", None)))
    assert list(t) == [("H", "AK"), ("H", "NJ"), ("S", "NE")]
    assert [r["key"] for r in t[("H", "NJ")]] == ["H-NJ-07", "H-NJ-11"]
    assert t[("H", "AK")][0]["district"] == "00"


def test_summarize_matches_state_and_district_not_names():
    rows = fec.parse(FIX)
    wanted = [{"key": "H-AK-00", "office": "H", "state": "AK", "district": "00"},
              {"key": "H-AK-01", "office": "H", "state": "AK", "district": "01"}]
    out = fec.summarize(wanted, rows)
    assert list(out) == ["H-AK-00"]                         # no FEC candidates in 01 -> no row
    race = out["H-AK-00"]
    assert race["candidates"][0]["name"] == "Bill Hill" and len(race["candidates"]) == 4
    assert race["total_receipts"] == pytest.approx(sum(r["receipts"] for r in rows))
    assert race["coverage_end_date"] == "2026-11-23"
    # A Senate row in the same state never lands on a House race.
    assert fec.summarize(wanted, fec.parse(senate_payload("AK"))) == {}


# ---- the job ---------------------------------------------------------------------------------

def test_no_key_makes_zero_http_calls_and_reports_not_set(env, monkeypatch):
    monkeypatch.setattr(settings, "FEC_API_KEY", "")

    def boom(*a, **k):
        raise AssertionError("no key => no network")
    monkeypatch.setattr(core_http, "make_client", boom)
    monkeypatch.setattr(core_http, "request", boom)
    (env.dir / "races.json").write_text(json.dumps(races_state(("house", "AK", "AL"))))
    out = run(fec.refresh(now=T0))
    assert out == {"status": "FEC_API_KEY not set", "calls": 0}
    sec = fec.section()
    assert sec["status"] == "key_missing" and sec["message"] == "FEC_API_KEY not set" and sec["races"] == []


def test_full_run_then_24h_gate_and_key_only_in_params(env):
    up = env(Upstream({("S", "NE"): senate_payload("NE")}),
             races_state(("house", "AK", "AL"), ("senate", "NE", None)))
    out = run(fec.refresh(now=T0))
    assert out["status"] == "ok" and out["calls"] == 2 and out["remaining"] == 0
    assert sorted((o, s) for o, s, _, _ in up.seen) == [("H", "AK"), ("S", "NE")]
    assert all(k == KEY for *_, k in up.seen)                  # sent as the api_key param
    sec = fec.section()
    labels = {r["key"]: r["label"] for r in sec["races"]}
    assert labels == {"H-AK-00": "AK-AL", "S-NE": "NE Senate"}
    assert sec["stale"] is False and sec["source"] == fec.SOURCE and sec["cycle"] == 2026
    assert KEY not in (env.dir / "fec.json").read_text()
    # Within 24 h: nothing to do, no calls.
    assert run(fec.refresh(now=T0 + 6 * H))["calls"] == 0
    assert len(up.seen) == 2
    # After 24 h: a full refresh again.
    assert run(fec.refresh(now=T0 + 25 * H))["calls"] == 2


def test_budget_limits_a_run_and_the_next_run_resumes(env, monkeypatch):
    monkeypatch.setattr(fec, "CALL_BUDGET", 1)
    up = env(Upstream({("S", "NE"): senate_payload("NE")}),
             races_state(("house", "AK", "AL"), ("senate", "NE", None)))
    out = run(fec.refresh(now=T0))
    assert out["status"] == "partial" and out["calls"] == 1 and out["remaining"] == 1
    assert fec.section()["stale"] is False                      # budget is not a failure
    out2 = run(fec.refresh(now=T0 + 6 * H))
    assert out2["status"] == "ok" and out2["calls"] == 1 and out2["remaining"] == 0
    assert len({(o, s) for o, s, _, _ in up.seen}) == 2
    assert run(fec.refresh(now=T0 + 12 * H))["calls"] == 0      # complete: wait for the 24 h gate


def test_429_stops_the_run_keeps_old_data_and_marks_stale(env):
    races = races_state(("house", "AK", "AL"), ("senate", "NE", None))
    env(Upstream({("S", "NE"): senate_payload("NE")}), races)
    run(fec.refresh(now=T0))
    before = {r["key"]: r for r in fec.section()["races"]}
    up = env(Upstream(default=429))
    out = run(fec.refresh(now=T0 + 25 * H))
    assert out["status"] == "rate_limited" and out["calls"] == 1      # stopped after the first 429
    sec = fec.section()
    assert sec["stale"] is True and sec["status"] == "rate_limited"
    assert {r["key"]: r["candidates"] for r in sec["races"]} == {k: v["candidates"] for k, v in before.items()}
    assert sec["fetched_at"] == T0
    assert len(up.seen) == 1


def test_one_state_failing_does_not_block_the_rest(env):
    env(Upstream({("H", "AK"): 500, ("S", "NE"): senate_payload("NE")}),
        races_state(("house", "AK", "AL"), ("senate", "NE", None)))
    out = run(fec.refresh(now=T0))
    assert out["status"] == "partial" and "H-AK" in out["error"]
    assert [r["key"] for r in fec.section()["races"]] == ["S-NE"]


def test_pagination_is_followed_only_when_needed_and_capped(env):
    many = copy.deepcopy(FIX)
    many["pagination"]["pages"] = 50
    up = env(Upstream(default=many), races_state(("house", "AK", "AL")))
    out = run(fec.refresh(now=T0))
    assert out["calls"] == fec.MAX_PAGES
    assert [pg for _, _, pg, _ in up.seen] == [str(i) for i in range(1, fec.MAX_PAGES + 1)]
    up2 = env(Upstream(default=FIX), races_state(("house", "AK", "AL")))
    run(fec.refresh(now=T0 + 25 * H))
    assert len(up2.seen) == 1                                   # pages == 1: no follow-up request


def test_key_never_in_error_text_cache_or_job_status(env, monkeypatch):
    def leaky(request):                                          # an exception that quotes the URL
        raise httpx.ConnectError(f"cannot reach {request.url}", request=request)
    env(Upstream(default=leaky), races_state(("house", "AK", "AL")))
    out = run(fec.refresh(now=T0))
    assert "cannot reach" in out["error"] and "api_key=***" in out["error"]   # recorded, scrubbed
    assert KEY not in json.dumps(out)
    assert KEY not in (env.dir / "fec.json").read_text()
    assert KEY not in json.dumps(fec.section())
    # 403 (bad key): stops the run, message names the setting, not the value.
    env(Upstream(default=403), races_state(("house", "AK", "AL")))
    out = run(fec.refresh(now=T0 + 25 * H))
    assert out["status"] == "error" and "FEC_API_KEY" in out["error"] and KEY not in out["error"]
    # Anything escaping the module is scrubbed before /api/status/jobs records it.

    async def explode(*a, **k):
        raise RuntimeError(f"GET {fec.URL}?api_key={KEY}&state=AK failed ({KEY})")
    monkeypatch.setattr(fec, "refresh", explode)
    with pytest.raises(RuntimeError) as ei:
        run(scheduler._fec_once())
    assert KEY not in str(ei.value) and "api_key=***" in str(ei.value)
    assert fec.scrub(f"x?api_key={KEY}&a=1") == "x?api_key=***&a=1"


def test_no_tracked_races_means_no_calls(env):
    up = env(Upstream(), races_state(("governor", "MI", None)))
    assert run(fec.refresh(now=T0))["calls"] == 0 and up.seen == []


def test_cache_write_is_atomic(env, monkeypatch):
    path = env.dir / "fec.json"
    fec._write(path, {"status": "ok", "races": {}})
    good = path.read_text()

    def broken(*a, **k):
        raise TypeError("not serialisable")
    monkeypatch.setattr(fec.json, "dumps", broken)
    with pytest.raises(TypeError):
        fec._write(path, {"status": "half"})
    assert path.read_text() == good
    assert [p.name for p in env.dir.iterdir()] == ["fec.json"]


# ---- request path ----------------------------------------------------------------------------

def test_api_politics_merges_fec_from_cache_and_omits_when_absent(env, tmp_path, monkeypatch):
    monkeypatch.setattr(refresh, "BLOB", tmp_path / "politics.json")
    (tmp_path / "politics.json").write_text(json.dumps({"ready": True, "sections": {"watch": []}}))

    async def boom(*a, **k):
        raise AssertionError("the request path fetched FEC")
    monkeypatch.setattr(fec, "refresh", boom)
    monkeypatch.setattr(core_http, "request", boom)
    name = f"fe{int(time.time() * 1000) % 10**9}"
    auth.create_user(name, "fec-test-pw")
    client = TestClient(app)
    try:
        client.post("/api/login", json={"username": name, "password": "fec-test-pw"})
        assert "fec" not in client.get("/api/politics").json()["sections"]
        fec._write(fec.FILE, {"status": "ok", "stale": False, "fetched_at": T0, "cycle": 2026, "done": {"H-AK": T0},
                              "races": {"H-AK-00": fec.summarize(
                                  [{"key": "H-AK-00", "office": "H", "state": "AK", "district": "00"}],
                                  fec.parse(FIX))["H-AK-00"]}})
        body = client.get("/api/politics").json()
        sec = body["sections"]["fec"]
        assert sec["races"][0]["label"] == "AK-AL" and sec["races"][0]["candidates"][0]["name"] == "Bill Hill"
        assert "done" not in sec and body["sections"]["watch"] == []
        # Not-ready blob stays exactly as before.
        (tmp_path / "politics.json").unlink()
        assert client.get("/api/politics").json() == {"ready": False}
    finally:
        auth.disable_user(name)


def test_health_touches_no_fec(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("/api/health must not touch FEC")

    async def aboom(*a, **k):
        raise AssertionError("/api/health must not touch FEC")
    monkeypatch.setattr(fec, "section", boom)
    monkeypatch.setattr(fec, "_load", boom)
    monkeypatch.setattr(fec, "refresh", aboom)
    monkeypatch.setattr(core_http, "request", aboom)
    r = TestClient(app).get("/api/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"


def test_fec_job_is_scheduled_every_6h_on_its_own_start_slot():
    specs = {n: i for n, i, _ in scheduler.job_specs()}
    assert specs["fec_refresh"] == 6 * 3600
    delays = [scheduler.start_delay(n) for n in specs]
    assert scheduler.start_delay("fec_refresh") == 610 and len(set(delays)) == len(delays)
