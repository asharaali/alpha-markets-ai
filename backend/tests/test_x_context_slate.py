"""X-context slate: a scheduled routine reads which Board games to research on X.

Review focus: a machine route reachable without a session, so it must refuse everything
that is not exactly the configured bearer, and must not exist until a real token is set.
"""
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import auth, engine
from app.api import routes_trading
from app.api.privacy import MACHINE_API_PATHS, PUBLIC_API_PATHS
from app.core.types import Game
from app.main import app

TOKEN = "x" * 40
PATH = "/api/research/x-context/slate"
BUILT_AT = 1_733_000_000.0


def _game(gid, home, away, kickoff, completed=False):
    return Game(game_id=gid, season=2026, week=13, game_type="REG", kickoff=kickoff,
                home=home, away=away, completed=completed)


@pytest.fixture
def stub_board(monkeypatch):
    games = [
        _game("2026_13_KC_DAL", "DAL", "KC", "2026-11-28T01:15:00+00:00"),
        _game("2026_13_BUF_NYJ", "NYJ", "BUF", "2026-11-29T18:00:00+00:00"),
        _game("2026_13_GB_DET", "DET", "GB", "2026-11-27T17:30:00+00:00", completed=True),
    ]
    analysis = SimpleNamespace(games=games, built_at=BUILT_AT, warnings=[])

    async def fake_cached_analysis(**_):
        return analysis

    async def fake_board_payload(user):
        assert user is None
        return {"cards": [{"game_id": "2026_13_KC_DAL", "ticker": "KXNFLGAME-26NOV27KCDAL-KC",
                           "selection": "Chiefs", "side": "yes", "market_type": "moneyline",
                           "price": 0.55, "edge_cents": 3.1}]}

    monkeypatch.setattr(engine, "cached_analysis", fake_cached_analysis)
    monkeypatch.setattr(routes_trading, "board_payload", fake_board_payload)


@pytest.fixture
def token(monkeypatch):
    monkeypatch.setenv("X_CONTEXT_TOKEN", TOKEN)


def _get(tok=TOKEN, client=None):
    headers = {"Authorization": f"Bearer {tok}"} if tok is not None else {}
    return (client or TestClient(app)).get(PATH, headers=headers)


def test_paths_are_machine_not_public():
    for p in (PATH, "/api/research/x-context"):
        assert p in MACHINE_API_PATHS
        assert p not in PUBLIC_API_PATHS
    assert PUBLIC_API_PATHS == {"/api/health", "/api/login", "/api/logout", "/api/me"}


def test_slate_does_not_exist_without_a_token(monkeypatch, stub_board):
    monkeypatch.delenv("X_CONTEXT_TOKEN", raising=False)
    r = _get()
    assert r.status_code == 404
    assert r.json() == {"error": "not_found", "message": "Not found."}


def test_short_token_counts_as_unset(monkeypatch, stub_board):
    monkeypatch.setenv("X_CONTEXT_TOKEN", "short")
    assert _get(tok="short").status_code == 404


def test_slate_refuses_missing_and_wrong_bearer(token, stub_board):
    for tok in (None, "y" * 40):
        r = _get(tok=tok)
        assert r.status_code == 401
        assert r.json() == {"error": "unauthorized", "message": "Bad x-context token."}
    # The raw token without the "Bearer " prefix is not the header value either.
    r = TestClient(app).get(PATH, headers={"Authorization": TOKEN})
    assert r.status_code == 401


def test_slate_refuses_a_session_cookie_instead_of_the_token(token, stub_board):
    name = f"xctx{int(time.time() * 1000) % 10**9}"
    auth.create_user(name, "terminal-password")
    try:
        c = TestClient(app)
        assert c.post("/api/login", json={"username": name, "password": "terminal-password"}).status_code == 200
        assert _get(tok=None, client=c).status_code == 401
    finally:
        auth.disable_user(name)


def test_slate_with_the_right_bearer(token, stub_board):
    r = _get()
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"as_of", "games"}
    assert body["as_of"] == BUILT_AT
    ids = [g["game_id"] for g in body["games"]]
    assert ids == ["2026_13_KC_DAL", "2026_13_BUF_NYJ"]   # completed game dropped, soonest first

    kc = body["games"][0]
    assert kc == {
        "game_id": "2026_13_KC_DAL", "league": "nfl", "kickoff": "2026-11-28T01:15:00+00:00",
        "home_team": "DAL", "away_team": "KC", "matchup": "Chiefs at Cowboys",
        "cards": [{"ticker": "KXNFLGAME-26NOV27KCDAL-KC", "selection": "Chiefs",
                   "side": "yes", "market_type": "moneyline"}],
    }
    buf = body["games"][1]
    assert buf["cards"] == [] and buf["home_team"] == "NYJ" and buf["away_team"] == "BUF"


def test_slate_unavailable_is_structured_json(token, monkeypatch):
    async def boom(**_):
        raise RuntimeError("venue down")

    monkeypatch.setattr(engine, "cached_analysis", boom)
    r = _get()
    assert r.status_code == 503
    assert r.json()["error"] == "analysis_unavailable"
