"""Direktekobling mot eget NAS-musikkbibliotek via Navidrome / OpenSubsonic / Subsonic og Jellyfin."""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import logging
import re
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


MAX_NAS_MUSIC_SERVERS = 8
_NAS_SRV_ID_RE = re.compile(r"^srv_[a-z0-9]{1,16}$")


def _normalize_single_nas_server_entry(raw: dict[str, Any], fallback_id: str) -> dict[str, Any]:
    raw_id = str(raw.get("id") or "").strip().lower()
    srv_id = raw_id if _NAS_SRV_ID_RE.match(raw_id) else fallback_id
    prov = str(raw.get("provider") or "subsonic").strip().lower()
    if prov not in {"subsonic", "jellyfin"}:
        prov = "subsonic"
    base_u = str(raw.get("base_url") or "").strip().rstrip("/")
    default_lbl = "Jellyfin" if prov == "jellyfin" else "Navidrome / NAS"
    if base_u:
        try:
            sp = urllib.parse.urlsplit(base_u if "://" in base_u else f"http://{base_u}")
            if sp.hostname:
                default_lbl = f"{default_lbl.split('/')[0].strip()} ({sp.hostname})"
        except ValueError:
            pass
    lbl = str(raw.get("server_label") or default_lbl).strip()[:64] or default_lbl
    return {
        "id": srv_id,
        "enabled": bool(raw.get("enabled", False)),
        "provider": prov,
        "server_label": lbl,
        "base_url": base_u,
        "username": str(raw.get("username") or "").strip()[:120],
        "secret_enc": str(raw.get("secret_enc") or ""),
        "verify_tls": bool(raw.get("verify_tls", False)),
        "jellyfin_user_id": str(raw.get("jellyfin_user_id") or ""),
        "jellyfin_token_enc": str(raw.get("jellyfin_token_enc") or ""),
    }


def normalize_nas_music_store(raw: Any) -> dict[str, Any]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = {}
    if not isinstance(raw, dict):
        raw = {}

    servers: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    if isinstance(raw.get("servers"), list):
        for idx, item in enumerate(raw["servers"][:MAX_NAS_MUSIC_SERVERS], start=1):
            if not isinstance(item, dict):
                continue
            cand = _normalize_single_nas_server_entry(item, f"srv_{idx}")
            if not cand["base_url"] and len(raw["servers"]) > 1:
                continue
            while cand["id"] in seen_ids:
                cand["id"] = f"srv_{len(seen_ids) + 1}"
            seen_ids.add(cand["id"])
            servers.append(cand)
    elif raw.get("base_url") or raw.get("username") or raw.get("secret_enc") or raw.get("enabled"):
        cand = _normalize_single_nas_server_entry(raw, "srv_1")
        servers.append(cand)

    req_active = str(raw.get("active_server_id") or "").strip().lower()
    active_srv: dict[str, Any] | None = None
    if req_active:
        for s in servers:
            if s["id"] == req_active and s.get("enabled") and s.get("base_url"):
                active_srv = s
                break
        if active_srv is None:
            for s in servers:
                if s["id"] == req_active:
                    active_srv = s
                    break
    if active_srv is None:
        for s in servers:
            if s.get("enabled") and s.get("base_url"):
                active_srv = s
                break
    if active_srv is None and servers:
        active_srv = servers[0]

    if active_srv is None:
        empty = _normalize_single_nas_server_entry({}, "srv_1")
        return {
            **empty,
            "id": "",
            "enabled": False,
            "server_label": str(raw.get("server_label") or "NAS Musikk").strip()[:64] or "NAS Musikk",
            "active_server_id": "",
            "servers": [],
        }

    any_enabled = any(bool(s.get("enabled") and s.get("base_url")) for s in servers)
    return {
        **active_srv,
        "enabled": any_enabled,
        "active_server_id": active_srv["id"],
        "servers": servers,
    }


def load_nas_config(conn: Any) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute("SELECT value_json FROM app_settings WHERE key = 'nas_music_config' LIMIT 1")
        row = cur.fetchone()
    raw = (row.get("value_json") if isinstance(row, dict) else (row[0] if row else None)) or {}
    return normalize_nas_music_store(raw)


def resolve_nas_server_config(cfg: dict[str, Any], server_id: str = "") -> dict[str, Any]:
    if not isinstance(cfg, dict):
        return normalize_nas_music_store({})
    servers = cfg.get("servers")
    if not isinstance(servers, list) or not servers:
        return cfg
    clean_id = str(server_id or "").strip().lower()
    if clean_id:
        for s in servers:
            if isinstance(s, dict) and s.get("id") == clean_id:
                return s
    act_id = str(cfg.get("active_server_id") or "").strip().lower()
    if act_id:
        for s in servers:
            if isinstance(s, dict) and s.get("id") == act_id and s.get("enabled") and s.get("base_url"):
                return s
    for s in servers:
        if isinstance(s, dict) and s.get("enabled") and s.get("base_url"):
            return s
    return servers[0]


def _public_single_nas_server_view(srv: dict[str, Any], active_id: str = "") -> dict[str, Any]:
    sid = str(srv.get("id") or "")
    return {
        "id": sid,
        "is_active": bool(sid and sid == active_id),
        "enabled": bool(srv.get("enabled", False)),
        "provider": str(srv.get("provider") or "subsonic"),
        "server_label": str(srv.get("server_label") or "NAS Musikk"),
        "base_url": str(srv.get("base_url") or ""),
        "username": str(srv.get("username") or ""),
        "has_secret": bool(srv.get("secret_enc") or srv.get("jellyfin_token_enc")),
        "verify_tls": bool(srv.get("verify_tls", False)),
    }


def public_nas_config_view(cfg: dict[str, Any]) -> dict[str, Any]:
    norm = normalize_nas_music_store(cfg)
    act_id = str(norm.get("active_server_id") or "")
    pub_servers = [_public_single_nas_server_view(s, act_id) for s in (norm.get("servers") or [])]
    return {
        "enabled": bool(norm.get("enabled", False)),
        "provider": str(norm.get("provider") or "subsonic"),
        "server_label": str(norm.get("server_label") or "NAS Musikk"),
        "base_url": str(norm.get("base_url") or ""),
        "username": str(norm.get("username") or ""),
        "has_secret": bool(norm.get("secret_enc") or norm.get("jellyfin_token_enc")),
        "verify_tls": bool(norm.get("verify_tls", False)),
        "active_server_id": act_id,
        "servers": pub_servers,
    }


def _allocate_next_server_id(servers: list[dict[str, Any]]) -> str:
    used = {str(s.get("id") or "") for s in servers}
    for n in range(1, MAX_NAS_MUSIC_SERVERS + 2):
        cand = f"srv_{n}"
        if cand not in used:
            return cand
    return f"srv_{secrets.token_hex(4)}"


def mutate_nas_music_store(
    existing_raw: dict[str, Any],
    cfg_in: dict[str, Any],
    *,
    test_now: bool = False,
) -> tuple[dict[str, Any], str]:
    norm = normalize_nas_music_store(existing_raw)
    servers: list[dict[str, Any]] = [dict(s) for s in (norm.get("servers") or [])]
    active_id = str(norm.get("active_server_id") or "")
    action = str(cfg_in.get("action") or "upsert").strip().lower()
    req_id = str(cfg_in.get("id") or cfg_in.get("server_id") or "").strip().lower()
    test_msg = ""

    if isinstance(cfg_in.get("servers"), list):
        synced_servers: list[dict[str, Any]] = []
        by_id_prev = {s["id"]: s for s in servers}
        by_url_prev = {s["base_url"].lower(): s for s in servers if s.get("base_url")}
        for idx, item in enumerate(cfg_in["servers"][:MAX_NAS_MUSIC_SERVERS], start=1):
            if not isinstance(item, dict):
                continue
            prov = str(item.get("provider") or "subsonic").strip().lower()
            if prov not in {"subsonic", "jellyfin"}:
                continue
            raw_b = str(item.get("base_url") or "").strip()
            if not raw_b:
                continue
            clean_b = validate_nas_base_url(raw_b)
            cand_id = str(item.get("id") or "").strip().lower()
            if not _NAS_SRV_ID_RE.match(cand_id):
                cand_id = f"srv_{idx}"
            prev_match = by_id_prev.get(cand_id) or by_url_prev.get(clean_b.lower()) or {}
            plain_pw = str(item.get("password") or item.get("api_key") or "").strip()
            sec_enc = (
                encrypt_nas_secret(plain_pw)
                if plain_pw
                else str(item.get("secret_enc") or prev_match.get("secret_enc") or "")
            )
            entry = _normalize_single_nas_server_entry(
                {
                    "id": cand_id,
                    "enabled": bool(item.get("enabled", True)),
                    "provider": prov,
                    "server_label": str(item.get("server_label") or prev_match.get("server_label") or ""),
                    "base_url": clean_b,
                    "username": str(item.get("username") or ""),
                    "secret_enc": sec_enc,
                    "verify_tls": bool(item.get("verify_tls", False)),
                },
                cand_id,
            )
            synced_servers.append(entry)
        req_act = str(cfg_in.get("active_server_id") or active_id).strip().lower()
        return normalize_nas_music_store({"servers": synced_servers, "active_server_id": req_act}), ""

    if action == "delete" and req_id:
        servers = [s for s in servers if s["id"] != req_id]
        if active_id == req_id:
            active_id = servers[0]["id"] if servers else ""
        return normalize_nas_music_store({"servers": servers, "active_server_id": active_id}), ""

    if action == "activate" and req_id:
        for s in servers:
            if s["id"] == req_id:
                active_id = req_id
                break
        return normalize_nas_music_store({"servers": servers, "active_server_id": active_id}), ""

    if action == "toggle" and req_id:
        for s in servers:
            if s["id"] == req_id:
                s["enabled"] = bool(cfg_in.get("enabled", not s.get("enabled", False)))
                if s["enabled"]:
                    active_id = req_id
                break
        return normalize_nas_music_store({"servers": servers, "active_server_id": active_id}), ""

    target_existing: dict[str, Any] | None = None
    is_new_add = action == "add" or req_id == "new"
    if req_id and req_id != "new":
        for s in servers:
            if s["id"] == req_id:
                target_existing = s
                break
    elif not is_new_add and len(servers) == 1:
        target_existing = servers[0]

    base_ref = target_existing or {}
    enabled = bool(cfg_in.get("enabled", base_ref.get("enabled", True)))
    provider = str(cfg_in.get("provider") or base_ref.get("provider") or "subsonic").strip().lower()
    if provider not in {"subsonic", "jellyfin"}:
        raise ValidationError("Ugyldig NAS-type (velg Subsonic/Navidrome eller Jellyfin).")

    raw_base = str(cfg_in.get("base_url") if "base_url" in cfg_in else (base_ref.get("base_url") or "")).strip()
    clean_base = ""
    if raw_base:
        clean_base = validate_nas_base_url(raw_base)
    elif enabled and is_new_add:
        raise ValidationError("Mangler serveradresse til Navidrome / Subsonic / Jellyfin.")

    if target_existing is None and clean_base:
        for s in servers:
            if s["base_url"].lower() == clean_base.lower() and s["provider"] == provider:
                target_existing = s
                base_ref = s
                break

    if target_existing is None and len(servers) >= MAX_NAS_MUSIC_SERVERS:
        raise ValidationError(f"Maks {MAX_NAS_MUSIC_SERVERS} medieservere kan registreres.")

    new_secret = str(cfg_in.get("password") or cfg_in.get("api_key") or "").strip()
    secret_enc = encrypt_nas_secret(new_secret) if new_secret else str(base_ref.get("secret_enc") or "")
    srv_id = target_existing["id"] if target_existing else _allocate_next_server_id(servers)
    entry = _normalize_single_nas_server_entry(
        {
            "id": srv_id,
            "enabled": enabled,
            "provider": provider,
            "server_label": str(cfg_in.get("server_label") if "server_label" in cfg_in else (base_ref.get("server_label") or "")),
            "base_url": clean_base,
            "username": str(cfg_in.get("username") if "username" in cfg_in else (base_ref.get("username") or "")),
            "secret_enc": secret_enc,
            "verify_tls": bool(cfg_in.get("verify_tls", base_ref.get("verify_tls", False))),
            "jellyfin_user_id": "",
            "jellyfin_token_enc": "",
        },
        srv_id,
    )

    if test_now and clean_base and enabled:
        t_res = test_nas_connection(entry)
        test_msg = str(t_res.get("message") or "")

    if target_existing is not None:
        servers = [entry if s["id"] == srv_id else s for s in servers]
    elif clean_base or not servers:
        servers.append(entry)

    if enabled and clean_base:
        active_id = srv_id
    elif not active_id and servers:
        active_id = servers[0]["id"]

    return normalize_nas_music_store({"servers": servers, "active_server_id": active_id}), test_msg


_VERIFIED_NAS_SSL_CTX = ssl.create_default_context()
_UNVERIFIED_NAS_SSL_CTX = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
_UNVERIFIED_NAS_SSL_CTX.check_hostname = False
_UNVERIFIED_NAS_SSL_CTX.verify_mode = ssl.CERT_NONE


def _build_ssl_ctx(verify_tls: bool) -> ssl.SSLContext:
    return _VERIFIED_NAS_SSL_CTX if verify_tls else _UNVERIFIED_NAS_SSL_CTX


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


def _nas_cover_url(item_id: str, cfg: dict[str, Any]) -> str:
    clean = str(item_id or "").strip()
    if not clean:
        return ""
    srv_id = str(cfg.get("id") or "").strip().lower()
    base_u = f"/api/player/nas/cover/{urllib.parse.quote(clean)}"
    if srv_id and _NAS_SRV_ID_RE.match(srv_id):
        return f"{base_u}?server_id={urllib.parse.quote(srv_id)}"
    return base_u


def _format_subsonic_song(s: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    sid = str(s.get("id") or "").strip()
    cov_id = str(s.get("coverArt") or sid).strip()
    suffix = str(s.get("suffix") or "flac").upper()[:12]
    return {
        "id": sid,
        "server_id": str(cfg.get("id") or ""),
        "title": str(s.get("title") or "Spor")[:180],
        "artist": str(s.get("artist") or "Ukjent artist")[:140],
        "album": str(s.get("album") or "")[:160],
        "track_num": int(s.get("track") or 0),
        "duration_sec": max(0, int(s.get("duration") or 0)),
        "codec": suffix,
        "bitrate": int(s.get("bitRate") or 0),
        "cover_url": _nas_cover_url(cov_id, cfg),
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
        "server_id": str(cfg.get("id") or ""),
        "title": str(it.get("Name") or "Spor")[:180],
        "artist": artist_str[:140],
        "album": str(it.get("Album") or "")[:160],
        "track_num": int(it.get("IndexNumber") or 0),
        "duration_sec": max(0, ticks // 10_000_000),
        "codec": str(it.get("Container") or "FLAC").upper()[:12],
        "bitrate": 0,
        "cover_url": _nas_cover_url(alb_id, cfg),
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
                    "server_id": str(cfg.get("id") or ""),
                    "name": str(it.get("Name") or "Spilleliste")[:120],
                    "song_count": int(it.get("ChildCount") or 0),
                    "cover_url": _nas_cover_url(str(it.get("Id") or ""), cfg),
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
                    "server_id": str(cfg.get("id") or ""),
                    "name": str(it.get("Name") or "Album")[:140],
                    "artist": str(it.get("AlbumArtist") or "")[:120],
                    "year": str(it.get("ProductionYear") or "")[:4],
                    "song_count": int(it.get("ChildCount") or 0),
                    "cover_url": _nas_cover_url(str(it.get("Id") or ""), cfg),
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
                "server_id": str(cfg.get("id") or ""),
                "name": str(it.get("Name") or "Album")[:140],
                "artist": str(it.get("AlbumArtist") or "")[:120],
                "year": str(it.get("ProductionYear") or "")[:4],
                "song_count": int(it.get("ChildCount") or 0),
                "cover_url": _nas_cover_url(str(it.get("Id") or ""), cfg),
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
                "server_id": str(cfg.get("id") or ""),
                "name": str(p.get("name") or "Spilleliste")[:120],
                "song_count": int(p.get("songCount") or 0),
                "cover_url": _nas_cover_url(str(p.get("coverArt") or p.get("id") or ""), cfg),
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
                "server_id": str(cfg.get("id") or ""),
                "name": str(a.get("name") or a.get("title") or "Album")[:140],
                "artist": str(a.get("artist") or "")[:120],
                "year": str(a.get("year") or "")[:4],
                "song_count": int(a.get("songCount") or 0),
                "cover_url": _nas_cover_url(str(a.get("coverArt") or a.get("id") or ""), cfg),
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
            "server_id": str(cfg.get("id") or ""),
            "name": str(a.get("name") or a.get("title") or "Album")[:140],
            "artist": str(a.get("artist") or "")[:120],
            "year": str(a.get("year") or "")[:4],
            "song_count": int(a.get("songCount") or 0),
            "cover_url": _nas_cover_url(str(a.get("coverArt") or a.get("id") or ""), cfg),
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


# -----------------------------------------------------------------------------
# Direkte SMB/CIFS & NFS Delt Mappe for Musikk (/var/lib/midio/owntone-media/SMB)
# + Felles normalisering/validering for både Musikk og Lydbøker
# -----------------------------------------------------------------------------
_SMB_HOST_RE = re.compile(r"^[a-zA-Z0-9]([a-zA-Z0-9.-]{0,118}[a-zA-Z0-9])?$")
_SMB_SHARE_RE = re.compile(r"^[a-zA-Z0-9._ /+()&'ÆØÅæøåÄÖÜäöüß$-]{1,200}$")
_SMB_USER_RE = re.compile(r"^[a-zA-Z0-9._@$-]{1,96}$")
_SMB_DOMAIN_RE = re.compile(r"^[a-zA-Z0-9._-]{1,64}$")
_ALLOWED_SMB_VERSIONS = {"auto", "3.1.1", "3.0", "2.1", "2.0"}


def parse_unc_or_smb_fields(raw_host: str, raw_share: str, raw_subdir: str = "") -> tuple[str, str, str]:
    """Splitter smb://server/share/sub, //server/share/sub eller \\\\server\\share\\sub til (host, share, subdir)."""
    h = str(raw_host or "").strip()
    s = str(raw_share or "").strip().replace("\\", "/")
    sub = str(raw_subdir or "").strip().replace("\\", "/").strip("/")

    if h.lower().startswith(("smb://", "cifs://")):
        sp = urllib.parse.urlsplit(h)
        h = (sp.hostname or "").strip()
        url_path = urllib.parse.unquote(sp.path or "").strip("/")
        if url_path:
            segs = [p for p in url_path.split("/") if p]
            if not s and segs:
                s = segs[0]
                if len(segs) > 1:
                    extra = "/".join(segs[1:])
                    sub = f"{extra}/{sub}".strip("/") if sub else extra
            elif s and not sub and len(segs) > 1 and segs[0].lower() == s.strip("/").lower():
                sub = "/".join(segs[1:])
    else:
        h_norm = h.replace("\\", "/")
        if h_norm.startswith("//") or "/" in h_norm.strip("/"):
            segs = [p for p in h_norm.strip("/").split("/") if p]
            if segs:
                h = segs[0]
                if len(segs) >= 2 and not s:
                    s = segs[1]
                    if len(segs) > 2:
                        extra = "/".join(segs[2:])
                        sub = f"{extra}/{sub}".strip("/") if sub else extra

    s_norm = s.strip("/")
    if s_norm.lower().startswith(("smb://", "cifs://")):
        sp = urllib.parse.urlsplit(s_norm)
        if not h and sp.hostname:
            h = sp.hostname
        s_norm = urllib.parse.unquote(sp.path or "").strip("/")
    elif s.startswith("//"):
        segs = [p for p in s_norm.split("/") if p]
        if not h and len(segs) >= 2:
            h = segs[0]
            s_norm = "/".join(segs[1:])

    return h.strip().lower().rstrip("./"), s_norm[:180], sub[:180]


def build_normalized_smb_config(existing: dict[str, Any], cfg_in: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validerer SMB/NFS-konfig med eksplisitt støtte for anonym gjest og brukernavn/passord."""
    enabled = bool(cfg_in.get("enabled", True))
    proto = str(cfg_in.get("protocol") or existing.get("protocol") or "smb").strip().lower()
    if proto not in {"smb", "nfs"}:
        raise ValidationError("Protokoll må være SMB/CIFS eller NFS.")

    in_host = str(cfg_in.get("host") if "host" in cfg_in else existing.get("host") or "")
    in_share = str(cfg_in.get("share") if "share" in cfg_in else existing.get("share") or "")
    in_subdir = str(cfg_in.get("subdir") if "subdir" in cfg_in else existing.get("subdir") or "")
    host, share, subdir = parse_unc_or_smb_fields(in_host, in_share, in_subdir)

    if enabled:
        if not host or host in {"localhost", "127.0.0.1", "::1"} or not _SMB_HOST_RE.match(host):
            raise ValidationError(
                "Skriv inn gyldig IP-adresse eller vertsnavn til SMB/NAS-server (f.eks. 192.168.16.10 eller nas.local)."
            )
        if not share or ".." in share.split("/") or not _SMB_SHARE_RE.match(share):
            raise ValidationError("Skriv inn delt mappenavn / share på serveren (f.eks. Musikk eller media).")
        if subdir and (".." in subdir.split("/") or not _SMB_SHARE_RE.match(subdir)):
            raise ValidationError("Ugyldig undermappenavn.")

    raw_vers = str(cfg_in.get("smb_version") if "smb_version" in cfg_in else existing.get("smb_version") or "auto").strip().lower()
    smb_version = raw_vers if raw_vers in _ALLOWED_SMB_VERSIONS else "auto"

    in_user = str(cfg_in.get("username") if "username" in cfg_in else existing.get("username") or "").strip()[:96]
    in_domain = str(cfg_in.get("domain") if "domain" in cfg_in else existing.get("domain") or "").strip()[:64]

    raw_mode = str(cfg_in.get("auth_mode") or "").strip().lower()
    if raw_mode in {"anonymous", "guest"}:
        auth_mode = "anonymous"
    elif raw_mode in {"credentials", "user", "password"}:
        auth_mode = "credentials"
    elif "username" in cfg_in:
        auth_mode = "credentials" if bool(in_user) else "anonymous"
    else:
        auth_mode = str(existing.get("auth_mode") or ("credentials" if in_user else "anonymous"))
        if auth_mode not in {"anonymous", "credentials"}:
            auth_mode = "credentials" if in_user else "anonymous"

    if proto == "nfs" or auth_mode == "anonymous":
        auth_mode = "anonymous"
        username = ""
        domain = in_domain if (proto == "smb" and in_domain and _SMB_DOMAIN_RE.match(in_domain)) else ""
        pw_enc = ""
        plain_pw = ""
    else:
        username = in_user
        domain = in_domain
        if enabled and not username:
            raise ValidationError("Skriv inn SMB-brukernavn, eller bytt til «Anonym / Gjest».")
        if username and not _SMB_USER_RE.match(username):
            raise ValidationError("Ugyldige tegn i SMB-brukernavn.")
        if domain and not _SMB_DOMAIN_RE.match(domain):
            raise ValidationError("Ugyldige tegn i SMB-domene / workgroup.")
        raw_pw = str(cfg_in.get("password") or "")
        if raw_pw:
            pw_enc = encrypt_nas_secret(raw_pw)
            plain_pw = raw_pw
        elif cfg_in.get("clear_password"):
            pw_enc = ""
            plain_pw = ""
        else:
            pw_enc = str(existing.get("password_enc") or "")
            plain_pw = decrypt_nas_secret(pw_enc) if pw_enc else ""

    stored = {
        "enabled": enabled,
        "protocol": proto,
        "auth_mode": auth_mode,
        "host": host,
        "share": share,
        "subdir": subdir,
        "username": username,
        "domain": domain,
        "smb_version": smb_version,
        "password_enc": pw_enc,
    }
    mount_payload = {
        "enabled": enabled,
        "protocol": proto,
        "auth_mode": auth_mode,
        "host": host,
        "share": share,
        "subdir": subdir,
        "username": username,
        "password": plain_pw,
        "domain": domain,
        "smb_version": smb_version,
    }
    return stored, mount_payload


MAX_SMB_CONNECTIONS = 12
_SMB_SLOT_ID_RE = re.compile(r"^nas_[a-z0-9]{1,16}$")


def _normalize_single_smb_entry(raw: dict[str, Any], fallback_id: str) -> dict[str, Any]:
    raw_id = str(raw.get("id") or raw.get("slot_id") or "").strip().lower()
    slot_id = raw_id if _SMB_SLOT_ID_RE.match(raw_id) else fallback_id
    uname = str(raw.get("username") or "").strip()[:96]
    mode = str(raw.get("auth_mode") or ("credentials" if uname else "anonymous")).strip().lower()
    if mode not in {"anonymous", "credentials"}:
        mode = "credentials" if uname else "anonymous"
    proto = str(raw.get("protocol") or "smb").strip().lower()
    if proto not in {"smb", "nfs"}:
        proto = "smb"
    host = str(raw.get("host") or "").strip()[:120]
    share = str(raw.get("share") or "").strip()[:180]
    subdir = str(raw.get("subdir") or "").strip()[:180]
    raw_lbl = str(raw.get("label") or "").strip()[:64]
    vers = str(raw.get("smb_version") or "auto").strip().lower()
    if vers not in _ALLOWED_SMB_VERSIONS:
        vers = "auto"
    return {
        "id": slot_id,
        "label": raw_lbl,
        "enabled": bool(raw.get("enabled", False)),
        "protocol": proto,
        "auth_mode": mode,
        "host": host,
        "share": share,
        "subdir": subdir,
        "username": uname,
        "domain": str(raw.get("domain") or "").strip()[:64],
        "smb_version": vers,
        "password_enc": str(raw.get("password_enc") or ""),
    }


def normalize_smb_connections_store(raw: Any) -> dict[str, Any]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = {}
    if not isinstance(raw, dict):
        raw = {}

    connections: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    if isinstance(raw.get("connections"), list):
        for idx, item in enumerate(raw["connections"][:MAX_SMB_CONNECTIONS], start=1):
            if not isinstance(item, dict):
                continue
            cand = _normalize_single_smb_entry(item, f"nas_{idx}")
            if not cand["host"] and not cand["share"]:
                continue
            while cand["id"] in seen_ids:
                cand["id"] = f"nas_{len(seen_ids) + 1}"
            seen_ids.add(cand["id"])
            connections.append(cand)
    elif raw.get("host") or raw.get("share"):
        connections.append(_normalize_single_smb_entry(raw, "nas_1"))

    primary: dict[str, Any] | None = None
    for c in connections:
        if c.get("enabled"):
            primary = c
            break
    if primary is None and connections:
        primary = connections[0]

    if primary is None:
        empty = _normalize_single_smb_entry(raw, "nas_1")
        empty.pop("id", None)
        return {
            **empty,
            "enabled": False,
            "connections": [],
        }

    base_fields = {k: v for k, v in primary.items() if k != "id"}
    return {
        **base_fields,
        "enabled": any(bool(c.get("enabled")) for c in connections),
        "connections": connections,
    }


def public_smb_connections_view(cfg: dict[str, Any], mount_status: dict[str, Any] | None = None) -> dict[str, Any]:
    norm = normalize_smb_connections_store(cfg)
    mounts_map = (mount_status.get("mounts") if isinstance(mount_status, dict) and isinstance(mount_status.get("mounts"), dict) else {}) or {}
    legacy_mount = mounts_map.get("legacy") if isinstance(mounts_map.get("legacy"), dict) else None
    top_mounted = bool(mount_status.get("mounted")) if isinstance(mount_status, dict) else None

    pub_conns: list[dict[str, Any]] = []
    conns = norm.get("connections") or []
    for idx, c in enumerate(conns):
        cid = str(c.get("id") or f"nas_{idx + 1}")
        slot_m = mounts_map.get(cid)
        if slot_m is None and idx == 0 and legacy_mount is not None:
            slot_m = legacy_mount
        is_mounted = bool(slot_m.get("mounted")) if isinstance(slot_m, dict) else (bool(top_mounted and c.get("enabled")) if (len(conns) == 1 and top_mounted is not None) else False)
        uname = str(c.get("username") or "")
        mode = str(c.get("auth_mode") or ("credentials" if uname else "anonymous"))
        pub_conns.append(
            {
                "id": cid,
                "label": str(c.get("label") or ""),
                "enabled": bool(c.get("enabled", False)),
                "mounted": is_mounted,
                "protocol": str(c.get("protocol") or "smb"),
                "auth_mode": mode if mode in {"anonymous", "credentials"} else "anonymous",
                "host": str(c.get("host") or ""),
                "share": str(c.get("share") or ""),
                "subdir": str(c.get("subdir") or ""),
                "username": uname,
                "domain": str(c.get("domain") or ""),
                "smb_version": str(c.get("smb_version") or "auto"),
                "has_password": bool(c.get("password_enc")),
            }
        )

    uname_top = str(norm.get("username") or "")
    mode_top = str(norm.get("auth_mode") or ("credentials" if uname_top else "anonymous"))
    return {
        "enabled": bool(norm.get("enabled", False)),
        "protocol": str(norm.get("protocol") or "smb"),
        "auth_mode": mode_top if mode_top in {"anonymous", "credentials"} else "anonymous",
        "host": str(norm.get("host") or ""),
        "share": str(norm.get("share") or ""),
        "subdir": str(norm.get("subdir") or ""),
        "username": uname_top,
        "domain": str(norm.get("domain") or ""),
        "smb_version": str(norm.get("smb_version") or "auto"),
        "has_password": bool(norm.get("password_enc")),
        "connections": pub_conns,
    }


def build_smb_boot_mount_payloads(stored_cfg: dict[str, Any]) -> list[dict[str, Any]]:
    norm = normalize_smb_connections_store(stored_cfg)
    out: list[dict[str, Any]] = []
    for c in norm.get("connections") or []:
        if not c.get("enabled") or not c.get("host") or not c.get("share"):
            continue
        pw_enc = str(c.get("password_enc") or "")
        out.append(
            {
                "slot_id": c["id"],
                "id": c["id"],
                "label": str(c.get("label") or ""),
                "enabled": True,
                "protocol": c["protocol"],
                "auth_mode": c["auth_mode"],
                "host": c["host"],
                "share": c["share"],
                "subdir": c["subdir"],
                "username": c["username"],
                "password": decrypt_nas_secret(pw_enc) if pw_enc else "",
                "domain": c["domain"],
                "smb_version": c["smb_version"],
            }
        )
    return out


def _allocate_next_smb_slot_id(connections: list[dict[str, Any]]) -> str:
    used = {str(c.get("id") or "") for c in connections}
    for n in range(1, MAX_SMB_CONNECTIONS + 2):
        cand = f"nas_{n}"
        if cand not in used:
            return cand
    return f"nas_{secrets.token_hex(4)}"


def mutate_smb_connections_store(existing_raw: dict[str, Any], cfg_in: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    norm = normalize_smb_connections_store(existing_raw)
    conns: list[dict[str, Any]] = [dict(c) for c in (norm.get("connections") or [])]
    action = str(cfg_in.get("action") or "upsert").strip().lower()
    req_id = str(cfg_in.get("id") or cfg_in.get("slot_id") or "").strip().lower()

    # 1. Full liste-synkronisering (f.eks. fra «Del i flåte»)
    if isinstance(cfg_in.get("connections"), list):
        by_id_prev = {c["id"]: c for c in conns}
        by_loc_prev = {f"{c['protocol']}::{c['host']}::{c['share'].lower()}::{c['subdir'].lower()}": c for c in conns}
        synced_list: list[dict[str, Any]] = []
        for idx, item in enumerate(cfg_in["connections"][:MAX_SMB_CONNECTIONS], start=1):
            if not isinstance(item, dict):
                continue
            cand_id = str(item.get("id") or item.get("slot_id") or "").strip().lower()
            if not _SMB_SLOT_ID_RE.match(cand_id):
                cand_id = f"nas_{idx}"
            h_tmp, s_tmp, sub_tmp = parse_unc_or_smb_fields(
                str(item.get("host") or ""),
                str(item.get("share") or ""),
                str(item.get("subdir") or ""),
            )
            p_tmp = str(item.get("protocol") or "smb").strip().lower()
            prev_match = by_id_prev.get(cand_id) or by_loc_prev.get(f"{p_tmp}::{h_tmp}::{s_tmp.lower()}::{sub_tmp.lower()}") or {}
            st_item, _mp_item = build_normalized_smb_config(prev_match, item)
            if not st_item["host"] or not st_item["share"]:
                continue
            synced_list.append(
                {
                    "id": cand_id,
                    "label": str(item.get("label") or prev_match.get("label") or "").strip()[:64],
                    **st_item,
                }
            )
        final_store = normalize_smb_connections_store({"connections": synced_list})
        boot_list = build_smb_boot_mount_payloads(final_store)
        primary_mp = boot_list[0] if boot_list else {"enabled": False, "slot_id": ""}
        return final_store, {**primary_mp, "op": "sync_all", "boot_connections": boot_list}

    # 2. Slett én tilkobling permanent
    if action == "delete" and req_id:
        conns = [c for c in conns if c["id"] != req_id]
        final_store = normalize_smb_connections_store({"connections": conns})
        boot_list = build_smb_boot_mount_payloads(final_store)
        return final_store, {
            "op": "unmount_slot",
            "enabled": False,
            "slot_id": req_id,
            "id": req_id,
            "boot_connections": boot_list,
        }

    # 3. Koble til en allerede lagret tilkobling via ID
    if action == "connect" and req_id:
        target_conn: dict[str, Any] | None = None
        for c in conns:
            if c["id"] == req_id:
                c["enabled"] = True
                target_conn = c
                break
        if target_conn is None:
            raise ValidationError("Fant ikke valgt NAS-tilkobling.")
        final_store = normalize_smb_connections_store({"connections": conns})
        boot_list = build_smb_boot_mount_payloads(final_store)
        pw_enc = str(target_conn.get("password_enc") or "")
        mp = {
            "op": "mount",
            "slot_id": target_conn["id"],
            "id": target_conn["id"],
            "label": str(target_conn.get("label") or ""),
            "enabled": True,
            "protocol": target_conn["protocol"],
            "auth_mode": target_conn["auth_mode"],
            "host": target_conn["host"],
            "share": target_conn["share"],
            "subdir": target_conn["subdir"],
            "username": target_conn["username"],
            "password": decrypt_nas_secret(pw_enc) if pw_enc else "",
            "domain": target_conn["domain"],
            "smb_version": target_conn["smb_version"],
            "boot_connections": boot_list,
        }
        return final_store, mp

    # 4. Koble fra én tilkobling (med ID) eller alle (uten ID)
    if action == "disconnect" or (cfg_in.get("enabled") is False and action != "add"):
        if req_id and req_id != "new":
            for c in conns:
                if c["id"] == req_id:
                    c["enabled"] = False
            final_store = normalize_smb_connections_store({"connections": conns})
            boot_list = build_smb_boot_mount_payloads(final_store)
            return final_store, {
                "op": "unmount_slot",
                "enabled": False,
                "slot_id": req_id,
                "id": req_id,
                "boot_connections": boot_list,
            }
        # Legacy frakobling uten ID: oppdater ev. medsendte felter på primær og sett alle til enabled=False
        if conns:
            for c in conns:
                c["enabled"] = False
            if len(conns) == 1 and any(k in cfg_in for k in ("host", "share", "subdir", "protocol", "auth_mode")):
                st0, _ = build_normalized_smb_config(conns[0], {**cfg_in, "enabled": False})
                conns[0] = {"id": conns[0]["id"], "label": conns[0].get("label", ""), **st0}
        final_store = normalize_smb_connections_store({"connections": conns})
        return final_store, {
            "op": "unmount_all",
            "enabled": False,
            "slot_id": "",
            "id": "",
            "boot_connections": [],
        }

    # 5. Legg til ny tilkobling (action='add' / id='new') eller oppdater eksisterende
    is_new_add = action == "add" or req_id == "new"
    target_existing: dict[str, Any] | None = None
    if req_id and req_id != "new":
        for c in conns:
            if c["id"] == req_id:
                target_existing = c
                break
    elif not is_new_add and len(conns) == 1:
        target_existing = conns[0]
    elif not is_new_add and len(conns) > 1 and ("host" in cfg_in or "share" in cfg_in):
        h_probe, s_probe, sub_probe = parse_unc_or_smb_fields(
            str(cfg_in.get("host") or ""),
            str(cfg_in.get("share") or ""),
            str(cfg_in.get("subdir") or ""),
        )
        for c in conns:
            if c["host"] == h_probe and c["share"].lower() == s_probe.lower() and c["subdir"].lower() == sub_probe.lower():
                target_existing = c
                break
        if target_existing is None:
            target_existing = conns[0]

    base_ref = target_existing or {}
    st_single, mp_single = build_normalized_smb_config(base_ref, {**cfg_in, "enabled": bool(cfg_in.get("enabled", True))})

    # Unngå duplikat av identisk (protocol, host, share, subdir) ved 'add'
    if target_existing is None:
        for c in conns:
            if (
                c["protocol"] == st_single["protocol"]
                and c["host"] == st_single["host"]
                and c["share"].lower() == st_single["share"].lower()
                and c["subdir"].lower() == st_single["subdir"].lower()
            ):
                target_existing = c
                if not cfg_in.get("password") and not cfg_in.get("clear_password") and st_single["auth_mode"] == "credentials" and not st_single["password_enc"]:
                    prev_enc = str(c.get("password_enc") or "")
                    st_single["password_enc"] = prev_enc
                    mp_single["password"] = decrypt_nas_secret(prev_enc) if prev_enc else ""
                break

    if target_existing is None and len(conns) >= MAX_SMB_CONNECTIONS:
        raise ValidationError(f"Maks {MAX_SMB_CONNECTIONS} SMB/NAS-tilkoblinger per kategori er støttet.")

    slot_id = target_existing["id"] if target_existing else _allocate_next_smb_slot_id(conns)
    label = str(cfg_in.get("label") if "label" in cfg_in else (target_existing.get("label") if target_existing else "") or "").strip()[:64]
    new_entry = {
        "id": slot_id,
        "label": label,
        **st_single,
    }
    if target_existing is not None:
        conns = [new_entry if c["id"] == slot_id else c for c in conns]
    else:
        conns.append(new_entry)

    final_store = normalize_smb_connections_store({"connections": conns})
    boot_list = build_smb_boot_mount_payloads(final_store)
    return final_store, {
        **mp_single,
        "op": "mount" if st_single["enabled"] else "unmount_slot",
        "slot_id": slot_id,
        "id": slot_id,
        "label": label,
        "boot_connections": boot_list,
    }


def load_music_smb_config(conn: Any) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute("SELECT value_json FROM app_settings WHERE key = 'music_smb_config' LIMIT 1")
        row = cur.fetchone()
    raw = (row.get("value_json") if isinstance(row, dict) else (row[0] if row else None)) or {}
    return normalize_smb_connections_store(raw)


def public_music_smb_view(cfg: dict[str, Any], mount_status: dict[str, Any] | None = None) -> dict[str, Any]:
    return public_smb_connections_view(cfg, mount_status=mount_status)


def validate_and_save_music_smb_config(conn: Any, cfg_in: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    existing = load_music_smb_config(conn)
    stored, mount_payload = mutate_smb_connections_store(existing, cfg_in)
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO app_settings (key, value_json, updated_at)
            VALUES ('music_smb_config', %s::jsonb, NOW())
            ON CONFLICT (key) DO UPDATE SET value_json = EXCLUDED.value_json, updated_at = NOW()
            """,
            (json.dumps(stored, ensure_ascii=False),),
        )
    conn.commit()
    return stored, mount_payload
