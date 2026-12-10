"""The Odds API monthly credit guard (app.data.odds_budget) and its wiring in odds_api.

No live HTTP: every upstream call goes through an httpx.MockTransport that counts requests.
Time is a fake clock shared by the guard, the odds module and the AsyncTTLCache.
"""
from __future__ import annotations

import asyncio
import json
import logging
import types
from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.core import cache as cache_mod
from app.core import http as core_http
from app.core.types import Game
from app.data import odds_api, odds_budget

KEY = "test-odds-key-NEVER-SHOWN-0123456789"
T0 = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc).timestamp()   # ~30% into December
H = 3600.0

EVENT = {
    "home_team": "Kansas City Chiefs", "away_team": "Buffalo Bills",
    "commence_time": "2026-12-13T18:00:00Z",
    "bookmakers": [{"key": "draftkings", "markets": [
        {"key": "h2h", "outcomes": [{"name": "Kansas City Chiefs", "price": -150},
                                    {"name": "Buffalo Bills", "price": 130}]},
        {"key": "totals", "outcomes": [{"name": "Over", "price": -110, "point": 47.5},
                                       {"name": "Under", "price": -110, "point": 47.5}]},
    ]}],
}


def run(coro):
    return asyncio.run(coro)


def game(kickoff_ts, gid="2026_15_BUF_KC"):
    iso = (datetime.fromtimestamp(kickoff_ts, tz=timezone.utc).isoformat()
           if kickoff_ts is not None else "")
    return Game(game_id=gid, season=2026, week=15, game_type="REG", kickoff=iso,
                home="KC", away="BUF")


class Upstream:
    """Counts calls; `odds` / `sports` are (status, headers, body) or a callable(request)."""

    def __init__(self, odds=None, sports=None):
        self.odds = odds or (200, {"x-requests-remaining": "19997", "x-requests-used": "3",
                                   "x-requests-last": "3"}, [EVENT])
        self.sports = sports or (200, {"x-requests-remaining": "20000", "x-requests-used": "0",
                                       "x-requests-last": "0"}, [])
        self.calls = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append(path)
        spec = self.odds if path.endswith("/odds/") else self.sports
        if callable(spec):
            return spec(request)
        status, headers, body = spec
        return httpx.Response(status, headers=headers, json=body)

    @property
    def odds_calls(self):
        return sum(1 for p in self.calls if p.endswith("/odds/"))


@pytest.fixture
def env(monkeypatch, tmp_path):
    clock = {"now": T0}
    fake_time = types.SimpleNamespace(time=lambda: clock["now"])
    for mod in (odds_budget, odds_api, cache_mod):
        monkeypatch.setattr(mod, "time", fake_time)
    monkeypatch.setattr(settings, "ODDS_API_KEY", KEY)
    monkeypatch.setattr(settings, "ODDS_REGIONS", "us")
    monkeypatch.setattr(settings, "ODDS_CACHE_TTL", 900)
    monkeypatch.setattr(odds_budget, "PATH", tmp_path / "odds_budget.json")
    monkeypatch.setattr(odds_api._cache, "ttl", 900)

    async def no_sleep(*a, **k):
        return None
    monkeypatch.setattr(core_http.asyncio, "sleep", no_sleep)
    odds_budget.reset_for_tests()
    odds_api._cache.invalidate()
    for k in odds_api.QUOTA:
        odds_api.QUOTA[k] = None
    odds_api._GATE["reason"] = None

    up = Upstream()

    def install(upstream):
        nonlocal up
        up = upstream
        monkeypatch.setattr(odds_api, "make_client",
                            lambda *a, **k: httpx.AsyncClient(
                                transport=httpx.MockTransport(lambda r: up(r))))
        return upstream

    install(up)
    ns = types.SimpleNamespace(clock=clock, install=install, path=tmp_path / "odds_budget.json")
    ns.up = lambda: up
    yield ns
    odds_budget.reset_for_tests()
    odds_api._cache.invalidate()
    for k in odds_api.QUOTA:
        odds_api.QUOTA[k] = None
    odds_api._GATE["reason"] = None


@pytest.fixture
def alpha_log(caplog):
    """The app's 'alpha' logger does not propagate to root: attach caplog to it directly."""
    logger = logging.getLogger("alpha")
    old = logger.level
    logger.addHandler(caplog.handler)
    logger.setLevel(logging.DEBUG)
    caplog.handler.setLevel(logging.DEBUG)
    yield caplog
    logger.removeHandler(caplog.handler)
    logger.setLevel(old)


def soon_games(env):
    return [game(env.clock["now"] + 10 * H)]     # kickoff inside the 36 h window


# ------------------------------------------------------------------ cost model

def test_cost_model_is_markets_times_regions(monkeypatch):
    monkeypatch.setattr(settings, "ODDS_REGIONS", "us")
    assert odds_budget.cost_per_call() == 3
    assert odds_api.MARKETS == "h2h,spreads,totals"
    assert odds_budget.cost_per_call(regions="us,us2") == 6
    assert odds_budget.cost_per_call(markets="h2h", regions="us,uk,eu") == 3


# ------------------------------------------------------------------ headers + spend

def test_header_parsing_tolerates_junk():
    got = odds_budget.parse_headers({"x-requests-remaining": "15997",
                                     "x-requests-used": "4003.0", "x-requests-last": "abc"})
    assert got == {"remaining": 15997, "used": 4003, "last": None}


def test_spend_accumulates_and_survives_a_restart(env):
    out = run(odds_api.consensus(soon_games(env)))
    assert "2026_15_BUF_KC" in out and env.up().odds_calls == 1
    st = odds_budget.load()
    assert (st["spent"], st["calls"], st["remaining"]) == (3, 1, 19997)
    assert odds_api.QUOTA == {"remaining": 19997, "used": 3, "last": 3}
    # Simulated restart: memory gone, file stays.
    odds_budget.reset_for_tests()
    st = odds_budget.load()
    assert (st["spent"], st["calls"], st["remaining"]) == (3, 1, 19997)


def test_missing_cost_header_charges_the_cost_model(env):
    env.install(Upstream(odds=(200, {}, [EVENT])))
    run(odds_api.consensus(soon_games(env)))
    assert odds_budget.load()["spent"] == 3


def test_headers_are_read_on_error_responses(env):
    env.install(Upstream(odds=(401, {"x-requests-remaining": "0", "x-requests-used": "20000",
                                     "x-requests-last": "0"}, {"message": "out of credits"})))
    assert run(odds_api.consensus(soon_games(env))) == {}
    assert odds_api.QUOTA["remaining"] == 0
    st = odds_budget.load()
    assert st["remaining"] == 0 and st["used"] == 20000 and st["calls"] == 1
    # ... and that header now pauses polling.
    assert odds_budget.decide()["mode"] == "exhausted"


def test_429_is_never_retried_and_5xx_retried_once(env):
    up = env.install(Upstream(odds=(429, {"x-requests-last": "0"}, {})))
    assert run(odds_api.consensus(soon_games(env))) == {}
    assert up.odds_calls == 1
    odds_budget.reset_for_tests()
    odds_api._cache.invalidate()
    env.path.unlink()
    up = env.install(Upstream(odds=(503, {}, {})))
    assert run(odds_api.consensus(soon_games(env))) == {}
    assert up.odds_calls == 2                       # one retry, both charged conservatively
    assert odds_budget.load()["calls"] == 2


def test_failed_call_waits_a_full_ttl_before_trying_again(env):
    up = env.install(Upstream(odds=(503, {}, {})))
    run(odds_api.consensus(soon_games(env)))
    env.clock["now"] += 600
    run(odds_api.consensus(soon_games(env)))
    assert up.odds_calls == 2                       # the 2 attempts of the first call only
    env.clock["now"] += 301
    run(odds_api.consensus(soon_games(env)))
    assert up.odds_calls == 4


def test_used_counter_drop_means_a_new_billing_period(env):
    st = odds_budget.load()
    st.update(spent=9000, calls=3000, used=15000, remaining=5000, headers_at=T0)
    odds_budget.record_response(200, {"x-requests-used": "3", "x-requests-remaining": "19997",
                                      "x-requests-last": "3"})
    st = odds_budget.load()
    assert (st["spent"], st["calls"]) == (3, 1)


# ------------------------------------------------------------------ month rollover

def test_month_rollover_resets_spend(env):
    env.path.write_text(json.dumps({"month": "2026-11", "spent": 15000, "calls": 5000,
                                    "remaining": 5000, "used": 15000,
                                    "headers_at": T0 - 20 * 86400}))
    st = odds_budget.load()
    assert (st["month"], st["spent"], st["calls"]) == ("2026-12", 0, 0)
    # Last month's low remaining header does not block this month.
    assert odds_budget.decide()["mode"] != "exhausted"


# ------------------------------------------------------------------ pace backoff

def test_pace_backoff_doubles_then_quadruples_with_a_cap(env, monkeypatch):
    allowed = odds_budget.decide()["pace_allowed"]
    assert 4900 < allowed < 5300                   # 16,000 x ~0.306 + 200
    assert odds_budget.decide()["effective_ttl_s"] == 900
    odds_budget.load()["spent"] = allowed + 10
    d = odds_budget.decide()
    assert (d["mode"], d["backoff_factor"], d["effective_ttl_s"]) == ("backoff", 2, 1800)
    odds_budget.load()["spent"] = int(allowed * 1.3)
    d = odds_budget.decide()
    assert (d["backoff_factor"], d["effective_ttl_s"]) == (4, 3600)
    monkeypatch.setattr(settings, "ODDS_CACHE_TTL", 3600)
    assert odds_budget.decide()["effective_ttl_s"] == 3 * 3600   # 4 x 1 h capped at 3 h


def test_backoff_stretches_real_refreshes(env):
    odds_budget.load()["spent"] = 8000             # well ahead of ~5,100 pace
    run(odds_api.consensus(soon_games(env)))
    up = env.up()
    for step in (1200, 1200, 1199):                # 20-min ticks inside the 1 h TTL
        env.clock["now"] += step
        out = run(odds_api.consensus(soon_games(env)))
        assert out                                 # cached data still served
    assert up.odds_calls == 1
    env.clock["now"] += 1                          # 3600 s since the call
    run(odds_api.consensus(soon_games(env)))
    assert up.odds_calls == 2


# ------------------------------------------------------------------ exhaustion

def test_exhausted_by_spend_stops_polling(env, alpha_log):
    run(odds_api.consensus(soon_games(env)))       # warm the cache: 1 call
    odds_budget.load()["spent"] = 16000
    up = env.up()
    env.clock["now"] += 2 * H
    out = run(odds_api.consensus(soon_games(env)))
    run(odds_api.consensus(soon_games(env)))
    assert out and up.odds_calls == 1              # stale data within 6 h, no new call
    paused = [r for r in alpha_log.records if "polling paused" in r.getMessage()]
    assert len(paused) == 1                        # once an hour, not once per call
    q = odds_api.quota()
    assert q["mode"] == "exhausted" and "budget exhausted until 2027-01-01" in q["reset_note"]
    # Past the stale window: nothing, and the slate warning names the budget.
    env.clock["now"] += 7 * H
    assert run(odds_api.consensus(soon_games(env))) == {}
    warning = odds_api.cross_check_off_warning()
    assert "sportsbook cross-check is off" in warning and "budget exhausted" in warning
    assert up.odds_calls == 1


def test_exhausted_by_remaining_header_and_free_probe_lifts_it(env):
    st = odds_budget.load()
    st.update(remaining=3500, used=16500, headers_at=T0 - 60, last_probe_at=T0 - 60)
    d = odds_budget.decide()
    assert d["mode"] == "exhausted" and d["exhausted_by"] == "remaining"
    assert "billing period resets" in d["reset_note"]
    up = env.up()
    assert run(odds_api.consensus(soon_games(env))) == {}
    assert up.calls == []                          # probe not due yet, no /odds call
    assert "billing period" in odds_api.cross_check_off_warning()
    # 6 h later the free /sports probe sees the reset, and polling resumes.
    env.clock["now"] += 6 * H
    out = run(odds_api.consensus(soon_games(env)))
    assert out and up.calls[0].endswith("/sports/") and up.odds_calls == 1
    st = odds_budget.load()
    assert st["remaining"] == 19997 and st["spent"] == 3   # probe free; counter reset seen


def test_remaining_header_is_authoritative_over_own_count(env):
    st = odds_budget.load()
    st.update(spent=100, remaining=3999, used=16001, headers_at=T0)   # other usage on the key
    assert odds_budget.decide()["mode"] == "exhausted"
    st["remaining"] = 4000
    assert odds_budget.decide()["mode"] != "exhausted"


# ------------------------------------------------------------------ off-hours

def test_off_hours_stretches_ttl_only_when_sure(env):
    now = env.clock["now"]
    odds_budget.note_games([game(now + 3 * 86400)])
    d = odds_budget.decide()
    assert (d["mode"], d["effective_ttl_s"]) == ("off_hours", 7200)
    odds_budget.note_games([game(now + 10 * H, gid="g2")])   # one game inside 36 h
    assert odds_budget.decide()["mode"] == "normal"
    odds_budget.reset_for_tests()
    odds_budget.note_games([game(now - 1 * H)])               # in progress
    assert odds_budget.decide()["mode"] == "normal"
    odds_budget.reset_for_tests()
    odds_budget.note_games([game(now + 3 * 86400), game(None, gid="unknown")])
    assert odds_budget.decide()["mode"] == "normal"          # unsure -> no relax
    odds_budget.reset_for_tests()
    assert odds_budget.decide()["mode"] == "normal"          # nothing known -> no relax


def test_off_hours_skips_ticks(env):
    later = [game(env.clock["now"] + 4 * 86400)]
    run(odds_api.consensus(later))
    up = env.up()
    env.clock["now"] += 1800
    run(odds_api.consensus(later))
    assert up.odds_calls == 1
    env.clock["now"] += 5401
    run(odds_api.consensus(later))
    assert up.odds_calls == 2


# ------------------------------------------------------------------ in-flight + cold start

def test_one_fetch_in_flight_for_concurrent_callers(env):
    async def many():
        return await asyncio.gather(*[odds_api.consensus(soon_games(env)) for _ in range(5)])
    outs = run(many())
    assert all(outs) and env.up().odds_calls == 1


def test_restart_cannot_refetch_within_five_minutes(env):
    run(odds_api.consensus(soon_games(env)))
    odds_budget.reset_for_tests()
    odds_api._cache.invalidate()                   # cold memory, same state file
    env.clock["now"] += 120
    assert run(odds_api.consensus(soon_games(env))) == {}
    assert "waiting for the next Odds API refresh" in odds_api.cross_check_off_warning()
    env.clock["now"] += 181
    assert run(odds_api.consensus(soon_games(env)))
    assert env.up().odds_calls == 2


# ------------------------------------------------------------------ key hygiene

def test_key_never_in_quota_state_file_or_logs(env, alpha_log):
    def leaky(request):
        raise httpx.ConnectError(f"cannot reach {request.url}", request=request)
    env.install(Upstream(odds=leaky))
    assert run(odds_api.consensus(soon_games(env))) == {}
    odds_api._cache.invalidate()
    env.clock["now"] += H
    env.install(Upstream(odds=(401, {}, {"message": f"bad key {KEY}"})))
    assert run(odds_api.consensus(soon_games(env))) == {}
    text = "\n".join(r.getMessage() for r in alpha_log.records)
    assert "odds" in text.lower()                  # the failures were logged ...
    assert KEY not in text                         # ... without the key
    assert KEY not in json.dumps(odds_api.quota())
    assert KEY not in env.path.read_text()
    assert odds_api.scrub(f"GET /odds?apiKey={KEY}&regions=us") == "GET /odds?apiKey=***&regions=us"

    async def raw():
        return await odds_api._fetch()
    with pytest.raises(Exception) as ei:
        run(raw())
    assert KEY not in str(ei.value) and KEY not in str(getattr(ei.value, "detail", ""))


def test_quota_has_budget_fields(env):
    run(odds_api.consensus(soon_games(env)))
    q = odds_api.quota()
    for k in ("monthly_budget", "spent_this_month", "calls_this_month", "remaining",
              "plan_total", "projected_month_end", "mode", "effective_ttl_s",
              "next_allowed_at", "reset_note"):
        assert k in q
    assert (q["monthly_budget"], q["plan_total"], q["spent_this_month"]) == (16000, 20000, 3)
    assert q["remaining"] == 19997 and q["mode"] == "normal"
    assert q["next_allowed_at"] == pytest.approx(env.clock["now"] + 900)


def test_quota_when_unconfigured(monkeypatch):
    monkeypatch.setattr(settings, "ODDS_API_KEY", "")
    q = odds_api.quota()
    assert q["configured"] is False and q["mode"] == "disabled"
    assert run(odds_api.consensus([game(None)])) == {}


# ------------------------------------------------------------------ endpoints

def test_status_jobs_includes_odds_block_and_health_untouched(env, monkeypatch):
    from app.main import app
    from app.api import routes_system

    def boom():
        raise AssertionError("/api/health must not read the odds budget")

    client = TestClient(app)
    real_quota = odds_api.quota
    monkeypatch.setattr(odds_api, "quota", boom)
    health = client.get("/api/health")
    assert health.status_code == 200
    assert set(health.json()) == {"status", "app", "version", "uptime_seconds"}
    monkeypatch.setattr(odds_api, "quota", real_quota)

    # /api/status/jobs is behind the session gate in production; call the handler directly
    # to check the payload shape without logging in.
    body = routes_system.job_status()
    assert "jobs" in body and body["odds"]["monthly_budget"] == 16000
    assert KEY not in json.dumps(body, default=str)

    monkeypatch.setattr(odds_api, "quota", boom)
    body = routes_system.job_status()
    assert body["odds"] is None and "jobs" in body
