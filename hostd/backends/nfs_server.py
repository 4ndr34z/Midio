"""Midio NFS NAS-tjener og USB-lagringsdeling (NFSv3 / NFSv4).

Lar enhver Midio-enhet fungere som en sikker lokal NAS over NFS:
- Deler ut valgfrie lokale mapper (Felles NAS-lagring, Filmer, Musikk, Lydbøker, Bilder) under /nfs/<mappe>.
- Oppdager, monterer (inkludert auto-montering ved tilkobling) og deler tilkoblede USB-lagringsenheter
  (både fysiske USB-disker/minnepenner og USB/IP-tilkoblede disker) under /nfs/usb/<navn>.
- Beskytter alltid system-/oppstartspartisjoner og håndhever Zero Trust-brannmur (LAN + WireGuard eller IP/CIDR-hviteliste).
- Annonserer aktive NFS-delinger i Midio-flåten (/api/player/fleet/hello) slik at andre Midio-enheter kan koble til med 1 klikk.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import socket
import subprocess
import threading
import time
from typing import Any, Callable
import urllib.request

from hostd.hooks.manage_nfs_server import (
    LOCAL_SHARE_DEFS,
    LOCAL_SHARES_BY_ID,
    NFS_PORT,
    normalize_allowed_cidrs,
)

logger = logging.getLogger("midio.nfs_server")

HOOK_PATH_PROD = Path("/opt/midio/hostd/hooks/manage_nfs_server.py")
HOOK_PATH_LOCAL = Path(__file__).resolve().parents[1] / "hooks" / "manage_nfs_server.py"


def _default_local_shares_config() -> dict[str, dict[str, Any]]:
    return {
        defn["id"]: {
            "enabled": defn["id"] == "shared",
            "mode": defn["default_mode"],
        }
        for defn in LOCAL_SHARE_DEFS
    }


class NfsServerManager:
    """Administrerer Midios innebygde NFS NAS-tjener, USB-diskmontering og flåteoppdagelse."""

    def __init__(
        self,
        state_dir: Path,
        is_simulator: bool = False,
        on_state_change: Callable[[], None] | None = None,
        get_fleet_peers: Callable[[], list[dict[str, Any]]] | None = None,
    ) -> None:
        self.state_dir = state_dir
        self.is_simulator = is_simulator
        self._on_state_change = on_state_change
        self._get_fleet_peers = get_fleet_peers
        self._lock = threading.RLock()
        self._cfg_path = self.state_dir / "nfs_server_config.json"

        self._cfg: dict[str, Any] = {
            "server_enabled": False,
            "access_mode": "lan_wg",  # "lan_wg" | "allowlist"
            "allowed_cidrs": [],
            "auto_share_usb": True,
            "auto_usb_mode": "rw",  # "rw" | "ro"
            "local_shares": _default_local_shares_config(),
            "usb_shares": {},  # vol_id -> {"enabled": bool, "mode": "rw"|"ro", "label": str, "slug": str}
        }
        self._last_hook_status: dict[str, Any] = {}
        self._last_status_mono = 0.0
        self._last_block_fp = ""
        self._last_error = ""
        self._warnings: list[str] = []
        self._last_seen_usb_ids: set[str] = set()

        # Simulator-tilstand
        self._sim_usb_mounted = True
        self._sim_service_running = False

        self._load_config()
        self._stop_event = threading.Event()
        self._watchdog_thread = threading.Thread(
            target=self._watchdog_loop,
            name="midio-nfs-watchdog",
            daemon=True,
        )
        self._watchdog_thread.start()

    # ------------------------------------------------------------------
    # Konfigurasjonslagring
    # ------------------------------------------------------------------
    def _load_config(self) -> None:
        if not self._cfg_path.is_file():
            return
        try:
            raw = json.loads(self._cfg_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return
            self._cfg["server_enabled"] = bool(raw.get("server_enabled", False))
            mode = str(raw.get("access_mode") or "lan_wg").strip().lower()
            self._cfg["access_mode"] = mode if mode in {"lan_wg", "allowlist"} else "lan_wg"
            try:
                self._cfg["allowed_cidrs"] = normalize_allowed_cidrs(raw.get("allowed_cidrs") or [])
            except ValueError:
                self._cfg["allowed_cidrs"] = []
            self._cfg["auto_share_usb"] = bool(raw.get("auto_share_usb", True))
            self._cfg["auto_usb_mode"] = "ro" if str(raw.get("auto_usb_mode") or "rw").lower() == "ro" else "rw"

            loaded_local = _default_local_shares_config()
            raw_loc = raw.get("local_shares")
            if isinstance(raw_loc, dict):
                for sid, defn in LOCAL_SHARES_BY_ID.items():
                    entry = raw_loc.get(sid)
                    if isinstance(entry, dict):
                        loaded_local[sid] = {
                            "enabled": bool(entry.get("enabled", sid == "shared")),
                            "mode": "rw" if str(entry.get("mode") or defn["default_mode"]).lower() == "rw" else "ro",
                        }
            self._cfg["local_shares"] = loaded_local

            loaded_usb: dict[str, dict[str, Any]] = {}
            raw_usb = raw.get("usb_shares")
            if isinstance(raw_usb, dict):
                for vid, uentry in list(raw_usb.items())[:64]:
                    if isinstance(uentry, dict) and str(vid).strip():
                        loaded_usb[str(vid).strip()] = {
                            "enabled": bool(uentry.get("enabled", True)),
                            "mode": "ro" if str(uentry.get("mode") or "rw").lower() == "ro" else "rw",
                            "label": str(uentry.get("label") or "")[:96],
                            "slug": str(uentry.get("slug") or "")[:42],
                        }
            self._cfg["usb_shares"] = loaded_usb
        except Exception as exc:
            logger.warning("Kunne ikke lese nfs_server_config.json: %s", exc)

    def _save_config(self) -> None:
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            tmp = self._cfg_path.with_suffix(".tmp")
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self._cfg, fh, indent=2, ensure_ascii=False)
            tmp.replace(self._cfg_path)
        except Exception as exc:
            logger.warning("Kunne ikke lagre nfs_server_config.json: %s", exc)

    def _notify_change(self) -> None:
        if self._on_state_change is not None:
            try:
                self._on_state_change()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Privilegert hook-kall & Simulator
    # ------------------------------------------------------------------
    def _hook_script(self) -> Path:
        return HOOK_PATH_PROD if HOOK_PATH_PROD.is_file() else HOOK_PATH_LOCAL

    def _call_hook(
        self,
        action: str,
        payload: dict[str, Any] | None = None,
        timeout: float = 18.0,
    ) -> dict[str, Any]:
        if self.is_simulator:
            return self._simulate_hook(action, payload or {})

        script = self._hook_script()
        cmd = ["sudo", "-n", "/usr/bin/python3", str(script), action]
        stdin_str = json.dumps(payload, ensure_ascii=False) if payload is not None else None
        try:
            res = subprocess.run(
                cmd,
                input=stdin_str,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"Tidsavbrudd mot manage_nfs_server.py ({action})."}
        except OSError as exc:
            return {"ok": False, "error": f"Kunne ikke kjøre manage_nfs_server.py: {exc}"}

        raw_out = (res.stdout or "").strip()
        if raw_out:
            last_line = raw_out.splitlines()[-1]
            try:
                parsed = json.loads(last_line)
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                pass
        err = (res.stderr or raw_out or f"manage_nfs_server.py ({action}) feilet (kode {res.returncode}).").strip()
        return {"ok": False, "error": err[:240]}

    def _simulate_hook(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        if action == "usb-mount":
            req_id = str(payload.get("id") or payload.get("kname") or "")
            if req_id not in {"uuid:SIM-USB-T7-001", "sda1"}:
                return {"ok": False, "error": "Fant ikke den valgte USB-lagringsenheten."}
            self._sim_usb_mounted = True
        elif action == "usb-unmount":
            req_id = str(payload.get("id") or payload.get("kname") or "")
            if req_id in {"uuid:SIM-USB-T7-001", "sda1"}:
                self._sim_usb_mounted = False
        elif action == "apply":
            self._sim_service_running = bool(payload.get("enabled", False))
            if self._sim_service_running:
                ucfg = (payload.get("usb_shares") or {}).get("uuid:SIM-USB-T7-001")
                want_usb = bool(ucfg.get("enabled")) if isinstance(ucfg, dict) else bool(payload.get("auto_share_usb", True))
                if want_usb:
                    self._sim_usb_mounted = True

        active_paths: set[str] = set()
        if self._sim_service_running:
            for sid, defn in LOCAL_SHARES_BY_ID.items():
                if bool((self._cfg["local_shares"].get(sid) or {}).get("enabled")):
                    active_paths.add(str(defn["export_path"]))
            u_entry = self._cfg["usb_shares"].get("uuid:SIM-USB-T7-001")
            usb_on = bool(u_entry.get("enabled")) if isinstance(u_entry, dict) else bool(self._cfg["auto_share_usb"])
            if usb_on and self._sim_usb_mounted:
                active_paths.add("/nfs/usb/samsung-t7")

        sim_local: list[dict[str, Any]] = []
        for defn in LOCAL_SHARE_DEFS:
            # Sørg for at simulatormapper finnes under state_dir
            sim_dir = self.state_dir / "sim-nfs" / defn["id"]
            sim_dir.mkdir(parents=True, exist_ok=True)
            exp_p = str(defn["export_path"])
            sim_local.append({
                "id": defn["id"],
                "slug": defn["slug"],
                "label_nb": defn["label_nb"],
                "label_en": defn["label_en"],
                "category": defn["category"],
                "source_path": str(sim_dir),
                "export_path": exp_p,
                "default_mode": defn["default_mode"],
                "exported": exp_p in active_paths,
            })

        sim_usb = [
            {
                "id": "uuid:SIM-USB-T7-001",
                "kname": "sda1",
                "dev_path": "/dev/sda1",
                "label": "Samsung T7 1TB",
                "fs_label": "Samsung_T7",
                "hw_model": "Samsung PSSD T7",
                "fstype": "exfat",
                "uuid": "SIM-USB-T7-001",
                "slug": "samsung-t7",
                "mounted": self._sim_usb_mounted,
                "mountpoint": "/media/midio/samsung-t7" if self._sim_usb_mounted else "",
                "managed_mount": self._sim_usb_mounted,
                "read_only_hw": False,
                "total_bytes": 1_000_204_886_016,
                "used_bytes": 284_500_000_000 if self._sim_usb_mounted else 0,
                "free_bytes": 715_704_886_016 if self._sim_usb_mounted else 0,
                "export_path": "/nfs/usb/samsung-t7",
                "exported": "/nfs/usb/samsung-t7" in active_paths,
            }
        ]

        return {
            "ok": True,
            "installed": True,
            "service_running": bool(self._sim_service_running and active_paths),
            "firewall_active": bool(self._sim_service_running and active_paths),
            "nfs_port": NFS_PORT,
            "hostname": "midio-sim",
            "lan_ips": ["192.168.16.74"],
            "local_disk": {
                "total_bytes": 64_000_000_000,
                "used_bytes": 14_200_000_000,
                "free_bytes": 49_800_000_000,
            },
            "local_shares": sim_local,
            "usb_devices": sim_usb,
            "active_export_paths": sorted(active_paths),
            "warnings": [],
        }

    # ------------------------------------------------------------------
    # Synkronisering mellom konfigurasjon og kjerne/nfs-server
    # ------------------------------------------------------------------
    def _apply_Locked(self) -> tuple[bool, str, dict[str, Any]]:
        payload = {
            "enabled": bool(self._cfg["server_enabled"]),
            "access_mode": self._cfg["access_mode"],
            "allowed_cidrs": list(self._cfg["allowed_cidrs"]),
            "auto_share_usb": bool(self._cfg["auto_share_usb"]),
            "auto_usb_mode": self._cfg["auto_usb_mode"],
            "local_shares": self._cfg["local_shares"],
            "usb_shares": self._cfg["usb_shares"],
        }
        res = self._call_hook("apply", payload, timeout=24.0)
        if not res.get("ok"):
            err = str(res.get("error") or "Kunne ikke oppdatere NFS NAS-tjener.")
            self._last_error = err
            return False, err, self._build_status_dict(self._last_hook_status)

        self._last_hook_status = res
        self._warnings = [str(w) for w in (res.get("warnings") or []) if str(w).strip()]
        self._last_error = ""
        self._last_seen_usb_ids = {str(d.get("id")) for d in (res.get("usb_devices") or []) if d.get("id")}
        return True, "", self._build_status_dict(res)

    def _build_status_dict(self, hook_st: dict[str, Any]) -> dict[str, Any]:
        raw_local = list(hook_st.get("local_shares") or [])
        if not raw_local:
            for defn in LOCAL_SHARE_DEFS:
                raw_local.append({
                    "id": defn["id"],
                    "slug": defn["slug"],
                    "label_nb": defn["label_nb"],
                    "label_en": defn["label_en"],
                    "category": defn["category"],
                    "source_path": str(defn["source"]),
                    "export_path": str(defn["export_path"]),
                    "default_mode": defn["default_mode"],
                    "exported": False,
                })

        hostname = str(hook_st.get("hostname") or socket.gethostname()).strip()
        host_local = hostname if hostname.endswith(".local") else f"{hostname}.local"
        lan_ips = list(hook_st.get("lan_ips") or [])
        primary_host = lan_ips[0] if lan_ips else host_local

        local_shares_out: list[dict[str, Any]] = []
        active_shares_summary: list[dict[str, Any]] = []

        for item in raw_local:
            sid = str(item.get("id") or "")
            scfg = self._cfg["local_shares"].get(sid) or {}
            enabled = bool(scfg.get("enabled", False))
            mode = "rw" if str(scfg.get("mode") or item.get("default_mode") or "ro").lower() == "rw" else "ro"
            exported = bool(item.get("exported"))
            exp_path = str(item.get("export_path") or f"/nfs/{item.get('slug', sid)}")
            enriched = {
                **item,
                "enabled": enabled,
                "mode": mode,
                "mount_uri_mdns": f"{host_local}:{exp_path}",
                "mount_uri_ip": f"{primary_host}:{exp_path}",
            }
            local_shares_out.append(enriched)
            if exported and self._cfg["server_enabled"]:
                active_shares_summary.append({
                    "id": sid,
                    "kind": "local",
                    "category": str(item.get("category") or sid),
                    "label": str(item.get("label_nb") or sid),
                    "label_en": str(item.get("label_en") or sid),
                    "export_path": exp_path,
                    "mode": mode,
                })

        usb_out: list[dict[str, Any]] = []
        for dev in hook_st.get("usb_devices") or []:
            vid = str(dev.get("id") or "")
            ucfg = self._cfg["usb_shares"].get(vid)
            if isinstance(ucfg, dict):
                enabled = bool(ucfg.get("enabled", False))
                mode = "rw" if str(ucfg.get("mode") or self._cfg["auto_usb_mode"]).lower() == "rw" else "ro"
            else:
                enabled = bool(self._cfg["auto_share_usb"])
                mode = str(self._cfg["auto_usb_mode"])
            if dev.get("read_only_hw"):
                mode = "ro"
            exported = bool(dev.get("exported"))
            exp_path = str(dev.get("export_path") or f"/nfs/usb/{dev.get('slug', 'usb')}")
            enriched_usb = {
                **dev,
                "enabled": enabled,
                "mode": mode,
                "mount_uri_mdns": f"{host_local}:{exp_path}",
                "mount_uri_ip": f"{primary_host}:{exp_path}",
            }
            usb_out.append(enriched_usb)
            if exported and self._cfg["server_enabled"]:
                active_shares_summary.append({
                    "id": vid,
                    "kind": "usb",
                    "category": "usb",
                    "label": str(dev.get("label") or "USB-lagring"),
                    "label_en": str(dev.get("label") or "USB Storage"),
                    "export_path": exp_path,
                    "mode": mode,
                })

        return {
            "installed": bool(hook_st.get("installed", False)),
            "server_enabled": bool(self._cfg["server_enabled"]),
            "service_running": bool(hook_st.get("service_running", False)),
            "firewall_active": bool(hook_st.get("firewall_active", False)),
            "nfs_port": int(hook_st.get("nfs_port") or NFS_PORT),
            "access_mode": self._cfg["access_mode"],
            "allowed_cidrs": list(self._cfg["allowed_cidrs"]),
            "auto_share_usb": bool(self._cfg["auto_share_usb"]),
            "auto_usb_mode": self._cfg["auto_usb_mode"],
            "hostname": hostname,
            "hostname_local": host_local,
            "lan_ips": lan_ips,
            "local_disk": hook_st.get("local_disk") or {"total_bytes": 0, "used_bytes": 0, "free_bytes": 0},
            "local_shares": local_shares_out,
            "usb_devices": usb_out,
            "active_shares": active_shares_summary,
            "warnings": list(self._warnings),
            "last_error": self._last_error,
        }

    # ------------------------------------------------------------------
    # Offentlig API for daemon & admin_api
    # ------------------------------------------------------------------
    def _usb_storage_fingerprint(self) -> str:
        """Lettvekts kjernefingeravtrykk uten sudo/subprosess for å oppdage USB-disk inn/ut."""
        if self.is_simulator:
            return f"sim:{int(self._sim_usb_mounted)}:{int(self._sim_service_running)}"
        parts: list[str] = []
        try:
            for ln in Path("/proc/partitions").read_text(encoding="utf-8", errors="ignore").splitlines()[2:]:
                cols = ln.split()
                if len(cols) >= 4 and not cols[3].startswith(("mmcblk", "loop", "ram", "zram")):
                    parts.append(f"p:{cols[3]}:{cols[2]}")
        except OSError:
            pass
        try:
            for ln in Path("/proc/mounts").read_text(encoding="utf-8", errors="ignore").splitlines():
                if "/media/midio" in ln or " /nfs/" in ln:
                    cols = ln.split()
                    if len(cols) >= 2:
                        parts.append(f"m:{cols[0]}:{cols[1]}")
        except OSError:
            pass
        return "|".join(parts)

    def status(self, refresh: bool = True) -> dict[str, Any]:
        with self._lock:
            now = time.monotonic()
            cur_fp = self._usb_storage_fingerprint()
            need_call = not self._last_hook_status
            if not need_call and refresh:
                if (now - self._last_status_mono) >= 1.5 or cur_fp != self._last_block_fp:
                    need_call = True
            if need_call:
                res = self._call_hook("status", timeout=10.0)
                self._last_status_mono = time.monotonic()
                self._last_block_fp = cur_fp
                if res.get("ok"):
                    self._last_hook_status = res
                elif not self._last_hook_status:
                    self._last_error = str(res.get("error") or "")
            return self._build_status_dict(self._last_hook_status)

    def public_fleet_summary(self) -> dict[str, Any]:
        """Ikke-sensitivt sammendrag for /api/player/fleet/hello slik at andre Midio-enheter ser delte NFS-mapper."""
        st = self.status(refresh=False)
        active = bool(st.get("server_enabled") and st.get("service_running"))
        return {
            "server_enabled": active,
            "nfs_port": int(st.get("nfs_port") or NFS_PORT),
            "shares": list(st.get("active_shares") or []) if active else [],
        }

    def configure_server(
        self,
        *,
        server_enabled: bool | None = None,
        access_mode: str | None = None,
        allowed_cidrs: Any = None,
        auto_share_usb: bool | None = None,
        auto_usb_mode: str | None = None,
    ) -> tuple[bool, str, dict[str, Any]]:
        with self._lock:
            new_enabled = self._cfg["server_enabled"] if server_enabled is None else bool(server_enabled)
            new_mode = self._cfg["access_mode"]
            if access_mode is not None:
                cand_m = str(access_mode).strip().lower()
                if cand_m not in {"lan_wg", "allowlist"}:
                    return False, "Ugyldig tilgangsmodus for NFS.", self.status(refresh=False)
                new_mode = cand_m

            new_cidrs = list(self._cfg["allowed_cidrs"])
            if allowed_cidrs is not None:
                try:
                    new_cidrs = normalize_allowed_cidrs(allowed_cidrs)
                except ValueError as exc:
                    return False, str(exc), self.status(refresh=False)

            if new_mode == "allowlist" and not new_cidrs:
                return (
                    False,
                    "Legg inn minst én gyldig IP-adresse eller subnett (f.eks. 192.168.16.0/24) i hvitelisten.",
                    self.status(refresh=False),
                )

            self._cfg["server_enabled"] = new_enabled
            self._cfg["access_mode"] = new_mode
            self._cfg["allowed_cidrs"] = new_cidrs
            if auto_share_usb is not None:
                self._cfg["auto_share_usb"] = bool(auto_share_usb)
            if auto_usb_mode is not None:
                self._cfg["auto_usb_mode"] = "ro" if str(auto_usb_mode).lower() == "ro" else "rw"

            self._save_config()
            ok, err, st = self._apply_Locked()
        self._notify_change()
        return ok, err, st

    def set_share_state(
        self,
        *,
        kind: str,
        share_id: str,
        enabled: bool | None = None,
        mode: str | None = None,
    ) -> tuple[bool, str, dict[str, Any]]:
        clean_kind = str(kind or "").strip().lower()
        clean_id = str(share_id or "").strip()
        if clean_kind not in {"local", "usb"} or not clean_id:
            return False, "Ugyldig delingstype eller ID.", self.status(refresh=False)

        with self._lock:
            if clean_kind == "local":
                if clean_id not in LOCAL_SHARES_BY_ID:
                    return False, f"Ukjent lokal mappe: {clean_id}", self.status(refresh=False)
                cur = dict(self._cfg["local_shares"].get(clean_id) or {})
                defn = LOCAL_SHARES_BY_ID[clean_id]
                new_en = bool(cur.get("enabled", False)) if enabled is None else bool(enabled)
                new_mode = str(cur.get("mode") or defn["default_mode"])
                if mode is not None:
                    new_mode = "rw" if str(mode).lower() == "rw" else "ro"
                self._cfg["local_shares"][clean_id] = {"enabled": new_en, "mode": new_mode}
                if new_en and not self._cfg["server_enabled"]:
                    self._cfg["server_enabled"] = True
            else:
                cur_st = self.status(refresh=True)
                usb_dev = next(
                    (d for d in (cur_st.get("usb_devices") or []) if d.get("id") == clean_id or d.get("kname") == clean_id),
                    None,
                )
                vol_id = str(usb_dev["id"]) if usb_dev else clean_id
                cur_u = dict(self._cfg["usb_shares"].get(vol_id) or {})
                default_en = bool(self._cfg["auto_share_usb"])
                new_en = bool(cur_u.get("enabled", default_en)) if enabled is None else bool(enabled)
                new_mode = str(cur_u.get("mode") or self._cfg["auto_usb_mode"])
                if mode is not None:
                    new_mode = "rw" if str(mode).lower() == "rw" else "ro"
                self._cfg["usb_shares"][vol_id] = {
                    "enabled": new_en,
                    "mode": new_mode,
                    "label": str((usb_dev or {}).get("label") or cur_u.get("label") or vol_id)[:96],
                    "slug": str((usb_dev or {}).get("slug") or cur_u.get("slug") or "")[:42],
                }
                if new_en and not self._cfg["server_enabled"]:
                    self._cfg["server_enabled"] = True

            self._save_config()
            ok, err, st = self._apply_Locked()
        self._notify_change()
        return ok, err, st

    def mount_usb(self, share_id: str) -> tuple[bool, str, dict[str, Any]]:
        clean_id = str(share_id or "").strip()
        if not clean_id:
            return False, "Mangler USB-volum-ID.", self.status(refresh=False)
        with self._lock:
            res = self._call_hook("usb-mount", {"id": clean_id}, timeout=18.0)
            if not res.get("ok"):
                err = str(res.get("error") or "Kunne ikke montere USB-disk.")
                self._last_error = err
                return False, err, self.status(refresh=True)
            self._last_hook_status = res
            if self._cfg["server_enabled"]:
                ok_a, err_a, st_a = self._apply_Locked()
                self._notify_change()
                return ok_a, err_a, st_a
            st = self._build_status_dict(res)
        self._notify_change()
        return True, "", st

    def unmount_usb(self, share_id: str) -> tuple[bool, str, dict[str, Any]]:
        clean_id = str(share_id or "").strip()
        if not clean_id:
            return False, "Mangler USB-volum-ID.", self.status(refresh=False)
        with self._lock:
            # Deaktiver automatisk deling for dette volumet ved manuell trygg utløsning slik at vakten ikke monterer det rett inn igjen
            if clean_id in self._cfg["usb_shares"]:
                self._cfg["usb_shares"][clean_id]["enabled"] = False
            else:
                self._cfg["usb_shares"][clean_id] = {
                    "enabled": False,
                    "mode": self._cfg["auto_usb_mode"],
                    "label": clean_id[:96],
                    "slug": "",
                }
            self._save_config()

            res = self._call_hook("usb-unmount", {"id": clean_id}, timeout=18.0)
            if not res.get("ok"):
                err = str(res.get("error") or "Kunne ikke løse ut USB-disk.")
                self._last_error = err
                return False, err, self.status(refresh=True)
            self._last_hook_status = res
            if self._cfg["server_enabled"]:
                self._apply_Locked()
            st = self._build_status_dict(self._last_hook_status)
        self._notify_change()
        return True, "", st

    def discover_fleet_shares(self) -> list[dict[str, Any]]:
        """Finner aktive NFS-delinger annonsert av andre Midio-enheter på lokalnettet / WireGuard."""
        if self.is_simulator:
            return [
                {
                    "peer_name": "Stue",
                    "host": "192.168.16.88",
                    "hostname_local": "stue.local",
                    "id": "movies",
                    "kind": "local",
                    "category": "movies",
                    "label": "Filmer & Serier (lokale filer)",
                    "export_path": "/nfs/filmer",
                    "mode": "rw",
                },
                {
                    "peer_name": "Stue",
                    "host": "192.168.16.88",
                    "hostname_local": "stue.local",
                    "id": "uuid:USB-BACKUP-01",
                    "kind": "usb",
                    "category": "usb",
                    "label": "SanDisk Extreme 2TB",
                    "export_path": "/nfs/usb/sandisk-extreme",
                    "mode": "rw",
                },
            ]

        peers = self._get_fleet_peers() if self._get_fleet_peers is not None else []
        found: list[dict[str, Any]] = []
        for peer in peers:
            if not isinstance(peer, dict):
                continue
            ip_str = str(peer.get("ip") or "").strip()
            if not ip_str:
                continue
            peer_name = str(peer.get("name") or peer.get("display_name") or ip_str)
            host_loc = str(peer.get("hostname_local") or ip_str)
            nfs_info = peer.get("nfs")
            if not isinstance(nfs_info, dict):
                try:
                    url = f"http://{ip_str}/api/player/fleet/hello"
                    req = urllib.request.Request(url, headers={"Accept": "application/json"})
                    with urllib.request.urlopen(req, timeout=2.0) as resp:
                        hello = json.loads(resp.read(32768).decode("utf-8", errors="replace"))
                        if isinstance(hello, dict):
                            nfs_info = hello.get("nfs")
                            host_loc = str(hello.get("hostname_local") or host_loc)
                except Exception:
                    nfs_info = None

            if not isinstance(nfs_info, dict) or not nfs_info.get("server_enabled"):
                continue
            for sh in nfs_info.get("shares") or []:
                if not isinstance(sh, dict) or not sh.get("export_path"):
                    continue
                found.append({
                    "peer_name": peer_name,
                    "host": ip_str,
                    "hostname_local": host_loc,
                    "id": str(sh.get("id") or ""),
                    "kind": str(sh.get("kind") or "local"),
                    "category": str(sh.get("category") or "shared"),
                    "label": str(sh.get("label") or sh.get("export_path")),
                    "export_path": str(sh.get("export_path")),
                    "mode": "rw" if str(sh.get("mode") or "ro") == "rw" else "ro",
                })
        return found

    # ------------------------------------------------------------------
    # Bakgrunnsvakt (oppstart + USB hotplug/frakobling)
    # ------------------------------------------------------------------
    def _watchdog_loop(self) -> None:
        if self._stop_event.wait(2.0):
            return
        with self._lock:
            if self._cfg["server_enabled"]:
                logger.info("Gjenoppretter Midio NFS NAS-delinger ved oppstart...")
                self._apply_Locked()
                self._last_block_fp = self._usb_storage_fingerprint()
                self._last_status_mono = time.monotonic()
            else:
                res = self._call_hook("status", timeout=8.0)
                self._last_block_fp = self._usb_storage_fingerprint()
                self._last_status_mono = time.monotonic()
                if res.get("ok"):
                    self._last_hook_status = res
                    self._last_seen_usb_ids = {
                        str(d.get("id")) for d in (res.get("usb_devices") or []) if d.get("id")
                    }

        while not self._stop_event.wait(14.0):
            try:
                self._reconcile_hotplug_once()
            except Exception as exc:
                logger.debug("NFS hotplug-vakt feilet: %s", exc)

    def _reconcile_hotplug_once(self) -> None:
        if self.is_simulator:
            return
        cur_fp = self._usb_storage_fingerprint()
        with self._lock:
            srv_on = bool(self._cfg["server_enabled"])
            svc_ok = bool(self._last_hook_status.get("service_running"))
            if self._last_hook_status and cur_fp == self._last_block_fp and (not srv_on or svc_ok):
                return
        res = self._call_hook("status", timeout=8.0)
        if not res.get("ok"):
            return
        changed = False
        with self._lock:
            self._last_hook_status = res
            self._last_block_fp = cur_fp
            self._last_status_mono = time.monotonic()
            current_ids = {str(d.get("id")) for d in (res.get("usb_devices") or []) if d.get("id")}
            if current_ids != self._last_seen_usb_ids:
                self._last_seen_usb_ids = current_ids
                changed = True
                if self._cfg["server_enabled"]:
                    logger.info("USB-lagringsendring oppdaget – synkroniserer NFS-eksport...")
                    self._apply_Locked()
            elif self._cfg["server_enabled"]:
                # Sikre at tjenesten kjører hvis det finnes aktive eksporter som mangler
                has_wanted = any(bool(v.get("enabled")) for v in self._cfg["local_shares"].values()) or any(
                    bool((self._cfg["usb_shares"].get(uid) or {}).get("enabled", self._cfg["auto_share_usb"]))
                    for uid in current_ids
                )
                if has_wanted and not res.get("service_running"):
                    self._apply_Locked()
                    changed = True
        if changed:
            self._notify_change()

    def shutdown(self) -> None:
        self._stop_event.set()
