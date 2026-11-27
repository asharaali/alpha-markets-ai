"""Politics page data. Reads the scheduler-built file only — no upstream calls on the request path."""
from __future__ import annotations

from fastapi import APIRouter

from app.data.politics import refresh

router = APIRouter()


@router.get("/api/politics")
def politics():
    return refresh.read()
