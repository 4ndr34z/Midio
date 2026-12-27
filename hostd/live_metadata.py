"""Sanntids metadata- og albumcover-motor for nettradio og mediekilder (100 % stdlib, Zero-Trust).

Deles mellom midio-hostd (HDMI «Spiller nå»-skjerm på verten) og midio-web (Flask/nettleser i Docker)
uten Flask-avhengigheter. Henter aktiv låt (artist, tittel, album, program) og høyoppløselig albumcover
(600x600) fra NRK PSAPI, Bauer Media (Radio Norge / Radio Rock / Vinyl / NRJ / Topp 40), BBC Sounds,
KEXP og universelle ICY-strømmer, samt slår opp albumcover via Apple iTunes / Deezer og mellomlagrer
binærbilder i delt RAM (/run/midio/artwork/live med fallback til /tmp/midio_live_art).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import ipaddress
import json
import os
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

_FALLBACK_ART_DIR = Path("/tmp/midio_live_art")


def _resolve_default_live_art_dir() -> Path:
    run_dir = Path(os.environ.get("MIDIO_RUN_DIR", "/run/midio"))
    shared_dir = run_dir / "artwork" / "live"
    try:
        shared_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(run_dir / "artwork", 0o777)
        except OSError:
            pass
        try:
            os.chmod(shared_dir, 0o777)
        except OSError:
            pass
        probe = shared_dir / f".probe_{os.getpid()}"
        probe.write_bytes(b"ok")
        probe.unlink(missing_ok=True)
        return shared_dir
    except OSError:
        try:
            _FALLBACK_ART_DIR.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        return _FALLBACK_ART_DIR


LIVE_ART_DIR = _resolve_default_live_art_dir()
_MAX_CACHED_IMAGES = 45

_NRK_CHANNEL_RE = re.compile(r"^[a-z0-9_]{2,40}$")
_NRK_PROGRAM_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,32}$")
_ART_ID_RE = re.compile(r"^[a-f0-9]{24}$")

_LOCK = threading.Lock()
_PROVIDER_CACHE: dict[str, tuple[float, dict[str, str]]] = {}
_NRK_PROG_CACHE: dict[str, tuple[float, dict[str, str]]] = {}
_TRACK_LOOKUP_CACHE: dict[str, tuple[float, dict[str, str]]] = {}
_NEG_ART_CACHE: dict[str, float] = {}

_PROVIDER_TTL_SEC = 10.0
_NRK_PROG_TTL_SEC = 600.0
_TRACK_LOOKUP_TTL_SEC = 3600.0
_NEG_ART_TTL_SEC = 25.0


def _prune_ttl_dict_locked(cache: dict[str, tuple[float, Any]], now: float, max_entries: int) -> None:
    if len(cache) <= max_entries:
        return
    expired = [k for k, (exp, _) in cache.items() if exp <= now]
    for k in expired:
        cache.pop(k, None)
    if len(cache) > max_entries:
        oldest = sorted(cache.items(), key=lambda kv: kv[1][0])[: len(cache) - max_entries]
        for k, _ in oldest:
            cache.pop(k, None)


def _prune_neg_cache_locked(now: float, max_entries: int = 256) -> None:
    if len(_NEG_ART_CACHE) <= max_entries:
        return
    expired = [k for k, exp in _NEG_ART_CACHE.items() if exp <= now]
    for k in expired:
        _NEG_ART_CACHE.pop(k, None)
    if len(_NEG_ART_CACHE) > max_entries:
        oldest = sorted(_NEG_ART_CACHE.items(), key=lambda kv: kv[1])[: len(_NEG_ART_CACHE) - max_entries]
        for k, _ in oldest:
            _NEG_ART_CACHE.pop(k, None)

# Automatisk gjenkjenning av Bauer Media Norge-stasjoner (RadioPlay / PlanetRadio)
_BAUER_PATTERNS: tuple[tuple[str, str], ...] = (
    ("radionorge_no", "rno"),
    ("radio-norge", "rno"),
    ("radiorock_no", "rro"),
    ("radio-rock", "rro"),
    ("vinyl_no", "vin"),
    ("radio-vinyl", "vin"),
    ("nrj.p4groupaudio", "nrn"),
    ("nrj_no", "nrn"),
    ("nrj-norge", "nrn"),
    ("topp40_no", "top"),
    ("topp-40", "top"),
    ("p247kos", "kos"),
    ("p24-7-kos", "kos"),
    ("p247mix", "ptf"),
    ("p24-7-mix", "ptf"),
    ("kiss_no", "kis"),
)

# Automatisk gjenkjenning av BBC Sounds-kanaler
_BBC_SERVICES: tuple[str, ...] = (
    "bbc_radio_one",
    "bbc_1xtra",
    "bbc_radio_two",
    "bbc_radio_three",
    "bbc_radio_fourfm",
    "bbc_radio_five_live",
    "bbc_6music",
    "bbc_world_service",
    "bbc_asian_network",
)

_IGNORED_TITLES_LOWER = {
    "kobler til strøm...",
    "connecting to stream...",
    "spiller direkte",
    "playing live",
    "unknown",
    "unknown artist",
    "stream",
    "live",
    "-",
}


class _SsrfError(ValueError):
    """Kastes ved ugyldig eller intern URL (Zero-Trust SSRF-vern)."""


def _validate_public_url(raw_url: str) -> str:
    url = (raw_url or "").strip()
    if not url or len(url) > 2048:
        raise _SsrfError("Ugyldig URL-lengde")
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in {"http", "https"}:
        raise _SsrfError("Kun http/https tillatt")
    if parsed.username or parsed.password or not parsed.hostname:
        raise _SsrfError("Ugyldig vertsnavn eller legitimasjon i URL")
    host = parsed.hostname.lower()
    if host in {"localhost", "midio.local"} or host.endswith(".local"):
        raise _SsrfError("Lokal adresse blokkert")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise _SsrfError("DNS-oppslag feilet") from exc
    if not infos:
        raise _SsrfError("Ingen IP-adresser")
    for info in infos:
        ip_obj = ipaddress.ip_address(info[4][0])
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        ):
            raise _SsrfError("Privat/reservert IP blokkert")
    return url


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        abs_url = urllib.parse.urljoin(req.full_url, newurl)
        _validate_public_url(abs_url)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_SHARED_PUBLIC_SSL_CTX = ssl.create_default_context()
_SHARED_SAFE_OPENER = urllib.request.build_opener(
    _SafeRedirectHandler(),
    urllib.request.HTTPSHandler(context=_SHARED_PUBLIC_SSL_CTX),
)


def _safe_fetch_bytes(url: str, timeout: float = 2.4, max_bytes: int = 262_144) -> tuple[bytes, str]:
    validated = _validate_public_url(url)
    req = urllib.request.Request(
        validated,
        headers={
            "User-Agent": "Midio/2.0 (+SelfHosted HiFi)",
            "Accept": "application/json, image/*;q=0.9, */*;q=0.5",
        },
    )
    try:
        with _SHARED_SAFE_OPENER.open(req, timeout=timeout) as resp:
            ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            data = resp.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise _SsrfError("Svar over maksgrense")
            return data, ctype
    except urllib.error.URLError as exc:
        raise _SsrfError("Nettverksfeil") from exc


def detect_image_mime(raw: bytes) -> str:
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return ""


def get_live_art_search_dirs() -> tuple[Path, ...]:
    """Returnerer søkekataloger for mellomlagrede albumbilder (delt /run/midio først, deretter /tmp)."""
    run_shared = Path(os.environ.get("MIDIO_RUN_DIR", "/run/midio")) / "artwork" / "live"
    dirs: list[Path] = []
    for cand in (LIVE_ART_DIR, run_shared, _FALLBACK_ART_DIR):
        if cand not in dirs:
            dirs.append(cand)
    return tuple(dirs)


def resolve_live_art_file(art_id_or_url: str) -> Path | None:
    """Finner lokal bildefil på disk for en /artwork/live/<id> URL eller 24-tegns hex-ID."""
    raw = (art_id_or_url or "").strip()
    if raw.startswith("/artwork/live/"):
        raw = raw[len("/artwork/live/") :].split("?", 1)[0]
    clean_id = raw.lower()
    if not _ART_ID_RE.match(clean_id):
        return None
    for base_dir in get_live_art_search_dirs():
        cand = base_dir / f"{clean_id}.bin"
        if cand.is_file():
            return cand
    return None


def _cache_artwork_from_url(image_url: str, cache_seed: str = "") -> str:
    """Laster ned og validerer bilde serverside til LIVE_ART_DIR og returnerer lokal /artwork/live/<id>-sti."""
    clean_url = (image_url or "").strip()
    if not clean_url or not clean_url.startswith(("https://", "http://")):
        return ""

    seed = (cache_seed or clean_url).strip()
    art_id = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24]
    if not _ART_ID_RE.match(art_id):
        return ""

    existing = resolve_live_art_file(art_id)
    if existing is not None:
        try:
            os.utime(existing, None)
        except OSError:
            pass
        return f"/artwork/live/{art_id}"

    now = time.time()
    with _LOCK:
        neg_until = _NEG_ART_CACHE.get(art_id, 0.0)
        if neg_until > now:
            return ""

    target_dir = LIVE_ART_DIR
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        target_dir = _FALLBACK_ART_DIR
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            return ""

    target = target_dir / f"{art_id}.bin"
    try:
        raw, _ = _safe_fetch_bytes(clean_url, timeout=4.0, max_bytes=1_572_864)
        if len(raw) < 128 or not detect_image_mime(raw):
            raise ValueError("Ugyldig bildeformat")
        tmp_path = target_dir / f".{art_id}.{os.getpid()}.{threading.get_ident()}.tmp"
        tmp_path.write_bytes(raw)
        try:
            os.chmod(tmp_path, 0o644)
        except OSError:
            pass
        os.replace(tmp_path, target)
        _prune_live_art_cache(target_dir)
        return f"/artwork/live/{art_id}"
    except (_SsrfError, ValueError, OSError):
        with _LOCK:
            _NEG_ART_CACHE[art_id] = now + _NEG_ART_TTL_SEC
            _prune_neg_cache_locked(now)
        return ""


def _prune_live_art_cache(cache_dir: Path) -> None:
    try:
        files = [p for p in cache_dir.glob("*.bin") if p.is_file()]
        if len(files) <= _MAX_CACHED_IMAGES:
            return
        files.sort(key=lambda p: p.stat().st_mtime)
        for old in files[: len(files) - _MAX_CACHED_IMAGES]:
            try:
                old.unlink()
            except OSError:
                pass
    except OSError:
        pass


def _norm_tokens(text: str) -> set[str]:
    cleaned = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", (text or "").lower())
    cleaned = re.sub(r"\b(feat|ft|featuring|with|remaster|remastered|edit|radio|mix|version)\b", " ", cleaned)
    words = re.findall(r"[a-z0-9æøåäöüß]{2,}", cleaned)
    return set(words)


def _tokens_match(a: str, b: str) -> bool:
    ta = _norm_tokens(a)
    tb = _norm_tokens(b)
    if not ta or not tb:
        la = re.sub(r"\W+", "", (a or "").lower())
        lb = re.sub(r"\W+", "", (b or "").lower())
        return bool(la and lb and (la in lb or lb in la))
    return bool(ta & tb)


def lookup_song_artwork_and_album(artist: str, title: str) -> dict[str, str]:
    """Slår opp offisielt 600x600 albumcover og albumnavn via Apple iTunes med Deezer som reserve."""
    art_clean = (artist or "").strip()
    tit_clean = (title or "").strip()
    if not art_clean or not tit_clean:
        return {}

    cache_key = f"{art_clean.lower()}::{tit_clean.lower()}"
    now = time.time()
    with _LOCK:
        cached = _TRACK_LOOKUP_CACHE.get(cache_key)
        if cached and cached[0] > now:
            return dict(cached[1])

    found: dict[str, str] = {}

    # 1. Apple iTunes Search API (gir 600x600 høyoppløselig albumcover + albumnavn)
    query = urllib.parse.quote(f"{art_clean} {tit_clean}"[:120])
    itunes_url = f"https://itunes.apple.com/search?term={query}&media=music&entity=song&limit=5"
    try:
        raw, _ = _safe_fetch_bytes(itunes_url, timeout=2.2, max_bytes=131_072)
        payload = json.loads(raw.decode("utf-8", errors="replace"))
        results = payload.get("results") if isinstance(payload, dict) else None
        if isinstance(results, list):
            for item in results:
                if not isinstance(item, dict):
                    continue
                r_artist = str(item.get("artistName") or "").strip()
                r_track = str(item.get("trackName") or "").strip()
                r_album = str(item.get("collectionName") or "").strip()
                r_art = str(item.get("artworkUrl100") or "").strip()
                if not r_art:
                    continue
                direct_ok = _tokens_match(art_clean, r_artist) and _tokens_match(tit_clean, r_track)
                swapped_ok = (not direct_ok) and _tokens_match(art_clean, r_track) and _tokens_match(tit_clean, r_artist)
                if direct_ok or swapped_ok:
                    hi_res = re.sub(r"/\d+x\d+bb\.", "/600x600bb.", r_art)
                    found = {
                        "image_url": hi_res,
                        "album": r_album,
                        "canonical_artist": r_artist if swapped_ok else art_clean,
                        "canonical_title": r_track if swapped_ok else tit_clean,
                    }
                    break
    except (_SsrfError, ValueError, OSError):
        pass

    # 2. Deezer Public Search API (reserve hvis sporet ikke finnes på iTunes)
    if not found:
        dz_q = urllib.parse.quote(f"{art_clean} {tit_clean}"[:120])
        dz_url = f"https://api.deezer.com/search?q={dz_q}&limit=4"
        try:
            raw, _ = _safe_fetch_bytes(dz_url, timeout=2.0, max_bytes=131_072)
            payload = json.loads(raw.decode("utf-8", errors="replace"))
            items = payload.get("data") if isinstance(payload, dict) else None
            if isinstance(items, list):
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    r_artist = str((item.get("artist") or {}).get("name") or "").strip()
                    r_track = str(item.get("title") or "").strip()
                    album_obj = item.get("album") if isinstance(item.get("album"), dict) else {}
                    r_album = str(album_obj.get("title") or "").strip()
                    r_art = str(album_obj.get("cover_big") or album_obj.get("cover_medium") or "").strip()
                    if not r_art:
                        continue
                    direct_ok = _tokens_match(art_clean, r_artist) and _tokens_match(tit_clean, r_track)
                    swapped_ok = (not direct_ok) and _tokens_match(art_clean, r_track) and _tokens_match(tit_clean, r_artist)
                    if direct_ok or swapped_ok:
                        found = {
                            "image_url": r_art,
                            "album": r_album,
                            "canonical_artist": r_artist if swapped_ok else art_clean,
                            "canonical_title": r_track if swapped_ok else tit_clean,
                        }
                        break
        except (_SsrfError, ValueError, OSError):
            pass

    ttl = _TRACK_LOOKUP_TTL_SEC if found else _NEG_ART_TTL_SEC
    with _LOCK:
        _TRACK_LOOKUP_CACHE[cache_key] = (now + ttl, found)
        _prune_ttl_dict_locked(_TRACK_LOOKUP_CACHE, now, 300)
    return dict(found)


def _get_nrk_program_details(program_id: str) -> dict[str, str]:
    pid = (program_id or "").strip()
    if not pid or not _NRK_PROGRAM_ID_RE.match(pid):
        return {}
    now = time.time()
    with _LOCK:
        cached = _NRK_PROG_CACHE.get(pid)
        if cached and cached[0] > now:
            return dict(cached[1])

    info: dict[str, str] = {}
    try:
        raw, _ = _safe_fetch_bytes(f"https://psapi.nrk.no/programs/{pid}", timeout=2.2, max_bytes=262_144)
        data = json.loads(raw.decode("utf-8", errors="replace"))
        if isinstance(data, dict):
            title = str(data.get("seriesTitle") or data.get("title") or "").strip()
            desc = str(data.get("shortDescription") or data.get("seriesDescription") or "").strip()
            best_img = ""
            best_w = 0
            img_obj = data.get("image")
            web_imgs = img_obj.get("webImages") if isinstance(img_obj, dict) else None
            if isinstance(web_imgs, list):
                for wi in web_imgs:
                    if not isinstance(wi, dict):
                        continue
                    u = str(wi.get("imageUrl") or "").strip()
                    w = int(wi.get("pixelWidth") or 0)
                    if u and (best_w == 0 or (w <= 960 and w > best_w)):
                        best_img = u
                        best_w = w
            info = {
                "program_title": title,
                "program_description": desc[:200],
                "program_image_url": best_img,
            }
    except (_SsrfError, ValueError, OSError):
        info = {}

    with _LOCK:
        _NRK_PROG_CACHE[pid] = (now + _NRK_PROG_TTL_SEC, info)
        _prune_ttl_dict_locked(_NRK_PROG_CACHE, now, 120)
    return dict(info)


def fetch_nrk_live_metadata(nrk_channel_id: str) -> dict[str, str]:
    ch = (nrk_channel_id or "").strip().lower()
    if not ch or not _NRK_CHANNEL_RE.match(ch):
        return {}

    cache_key = f"nrk::{ch}"
    now = time.time()
    with _LOCK:
        cached = _PROVIDER_CACHE.get(cache_key)
        if cached and cached[0] > now:
            return dict(cached[1])

    result: dict[str, str] = {}
    try:
        raw, _ = _safe_fetch_bytes(
            f"https://psapi.nrk.no/channels/{ch}/liveelements",
            timeout=2.4,
            max_bytes=262_144,
        )
        items: Any = json.loads(raw.decode("utf-8", errors="replace"))
        if isinstance(items, list) and items:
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
            if isinstance(chosen, dict):
                elem_type = str(chosen.get("type") or "").strip()
                elem_title = str(chosen.get("title") or "").strip()
                elem_desc = str(chosen.get("description") or "").strip()
                prog_title = str(chosen.get("programTitle") or "").strip()
                prog_id = str(chosen.get("programId") or "").strip()
                img_url = str(chosen.get("imageUrl") or "").strip()
                is_present = present_elem is not None

                prog_details = _get_nrk_program_details(prog_id) if prog_id else {}
                if not prog_title:
                    prog_title = prog_details.get("program_title", "")
                prog_desc = prog_details.get("program_description", "")
                prog_img = prog_details.get("program_image_url", "")

                if is_present and elem_type.lower() == "music" and elem_title:
                    result = {
                        "song_title": elem_title,
                        "song_artist": elem_desc,
                        "program_title": prog_title,
                        "program_description": prog_desc,
                        "image_url": img_url or prog_img,
                    }
                else:
                    display_prog = prog_title or elem_title
                    seg_desc = elem_title if (is_present and elem_title and elem_title != display_prog) else prog_desc
                    result = {
                        "song_title": "",
                        "song_artist": "",
                        "program_title": display_prog,
                        "program_description": seg_desc or prog_desc,
                        "image_url": img_url or prog_img,
                    }
    except (_SsrfError, ValueError, OSError):
        result = {}

    with _LOCK:
        _PROVIDER_CACHE[cache_key] = (now + _PROVIDER_TTL_SEC, result)
        _prune_ttl_dict_locked(_PROVIDER_CACHE, now, 80)
    return dict(result)


def _detect_bauer_code(slug: str, stream_url: str) -> str:
    hay = f"{slug} {stream_url}".lower()
    for needle, code in _BAUER_PATTERNS:
        if needle in hay:
            return code
    return ""


def _fetch_bauer_live_metadata(station_code: str) -> dict[str, str]:
    cache_key = f"bauer::{station_code}"
    now = time.time()
    with _LOCK:
        cached = _PROVIDER_CACHE.get(cache_key)
        if cached and cached[0] > now:
            return dict(cached[1])

    result: dict[str, str] = {}
    try:
        raw, _ = _safe_fetch_bytes(
            f"https://listenapi.planetradio.co.uk/api9.2/initweb/{station_code}",
            timeout=2.3,
            max_bytes=262_144,
        )
        data = json.loads(raw.decode("utf-8", errors="replace"))
        if isinstance(data, dict):
            np = data.get("stationNowPlaying") if isinstance(data.get("stationNowPlaying"), dict) else {}
            oa = data.get("stationOnAir") if isinstance(data.get("stationOnAir"), dict) else {}
            artist = str(np.get("nowPlayingArtist") or "").strip()
            track = str(np.get("nowPlayingTrack") or "").strip()
            img = str(np.get("nowPlayingImage") or "").strip()
            show = str(oa.get("episodeTitle") or "").strip()
            show_desc = str(oa.get("episodeDescription") or "").strip()[:180]
            show_img = str(oa.get("episodeImage") or "").strip()

            # Enkelte Bauer-kanaler (bl.a. Radio Norge & Topp 40) oppdaterer kun stationPlayHistory[0]
            if not (artist and track):
                hist = data.get("stationPlayHistory")
                if isinstance(hist, list) and hist and isinstance(hist[0], dict):
                    h0 = hist[0]
                    h_art = str(h0.get("nowPlayingArtist") or "").strip()
                    h_trk = str(h0.get("nowPlayingTrack") or "").strip()
                    h_time = str(h0.get("nowPlayingTime") or "").strip()
                    h_dur = max(180, int(h0.get("nowPlayingDuration") or 210))
                    if h_art and h_trk and h_time:
                        try:
                            oslo_tz = ZoneInfo("Europe/Oslo")
                            started_dt = dt.datetime.strptime(h_time, "%Y-%m-%d %H:%M:%S").replace(tzinfo=oslo_tz)
                            elapsed = (dt.datetime.now(oslo_tz) - started_dt).total_seconds()
                            if -30.0 <= elapsed <= (h_dur + 85.0):
                                artist = h_art
                                track = h_trk
                                img = str(h0.get("nowPlayingImage") or "").strip()
                        except Exception:
                            pass

            result = {
                "song_artist": artist,
                "song_title": track,
                "program_title": show,
                "program_description": show_desc,
                "image_url": img or show_img,
            }
    except (_SsrfError, ValueError, OSError):
        result = {}

    with _LOCK:
        _PROVIDER_CACHE[cache_key] = (now + _PROVIDER_TTL_SEC, result)
        _prune_ttl_dict_locked(_PROVIDER_CACHE, now, 80)
    return dict(result)


def _detect_bbc_service(slug: str, stream_url: str) -> str:
    hay = f"{slug} {stream_url}".lower()
    for svc in _BBC_SERVICES:
        if svc in hay:
            return svc
    return ""


def _fetch_bbc_live_metadata(service_id: str) -> dict[str, str]:
    cache_key = f"bbc::{service_id}"
    now = time.time()
    with _LOCK:
        cached = _PROVIDER_CACHE.get(cache_key)
        if cached and cached[0] > now:
            return dict(cached[1])

    result: dict[str, str] = {}
    try:
        raw, _ = _safe_fetch_bytes(
            f"https://rms.api.bbc.co.uk/v2/services/{service_id}/segments/latest?limit=1",
            timeout=2.3,
            max_bytes=131_072,
        )
        data = json.loads(raw.decode("utf-8", errors="replace"))
        items = data.get("data") if isinstance(data, dict) else None
        if isinstance(items, list) and items and isinstance(items[0], dict):
            seg = items[0]
            offset = seg.get("offset") if isinstance(seg.get("offset"), dict) else {}
            if offset.get("now_playing") is not False:
                titles = seg.get("titles") if isinstance(seg.get("titles"), dict) else {}
                artist = str(titles.get("primary") or "").strip()
                track = str(titles.get("secondary") or "").strip()
                album = str(titles.get("tertiary") or "").strip()
                img = str(seg.get("image_url") or "").replace("{recipe}", "512x512").strip()
                if artist and track:
                    result = {
                        "song_artist": artist,
                        "song_title": track,
                        "song_album": album,
                        "program_title": "",
                        "image_url": img,
                    }
    except (_SsrfError, ValueError, OSError):
        result = {}

    with _LOCK:
        _PROVIDER_CACHE[cache_key] = (now + _PROVIDER_TTL_SEC, result)
        _prune_ttl_dict_locked(_PROVIDER_CACHE, now, 80)
    return dict(result)


def _fetch_kexp_live_metadata() -> dict[str, str]:
    cache_key = "kexp::live"
    now = time.time()
    with _LOCK:
        cached = _PROVIDER_CACHE.get(cache_key)
        if cached and cached[0] > now:
            return dict(cached[1])

    result: dict[str, str] = {}
    try:
        raw, _ = _safe_fetch_bytes("https://api.kexp.org/v2/plays/?limit=1", timeout=2.3, max_bytes=131_072)
        data = json.loads(raw.decode("utf-8", errors="replace"))
        items = data.get("results") if isinstance(data, dict) else None
        if isinstance(items, list) and items and isinstance(items[0], dict):
            r0 = items[0]
            artist = str(r0.get("artist") or "").strip()
            song = str(r0.get("song") or "").strip()
            album = str(r0.get("album") or "").strip()
            img = str(r0.get("image_uri") or r0.get("thumbnail_uri") or "").strip()
            if artist and song:
                result = {
                    "song_artist": artist,
                    "song_title": song,
                    "song_album": album,
                    "program_title": "KEXP Live",
                    "image_url": img,
                }
    except (_SsrfError, ValueError, OSError):
        result = {}

    with _LOCK:
        _PROVIDER_CACHE[cache_key] = (now + _PROVIDER_TTL_SEC, result)
        _prune_ttl_dict_locked(_PROVIDER_CACHE, now, 80)
    return dict(result)


def parse_icy_artist_title(raw_icy: str, station_name: str = "", station_subtitle: str = "") -> tuple[str, str]:
    """Splitter en rå ICY StreamTitle-streng i (artist, title)."""
    text = (raw_icy or "").strip()
    if not text or len(text) < 2:
        return "", ""
    low = text.lower()
    if low in _IGNORED_TITLES_LOWER or low.startswith(("http://", "https://")):
        return "", ""
    if station_name and low == station_name.strip().lower():
        return "", ""
    if station_subtitle and low == station_subtitle.strip().lower():
        return "", ""
    if "adw_ad" in low or "preroll" in low:
        return "", ""

    text = re.sub(r"^(?:now playing|on air|spiller nå)\s*:\s*", "", text, flags=re.I).strip()
    if station_name and f" | {station_name.lower()}" in text.lower():
        idx = text.lower().rfind(f" | {station_name.lower()}")
        text = text[:idx].strip()

    for sep in (" - ", " – ", " — ", " / ", " ~ "):
        if sep in text:
            left, right = text.split(sep, 1)
            left_c = left.strip(" \"'")
            right_c = right.strip(" \"'")
            if left_c and right_c:
                if station_name and left_c.lower() == station_name.strip().lower():
                    return "", right_c
                return left_c, right_c

    return "", text


def _detect_nrk_channel_from_station(station: dict[str, Any]) -> str:
    explicit = str(station.get("nrk_channel_id") or "").strip().lower()
    if explicit and _NRK_CHANNEL_RE.match(explicit):
        return explicit
    stream_url = str(station.get("stream_url") or "").lower()
    m = re.search(r"nrk_radio_([a-z0-9_]+?)_(?:aac|mp3)", stream_url)
    if m and _NRK_CHANNEL_RE.match(m.group(1)):
        return m.group(1)
    return ""


def enrich_live_playback_metadata(status: dict[str, Any]) -> None:
    """Beriker status['track'] med sanntids låtmetadata (artist, tittel, album, program og lokalt albumcover)."""
    if not status.get("playing"):
        return

    source = str(status.get("source") or "")
    track = status.get("track")
    if not isinstance(track, dict):
        return

    # Legg på fil-tidsstempel på airplay_cover.bin slik at klienten alltid oppdaterer coveret ved låtbytte
    if track.get("artwork_file"):
        art_bin = Path(os.environ.get("MIDIO_RUN_DIR", "/run/midio")) / "artwork" / "airplay_cover.bin"
        try:
            st_stat = art_bin.stat()
            base_tok = str(track["artwork_file"]).split("&m=")[0]
            track["artwork_file"] = f"{base_tok}&m={st_stat.st_mtime_ns}_{st_stat.st_size}"
        except OSError:
            pass

    # 1. Lokalt bibliotek / Vinyl-ID / CD / NAS / Bluetooth / Spotify / AirPlay -> hent albumcover via iTunes/Deezer hvis ikke allerede satt
    if source in {"library", "line_in", "cd", "nas", "dab_fm", "bluetooth", "spotify", "airplay"} and not track.get("artwork_file") and not track.get("live_artwork_url"):
        ext_artist = str(track.get("artist") or "").strip()
        ext_title = str(track.get("title") or "").strip()
        if ext_artist and ext_title and ext_artist.lower() not in {
            "lokalt bibliotek",
            "bluetooth",
            "bluetooth audio",
            "spotify",
            "spotify connect",
            "airplay 2",
            "usb audio in",
            "platespiller / line-in",
            "lyd-cd",
            "dab+ / fm",
        }:
            lk = lookup_song_artwork_and_album(ext_artist, ext_title)
            if lk.get("image_url"):
                local_art = _cache_artwork_from_url(lk["image_url"], f"song::{ext_artist.lower()}::{ext_title.lower()}")
                if local_art:
                    track["live_artwork_url"] = local_art
                if lk.get("album") and not track.get("album"):
                    track["album"] = lk["album"]
        return

    if source not in {"radio", "alarm"} or status.get("alarm_fallback_active"):
        return

    station = status.get("station")
    if not isinstance(station, dict):
        return

    slug = str(station.get("slug") or "").strip().lower()
    st_name = str(station.get("name") or "").strip()
    st_sub = str(station.get("subtitle") or "").strip()
    stream_url = str(station.get("stream_url") or "").strip()

    song_artist = ""
    song_title = ""
    song_album = ""
    program_title = ""
    program_desc = ""
    provider_img_url = ""

    # A. Kringkaster-spesifikke sanntids-API-er (NRK, Bauer Norge, BBC, KEXP)
    nrk_ch = _detect_nrk_channel_from_station(station)
    bauer_code = _detect_bauer_code(slug, stream_url) if not nrk_ch else ""
    bbc_svc = _detect_bbc_service(slug, stream_url) if not (nrk_ch or bauer_code) else ""
    is_kexp = (not (nrk_ch or bauer_code or bbc_svc)) and ("kexp" in slug or "kexp" in stream_url.lower())

    meta: dict[str, str] = {}
    if nrk_ch:
        meta = fetch_nrk_live_metadata(nrk_ch)
    elif bauer_code:
        meta = _fetch_bauer_live_metadata(bauer_code)
    elif bbc_svc:
        meta = _fetch_bbc_live_metadata(bbc_svc)
    elif is_kexp:
        meta = _fetch_kexp_live_metadata()

    if meta:
        song_artist = meta.get("song_artist", "")
        song_title = meta.get("song_title", "")
        song_album = meta.get("song_album", "")
        program_title = meta.get("program_title", "")
        program_desc = meta.get("program_description", "")
        provider_img_url = meta.get("image_url", "")

    # B. Universell ICY StreamTitle-parsing (for P4, SomaFM, Classic FM, lokalradio, Radio-Browser m.fl.)
    icy_raw = str(track.get("icy_raw") or "").strip()
    if not icy_raw:
        cur_t = str(track.get("title") or "").strip()
        if cur_t and cur_t not in {st_sub, st_name, "Kobler til strøm..."}:
            icy_raw = cur_t
    icy_art = str(track.get("icy_art_url") or "").strip()

    if not (song_artist and song_title) and icy_raw and not nrk_ch:
        p_artist, p_title = parse_icy_artist_title(icy_raw, st_name, st_sub)
        if p_artist and p_title:
            song_artist = p_artist
            song_title = p_title
        elif p_title and not program_title:
            program_title = p_title

    # C. Oppslag av høyoppløselig albumcover (600x600) når en låt spilles
    resolved_art_path = ""
    if song_artist and song_title:
        lk = lookup_song_artwork_and_album(song_artist, song_title)
        if lk.get("canonical_artist"):
            song_artist = lk["canonical_artist"]
        if lk.get("canonical_title"):
            song_title = lk["canonical_title"]
        if lk.get("album") and not song_album:
            song_album = lk["album"]
        if lk.get("image_url"):
            resolved_art_path = _cache_artwork_from_url(
                lk["image_url"],
                f"song::{song_artist.lower()}::{song_title.lower()}",
            )

    # D. Reserve-bilde fra kringkaster (f.eks. NRK låt-/programbilde, BBC ichef, Bauer, KEXP eller ICY StreamUrl)
    if not resolved_art_path:
        fallback_img = provider_img_url
        if not fallback_img and icy_art.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
            fallback_img = icy_art
        if fallback_img:
            resolved_art_path = _cache_artwork_from_url(fallback_img, f"prov::{fallback_img}")

    track["song_artist"] = song_artist
    track["song_title"] = song_title
    track["song_album"] = song_album
    track["program_title"] = program_title
    track["live_artwork_url"] = resolved_art_path

    # Oppdater også standardfeltene for MediaSession, HomeKit og bakoverkompatibilitet
    if song_artist and song_title:
        track["artist"] = song_artist
        track["title"] = song_title
        album_parts = [p for p in (song_album, program_title, st_name) if p]
        track["album"] = " • ".join(dict.fromkeys(album_parts))
    elif program_title:
        track["artist"] = st_name or track.get("artist", "")
        track["title"] = program_title
        if program_desc:
            track["album"] = program_desc
