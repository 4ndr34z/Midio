"""Zero Trust «Del i flåte»-synkronisering av NAS-lagring og USB over Ethernet mellom sammenkoblede Midio-enheter.

All overføring skjer kun mellom eksplisitt sammenkoblede Midio-enheter på privat LAN / WireGuard
over HTTPS signert med 256-bits HMAC-SHA256 og tidsstempel-replayvern.
Mål-boksens vertsnavn, Admin-PIN, SECRET_KEY og TLS-sertifikater røres aldri.
"""

from __future__ import annotations

import json
import logging
import socket
from typing import Any

from app.hostd_client import hostd_rpc
from app.services.audiobooks import (
    load_audiobook_nas_config,
    validate_and_save_audiobook_nas_config,
)
from app.services.fleet_discovery import call_peer_json, get_or_create_fleet_identity
from app.services.movies import (
    clear_movie_nas_enabled,
    load_movie_nas_config,
    save_movie_nas_config,
)
from app.services.nas_music import (
    decrypt_nas_secret,
    encrypt_nas_secret,
    load_music_smb_config,
    load_nas_config,
    validate_and_save_music_smb_config,
    validate_nas_base_url,
)
from app.validators import ValidationError

logger = logging.getLogger("midio.fleet_config_sync")

FLEET_SHARE_PREF_KEYS: tuple[str, ...] = (
    "music_smb",
    "audiobook_nas",
    "movie_nas",
    "nas_music",
    "usbip",
    "nfs_server",
)

VALID_SYNC_SECTIONS = frozenset({
    "music_smb",
    "audiobook_nas",
    "movie_nas",
    "nas_music",
    "usbip",
    "nfs_peer_share",
})


def load_fleet_share_prefs(conn: Any) -> dict[str, bool]:
    with conn.cursor() as cur:
        cur.execute("SELECT value_json FROM app_settings WHERE key = 'fleet_share_prefs' LIMIT 1")
        row = cur.fetchone()
    raw = (row.get("value_json") if isinstance(row, dict) else (row[0] if row else None)) or {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = {}
    if not isinstance(raw, dict):
        raw = {}
    return {k: bool(raw.get(k, False)) for k in FLEET_SHARE_PREF_KEYS}


def save_fleet_share_prefs(conn: Any, updates: dict[str, Any]) -> dict[str, bool]:
    prefs = load_fleet_share_prefs(conn)
    for k in FLEET_SHARE_PREF_KEYS:
        if k in updates and updates[k] is not None:
            prefs[k] = bool(updates[k])
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO app_settings (key, value_json, updated_at)
            VALUES ('fleet_share_prefs', %s::jsonb, NOW())
            ON CONFLICT (key) DO UPDATE SET
                value_json = EXCLUDED.value_json,
                updated_at = NOW()
            """,
            (json.dumps(prefs, ensure_ascii=False),),
        )
    conn.commit()
    return prefs


def _detect_own_lan_host_and_name() -> tuple[str, str]:
    nfs_resp = hostd_rpc({"cmd": "nfs_server_status", "refresh": False}, timeout=4.0)
    nfs_st = nfs_resp.get("nfs_server") if nfs_resp.get("ok") else {}
    lan_ips = list((nfs_st or {}).get("lan_ips") or [])
    host_loc = str((nfs_st or {}).get("hostname_local") or "")
    id_resp = hostd_rpc({"cmd": "device_identity_get"}, timeout=3.0)
    ident = id_resp.get("identity") if id_resp.get("ok") else {}
    disp_name = str((ident or {}).get("display_name") or "Midio")
    if not host_loc:
        host_loc = str((ident or {}).get("hostname_local") or f"{socket.gethostname().split('.')[0]}.local")
    primary_host = lan_ips[0] if lan_ips else host_loc
    return primary_host, disp_name


def _serialize_single_smb_entry(c: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(c.get("id") or "").strip(),
        "label": str(c.get("label") or "").strip(),
        "enabled": bool(c.get("enabled", False)),
        "protocol": str(c.get("protocol") or "smb").strip().lower(),
        "auth_mode": str(c.get("auth_mode") or "anonymous").strip().lower(),
        "host": str(c.get("host") or "").strip(),
        "share": str(c.get("share") or "").strip(),
        "subdir": str(c.get("subdir") or "").strip(),
        "username": str(c.get("username") or "").strip(),
        "password": decrypt_nas_secret(str(c.get("password_enc") or "")),
        "domain": str(c.get("domain") or "").strip(),
        "smb_version": str(c.get("smb_version") or "auto").strip().lower(),
    }


def _serialize_smb_or_nfs_cfg(cfg: dict[str, Any]) -> dict[str, Any]:
    raw_conns = cfg.get("connections") if isinstance(cfg.get("connections"), list) else []
    conns = [_serialize_single_smb_entry(c) for c in raw_conns if isinstance(c, dict)]
    base = _serialize_single_smb_entry(cfg)
    base.pop("id", None)
    base["connections"] = conns
    return base


def build_local_fleet_sync_payload(
    conn: Any,
    sections: list[str],
    *,
    usbip_override: list[dict[str, Any]] | None = None,
    nfs_peer_share: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Bygger signerbart synk-payload for valgte NAS- og USB over Ethernet-seksjoner."""
    clean_secs = [s for s in sections if s in VALID_SYNC_SECTIONS]
    own_host, own_name = _detect_own_lan_host_and_name()
    payload: dict[str, Any] = {
        "sender_host": own_host,
        "sender_name": own_name,
        "sections": clean_secs,
    }

    if "music_smb" in clean_secs:
        payload["music_smb"] = _serialize_smb_or_nfs_cfg(load_music_smb_config(conn))

    if "audiobook_nas" in clean_secs:
        payload["audiobook_nas"] = _serialize_smb_or_nfs_cfg(load_audiobook_nas_config(conn))

    if "movie_nas" in clean_secs:
        payload["movie_nas"] = _serialize_smb_or_nfs_cfg(load_movie_nas_config(conn))

    if "nas_music" in clean_secs:
        nm = load_nas_config(conn)
        srvs = [
            {
                "id": str(s.get("id") or ""),
                "enabled": bool(s.get("enabled", False)),
                "provider": str(s.get("provider") or "subsonic").strip().lower(),
                "server_label": str(s.get("server_label") or "NAS Musikk").strip()[:64],
                "base_url": str(s.get("base_url") or "").strip(),
                "username": str(s.get("username") or "").strip()[:120],
                "password": decrypt_nas_secret(str(s.get("secret_enc") or "")),
                "verify_tls": bool(s.get("verify_tls", False)),
            }
            for s in (nm.get("servers") or [])
            if isinstance(s, dict)
        ]
        payload["nas_music"] = {
            "enabled": bool(nm.get("enabled", False)),
            "provider": str(nm.get("provider") or "subsonic").strip().lower(),
            "server_label": str(nm.get("server_label") or "NAS Musikk").strip()[:64],
            "base_url": str(nm.get("base_url") or "").strip(),
            "username": str(nm.get("username") or "").strip()[:120],
            "password": decrypt_nas_secret(str(nm.get("secret_enc") or "")),
            "verify_tls": bool(nm.get("verify_tls", False)),
            "active_server_id": str(nm.get("active_server_id") or ""),
            "servers": srvs,
        }

    if "nfs_peer_share" in clean_secs and isinstance(nfs_peer_share, dict):
        payload["nfs_peer_share"] = {
            "target": str(nfs_peer_share.get("target") or "").strip().lower(),
            "host": str(nfs_peer_share.get("host") or own_host).strip(),
            "export_path": str(nfs_peer_share.get("export_path") or "").strip(),
            "enabled": bool(nfs_peer_share.get("enabled", True)),
        }

    if "usbip" in clean_secs:
        if usbip_override is not None:
            payload["usbip_items"] = list(usbip_override)
        else:
            u_resp = hostd_rpc({"cmd": "usbip_status", "refresh": True, "discover_fleet": False}, timeout=8.0)
            u_st = u_resp.get("usbip") if u_resp.get("ok") else {}
            items: list[dict[str, Any]] = []
            tcp_port = int((u_st or {}).get("tcp_port") or 3240)
            # 1. Lokalt eksporterte USB-enheter på denne boksen (tilbys med senderens LAN-IP)
            if (u_st or {}).get("server_enabled") and (u_st or {}).get("exported_devices"):
                for ex in (u_st or {}).get("exported_devices") or []:
                    items.append({
                        "host": own_host,
                        "port": tcp_port,
                        "busid": str(ex.get("busid") or ""),
                        "vid_pid": str(ex.get("vid_pid") or ""),
                        "label": str(ex.get("label") or ""),
                        "category": str(ex.get("category") or "other"),
                        "peer_name": own_name,
                        "source_is_server": True,
                        "attach_now": False,
                        "auto_reconnect": False,
                    })
            # 2. Eksterne USB/IP-klienttilkoblinger bokmerket på denne boksen
            for imp in (u_st or {}).get("desired_imports") or []:
                items.append({
                    "host": str(imp.get("host") or ""),
                    "port": int(imp.get("port") or 3240),
                    "busid": str(imp.get("busid") or ""),
                    "vid_pid": str(imp.get("vid_pid") or ""),
                    "label": str(imp.get("label") or ""),
                    "category": str(imp.get("category") or "other"),
                    "peer_name": str(imp.get("peer_name") or own_name),
                    "source_is_server": False,
                    "attach_now": False,
                    "auto_reconnect": False,
                })
            payload["usbip_items"] = items

    return payload


def apply_incoming_fleet_config_sync(
    conn: Any,
    payload: dict[str, Any],
    *,
    sender_peer: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validerer og aktiverer mottatt NAS- og USB/IP-konfigurasjon på denne Midio-enheten."""
    if not isinstance(payload, dict):
        raise ValidationError("Ugyldig flåtekonfigurasjon.")

    applied: dict[str, Any] = {}
    warnings: list[str] = []
    raw_secs = payload.get("sections") if isinstance(payload.get("sections"), list) else []
    secs = [str(s).strip().lower() for s in raw_secs if str(s).strip().lower() in VALID_SYNC_SECTIONS]

    def _apply_synced_mounts(mount_cmd: str, unmount_cmd: str, mp: dict[str, Any], label_nb: str, timeout_s: float) -> None:
        op = str(mp.get("op") or "")
        boot_list = mp.get("boot_connections") if isinstance(mp.get("boot_connections"), list) else None
        if op == "sync_all" and boot_list is not None:
            hostd_rpc({"cmd": unmount_cmd, "boot_connections": boot_list}, timeout=12.0)
            for item in boot_list:
                m_res = hostd_rpc({"cmd": mount_cmd, "config": item, "boot_connections": boot_list}, timeout=timeout_s)
                if not m_res.get("ok"):
                    warnings.append(f"{label_nb} lagret, men montering feilet: {m_res.get('error', '')}")
        elif mp.get("enabled") and mp.get("host") and mp.get("share"):
            m_res = hostd_rpc({"cmd": mount_cmd, "config": mp, "boot_connections": boot_list}, timeout=timeout_s)
            if not m_res.get("ok"):
                warnings.append(f"{label_nb} lagret, men montering feilet: {m_res.get('error', '')}")
        else:
            hostd_rpc({"cmd": unmount_cmd, "slot_id": mp.get("slot_id", ""), "boot_connections": boot_list}, timeout=10.0)

    if "music_smb" in secs and isinstance(payload.get("music_smb"), dict):
        cfg_in = payload["music_smb"]
        _stored, mount_payload = validate_and_save_music_smb_config(conn, cfg_in)
        _apply_synced_mounts("music_smb_mount", "music_smb_unmount", mount_payload, "Musikk-NAS", 22.0)
        applied["music_smb"] = True

    if "audiobook_nas" in secs and isinstance(payload.get("audiobook_nas"), dict):
        cfg_in = payload["audiobook_nas"]
        _stored, mount_payload = validate_and_save_audiobook_nas_config(conn, cfg_in)
        _apply_synced_mounts("audiobook_nas_mount", "audiobook_nas_unmount", mount_payload, "Lydbok-NAS", 20.0)
        applied["audiobook_nas"] = True

    if "movie_nas" in secs and isinstance(payload.get("movie_nas"), dict):
        cfg_in = payload["movie_nas"]
        has_conns = isinstance(cfg_in.get("connections"), list)
        if has_conns or (bool(cfg_in.get("enabled")) and str(cfg_in.get("host") or "").strip() and str(cfg_in.get("share") or "").strip()):
            _stored, mount_payload = save_movie_nas_config(conn, cfg_in)
            _apply_synced_mounts("movie_nas_mount", "movie_nas_unmount", mount_payload, "Film-NAS", 26.0)
        else:
            clear_movie_nas_enabled(conn)
            hostd_rpc({"cmd": "movie_nas_unmount"}, timeout=12.0)
        applied["movie_nas"] = True

    if "nas_music" in secs and isinstance(payload.get("nas_music"), dict):
        from app.services.nas_music import mutate_nas_music_store

        nm_in = payload["nas_music"]
        existing = load_nas_config(conn)
        new_nm, _ = mutate_nas_music_store(existing, nm_in, test_now=False)
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO app_settings (key, value_json, updated_at)
                VALUES ('nas_music_config', %s::jsonb, NOW())
                ON CONFLICT (key) DO UPDATE SET value_json = EXCLUDED.value_json, updated_at = NOW()
                """,
                (json.dumps(new_nm, ensure_ascii=False),),
            )
        conn.commit()
        applied["nas_music"] = True

    if "nfs_peer_share" in secs and isinstance(payload.get("nfs_peer_share"), dict):
        nps = payload["nfs_peer_share"]
        tgt = str(nps.get("target") or "").strip().lower()
        peer_ip = str((sender_peer or {}).get("last_ip") or nps.get("host") or "").strip()
        exp_clean = str(nps.get("export_path") or "").strip().lstrip("/")
        en_flag = bool(nps.get("enabled", True))
        if tgt in {"music", "audiobooks", "movies"} and peer_ip and exp_clean:
            existing_map = {
                "music": load_music_smb_config,
                "audiobooks": load_audiobook_nas_config,
                "movies": load_movie_nas_config,
            }
            cur_store = existing_map[tgt](conn)
            match_id = ""
            for c in cur_store.get("connections") or []:
                if c.get("protocol") == "nfs" and c.get("host") == peer_ip and c.get("share") == exp_clean:
                    match_id = str(c.get("id") or "")
                    break
            nfs_cfg: dict[str, Any] = {
                "action": ("upsert" if match_id else "add") if en_flag else ("disconnect" if match_id else "disconnect"),
                "id": match_id,
                "enabled": en_flag,
                "protocol": "nfs",
                "auth_mode": "anonymous",
                "host": peer_ip,
                "share": exp_clean,
                "subdir": "",
            }
            if tgt == "music":
                if en_flag or match_id:
                    _st, mp = validate_and_save_music_smb_config(conn, nfs_cfg)
                    _apply_synced_mounts("music_smb_mount", "music_smb_unmount", mp, "Musikk-NFS", 20.0)
            elif tgt == "audiobooks":
                if en_flag or match_id:
                    _st, mp = validate_and_save_audiobook_nas_config(conn, nfs_cfg)
                    _apply_synced_mounts("audiobook_nas_mount", "audiobook_nas_unmount", mp, "Lydbok-NFS", 20.0)
            elif tgt == "movies":
                if en_flag:
                    _st, mp = save_movie_nas_config(conn, nfs_cfg)
                    _apply_synced_mounts("movie_nas_mount", "movie_nas_unmount", mp, "Film-NFS", 24.0)
                elif match_id:
                    mp = clear_movie_nas_enabled(conn, slot_id=match_id)
                    _apply_synced_mounts("movie_nas_mount", "movie_nas_unmount", mp, "Film-NFS", 14.0)
            applied["nfs_peer_share"] = tgt

    if "usbip" in secs and isinstance(payload.get("usbip_items"), list):
        u_res = hostd_rpc(
            {"cmd": "usbip_sync_fleet_imports", "items": payload["usbip_items"]},
            timeout=20.0,
        )
        if u_res.get("ok"):
            applied["usbip"] = int((u_res.get("usbip") or {}).get("applied_count", len(payload["usbip_items"])))
        else:
            warnings.append(str(u_res.get("error") or "Kunne ikke oppdatere USB/IP-flåteliste."))

    return {"ok": True, "applied": applied, "warnings": warnings}


def broadcast_fleet_config_to_peers(
    conn: Any,
    payload: dict[str, Any],
    *,
    target_peer_id: str = "all",
    attach_server_usbip_on_first_peer: bool = True,
) -> dict[str, Any]:
    """Sender signert konfigurasjonspakke til én eller alle sammenkoblede Midio-enheter i flåten."""
    fleet_cfg = get_or_create_fleet_identity(conn)
    self_id = str(fleet_cfg.get("self_id") or "")
    peers_map: dict[str, dict[str, Any]] = fleet_cfg.get("peers") or {}

    if not peers_map:
        return {"ok": True, "synced_peers": [], "failed_peers": [], "peer_count": 0}

    want_all = not target_peer_id or target_peer_id == "all"
    selected: list[tuple[str, dict[str, Any]]] = []
    for pid, peer in peers_map.items():
        if not isinstance(peer, dict):
            continue
        if want_all or pid == target_peer_id:
            selected.append((pid, peer))

    if not selected:
        raise ValidationError("Fant ikke valgt sammenkoblet Midio-enhet i flåten.")

    synced_names: list[str] = []
    failed: list[dict[str, str]] = []

    for idx, (_pid, peer) in enumerate(selected):
        target_host = str(peer.get("last_ip") or peer.get("host") or peer.get("hostname_local") or "").strip()
        disp = str(peer.get("display_name") or target_host)
        secret_hex = str(peer.get("secret_hex") or "")
        if not target_host or len(secret_hex) != 64:
            continue

        peer_payload = json.loads(json.dumps(payload))
        # Dersom avsenderen deler en fysisk USB-enhet fra seg selv (source_is_server=True),
        # kan første mål-boks koble den til direkte (mens eventuelle øvrige bokser får den som 1-klikks bokmerke)
        if attach_server_usbip_on_first_peer and isinstance(peer_payload.get("usbip_items"), list):
            for uitem in peer_payload["usbip_items"]:
                if isinstance(uitem, dict) and uitem.get("source_is_server") and not uitem.get("remove"):
                    if idx == 0 and uitem.get("attach_on_peer", True):
                        uitem["attach_now"] = True
                        uitem["auto_reconnect"] = True

        try:
            res = call_peer_json(
                target_host,
                "/api/player/fleet/config-sync",
                method="POST",
                payload=peer_payload,
                self_id=self_id,
                secret_hex=secret_hex,
                timeout=26.0,
            )
            if res.get("ok"):
                synced_names.append(disp)
            else:
                failed.append({"peer": disp, "error": str(res.get("error") or "Avvist av mottaker.")})
        except Exception as exc:
            failed.append({"peer": disp, "error": str(exc)[:140]})

    return {
        "ok": len(synced_names) > 0 or len(failed) == 0,
        "synced_peers": synced_names,
        "failed_peers": failed,
        "peer_count": len(selected),
    }


def release_usbip_on_fleet_peers(conn: Any, *, host: str, port: int, busid: str) -> list[str]:
    """Ber sammenkoblede Midio-enheter frigjøre en eksklusiv USB/IP-enhet før denne boksen kobler den til."""
    fleet_cfg = get_or_create_fleet_identity(conn)
    self_id = str(fleet_cfg.get("self_id") or "")
    peers_map: dict[str, dict[str, Any]] = fleet_cfg.get("peers") or {}
    if not peers_map:
        return []

    imp_id = f"{host}:{int(port or 3240)}/{busid}"
    released_on: list[str] = []
    for peer in peers_map.values():
        if not isinstance(peer, dict):
            continue
        target_host = str(peer.get("last_ip") or peer.get("host") or peer.get("hostname_local") or "").strip()
        secret_hex = str(peer.get("secret_hex") or "")
        if not target_host or len(secret_hex) != 64:
            continue
        try:
            res = call_peer_json(
                target_host,
                "/api/player/fleet/usbip-release",
                method="POST",
                payload={"import_id": imp_id},
                self_id=self_id,
                secret_hex=secret_hex,
                timeout=6.0,
            )
            if res.get("ok"):
                released_on.append(str(peer.get("display_name") or target_host))
        except Exception:
            continue
    return released_on
