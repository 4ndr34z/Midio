"""Midio-flåte på lokalnettet: mDNS-oppdagelse, engangs Admin-PIN-sammenkobling, HMAC-signert fjernstyring & Handoff."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import socket
import ssl
import time
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlparse

from app.validators import ValidationError

_PEER_HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9.-]{0,61}[a-z0-9])?$", re.IGNORECASE)
_PEER_ID_RE = re.compile(r"^[a-z0-9_-]{4,48}$")
_FLEET_REPLAY_WINDOW_SEC = 150


_TAILSCALE_CGNAT = ipaddress.ip_network("100.64.0.0/10")


def _is_private_lan_ip(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        return False
    if isinstance(ip, ipaddress.IPv4Address) and ip in _TAILSCALE_CGNAT:
        return True
    # Tillat KUN private RFC-1918 / ULA LAN- og WireGuard-adresser (aldri 127.0.0.1 loopback og aldri offentlige Internett-IP-er)
    return bool(ip.is_private)


def resolve_and_validate_lan_peer(host_or_url: str) -> tuple[str, str, int]:
    """Validerer at en Midio-nabo ligger på lokalt privat LAN og returnerer (clean_host, resolved_lan_ip, port)."""
    raw = (host_or_url or "").strip()
    if not raw:
        raise ValidationError("Oppgi adresse til Midio-boksen (f.eks. stue.local eller 192.168.1.50).")
    if not raw.startswith(("http://", "https://")):
        raw = f"http://{raw}"
    parsed = urlparse(raw)
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if port not in {80, 443, 8080, 8443}:
        raise ValidationError("Ugyldig port for Midio-flåte (kun 80/443/8080/8443 tillatt).")

    try:
        direct_ip = ipaddress.ip_address(host)
        if not _is_private_lan_ip(str(direct_ip)):
            raise ValidationError("Midio-flåte tillater kun lokale nettverksadresser (LAN).")
        return host, str(direct_ip), port
    except ValueError:
        pass

    if not _PEER_HOST_RE.match(host):
        raise ValidationError("Ugyldig vertsnavn for Midio-enhet.")

    try:
        infos = socket.getaddrinfo(host, port, family=socket.AF_INET, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise ValidationError(f"Fant ikke '{host}' på lokalnettet.") from exc

    if not infos:
        raise ValidationError(f"Fant ingen IPv4-adresse for '{host}'.")

    resolved_ip = str(infos[0][4][0])
    if not _is_private_lan_ip(resolved_ip):
        raise ValidationError("Måladressen peker utenfor lokalnettet og ble blokkert.")
    return host, resolved_ip, port


def compute_fleet_signature(secret_hex: str, ts_str: str, method: str, path: str, body_bytes: bytes) -> str:
    body_hash = hashlib.sha256(body_bytes).hexdigest()
    msg = f"{ts_str}\n{method.upper()}\n{path}\n{body_hash}".encode("utf-8")
    return hmac.new(bytes.fromhex(secret_hex), msg, hashlib.sha256).hexdigest()


def verify_incoming_fleet_request(
    peers_map: dict[str, dict[str, Any]],
    peer_id: str,
    ts_str: str,
    sig_hex: str,
    method: str,
    path: str,
    body_bytes: bytes,
) -> dict[str, Any] | None:
    """Verifiserer HMAC-SHA256-signert forespørsel fra en sammenkoblet Midio-boks på LAN."""
    pid = (peer_id or "").strip()
    if not pid or pid not in peers_map:
        return None
    try:
        ts_val = int(ts_str)
    except (TypeError, ValueError):
        return None
    if abs(int(time.time()) - ts_val) > _FLEET_REPLAY_WINDOW_SEC:
        return None

    peer = peers_map[pid]
    secret_hex = str(peer.get("secret_hex") or "")
    if len(secret_hex) != 64:
        return None
    try:
        expected = compute_fleet_signature(secret_hex, str(ts_val), method, path, body_bytes)
    except ValueError:
        return None
    if not hmac.compare_digest(expected, (sig_hex or "").strip().lower()):
        return None
    return peer


def get_or_create_fleet_identity(conn, device_name: str = "Midio") -> dict[str, Any]:
    """Henter boksens unike flåte-ID og liste over sammenkoblede Midio-naboer fra app_settings."""
    with conn.cursor() as cur:
        cur.execute("SELECT value_json FROM app_settings WHERE key = 'fleet_config'")
        row = cur.fetchone()
    cfg = (row["value_json"] if row else None) or {}
    if isinstance(cfg, str):
        try:
            cfg = json.loads(cfg)
        except ValueError:
            cfg = {}
    if not isinstance(cfg, dict):
        cfg = {}

    self_id = str(cfg.get("self_id") or "").strip()
    if not _PEER_ID_RE.match(self_id):
        self_id = f"midio-{secrets.token_hex(6)}"
        cfg["self_id"] = self_id
        cfg.setdefault("peers", {})
        save_fleet_config(conn, cfg)

    if not isinstance(cfg.get("peers"), dict):
        cfg["peers"] = {}
    return cfg


def save_fleet_config(conn, cfg: dict[str, Any]) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO app_settings (key, value_json, updated_at)
            VALUES ('fleet_config', %s::jsonb, NOW())
            ON CONFLICT (key) DO UPDATE SET
                value_json = EXCLUDED.value_json,
                updated_at = NOW()
            """,
            (json.dumps(cfg),),
        )
    conn.commit()


_LAN_UNVERIFIED_SSL_CTX = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
_LAN_UNVERIFIED_SSL_CTX.check_hostname = False
_LAN_UNVERIFIED_SSL_CTX.verify_mode = ssl.CERT_NONE


def call_peer_json(
    host_or_ip: str,
    path: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    self_id: str = "",
    secret_hex: str = "",
    timeout: float = 4.5,
) -> dict[str, Any]:
    """Kaller en annen Midio-boks på LAN (kobler direkte mot verifisert LAN-IP med Host-header mot DNS-rebinding)."""
    clean_host, lan_ip, port = resolve_and_validate_lan_peer(host_or_ip)
    body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else b""

    headers: dict[str, str] = {
        "Host": clean_host if port in {80, 443} else f"{clean_host}:{port}",
        "Accept": "application/json",
        "User-Agent": "MidioFleet/2.5",
    }
    if payload is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    if "/pair-accept" in path:
        headers["X-Midio-Fleet-Pair"] = "1"

    if self_id and len(secret_hex) == 64:
        ts_str = str(int(time.time()))
        headers["X-Midio-Fleet-Id"] = self_id
        headers["X-Midio-Fleet-Ts"] = ts_str
        headers["X-Midio-Fleet-Sig"] = compute_fleet_signature(secret_hex, ts_str, method, path, body_bytes)

    # Prøv lokal HTTPS (443) først ved paring/kloning så Admin-PIN aldri sendes i klartekst over LAN, fallback til HTTP for kun status
    schemes = (
        ("https", "http")
        if (
            port == 443
            or "/pair-accept" in path
            or "/clone-receive" in path
            or "/config-sync" in path
            or "/usbip-release" in path
            or "/audiobook-sync" in path
            or "/remote-exec" in path
        )
        else ("http", "https")
    )
    last_err = "Fikk ikke svar fra Midio-boksen."

    for scheme in schemes:
        eff_port = 443 if (scheme == "https" and port == 80) else port
        url = f"{scheme}://{lan_ip}:{eff_port}{path}"
        req = urllib.request.Request(url, data=body_bytes if method.upper() != "GET" else None, headers=headers, method=method.upper())
        ctx = None
        if scheme == "https":
            # Møteroms-/LAN-bokser har typisk lokalt selvsignert sertifikat (.local); autentisering sikres av Admin-PIN / 256-bit HMAC
            ctx = _LAN_UNVERIFIED_SSL_CTX
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                raw = resp.read(2_097_152)
                parsed = json.loads(raw.decode("utf-8", errors="replace"))
                if isinstance(parsed, dict):
                    return parsed
        except urllib.error.HTTPError as exc:
            try:
                err_body = json.loads(exc.read(65536).decode("utf-8", errors="replace"))
                if isinstance(err_body, dict) and err_body.get("error"):
                    raise ValidationError(str(err_body["error"])) from exc
            except ValidationError:
                raise
            except Exception:
                pass
            last_err = f"HTTP {exc.code} fra {clean_host}"
            if exc.code in {400, 401, 403, 429}:
                break
        except Exception as exc:
            last_err = str(exc)[:140]
            continue

    raise ValidationError(last_err)
