"""NRK Direkteradio Sanntids-programguide med fremdriftslinje og 3-timers DVR «Spill fra start» (100 % stdlib).

Deles mellom midio-hostd (MQTT / vertstjeneste) og midio-web (Flask i Docker) uten Flask/psycopg-avhengigheter.
"""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import json
import re
import threading
import time
from typing import Any
from zoneinfo import ZoneInfo

from hostd.live_metadata import _safe_fetch_bytes, _validate_public_url


class NrkGuideError(ValueError):
    """Feil ved oppslag eller omstart av NRK-direktesending."""


_NRK_CH_RE = re.compile(r"^[a-z0-9_]{2,40}$")
_NRK_PID_RE = re.compile(r"^[A-Za-z0-9_-]{4,36}$")
_DOTNET_DATE_RE = re.compile(r"/Date\((-?\d+)([+-]\d{4})?\)/")
_ISO_DUR_RE = re.compile(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?$", re.IGNORECASE)

_CHANNEL_ALIASES: dict[str, str] = {
    "p1_ostlandssendingen": "p1",
    "p13": "p3_musikk",
}

_OSLO_TZ = ZoneInfo("Europe/Oslo")
_LOCK = threading.Lock()
_BATCH_SINGLEFLIGHT_LOCK = threading.Lock()
_CHANNEL_NOW_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_PROG_META_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_BATCH_GUIDE_CACHE: dict[tuple[str, ...], tuple[float, dict[str, dict[str, Any]]]] = {}


def _parse_dotnet_epoch(raw_val: Any) -> float:
    m = _DOTNET_DATE_RE.search(str(raw_val or ""))
    if not m:
        return 0.0
    try:
        return int(m.group(1)) / 1000.0
    except ValueError:
        return 0.0


def _parse_iso_duration_sec(raw_val: Any) -> int:
    m = _ISO_DUR_RE.match(str(raw_val or "").strip())
    if not m:
        return 0
    hrs = int(m.group(1) or 0)
    mins = int(m.group(2) or 0)
    secs = int(float(m.group(3) or 0))
    return max(0, hrs * 3600 + mins * 60 + secs)


def normalize_nrk_channel_id(raw_ch: str, stream_url: str = "") -> str:
    ch = (raw_ch or "").strip().lower()
    if not ch and stream_url:
        m = re.search(r"nrk_radio_([a-z0-9_]+?)_(?:aac|mp3)", stream_url.lower())
        if m:
            ch = m.group(1)
    ch = _CHANNEL_ALIASES.get(ch, ch)
    return ch if _NRK_CH_RE.match(ch) else ""


def _fetch_program_schedule_meta(program_id: str) -> dict[str, Any]:
    pid = (program_id or "").strip()
    if not _NRK_PID_RE.match(pid):
        return {}
    now = time.time()
    with _LOCK:
        cached = _PROG_META_CACHE.get(pid)
        if cached and cached[0] > now:
            return dict(cached[1])

    meta: dict[str, Any] = {}
    try:
        raw, _ = _safe_fetch_bytes(f"https://psapi.nrk.no/programs/{pid}", timeout=2.5, max_bytes=262_144)
        data = json.loads(raw.decode("utf-8", errors="replace"))
        if isinstance(data, dict):
            lb_start = _parse_dotnet_epoch(data.get("liveBufferTransmissionStartTime"))
            avail_from = _parse_dotnet_epoch((data.get("usageRights") or {}).get("availableFrom"))
            dur_sec = _parse_iso_duration_sec(data.get("duration"))
            best_img = ""
            best_w = 0
            web_imgs = (data.get("image") or {}).get("webImages") if isinstance(data.get("image"), dict) else None
            if isinstance(web_imgs, list):
                for wi in web_imgs:
                    if isinstance(wi, dict) and wi.get("imageUrl"):
                        w = int(wi.get("pixelWidth") or 0)
                        if best_w == 0 or (w <= 960 and w > best_w):
                            best_img = str(wi["imageUrl"]).strip()
                            best_w = w
            meta = {
                "program_id": pid,
                "series_id": str(data.get("seriesId") or "").strip(),
                "program_title": str(data.get("seriesTitle") or data.get("title") or "").strip(),
                "episode_title": str(data.get("episodeTitle") or data.get("episodeNumberOrDate") or "").strip(),
                "description": str(data.get("shortDescription") or data.get("seriesDescription") or "").strip()[:220],
                "start_ts": lb_start or avail_from,
                "duration_sec": dur_sec,
                "is_in_live_buffer": bool(data.get("isInLiveBuffer")),
                "live_buffer_channel": str(data.get("liveBufferTransmissionChannel") or "").strip().lower(),
                "image_url": best_img,
            }
    except Exception:
        meta = {}

    with _LOCK:
        _PROG_META_CACHE[pid] = (now + 300.0, meta)
    return dict(meta)


def fetch_nrk_channel_now(raw_channel_id: str) -> dict[str, Any]:
    """Henter pågående program, innslag/låt, klokkeslett og eksakt fremdriftsprosent for en NRK-radiokanal."""
    ch = normalize_nrk_channel_id(raw_channel_id)
    if not ch:
        return {}
    now = time.time()
    with _LOCK:
        cached = _CHANNEL_NOW_CACHE.get(ch)
        if cached and cached[0] > now:
            snap = dict(cached[1])
            return _recompute_dynamic_progress(snap, now)

    info: dict[str, Any] = {}
    for try_ch in ([ch, "p1"] if ch.startswith("p1_") else [ch]):
        try:
            raw, _ = _safe_fetch_bytes(
                f"https://psapi.nrk.no/channels/{try_ch}/liveelements",
                timeout=2.5,
                max_bytes=262_144,
            )
            items = json.loads(raw.decode("utf-8", errors="replace"))
            if not isinstance(items, list) or not items:
                continue

            present_elem: dict[str, Any] | None = None
            latest_past: dict[str, Any] | None = None
            for elem in items:
                if not isinstance(elem, dict):
                    continue
                rel = str(elem.get("relativeTimeType") or "").strip()
                if elem.get("isCurrent") or rel == "Present":
                    present_elem = elem
                elif rel == "Past":
                    latest_past = elem

            chosen = present_elem or latest_past
            if not isinstance(chosen, dict):
                continue

            prog_id = str(chosen.get("programId") or "").strip()
            prog_title = str(chosen.get("programTitle") or "").strip()
            elem_type = str(chosen.get("type") or "").strip().lower()
            elem_title = str(chosen.get("title") or "").strip()
            elem_desc = str(chosen.get("description") or "").strip()
            elem_start = _parse_dotnet_epoch(chosen.get("startTime"))
            elem_dur = _parse_iso_duration_sec(chosen.get("duration"))

            p_meta = _fetch_program_schedule_meta(prog_id) if prog_id else {}
            final_prog_title = prog_title or str(p_meta.get("program_title") or elem_title).strip()
            start_ts = float(p_meta.get("start_ts") or elem_start or 0.0)
            dur_sec = int(p_meta.get("duration_sec") or elem_dur or 0)

            segment_label = ""
            if present_elem is not None and elem_title and elem_title != final_prog_title:
                if elem_type == "music" and elem_desc:
                    segment_label = f"{elem_desc} – {elem_title}"
                else:
                    segment_label = elem_title

            info = {
                "channel_id": try_ch,
                "program_id": prog_id,
                "series_id": str(p_meta.get("series_id") or ""),
                "program_title": final_prog_title[:90],
                "segment_title": segment_label[:100],
                "description": str(p_meta.get("description") or elem_desc)[:200],
                "image_url": str(chosen.get("imageUrl") or p_meta.get("image_url") or ""),
                "start_ts": start_ts,
                "duration_sec": dur_sec,
                "is_in_live_buffer": bool(p_meta.get("is_in_live_buffer", True)),
                "live_buffer_channel": str(p_meta.get("live_buffer_channel") or try_ch),
            }
            break
        except Exception:
            continue

    with _LOCK:
        _CHANNEL_NOW_CACHE[ch] = (now + 35.0, info)
    return _recompute_dynamic_progress(dict(info), now) if info else {}


def _recompute_dynamic_progress(snap: dict[str, Any], now_ts: float) -> dict[str, Any]:
    if not snap:
        return {}
    st = float(snap.get("start_ts") or 0.0)
    dur = int(snap.get("duration_sec") or 0)
    elapsed = 0
    pct = 0
    time_span = ""
    if st > 0 and dur > 0:
        elapsed = max(0, int(now_ts - st))
        pct = max(2, min(100, int(round((elapsed / float(dur)) * 100.0))))
        st_dt = dt.datetime.fromtimestamp(st, tz=_OSLO_TZ)
        en_dt = dt.datetime.fromtimestamp(st + dur, tz=_OSLO_TZ)
        time_span = f"{st_dt.strftime('%H:%M')}–{en_dt.strftime('%H:%M')}"
    snap["elapsed_sec"] = elapsed
    snap["progress_pct"] = pct
    snap["time_span"] = time_span
    snap["can_restart"] = bool(
        snap.get("program_title")
        and (
            (st > 0 and elapsed >= 20 and (now_ts - st) <= 10600)
            or snap.get("program_id")
        )
    )
    return snap


def fetch_nrk_guide_batch(channel_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Henter sanntids programstatus parallelt for opptil 18 NRK-kanaler (<180 ms, 35 s minnecache)."""
    clean_ids: list[str] = []
    seen: set[str] = set()
    for raw in channel_ids:
        norm = normalize_nrk_channel_id(raw)
        if norm and norm not in seen:
            seen.add(norm)
            clean_ids.append(norm)
        if len(clean_ids) >= 18:
            break
    if not clean_ids:
        return {}

    batch_key = tuple(clean_ids)
    now = time.time()
    with _LOCK:
        b_cached = _BATCH_GUIDE_CACHE.get(batch_key)
        if b_cached and b_cached[0] > now:
            return dict(b_cached[1])

    # Singleflight-lås slik at samtidige forespørsler fra TV, Mac og mobil aldri spinner opp parallelle trådpuljer i Gunicorn
    with _BATCH_SINGLEFLIGHT_LOCK:
        now2 = time.time()
        with _LOCK:
            b_cached2 = _BATCH_GUIDE_CACHE.get(batch_key)
            if b_cached2 and b_cached2[0] > now2:
                return dict(b_cached2[1])

        out: dict[str, dict[str, Any]] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(3, len(clean_ids))) as pool:
            futs = {pool.submit(fetch_nrk_channel_now, cid): cid for cid in clean_ids}
            for fut, cid in futs.items():
                try:
                    data = fut.result(timeout=4.0)
                    if data:
                        out[cid] = data
                except Exception:
                    continue

        if out:
            with _LOCK:
                _BATCH_GUIDE_CACHE[batch_key] = (time.time() + 20.0, dict(out))
        return out


def resolve_nrk_restart_playback(raw_channel_id: str, station_name: str = "") -> dict[str, Any]:
    """Finner spillbar strøm fra programmets første sekund (On-Demand eller 3-timers Akamai HLS DVR-buffer)."""
    ch = normalize_nrk_channel_id(raw_channel_id)
    if not ch:
        raise NrkGuideError("Denne kanalen støtter ikke NRK «Spill fra start».")

    now_info = fetch_nrk_channel_now(ch)
    if not now_info:
        raise NrkGuideError("Fant ikke pågående NRK-program på kanalen akkurat nå.")

    pid = str(now_info.get("program_id") or "").strip()
    prog_title = str(now_info.get("program_title") or station_name or "NRK Sending").strip()
    dur_sec = int(now_info.get("duration_sec") or 0)
    start_ts = float(now_info.get("start_ts") or 0.0)
    lb_ch = normalize_nrk_channel_id(str(now_info.get("live_buffer_channel") or ch)) or ch

    # 1. Sjekk om programmet allerede ligger ute som fullstendig On-Demand lydmanifest
    if pid and _NRK_PID_RE.match(pid):
        try:
            raw_m, _ = _safe_fetch_bytes(
                f"https://psapi.nrk.no/playback/manifest/program/{pid}",
                timeout=3.5,
                max_bytes=262_144,
            )
            man = json.loads(raw_m.decode("utf-8", errors="replace"))
            assets = ((man.get("playable") or {}).get("assets")) if isinstance(man, dict) else None
            if isinstance(assets, list):
                for asset in assets:
                    if isinstance(asset, dict) and asset.get("url"):
                        audio_url = _validate_public_url(str(asset["url"]))
                        return {
                            "mode": "on_demand",
                            "audio_url": audio_url,
                            "program_id": pid,
                            "title": prog_title,
                            "feed_title": station_name or f"NRK {ch.upper()}",
                            "subtitle": str(now_info.get("time_span") or "Fra start"),
                            "duration_sec": dur_sec,
                            "image_url": str(now_info.get("image_url") or ""),
                        }
        except Exception:
            pass

    # 2. Pågående direktesending: Bruk NRKs 3-timers glidende HLS DVR-buffer (?start=<ISO8601_UTC>)!
    if start_ts > 0:
        now_utc = time.time()
        effective_start = max(start_ts, now_utc - (176 * 60))
        start_iso = dt.datetime.fromtimestamp(effective_start, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for try_ch in ([lb_ch, "p1"] if lb_ch.startswith("p1_") else [lb_ch]):
            try:
                raw_c, _ = _safe_fetch_bytes(
                    f"https://psapi.nrk.no/playback/manifest/channel/{try_ch}",
                    timeout=3.5,
                    max_bytes=262_144,
                )
                c_man = json.loads(raw_c.decode("utf-8", errors="replace"))
                assets = ((c_man.get("playable") or {}).get("assets")) if isinstance(c_man, dict) else None
                if isinstance(assets, list) and assets:
                    base_hls = str(assets[0].get("url") or "").strip()
                    if base_hls:
                        sep = "&" if "?" in base_hls else "?"
                        dvr_url = _validate_public_url(f"{base_hls}{sep}start={start_iso}")
                        return {
                            "mode": "live_dvr",
                            "audio_url": dvr_url,
                            "program_id": pid or f"dvr_{try_ch}_{int(effective_start)}",
                            "title": f"{prog_title} (Fra start)",
                            "feed_title": station_name or f"NRK {try_ch.upper()}",
                            "subtitle": str(now_info.get("time_span") or "Direkte DVR-omstart"),
                            "duration_sec": dur_sec,
                            "image_url": str(now_info.get("image_url") or ""),
                        }
            except Exception:
                continue

    raise NrkGuideError("Fant ikke omstartsbuffer for pågående sending akkurat nå.")
