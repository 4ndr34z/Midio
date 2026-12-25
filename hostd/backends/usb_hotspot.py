"""USB Møteroms-Wi-Fi (5 GHz Hotspot med Zero Trust Internett-tilgang) for Midio."""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger("midio.usb_hotspot")

_MANAGE_HOOK = Path(__file__).resolve().parent.parent / "hooks" / "manage_hotspot.py"
_READABLE_ALPHANUM = "abcdefghjkmnpqrstuvwxyz23456789"
_SSID_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")


def generate_readable_wifi_password() -> str:
    """Genererer kort, lettlest 9-tegns WPA2-kode (xxxx-xxxx) uten forvekslingsbare tegn (0/O/1/l/I)."""
    left = "".join(secrets.choice(_READABLE_ALPHANUM) for _ in range(4))
    right = "".join(secrets.choice(_READABLE_ALPHANUM) for _ in range(4))
    return f"{left}-{right}"


def escape_wifi_qr_field(val: str) -> str:
    """Escaper spesialtegn i ZXing / iOS / Android WIFI: QR-strenger."""
    out: list[str] = []
    for ch in val:
        if ch in {"\\", ";", ",", '"', ":"}:
            out.append("\\" + ch)
        else:
            out.append(ch)
    return "".join(out)


def build_wifi_qr_payload(ssid: str, password: str, security_type: str = "wpa_psk") -> str:
    if (security_type or "").strip().lower() == "open":
        return f"WIFI:T:nopass;S:{escape_wifi_qr_field(ssid)};;"
    return f"WIFI:T:WPA;S:{escape_wifi_qr_field(ssid)};P:{escape_wifi_qr_field(password)};;"


class UsbHotspotManager:
    """Styrer ekstern USB Wi-Fi-dongle som dedikert 5 GHz Møteroms-AP med Zero Trust Internett-deling."""

    def __init__(
        self,
        state_dir: Path,
        device_name: str = "Midio",
        is_simulator: bool = False,
        on_state_change: Callable[[], None] | None = None,
    ) -> None:
        self.state_dir = state_dir
        self.device_name = (device_name or "Midio").strip() or "Midio"
        self.is_simulator = is_simulator
        self.on_state_change = on_state_change
        self.config_path = self.state_dir / "hotspot_config.json"

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._enabled = True
        self._isolate_lan = True
        self._security_type = "wpa_psk"
        default_ssid = f"{self.device_name[:22].strip()} Wi-Fi"
        self._ssid = default_ssid
        self._password = generate_readable_wifi_password()

        self._hw_state: dict[str, Any] = {
            "dongle_present": is_simulator,
            "active": False,
            "iface": "wlan1" if is_simulator else "",
            "product": "Simulator USB AC1200" if is_simulator else "",
            "driver": "sim_wifi" if is_simulator else "",
            "ap_supported": True if is_simulator else False,
            "band": "5 GHz" if is_simulator else "",
            "channel": 36 if is_simulator else 0,
            "ipv4": "10.42.0.1" if is_simulator else "",
            "clients": 0,
            "last_error": "",
        }
        self._last_probe_ts = 0.0

        self._load_config()
        if not self.config_path.is_file():
            with self._lock:
                self._save_config_locked()

        self._worker = threading.Thread(
            target=self._hotplug_and_boot_loop,
            name="midio-usb-hotspot",
            daemon=True,
        )
        self._worker.start()

    def _load_config(self) -> None:
        if not self.config_path.is_file():
            return
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._enabled = bool(raw.get("enabled", True))
                self._isolate_lan = bool(raw.get("isolate_lan", True))
                sec_raw = str(raw.get("security_type") or "wpa_psk").strip().lower()
                self._security_type = "open" if sec_raw == "open" else "wpa_psk"
                ssid = str(raw.get("ssid") or "").strip()
                if 2 <= len(ssid.encode("utf-8")) <= 32 and not _SSID_CTRL_RE.search(ssid):
                    self._ssid = ssid
                pw = str(raw.get("password") or "").strip()
                if 8 <= len(pw) <= 63 and all(0x20 <= ord(c) <= 0x7E for c in pw):
                    self._password = pw
        except (OSError, ValueError):
            pass

    def _save_config_locked(self) -> None:
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            payload = {
                "enabled": self._enabled,
                "isolate_lan": self._isolate_lan,
                "security_type": self._security_type,
                "ssid": self._ssid,
                "password": self._password,
            }
            tmp = self.config_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.chmod(tmp, 0o600)
            tmp.replace(self.config_path)
        except OSError as exc:
            logger.warning("Kunne ikke lagre hotspot_config.json: %s", exc)

    def _invoke_hook(self, args: list[str], stdin_text: str | None = None, timeout: float = 25.0) -> dict[str, Any]:
        if not _MANAGE_HOOK.is_file():
            return {"ok": False, "error": "manage_hotspot.py mangler på verten."}
        try:
            res = subprocess.run(
                ["sudo", "-n", "/usr/bin/python3", str(_MANAGE_HOOK), *args],
                input=stdin_text,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            raw_out = (res.stdout or "").strip()
            if raw_out:
                last_ln = raw_out.splitlines()[-1]
                parsed = json.loads(last_ln)
                if isinstance(parsed, dict):
                    return parsed
            err_txt = (res.stderr or raw_out or f"rc={res.returncode}").strip()[:200]
            return {"ok": False, "error": f"Hotspot-hook feilet: {err_txt}"}
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            return {"ok": False, "error": f"Kunne ikke kjøre hotspot-hook: {exc}"}

    @staticmethod
    def _has_usb_wireless_sysfs() -> bool:
        """Lynrask sysfs-sjekk (0 prosess-fork / 0 sudo) for om en USB Wi-Fi-dongle er tilkoblet verten."""
        net_root = Path("/sys/class/net")
        if not net_root.is_dir():
            return False
        try:
            for iface_dir in net_root.iterdir():
                name = iface_dir.name
                if name == "lo" or name.startswith(("docker", "br-", "veth", "virbr", "eth", "end", "enp")):
                    continue
                if not ((iface_dir / "wireless").is_dir() or (iface_dir / "phy80211").exists()):
                    continue
                dev_link = iface_dir / "device"
                if not dev_link.exists():
                    continue
                real_dev = str(dev_link.resolve())
                if "/usb" in real_dev:
                    return True
        except OSError:
            return True
        return False

    def _refresh_hw_status(self) -> dict[str, Any]:
        if self.is_simulator:
            with self._lock:
                self._hw_state["active"] = bool(self._enabled)
                return dict(self._hw_state)

        with self._lock:
            was_active = bool(self._hw_state.get("active"))
            was_present = bool(self._hw_state.get("dongle_present"))

        # Unngå å kjøre sudo manage_hotspot.py hvert 15. sekund når ingen USB Wi-Fi-dongle er plugget i
        if not was_active and not was_present and not self._has_usb_wireless_sysfs():
            self._last_probe_ts = time.monotonic()
            with self._lock:
                return dict(self._hw_state)

        resp = self._invoke_hook(["status"], timeout=6.0)
        self._last_probe_ts = time.monotonic()
        if not resp.get("ok"):
            return dict(self._hw_state)

        with self._lock:
            prev_err = str(self._hw_state.get("last_error") or "")
            self._hw_state = {
                "dongle_present": bool(resp.get("dongle_present", False)),
                "active": bool(resp.get("active", False)),
                "iface": str(resp.get("iface") or ""),
                "product": str(resp.get("product") or ""),
                "driver": str(resp.get("driver") or ""),
                "ap_supported": bool(resp.get("ap_supported", False)),
                "band": str(resp.get("band") or ""),
                "channel": int(resp.get("channel") or 0),
                "ipv4": str(resp.get("ipv4") or ""),
                "clients": int(resp.get("clients") or 0),
                "last_error": "" if resp.get("active") else prev_err,
            }
            return dict(self._hw_state)

    def _reconcile_now(self, force_apply: bool = False) -> tuple[bool, str]:
        with self._lock:
            want_on = self._enabled
            ssid = self._ssid
            password = self._password
            isolate = self._isolate_lan
            sec_type = self._security_type

        if self.is_simulator:
            with self._lock:
                self._hw_state["active"] = want_on
                self._hw_state["last_error"] = ""
            self._notify_change()
            return True, ""

        cur = self._refresh_hw_status()
        if not want_on:
            if cur.get("active") or force_apply:
                self._invoke_hook(["stop"], timeout=14.0)
                self._refresh_hw_status()
                self._notify_change()
            return True, ""

        if not cur.get("dongle_present"):
            with self._lock:
                was_active = bool(self._hw_state.get("active"))
                self._hw_state["active"] = False
            if was_active:
                self._notify_change()
            return False, "Ingen USB Wi-Fi-dongle oppdaget."

        if cur.get("active") and not force_apply:
            return True, ""

        logger.info(
            "Aktiverer USB Møteroms-Wi-Fi «%s» på %s (sikkerhet=%s, Zero Trust=%s)...",
            ssid,
            cur.get("iface") or "USB",
            sec_type,
            isolate,
        )
        apply_res = self._invoke_hook(
            ["apply", "--ssid", ssid, "--isolate", "1" if isolate else "0", "--security", sec_type],
            stdin_text=("" if sec_type == "open" else password) + "\n",
            timeout=28.0,
        )
        ok = bool(apply_res.get("ok") and apply_res.get("active"))
        err_msg = "" if ok else str(apply_res.get("error") or "Kunne ikke aktivere Wi-Fi Hotspot.")
        if ok:
            logger.info(
                "USB Møteroms-Wi-Fi «%s» aktivt på %s (%s kanal %s, %s)",
                ssid,
                apply_res.get("iface"),
                apply_res.get("band"),
                apply_res.get("channel"),
                apply_res.get("ipv4"),
            )
        else:
            logger.warning("USB Møteroms-Wi-Fi feilet: %s", err_msg)

        self._refresh_hw_status()
        with self._lock:
            self._hw_state["last_error"] = err_msg
        self._notify_change()
        return ok, err_msg

    def _notify_change(self) -> None:
        if self.on_state_change is not None:
            try:
                self.on_state_change()
            except Exception:
                pass

    def _hotplug_and_boot_loop(self) -> None:
        time.sleep(1.2)
        prev_sig = ""
        while not self._stop_event.is_set():
            try:
                with self._lock:
                    want_on = self._enabled
                st = self._refresh_hw_status()
                if want_on and st.get("dongle_present") and st.get("ap_supported") and not st.get("active"):
                    # Ikke hamre løs dersom forrige forsøk nettopp feilet, men prøv ved ny innplugging
                    if not st.get("last_error"):
                        self._reconcile_now(force_apply=False)
                        st = dict(self._hw_state)
                elif not st.get("dongle_present"):
                    with self._lock:
                        self._hw_state["last_error"] = ""

                sig = f"{st.get('dongle_present')}|{st.get('active')}|{st.get('band')}|{st.get('channel')}|{st.get('clients')}"
                if sig != prev_sig:
                    prev_sig = sig
                    self._notify_change()
            except Exception as exc:
                logger.debug("Hotspot-vakthund feil: %s", exc)

            for _ in range(15):
                if self._stop_event.is_set():
                    return
                time.sleep(1.0)

    def configure(
        self,
        enabled: bool | None = None,
        ssid: str | None = None,
        password: str | None = None,
        isolate_lan: bool | None = None,
        regenerate_password: bool = False,
        security_type: str | None = None,
    ) -> tuple[bool, str, dict[str, Any]]:
        need_force = False
        with self._lock:
            if enabled is not None and bool(enabled) != self._enabled:
                self._enabled = bool(enabled)
                need_force = True
            if isolate_lan is not None and bool(isolate_lan) != self._isolate_lan:
                self._isolate_lan = bool(isolate_lan)
                need_force = True
            if security_type is not None:
                clean_sec = str(security_type).strip().lower()
                if clean_sec not in {"wpa_psk", "open"}:
                    return False, "Ugyldig sikkerhetstype (bruk 'wpa_psk' eller 'open').", self.status(include_secret=True)
                if clean_sec != self._security_type:
                    self._security_type = clean_sec
                    need_force = True
            if ssid is not None:
                clean_s = ssid.strip()
                if _SSID_CTRL_RE.search(clean_s) or not (2 <= len(clean_s.encode("utf-8")) <= 32):
                    return False, "Wi-Fi-navn (SSID) må være mellom 2 og 32 tegn.", self.status(include_secret=True)
                if clean_s != self._ssid:
                    self._ssid = clean_s
                    need_force = True
            if regenerate_password:
                self._password = generate_readable_wifi_password()
                need_force = True
            elif password is not None and (self._security_type != "open" or password.strip()):
                clean_p = password.strip()
                if not (8 <= len(clean_p) <= 63) or any(ord(c) < 0x20 or ord(c) > 0x7E for c in clean_p):
                    return False, "WPA2-passord må være mellom 8 og 63 vanlige ASCII-tegn.", self.status(include_secret=True)
                if clean_p != self._password:
                    self._password = clean_p
                    need_force = True

            self._hw_state["last_error"] = ""
            self._save_config_locked()

        ok, err_msg = self._reconcile_now(force_apply=need_force or bool(enabled))
        return ok, err_msg, self.status(include_secret=True)

    def hud_display_info(self) -> dict[str, Any]:
        """Henter Wi-Fi-detaljer (inkl. QR-streng og passord) kun for fysisk HDMI-velkomstskjerm i rommet."""
        with self._lock:
            active = bool(self._enabled and self._hw_state.get("active"))
            ssid = self._ssid
            pw = self._password
            sec_type = self._security_type
            band = str(self._hw_state.get("band") or "5 GHz")
            chan = int(self._hw_state.get("channel") or 0)
            ipv4 = str(self._hw_state.get("ipv4") or "10.42.0.1")
        is_open = sec_type == "open"
        return {
            "active": active,
            "security_type": sec_type,
            "ssid": ssid,
            "password": "" if (not active or is_open) else pw,
            "qr_payload": build_wifi_qr_payload(ssid, pw, sec_type) if active else "",
            "band_label": f"{band} (ch {chan})" if (active and chan) else band,
            "ipv4": ipv4,
        }

    def status(self, include_secret: bool = False) -> dict[str, Any]:
        with self._lock:
            hw = dict(self._hw_state)
            return {
                "enabled": self._enabled,
                "active": bool(self._enabled and hw.get("active")),
                "dongle_present": bool(hw.get("dongle_present")),
                "ap_supported": bool(hw.get("ap_supported")),
                "iface": str(hw.get("iface") or ""),
                "product": str(hw.get("product") or ""),
                "driver": str(hw.get("driver") or ""),
                "band": str(hw.get("band") or ""),
                "channel": int(hw.get("channel") or 0),
                "ipv4": str(hw.get("ipv4") or ""),
                "clients": int(hw.get("clients") or 0),
                "isolate_lan": self._isolate_lan,
                "security_type": self._security_type,
                "ssid": self._ssid,
                "password": self._password if (include_secret and self._security_type != "open") else "",
                "last_error": str(hw.get("last_error") or ""),
            }

    def shutdown(self) -> None:
        self._stop_event.set()
