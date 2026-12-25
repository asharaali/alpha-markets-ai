"""Alpha Markets — NFL quantitative market research.

Run locally:  ./run.sh          (from the repository root)
Or directly:  uvicorn app.main:app --reload --port 8000   (from backend/)

The API layer is deliberately thin. Every endpoint delegates to app.engine, which is the
same code path the background jobs and the backtester use — so the dashboard, the recorded
track record and the backtest can never disagree about what the model said.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app import auth
from app.api import privacy, routes_macro, routes_pnl, routes_politics, routes_sheets, routes_sports, routes_markets, routes_research, routes_system, routes_trading, routes_x_context
from app.config import settings
from app.core.errors import AlphaError
from app.core.logging import configure, get_logger
from app.jobs import scheduler
from app.tracking import store

configure(settings.LOG_LEVEL)
log = get_logger(__name__)

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

# Endpoints reachable without an account. All research is readable by anyone — projections,
# prices, strategies and backtests are the product, not a paywalled extra. Anything that
# touches money or a specific user's data requires a session, because it is meaningless
# without an identity to attach it to.


@asynccontextmanager
async def lifespan(app: FastAPI):
    store.init()
    auth.migrate_legacy_users()
    scheduler.start()
    log.info("%s %s ready (season %s)", settings.APP_NAME, settings.VERSION,
             settings.SEASON)
    yield
    await scheduler.stop()


app = FastAPI(title=settings.APP_NAME, version=settings.VERSION,
              description=settings.APP_TAGLINE, lifespan=lifespan)

app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"],
                   allow_headers=["*"])


@app.middleware("http")
async def identify_user(request: Request, call_next):
    """Attach the session user; every API path is private unless allowlisted in privacy.py."""
    request.state.user = auth.read_token(request.cookies.get(auth.COOKIE_NAME))
    path = request.url.path
    if path.startswith("/api/") and not request.state.user:
        if not privacy.skips_session(path):
            return JSONResponse({"error": "unauthorized",
                                 "message": privacy.UNAUTHORIZED_MESSAGE}, status_code=401)
    return await call_next(request)


@app.exception_handler(AlphaError)
async def handle_alpha_error(request: Request, exc: AlphaError):
    """Typed errors become clean JSON with a real status code, not a 500 and a stack trace."""
    if exc.status_code >= 500:
        log.error("%s on %s: %s", exc.code, request.url.path, exc.message)
    return JSONResponse(exc.to_dict(), status_code=exc.status_code)


@app.exception_handler(Exception)
async def handle_unexpected(request: Request, exc: Exception):
    log.exception("unhandled error on %s", request.url.path)
    return JSONResponse(
        {"error": "internal_error",
         "message": "Something went wrong handling that request."}, status_code=500)


app.include_router(routes_system.router)
app.include_router(routes_research.router)
app.include_router(routes_trading.router)
app.include_router(routes_markets.router)
app.include_router(routes_macro.router)
app.include_router(routes_pnl.router)
app.include_router(routes_x_context.router)
app.include_router(routes_sports.router)
app.include_router(routes_sheets.router)
app.include_router(routes_politics.router)

if STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# The shell must be revalidated on every load. Served without this, browsers cached the
# old World Cup page heuristically for days after the NFL deploy replaced it.
_SHELL_HEADERS = {"Cache-Control": "no-cache"}


TERMINAL_DIR = STATIC_DIR / "terminal"   # React build output (frontend/ → npm run build)
CLASSIC_SHELL = STATIC_DIR / "classic" / "index.html"   # the pre-terminal vanilla-JS app

_MISSING_BUILD = """<!doctype html><title>Terminal not built</title>
<pre>The terminal frontend has not been built on this checkout.

  cd frontend && npm run build

then reload. The previous app is still at /classic.</pre>"""


def _terminal_shell():
    shell = TERMINAL_DIR / "index.html"
    if not shell.is_file():
        return HTMLResponse(_MISSING_BUILD, status_code=503, headers=_SHELL_HEADERS)
    return FileResponse(shell, headers=_SHELL_HEADERS)


@app.get("/", include_in_schema=False)
def index():
    return _terminal_shell()


@app.get("/classic", include_in_schema=False)
@app.get("/classic/{path:path}", include_in_schema=False)
def classic(path: str = ""):
    return FileResponse(CLASSIC_SHELL, headers=_SHELL_HEADERS)


@app.get("/{path:path}", include_in_schema=False)
def spa(path: str):
    """Single-page app: unknown non-API paths render the terminal and route client-side."""
    if path.startswith("api/"):
        return JSONResponse({"error": "not_found", "message": f"no endpoint /{path}"},
                            status_code=404)
    # Resolve before checking: "..%2F" decodes into the path, and without this the route
    # served any file on the box — the database, the source, /proc/self/environ.
    root = STATIC_DIR.resolve()
    candidate = (STATIC_DIR / path).resolve()
    if candidate.is_relative_to(root) and candidate.is_file():
        return FileResponse(candidate)
    return _terminal_shell()
