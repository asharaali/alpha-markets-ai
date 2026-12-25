"""ESPN spread/total prices, player props as legs, and the parlay alert."""
import asyncio

import pytest

from app.config import settings
from app.data.odds_api import GameConsensus
from app.data.sports import espn, kalshi_prices
from app.research import alerts, sheets
from app.risk import fees


def test_two_way_prices_drop_the_vig_and_need_both_sides():
    m = {"home": {"close": {"line": "-3", "odds": "-118"}}, "away": {"close": {"line": "+3", "odds": "-101"}}}
    got = espn._two_way(m, "home", "away")
    assert got["line"] == -3 and got["prob"] == pytest.approx(0.5186, abs=1e-3)
    assert espn._two_way({"over": {"close": {"line": "o48.5", "odds": "-110"}}, "under": {"close": {"odds": "-110"}}},
                         "over", "under") == {"line": 48.5, "prob": 0.5}
    assert espn._two_way({"home": m["home"]}, "home", "away") is None
    assert espn._two_way(None, "home", "away") is None


@pytest.mark.parametrize("line,prob", [(3.0, 0.5186), (3.0, 0.45), (-6.5, 0.5), (0.0, 0.52)])
def test_center_reproduces_the_books_price_at_its_own_line(line, prob):
    at = lambda m: GameConsensus(None, "H", "A", "", margin=m).margin_distribution(None)  # noqa: E731
    d = at(sheets._center(at, line, prob))
    over, under = d.prob_over(line), d.prob_under(line)
    assert over / (over + under) == pytest.approx(prob, abs=0.003)


def market(ticker, bid, ask):
    return {"ticker": ticker, "event_ticker": ticker.rsplit("-", 1)[0], "yes_sub_title": "P: 1+",
            "yes_bid_dollars": str(bid), "yes_ask_dollars": str(ask)}


def test_props_keep_real_prices_and_drop_longshots():
    g = "KXNFLTD-26DEC25GBCHI-"
    out = kalshi_prices.parse_props([market(g + "A", 0.53, 0.54), market(g + "B", 0.02, 0.04), market(g + "C", 0, 0.5),
                                     market(g + "D", 0.3, 0.4)], "Touchdowns")
    assert [p["ticker"] for p in out["26DEC25GBCHI"]] == [g + "A"]


def sheet(name, fair, edge, verdict="PASS", pick=True):
    return {"matchup": name, "start": 1e9, "verdict": verdict,
            "pick": {"selection": f"{name} win", "ticker": name, "side": "yes", "fair": fair, "edge_cents": edge} if pick else None}


def test_parlay_needs_two_picks_and_a_price_that_pays():
    assert alerts.value_parlay([sheet("A", 0.6, 5), sheet("B", 0.6, 5, pick=False)]) is None
    p = alerts.value_parlay([sheet("A", 0.6, 5), sheet("B", 0.5, 9), sheet("C", 0.5, 3), sheet("D", 0.5, 2)])
    assert [x["ticker"] for x in p["legs"]] == ["B", "A", "C"] and p["fair"] == pytest.approx(0.15)
    ret = lambda q: p["fair"] / (q + fees.fee_per_contract(q)) - 1  # noqa: E731
    assert ret(p["max_quote"]) >= 0.10 > ret(p["max_quote"] + 0.001)


def test_unproven_parlay_says_so():
    a, b = sheet("A", 0.6, 5, "BET"), sheet("B", 0.6, 5)
    m = alerts.message(alerts.value_parlay([a, b]))
    assert "not proven" in m["title"] and "Paper only" in m["message"]
    assert alerts.message(alerts.value_parlay([a, {**b, "verdict": "BET"}]))["title"] == "Value parlay"


class Client:
    calls, status = [], 200

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return None

    async def post(self, url, json):
        import httpx
        Client.calls.append(json)
        return httpx.Response(Client.status, request=httpx.Request("POST", url))


def test_alert_is_off_by_default_sent_once_and_retried_after_a_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(alerts, "PATH", tmp_path / "alerts.json")
    monkeypatch.setattr("app.core.http.make_client", lambda **k: Client())
    Client.calls = []
    p = alerts.value_parlay([sheet("A", 0.6, 5), sheet("B", 0.6, 5)])
    q = alerts.value_parlay([sheet("A", 0.6, 5), sheet("C", 0.6, 5)])
    send = lambda x, now: asyncio.run(alerts.notify(x, now=now))  # noqa: E731
    monkeypatch.setattr(settings, "NTFY_TOPIC", "")
    assert send(p, 1000) is False and Client.calls == []
    monkeypatch.setattr(settings, "NTFY_TOPIC", "t")
    monkeypatch.setattr(Client, "status", 500)
    assert send(p, 1000) is False
    monkeypatch.setattr(Client, "status", 200)
    assert send(p, 1001) is True and send(p, 90000) is False and send(None, 90000) is False
    assert send(q, 1100) is False and send(q, 5000) is True       # different legs: at most one an hour
    assert len(Client.calls) == 3


def test_each_game_alerts_once_and_does_not_hold_back_the_parlay(tmp_path, monkeypatch):
    monkeypatch.setattr(alerts, "PATH", tmp_path / "alerts.json")
    monkeypatch.setattr("app.core.http.make_client", lambda **k: Client())
    monkeypatch.setattr(settings, "NTFY_TOPIC", "t")
    Client.calls = []

    def s(name, verdict="PASS", pick=True):
        x = {**sheet(name, 0.6, 5, verdict, pick), "id": name}
        if pick:
            x["pick"].update(price=0.31, max_price=0.32)
        return x
    send = lambda xs, now: asyncio.run(alerts.notify_picks(xs, now=now))  # noqa: E731
    assert send([s("A", pick=False)], 1000) == 0 and Client.calls == []
    monkeypatch.setattr(Client, "status", 500)
    assert send([s("A")], 1000) == 0
    monkeypatch.setattr(Client, "status", 200)
    assert send([s("A")], 1001) == 1 and send([s("A")], 1002) == 0
    assert Client.calls[-1]["title"] == "Paper pick (not proven)" and "31¢ now, pay 32¢ or less" in Client.calls[-1]["message"]
    assert send([s("A"), s("B"), s("C")], 1003) == 2 and Client.calls[-1]["title"] == "2 paper picks (not proven)"
    assert asyncio.run(alerts.notify(alerts.value_parlay([s("A"), s("B")]), now=1004)) is True
    assert send([s("A"), s("B"), s("C")], 1005) == 0        # the parlay save kept the pick history
    assert alerts.picks_message([s("D", "BET")]) == {"title": "New pick", "message": "- D win (D): 31¢ now, pay 32¢ or less"}
    assert "[proven]" in alerts.picks_message([s("D", "BET"), s("E")])["message"]
