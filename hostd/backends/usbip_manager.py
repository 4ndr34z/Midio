"""USB over Ethernet (USB/IP Klient & Tjener) for Midio.

Støtter:
- Tjenermodus (`usbipd` + `usbip-host`) med Zero Trust `nftables`-tilgangskontroll (kun LAN/WireGuard eller IP-hviteliste)
- Sikkerhetsvern som blokkerer eksport av system-/oppstartsdisk og aktiv nettverksforbindelse
- Klientmodus (`vhci-hcd`) med 1-klikks flåteoppdagelse mellom Midio-bokser og manuelt IP:port-søk
- Automatisk gjenoppkobling (`auto-attach` & `auto-export`) etter omstart, USB-innplugging eller nettverksbrudd
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import socket
import subprocess
import threading
import time
import urllib.request
import ssl
from typing import Any, Callable

logger = logging.getLogger("midio.usbip")

USBIP_DEFAULT_PORT = 3240
_MANAGE_USBIP_HOOK = Path(__file__).resolve().parent.parent / "hooks" / "manage_usbip.py"
_BUSID_RE = re.compile(r"^[0-9]{1,3}-[0-9]{1,3}(?:\.[0-9]{1,3}){0,6}$")
_HOST_RE = re.compile(r"^[a-zA-Z0-9](?:[a-zA-Z0-9.-]{0,251}[a-zA-Z0-9])?$")


def validate_usbip_host(raw: str) -> str:
    val = (raw or "").strip()
    if val.startswith("[") and val.endswith("]"):
        val = val[1:-1].strip()
    if not val or any(ord(c) <= 0x20 or ord(c) >= 0x7F for c in val) or val.startswith("-"):
        raise ValueError("Ugyldig IP-adresse eller vertsnavn.")
    try:
        ip_obj = ipaddress.ip_address(val)
        if ip_obj.is_loopback or ip_obj.is_unspecified or ip_obj.is_multicast:
            raise ValueError("Kan ikke koble USB/IP til lokal loopback- eller ugyldig adresse.")
        return str(ip_obj)
    except ValueError as exc:
        if "loopback" in str(exc):
            raise
    if not _HOST_RE.match(val):
        raise ValueError(f"Ugyldig vertsnavn: «{val[:64]}».")
    if val.lower() in {"localhost", "localhost.localdomain"}:
        raise ValueError("Kan ikke koble USB/IP-klienten til localhost.")
    return val


def parse_host_and_port(raw: str, default_port: int = USBIP_DEFAULT_PORT) -> tuple[str, int]:
    """Parser '192.168.16.50', 'stue.local:3240' eller '[fd00::1]:3240'."""
    val = (raw or "").strip()
    if not val:
        raise ValueError("Oppgi IP-adresse eller vertsnavn.")
    host_part = val
    port_num = int(default_port)
    if val.startswith("["):
        if "]:" in val:
            h_in, p_str = val[1:].split("]:", 1)
            host_part = h_in
            if not p_str.isdigit():
                raise ValueError("Ugyldig portnummer.")
            port_num = int(p_str)
        elif val.endswith("]"):
            host_part = val[1:-1]
    elif val.count(":") == 1:
        h_in, p_str = val.rsplit(":", 1)
        if not p_str.isdigit():
            raise ValueError("Ugyldig portnummer etter kolon.")
        host_part = h_in
        port_num = int(p_str)

    if not (1024 <= port_num <= 65535):
        raise ValueError("TCP-port må være mellom 1024 og 65535 (standard er 3240).")
    return validate_usbip_host(host_part), port_num


def normalize_allowed_cidrs(raw_input: Any) -> list[str]:
    """Normaliserer en liste eller kommaseparert streng av IP-adresser / CIDR-subnett."""
    tokens: list[str] = []
    if isinstance(raw_input, str):
        for part in re.split(r"[\s,;]+", raw_input.strip()):
            if part:
                tokens.append(part)
    elif isinstance(raw_input, list):
        for item in raw_input[:64]:
            s = str(item or "").strip()
            if s:
                tokens.append(s)

    out: list[str] = []
    for tok in tokens[:64]:
        try:
            net = ipaddress.ip_network(tok, strict=False)
        except ValueError as exc:
            raise ValueError(f"Ugyldig IP-adresse eller CIDR i hviteliste: «{tok[:48]}».") from exc
        if net.prefixlen == 0:
            raise ValueError("0.0.0.0/0 eller ::/0 er ikke tillatt i hvitelisten.")
        s_net = str(net)
        if s_net not in out:
            out.append(s_net)
    return out


class UsbIpManager:
    """Administrerer USB over Ethernet (USB/IP tjener + klient, auto-gjenoppkobling og flåteoppdagelse)."""

    def __init__(
        self,
        state_dir: Path,
        is_simulator: bool = False,
        on_state_change: Callable[[], None] | None = None,
        get_fleet_peers: Callable[[], list[dict[str, Any]]] | None = None,
    ) -> None:
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.config_path = self.state_dir / "usbip_config.json"
        self.is_simulator = bool(is_simulator)
        self._on_state_change = on_state_change
        self._get_fleet_peers = get_fleet_peers

        self._lock = threading.RLock()
        self._hook_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._last_error = ""
        self._warnings: list[str] = []
        self._cached_sys_status: dict[str, Any] | None = None
        self._cached_sys_ts = 0.0
        self._last_usb_sysfs_fp: tuple[str, ...] = ()

        self._cfg: dict[str, Any] = {
            "server_enabled": False,
            "tcp_port": USBIP_DEFAULT_PORT,
            "access_mode": "lan_wg",  # "lan_wg" | "allowlist"
            "allowed_cidrs": [],
            "auto_exports": [],  # [{busid, vid_pid, serial, label, category}]
            "desired_imports": [],  # [{id, host, port, busid, vid_pid, label, category, peer_name, auto_reconnect}]
        }
        self._sim_local_devices: list[dict[str, Any]] = [
            {
                "busid": "1-1.1",
                "vid_pid": "152d:0578",
                "manufacturer": "JMicron",
                "product": "USB 3.0 System SSD",
                "label": "JMicron USB 3.0 System SSD",
                "serial": "SYSBOOT001",
                "speed_mbps": 5000,
                "category": "storage",
                "driver": "uas",
                "exported": False,
                "protected": True,
                "protect_reason": "System-/oppstartsdisk (/)",
            },
            {
                "busid": "1-1.2",
                "vid_pid": "0e8d:1887",
                "manufacturer": "Hitachi-LG",
                "product": "Portable Super Multi DVD Writer",
                "label": "Hitachi-LG Portable Super Multi DVD Writer",
                "serial": "HLDS2026CD",
                "speed_mbps": 480,
                "category": "cd_dvd",
                "driver": "usb-storage",
                "exported": False,
                "protected": False,
                "protect_reason": "",
            },
            {
                "busid": "1-1.3",
                "vid_pid": "0bda:2838",
                "manufacturer": "Realtek",
                "product": "RTL2838UHIDIR DAB+/FM",
                "label": "Realtek RTL2838UHIDIR DAB+/FM",
                "serial": "00000001",
                "speed_mbps": 480,
                "category": "sdr",
                "driver": "dvb_usb_rtl28xxu",
                "exported": False,
                "protected": False,
                "protect_reason": "",
            },
            {
                "busid": "1-1.4",
                "vid_pid": "08bb:2902",
                "manufacturer": "Burr-Brown / TI",
                "product": "PCM2902 Phono & Line-In CODEC",
                "label": "Burr-Brown / TI PCM2902 Phono & Line-In CODEC",
                "serial": "",
                "speed_mbps": 12,
                "category": "audio",
                "driver": "snd-usb-audio",
                "exported": False,
                "protected": False,
                "protect_reason": "",
            },
        ]
        self._sim_attached: list[dict[str, Any]] = []
        self._load_config()

        self._watchdog_thread = threading.Thread(
            target=self._watchdog_loop,
            name="midio-usbip-watchdog",
            daemon=True,
        )
        self._watchdog_thread.start()

    def shutdown(self) -> None:
        self._stop_event.set()

    def _notify_change(self) -> None:
        if self._on_state_change:
            try:
                self._on_state_change()
            except Exception:
                pass

    def _load_config(self) -> None:
        if not self.config_path.is_file():
            return
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict):
            return
        with self._lock:
            self._cfg["server_enabled"] = bool(raw.get("server_enabled", False))
            try:
                p = int(raw.get("tcp_port") or USBIP_DEFAULT_PORT)
                self._cfg["tcp_port"] = p if 1024 <= p <= 65535 else USBIP_DEFAULT_PORT
            except (TypeError, ValueError):
                self._cfg["tcp_port"] = USBIP_DEFAULT_PORT
            am = str(raw.get("access_mode") or "lan_wg").strip().lower()
            self._cfg["access_mode"] = am if am in {"lan_wg", "allowlist"} else "lan_wg"
            try:
                self._cfg["allowed_cidrs"] = normalize_allowed_cidrs(raw.get("allowed_cidrs") or [])
            except ValueError:
                self._cfg["allowed_cidrs"] = []

            clean_exports: list[dict[str, Any]] = []
            for item in (raw.get("auto_exports") or [])[:32]:
                if not isinstance(item, dict):
                    continue
                busid = str(item.get("busid") or "").strip()
                if not _BUSID_RE.match(busid):
                    continue
                clean_exports.append({
                    "busid": busid,
                    "vid_pid": str(item.get("vid_pid") or "").strip().lower()[:9],
                    "serial": str(item.get("serial") or "").strip()[:64],
                    "label": str(item.get("label") or busid).strip()[:110],
                    "category": str(item.get("category") or "other").strip()[:24],
                })
            self._cfg["auto_exports"] = clean_exports

            clean_imports: list[dict[str, Any]] = []
            for item in (raw.get("desired_imports") or [])[:32]:
                if not isinstance(item, dict):
                    continue
                try:
                    h = validate_usbip_host(str(item.get("host") or ""))
                    pt = int(item.get("port") or USBIP_DEFAULT_PORT)
                    if not (1024 <= pt <= 65535):
                        pt = USBIP_DEFAULT_PORT
                except ValueError:
                    continue
                busid = str(item.get("busid") or "").strip()
                if not _BUSID_RE.match(busid):
                    continue
                imp_id = f"{h}:{pt}/{busid}"
                clean_imports.append({
                    "id": imp_id,
                    "host": h,
                    "port": pt,
                    "busid": busid,
                    "vid_pid": str(item.get("vid_pid") or "").strip().lower()[:9],
                    "label": str(item.get("label") or f"USB-enhet ({busid})").strip()[:110],
                    "category": str(item.get("category") or "other").strip()[:24],
                    "peer_name": str(item.get("peer_name") or "").strip()[:64],
                    "auto_reconnect": bool(item.get("auto_reconnect", True)),
                    "fleet_shared": bool(item.get("fleet_shared", False)),
                })
            self._cfg["desired_imports"] = clean_imports

    def _save_config_locked(self) -> None:
        tmp = self.config_path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(self._cfg, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.config_path)
        except OSError as exc:
            logger.warning("Kunne ikke lagre usbip_config.json: %s", exc)

    def _call_hook(self, action: str, payload: dict[str, Any] | None = None, timeout: float = 14.0) -> dict[str, Any]:
        if self.is_simulator:
            return self._simulate_hook(action, payload or {})

        cmd = ["sudo", "-n", "/usr/bin/python3", str(_MANAGE_USBIP_HOOK), action]
        stdin_txt = json.dumps(payload, ensure_ascii=False) if payload is not None else None
        try:
            res = subprocess.run(
                cmd,
                input=stdin_txt,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"Tidsavbrudd ved USB/IP-operasjon ({action})."}
        except OSError as exc:
            return {"ok": False, "error": f"Kunne ikke kjøre USB/IP-hook: {exc}"}

        out_txt = (res.stdout or "").strip()
        if out_txt:
            last_ln = out_txt.splitlines()[-1]
            try:
                parsed = json.loads(last_ln)
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                pass
        err_msg = (res.stderr or out_txt or f"USB/IP-hook ({action}) feilet.").strip()
        return {"ok": False, "error": err_msg[:220]}

    def _simulate_hook(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if action == "status":
                return {
                    "ok": True,
                    "installed": True,
                    "daemon_running": bool(self._cfg["server_enabled"]),
                    "daemon_port": int(self._cfg["tcp_port"]),
                    "vhci_loaded": True,
                    "usbip_host_loaded": bool(self._cfg["server_enabled"]),
                    "firewall_active": True,
                    "local_devices": [dict(d) for d in self._sim_local_devices],
                    "attached_devices": [dict(a) for a in self._sim_attached],
                }
            if action == "apply-server":
                srv_on = bool(payload.get("server_enabled", False))
                wanted = set(payload.get("exported_busids") or []) if srv_on else set()
                warns: list[str] = []
                for d in self._sim_local_devices:
                    if d["busid"] in wanted:
                        if d.get("protected"):
                            warns.append(f"Blokkerte eksport av {d['label']}: {d.get('protect_reason')}")
                            d["exported"] = False
                        else:
                            d["exported"] = True
                            d["driver"] = "usbip-host"
                    else:
                        d["exported"] = False
                        if d["driver"] == "usbip-host":
                            d["driver"] = "usb"
                st = self._simulate_hook("status", {})
                st["warnings"] = warns
                return st
            if action == "list-remote":
                host = validate_usbip_host(str(payload.get("host") or ""))
                port = int(payload.get("port") or USBIP_DEFAULT_PORT)
                return {
                    "ok": True,
                    "host": host,
                    "port": port,
                    "exports": [
                        {
                            "host": host,
                            "port": port,
                            "busid": "1-1.2",
                            "vid_pid": "0e8d:1887",
                            "label": "Hitachi-LG Portable DVD/CD-ROM",
                            "category": "cd_dvd",
                        },
                        {
                            "host": host,
                            "port": port,
                            "busid": "1-1.3",
                            "vid_pid": "0bda:2838",
                            "label": "Realtek RTL2838 DAB+/FM",
                            "category": "sdr",
                        },
                    ],
                }
            if action == "attach":
                host = validate_usbip_host(str(payload.get("host") or ""))
                port = int(payload.get("port") or USBIP_DEFAULT_PORT)
                busid = str(payload.get("busid") or "").strip()
                if not _BUSID_RE.match(busid):
                    return {"ok": False, "error": "Ugyldig USB busid."}
                for a in self._sim_attached:
                    if a["remote_host"] == host and a["remote_port"] == port and a["remote_busid"] == busid:
                        return {**self._simulate_hook("status", {}), "already_attached": True}
                used_ports = {int(a["port"]) for a in self._sim_attached}
                next_port = next((i for i in range(16) if i not in used_ports), 0)
                self._sim_attached.append({
                    "port": next_port,
                    "hub": "hs",
                    "state": "connected",
                    "local_busid": f"3-{next_port + 1}",
                    "remote_host": host,
                    "remote_port": port,
                    "remote_busid": busid,
                    "vid_pid": "0e8d:1887" if busid.endswith("2") else "0bda:2838",
                    "label": "Ekstern USB/IP-enhet (" + busid + ")",
                    "speed_mbps": 480,
                    "category": "cd_dvd" if busid.endswith("2") else "sdr",
                })
                return self._simulate_hook("status", {})
            if action == "detach":
                if payload.get("port") is not None and str(payload.get("port")).strip() != "":
                    p_num = int(payload["port"])
                    self._sim_attached = [a for a in self._sim_attached if int(a["port"]) != p_num]
                else:
                    wh = str(payload.get("host") or "").strip()
                    wb = str(payload.get("busid") or "").strip()
                    self._sim_attached = [
                        a for a in self._sim_attached
                        if not ((not wh or a["remote_host"] == wh) and (not wb or a["remote_busid"] == wb))
                    ]
                return self._simulate_hook("status", {})
        return {"ok": False, "error": "Ukjent simulatorhandling."}

    def _resolve_wanted_export_busids(self, local_devices: list[dict[str, Any]], auto_exports: list[dict[str, Any]]) -> list[str]:
        """Matcher lagrede auto-eksporter mot tilkoblede USB-porter (håndterer portbytte via vid_pid + serial)."""
        by_busid = {d["busid"]: d for d in local_devices if not d.get("protected")}
        matched_busids: list[str] = []

        for exp in auto_exports:
            ebus = exp.get("busid") or ""
            evp = (exp.get("vid_pid") or "").lower()
            eser = exp.get("serial") or ""

            # 1. Eksakt treff på busid + vid_pid
            cand = by_busid.get(ebus)
            if cand and (not evp or cand.get("vid_pid") == evp):
                if ebus not in matched_busids:
                    matched_busids.append(ebus)
                continue

            # 2. Enheten ble flyttet til en annen fysisk USB-port på samme Pi: match på vid_pid + serienummer
            if evp and eser:
                for d in local_devices:
                    if d.get("protected"):
                        continue
                    if d.get("vid_pid") == evp and d.get("serial") == eser:
                        if d["busid"] not in matched_busids:
                            matched_busids.append(d["busid"])
                        break
            elif evp:
                # Dersom kun 1 ulåst enhet har dette vid_pid
                same_vp = [d for d in local_devices if not d.get("protected") and d.get("vid_pid") == evp]
                if len(same_vp) == 1 and same_vp[0]["busid"] not in matched_busids:
                    matched_busids.append(same_vp[0]["busid"])

        return matched_busids

    def _usb_sysfs_fingerprint(self) -> tuple[str, ...]:
        if self.is_simulator:
            return ("sim",)
        items: list[str] = []
        try:
            items.extend(sorted(os.listdir("/sys/bus/usb/devices")))
        except OSError:
            pass
        for vhci_st in ("/sys/devices/platform/vhci_hcd.0/status", "/sys/devices/platform/vhci_hcd/status"):
            p = Path(vhci_st)
            if p.is_file():
                try:
                    for ln in p.read_text(encoding="utf-8", errors="ignore").splitlines()[1:]:
                        cols = ln.split()
                        if len(cols) >= 3 and cols[2] not in {"004", "4"}:
                            items.append(f"vhci:{cols[0]}:{cols[2]}:{cols[3] if len(cols) > 3 else ''}")
                except OSError:
                    pass
                break
        return tuple(items)

    def _refresh_sys_status(self, force: bool = False) -> dict[str, Any]:
        cur_fp = self._usb_sysfs_fingerprint()
        now = time.monotonic()
        with self._lock:
            srv_on = bool(self._cfg["server_enabled"])
            if self._cached_sys_status is not None:
                age = now - self._cached_sys_ts
                if not force:
                    # Null sudo-støy i hvile når fysisk/virtuell USB-topologi i sysfs er uendret!
                    if cur_fp == self._last_usb_sysfs_fp and (not srv_on or age < 60.0):
                        return dict(self._cached_sys_status)
                elif age < 1.5 and cur_fp == self._last_usb_sysfs_fp:
                    return dict(self._cached_sys_status)

        with self._hook_lock:
            now2 = time.monotonic()
            cur_fp2 = self._usb_sysfs_fingerprint()
            with self._lock:
                srv_on2 = bool(self._cfg["server_enabled"])
                if self._cached_sys_status is not None:
                    age2 = now2 - self._cached_sys_ts
                    if not force and cur_fp2 == self._last_usb_sysfs_fp and (not srv_on2 or age2 < 60.0):
                        return dict(self._cached_sys_status)
                    if age2 < 1.5 and cur_fp2 == self._last_usb_sysfs_fp:
                        return dict(self._cached_sys_status)

            resp = self._call_hook("status", timeout=8.0)
            done_ts = time.monotonic()
            if not resp.get("ok"):
                fallback = {
                    "ok": False,
                    "installed": False,
                    "daemon_running": False,
                    "daemon_port": USBIP_DEFAULT_PORT,
                    "vhci_loaded": False,
                    "usbip_host_loaded": False,
                    "firewall_active": False,
                    "local_devices": [],
                    "attached_devices": [],
                    "error": str(resp.get("error") or ""),
                }
                with self._lock:
                    self._cached_sys_status = fallback
                    self._cached_sys_ts = done_ts
                    self._last_usb_sysfs_fp = cur_fp2
                return fallback

            with self._lock:
                self._cached_sys_status = resp
                self._cached_sys_ts = done_ts
                self._last_usb_sysfs_fp = cur_fp2
            return dict(resp)

    def status(self, refresh: bool = False) -> dict[str, Any]:
        sys_st = self._refresh_sys_status(force=refresh)
        with self._lock:
            cfg_copy = json.loads(json.dumps(self._cfg))
            last_err = self._last_error
            warns = list(self._warnings)

        local_devs: list[dict[str, Any]] = []
        wanted_busids = set(self._resolve_wanted_export_busids(sys_st.get("local_devices") or [], cfg_copy["auto_exports"]))
        for d in sys_st.get("local_devices") or []:
            item = dict(d)
            item["selected_for_export"] = item["busid"] in wanted_busids or bool(item.get("exported"))
            local_devs.append(item)

        attached_list: list[dict[str, Any]] = [dict(a) for a in (sys_st.get("attached_devices") or [])]
        attached_keys = {
            (str(a.get("remote_host") or ""), int(a.get("remote_port") or USBIP_DEFAULT_PORT), str(a.get("remote_busid") or "")): a
            for a in attached_list
        }

        desired_out: list[dict[str, Any]] = []
        for imp in cfg_copy["desired_imports"]:
            key = (imp["host"], int(imp["port"]), imp["busid"])
            live_att = attached_keys.get(key)
            desired_out.append({
                **imp,
                "connected": live_att is not None,
                "vhci_port": live_att.get("port") if live_att else None,
                "local_busid": live_att.get("local_busid") if live_att else "",
                "live_label": live_att.get("label") if live_att else imp.get("label", ""),
            })

        exported_summary = [
            {
                "busid": d["busid"],
                "vid_pid": d["vid_pid"],
                "label": d["label"],
                "category": d["category"],
                "speed_mbps": d.get("speed_mbps", 0),
            }
            for d in local_devs
            if d.get("exported")
        ]

        return {
            "installed": bool(sys_st.get("installed", False)),
            "server_enabled": bool(cfg_copy["server_enabled"]),
            "daemon_running": bool(sys_st.get("daemon_running", False)),
            "tcp_port": int(cfg_copy["tcp_port"]),
            "access_mode": cfg_copy["access_mode"],
            "allowed_cidrs": cfg_copy["allowed_cidrs"],
            "firewall_active": bool(sys_st.get("firewall_active", False)),
            "local_devices": local_devs,
            "exported_devices": exported_summary,
            "attached_devices": attached_list,
            "desired_imports": desired_out,
            "last_error": last_err or str(sys_st.get("error") or ""),
            "warnings": warns,
        }

    def public_fleet_summary(self) -> dict[str, Any]:
        """Lettvekts sammendrag av aktivt delte USB-enheter til /api/player/fleet/hello på privat LAN."""
        st = self.status(refresh=False)
        if not st.get("server_enabled") or not st.get("daemon_running"):
            return {"server_enabled": False, "tcp_port": st.get("tcp_port", USBIP_DEFAULT_PORT), "exports": []}
        return {
            "server_enabled": True,
            "tcp_port": int(st.get("tcp_port") or USBIP_DEFAULT_PORT),
            "exports": list(st.get("exported_devices") or []),
        }

    def configure_server(
        self,
        *,
        server_enabled: bool | None = None,
        tcp_port: int | None = None,
        access_mode: str | None = None,
        allowed_cidrs: Any = None,
    ) -> tuple[bool, str, dict[str, Any]]:
        with self._lock:
            next_enabled = self._cfg["server_enabled"] if server_enabled is None else bool(server_enabled)
            next_port = self._cfg["tcp_port"]
            if tcp_port is not None:
                try:
                    p = int(tcp_port)
                except (TypeError, ValueError):
                    return False, "TCP-port må være et tall mellom 1024 og 65535.", self.status(refresh=False)
                if not (1024 <= p <= 65535):
                    return False, "TCP-port må være mellom 1024 og 65535 (standard er 3240).", self.status(refresh=False)
                next_port = p

            next_mode = self._cfg["access_mode"]
            if access_mode is not None:
                m = str(access_mode).strip().lower()
                if m not in {"lan_wg", "allowlist"}:
                    return False, "Ugyldig tilgangsmodus (bruk 'lan_wg' eller 'allowlist').", self.status(refresh=False)
                next_mode = m

            next_cidrs = list(self._cfg["allowed_cidrs"])
            if allowed_cidrs is not None:
                try:
                    next_cidrs = normalize_allowed_cidrs(allowed_cidrs)
                except ValueError as exc:
                    return False, str(exc), self.status(refresh=False)

            if next_mode == "allowlist" and not next_cidrs:
                return False, "Legg inn minst én gyldig IP-adresse eller CIDR i hvitelisten, eller velg «Lokalnett & WireGuard».", self.status(refresh=False)

            self._cfg["server_enabled"] = next_enabled
            self._cfg["tcp_port"] = next_port
            self._cfg["access_mode"] = next_mode
            self._cfg["allowed_cidrs"] = next_cidrs
            self._save_config_locked()

        ok, err = self._apply_server_state_now()
        self._notify_change()
        return ok, err, self.status(refresh=False)

    def set_device_exported(self, busid: str, export: bool) -> tuple[bool, str, dict[str, Any]]:
        clean_bus = (busid or "").strip()
        if not _BUSID_RE.match(clean_bus):
            return False, "Ugyldig USB busid.", self.status(refresh=False)

        sys_st = self._refresh_sys_status(force=True)
        local_map = {d["busid"]: d for d in (sys_st.get("local_devices") or [])}
        dev = local_map.get(clean_bus)
        if export and not dev:
            return False, f"Fant ingen lokal USB-enhet på port {clean_bus}.", self.status(refresh=False)
        if export and dev and dev.get("protected"):
            return False, f"Kan ikke eksportere beskyttet enhet: {dev.get('protect_reason')}.", self.status(refresh=False)

        with self._lock:
            cur_list: list[dict[str, Any]] = list(self._cfg["auto_exports"])
            cur_list = [
                e for e in cur_list
                if e.get("busid") != clean_bus
                and not (dev and e.get("vid_pid") == dev.get("vid_pid") and dev.get("serial") and e.get("serial") == dev.get("serial"))
            ]
            if export and dev:
                cur_list.append({
                    "busid": clean_bus,
                    "vid_pid": str(dev.get("vid_pid") or ""),
                    "serial": str(dev.get("serial") or ""),
                    "label": str(dev.get("label") or clean_bus),
                    "category": str(dev.get("category") or "other"),
                })
                # Slå på tjenermodus automatisk når brukeren velger å dele en USB-enhet!
                self._cfg["server_enabled"] = True
            self._cfg["auto_exports"] = cur_list
            self._save_config_locked()

        ok, err = self._apply_server_state_now()
        self._notify_change()
        return ok, err, self.status(refresh=False)

    def _apply_server_state_now(self) -> tuple[bool, str]:
        sys_st = self._refresh_sys_status(force=True)
        with self._lock:
            srv_enabled = bool(self._cfg["server_enabled"])
            tcp_port = int(self._cfg["tcp_port"])
            access_mode = str(self._cfg["access_mode"])
            allowed_cidrs = list(self._cfg["allowed_cidrs"])
            auto_exps = list(self._cfg["auto_exports"])

        wanted_busids = self._resolve_wanted_export_busids(sys_st.get("local_devices") or [], auto_exps) if srv_enabled else []
        res = self._call_hook(
            "apply-server",
            {
                "server_enabled": srv_enabled,
                "tcp_port": tcp_port,
                "access_mode": access_mode,
                "allowed_cidrs": allowed_cidrs,
                "exported_busids": wanted_busids,
            },
            timeout=16.0,
        )
        with self._lock:
            if res.get("ok"):
                self._cached_sys_status = res
                self._cached_sys_ts = time.monotonic()
                self._last_error = ""
                self._warnings = list(res.get("warnings") or [])
                return True, ""
            err = str(res.get("error") or "Kunne ikke oppdatere USB/IP-tjener.")
            self._last_error = err
            return False, err

    def scan_remote_host(self, raw_target: str, port_override: int | None = None) -> tuple[bool, str, dict[str, Any]]:
        try:
            host, parsed_port = parse_host_and_port(raw_target, default_port=port_override or USBIP_DEFAULT_PORT)
            if port_override is not None:
                if not (1024 <= int(port_override) <= 65535):
                    raise ValueError("TCP-port må være mellom 1024 og 65535.")
                parsed_port = int(port_override)
        except ValueError as exc:
            return False, str(exc), {"host": "", "port": USBIP_DEFAULT_PORT, "exports": []}

        res = self._call_hook("list-remote", {"host": host, "port": parsed_port, "forbid_self": True}, timeout=10.0)
        if not res.get("ok"):
            return False, str(res.get("error") or f"Fikk ikke svar fra {host}:{parsed_port}."), {"host": host, "port": parsed_port, "exports": []}

        st = self.status(refresh=False)
        attached_set = {
            (str(a.get("remote_host") or ""), int(a.get("remote_port") or USBIP_DEFAULT_PORT), str(a.get("remote_busid") or ""))
            for a in (st.get("attached_devices") or [])
        }
        exports_enriched = []
        for ex in res.get("exports") or []:
            key = (host, parsed_port, str(ex.get("busid") or ""))
            exports_enriched.append({
                **ex,
                "attached": key in attached_set,
            })
        return True, "", {"host": host, "port": parsed_port, "exports": exports_enriched}

    def discover_fleet_exports(self) -> list[dict[str, Any]]:
        """Oppdager automatisk delte USB-enheter på andre Midio-bokser i flåten (mDNS + sammenkoblede)."""
        if self.is_simulator:
            return [
                {
                    "peer_name": "Kjøkken",
                    "hostname_local": "kjokken.local",
                    "host": "192.168.16.88",
                    "port": USBIP_DEFAULT_PORT,
                    "busid": "1-1.2",
                    "vid_pid": "0e8d:1887",
                    "label": "Hitachi-LG Portable DVD/CD-ROM",
                    "category": "cd_dvd",
                    "attached": any(
                        a.get("remote_host") == "192.168.16.88" and a.get("remote_busid") == "1-1.2"
                        for a in self._sim_attached
                    ),
                }
            ]

        peers = self._get_fleet_peers() if self._get_fleet_peers else []
        if not peers:
            return []

        st = self.status(refresh=False)
        attached_set = {
            (str(a.get("remote_host") or ""), int(a.get("remote_port") or USBIP_DEFAULT_PORT), str(a.get("remote_busid") or ""))
            for a in (st.get("attached_devices") or [])
        }

        ssl_ctx = ssl.create_default_context()
        ssl_ctx.check_hostname = False
        ssl_ctx.verify_mode = ssl.CERT_NONE

        found: list[dict[str, Any]] = []
        seen: set[tuple[str, int, str]] = set()

        for p in peers[:16]:
            ip_addr = str(p.get("ip") or p.get("host") or "").strip()
            h_loc = str(p.get("hostname_local") or "").strip()
            target_host = ip_addr or h_loc
            if not target_host:
                continue
            disp_name = str(p.get("display_name") or h_loc or target_host)

            # 1. Prøv /api/player/fleet/hello på boksen (henter usbip.exports på <150 ms)
            usbip_info: dict[str, Any] | None = p.get("usbip") if isinstance(p.get("usbip"), dict) else None
            if usbip_info is None:
                for url in (f"https://{target_host}/api/player/fleet/hello", f"http://{target_host}/api/player/fleet/hello"):
                    try:
                        req = urllib.request.Request(url, headers={"User-Agent": "MidioFleetUsbIp/1.0", "Accept": "application/json"})
                        with urllib.request.urlopen(req, timeout=1.4, context=ssl_ctx if url.startswith("https://") else None) as r:
                            body = json.loads(r.read(32768).decode("utf-8", errors="ignore"))
                            if isinstance(body, dict) and isinstance(body.get("usbip"), dict):
                                usbip_info = body["usbip"]
                                disp_name = str(body.get("display_name") or disp_name)
                                break
                    except Exception:
                        continue

            if isinstance(usbip_info, dict) and usbip_info.get("server_enabled"):
                pt = int(usbip_info.get("tcp_port") or USBIP_DEFAULT_PORT)
                for ex in (usbip_info.get("exports") or [])[:16]:
                    busid = str(ex.get("busid") or "").strip()
                    if not _BUSID_RE.match(busid):
                        continue
                    k = (target_host, pt, busid)
                    if k in seen:
                        continue
                    seen.add(k)
                    found.append({
                        "peer_name": disp_name,
                        "hostname_local": h_loc or target_host,
                        "host": target_host,
                        "port": pt,
                        "busid": busid,
                        "vid_pid": str(ex.get("vid_pid") or ""),
                        "label": str(ex.get("label") or f"USB ({busid})"),
                        "category": str(ex.get("category") or "other"),
                        "attached": k in attached_set,
                    })

        return found

    def attach_remote_device(
        self,
        *,
        raw_host: str,
        port: int | None = None,
        busid: str,
        label: str = "",
        vid_pid: str = "",
        category: str = "other",
        peer_name: str = "",
        auto_reconnect: bool = True,
    ) -> tuple[bool, str, dict[str, Any]]:
        try:
            host, eff_port = parse_host_and_port(raw_host, default_port=port or USBIP_DEFAULT_PORT)
            if port is not None:
                if not (1024 <= int(port) <= 65535):
                    raise ValueError("TCP-port må være mellom 1024 og 65535.")
                eff_port = int(port)
        except ValueError as exc:
            return False, str(exc), self.status(refresh=False)

        clean_bus = (busid or "").strip()
        if not _BUSID_RE.match(clean_bus):
            return False, "Ugyldig USB busid.", self.status(refresh=False)

        res = self._call_hook("attach", {"host": host, "port": eff_port, "busid": clean_bus}, timeout=12.0)
        if not res.get("ok"):
            err = str(res.get("error") or f"Kunne ikke koble til {host}:{eff_port} ({clean_bus}).")
            with self._lock:
                self._last_error = err
            return False, err, self.status(refresh=True)

        imp_id = f"{host}:{eff_port}/{clean_bus}"
        live_attached = res.get("attached_devices") or []
        matched_att = next(
            (
                a for a in live_attached
                if a.get("remote_host") == host and int(a.get("remote_port") or USBIP_DEFAULT_PORT) == eff_port and a.get("remote_busid") == clean_bus
            ),
            None,
        )
        eff_label = (matched_att or {}).get("label") or label or f"USB-enhet ({clean_bus})"
        eff_vp = (matched_att or {}).get("vid_pid") or vid_pid
        eff_cat = (matched_att or {}).get("category") or category or "other"

        with self._lock:
            self._cached_sys_status = res
            self._cached_sys_ts = time.monotonic()
            self._last_error = ""
            existing = [i for i in self._cfg["desired_imports"] if i.get("id") != imp_id]
            existing.append({
                "id": imp_id,
                "host": host,
                "port": eff_port,
                "busid": clean_bus,
                "vid_pid": str(eff_vp or "").lower()[:9],
                "label": str(eff_label)[:110],
                "category": str(eff_cat)[:24],
                "peer_name": str(peer_name or "")[:64],
                "auto_reconnect": bool(auto_reconnect),
            })
            self._cfg["desired_imports"] = existing
            self._save_config_locked()

        self._notify_change()
        return True, "", self.status(refresh=False)

    def detach_remote_device(
        self,
        *,
        vhci_port: int | None = None,
        import_id: str = "",
        forget_auto_reconnect: bool = True,
    ) -> tuple[bool, str, dict[str, Any]]:
        target_host = ""
        target_busid = ""
        with self._lock:
            if import_id:
                for imp in self._cfg["desired_imports"]:
                    if imp.get("id") == import_id:
                        target_host = str(imp.get("host") or "")
                        target_busid = str(imp.get("busid") or "")
                        break
                if forget_auto_reconnect:
                    self._cfg["desired_imports"] = [i for i in self._cfg["desired_imports"] if i.get("id") != import_id]
                    self._save_config_locked()

        if vhci_port is not None and not import_id and forget_auto_reconnect:
            sys_st = self._refresh_sys_status(force=False)
            att = next((a for a in (sys_st.get("attached_devices") or []) if int(a.get("port", -1)) == int(vhci_port)), None)
            if att:
                rem_id = f"{att.get('remote_host')}:{att.get('remote_port') or USBIP_DEFAULT_PORT}/{att.get('remote_busid')}"
                with self._lock:
                    self._cfg["desired_imports"] = [i for i in self._cfg["desired_imports"] if i.get("id") != rem_id]
                    self._save_config_locked()

        hook_payload: dict[str, Any] = {}
        if vhci_port is not None:
            hook_payload["port"] = int(vhci_port)
        elif target_host or target_busid:
            hook_payload["host"] = target_host
            hook_payload["busid"] = target_busid

        if hook_payload:
            res = self._call_hook("detach", hook_payload, timeout=10.0)
            if res.get("ok"):
                with self._lock:
                    self._cached_sys_status = res
                    self._cached_sys_ts = time.monotonic()

        self._notify_change()
        return True, "", self.status(refresh=True)

    def set_import_auto_reconnect(self, import_id: str, auto_reconnect: bool) -> tuple[bool, str, dict[str, Any]]:
        found = False
        with self._lock:
            for imp in self._cfg["desired_imports"]:
                if imp.get("id") == import_id:
                    imp["auto_reconnect"] = bool(auto_reconnect)
                    found = True
            if found:
                self._save_config_locked()
        if not found:
            return False, "Fant ikke valgt USB/IP-tilkobling.", self.status(refresh=False)
        return True, "", self.status(refresh=False)

    def _is_own_host_address(self, host: str) -> bool:
        clean = (host or "").strip().lower().rstrip(".")
        if not clean:
            return True
        if not self.is_simulator:
            own_short = socket.gethostname().split(".")[0].strip().lower()
            if clean in {own_short, f"{own_short}.local", "localhost", "127.0.0.1", "::1"}:
                return True
            try:
                res = subprocess.run(
                    ["ip", "-o", "addr", "show"],
                    capture_output=True,
                    text=True,
                    timeout=2.5,
                    check=False,
                )
                for tok in res.stdout.split():
                    if "/" in tok and tok.split("/", 1)[0].strip().lower() == clean:
                        return True
            except Exception:
                pass
        return False

    def sync_fleet_imports(self, items: list[dict[str, Any]]) -> tuple[bool, str, dict[str, Any]]:
        """Synkroniserer flåtedelte USB over Ethernet-enheter fra en sammenkoblet Midio-boks."""
        if not isinstance(items, list):
            return False, "Ugyldig USB/IP-flåteliste.", self.status(refresh=False)

        applied = 0
        for raw in items[:24]:
            if not isinstance(raw, dict):
                continue
            try:
                host, eff_port = parse_host_and_port(
                    str(raw.get("host") or ""),
                    default_port=int(raw.get("port") or USBIP_DEFAULT_PORT),
                )
            except (ValueError, TypeError):
                continue

            if self._is_own_host_address(host):
                continue

            clean_bus = str(raw.get("busid") or "").strip()
            if not _BUSID_RE.match(clean_bus):
                continue
            imp_id = f"{host}:{eff_port}/{clean_bus}"

            if bool(raw.get("remove", False)):
                self.detach_remote_device(import_id=imp_id, forget_auto_reconnect=True)
                applied += 1
                continue

            label = str(raw.get("label") or f"USB-enhet ({clean_bus})")[:110]
            vid_pid = str(raw.get("vid_pid") or "").lower()[:9]
            category = str(raw.get("category") or "other")[:24]
            peer_name = str(raw.get("peer_name") or "")[:64]
            attach_now = bool(raw.get("attach_now", False))
            auto_rec = bool(raw.get("auto_reconnect", attach_now))

            if attach_now:
                ok_att, _err_att, _ = self.attach_remote_device(
                    raw_host=host,
                    port=eff_port,
                    busid=clean_bus,
                    label=label,
                    vid_pid=vid_pid,
                    category=category,
                    peer_name=peer_name,
                    auto_reconnect=auto_rec,
                )
                with self._lock:
                    found_imp = next((i for i in self._cfg["desired_imports"] if i.get("id") == imp_id), None)
                    if found_imp is not None:
                        found_imp["fleet_shared"] = True
                        self._save_config_locked()
                    elif not ok_att:
                        self._cfg["desired_imports"].append({
                            "id": imp_id,
                            "host": host,
                            "port": eff_port,
                            "busid": clean_bus,
                            "vid_pid": vid_pid,
                            "label": label,
                            "category": category,
                            "peer_name": peer_name,
                            "auto_reconnect": False,
                            "fleet_shared": True,
                        })
                        self._save_config_locked()
            else:
                with self._lock:
                    existing = next((i for i in self._cfg["desired_imports"] if i.get("id") == imp_id), None)
                    if existing is not None:
                        existing["label"] = label or existing.get("label", "")
                        existing["vid_pid"] = vid_pid or existing.get("vid_pid", "")
                        existing["category"] = category or existing.get("category", "other")
                        existing["peer_name"] = peer_name or existing.get("peer_name", "")
                        existing["fleet_shared"] = True
                    else:
                        self._cfg["desired_imports"].append({
                            "id": imp_id,
                            "host": host,
                            "port": eff_port,
                            "busid": clean_bus,
                            "vid_pid": vid_pid,
                            "label": label,
                            "category": category,
                            "peer_name": peer_name,
                            "auto_reconnect": False,
                            "fleet_shared": True,
                        })
                    self._save_config_locked()
            applied += 1

        self._notify_change()
        return True, "", {**self.status(refresh=True), "applied_count": applied}

    def release_import_for_peer(self, import_id: str) -> tuple[bool, str, dict[str, Any]]:
        """Frigjør en aktivt tilkoblet USB/IP-enhet på denne boksen (beholder bokmerket) når en annen flåteboks tar over."""
        clean_id = str(import_id or "").strip()
        if not clean_id:
            return False, "Mangler USB/IP-ID.", self.status(refresh=False)

        sys_st = self._refresh_sys_status(force=True)
        vhci_port: int | None = None
        for att in sys_st.get("attached_devices") or []:
            aid = f"{att.get('remote_host')}:{int(att.get('remote_port') or USBIP_DEFAULT_PORT)}/{att.get('remote_busid')}"
            if aid == clean_id:
                vhci_port = int(att["port"])
                break

        with self._lock:
            for imp in self._cfg["desired_imports"]:
                if imp.get("id") == clean_id:
                    imp["auto_reconnect"] = False
            self._save_config_locked()

        if vhci_port is not None or "/" in clean_id:
            self.detach_remote_device(vhci_port=vhci_port, import_id=clean_id, forget_auto_reconnect=False)
        return True, "", self.status(refresh=True)

    def _watchdog_loop(self) -> None:
        """Gjenoppretter eksporterte USB-enheter og auto-attach-klienter ved oppstart, innplugging eller nettverksbrudd."""
        if self._stop_event.wait(2.5):
            return

        # 1. Ved oppstart: aktiver tjener/brannmur dersom konfigurert
        with self._lock:
            boot_srv = bool(self._cfg["server_enabled"])
        if boot_srv and not self.is_simulator:
            try:
                self._apply_server_state_now()
            except Exception as exc:
                logger.warning("Oppstart av USB/IP-tjener feilet: %s", exc)

        while not self._stop_event.is_set():
            try:
                self._watchdog_tick()
            except Exception as exc:
                logger.debug("USB/IP-watchdog tick feil: %s", exc)
            if self._stop_event.wait(12.0):
                break

    def _watchdog_tick(self) -> None:
        with self._lock:
            srv_enabled = bool(self._cfg["server_enabled"])
            auto_exps = list(self._cfg["auto_exports"])
            desired_imps = [dict(i) for i in self._cfg["desired_imports"] if i.get("auto_reconnect", True)]

        if not srv_enabled and not desired_imps:
            return

        sys_st = self._refresh_sys_status(force=True)
        if not sys_st.get("installed"):
            return

        changed = False

        # A) Re-eksporter lokale USB-enheter som har blitt koblet ut og inn igjen (eller hvis usbipd stoppet)
        if srv_enabled:
            wanted_busids = set(self._resolve_wanted_export_busids(sys_st.get("local_devices") or [], auto_exps))
            currently_exported = {d["busid"] for d in (sys_st.get("local_devices") or []) if d.get("exported")}
            if not sys_st.get("daemon_running") or not wanted_busids.issubset(currently_exported):
                ok_srv, _ = self._apply_server_state_now()
                if ok_srv:
                    changed = True
                    sys_st = self._refresh_sys_status(force=True)

        # B) Automatisk gjenoppkobling (auto-attach) av eksterne USB-enheter etter nettverksbrudd eller omstart
        if desired_imps:
            attached = sys_st.get("attached_devices") or []
            attached_keys = {
                (str(a.get("remote_host") or ""), int(a.get("remote_port") or USBIP_DEFAULT_PORT), str(a.get("remote_busid") or ""))
                for a in attached
            }
            for imp in desired_imps:
                if self._stop_event.is_set():
                    break
                host = imp["host"]
                port = int(imp["port"])
                busid = imp["busid"]
                if (host, port, busid) in attached_keys:
                    continue

                if not self.is_simulator:
                    try:
                        with socket.create_connection((host, port), timeout=1.5):
                            pass
                    except OSError:
                        continue

                # Sjekk hva tjeneren eksporterer nå (håndterer også at busid endret seg ved portbytte hvis vid_pid matcher!)
                rem = self._call_hook("list-remote", {"host": host, "port": port, "forbid_self": True}, timeout=6.0)
                if not rem.get("ok"):
                    continue
                rem_exports = rem.get("exports") or []
                target_bus = ""
                if any(e.get("busid") == busid for e in rem_exports):
                    target_bus = busid
                elif imp.get("vid_pid"):
                    vp_matches = [e for e in rem_exports if e.get("vid_pid") == imp["vid_pid"]]
                    if len(vp_matches) == 1:
                        target_bus = str(vp_matches[0]["busid"])

                if not target_bus:
                    continue

                att_res = self._call_hook("attach", {"host": host, "port": port, "busid": target_bus}, timeout=10.0)
                if att_res.get("ok"):
                    logger.info("Gjenopprettet USB/IP-tilkobling automatisk mot %s:%s (%s)", host, port, target_bus)
                    with self._lock:
                        self._cached_sys_status = att_res
                        self._cached_sys_ts = time.monotonic()
                        if target_bus != busid:
                            for saved in self._cfg["desired_imports"]:
                                if saved.get("id") == imp["id"]:
                                    saved["busid"] = target_bus
                                    saved["id"] = f"{host}:{port}/{target_bus}"
                            self._save_config_locked()
                    changed = True

        if changed:
            self._notify_change()
