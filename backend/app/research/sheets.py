"""Game sheets: one page per game that ends in BET or PASS and a max price.

The rule, fixed 2026-12-24 before any pick was graded:
  * A side needs TWO opinions: ours (NFL model / Elo) and the sportsbooks' no-vig price.
    The LOWER of the two is the fair chance, so both have to beat Kalshi, not just one.
  * max price = the highest whole cent that still leaves MIN_EDGE after Kalshi's fee.
  * A price at or under the max makes the side a pick. It is a paper pick (tracked, no money)
    until that sport's paper record is PROVEN (app.research.paper); only then does it say BET.
  * Before the game only, real two-sided markets only, at most one pick per game.
"""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.risk import fees

MIN_EDGE = 0.02
MAX_SPREAD = 0.05
MIN_LEAD_S = 300            # no picks in the last 5 minutes before the start
MATCH_WINDOW_S = 3 * 3600
# 4,585 settled Kalshi singles matches, price one hour before the start, after fees: under 10c
# returned -34%, 10-25c -19%, 75-98c about 0%.
TENNIS_LONGSHOT = 0.25


def max_price(fair: Optional[float]) -> Optional[float]:
    if fair is None:
        return None
    for cents in range(99, 0, -1):
        p = cents / 100
        if fair - p - fees.fee_per_contract(p) >= MIN_EDGE - 1e-9:
            return p
    return None


def row(*, selection: str, ticker: str, side: str, market: str, bid: Optional[float], ask: Optional[float],
        model: Optional[float], book: Optional[float]) -> Dict[str, Any]:
    """One buyable side. bid/ask are for THIS side (a NO is 1 - the YES quote)."""
    fair = min(model, book) if model is not None and book is not None else None
    cap = max_price(fair)
    edge = None if fair is None or ask is None else fair - ask - fees.fee_per_contract(ask)
    real = bid is not None and ask is not None and ask - bid <= MAX_SPREAD + 1e-9
    if ask is None:
        why = "No price on Kalshi."
    elif model is None and book is None:
        why = "Nothing to compare the price with."
    elif book is None:
        why = "No sportsbook price to check it against."
    elif model is None:
        why = "No rating for this matchup."
    elif not real:
        why = "Market too thin: the buy and sell prices are far apart."
    elif cap is None or ask > cap + 1e-9:
        lower = "sportsbooks say" if book <= model else "our model says"
        why = (f"Too expensive: {lower} {fair:.0%}, "
               + (f"worth {cap * 100:.0f}¢ at most." if cap else "not worth buying at any price."))
    else:
        why = f"Our model {model:.0%} and the sportsbooks {book:.0%} both beat {ask * 100:.0f}¢ after fees."
    ok = bool(real and cap is not None and ask is not None and ask <= cap + 1e-9)
    r4 = lambda v: None if v is None else round(v, 4)  # noqa: E731
    return {"selection": selection, "ticker": ticker, "side": side, "market": market, "bid": r4(bid), "price": r4(ask),
            "model": r4(model), "book": r4(book), "fair": r4(fair), "max_price": cap,
            "edge_cents": None if edge is None else round(edge * 100, 1), "clears": ok, "why": why}


def finish(sheet: Dict[str, Any], *, state: str, now: float) -> Dict[str, Any]:
    """Add the verdict. `state` is the sport's paper record: PROVEN / WATCHING / FAILING."""
    rows = sheet["rows"]
    pregame = sheet.get("start") is not None and sheet["start"] - now >= MIN_LEAD_S and not sheet.get("started")
    good = sorted((r for r in rows if r["clears"]), key=lambda r: -r["edge_cents"]) if pregame else []
    pick = good[0] if good else None
    bet = pick is not None and state == "PROVEN"
    if not pregame:
        begun = sheet.get("started") or (sheet.get("start") is not None and sheet["start"] <= now)
        reason = ("Game started: no picks after the start." if begun else
                  "Start time unknown: no pick." if sheet.get("start") is None else
                  "About to start: too late for a pick.")
    elif pick:
        reason = pick["why"] if bet else f"{pick['why']} Paper pick only: this sport's record isn't proven yet."
    else:
        priced = [r for r in rows if r["edge_cents"] is not None]
        best = max(priced, key=lambda r: r["edge_cents"]) if priced else None
        reason = (f"Closest: {best['selection']}. {best['why']}" if best else
                  rows[0]["why"] if rows else "No Kalshi market for this game.")
    return {**sheet, "verdict": "BET" if bet else "PASS", "paper": bool(pick and not bet),
            "pick": pick, "reason": reason}


# ---------------------------------------------------------------- matching Kalshi to ESPN

_DROP = re.compile(r"\b(fc|cf|afc|ac|as|sc|ssc|rc|rcd|ud|cd|sv|vfl|vfb|tsg|fsv|1|club|calcio|al)\b")


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return " ".join(_DROP.sub(" ", re.sub(r"[^a-z0-9 ]", " ", s)).split())


def similarity(kalshi: str, team: Dict[str, Any]) -> float:
    k, best = _norm(kalshi), 0.0
    if not k:
        return 0.0
    for name in (team.get("name"), team.get("short")):
        n = _norm(name or "")
        if not n:
            continue
        if n == k:
            return 1.0
        if set(k.split()) <= set(n.split()) or set(n.split()) <= set(k.split()):
            best = max(best, 0.9)
        # Compare only the words that differ: "Manchester United" and "Manchester City" look alike
        # as strings, and the shared city says nothing about which club it is.
        ks, ns = k.split(), n.split()
        a, b = " ".join(w for w in ks if w not in ns), " ".join(w for w in ns if w not in ks)
        best = max(best, SequenceMatcher(None, a, b).ratio())
    return best


def match_event(event: Dict[str, Any], games: Iterable[Dict[str, Any]]) -> Optional[Tuple[Dict[str, Any], Dict[str, str]]]:
    """(ESPN game, {ticker: 'home'|'away'|'draw'}) or None. A doubtful match is no match: a
    wrong one would put another game's odds beside this price."""
    teams = [s for s in event["sides"] if s["name"].lower() not in ("tie", "draw")]
    if len(teams) != 2:
        return None
    scored = []
    for g in games:
        if abs(g["start"] - event["start"]) > MATCH_WINDOW_S:
            continue
        for h, a in (teams, teams[::-1]):
            scored.append((min(similarity(h["name"], g["home"]), similarity(a["name"], g["away"])), h, a, g))
    scored.sort(key=lambda x: -x[0])
    if not scored or scored[0][0] < 0.72 or (len(scored) > 1 and scored[1][0] > scored[0][0] - 0.05):
        return None
    _, h, a, g = scored[0]
    roles = {s["ticker"]: "draw" for s in event["sides"]}
    roles[h["ticker"]], roles[a["ticker"]] = "home", "away"
    return g, roles


def soccer_sheet(event: Dict[str, Any], games: List[Dict[str, Any]], label: str, *,
                 rated: bool = True) -> Dict[str, Any]:
    """`rated` is False until the league's history has loaded: every team starts at 1500, and a
    rating nobody has earned yet is not an opinion."""
    found = match_event(event, games)
    g, roles = found if found else (None, {})
    book, elo = (g or {}).get("book") or {}, ((g or {}).get("elo") or {}) if rated else {}
    rows = []
    for s in event["sides"]:
        role = roles.get(s["ticker"])
        tie = s["name"].lower() in ("tie", "draw")
        # Without a three-way book price, home/away are not comparable with a 90-minute market.
        b = book.get(role) if role and book.get("draw") is not None else None
        rows.append(row(selection="Draw" if tie else f"{s['name']} to win", ticker=s["ticker"], side="yes",
                        market="winner", bid=s["bid"], ask=s["ask"], model=elo.get(role) if role else None, book=b))
    names = [s["name"] for s in event["sides"] if s["name"].lower() not in ("tie", "draw")]
    return {"id": event["event"], "sport": "soccer", "league": label,
            "matchup": f"{g['home']['short']} vs {g['away']['short']}" if g else " vs ".join(names),
            "start": g["start"] if g else event["start"], "started": bool(g and g["state"] != "pre"),
            "projected": None, "rows": rows, "injuries": None, "live": None,
            "notes": [] if g else ["Not matched to a fixture, so there is no sportsbook price to compare."]}


def tennis_sheet(event: Dict[str, Any], tour: str) -> Dict[str, Any]:
    rows = [row(selection=f"{s['name']} to win", ticker=s["ticker"], side="yes", market="winner",
                bid=s["bid"], ask=s["ask"], model=None, book=None) for s in event["sides"]]
    for r in rows:
        if r["price"] is not None and r["price"] < TENNIS_LONGSHOT:
            r["why"] = "Longshot trap: tennis players under 25¢ lost buyers 19-34% on Kalshi (about 2,000 bets, Oct-Dec 2026)."
    where = re.search(r"tennis match in the (.+?)(?: after a ball has been played)?,? then", event.get("rules") or "")
    return {"id": event["event"], "sport": "tennis", "league": tour,
            "matchup": " vs ".join(s["name"] for s in event["sides"]), "start": event["start"], "started": False,
            "projected": None, "rows": rows, "injuries": None, "live": None,
            "notes": [where.group(1)] if where else []}


# ---------------------------------------------------------------- NFL

def _binary(quote, name_yes: str, name_no: str, market: str, model: Optional[float],
            book: Optional[float]) -> List[Dict[str, Any]]:
    flip = lambda p: None if p is None else 1.0 - p  # noqa: E731
    return [row(selection=name_yes, ticker=quote.ticker, side="yes", market=market, bid=quote.yes_bid,
                ask=quote.yes_ask, model=model, book=book),
            row(selection=name_no, ticker=quote.ticker, side="no", market=market, bid=flip(quote.yes_ask),
                ask=flip(quote.yes_bid), model=flip(model), book=flip(book))]


def _with(cons, **kw):
    from dataclasses import replace
    return replace(cons, **kw)


def _center(dist_at, line: float, prob: float) -> float:
    """The expected margin (or total) at which `line` wins with chance `prob`, pushes set aside.
    A line of -3 at -118 is worth more than a line of -3 at -101; this keeps that difference."""
    lo, hi = line - 7.0, line + 7.0
    for _ in range(20):
        mid = (lo + hi) / 2
        d = dist_at(mid)
        over, under = d.prob_over(line), d.prob_under(line)
        lo, hi = (mid, hi) if over / (over + under) < prob else (lo, mid)
    return (lo + hi) / 2


def nfl_sheet(ctx, consensus: Optional[Dict[str, Any]], margin_profile, total_profile,
              espn: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """`espn`: the one sportsbook's prices ESPN shows (see espn.book_probs), used only when the
    multi-book consensus is unavailable."""
    from app.core.types import MarketType
    from app.data import teams
    from app.data.odds_api import GameConsensus
    from app.strategies import book_consensus as bc

    game, proj = ctx.game, ctx.projection
    cons = None
    if consensus:
        keep = ("home", "away", "book_count", "margin", "total", "home_win_prob")
        cons = GameConsensus(game_id=game.game_id, commence="", **{k: consensus.get(k) for k in keep})
        cons.margin_spread_across_books = consensus.get("book_disagreement")
        cons = cons if bc.usable(cons) else None
    if cons is None and espn:
        spread, total = espn.get("spread"), espn.get("total")
        cons = GameConsensus(game_id=game.game_id, commence="", home=game.home, away=game.away, book_count=1,
                             home_win_prob=espn.get("home"))
        cons.margin = spread and _center(lambda m: _with(cons, margin=m).margin_distribution(margin_profile),
                                         -spread["line"], spread["prob"])
        cons.total = total and _center(lambda t: _with(cons, total=t).total_distribution(total_profile),
                                       total["line"], total["prob"])

    def book(q):
        return bc.consensus_probability(q, cons, margin_profile, game.home, total_profile=total_profile) if cons else None

    rows: List[Dict[str, Any]] = []
    for q in ctx.quotes_of(MarketType.MONEYLINE):
        if q.team in (game.home, game.away):
            rows.append(row(selection=f"{teams.display(q.team)} to win", ticker=q.ticker, side="yes", market="winner",
                            bid=q.yes_bid, ask=q.yes_ask,
                            model=proj.home_win if q.team == game.home else proj.away_win, book=book(q)))

    def main(kind):         # the rung nearest a coin flip is the line everyone quotes
        qs = [q for q in ctx.quotes_of(kind) if q.mid is not None and q.line is not None]
        return min(qs, key=lambda q: abs(q.mid - 0.5)) if qs else None

    q = main(MarketType.SPREAD)
    if q is not None and q.team in (game.home, game.away):
        other = game.away if q.team == game.home else game.home
        rows += _binary(q, f"{teams.display(q.team)} -{q.line:g}", f"{teams.display(other)} +{q.line:g}", "spread",
                        proj.margin_over(q.line, q.team), book(q))
    q = main(MarketType.TOTAL)
    if q is not None:
        rows += _binary(q, f"Over {q.line:g}", f"Under {q.line:g}", "total", proj.total_over(q.line), book(q))

    from app.tracking.store import _kickoff_ts
    return {"id": game.game_id, "sport": "nfl", "league": "NFL",
            "matchup": f"{teams.display(game.away)} at {teams.display(game.home)}",
            "start": _kickoff_ts(game.kickoff), "started": bool(game.completed),
            "projected": {"away": teams.display(game.away), "home": teams.display(game.home),
                          "away_score": round(proj.away_score, 1), "home_score": round(proj.home_score, 1)},
            "rows": rows, "injuries": None, "live": None, "notes": [], "kickoff": game.kickoff}
