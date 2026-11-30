"""X-context push: the routine POSTs per-game X research; the server validates and stores it.

Review focus: a machine write route reachable without a session. It must refuse everything
that is not exactly the configured bearer, write nothing on any refusal, and store only the
whitelisted fields of a well-formed push.
"""
import copy
import json
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from app import auth
from app.config import settings
from app.main import app
from app.research import x_context_store as xs

TOKEN = "x" * 40
PATH = "/api/research/x-context"
NOW = time.time()
AS_OF = NOW - 60.0
GID = "2026_12_KC_DAL"

PAYLOAD = {
    "schema": 1,
    "as_of": AS_OF,
    "games": [{
        "game_id": GID,
        "as_of": AS_OF,
        "summary": "Chiefs starting QB ruled out; beat reporters confirm backup will start.",
        "posts": [{"url": "https://x.com/i/status/123",
                   "posted_at": "2026-11-27T18:01:00+00:00"}],
        "features": {
            "injuries": [{"player": "Patrick Mahomes", "team": "KC", "status": "out",
                          "position": "QB", "starter": True}],
            "lineup": [{"player": "Backup QB", "team": "KC", "status": "starting",
                        "position": "QB"}],
            "line_move_chatter": {"direction": "toward_opponent", "score": 0.4,
                                  "note": "sharp lean off KC"},
            "sentiment": {"direction": "bearish_kc", "score": -0.6},
            "hard_news": True,
            "hard_news_text": "Chiefs starting QB ruled out.",
        },
    }],
}


def _payload(**game_overrides):
    p = copy.deepcopy(PAYLOAD)
    p["games"][0].update(game_overrides)
    return p


@pytest.fixture
def db(monkeypatch, tmp_path):
    path = tmp_path / "xctx.db"
    monkeypatch.setattr(settings, "DB_PATH", str(path))
    return path


@pytest.fixture
def token(monkeypatch):
    monkeypatch.setenv("X_CONTEXT_TOKEN", TOKEN)


def _post(body, tok=TOKEN, client=None, raw=None):
    headers = {"Authorization": f"Bearer {tok}"} if tok is not None else {}
    headers["Content-Type"] = "application/json"
    data = raw if raw is not None else json.dumps(body)
    return (client or TestClient(app)).post(PATH, content=data, headers=headers)


def _history_count(path, game_id=GID):
    if not path.exists():
        return 0
    with sqlite3.connect(str(path)) as conn:
        try:
            return conn.execute("SELECT COUNT(*) FROM x_context_history WHERE game_id = ?",
                                (game_id,)).fetchone()[0]
        except sqlite3.OperationalError:   # table never created: nothing written
            return 0


# ------------------------------------------------------------------------- auth

def test_post_does_not_exist_without_a_real_token(monkeypatch, db):
    monkeypatch.delenv("X_CONTEXT_TOKEN", raising=False)
    r = _post(PAYLOAD)
    assert r.status_code == 404
    assert r.json() == {"error": "not_found", "message": "Not found."}
    monkeypatch.setenv("X_CONTEXT_TOKEN", "short")
    assert _post(PAYLOAD, tok="short").status_code == 404
    assert _history_count(db) == 0


def test_post_refuses_missing_and_wrong_bearer(token, db):
    for tok in (None, "y" * 40):
        r = _post(PAYLOAD, tok=tok)
        assert r.status_code == 401
        assert r.json() == {"error": "unauthorized", "message": "Bad x-context token."}
    headers = {"Authorization": TOKEN, "Content-Type": "application/json"}
    assert TestClient(app).post(PATH, content=json.dumps(PAYLOAD),
                                headers=headers).status_code == 401
    assert _history_count(db) == 0


def test_post_refuses_a_session_cookie_instead_of_the_token(token, monkeypatch):
    # The session lookup needs the app's users table, so DB_PATH stays as-is here; instead
    # prove the store is never reached.
    calls = []
    monkeypatch.setattr(xs, "save", lambda *a, **k: calls.append(a))
    name = f"xpush{int(time.time() * 1000) % 10**9}"
    auth.create_user(name, "terminal-password")
    try:
        c = TestClient(app)
        assert c.post("/api/login", json={"username": name,
                                          "password": "terminal-password"}).status_code == 200
        assert _post(PAYLOAD, tok=None, client=c).status_code == 401
        assert calls == []
    finally:
        auth.disable_user(name)


def test_push_route_is_hidden_from_the_schema():
    assert PATH not in app.openapi().get("paths", {})


# ------------------------------------------------------------------- storage

def test_valid_push_is_stored_as_latest_and_history(token, db):
    r = _post(PAYLOAD)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["stored"] is True and body["games"] == 1
    assert isinstance(body["received_at"], float)

    row = xs.latest(GID)
    assert row["as_of"] == AS_OF and row["stale"] is False and row["status"] == "LIVE"
    assert row["summary"].startswith("Chiefs starting QB ruled out")
    assert row["posts"] == [{"url": "https://x.com/i/status/123",
                             "posted_at": "2026-11-27T18:01:00+00:00"}]
    f = row["features"]
    assert f["injuries"] == [{"player": "Patrick Mahomes", "team": "KC", "status": "out",
                              "position": "QB", "starter": True}]
    assert f["lineup"][0]["status"] == "starting"
    assert f["line_move_chatter"] == {"direction": "toward_opponent", "score": 0.4,
                                      "note": "sharp lean off KC"}
    assert f["sentiment"] == {"direction": "bearish_kc", "score": -0.6}
    assert f["hard_news"] is True and f["hard_news_text"] == "Chiefs starting QB ruled out."
    assert _history_count(db) == 1


def test_second_push_updates_latest_and_appends_history(token, db):
    assert _post(PAYLOAD).status_code == 200
    second = _payload(as_of=AS_OF + 30, summary="QB now questionable, not out.")
    second["games"][0]["features"]["injuries"][0]["status"] = "Questionable"   # normalised
    assert _post(second).status_code == 200

    row = xs.latest(GID)
    assert row["as_of"] == AS_OF + 30
    assert row["summary"] == "QB now questionable, not out."
    assert row["features"]["injuries"][0]["status"] == "questionable"
    assert _history_count(db) == 2
    hist = xs.history(GID)
    assert [h["as_of"] for h in hist] == [AS_OF + 30, AS_OF]


def test_out_of_order_push_keeps_newer_latest_but_records_history(token, db):
    assert _post(_payload(as_of=AS_OF)).status_code == 200
    assert _post(_payload(as_of=AS_OF - 600, summary="older")).status_code == 200
    assert xs.latest(GID)["as_of"] == AS_OF
    assert _history_count(db) == 2


def test_staleness_follows_as_of_with_45_minute_window(db):
    xs.save(xs.validate(PAYLOAD, now=NOW), now=NOW)
    assert xs.STALE_AFTER_S == 45 * 60
    fresh = xs.latest(GID, now=AS_OF + 1)
    assert fresh["stale"] is False and xs.status_for(fresh, AS_OF + 1) == "LIVE"
    edge = xs.latest(GID, now=AS_OF + 45 * 60)
    assert edge["stale"] is False
    old = xs.latest(GID, now=AS_OF + 45 * 60 + 1)
    assert old["stale"] is True and xs.status_for(old, AS_OF + 45 * 60 + 1) == "STALE"
    # received_at is later than as_of, but as_of drives staleness.
    assert old["received_at"] == NOW


def test_latest_by_game_ids(db):
    p = copy.deepcopy(PAYLOAD)
    other = copy.deepcopy(p["games"][0])
    other["game_id"] = "2026_12_BUF_NYJ"
    other["features"] = {}
    p["games"].append(other)
    xs.save(xs.validate(p, now=NOW), now=NOW)
    got = xs.latest_by_game_ids([GID, "2026_12_BUF_NYJ", "missing"], now=NOW)
    assert set(got) == {GID, "2026_12_BUF_NYJ"}
    assert got["2026_12_BUF_NYJ"]["features"] == {
        "injuries": [], "lineup": [], "line_move_chatter": None, "sentiment": None,
        "hard_news": False, "hard_news_text": ""}
    assert xs.latest("missing") is None
    assert xs.latest_by_game_ids([]) == {}


def test_game_as_of_falls_back_to_payload_as_of(db):
    p = copy.deepcopy(PAYLOAD)
    del p["games"][0]["as_of"]
    assert xs.validate(p, now=NOW)["games"][0]["as_of"] == AS_OF
    del p["as_of"]
    with pytest.raises(xs.InvalidXContext):
        xs.validate(p, now=NOW)


def test_history_is_capped_per_game(db, monkeypatch):
    monkeypatch.setattr(xs, "HISTORY_KEEP_PER_GAME", 3)
    for k in range(5):
        xs.save(xs.validate(_payload(as_of=AS_OF + k), now=NOW), now=NOW)
    assert [h["as_of"] for h in xs.history(GID)] == [AS_OF + 4, AS_OF + 3, AS_OF + 2]


def test_unknown_keys_are_not_persisted(token, db):
    p = copy.deepcopy(PAYLOAD)
    p["account_id"] = "acct-123"
    g = p["games"][0]
    g["account_id"] = "acct-123"
    g["posts"][0]["account_id"] = "acct-123"
    g["posts"][0]["url"] = "https://twitter.com/SomeReporter/status/987?s=20&t=track#frag"
    g["features"]["account_id"] = "acct-123"
    g["features"]["injuries"][0]["account_id"] = "acct-123"
    g["features"]["sentiment"]["account_id"] = "acct-123"
    assert _post(p).status_code == 200

    with sqlite3.connect(str(db)) as conn:
        dump = json.dumps([list(r) for t in ("x_context_latest", "x_context_history")
                           for r in conn.execute(f"SELECT * FROM {t}").fetchall()])
    assert "account_id" not in dump and "acct-123" not in dump
    assert "track" not in dump   # query string stripped from the post URL
    assert xs.latest(GID)["posts"][0]["url"] == "https://twitter.com/SomeReporter/status/987"


# ---------------------------------------------------------------- bad bodies

def _hard_news_empty():
    p = copy.deepcopy(PAYLOAD)
    p["games"][0]["features"]["hard_news_text"] = "   "
    return p


def _score(value, where="sentiment"):
    p = copy.deepcopy(PAYLOAD)
    p["games"][0]["features"][where]["score"] = value
    return p


def _url(u):
    return _payload(posts=[{"url": u}])


def _status(s):
    p = copy.deepcopy(PAYLOAD)
    p["games"][0]["features"]["injuries"][0]["status"] = s
    return p


BAD = {
    "schema 2": {**PAYLOAD, "schema": 2},
    "schema true": {**PAYLOAD, "schema": True},
    "no schema": {k: v for k, v in PAYLOAD.items() if k != "schema"},
    "not an object": [PAYLOAD],
    "empty games": {**PAYLOAD, "games": []},
    "games not a list": {**PAYLOAD, "games": {"game_id": GID}},
    "too many games": {**PAYLOAD, "games": [
        {**PAYLOAD["games"][0], "game_id": f"g{i}"} for i in range(xs.MAX_GAMES + 1)]},
    "missing game_id": {**PAYLOAD, "games": [
        {k: v for k, v in PAYLOAD["games"][0].items() if k != "game_id"}]},
    "blank game_id": _payload(game_id="  "),
    "long game_id": _payload(game_id="g" * (xs.MAX_GAME_ID + 1)),
    "duplicate game_id": {**PAYLOAD, "games": [PAYLOAD["games"][0], PAYLOAD["games"][0]]},
    "hard_news empty text": _hard_news_empty(),
    "hard_news not bool": {**PAYLOAD, "games": [{**PAYLOAD["games"][0], "features": {
        **PAYLOAD["games"][0]["features"], "hard_news": "yes"}}]},
    "sentiment score 2.0": _score(2.0),
    "chatter score -1.5": _score(-1.5, "line_move_chatter"),
    "score bool": _score(True),
    "score string": _score("0.5"),
    "javascript url": _url("javascript:alert(1)"),
    "http url": _url("http://x.com/i/status/123"),
    "other host": _url("https://evil.com/i/status/123"),
    "lookalike host": _url("https://x.com.evil.com/i/status/123"),
    "userinfo url": _url("https://user@x.com/i/status/123"),
    "port url": _url("https://x.com:8443/i/status/123"),
    "not a status url": _url("https://x.com/home"),
    "long url": _url("https://x.com/i/status/" + "1" * xs.MAX_URL),
    "post without url": _payload(posts=[{"posted_at": "2026-11-27T18:01:00+00:00"}]),
    "too many posts": _payload(posts=[{"url": "https://x.com/i/status/1"}] * (xs.MAX_POSTS + 1)),
    "as_of bool": _payload(as_of=True),
    "as_of string": _payload(as_of="1733000000"),
    "as_of far future": _payload(as_of=NOW + 86400),
    "long summary": _payload(summary="s" * (xs.MAX_SUMMARY + 1)),
    "summary not string": _payload(summary=["a"]),
    "player missing": _payload(features={"injuries": [{"status": "out"}]}),
    "starter not bool": _payload(features={"lineup": [{"player": "A", "starter": "yes"}]}),
    "status not a token": _status("out; DROP TABLE"),
    "too many injuries": _payload(features={"injuries": [{"player": "A"}] * (xs.MAX_PLAYERS + 1)}),
    "features not object": _payload(features=["injuries"]),
}


@pytest.mark.parametrize("name", sorted(BAD))
def test_bad_bodies_are_422_and_write_nothing(token, db, name):
    r = _post(BAD[name])
    assert r.status_code == 422, (name, r.text)
    body = r.json()
    assert body["error"] == "invalid" and body["message"]
    assert _history_count(db) == 0 and xs.latest(GID) is None


@pytest.mark.parametrize("raw", [
    "not json",
    '{"schema": 1, "as_of": NaN, "games": []}',
    '{"schema": 1, "games": [{"game_id": "g", "as_of": NaN}]}',
    '{"schema": 1, "games": [{"game_id": "g", "as_of": Infinity}]}',
    '{"schema": 1, "games": [{"game_id": "g", "as_of": 1.0, "features": '
    '{"sentiment": {"score": -Infinity}}}]}',
])
def test_non_json_and_non_finite_numbers_are_422(token, db, raw):
    r = _post(None, raw=raw)
    assert r.status_code == 422, r.text
    assert r.json()["error"] == "invalid"
    assert _history_count(db, "g") == 0


def test_body_over_the_cap_is_413_and_writes_nothing(token, db):
    p = _payload(summary="s" * (xs.MAX_BODY_BYTES + 10))
    r = _post(p)
    assert r.status_code == 413
    assert r.json() == {"error": "too_large", "message": "Payload too large."}
    assert _history_count(db) == 0
