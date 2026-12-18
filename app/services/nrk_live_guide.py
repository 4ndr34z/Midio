"""NRK Direkteradio Sanntids-programguide med fremdriftslinje og 3-timers DVR «Spill fra start» (re-eksporterer hostd.nrk_live_guide)."""

from __future__ import annotations

from typing import Any

from app.validators import ValidationError
from hostd.nrk_live_guide import (
    NrkGuideError,
    fetch_nrk_channel_now,
    fetch_nrk_guide_batch,
    normalize_nrk_channel_id,
    resolve_nrk_restart_playback as _resolve_nrk_restart_playback,
)


def resolve_nrk_restart_playback(raw_channel_id: str, station_name: str = "") -> dict[str, Any]:
    try:
        return _resolve_nrk_restart_playback(raw_channel_id, station_name=station_name)
    except NrkGuideError as exc:
        raise ValidationError(str(exc)) from exc


__all__ = [
    "NrkGuideError",
    "fetch_nrk_channel_now",
    "fetch_nrk_guide_batch",
    "normalize_nrk_channel_id",
    "resolve_nrk_restart_playback",
]
