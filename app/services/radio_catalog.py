"""Serverside søk i Radio-Browser (alle land + globalt) og lokal logohåndtering."""

from __future__ import annotations

import json
import re
import urllib.parse
from pathlib import Path
from typing import Any

from werkzeug.utils import secure_filename

from app.validators import (
    HEX_COLOR_RE,
    ValidationError,
    resolve_contained_path,
    safe_fetch_bytes,
    slugify_name,
    validate_public_stream_url,
)
from migrations.seed_norwegian_radio import render_svg_logo

RADIO_BROWSER_ENDPOINT = "https://de1.api.radio-browser.info/json/stations/search"
_ISO_COUNTRY_RE = re.compile(r"^[A-Z]{2}$")

ALLOWED_IMAGE_MIMES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
}


def search_radiobrowser(query: str = "", country_code: str = "NO", limit: int = 30) -> list[dict[str, Any]]:
    """Søker etter radiokanaler i valgt land (ISO-3166 alpha-2) eller globalt ('ALL') på serversiden."""
    safe_limit = max(1, min(60, int(limit)))
    norm_cc = (country_code or "NO").strip().upper()
    if norm_cc != "ALL" and not _ISO_COUNTRY_RE.match(norm_cc):
        norm_cc = "NO"

    params: dict[str, str] = {
        "hidebroken": "true",
        "order": "clickcount",
        "reverse": "true",
        "limit": str(safe_limit),
    }
    if norm_cc != "ALL":
        params["countrycode"] = norm_cc

    cleaned_q = (query or "").strip()[:80]
    if cleaned_q:
        params["name"] = cleaned_q

    url = f"{RADIO_BROWSER_ENDPOINT}?{urllib.parse.urlencode(params)}"
    raw, _ = safe_fetch_bytes(url, timeout=6.5, max_bytes=524_288)
    entries = json.loads(raw.decode("utf-8", errors="replace"))
    if not isinstance(entries, list):
        return []

    results: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for item in entries:
        if not isinstance(item, dict):
            continue
        stream_url = str(item.get("url_resolved") or item.get("url") or "").strip()
        name = str(item.get("name") or "").strip()
        if not name or not stream_url or stream_url in seen_urls:
            continue
        parsed = urllib.parse.urlsplit(stream_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            continue
        seen_urls.add(stream_url)

        tags = str(item.get("tags") or "").strip()
        item_cc = str(item.get("countrycode") or (norm_cc if norm_cc != "ALL" else "NO")).strip().upper()[:2]
        country_name = str(item.get("country") or item_cc or "Radio").strip()
        state = str(item.get("state") or "").strip()
        if norm_cc == "ALL":
            region_label = f"{state}, {item_cc}" if (state and item_cc) else (country_name or item_cc)
        else:
            region_label = state or country_name or norm_cc

        codec = str(item.get("codec") or "AAC").upper()[:16]
        bitrate = int(item.get("bitrate") or 128)
        favicon = str(item.get("favicon") or "").strip()
        results.append({
            "name": name[:150],
            "stream_url": stream_url[:1000],
            "homepage_url": str(item.get("homepage") or "")[:500],
            "country_code": item_cc if _ISO_COUNTRY_RE.match(item_cc) else "NO",
            "region": region_label[:80],
            "subtitle": (tags[:160] if tags else f"Live Radio ({region_label[:50]})"),
            "codec": codec or "MP3",
            "bitrate": max(32, min(320, bitrate)),
            "favicon_url": favicon[:500] if favicon.startswith(("http://", "https://")) else "",
        })
    return results


def search_norwegian_radiobrowser(query: str = "", limit: int = 30) -> list[dict[str, Any]]:
    """Bakoverkompatibelt alias for søk i norske kanaler."""
    return search_radiobrowser(query=query, country_code="NO", limit=limit)


def create_or_cache_station_logo(
    logos_dir: Path,
    slug: str,
    name: str,
    category: str,
    accent_color: str = "#10b981",
    favicon_url: str = "",
) -> str:
    """Laster ned ekstern kanallogo trygt til lokal disk (PNG/JPG/WEBP), eller genererer skarp lokal SVG."""
    logos_dir.mkdir(parents=True, exist_ok=True)
    safe_slug = secure_filename(slugify_name(slug)) or "station"
    color = accent_color if HEX_COLOR_RE.match(accent_color or "") else "#10b981"

    if favicon_url:
        try:
            img_bytes, mime = safe_fetch_bytes(favicon_url, timeout=4.5, max_bytes=600_000)
            ext = ALLOWED_IMAGE_MIMES.get(mime)
            if not ext and len(img_bytes) > 64:
                if img_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
                    ext = ".png"
                elif img_bytes.startswith(b"\xff\xd8\xff"):
                    ext = ".jpg"
                elif img_bytes[:4] == b"RIFF" and img_bytes[8:12] == b"WEBP":
                    ext = ".webp"
            if ext and len(img_bytes) > 64:
                # Verifiser filsignatur (magic bytes) for å hindre forkledd HTML/SVG-XSS
                if (
                    (ext == ".png" and img_bytes.startswith(b"\x89PNG\r\n\x1a\n"))
                    or (ext == ".jpg" and img_bytes.startswith(b"\xff\xd8\xff"))
                    or (ext == ".webp" and img_bytes[:4] == b"RIFF" and img_bytes[8:12] == b"WEBP")
                ):
                    filename = f"{safe_slug}{ext}"
                    dest = resolve_contained_path(logos_dir, filename)
                    dest.write_bytes(img_bytes)
                    return filename
        except ValidationError:
            pass

    words = [w for w in name.upper().split() if w.isalnum() or len(w) >= 2]
    badge_top = {"nrk": "NRK", "riks": "RIKS", "lokal": "LOKAL"}.get(category, "RADIO")
    if len(words) >= 2 and len(words[1]) <= 4:
        badge_main = words[1][:4]
    elif words:
        badge_main = words[0][:4]
    else:
        badge_main = "FM"

    filename = f"{safe_slug}.svg"
    dest = resolve_contained_path(logos_dir, filename)
    dest.write_text(render_svg_logo(badge_top, badge_main, color), encoding="utf-8")
    return filename


def validate_and_prepare_station(
    logos_dir: Path,
    name: str,
    stream_url: str,
    category: str,
    region: str = "Norge",
    subtitle: str = "",
    codec: str = "AAC",
    bitrate: int = 128,
    accent_color: str = "#10b981",
    favicon_url: str = "",
    source: str = "custom",
) -> dict[str, Any]:
    clean_name = (name or "").strip()
    if len(clean_name) < 2 or len(clean_name) > 150:
        raise ValidationError("Kanalnavn må være mellom 2 og 150 tegn.")

    clean_cat = (category or "custom").strip().lower()
    if clean_cat not in {"nrk", "riks", "lokal", "custom"}:
        raise ValidationError("Ugyldig kanalkategori.")

    clean_source = source if source in {"curated", "radiobrowser", "custom"} else "custom"
    validated_url = validate_public_stream_url(stream_url)
    base_slug = slugify_name(clean_name)
    color = accent_color if HEX_COLOR_RE.match(accent_color or "") else "#10b981"

    logo_filename = create_or_cache_station_logo(
        logos_dir=logos_dir,
        slug=base_slug,
        name=clean_name,
        category=clean_cat,
        accent_color=color,
        favicon_url=favicon_url,
    )
    return {
        "slug": base_slug,
        "name": clean_name,
        "subtitle": (subtitle or "").strip()[:190],
        "stream_url": validated_url,
        "category": clean_cat,
        "region": (region or "Norge").strip()[:80],
        "logo_filename": logo_filename,
        "accent_color": color,
        "codec": (codec or "AAC").strip().upper()[:16],
        "bitrate": max(32, min(320, int(bitrate or 128))),
        "source": clean_source,
    }
