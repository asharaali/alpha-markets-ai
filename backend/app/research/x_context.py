"""X (Twitter) context: which Board games a scheduled routine should research on X.

Pure assembly over what the Trade Board already computed — the cached slate analysis and
the assembled Board cards — so the routine sees exactly the games and contracts the Board
does, with no separate data path.

A game is listed when it is on the current slate and not completed, or when it currently
has Board cards. Games with no positive-edge cards still appear (`cards: []`): the routine
needs to search before the board fills.

`as_of` is the analysis build time (`analysis.built_at`, UNIX seconds), the same as-of the
Board shows, so a stale cached analysis reads as stale here too.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping

from app.data import teams

CARD_FIELDS = ("ticker", "selection", "side", "market_type")


def _league(game: Any) -> str:
    return str(getattr(game, "league", None) or "nfl").lower()


def _game_row(game: Any) -> Dict[str, Any]:
    return {
        "game_id": game.game_id,
        "league": _league(game),
        "kickoff": game.kickoff,
        "home_team": game.home,
        "away_team": game.away,
        "matchup": f"{teams.display(game.away)} at {teams.display(game.home)}",
        "cards": [],
    }


def build_slate(analysis: Any, board_cards: Iterable[Mapping[str, Any]]) -> Dict[str, Any]:
    """The x-context slate payload: {"as_of": float, "games": [...]}, soonest kickoff first."""
    by_id = {g.game_id: g for g in (analysis.games or [])}
    rows: Dict[str, Dict[str, Any]] = {
        g.game_id: _game_row(g) for g in by_id.values() if not g.completed}

    for card in board_cards:
        gid = card.get("game_id")
        if not gid:
            continue
        row = rows.get(gid)
        if row is None:
            game = by_id.get(gid)
            if game is not None:
                row = _game_row(game)
            else:   # a card for a game outside the slate: keep what the card itself knows
                row = {"game_id": gid, "league": "nfl", "kickoff": card.get("kickoff"),
                       "home_team": None, "away_team": None,
                       "matchup": card.get("matchup") or gid, "cards": []}
            rows[gid] = row
        row["cards"].append({k: card.get(k) for k in CARD_FIELDS})

    games: List[Dict[str, Any]] = sorted(
        rows.values(), key=lambda r: (r["kickoff"] or "", r["game_id"]))
    return {"as_of": float(analysis.built_at), "games": games}
