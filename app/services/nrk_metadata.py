"""Serverside NRK-programoppslag med minnecache (null eksterne kall fra klientens nettleser)."""

from __future__ import annotations

import json
import re
import time
from typing import Any

from app.validators import ValidationError, safe_fetch_bytes

_CHANNEL_ID_RE = re.compile(r"^[a-z0-9_]{2,40}$")
_CACHE: dict[str, tuple[float, dict[str, str]]] = {}
_CACHE_TTL_SEC = 35.0


def get_nrk_live_program(nrk_channel_id: str) -> dict[str, str]:
    ch = (nrk_channel_id or "").strip().lower()
    if not ch or not _CHANNEL_ID_RE.match(ch):
        return {}

    now = time.time()
    cached = _CACHE.get(ch)
    if cached and cached[0] > now:
        return cached[1]

    url = f"https://psapi.nrk.no/channels/{ch}/liveelements"
    result: dict[str, str] = {}
    try:
        raw, _ = safe_fetch_bytes(url, timeout=2.5, max_bytes=131_072)
        items: Any = json.loads(raw.decode("utf-8", errors="replace"))
        if isinstance(items, list):
            for elem in items:
                if isinstance(elem, dict) and elem.get("isCurrent"):
                    title = str(elem.get("title") or "").strip()
                    desc = str(elem.get("description") or "").strip()
                    if title:
                        result = {"program_title": title, "program_description": desc[:180]}
                    break
    except (ValidationError, ValueError, OSError):
        result = {}

    _CACHE[ch] = (now + _CACHE_TTL_SEC, result)
    return result
