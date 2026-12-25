"""Game sheets: reads the scheduler-built file only."""
from __future__ import annotations

from fastapi import APIRouter

from app.research import sheets_job

router = APIRouter()


@router.get("/api/sheets")
def game_sheets():
    return sheets_job.read()
