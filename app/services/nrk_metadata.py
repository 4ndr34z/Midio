"""Serverside NRK-programoppslag med minnecache (null eksterne kall fra klientens nettleser)."""

from __future__ import annotations

from app.services.live_metadata import fetch_nrk_live_metadata


def get_nrk_live_program(nrk_channel_id: str) -> dict[str, str]:
    meta = fetch_nrk_live_metadata(nrk_channel_id)
    if not meta:
        return {}
    return {
        "program_title": meta.get("program_title", ""),
        "program_description": meta.get("program_description", ""),
    }
