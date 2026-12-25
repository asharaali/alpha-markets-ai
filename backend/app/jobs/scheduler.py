"""Background jobs: keep the board warm, record market history, grade what has finished.

Three loops, all failure-tolerant. A background job that crashes the app is worse than one
that misses a cycle, so each iteration catches its own exceptions, logs them, and waits for
the next tick.

The market snapshot loop is the one that matters most. Line-movement analysis and
closing-line value are only possible if somebody was writing prices down all along, and
there is no way to backfill it later.
"""
from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.config import settings
from app.core.logging import get_logger

log = get_logger(__name__)

_BACKEND_DIR = str(Path(__file__).resolve().parents[2])
_FIT_COMMAND = [sys.executable, "-m", "app.jobs.fit_model"]

_tasks: List[asyncio.Task] = []
_status: Dict[str, Dict[str, Any]] = {}


def status() -> Dict[str, Any]:
    return {"enabled": settings.JOBS_ENABLED, "jobs": _status,
            "running": [t.get_name() for t in _tasks if not t.done()]}


def _record(name: str, **fields: Any) -> None:
    entry = _status.setdefault(name, {"runs": 0, "errors": 0})
    entry.update(fields)
    entry["last_run"] = time.time()


# Real stagger. The old `min(interval * 0.1, 15)` was 15s for every job, so all of them hit
# Render's half CPU together right when it waits for the first health checks; a deploy then
# never went live (2026-11-23). Heavy jobs start a minute apart, after a quiet first minute.
START_DELAYS = {"calibration": 20, "market_snapshots": 75, "grading": 150, "research_snapshots": 240,
                "macro_refresh": 330, "sports_refresh": 400,
                "politics_refresh": 470, "espn_nfl_refresh": 540, "fec_refresh": 610, "sheets": 680}


def start_delay(name: str) -> float:
    return START_DELAYS.get(name, 300)


async def _loop(name: str, interval: float, body) -> None:
    """Run `body` forever on an interval, surviving its failures."""
    await asyncio.sleep(start_delay(name))
    while True:
        started = time.time()
        try:
            result = await body()
            entry = _status.setdefault(name, {"runs": 0, "errors": 0})
            entry["runs"] = entry.get("runs", 0) + 1
            _record(name, last_result=result, last_error=None,
                    last_duration=round(time.time() - started, 2))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a job must never kill the app
            entry = _status.setdefault(name, {"runs": 0, "errors": 0})
            entry["errors"] = entry.get("errors", 0) + 1
            _record(name, last_error=str(exc)[:250],
                    last_duration=round(time.time() - started, 2))
            log.error("background job %s failed: %s", name, exc)
        await asyncio.sleep(interval)


async def _calibrate_once() -> Dict[str, Any]:
    """Fit the game model if it has not been fitted, in a separate process.

    Fitting downloads several seasons of play-by-play and takes tens of seconds of CPU. Run
    on the event loop it starved /api/health past Render's 5-second check and the instance
    was killed mid-fit, every restart. A thread would not do: the fit path shares async
    caches whose locks belong to this loop.
    """
    from app.models import calibration

    if await asyncio.to_thread(calibration.load) is not None:
        return {"status": "already calibrated"}
    log.info("no game model artifact found — fitting in a background process")
    proc = await asyncio.create_subprocess_exec(*_FIT_COMMAND, cwd=_BACKEND_DIR)
    code = await proc.wait()
    if code != 0:
        raise RuntimeError(f"model fit process exited with status {code}")
    artifact = calibration.load()
    if artifact is None:
        raise RuntimeError("model fit process finished without writing an artifact")
    return {"status": "fitted", "games": getattr(artifact, "sample_games", None),
            "seasons": getattr(artifact, "seasons_fitted", None)}


async def _snapshot_once() -> Dict[str, Any]:
    """Refresh the slate and write every price we see to the snapshot table."""
    from app import engine
    from app.tracking import store

    analysis = await engine.analyze()
    engine.remember_analysis(analysis)

    def persist():
        # SQLite writes plus a "previous row" lookup per prediction over a large table:
        # run in a worker thread (store connections are per-thread) so the loop keeps
        # answering requests while a slate is written.
        written = store.record_snapshots(analysis.quotes)
        predictions = store.record_predictions(engine.prediction_rows(analysis))
        predictions += store.record_predictions(engine.per_strategy_rows(analysis))
        # "model + X": the ensemble shifted by LIVE X features, its own family
        # (app.research.model_x). X is optional research data: a failed read must not cost
        # this tick's other predictions.
        try:
            from app.research import model_x
            predictions += model_x.record(analysis)
        except Exception as exc:  # noqa: BLE001
            log.warning("model_x predictions skipped: %s", exc)
        return written, predictions

    written, predictions = await asyncio.to_thread(persist)
    return {"quotes": len(analysis.quotes), "snapshots": written,
            "predictions_recorded": predictions,
            "week": analysis.week}


async def _grade_once() -> Dict[str, Any]:
    from app.tracking import grading, store

    result = await grading.grade_finished_games()
    result.update(await grading.settle_positions())
    removed = await asyncio.to_thread(store.prune_snapshots)
    result["snapshots_pruned"] = removed
    return result


async def _research_once() -> Dict[str, Any]:
    """Refresh the evidence gate and strategy records in the niced child process, so page
    loads only ever read a finished result."""
    import time as _time

    from app.jobs import research
    bucket = int(_time.time() // 1800)
    out = {}
    for kind in ("evidence", "strategies"):
        started = _time.time()
        await research.run(kind, bucket=bucket)
        out[kind] = round(_time.time() - started, 1)
    return {"seconds": out, "bucket": bucket}


async def _macro_once() -> Dict[str, Any]:
    from app.data.macro import refresh
    return await refresh.refresh()


async def _sports_once() -> Dict[str, Any]:
    from app.data.sports import refresh
    return await refresh.refresh()


async def _sheets_once() -> Dict[str, Any]:
    from app.research import sheets_job
    return await sheets_job.build()


async def _politics_once() -> Dict[str, Any]:
    from app.data.politics import refresh
    return await refresh.refresh()


async def _espn_nfl_once() -> Dict[str, Any]:
    """ESPN NFL injuries + scores for Board display (display only, never in the model).
    Runs every 5 min; the module itself decides what is due (scoreboard 5 min on game days,
    30 min otherwise; the 9 MB injuries feed at most every 30 min)."""
    from app.data import espn_nfl
    return await espn_nfl.refresh()


async def _fec_once() -> Dict[str, Any]:
    """FEC fundraising for tracked House/Senate races. Runs every 6 h; the module decides whether
    a full refresh is due (24 h) or a partial one resumes, and does nothing without FEC_API_KEY.
    Any escaping error text is scrubbed of the key before it reaches /api/status/jobs or logs."""
    from app.data.politics import fec
    try:
        return await fec.refresh()
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(fec.scrub(f"{type(exc).__name__}: {exc}")[:250]) from None


def job_specs():
    return [
        ("calibration", 6 * 3600, _calibrate_once),
        ("market_snapshots", settings.MARKET_SNAPSHOT_INTERVAL, _snapshot_once),
        ("grading", settings.GRADING_INTERVAL, _grade_once),
        ("research_snapshots", 1800, _research_once),
        ("macro_refresh", 900, _macro_once),
        ("sports_refresh", 300, _sports_once),
        ("politics_refresh", 900, _politics_once),
        ("espn_nfl_refresh", 300, _espn_nfl_once),
        ("fec_refresh", 6 * 3600, _fec_once),
        ("sheets", 600, _sheets_once),
    ]


def start() -> None:
    """Launch the background jobs. Called once from the app's startup hook."""
    if not settings.JOBS_ENABLED:
        log.info("background jobs are disabled (JOBS_ENABLED=false)")
        return
    if _tasks:
        return

    for name, interval, body in job_specs():
        task = asyncio.create_task(_loop(name, interval, body), name=name)
        _tasks.append(task)
    log.info("started %d background jobs", len(_tasks))


async def stop() -> None:
    for task in _tasks:
        task.cancel()
    for task in _tasks:
        try:
            await task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass
    _tasks.clear()
