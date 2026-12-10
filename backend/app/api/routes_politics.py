"""Politics page data. Reads the scheduler-built file only — no upstream calls on the request path."""
from __future__ import annotations

from fastapi import APIRouter

from app.data.politics import fec, refresh

router = APIRouter()


@router.get("/api/politics")
def politics():
    # Sync handler (threadpool): two small file reads, no upstream calls. The FEC section comes
    # from its own cache file, written by the fec_refresh job; absent file => no `fec` key.
    blob = refresh.read()
    if blob.get("ready"):
        section = fec.section()
        if section is not None:
            blob.setdefault("sections", {})["fec"] = section
    return blob
