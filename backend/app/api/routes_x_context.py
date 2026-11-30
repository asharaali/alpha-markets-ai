"""X-context machine routes: a scheduled routine reads which Board games to research on X.

GET /api/research/x-context/slate is a machine route (no session), guarded by a bearer token
(X_CONTEXT_TOKEN, compared in constant time) exactly like the P&L push. With no token
configured — or one shorter than 32 characters — the route answers 404, so a fresh deploy
exposes nothing. A session cookie is never accepted in place of the token.
"""
from __future__ import annotations

import hmac
import os

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app import engine
from app.core.logging import get_logger
from app.research import x_context

router = APIRouter()
log = get_logger(__name__)


def _token() -> str:
    return os.getenv("X_CONTEXT_TOKEN", "").strip()


def _check(request: Request):
    """None when the bearer is right, else the 404/401 response to return."""
    expected = _token()
    if len(expected) < 32:   # unset or too short to be a real secret: behave as absent
        return JSONResponse({"error": "not_found", "message": "Not found."}, status_code=404)
    given = request.headers.get("authorization", "")
    if not hmac.compare_digest(given.encode(), f"Bearer {expected}".encode()):
        return JSONResponse({"error": "unauthorized", "message": "Bad x-context token."},
                            status_code=401)
    return None


@router.get("/api/research/x-context/slate", include_in_schema=False)
async def slate(request: Request):
    denied = _check(request)
    if denied is not None:
        return denied
    from app.api import routes_trading   # looked up at call time so tests can stub it

    try:
        analysis = await engine.cached_analysis()
        board = await routes_trading.board_payload(None)   # same Board, no user sizing
    except Exception as exc:  # noqa: BLE001 - a machine caller gets JSON, never a stack trace
        log.error("x-context slate unavailable: %s", exc)
        return JSONResponse({"error": "analysis_unavailable",
                             "message": "Slate analysis is unavailable right now."},
                            status_code=503)
    return x_context.build_slate(analysis, board.get("cards") or [])
