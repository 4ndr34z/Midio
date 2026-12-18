"""Serverside Podkaster: Apple Podcasts-søk, iPhone delingslenker, NRK Psapi og RSS (med SSRF- og XXE-vern)."""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any

from app.validators import (
    ValidationError,
    _SafeRedirectHandler,
    safe_fetch_bytes,
    slugify_name,
    validate_public_stream_url,
)

_SERIES_ID_RE = re.compile(r"^[a-z0-9_-]{2,80}$")
_EPISODE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{3,90}$")
_APPLE_ID_IN_URL_RE = re.compile(r"podcasts\.apple\.com/[^\s]*?/id(\d{5,15})")
_ITUNES_NS = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"

_CACHE_LOCK = threading.Lock()
_EPISODE_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_CACHE_TTL_SEC = 300.0
_MAX_CACHED_FEEDS = 48


def search_apple_podcasts(query: str, country: str = "NO", limit: int = 16) -> list[dict[str, Any]]:
    """Søker i Apple Podcasts-katalogen eller slår opp direkte Apple Podcasts-lenke delt fra iPhone."""
    cleaned = (query or "").strip()[:240]
    if len(cleaned) < 2:
        return []

    safe_limit = max(1, min(30, int(limit)))
    norm_country = (country or "NO").strip().upper()
    if norm_country == "UK":
        norm_country = "GB"
    safe_country = norm_country if re.match(r"^[A-Z]{2}$", norm_country) else "US"

    apple_match = _APPLE_ID_IN_URL_RE.search(cleaned)
    if apple_match:
        apple_id = apple_match.group(1)
        url = f"https://itunes.apple.com/lookup?id={apple_id}&entity=podcast"
    else:
        params = urllib.parse.urlencode({
            "media": "podcast",
            "entity": "podcast",
            "country": safe_country,
            "limit": str(safe_limit),
            "term": cleaned,
        })
        url = f"https://itunes.apple.com/search?{params}"

    raw, _ = safe_fetch_bytes(url, timeout=6.0, max_bytes=524_288)
    data = json.loads(raw.decode("utf-8", errors="replace"))
    entries = data.get("results", [])
    if not isinstance(entries, list):
        return []

    results: list[dict[str, Any]] = []
    seen_feeds: set[str] = set()
    for item in entries:
        if not isinstance(item, dict):
            continue
        feed_url = str(item.get("feedUrl") or "").strip()
        title = str(item.get("collectionName") or item.get("trackName") or "").strip()
        if not title or not feed_url.startswith(("http://", "https://")):
            continue
        if feed_url in seen_feeds:
            continue
        seen_feeds.add(feed_url)

        author = str(item.get("artistName") or "Apple Podcasts").strip()
        genre = str(item.get("primaryGenreName") or "Podkast").strip()
        artwork = str(item.get("artworkUrl600") or item.get("artworkUrl100") or "").strip()
        ep_count = max(0, int(item.get("trackCount") or 0))
        apple_id_val = str(item.get("collectionId") or item.get("trackId") or "")

        results.append({
            "apple_id": apple_id_val,
            "title": title[:160],
            "author": author[:120],
            "genre": genre[:60],
            "episode_count": ep_count,
            "rss_url": feed_url[:1000],
            "artwork_url": artwork[:600] if artwork.startswith(("http://", "https://")) else "",
        })
    return results


def fetch_feed_episodes(feed: dict[str, Any], progress_map: dict[str, dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Henter de nyeste episodene for en podkast (NRK eller Apple/RSS) og fletter inn lagret lytteposisjon."""
    feed_type = str(feed.get("feed_type") or "nrk")
    cache_key = f"{feed_type}:{feed.get('id')}:{feed.get('nrk_series_id') or feed.get('rss_url')}"
    now = time.time()

    with _CACHE_LOCK:
        cached = _EPISODE_CACHE.get(cache_key)
        episodes = [dict(ep) for ep in cached[1]] if (cached and cached[0] > now) else None
    if episodes is None:
        if feed_type == "nrk":
            episodes = _fetch_nrk_episodes(str(feed.get("nrk_series_id") or ""))
        else:
            episodes = _fetch_rss_episodes(str(feed.get("rss_url") or ""), str(feed.get("slug") or "rss"))
        with _CACHE_LOCK:
            _EPISODE_CACHE[cache_key] = (now + _CACHE_TTL_SEC, [dict(ep) for ep in episodes])
            if len(_EPISODE_CACHE) > _MAX_CACHED_FEEDS:
                expired = [k for k, (exp, _) in _EPISODE_CACHE.items() if exp <= now]
                for k in expired:
                    _EPISODE_CACHE.pop(k, None)
                if len(_EPISODE_CACHE) > _MAX_CACHED_FEEDS:
                    oldest = sorted(_EPISODE_CACHE.items(), key=lambda kv: kv[1][0])[: len(_EPISODE_CACHE) - _MAX_CACHED_FEEDS]
                    for k, _ in oldest:
                        _EPISODE_CACHE.pop(k, None)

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

    url = f"https://psapi.nrk.no/radio/catalog/podcast/{sid}/episodes?page=1&pageSize=15"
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


def resolve_podcast_audio_url(raw_url: str) -> str:
    """Følger podkast-redirects (Acast/Podtrac/Libsyn) via SSRF-sikret GET slik at både mpv og OwnTone får direkte lyd-URL."""
    validated = validate_public_stream_url(raw_url)
    opener = urllib.request.build_opener(_SafeRedirectHandler())
    req = urllib.request.Request(
        validated,
        headers={
            "User-Agent": "Midio/2.0 (+SelfHosted HiFi)",
            "Range": "bytes=0-63",
            "Accept": "audio/*, */*;q=0.8",
        },
    )
    try:
        with opener.open(req, timeout=5.0) as resp:
            resp.read(64)
            final_url = str(resp.geturl() or validated).strip()
            return validate_public_stream_url(final_url)
    except Exception:
        return validated


def _parse_itunes_duration(raw_dur: str) -> int:
    val = (raw_dur or "").strip()
    if not val:
        return 0
    if val.isdigit():
        return max(0, int(val))
    parts = val.split(":")
    try:
        if len(parts) == 3:
            return max(0, int(parts[0]) * 3600 + int(parts[1]) * 60 + int(float(parts[2])))
        if len(parts) == 2:
            return max(0, int(parts[0]) * 60 + int(float(parts[1])))
    except ValueError:
        return 0
    return 0


def _repair_truncated_rss(xml_text: str) -> str:
    """Dersom en enorm podkast-RSS (>1,8 MB) ble avkortet etter de nyeste episodene, lukk XML pent etter siste </item>."""
    if "</rss>" in xml_text[-512:].lower():
        return xml_text
    last_item_end = xml_text.rfind("</item>")
    if last_item_end != -1:
        return xml_text[: last_item_end + len("</item>")] + "</channel></rss>"
    return xml_text


def _fetch_rss_episodes(rss_url: str, feed_slug: str) -> list[dict[str, Any]]:
    raw, _ = safe_fetch_bytes(rss_url, timeout=8.0, max_bytes=1_800_000, allow_truncate=True)
    xml_text = raw.decode("utf-8", errors="replace")

    # Strengt XXE- og DTD-vern før XML-parsing
    upper_head = xml_text[:4096].upper()
    if "<!DOCTYPE" in upper_head or "<!ENTITY" in upper_head:
        raise ValidationError("RSS-feeden inneholder ulovlige XML DTD/ENTITY-deklarasjoner.")

    xml_text = _repair_truncated_rss(xml_text)

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValidationError("Kunne ikke tolke podkast RSS-strømmen.") from exc

    results: list[dict[str, Any]] = []
    channel = root.find("channel")
    items = channel.findall("item") if channel is not None else root.findall(".//item")

    for idx, item in enumerate(items[:20]):
        enclosure = item.find("enclosure")
        if enclosure is None:
            continue
        audio_url = str(enclosure.attrib.get("url") or "").strip()
        if not audio_url.startswith(("http://", "https://")):
            continue
        title = (item.findtext("title") or f"Episode {idx + 1}").strip()[:220]
        raw_desc = (
            item.findtext(f"{_ITUNES_NS}subtitle")
            or item.findtext(f"{_ITUNES_NS}summary")
            or item.findtext("description")
            or ""
        )
        desc = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw_desc)).strip()[:240]
        pub = (item.findtext("pubDate") or "").strip()[:16]
        dur = _parse_itunes_duration(item.findtext(f"{_ITUNES_NS}duration") or "")
        guid = (item.findtext("guid") or audio_url).strip()
        uid_slug = slugify_name(guid[-64:])
        results.append({
            "episode_uid": f"rss:{feed_slug}:{uid_slug}",
            "nrk_series_id": "",
            "nrk_episode_id": "",
            "title": title,
            "subtitle": desc,
            "published_at": pub,
            "duration_sec": dur,
            "audio_url": audio_url[:1000],
        })
    return results
