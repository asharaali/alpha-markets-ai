"""Feeds 2 + 4a: BLS releases, Atlanta Fed GDPNow (via FRED) and the Cleveland Fed inflation nowcast.

Review focus:
1. Parsing from real-shape trimmed payloads (tests/fixtures/feeds): MoM / YoY / payroll-change math,
   BLS's "HTTP 200 but REQUEST_NOT_PROCESSED", Cleveland's last-non-empty value and vline labels.
2. Rate limits: BLS and Cleveland are fetched at most every 6 h (re-used from the cached blob
   otherwise), a failed refetch keeps the old value marked stale, and failures are not retried
   for 2 h.
3. Fail-soft: each new source raising leaves the rest of the blob intact with an errors entry.
4. Request path: /api/macro returns the blob as written; /api/health touches none of this.
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import auth
from app.core import http as core_http
from app.data import nws
from app.data.macro import bls, cleveland, fred, refresh
from app.main import app
from tests.test_macro_api import sources  # noqa: F401 - shared fixture (all upstreams mocked)

FIX = Path(__file__).parent / "fixtures" / "feeds"
BLS_RAW = (FIX / "bls_timeseries.json").read_bytes()
MONTH_RAW = (FIX / "cleveland_nowcast_month.json").read_bytes()
QUARTER_RAW = (FIX / "cleveland_nowcast_quarter.json").read_bytes()
T0 = 1_797_000_000.0
H = 3600.0


def fake_make_client(handler):
    def mk(*, timeout=None, headers=None, **_):
        return httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                 headers={"User-Agent": core_http.USER_AGENT, **(headers or {})})
    return mk


@pytest.fixture
def no_backoff(monkeypatch):
    real = asyncio.sleep

    async def fast(_delay, *a, **k):
        await real(0)
    monkeypatch.setattr(core_http.asyncio, "sleep", fast)


# ---------------------------------------------------------------- BLS

def _bls_items(payload=None):
    return {i["id"]: i for i in bls.parse(payload or json.loads(BLS_RAW))}


def test_bls_cpi_mom_and_period_label_from_fixture():
    cpi = _bls_items()["CUSR0000SA0"]
    assert cpi["value"] == 337.476 and cpi["prev"] == 336.298 and cpi["period"] == "Oct 2026"
    assert cpi["as_of"] == "2026-10-01" and cpi["kind"] == "print" and cpi["source"] == "BLS"
    assert cpi["mom"] == pytest.approx((337.476 / 336.298 - 1) * 100, abs=1e-4)
    # Oct 2025 is "-" (the 2025 lapse): no YoY rather than a YoY against the wrong month.
    assert cpi["yoy"] is None


def test_bls_yoy_uses_the_same_month_a_year_earlier():
    payload = json.loads(BLS_RAW)
    for s in payload["Results"]["series"]:
        for row in s["data"]:
            if row["year"] == "2025" and row["period"] == "M10" and s["seriesID"].startswith("CUSR"):
                row["value"] = "324.800"
    items = _bls_items(payload)
    assert items["CUSR0000SA0"]["yoy"] == pytest.approx((337.476 / 324.8 - 1) * 100, abs=1e-4)
    assert items["CUSR0000SA0L1E"]["yoy"] == pytest.approx((339.9 / 324.8 - 1) * 100, abs=1e-4)


def test_bls_unemployment_change_in_points_and_payrolls_in_thousands():
    items = _bls_items()
    u = items["LNS14000000"]
    assert (u["value"], u["prev"], u["period"]) == (4.0, 4.1, "Nov 2026")
    assert u["change"] == pytest.approx(-0.1) and u["mom"] is None and u["yoy"] is None
    nfp = items["CES0000000001"]
    assert nfp["value"] == 159209 and nfp["change"] == pytest.approx(-6) and nfp["units"] == "thousands"


def test_bls_200_but_request_not_processed_is_a_failure():
    with pytest.raises(bls.BlsError, match="REQUEST_NOT_PROCESSED"):
        bls.parse({"status": "REQUEST_NOT_PROCESSED", "message": ["daily threshold reached"], "Results": {}})


def test_bls_fetch_is_one_batched_post_and_raises_on_quota(monkeypatch):
    calls = []

    def handler(req):
        calls.append((req.method, json.loads(req.content)))
        return httpx.Response(200, json={"status": "REQUEST_NOT_PROCESSED", "message": ["threshold"]})
    monkeypatch.setattr(bls, "make_client", fake_make_client(handler))
    with pytest.raises(bls.BlsError):
        asyncio.run(bls.fetch(now=T0))
    assert len(calls) == 1 and calls[0][0] == "POST"
    assert sorted(calls[0][1]["seriesid"]) == sorted(bls.SERIES)

    monkeypatch.setattr(bls, "make_client", fake_make_client(lambda req: httpx.Response(200, content=BLS_RAW)))
    sec = asyncio.run(bls.fetch(now=T0))
    assert sec["source"] == "BLS (official release)" and len(sec["items"]) == 4


# ---------------------------------------------------------------- Cleveland Fed

def test_cleveland_month_and_quarter_from_fixture():
    m = cleveland.parse_bytes(MONTH_RAW)
    assert m["period"] == "2026-12" and m["updated"] == "2026-12-09 00:00" and m["date"] == "12/09"
    assert m["cpi"] == pytest.approx(0.0863330493917688) and m["core_pce"] == pytest.approx(0.277154889526947)
    q = cleveland.parse_bytes(QUARTER_RAW)
    assert q["period"] == "2026:Q4" and q["cpi"] == pytest.approx(3.66130141622805)


def test_cleveland_takes_last_non_empty_value_and_ignores_vlines():
    chart = {"chart": {"subcaption": "2026-12", "_comment": "2026-12-09 00:00"},
             "categories": [{"category": [{"label": "12/07"}, {"label": "12/08"},
                                          {"label": "CPI Nov", "vline": "true"}]}],
             "dataset": [{"seriesname": "CPI Inflation", "data": [{"value": "0.2"}, {"value": "0.31"}, {"value": ""}]},
                         {"seriesname": "Core CPI Inflation", "data": [{"value": ""}, {"value": ""}]},
                         {"seriesname": "Actual CPI Inflation", "data": [{"value": "9.9"}]}]}
    out = cleveland.parse_chart([{"chart": {}}, chart])         # LAST element is the current month
    assert out["cpi"] == 0.31 and out["core_cpi"] is None and out["date"] == "12/08"
    with pytest.raises(cleveland.NowcastError):
        cleveland.parse_chart([])
    with pytest.raises(cleveland.NowcastError):
        cleveland.parse_bytes(b"{not json")


def test_cleveland_fetch_parses_off_the_loop_and_survives_half_failing(monkeypatch, no_backoff):
    def handler(req):
        if req.url.path.endswith("nowcast_month.json"):
            return httpx.Response(200, content=MONTH_RAW)
        return httpx.Response(404)
    monkeypatch.setattr(cleveland, "make_client", fake_make_client(handler))
    threaded = []
    real = asyncio.to_thread

    async def spy(fn, *a, **k):
        threaded.append(fn.__name__)
        return await real(fn, *a, **k)
    monkeypatch.setattr(cleveland.asyncio, "to_thread", spy)
    out = asyncio.run(cleveland.fetch())
    assert threaded == ["parse_bytes"]                       # the multi-MB parse ran in a worker thread
    assert out["period_month"] == "2026-12" and out["cpi_mom"] == pytest.approx(0.0863330493917688)
    assert out["period_quarter"] is None and out["cpi_qoq_ann"] is None and "quarter" in out["errors"]
    assert out["as_of"] == "2026-12-09 00:00"
    assert len(json.dumps(out)) < 2000                      # only the compact result is kept

    monkeypatch.setattr(cleveland, "make_client", fake_make_client(lambda r: httpx.Response(500)))
    with pytest.raises(cleveland.NowcastError):              # both halves down -> the feed fails as a whole
        asyncio.run(cleveland.fetch())


# ---------------------------------------------------------------- GDPNow

def test_gdpnow_quarter_label_from_the_fred_csv():
    rows = fred.parse_csv((FIX / "fred_gdpnow.csv").read_text())
    g = fred.gdpnow(fred.indicator("GDPNOW", rows))
    assert g["label"] == "GDPNow Q4 2026 (annualised real GDP growth)" and g["quarter"] == "Q4 2026"
    assert g["value"] == 1.508 and g["source"] == "Atlanta Fed GDPNow via FRED" and g["kind"] == "nowcast"
    assert fred.quarter_label("2027-01-01") == "Q1 2027" and fred.quarter_label("2026-07-01") == "Q3 2026"


# ---------------------------------------------------------------- refresh: reuse, stale, fail-soft

@pytest.fixture
def counted(sources, monkeypatch):  # noqa: F811
    counts = {"bls": 0, "cle": 0, "bls_fail": False, "cle_fail": False}
    items = list(_bls_items().values())

    async def bls_fetch(now=None):
        counts["bls"] += 1
        if counts["bls_fail"]:
            raise bls.BlsError("BLS REQUEST_NOT_PROCESSED: threshold")
        return {"items": items, "source": bls.SOURCE, "kind": "print"}

    async def cle_fetch():
        counts["cle"] += 1
        if counts["cle_fail"]:
            raise cleveland.NowcastError("HTTP 503")
        return cleveland.combine(cleveland.parse_bytes(MONTH_RAW), cleveland.parse_bytes(QUARTER_RAW))
    monkeypatch.setattr(bls, "fetch", bls_fetch)
    monkeypatch.setattr(cleveland, "fetch", cle_fetch)
    return counts


def build(prev, now):
    return asyncio.run(refresh.build(prev=prev, now=now))


def test_slow_feeds_are_reused_until_six_hours_then_refetched(counted):
    b1 = build({}, T0)
    assert (counted["bls"], counted["cle"]) == (1, 1)
    assert b1["sections"]["bls"]["fetched_at"] == T0 and b1["bls_fetched_at"] == T0
    assert b1["sections"]["nowcasts"]["inflation"]["cpi_mom"] == pytest.approx(0.0863330493917688)
    assert b1["sections"]["nowcasts"]["gdpnow"]["label"].startswith("GDPNow Q4 2026")

    b2 = build(b1, T0 + 5 * H)                               # 15-minute ticks inside the window: no calls
    assert (counted["bls"], counted["cle"]) == (1, 1)
    assert b2["sections"]["bls"] == b1["sections"]["bls"] and b2["sections"]["bls"]["stale"] is False
    assert b2["sections"]["nowcasts"]["inflation"] == b1["sections"]["nowcasts"]["inflation"]

    b3 = build(b2, T0 + 6 * H + 1)
    assert (counted["bls"], counted["cle"]) == (2, 2) and b3["bls_fetched_at"] == T0 + 6 * H + 1


def test_failed_refetch_keeps_old_values_marked_stale_and_backs_off(counted):
    b1 = build({}, T0)
    counted["bls_fail"] = counted["cle_fail"] = True
    b2 = build(b1, T0 + 7 * H)
    assert (counted["bls"], counted["cle"]) == (2, 2)
    assert b2["sections"]["bls"]["stale"] is True and b2["sections"]["bls"]["items"] == b1["sections"]["bls"]["items"]
    assert b2["sections"]["nowcasts"]["inflation"]["stale"] is True
    assert "refetch failed" in b2["errors"]["bls"] and "Cleveland Fed" in b2["errors"]["nowcasts"]
    assert b2["bls_fetched_at"] == T0                        # still the time of the data shown

    b3 = build(b2, T0 + 8 * H)                               # inside the 2 h retry back-off: no call
    assert (counted["bls"], counted["cle"]) == (2, 2)
    assert b3["sections"]["bls"]["stale"] is True and "refetch failed" in b3["errors"]["bls"]

    counted["bls_fail"] = counted["cle_fail"] = False
    b4 = build(b3, T0 + 9 * H + 1)
    assert (counted["bls"], counted["cle"]) == (3, 3)
    assert b4["sections"]["bls"]["stale"] is False and "bls" not in b4["errors"]


def test_bls_request_budget_stays_well_under_25_per_day(counted):
    counted["bls_fail"] = True                               # worst case: BLS down all day
    blob = {}
    for tick in range(96):                                   # macro_refresh every 15 min
        blob = build(blob, T0 + tick * 900)
    assert counted["bls"] <= 12 and counted["cle"] <= 12
    assert "bls" not in blob["sections"] and blob["errors"]["bls"]


def test_each_new_source_raising_leaves_the_rest_of_the_blob(counted, monkeypatch):
    counted["bls_fail"] = counted["cle_fail"] = True
    real = fred.fetch

    async def fred_fetch(series):
        if series == "GDPNOW":
            raise RuntimeError("FRED 500")
        return await real(series)
    monkeypatch.setattr(fred, "fetch", fred_fetch)
    blob = build({}, T0)
    assert "bls" not in blob["sections"] and "nowcasts" not in blob["sections"]
    assert "REQUEST_NOT_PROCESSED" in blob["errors"]["bls"]
    assert "GDPNow" in blob["errors"]["nowcasts"] and "Cleveland Fed" in blob["errors"]["nowcasts"]
    assert {"rates", "inflation", "jobs_growth", "fed", "markets", "recession", "sentiment"} <= set(blob["sections"])

    counted["cle_fail"] = False                              # one nowcast up, one down: partial section
    blob = build({}, T0)
    assert "gdpnow" not in blob["sections"]["nowcasts"] and blob["sections"]["nowcasts"]["inflation"]
    assert "GDPNow" in blob["errors"]["nowcasts"]


def test_refresh_reads_previous_blob_from_disk(counted):
    asyncio.run(refresh.refresh())
    asyncio.run(refresh.refresh())                          # second tick re-uses what the first wrote
    assert (counted["bls"], counted["cle"]) == (1, 1)


# ---------------------------------------------------------------- request path

def test_api_macro_returns_the_blob_as_written(sources, monkeypatch):  # noqa: F811
    blob = {"ready": True, "built_at": T0, "errors": {"bls": "x"},
            "sections": {"nowcasts": {"gdpnow": {"label": "GDPNow Q4 2026", "value": 1.5}}}}
    refresh.PATH.write_text(json.dumps(blob))

    async def boom(*a, **k):
        raise AssertionError("the request path fetched upstream")
    monkeypatch.setattr(bls, "fetch", boom)
    monkeypatch.setattr(cleveland, "fetch", boom)
    name = f"mf{int(time.time() * 1000) % 10**9}"
    auth.create_user(name, "macro-pw")
    client = TestClient(app)
    client.post("/api/login", json={"username": name, "password": "macro-pw"})
    body = client.get("/api/macro").json()
    auth.disable_user(name)
    assert body == blob


def test_health_touches_no_macro_feed(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("/api/health must not touch macro feeds")

    async def aboom(*a, **k):
        raise AssertionError("/api/health must not touch macro feeds")
    monkeypatch.setattr(refresh, "read", boom)
    monkeypatch.setattr(refresh, "build", aboom)
    monkeypatch.setattr(bls, "fetch", aboom)
    monkeypatch.setattr(cleveland, "fetch", aboom)
    monkeypatch.setattr(nws, "_get_json", aboom)
    monkeypatch.setattr(core_http, "request", aboom)
    r = TestClient(app).get("/api/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"
