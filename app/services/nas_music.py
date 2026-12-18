"""Direktekobling mot eget NAS-musikkbibliotek via Navidrome / OpenSubsonic / Subsonic og Jellyfin."""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import logging
import secrets
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app

from app.hostd_client import hostd_rpc
from app.validators import ValidationError

logger = logging.getLogger("midio.nas_music")

_USER_AGENT = "Midio-HiFi/2.1"
_MDNS_LOCK = threading.Lock()
_MDNS_CACHE: dict[str, tuple[float, str]] = {}


def _resolve_host_via_hostd(host: str) -> str:
    now = time.time()
    with _MDNS_LOCK:
        cached = _MDNS_CACHE.get(host)
        if cached and cached[0] > now:
            return cached[1]
    try:
        resp = hostd_rpc({"cmd": "resolve_lan_host", "host": host}, timeout=3.0)
        ip_str = str(resp.get("ip") or "").strip() if resp.get("ok") else ""
    except Exception:
        ip_str = ""
    if ip_str:
        with _MDNS_LOCK:
            _MDNS_CACHE[host] = (now + 60.0, ip_str)
    return ip_str


def _derive_fernet() -> Fernet:
    sec = str(current_app.config.get("SECRET_KEY") or "midio-dev-fallback-secret")
    digest = hashlib.sha256(f"{sec}::midio-nas-v1".encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_nas_secret(plain: str) -> str:
    if not plain:
        return ""
    return _derive_fernet().encrypt(plain.encode("utf-8")).decode("ascii")


def decrypt_nas_secret(token: str) -> str:
    if not token:
        return ""
    try:
        return _derive_fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeDecodeError):
        return ""


def validate_nas_base_url(raw_url: str) -> str:
    """Validerer NAS base-URL (tillater LAN 192.168/10/172.16, Tailscale 100.64/10, .local og HTTPS, men blokkerer loopback/metadata)."""
    u = (raw_url or "").strip().rstrip("/")
    if not u:
        raise ValidationError("Mangler serveradresse til NAS / Navidrome / Jellyfin.")
    if not u.startswith(("http://", "https://")):
        u = "http://" + u
    try:
        sp = urllib.parse.urlsplit(u)
    except ValueError as exc:
        raise ValidationError("Ugyldig URL-format.") from exc

    if sp.scheme not in {"http", "https"} or not sp.hostname:
        raise ValidationError("Ugyldig protokoll eller vertsnavn.")
    host = sp.hostname.strip().lower()
    if host in {"localhost", "ip6-localhost", "metadata.google.internal"}:
        raise ValidationError("Loopback/lokalvert er ikke tillatt som ekstern NAS-adresse.")

    port = sp.port or (443 if sp.scheme == "https" else 80)
    if not (1 <= port <= 65535):
        raise ValidationError("Ugyldig portnummer.")

    resolved_ips: list[str] = []
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        resolved_ips = [str(info[4][0]) for info in infos]
    except OSError as exc:
        fallback_ip = _resolve_host_via_hostd(host)
        if not fallback_ip:
            raise ValidationError(f"Fant ikke NAS-verten '{host}' på nettverket.") from exc
        resolved_ips = [fallback_ip]

    for raw_ip in resolved_ips:
        ip_obj = ipaddress.ip_address(raw_ip)
        if ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_multicast:
            raise ValidationError("Ugyldig nettverksadresse (loopback / link-local er blokkert).")
        # Blokkér eksplisitt sky-metadata 169.254.169.254
        if str(ip_obj).startswith("169.254."):
            raise ValidationError("Blokkert nettverksadresse.")

    clean_path = sp.path.rstrip("/")
    netloc = f"{host}:{sp.port}" if sp.port else host
    return f"{sp.scheme}://{netloc}{clean_path}"


def load_nas_config(conn: Any) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute("SELECT value_json FROM app_settings WHERE key = 'nas_music_config' LIMIT 1")
        row = cur.fetchone()
    raw = (row.get("value_json") if isinstance(row, dict) else None) or {}
    if not isinstance(raw, dict):
        raw = {}
    return {
        "enabled": bool(raw.get("enabled", False)),
        "provider": str(raw.get("provider") or "subsonic").strip().lower(),  # subsonic | jellyfin
        "server_label": str(raw.get("server_label") or "NAS Musikk").strip()[:64],
        "base_url": str(raw.get("base_url") or "").strip(),
        "username": str(raw.get("username") or "").strip()[:120],
        "secret_enc": str(raw.get("secret_enc") or ""),
        "verify_tls": bool(raw.get("verify_tls", False)),
        "jellyfin_user_id": str(raw.get("jellyfin_user_id") or ""),
        "jellyfin_token_enc": str(raw.get("jellyfin_token_enc") or ""),
    }


def public_nas_config_view(cfg: dict[str, Any]) -> dict[str, Any]:
    return {
        "enabled": bool(cfg.get("enabled", False)),
        "provider": str(cfg.get("provider") or "subsonic"),
        "server_label": str(cfg.get("server_label") or "NAS Musikk"),
        "base_url": str(cfg.get("base_url") or ""),
        "username": str(cfg.get("username") or ""),
        "has_secret": bool(cfg.get("secret_enc") or cfg.get("jellyfin_token_enc")),
        "verify_tls": bool(cfg.get("verify_tls", False)),
    }


def _build_ssl_ctx(verify_tls: bool) -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if not verify_tls:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _http_request(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    verify_tls: bool = False,
    timeout: float = 7.0,
    max_bytes: int = 2_000_000,
) -> tuple[bytes, str]:
    validate_nas_base_url(url)
    hdrs = {"User-Agent": _USER_AGENT, **(headers or {})}
    target_url = url
    sp = urllib.parse.urlsplit(url)
    if sp.hostname:
        port = sp.port or (443 if sp.scheme == "https" else 80)
        try:
            socket.getaddrinfo(sp.hostname, port, type=socket.SOCK_STREAM)
        except OSError:
            fb_ip = _resolve_host_via_hostd(sp.hostname.lower())
            if fb_ip and sp.scheme == "http":
                orig_netloc = f"{sp.hostname}:{sp.port}" if sp.port else sp.hostname
                new_netloc = f"{fb_ip}:{sp.port}" if sp.port else fb_ip
                hdrs.setdefault("Host", orig_netloc)
                target_url = urllib.parse.urlunsplit((sp.scheme, new_netloc, sp.path, sp.query, sp.fragment))
    req = urllib.request.Request(target_url, data=body, headers=hdrs, method=method)
    ctx = _build_ssl_ctx(verify_tls) if target_url.startswith("https://") else None
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            ctype = str(resp.headers.get("Content-Type") or "application/octet-stream")
            return resp.read(max_bytes), ctype
    except urllib.error.HTTPError as exc:
        raise ValidationError(f"NAS svarte med HTTP {exc.code}.") from exc
    except Exception as exc:
        raise ValidationError(f"Kunne ikke kontakte NAS-serveren: {exc}") from exc


# --- 1. Subsonic / OpenSubsonic / Navidrome / Gonic ---
def _subsonic_auth_params(cfg: dict[str, Any]) -> dict[str, str]:
    user = str(cfg.get("username") or "").strip()
    pw = decrypt_nas_secret(str(cfg.get("secret_enc") or ""))
    if not user or not pw:
        raise ValidationError("Mangler brukernavn eller passord for Navidrome / Subsonic.")
    salt = secrets.token_hex(6)
    tok = hashlib.md5(f"{pw}{salt}".encode("utf-8")).hexdigest()  # noqa: S324 - Subsonic API v1.16.1 standard
    return {
        "u": user,
        "t": tok,
        "s": salt,
        "v": "1.16.1",
        "c": "Midio",
        "f": "json",
    }


def _subsonic_json(cfg: dict[str, Any], endpoint: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    base = str(cfg["base_url"]).rstrip("/")
    params = _subsonic_auth_params(cfg)
    for k, v in (extra or {}).items():
        if v is not None and v != "":
            params[k] = str(v)
    url = f"{base}/rest/{endpoint}?{urllib.parse.urlencode(params)}"
    raw, _ct = _http_request(url, verify_tls=bool(cfg.get("verify_tls", False)))
    payload = json.loads(raw.decode("utf-8", errors="replace"))
    sub = payload.get("subsonic-response") if isinstance(payload, dict) else None
    if not isinstance(sub, dict) or sub.get("status") != "ok":
        err = ((sub or {}).get("error") or {}).get("message") if isinstance(sub, dict) else None
        raise ValidationError(str(err or "Subsonic / Navidrome avviste forespørselen.")[:160])
    return sub


def _format_subsonic_song(s: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    sid = str(s.get("id") or "").strip()
    cov_id = str(s.get("coverArt") or sid).strip()
    suffix = str(s.get("suffix") or "flac").upper()[:12]
    return {
        "id": sid,
        "title": str(s.get("title") or "Spor")[:180],
        "artist": str(s.get("artist") or "Ukjent artist")[:140],
        "album": str(s.get("album") or "")[:160],
        "track_num": int(s.get("track") or 0),
        "duration_sec": max(0, int(s.get("duration") or 0)),
        "codec": suffix,
        "bitrate": int(s.get("bitRate") or 0),
        "cover_url": f"/api/player/nas/cover/{urllib.parse.quote(cov_id)}" if cov_id else "",
        "server_label": str(cfg.get("server_label") or "Navidrome / NAS"),
    }


def build_nas_stream_url(cfg: dict[str, Any], track_id: str) -> str:
    """Genererer fersk autentisert strømme-URL som sendes til midio-hostd (eksponeres ikke i browser-DOM)."""
    clean_id = str(track_id or "").strip()
    if not clean_id:
        raise ValidationError("Mangler spor-ID.")
    base = validate_nas_base_url(str(cfg.get("base_url") or ""))
    prov = str(cfg.get("provider") or "subsonic")
    if prov == "jellyfin":
        tok = _ensure_jellyfin_auth(cfg)[1]
        qs = urllib.parse.urlencode({"static": "true", "api_key": tok})
        return f"{base}/Audio/{urllib.parse.quote(clean_id)}/stream?{qs}"
    params = _subsonic_auth_params(cfg)
    params["id"] = clean_id
    params["format"] = "raw"
    return f"{base}/rest/stream.view?{urllib.parse.urlencode(params)}"


# --- 2. Jellyfin Audio API ---
def _ensure_jellyfin_auth(cfg: dict[str, Any]) -> tuple[str, str]:
    """Returnerer (user_id, access_token) for Jellyfin via API-nøkkel eller brukernavn/passord."""
    base = validate_nas_base_url(str(cfg.get("base_url") or ""))
    verify_tls = bool(cfg.get("verify_tls", False))
    secret = decrypt_nas_secret(str(cfg.get("secret_enc") or ""))
    cached_uid = str(cfg.get("jellyfin_user_id") or "").strip()
    cached_tok = decrypt_nas_secret(str(cfg.get("jellyfin_token_enc") or ""))
    if cached_uid and cached_tok:
        return cached_uid, cached_tok

    user = str(cfg.get("username") or "").strip()
    auth_hdr = 'MediaBrowser Client="Midio", Device="Midio Hi-Fi", DeviceId="midio-hifi", Version="2.1"'
    if user and secret:
        body = json.dumps({"Username": user, "Pw": secret}).encode("utf-8")
        raw, _ = _http_request(
            f"{base}/Users/AuthenticateByName",
            method="POST",
            headers={"Content-Type": "application/json", "X-Emby-Authorization": auth_hdr},
            body=body,
            verify_tls=verify_tls,
        )
        data = json.loads(raw.decode("utf-8", errors="replace"))
        tok = str(data.get("AccessToken") or "").strip()
        uid = str((data.get("User") or {}).get("Id") or "").strip()
        if not tok or not uid:
            raise ValidationError("Jellyfin-innlogging feilet.")
        return uid, tok

    if secret:
        # Direkte Jellyfin API-nøkkel: slå opp første bruker-ID
        raw, _ = _http_request(
            f"{base}/Users",
            headers={"X-Emby-Token": secret},
            verify_tls=verify_tls,
        )
        users = json.loads(raw.decode("utf-8", errors="replace"))
        if isinstance(users, list) and users:
            uid = str(users[0].get("Id") or "").strip()
            if uid:
                return uid, secret
    raise ValidationError("Oppgi Jellyfin brukernavn + passord eller API-nøkkel.")


def _jellyfin_json(cfg: dict[str, Any], path: str, params: dict[str, Any] | None = None) -> tuple[Any, str]:
    base = validate_nas_base_url(str(cfg.get("base_url") or ""))
    uid, tok = _ensure_jellyfin_auth(cfg)
    qs = urllib.parse.urlencode({k: str(v) for k, v in (params or {}).items() if v is not None and v != ""})
    full_path = path.replace("{uid}", urllib.parse.quote(uid))
    url = f"{base}{full_path}" + (f"?{qs}" if qs else "")
    raw, _ = _http_request(
        url,
        headers={"X-Emby-Token": tok, "Accept": "application/json"},
        verify_tls=bool(cfg.get("verify_tls", False)),
    )
    return json.loads(raw.decode("utf-8", errors="replace")), uid


def _format_jellyfin_song(it: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    iid = str(it.get("Id") or "").strip()
    alb_id = str(it.get("AlbumId") or iid).strip()
    ticks = int(it.get("RunTimeTicks") or 0)
    artists = it.get("Artists") or []
    artist_str = ", ".join(str(a) for a in artists[:3]) if isinstance(artists, list) and artists else str(it.get("AlbumArtist") or "Ukjent artist")
    return {
        "id": iid,
        "title": str(it.get("Name") or "Spor")[:180],
        "artist": artist_str[:140],
        "album": str(it.get("Album") or "")[:160],
        "track_num": int(it.get("IndexNumber") or 0),
        "duration_sec": max(0, ticks // 10_000_000),
        "codec": str(it.get("Container") or "FLAC").upper()[:12],
        "bitrate": 0,
        "cover_url": f"/api/player/nas/cover/{urllib.parse.quote(alb_id)}" if alb_id else "",
        "server_label": str(cfg.get("server_label") or "Jellyfin"),
    }


def test_nas_connection(cfg: dict[str, Any]) -> dict[str, Any]:
    validate_nas_base_url(str(cfg.get("base_url") or ""))
    prov = str(cfg.get("provider") or "subsonic")
    if prov == "jellyfin":
        data, _uid = _jellyfin_json(
            cfg,
            "/Users/{uid}/Items",
            {"Recursive": "true", "IncludeItemTypes": "MusicAlbum", "Limit": "1"},
        )
        total = int((data or {}).get("TotalRecordCount") or 0)
        return {"ok": True, "provider": "jellyfin", "message": f"Tilkoblet Jellyfin ({total} album tilgjengelig)."}
    sub = _subsonic_json(cfg, "getAlbumList2.view", {"type": "newest", "size": 6})
    albs = ((sub.get("albumList2") or {}).get("album")) or []
    srv_ver = str(sub.get("type") or "OpenSubsonic")
    return {"ok": True, "provider": "subsonic", "message": f"Tilkoblet {srv_ver} ({len(albs)}+ nyeste album klare)."}


def browse_nas_library(
    cfg: dict[str, Any],
    *,
    section: str = "recent",
    query: str = "",
    album_id: str = "",
    playlist_id: str = "",
    limit: int = 48,
) -> dict[str, Any]:
    if not cfg.get("enabled") or not cfg.get("base_url"):
        return {"ok": False, "configured": False, "albums": [], "playlists": [], "tracks": []}

    prov = str(cfg.get("provider") or "subsonic")
    lim = max(6, min(120, int(limit)))

    if prov == "jellyfin":
        if album_id:
            data, _ = _jellyfin_json(
                cfg,
                "/Users/{uid}/Items",
                {"ParentId": album_id, "IncludeItemTypes": "Audio", "SortBy": "ParentIndexNumber,IndexNumber"},
            )
            tracks = [_format_jellyfin_song(it, cfg) for it in ((data or {}).get("Items") or []) if isinstance(it, dict)]
            return {"ok": True, "configured": True, "tracks": tracks, "albums": [], "playlists": []}
        if playlist_id:
            data, _ = _jellyfin_json(cfg, f"/Playlists/{urllib.parse.quote(playlist_id)}/Items", {"UserId": "{uid}"})
            tracks = [_format_jellyfin_song(it, cfg) for it in ((data or {}).get("Items") or []) if isinstance(it, dict)]
            return {"ok": True, "configured": True, "tracks": tracks, "albums": [], "playlists": []}
        if section == "playlists":
            data, _ = _jellyfin_json(
                cfg,
                "/Users/{uid}/Items",
                {"Recursive": "true", "IncludeItemTypes": "Playlist", "Limit": lim},
            )
            pls = [
                {
                    "id": str(it.get("Id") or ""),
                    "name": str(it.get("Name") or "Spilleliste")[:120],
                    "song_count": int(it.get("ChildCount") or 0),
                    "cover_url": f"/api/player/nas/cover/{urllib.parse.quote(str(it.get('Id') or ''))}",
                }
                for it in ((data or {}).get("Items") or [])
                if isinstance(it, dict)
            ]
            return {"ok": True, "configured": True, "playlists": pls, "albums": [], "tracks": []}
        if query:
            a_data, _ = _jellyfin_json(
                cfg,
                "/Users/{uid}/Items",
                {"Recursive": "true", "IncludeItemTypes": "MusicAlbum", "SearchTerm": query[:80], "Limit": 24},
            )
            t_data, _ = _jellyfin_json(
                cfg,
                "/Users/{uid}/Items",
                {"Recursive": "true", "IncludeItemTypes": "Audio", "SearchTerm": query[:80], "Limit": 40},
            )
            albums = [
                {
                    "id": str(it.get("Id") or ""),
                    "name": str(it.get("Name") or "Album")[:140],
                    "artist": str(it.get("AlbumArtist") or "")[:120],
                    "year": str(it.get("ProductionYear") or "")[:4],
                    "song_count": int(it.get("ChildCount") or 0),
                    "cover_url": f"/api/player/nas/cover/{urllib.parse.quote(str(it.get('Id') or ''))}",
                }
                for it in ((a_data or {}).get("Items") or [])
                if isinstance(it, dict)
            ]
            tracks = [_format_jellyfin_song(it, cfg) for it in ((t_data or {}).get("Items") or []) if isinstance(it, dict)]
            return {"ok": True, "configured": True, "albums": albums, "tracks": tracks, "playlists": []}

        sort_by = "DateCreated,SortName" if section == "recent" else "SortName"
        sort_ord = "Descending" if section == "recent" else "Ascending"
        data, _ = _jellyfin_json(
            cfg,
            "/Users/{uid}/Items",
            {"Recursive": "true", "IncludeItemTypes": "MusicAlbum", "SortBy": sort_by, "SortOrder": sort_ord, "Limit": lim},
        )
        albums = [
            {
                "id": str(it.get("Id") or ""),
                "name": str(it.get("Name") or "Album")[:140],
                "artist": str(it.get("AlbumArtist") or "")[:120],
                "year": str(it.get("ProductionYear") or "")[:4],
                "song_count": int(it.get("ChildCount") or 0),
                "cover_url": f"/api/player/nas/cover/{urllib.parse.quote(str(it.get('Id') or ''))}",
            }
            for it in ((data or {}).get("Items") or [])
            if isinstance(it, dict)
        ]
        return {"ok": True, "configured": True, "albums": albums, "tracks": [], "playlists": []}

    # Subsonic / OpenSubsonic / Navidrome
    if album_id:
        sub = _subsonic_json(cfg, "getAlbum.view", {"id": album_id})
        alb_obj = sub.get("album") or {}
        songs = alb_obj.get("song") or []
        if isinstance(songs, dict):
            songs = [songs]
        tracks = [_format_subsonic_song(s, cfg) for s in songs if isinstance(s, dict)]
        return {
            "ok": True,
            "configured": True,
            "album_title": str(alb_obj.get("name") or "")[:140],
            "album_artist": str(alb_obj.get("artist") or "")[:120],
            "tracks": tracks,
            "albums": [],
            "playlists": [],
        }

    if playlist_id:
        sub = _subsonic_json(cfg, "getPlaylist.view", {"id": playlist_id})
        pl_obj = sub.get("playlist") or {}
        entries = pl_obj.get("entry") or []
        if isinstance(entries, dict):
            entries = [entries]
        tracks = [_format_subsonic_song(s, cfg) for s in entries if isinstance(s, dict)]
        return {"ok": True, "configured": True, "playlist_name": str(pl_obj.get("name") or "")[:120], "tracks": tracks, "albums": [], "playlists": []}

    if section == "playlists":
        sub = _subsonic_json(cfg, "getPlaylists.view")
        raw_pls = ((sub.get("playlists") or {}).get("playlist")) or []
        if isinstance(raw_pls, dict):
            raw_pls = [raw_pls]
        pls = [
            {
                "id": str(p.get("id") or ""),
                "name": str(p.get("name") or "Spilleliste")[:120],
                "song_count": int(p.get("songCount") or 0),
                "cover_url": f"/api/player/nas/cover/{urllib.parse.quote(str(p.get('coverArt') or p.get('id') or ''))}",
            }
            for p in raw_pls
            if isinstance(p, dict)
        ]
        return {"ok": True, "configured": True, "playlists": pls, "albums": [], "tracks": []}

    if query:
        sub = _subsonic_json(cfg, "search3.view", {"query": query[:90], "albumCount": 24, "songCount": 40, "artistCount": 0})
        sr = sub.get("searchResult3") or {}
        raw_albs = sr.get("album") or []
        raw_songs = sr.get("song") or []
        if isinstance(raw_albs, dict):
            raw_albs = [raw_albs]
        if isinstance(raw_songs, dict):
            raw_songs = [raw_songs]
        albums = [
            {
                "id": str(a.get("id") or ""),
                "name": str(a.get("name") or a.get("title") or "Album")[:140],
                "artist": str(a.get("artist") or "")[:120],
                "year": str(a.get("year") or "")[:4],
                "song_count": int(a.get("songCount") or 0),
                "cover_url": f"/api/player/nas/cover/{urllib.parse.quote(str(a.get('coverArt') or a.get('id') or ''))}",
            }
            for a in raw_albs
            if isinstance(a, dict)
        ]
        tracks = [_format_subsonic_song(s, cfg) for s in raw_songs if isinstance(s, dict)]
        return {"ok": True, "configured": True, "albums": albums, "tracks": tracks, "playlists": []}

    list_type = "alphabeticalByName" if section == "albums" else "newest"
    sub = _subsonic_json(cfg, "getAlbumList2.view", {"type": list_type, "size": lim})
    raw_albs = ((sub.get("albumList2") or {}).get("album")) or []
    if isinstance(raw_albs, dict):
        raw_albs = [raw_albs]
    albums = [
        {
            "id": str(a.get("id") or ""),
            "name": str(a.get("name") or a.get("title") or "Album")[:140],
            "artist": str(a.get("artist") or "")[:120],
            "year": str(a.get("year") or "")[:4],
            "song_count": int(a.get("songCount") or 0),
            "cover_url": f"/api/player/nas/cover/{urllib.parse.quote(str(a.get('coverArt') or a.get('id') or ''))}",
        }
        for a in raw_albs
        if isinstance(a, dict)
    ]
    return {"ok": True, "configured": True, "albums": albums, "tracks": [], "playlists": []}


def fetch_nas_cover_bytes(cfg: dict[str, Any], cover_id: str) -> tuple[bytes, str]:
    clean_id = str(cover_id or "").strip()
    if not clean_id or len(clean_id) > 160:
        raise ValidationError("Ugyldig cover-ID.")
    base = validate_nas_base_url(str(cfg.get("base_url") or ""))
    prov = str(cfg.get("provider") or "subsonic")
    if prov == "jellyfin":
        _uid, tok = _ensure_jellyfin_auth(cfg)
        url = f"{base}/Items/{urllib.parse.quote(clean_id)}/Images/Primary?maxWidth=480&quality=88"
        return _http_request(
            url,
            headers={"X-Emby-Token": tok, "Accept": "image/*"},
            verify_tls=bool(cfg.get("verify_tls", False)),
            timeout=5.5,
            max_bytes=2_500_000,
        )
    params = _subsonic_auth_params(cfg)
    params["id"] = clean_id
    params["size"] = "480"
    url = f"{base}/rest/getCoverArt.view?{urllib.parse.urlencode(params)}"
    return _http_request(url, verify_tls=bool(cfg.get("verify_tls", False)), timeout=5.5, max_bytes=2_500_000)
