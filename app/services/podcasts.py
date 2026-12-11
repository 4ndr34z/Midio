"""Serverside Norske Podkaster (NRK Psapi + RSS med SSRF- og XXE-vern)."""

from __future__ import annotations

import json
import re
import time
import xml.etree.ElementTree as ET
from typing import Any

from app.validators import ValidationError, safe_fetch_bytes, slugify_name, validate_public_stream_url

_SERIES_ID_RE = re.compile(r"^[a-z0-9_-]{2,80}$")
_EPISODE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{3,90}$")
_EPISODE_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_CACHE_TTL_SEC = 300.0


def fetch_feed_episodes(feed: dict[str, Any], progress_map: dict[str, dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Henter de nyeste episodene for en podkast (NRK eller RSS) og fletter inn lagret lytteposisjon."""
    feed_type = str(feed.get("feed_type") or "nrk")
    cache_key = f"{feed_type}:{feed.get('id')}:{feed.get('nrk_series_id') or feed.get('rss_url')}"
    now = time.time()

    cached = _EPISODE_CACHE.get(cache_key)
    if cached and cached[0] > now:
        episodes = [dict(ep) for ep in cached[1]]
    else:
        if feed_type == "nrk":
            episodes = _fetch_nrk_episodes(str(feed.get("nrk_series_id") or ""))
        else:
            episodes = _fetch_rss_episodes(str(feed.get("rss_url") or ""), str(feed.get("slug") or "rss"))
        _EPISODE_CACHE[cache_key] = (now + _CACHE_TTL_SEC, [dict(ep) for ep in episodes])

    pmap = progress_map or {}
    for ep in episodes:
        prog = pmap.get(ep["episode_uid"])
        if prog:
            ep["position_sec"] = int(prog.get("position_sec") or 0)
            if int(prog.get("duration_sec") or 0) > 0:
                ep["duration_sec"] = int(prog["duration_sec"])
            ep["completed"] = bool(prog.get("completed", False))
        else:
            ep["position_sec"] = 0
            ep["completed"] = False
    return episodes


def _fetch_nrk_episodes(series_id: str) -> list[dict[str, Any]]:
    sid = series_id.strip().lower()
    if not _SERIES_ID_RE.match(sid):
        raise ValidationError("Ugyldig NRK-podkast-ID.")

    url = f"https://psapi.nrk.no/radio/catalog/podcast/{sid}/episodes?page=1&pageSize=12"
    raw, _ = safe_fetch_bytes(url, timeout=5.0, max_bytes=524_288)
    data = json.loads(raw.decode("utf-8", errors="replace"))
    raw_eps = data.get("_embedded", {}).get("episodes", [])
    if not isinstance(raw_eps, list):
        return []

    results: list[dict[str, Any]] = []
    for item in raw_eps:
        if not isinstance(item, dict):
            continue
        ep_id = str(item.get("episodeId") or item.get("id") or "").strip()
        if not _EPISODE_ID_RE.match(ep_id):
            continue
        titles = item.get("titles") if isinstance(item.get("titles"), dict) else {}
        title = str(titles.get("title") or ep_id).strip()[:220]
        subtitle = str(titles.get("subtitle") or "").strip()[:280]
        pub_date = str(item.get("date") or "")[:10]
        dur = max(0, int(item.get("durationInSeconds") or 0))
        results.append({
            "episode_uid": f"nrk:{sid}:{ep_id}",
            "nrk_series_id": sid,
            "nrk_episode_id": ep_id,
            "title": title,
            "subtitle": subtitle,
            "published_at": pub_date,
            "duration_sec": dur,
            "audio_url": "",
        })
    return results


def resolve_nrk_episode_audio_url(series_id: str, episode_id: str) -> str:
    sid = (series_id or "").strip().lower()
    eid = (episode_id or "").strip()
    if not _SERIES_ID_RE.match(sid) or not _EPISODE_ID_RE.match(eid):
        raise ValidationError("Ugyldig NRK episode-identifikator.")

    url = f"https://psapi.nrk.no/playback/manifest/podcast/{sid}/{eid}"
    raw, _ = safe_fetch_bytes(url, timeout=5.0, max_bytes=262_144)
    data = json.loads(raw.decode("utf-8", errors="replace"))
    assets = data.get("playable", {}).get("assets", [])
    if isinstance(assets, list):
        for asset in assets:
            if isinstance(asset, dict) and asset.get("url"):
                return validate_public_stream_url(str(asset["url"]))
    raise ValidationError("Fant ingen spillbar lydfil for valgt NRK-episode.")


def _fetch_rss_episodes(rss_url: str, feed_slug: str) -> list[dict[str, Any]]:
    raw, _ = safe_fetch_bytes(rss_url, timeout=6.0, max_bytes=1_048_576)
    xml_text = raw.decode("utf-8", errors="replace")

    # Strengt XXE- og DTD-vern før XML-parsing
    upper_head = xml_text[:4096].upper()
    if "<!DOCTYPE" in upper_head or "<!ENTITY" in upper_head:
        raise ValidationError("RSS-feeden inneholder ulovlige XML DTD/ENTITY-deklarasjoner.")

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValidationError("Kunne ikke tolke podkast RSS-feed.") from exc

    results: list[dict[str, Any]] = []
    channel = root.find("channel")
    items = channel.findall("item") if channel is not None else root.findall(".//item")

    for idx, item in enumerate(items[:15]):
        enclosure = item.find("enclosure")
        if enclosure is None:
            continue
        audio_url = str(enclosure.attrib.get("url") or "").strip()
        if not audio_url.startswith(("http://", "https://")):
            continue
        title = (item.findtext("title") or f"Episode {idx + 1}").strip()[:220]
        desc = re.sub(r"<[^>]+>", "", (item.findtext("description") or "")).strip()[:240]
        pub = (item.findtext("pubDate") or "").strip()[:16]
        guid = (item.findtext("guid") or audio_url).strip()
        uid_slug = slugify_name(guid[-64:])
        results.append({
            "episode_uid": f"rss:{feed_slug}:{uid_slug}",
            "nrk_series_id": "",
            "nrk_episode_id": "",
            "title": title,
            "subtitle": desc,
            "published_at": pub,
            "duration_sec": 0,
            "audio_url": audio_url[:1000],
        })
    return results
