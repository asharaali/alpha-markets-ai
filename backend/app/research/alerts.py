"""Phone alert when real picks line up into a parlay. Off unless NTFY_TOPIC is set.

We cannot see Kalshi's combo quote (it is given on request), so the alert says the most to pay
and the reader compares it with the quote. Legs are existing picks from different games only.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from app.config import settings
from app.core.logging import get_logger
from app.risk import fees

log = get_logger(__name__)
PATH = Path(settings.CACHE_DIR) / "alerts.json"
MAX_LEGS = 3                # chance errors multiply, so stay short
MIN_RETURN = 0.10
MIN_GAP_S = 3600


def max_quote(fair: float) -> Optional[float]:
    """Highest price, to a tenth of a cent, that still returns MIN_RETURN after the fee."""
    for tenths in range(int(fair * 1000), 0, -1):
        p = tenths / 1000
        if fair / (p + fees.fee_per_contract(p)) - 1 >= MIN_RETURN - 1e-9:
            return p
    return None


def value_parlay(sheets: Iterable[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    picks = sorted((s for s in sheets if s.get("pick")), key=lambda s: -s["pick"]["edge_cents"])[:MAX_LEGS]
    if len(picks) < 2:
        return None
    fair = 1.0
    for s in picks:
        fair *= s["pick"]["fair"]
    cap = max_quote(fair)
    if cap is None:
        return None
    return {"legs": [{"matchup": s["matchup"], "selection": s["pick"]["selection"], "ticker": s["pick"]["ticker"],
                      "side": s["pick"]["side"], "fair": s["pick"]["fair"]} for s in picks],
            "fair": round(fair, 4), "max_quote": cap, "start": min(s["start"] for s in picks),
            "proven": all(s["verdict"] == "BET" for s in picks)}


def message(p: Dict[str, Any]) -> Dict[str, str]:
    legs = "\n".join(f"- {x['selection']} ({x['matchup']})" for x in p["legs"])
    tail = "" if p["proven"] else "\nPaper only: these picks aren't proven yet."
    return {"title": "Value parlay" if p["proven"] else "Paper parlay (not proven)",
            "message": f"{legs}\nHits about {p['fair']:.0%}. Pay {p['max_quote'] * 100:.1f}¢ or less.{tail}"}


def _state() -> Dict[str, Any]:
    try:
        return json.loads(PATH.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {"sent": {}}


async def notify(parlay: Optional[Dict[str, Any]], *, now: Optional[float] = None) -> bool:
    """Send once per set of legs, at most one an hour. Marked sent only after ntfy accepts it."""
    from app.core.http import make_client

    now = time.time() if now is None else now
    if not settings.NTFY_TOPIC or parlay is None:
        return False
    sent = {k: t for k, t in _state()["sent"].items() if now - t < 7 * 86400}
    key = "|".join(sorted(f"{x['ticker']}:{x['side']}" for x in parlay["legs"]))
    if key in sent or any(now - t < MIN_GAP_S for t in sent.values()):
        return False
    try:
        async with make_client(timeout=15) as client:
            r = await client.post(settings.NTFY_URL, json={"topic": settings.NTFY_TOPIC, **message(parlay)})
        r.raise_for_status()
    except Exception as exc:  # noqa: BLE001 - the topic is a secret: never log the request
        log.warning("alert not sent: %s", type(exc).__name__)
        return False
    sent[key] = now
    tmp = PATH.with_suffix(f".part{os.getpid()}")
    tmp.write_text(json.dumps({"sent": sent}))
    tmp.replace(PATH)
    return True
