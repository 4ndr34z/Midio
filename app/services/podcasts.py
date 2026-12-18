"""Serverside Podkaster: Samlet NRK Radio/Podkast-søk (psapi.nrk.no), Apple Podcasts og RSS (med SSRF- og XXE-vern)."""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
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
_NRK_URL_RE = re.compile(
    r"radio\.nrk\.no/(podkast|serie)/([a-zA-Z0-9_-]{2,80})(?:/(?:sesong/[a-zA-Z0-9_-]+/)?([a-zA-Z0-9_-]{3,90}))?",
    re.IGNORECASE,
)
_ITUNES_NS = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"

_CACHE_LOCK = threading.Lock()
_EPISODE_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_NRK_POPULAR_CACHE: tuple[float, list[dict[str, Any]]] = (0.0, [])
_CACHE_TTL_SEC = 300.0
_MAX_CACHED_FEEDS = 64

# Kuraterte og svært populære NRK-podkaster som alltid gir umiddelbar «Utforsk NRK»-opplevelse
_CURATED_NRK_POPULAR_IDS: tuple[str, ...] = (
    "oppdatert",
    "hele_historien",
    "abels_taarn",
    "berrum_beyer_snakker_om_greier",
    "dagsnytt_atten",
    "trygdekontoret",
    "ekko_-_et_aktuelt_samfunnsprogram",
    "usagt",
    "radiodokumentaren",
    "norsken_svensken_og_dansken",
    "kompass",
    "historiske_kjendiser",
)


def _pick_nrk_image(item: dict[str, Any], target_width: int = 600) -> str:
    for key in ("images_1_1", "squareImage", "images", "image"):
        arr = item.get(key)
        if isinstance(arr, dict):
            arr = arr.get("webImages") or []
        if not isinstance(arr, list) or not arr:
            continue
        best_url = ""
        best_dist = 999999
        for img in arr:
            if not isinstance(img, dict):
                continue
            u = str(img.get("uri") or img.get("url") or "").strip()
            if not u.startswith("https://"):
                continue
            w = int(img.get("width") or img.get("pixelWidth") or 600)
            dist = abs(w - target_width)
            if dist < best_dist:
                best_dist = dist
                best_url = u
        if best_url:
            return best_url[:600]
    return ""


def search_nrk_podcasts(query: str, limit: int = 12) -> dict[str, list[dict[str, Any]]]:
    """Søker i NRK Radio (psapi.nrk.no) etter både podkast-/radioserier og enkelt-episoder (inkl. radio.nrk.no-lenker)."""
    cleaned = (query or "").strip()[:240]
    if len(cleaned) < 2:
        return {"series": [], "episodes": []}

    safe_limit = max(2, min(24, int(limit)))

    # Direkte støtte for innlimte radio.nrk.no/podkast/... eller radio.nrk.no/serie/... lenker
    url_m = _NRK_URL_RE.search(cleaned)
    if url_m:
        kind_raw = url_m.group(1).lower()
        sid = url_m.group(2).lower()
        ep_slug = (url_m.group(3) or "").strip()
        nrk_kind = "series" if kind_raw == "serie" else "podcast"
        series_hit = _lookup_single_nrk_series(sid, nrk_kind)
        eps: list[dict[str, Any]] = []
        if series_hit:
            try:
                fetched = _fetch_nrk_episodes(sid, nrk_kind=series_hit.get("nrk_kind", nrk_kind))
                if ep_slug:
                    matched = [e for e in fetched if e["nrk_episode_id"].lower() == ep_slug.lower()]
                    eps = matched or fetched[:4]
                else:
                    eps = fetched[:5]
                for e in eps:
                    e["series_title"] = series_hit["title"]
                    e["artwork_url"] = series_hit["artwork_url"]
            except Exception:
                eps = []
        return {
            "series": [series_hit] if series_hit else [],
            "episodes": eps,
        }

    params = urllib.parse.urlencode({"q": cleaned, "take": str(safe_limit)})
    url = f"https://psapi.nrk.no/radio/search/search?{params}"
    raw, _ = safe_fetch_bytes(url, timeout=5.5, max_bytes=524_288)
    data = json.loads(raw.decode("utf-8", errors="replace"))
    res_root = data.get("results") if isinstance(data.get("results"), dict) else {}

    series_out: list[dict[str, Any]] = []
    seen_series: set[str] = set()
    raw_series = (res_root.get("series") or {}).get("results") or []
    if isinstance(raw_series, list):
        for item in raw_series:
            if not isinstance(item, dict):
                continue
            item_type = str(item.get("type") or "").strip()
            if item_type == "customSeason":
                continue
            sid = str(item.get("seriesId") or item.get("id") or "").strip().lower()
            if not _SERIES_ID_RE.match(sid) or sid in seen_series:
                continue
            seen_series.add(sid)
            title = str(item.get("title") or sid).strip()[:160]
            desc = " ".join(str(item.get("description") or "NRK Radio").split())[:240]
            nrk_kind = "series" if item_type == "series" else "podcast"
            series_out.append({
                "source": "nrk",
                "nrk_series_id": sid,
                "nrk_kind": nrk_kind,
                "title": title,
                "author": "NRK Radio" if nrk_kind == "series" else "NRK Podkast",
                "genre": "NRK Arkiv / Serie" if nrk_kind == "series" else "NRK Podkast",
                "description": desc,
                "artwork_url": _pick_nrk_image(item, 600),
            })

    episodes_out: list[dict[str, Any]] = []
    seen_eps: set[str] = set()
    raw_eps = (res_root.get("episodes") or {}).get("results") or []
    if isinstance(raw_eps, list):
        for item in raw_eps:
            if not isinstance(item, dict):
                continue
            sid = str(item.get("seriesId") or "").strip().lower()
            eid = str(item.get("episodeId") or item.get("id") or "").strip()
            if not _SERIES_ID_RE.match(sid) or not _EPISODE_ID_RE.match(eid):
                continue
            ep_type = str(item.get("type") or "").strip()
            nrk_kind = "series" if ep_type == "seriesEpisode" else "podcast"
            uid = f"nrk:{sid}:{eid}"
            if uid in seen_eps:
                continue
            seen_eps.add(uid)
            title = str(item.get("title") or eid).strip()[:200]
            series_title = str(item.get("seriesTitle") or sid.replace("_", " ").title()).strip()[:140]
            episodes_out.append({
                "source": "nrk",
                "episode_uid": uid,
                "nrk_series_id": sid,
                "nrk_episode_id": eid,
                "nrk_kind": nrk_kind,
                "title": title,
                "series_title": series_title,
                "subtitle": series_title,
                "duration_sec": max(0, int(item.get("durationInSeconds") or 0)),
                "artwork_url": _pick_nrk_image(item, 600),
            })

    return {"series": series_out[:safe_limit], "episodes": episodes_out[:safe_limit]}


def _lookup_single_nrk_series(series_id: str, preferred_kind: str = "podcast") -> dict[str, Any] | None:
    sid = (series_id or "").strip().lower()
    if not _SERIES_ID_RE.match(sid):
        return None
    kinds = ("podcast", "series") if preferred_kind != "series" else ("series", "podcast")
    for kind in kinds:
        endpoint = f"https://psapi.nrk.no/radio/catalog/{kind}/{sid}"
        try:
            raw, _ = safe_fetch_bytes(endpoint, timeout=4.5, max_bytes=262_144)
            data = json.loads(raw.decode("utf-8", errors="replace"))
            meta = data.get("series") if isinstance(data.get("series"), dict) else data
            titles = meta.get("titles") if isinstance(meta.get("titles"), dict) else {}
            title = str(titles.get("title") or meta.get("title") or sid).strip()[:160]
            desc = " ".join(str(titles.get("subtitle") or meta.get("description") or "NRK").split())[:240]
            return {
                "source": "nrk",
                "nrk_series_id": sid,
                "nrk_kind": kind,
                "title": title,
                "author": "NRK Podkast" if kind == "podcast" else "NRK Radio",
                "genre": "NRK Podkast" if kind == "podcast" else "NRK Serie",
                "description": desc,
                "artwork_url": _pick_nrk_image(meta, 600),
            }
        except Exception:
            continue
    return None


def fetch_popular_nrk_podcasts() -> list[dict[str, Any]]:
    """Returnerer populære NRK-podkaster (mellomlagret i 30 minutter) for hurtig utforskning i Podkast-fanen."""
    global _NRK_POPULAR_CACHE
    now = time.time()
    with _CACHE_LOCK:
        exp, items = _NRK_POPULAR_CACHE
        if exp > now and items:
            return [dict(x) for x in items]

    results: list[dict[str, Any]] = []
    for sid in _CURATED_NRK_POPULAR_IDS:
        hit = _lookup_single_nrk_series(sid, "podcast")
        if hit:
            results.append(hit)
        if len(results) >= 10:
            break

    if results:
        with _CACHE_LOCK:
            _NRK_POPULAR_CACHE = (now + 1800.0, [dict(x) for x in results])
    return results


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
            "source": "apple",
            "apple_id": apple_id_val,
            "title": title[:160],
            "author": author[:120],
            "genre": genre[:60],
            "episode_count": ep_count,
            "rss_url": feed_url[:1000],
            "artwork_url": artwork[:600] if artwork.startswith(("http://", "https://")) else "",
        })
    return results


def fetch_nrk_preview_episodes(
    series_id: str,
    nrk_kind: str = "podcast",
    progress_map: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Henter episoder for en NRK-serie direkte ved forhåndsvisning i søk (uten at man må følge først)."""
    sid = (series_id or "").strip().lower()
    cache_key = f"nrk_preview:{nrk_kind}:{sid}"
    now = time.time()
    with _CACHE_LOCK:
        cached = _EPISODE_CACHE.get(cache_key)
        episodes = [dict(ep) for ep in cached[1]] if (cached and cached[0] > now) else None
    if episodes is None:
        episodes = _fetch_nrk_episodes(sid, nrk_kind=nrk_kind)
        with _CACHE_LOCK:
            _EPISODE_CACHE[cache_key] = (now + _CACHE_TTL_SEC, [dict(ep) for ep in episodes])
    pmap = progress_map or {}
    for ep in episodes:
        prog = pmap.get(ep["episode_uid"])
        ep["position_sec"] = int(prog.get("position_sec") or 0) if prog else 0
        if prog and int(prog.get("duration_sec") or 0) > 0:
            ep["duration_sec"] = int(prog["duration_sec"])
        ep["completed"] = bool(prog.get("completed", False)) if prog else False
    return episodes


def fetch_feed_episodes(feed: dict[str, Any], progress_map: dict[str, dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Henter de nyeste episodene for en podkast (NRK eller Apple/RSS) og fletter inn lagret lytteposisjon."""
    feed_type = str(feed.get("feed_type") or "nrk")
    raw_sid = str(feed.get("nrk_series_id") or "")
    cache_key = f"{feed_type}:{feed.get('id')}:{raw_sid or feed.get('rss_url')}"
    now = time.time()

    with _CACHE_LOCK:
        cached = _EPISODE_CACHE.get(cache_key)
        episodes = [dict(ep) for ep in cached[1]] if (cached and cached[0] > now) else None
    if episodes is None:
        if feed_type == "nrk":
            if raw_sid.startswith("series:"):
                episodes = _fetch_nrk_episodes(raw_sid.split(":", 1)[1], nrk_kind="series")
            else:
                episodes = _fetch_nrk_episodes(raw_sid, nrk_kind="auto")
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


def _parse_iso8601_duration(val: Any) -> int:
    if isinstance(val, (int, float)):
        return max(0, int(val))
    s = str(val or "").strip().upper()
    if not s:
        return 0
    if s.isdigit():
        return int(s)
    m = re.match(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?$", s)
    if not m:
        return 0
    hrs = int(m.group(1) or 0)
    mins = int(m.group(2) or 0)
    secs = int(float(m.group(3) or 0))
    return hrs * 3600 + mins * 60 + secs


def _fetch_nrk_episodes(series_id: str, nrk_kind: str = "auto") -> list[dict[str, Any]]:
    sid = (series_id or "").strip().lower()
    if sid.startswith("series:"):
        sid = sid.split(":", 1)[1].strip()
        nrk_kind = "series"
    if not _SERIES_ID_RE.match(sid):
        raise ValidationError("Ugyldig NRK-podkast-ID.")

    try_kinds = ("series", "podcast") if nrk_kind == "series" else (("podcast", "series") if nrk_kind == "auto" else (nrk_kind, "series"))
    data: dict[str, Any] = {}
    used_kind = "podcast"
    last_err: Exception | None = None

    for k in try_kinds:
        url = f"https://psapi.nrk.no/radio/catalog/{k}/{sid}/episodes?page=1&pageSize=20"
        try:
            raw, _ = safe_fetch_bytes(url, timeout=5.5, max_bytes=655_360)
            data = json.loads(raw.decode("utf-8", errors="replace"))
            used_kind = k
            break
        except Exception as exc:
            last_err = exc
            continue

    if not data:
        raise ValidationError(f"Fant ingen episoder for NRK-serien '{sid}'.") from last_err

    raw_eps = data.get("_embedded", {}).get("episodes", [])
    if not isinstance(raw_eps, list):
        return []

    results: list[dict[str, Any]] = []
    for item in raw_eps:
        if not isinstance(item, dict):
            continue
        ep_id = str(item.get("episodeId") or item.get("prfId") or item.get("id") or "").strip()
        if not _EPISODE_ID_RE.match(ep_id):
            continue
        titles = item.get("titles") if isinstance(item.get("titles"), dict) else {}
        title = str(titles.get("title") or item.get("title") or ep_id).strip()[:220]
        subtitle = str(titles.get("subtitle") or item.get("shortDescription") or "").strip()[:280]
        pub_date = str(item.get("date") or item.get("releaseDateOnDemand") or "")[:10]
        dur = max(0, int(item.get("durationInSeconds") or 0)) or _parse_iso8601_duration(item.get("duration"))
        results.append({
            "episode_uid": f"nrk:{sid}:{ep_id}",
            "nrk_series_id": sid,
            "nrk_episode_id": ep_id,
            "nrk_kind": used_kind,
            "title": title,
            "subtitle": subtitle,
            "published_at": pub_date,
            "duration_sec": dur,
            "audio_url": "",
        })
    return results


def resolve_nrk_episode_audio_url(series_id: str, episode_id: str, nrk_kind: str = "auto") -> str:
    sid = (series_id or "").strip().lower()
    if sid.startswith("series:"):
        sid = sid.split(":", 1)[1].strip()
        nrk_kind = "series"
    eid = (episode_id or "").strip()
    if not _SERIES_ID_RE.match(sid) or not _EPISODE_ID_RE.match(eid):
        raise ValidationError("Ugyldig NRK episode-identifikator.")

    # Støtt både podkast-manifest (MP3) og radioprogram-manifest (AAC HLS) automatisk
    if nrk_kind == "series" or (nrk_kind == "auto" and not eid.startswith("l_")):
        manifest_urls = (
            f"https://psapi.nrk.no/playback/manifest/program/{eid}",
            f"https://psapi.nrk.no/playback/manifest/podcast/{sid}/{eid}",
        )
    else:
        manifest_urls = (
            f"https://psapi.nrk.no/playback/manifest/podcast/{sid}/{eid}",
            f"https://psapi.nrk.no/playback/manifest/program/{eid}",
        )

    for url in manifest_urls:
        try:
            raw, _ = safe_fetch_bytes(url, timeout=5.0, max_bytes=262_144)
            data = json.loads(raw.decode("utf-8", errors="replace"))
            assets = data.get("playable", {}).get("assets", [])
            if isinstance(assets, list):
                for asset in assets:
                    if isinstance(asset, dict) and asset.get("url"):
                        return validate_public_stream_url(str(asset["url"]))
        except (ValidationError, urllib.error.URLError, ValueError):
            continue

    raise ValidationError("Fant ingen spillbar lydfil for valgt NRK-episode.")


def resolve_podcast_audio_url(raw_url: str) -> str:
    """Følger podkast-redirects (Acast/Podtrac/Libsyn) via SSRF-sikret GET slik at både mpv og OwnTone får direkte lyd-URL."""
    validated = validate_public_stream_url(raw_url)
    opener = urllib.request.build_opener(_SafeRedirectHandler())
    req = urllib.request.Request(
        validated,
        headers={
            "User-Agent": "Midio/2.5 (+SelfHosted HiFi)",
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
