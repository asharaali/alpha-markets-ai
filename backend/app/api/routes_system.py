"""Auth, health and system status."""
from __future__ import annotations

import asyncio
import time
from typing import Any, Dict

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app import auth, engine
from app.api import schemas
from app.api.deps import clear_session, current_user, set_session
from app.config import live_trading_available, settings
from app.data import odds_api
from app.data.kalshi import client as kalshi_client
from app.jobs import scheduler
from app.models import calibration
from app.tracking import store

router = APIRouter()

STARTED_AT = time.time()


@router.post("/api/signup")
def signup(body: schemas.AuthRequest, request: Request):
    if not settings.ALLOW_SIGNUP:
        return JSONResponse({"error": "forbidden",
                             "message": "Sign-ups are closed on this instance."},
                            status_code=403)
    username, error = auth.create_user(body.username, body.password)
    if error:
        return JSONResponse({"error": "invalid_request", "message": error},
                            status_code=400)
    response = JSONResponse({"user": username})
    set_session(response, username, request)
    return response


@router.post("/api/login")
def login(body: schemas.AuthRequest, request: Request):
    if auth.locked_out(body.username):
        return JSONResponse({"error": "locked",
                             "message": "Too many failed attempts. Try again in 15 minutes."},
                            status_code=429)
    ok = auth.verify_user(body.username, body.password)
    auth.record_login(body.username, ok)
    if not ok:
        return JSONResponse({"error": "unauthorized",
                             "message": "wrong username or password"}, status_code=401)
    username = body.username.strip().lower()
    response = JSONResponse({"user": username})
    set_session(response, username, request)
    return response


@router.post("/api/logout")
def logout():
    response = JSONResponse({"ok": True})
    clear_session(response)
    return response


@router.get("/api/me")
def me(request: Request):
    user = current_user(request)
    if not user:
        return {"user": None}
    allowed, reason = live_trading_available(user)
    return {
        "user": user,
        "bankroll": store.get_bankroll(user),
        "live_trading": {"allowed": allowed, "reason": reason},
    }


@router.get("/api/health")
@router.head("/api/health", include_in_schema=False)   # HEAD too: monitors probe with it
async def health() -> Dict[str, Any]:
    """Liveness only: Render's health check. In-memory values, nothing else.

    No network, no SQLite, no artifact read, no lock. The detailed payload used to live
    here; its schedule refresh and COUNT DISTINCTs over the predictions table outlasted
    Render's 5-second check, and a deploy never went live (2026-12). Detail is at
    /api/health/detail, behind a session.
    """
    return {"status": "ok", "app": settings.APP_NAME, "version": settings.VERSION,
            "uptime_seconds": round(time.time() - STARTED_AT, 1)}


@router.get("/api/health/detail")
async def health_detail() -> Dict[str, Any]:
    """Everything a reader needs to tell a healthy instance from a degraded one."""
    # Off the event loop: an artifact read and several counts over a large table.
    artifact = await asyncio.to_thread(calibration.load)
    counts = await asyncio.to_thread(store.stats_snapshot)
    odds_quota = await asyncio.to_thread(odds_api.quota)   # may read the budget state file
    try:
        season, week = await engine.current_week()
        schedule_ok = True
    except Exception as exc:  # noqa: BLE001
        season, week, schedule_ok = settings.SEASON, None, False

    return {
        "status": "ok" if artifact else "calibrating",
        "app": settings.APP_NAME,
        "version": settings.VERSION,
        "uptime_seconds": round(time.time() - STARTED_AT, 1),
        "season": season,
        "week": week,
        "model": {
            "calibrated": artifact is not None,
            "fitted_at": artifact.fitted_at if artifact else None,
            "seasons_fitted": artifact.seasons_fitted if artifact else [],
            "sample_games": artifact.sample_games if artifact else 0,
            "note": (None if artifact else
                     "The game model is still being fitted in the background. Projections "
                     "become available when it finishes; this normally takes under a "
                     "minute on first start."),
        },
        "data_sources": {
            "nflverse": {"configured": True, "requires_key": False,
                         "schedule_loaded": schedule_ok},
            "kalshi_market_data": {"configured": True, "requires_key": False},
            "kalshi_trading": {"configured": kalshi_client.credentials_present(),
                               "requires_key": True},
            "open_meteo": {"configured": True, "requires_key": False},
            # Reported as NOT WIRED rather than "configured". A key being present in the
            # environment is not the same as a data source being used, and a health
            # endpoint that conflates the two is worse than one that omits the row.
            "odds_api": {**odds_quota,
                         "requires_key": True,
                         "note": ("Sportsbook consensus across US books, used to check "
                                  "Kalshi's price against the wider market."
                                  if odds_api.configured() else
                                  "Optional. Without it, the book-consensus strategy is "
                                  "skipped and only model-vs-Kalshi comparisons run.")},
        },
        "database": counts,
        "jobs": scheduler.status(),
    }


@router.get("/api/status/jobs")
def job_status():
    # `odds`: the Odds API credit budget, from memory and a tiny state file (no network).
    # A sync handler, so FastAPI runs it in the threadpool and the one-time read is off-loop.
    try:
        odds = odds_api.quota()
    except Exception:  # noqa: BLE001 - the jobs panel must render without the budget block
        odds = None
    return {**scheduler.status(), "odds": odds}
