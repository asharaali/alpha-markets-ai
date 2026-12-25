"""Scores and calibration must never use a forecast made after kickoff (found 2026-12-24)."""
import time

import pytest

from app.research import evidence
from app.tracking import store


@pytest.fixture
def leaked(monkeypatch):
    """One contract forecast twice: 30% an hour before kickoff, 99% two hours into the game."""
    store.init()
    kickoff = time.time() - 10 * 3600
    base = {"season": 2026, "week": 1, "game_id": "2026_01_LEAK_TEST", "kickoff": kickoff,
            "strategy": "leaktest", "market_type": "moneyline", "ticker": "KXLEAK-1",
            "selection": "Leak ML", "market_prob": 0.35, "cost": 0.36}
    for at, prob in ((kickoff - 3600, 0.30), (kickoff + 7200, 0.99)):
        monkeypatch.setattr(store.time, "time", lambda at=at: at)
        assert store.record_predictions([{**base, "model_prob": prob, "fair_prob": prob}]) == 1
    monkeypatch.undo()
    with store.transaction() as conn:
        conn.execute("UPDATE predictions SET status='settled', outcome=1 WHERE strategy='leaktest'")
    yield
    with store.transaction() as conn:
        conn.execute("DELETE FROM predictions WHERE strategy='leaktest'")


def _mine(rows):
    return [r for r in rows if r["strategy"] == "leaktest"]


def test_every_scoring_reader_drops_in_game_forecasts(leaked):
    for rows in (store.latest_settled_forecasts(), store.iter_settled_predictions("leaktest"),
                 store.settled_predictions(strategy="leaktest")):
        assert [r["fair_prob"] for r in _mine(rows)] == [0.30]
    assert store.settled_raw_counts()["leaktest"] == 1


def test_evidence_grades_the_pregame_forecast(leaked):
    fams = evidence.group_settled(force=True)
    assert [r["fair_prob"] for r in fams[("leaktest", "moneyline", "yes")]] == [0.30]
