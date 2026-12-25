"""WireGuard VPN-klient & LAN-Gateway for Midio (med streng .conf-validering og Zero Trust brannmurstyring)."""

from __future__ import annotations

import base64
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
from typing import Any, Callable

logger = logging.getLogger("midio.wireguard")

_MANAGE_WG_HOOK = Path(__file__).resolve().parent.parent / "hooks" / "manage_wireguard.py"
_PROFILE_NAME_BAD_RE = re.compile(r"[\x00-\x1f\x7f]")
_ENDPOINT_HOST_RE = re.compile(r"^[a-zA-Z0-9](?:[a-zA-Z0-9.-]{0,251}[a-zA-Z0-9])?$")
_DANGEROUS_HOOK_KEYS = frozenset({"preup", "postup", "predown", "postdown", "saveconfig", "table"})
_MAX_CONF_BYTES = 64 * 1024


def mask_wg_key(key: str) -> str:
    val = (key or "").strip()
    if len(val) < 12:
        return ""
    return f"{val[:6]}…{val[-5:]}"


def derive_wg_public_key(private_key_b64: str) -> str:
    """Utleder WireGuard X25519 PublicKey fra PrivateKey uten å lekke privat nøkkel."""
    priv_b64 = (private_key_b64 or "").strip()
    if not priv_b64:
        return ""
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import x25519

        raw_priv = bytearray(base64.b64decode(priv_b64.encode("ascii"), validate=True))
        if len(raw_priv) == 32:
            # RFC 7748 clamping slik WireGuard gjør internt
            raw_priv[0] &= 248
            raw_priv[31] &= 127
            raw_priv[31] |= 64
            pk_obj = x25519.X25519PrivateKey.from_private_bytes(bytes(raw_priv))
            pub_bytes = pk_obj.public_key().public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            )
            return base64.b64encode(pub_bytes).decode("ascii")
    except Exception:
        pass

    wg_bin = shutil.which("wg") or ("/usr/bin/wg" if Path("/usr/bin/wg").is_file() else "")
    if wg_bin:
        try:
            res = subprocess.run(
                [wg_bin, "pubkey"],
                input=priv_b64 + "\n",
                capture_output=True,
                text=True,
                timeout=2.5,
                check=False,
            )
            out = (res.stdout or "").strip()
            if res.returncode == 0 and len(out) == 44:
                return out
        except (OSError, subprocess.SubprocessError):
            pass
    return ""


def _validate_base64_32_key(raw: str, field_name: str) -> str:
    val = (raw or "").strip()
    if len(val) != 44 or not val.endswith("="):
        raise ValueError(f"Ugyldig {field_name} i WireGuard-konfigurasjon (må være en gyldig 44-tegns Base64-nøkkel).")
    try:
        decoded = base64.b64decode(val.encode("ascii"), validate=True)
    except Exception as exc:
        raise ValueError(f"Ugyldig Base64-format i {field_name}.") from exc
    if len(decoded) != 32:
        raise ValueError(f"{field_name} må dekodes til nøyaktig 32 bytes.")
    return val


def _validate_endpoint_str(raw: str) -> str:
    val = (raw or "").strip()
    if not val:
        return ""
    if any(ord(c) <= 0x20 or ord(c) >= 0x7F for c in val):
        raise ValueError("Endpoint inneholder ugyldige tegn.")
    if val.startswith("["):
        if "]:" not in val:
            raise ValueError("IPv6 Endpoint må være på formatet [adresse]:port.")
        host_inner, port_part = val[1:].split("]:", 1)
        try:
            ipaddress.IPv6Address(host_inner)
        except ValueError as exc:
            raise ValueError(f"Ugyldig IPv6-adresse i Endpoint: {host_inner[:48]}") from exc
        host_part = f"[{host_inner}]"
    else:
        if val.count(":") != 1:
            raise ValueError("Endpoint må være på formatet vert:port (f.eks. vpn.eksempel.no:51820).")
        h_raw, port_part = val.rsplit(":", 1)
        try:
            ipaddress.IPv4Address(h_raw)
            host_part = h_raw
        except ValueError:
            if not _ENDPOINT_HOST_RE.match(h_raw):
                raise ValueError(f"Ugyldig vertsnavn i Endpoint: {h_raw[:64]}")
            host_part = h_raw

    if not port_part.isdigit() or not (1 <= int(port_part) <= 65535):
        raise ValueError("Endpoint-port må være mellom 1 og 65535.")
    return f"{host_part}:{int(port_part)}"


def sanitize_profile_name(raw: str, fallback: str = "WireGuard VPN") -> str:
    cleaned = _PROFILE_NAME_BAD_RE.sub("", (raw or "")).strip()
    if cleaned.lower().endswith(".conf"):
        cleaned = cleaned[:-5].strip()
    return (cleaned[:48] or fallback).strip()


def parse_wireguard_conf(raw_text: str) -> dict[str, Any]:
    """Parser og validerer en WireGuard .conf-fil strengt uten å tillate PreUp/PostUp shell-injeksjon."""
    if not isinstance(raw_text, str):
        raise ValueError("Ingen WireGuard-konfigurasjon mottatt.")
    if len(raw_text.encode("utf-8", errors="replace")) > _MAX_CONF_BYTES:
        raise ValueError("Konfigurasjonsfilen er for stor (maks 64 KB).")

    txt = raw_text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    if "\x00" in txt:
        raise ValueError("Filen ser ut til å være en binærfil, ikke en tekstbasert WireGuard .conf-fil.")

    section = ""
    iface_raw: dict[str, list[str]] = {}
    peers_raw: list[dict[str, list[str]]] = []
    stripped_directives: list[str] = []

    for line_no, raw_line in enumerate(txt.split("\n"), start=1):
        # Fjern kommentarer (# eller ;) – ingen gyldige WireGuard-nøkler eller IP-felt bruker # eller ;
        clean_ln = raw_line
        for c_ch in ("#", ";"):
            idx = clean_ln.find(c_ch)
            if idx != -1:
                clean_ln = clean_ln[:idx]
        clean_ln = clean_ln.strip()
        if not clean_ln:
            continue

        if clean_ln.startswith("[") and clean_ln.endswith("]"):
            sec_name = clean_ln[1:-1].strip().lower()
            if sec_name == "interface":
                if section == "interface" or iface_raw:
                    raise ValueError(f"Linje {line_no}: Kun én [Interface]-seksjon er tillatt.")
                section = "interface"
            elif sec_name == "peer":
                section = "peer"
                peers_raw.append({})
            else:
                raise ValueError(f"Linje {line_no}: Ukjent seksjon [{clean_ln[1:-1]}]. Kun [Interface] og [Peer] støttes.")
            continue

        if "=" not in clean_ln:
            raise ValueError(f"Linje {line_no}: Ugyldig syntaks (forventet Nøkkel = Verdi).")
        if not section:
            raise ValueError(f"Linje {line_no}: Oppføring funnet utenfor [Interface] eller [Peer].")

        k_raw, v_raw = clean_ln.split("=", 1)
        key = k_raw.strip().lower()
        val = v_raw.strip()
        if not key:
            raise ValueError(f"Linje {line_no}: Tomt nøkkelnavn.")

        if key in _DANGEROUS_HOOK_KEYS:
            if k_raw.strip() not in stripped_directives:
                stripped_directives.append(k_raw.strip())
            continue

        if section == "interface":
            iface_raw.setdefault(key, []).append(val)
        elif section == "peer":
            peers_raw[-1].setdefault(key, []).append(val)

    if not iface_raw:
        raise ValueError("Konfigurasjonsfilen mangler [Interface]-seksjon.")
    if not peers_raw:
        raise ValueError("Konfigurasjonsfilen mangler [Peer]-seksjon.")

    priv_vals = iface_raw.get("privatekey") or []
    if not priv_vals or not priv_vals[-1]:
        raise ValueError("[Interface] mangler PrivateKey.")
    private_key = _validate_base64_32_key(priv_vals[-1], "PrivateKey")

    addresses: list[str] = []
    for addr_line in iface_raw.get("address") or []:
        for tok in addr_line.split(","):
            t = tok.strip()
            if not t:
                continue
            try:
                ip_if = ipaddress.ip_interface(t)
            except ValueError as exc:
                raise ValueError(f"Ugyldig Interface Address «{t[:48]}».") from exc
            s_if = str(ip_if)
            if s_if not in addresses:
                addresses.append(s_if)
    if not addresses:
        raise ValueError("[Interface] mangler Address (f.eks. Address = 10.8.0.2/24).")

    dns_ips: list[str] = []
    dns_search: list[str] = []
    for dns_line in iface_raw.get("dns") or []:
        for tok in dns_line.split(","):
            t = tok.strip()
            if not t:
                continue
            try:
                ip_obj = ipaddress.ip_address(t)
                s_ip = str(ip_obj)
                if s_ip not in dns_ips:
                    dns_ips.append(s_ip)
            except ValueError:
                if _ENDPOINT_HOST_RE.match(t) and t not in dns_search:
                    dns_search.append(t)
                elif not _ENDPOINT_HOST_RE.match(t):
                    raise ValueError(f"Ugyldig DNS-verdi «{t[:48]}».")

    mtu: int | None = None
    if iface_raw.get("mtu"):
        m_str = iface_raw["mtu"][-1].strip()
        if not m_str.isdigit() or not (1280 <= int(m_str) <= 1500):
            raise ValueError("MTU i [Interface] må være et tall mellom 1280 og 1500.")
        mtu = int(m_str)

    listen_port: int | None = None
    if iface_raw.get("listenport"):
        lp_str = iface_raw["listenport"][-1].strip()
        if not lp_str.isdigit() or not (1 <= int(lp_str) <= 65535):
            raise ValueError("ListenPort i [Interface] må være mellom 1 og 65535.")
        listen_port = int(lp_str)

    parsed_peers: list[dict[str, Any]] = []
    all_allowed_ips: list[str] = []
    for idx, p_raw in enumerate(peers_raw, start=1):
        pub_vals = p_raw.get("publickey") or []
        if not pub_vals or not pub_vals[-1]:
            raise ValueError(f"[Peer #{idx}] mangler PublicKey.")
        pub_key = _validate_base64_32_key(pub_vals[-1], f"Peer PublicKey")

        psk = ""
        if p_raw.get("presharedkey") and p_raw["presharedkey"][-1]:
            psk = _validate_base64_32_key(p_raw["presharedkey"][-1], "PresharedKey")

        endpoint = ""
        if p_raw.get("endpoint") and p_raw["endpoint"][-1]:
            endpoint = _validate_endpoint_str(p_raw["endpoint"][-1])

        allowed_ips: list[str] = []
        for al_line in p_raw.get("allowedips") or []:
            for tok in al_line.split(","):
                t = tok.strip()
                if not t:
                    continue
                try:
                    net = ipaddress.ip_network(t, strict=False)
                except ValueError as exc:
                    raise ValueError(f"Ugyldig AllowedIPs «{t[:48]}» i [Peer #{idx}].") from exc
                s_net = str(net)
                if s_net not in allowed_ips:
                    allowed_ips.append(s_net)
                if s_net not in all_allowed_ips:
                    all_allowed_ips.append(s_net)
        if not allowed_ips:
            raise ValueError(f"[Peer #{idx}] mangler AllowedIPs (f.eks. 0.0.0.0/0, ::/0).")

        keepalive = 0
        if p_raw.get("persistentkeepalive") and p_raw["persistentkeepalive"][-1]:
            ka_str = p_raw["persistentkeepalive"][-1].strip()
            if ka_str.lower() != "off":
                if not ka_str.isdigit() or not (0 <= int(ka_str) <= 3600):
                    raise ValueError(f"Ugyldig PersistentKeepalive «{ka_str[:24]}» i [Peer #{idx}].")
                keepalive = int(ka_str)

        parsed_peers.append({
            "public_key": pub_key,
            "preshared_key": psk,
            "endpoint": endpoint,
            "allowed_ips": allowed_ips,
            "persistent_keepalive": keepalive,
        })

    is_full_tunnel = any(
        c in {"0.0.0.0/0", "::/0"} for c in all_allowed_ips
    )

    return {
        "interface": {
            "private_key": private_key,
            "public_key": derive_wg_public_key(private_key),
            "addresses": addresses,
            "dns": dns_ips,
            "dns_search": dns_search,
            "mtu": mtu,
            "listen_port": listen_port,
        },
        "peers": parsed_peers,
        "all_allowed_ips": all_allowed_ips,
        "is_full_tunnel": is_full_tunnel,
        "stripped_directives": stripped_directives,
    }


class WireGuardVpnManager:
    """Styrer Midio som WireGuard VPN-klient og valgfri LAN-Gateway for andre enheter på lokalnettet."""

    def __init__(
        self,
        state_dir: Path,
        is_simulator: bool = False,
        on_state_change: Callable[[], None] | None = None,
    ) -> None:
        self.state_dir = state_dir
        self.is_simulator = is_simulator
        self.on_state_change = on_state_change
        self.config_path = self.state_dir / "wireguard_config.json"

        self._lock = threading.RLock()
        self._stop_event = threading.Event()

        self._profile_name = ""
        self._parsed_conf: dict[str, Any] | None = None
        self._enabled = False
        self._auto_connect = True
        self._gateway_enabled = False
        self._routing_mode = "all"  # "all" | "gateway_only"
        self._kill_switch = True
        self._allow_vpn_inbound = False
        self._updated_at = 0

        self._live_state: dict[str, Any] = {
            "wg_installed": True if is_simulator else False,
            "active": False,
            "iface": "",
            "public_key": "",
            "listen_port": 0,
            "tunnel_ips": [],
            "peers": [],
            "rx_bytes": 0,
            "tx_bytes": 0,
            "latest_handshake_ts": 0,
            "handshake_age_sec": None,
            "handshake_ok": False,
            "ip_forward": False,
            "lan_ip": "192.168.1.50" if is_simulator else "",
            "lan_iface": "wlan0" if is_simulator else "",
            "lan_cidrs": ["192.168.1.0/24"] if is_simulator else [],
            "last_error": "",
        }
        self._sim_connected_since = 0.0
        self._last_probe_mono = 0.0

        self._load_config()

        self._worker = threading.Thread(
            target=self._boot_and_monitor_loop,
            name="midio-wireguard",
            daemon=True,
        )
        self._worker.start()

    def _load_config(self) -> None:
        if not self.config_path.is_file():
            return
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return
            with self._lock:
                self._profile_name = sanitize_profile_name(str(raw.get("profile_name") or ""), fallback="WireGuard VPN")
                self._enabled = bool(raw.get("enabled", False))
                self._auto_connect = bool(raw.get("auto_connect", True))
                self._gateway_enabled = bool(raw.get("gateway_enabled", False))
                rm = str(raw.get("routing_mode") or "all").strip().lower()
                self._routing_mode = rm if rm in {"all", "gateway_only"} else "all"
                self._kill_switch = bool(raw.get("kill_switch", True))
                self._allow_vpn_inbound = bool(raw.get("allow_vpn_inbound", False))
                self._updated_at = int(raw.get("updated_at") or 0)
                p_conf = raw.get("parsed_conf")
                if isinstance(p_conf, dict) and isinstance(p_conf.get("interface"), dict) and isinstance(p_conf.get("peers"), list):
                    self._parsed_conf = p_conf
                else:
                    self._parsed_conf = None
                    self._enabled = False
        except (OSError, ValueError) as exc:
            logger.warning("Kunne ikke lese wireguard_config.json: %s", exc)

    def _save_config_locked(self) -> None:
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            payload = {
                "profile_name": self._profile_name,
                "enabled": self._enabled,
                "auto_connect": self._auto_connect,
                "gateway_enabled": self._gateway_enabled,
                "routing_mode": self._routing_mode,
                "kill_switch": self._kill_switch,
                "allow_vpn_inbound": self._allow_vpn_inbound,
                "updated_at": self._updated_at,
                "parsed_conf": self._parsed_conf,
            }
            tmp = self.config_path.with_suffix(".json.tmp")
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))
            finally:
                os.close(fd)
            os.chmod(tmp, 0o600)
            tmp.replace(self.config_path)
        except OSError as exc:
            logger.warning("Kunne ikke lagre wireguard_config.json: %s", exc)

    def _notify_change(self) -> None:
        if self.on_state_change is not None:
            try:
                self.on_state_change()
            except Exception:
                pass

    def _invoke_hook(self, action: str, stdin_payload: dict[str, Any] | None = None, timeout: float = 25.0) -> dict[str, Any]:
        if not _MANAGE_WG_HOOK.is_file():
            return {"ok": False, "error": "manage_wireguard.py mangler på verten."}
        stdin_txt = (json.dumps(stdin_payload, ensure_ascii=False) + "\n") if stdin_payload is not None else None
        try:
            res = subprocess.run(
                ["sudo", "-n", "/usr/bin/python3", str(_MANAGE_WG_HOOK), action],
                input=stdin_txt,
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
            err_txt = (res.stderr or raw_out or f"rc={res.returncode}").strip()[:240]
            return {"ok": False, "error": f"WireGuard-hook feilet: {err_txt}"}
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            return {"ok": False, "error": f"Kunne ikke kjøre WireGuard-hook: {exc}"}

    def _refresh_live_status(self, force: bool = False) -> dict[str, Any]:
        now_mono = time.monotonic()
        if self.is_simulator:
            with self._lock:
                is_act = bool(self._enabled and self._parsed_conf is not None)
                elapsed = max(0.0, time.time() - self._sim_connected_since) if (is_act and self._sim_connected_since > 0) else 0.0
                p_conf = self._parsed_conf or {}
                iface_c = p_conf.get("interface") or {}
                peers_c = p_conf.get("peers") or []
                now_ts = int(time.time())
                hs_ts = (now_ts - min(18, int(elapsed))) if is_act else 0
                sim_peers = []
                for idx, p in enumerate(peers_c):
                    sim_peers.append({
                        "public_key": p.get("public_key") or "",
                        "endpoint": p.get("endpoint") or "",
                        "allowed_ips": list(p.get("allowed_ips") or []),
                        "latest_handshake_ts": hs_ts if idx == 0 else 0,
                        "rx_bytes": int(elapsed * 4250) + (18432 if is_act else 0),
                        "tx_bytes": int(elapsed * 1680) + (9216 if is_act else 0),
                        "persistent_keepalive": int(p.get("persistent_keepalive") or (25 if self._gateway_enabled else 0)),
                    })
                self._live_state.update({
                    "wg_installed": True,
                    "active": is_act,
                    "iface": "midio-wg0" if is_act else "",
                    "public_key": str(iface_c.get("public_key") or ""),
                    "tunnel_ips": list(iface_c.get("addresses") or []) if is_act else [],
                    "peers": sim_peers if is_act else [],
                    "rx_bytes": sum(sp["rx_bytes"] for sp in sim_peers) if is_act else 0,
                    "tx_bytes": sum(sp["tx_bytes"] for sp in sim_peers) if is_act else 0,
                    "latest_handshake_ts": hs_ts,
                    "handshake_age_sec": (now_ts - hs_ts) if hs_ts > 0 else None,
                    "handshake_ok": is_act,
                    "ip_forward": bool(is_act and self._gateway_enabled),
                })
                return dict(self._live_state)

        with self._lock:
            has_conf = self._parsed_conf is not None
            was_active = bool(self._live_state.get("active"))
            wg_sysfs = Path("/sys/class/net/midio-wg0").exists()

        # Null sudo-støy i hvile dersom WireGuard verken er konfigurert eller aktivt i sysfs
        if not force and not has_conf and not was_active and not wg_sysfs and self._last_probe_mono > 0:
            if (now_mono - self._last_probe_mono) < 60.0:
                with self._lock:
                    return dict(self._live_state)

        if not force and (now_mono - self._last_probe_mono) < 4.0:
            with self._lock:
                return dict(self._live_state)

        resp = self._invoke_hook("status", timeout=6.0)
        self._last_probe_mono = now_mono
        if not resp.get("ok"):
            with self._lock:
                return dict(self._live_state)

        with self._lock:
            prev_err = str(self._live_state.get("last_error") or "")
            self._live_state = {
                "wg_installed": bool(resp.get("wg_installed", False)),
                "active": bool(resp.get("active", False)),
                "iface": str(resp.get("iface") or ""),
                "public_key": str(resp.get("public_key") or ""),
                "listen_port": int(resp.get("listen_port") or 0),
                "tunnel_ips": list(resp.get("tunnel_ips") or []),
                "peers": list(resp.get("peers") or []),
                "rx_bytes": int(resp.get("rx_bytes") or 0),
                "tx_bytes": int(resp.get("tx_bytes") or 0),
                "latest_handshake_ts": int(resp.get("latest_handshake_ts") or 0),
                "handshake_age_sec": resp.get("handshake_age_sec"),
                "handshake_ok": bool(resp.get("handshake_ok", False)),
                "ip_forward": bool(resp.get("ip_forward", False)),
                "lan_ip": str(resp.get("lan_ip") or ""),
                "lan_iface": str(resp.get("lan_iface") or ""),
                "lan_cidrs": list(resp.get("lan_cidrs") or []),
                "last_error": "" if resp.get("active") else prev_err,
            }
            return dict(self._live_state)

    def _apply_current_locked_snapshot(self) -> tuple[bool, str]:
        with self._lock:
            want_on = bool(self._enabled)
            p_conf = self._parsed_conf
            opts = {
                "gateway_enabled": self._gateway_enabled,
                "routing_mode": self._routing_mode,
                "kill_switch": self._kill_switch,
                "allow_vpn_inbound": self._allow_vpn_inbound,
            }

        if not want_on or p_conf is None:
            if self.is_simulator:
                with self._lock:
                    self._sim_connected_since = 0.0
                    self._live_state["active"] = False
                    self._live_state["last_error"] = ""
                self._refresh_live_status(force=True)
                self._notify_change()
                return True, ""

            stop_res = self._invoke_hook("stop", timeout=15.0)
            self._refresh_live_status(force=True)
            self._notify_change()
            if not stop_res.get("ok"):
                return False, str(stop_res.get("error") or "Kunne ikke stoppe WireGuard.")
            return True, ""

        if self.is_simulator:
            with self._lock:
                if self._sim_connected_since <= 0:
                    self._sim_connected_since = time.time()
                self._live_state["last_error"] = ""
            self._refresh_live_status(force=True)
            self._notify_change()
            return True, ""

        hook_payload = {
            "interface": p_conf["interface"],
            "peers": p_conf["peers"],
            "options": opts,
        }
        apply_res = self._invoke_hook("apply", stdin_payload=hook_payload, timeout=28.0)
        ok = bool(apply_res.get("ok") and apply_res.get("active"))
        err_msg = "" if ok else str(apply_res.get("error") or "Kunne ikke aktivere WireGuard-tunnel.")
        self._refresh_live_status(force=True)
        with self._lock:
            self._live_state["last_error"] = err_msg
            if not ok:
                self._enabled = False
                self._save_config_locked()
        self._notify_change()
        return ok, err_msg

    def _boot_and_monitor_loop(self) -> None:
        time.sleep(2.0)
        # Koble til automatisk ved oppstart dersom auto_connect og enabled var lagret
        with self._lock:
            should_boot_connect = bool(self._parsed_conf is not None and self._enabled and self._auto_connect)
            if self._parsed_conf is not None and self._enabled and not self._auto_connect:
                self._enabled = False
                self._save_config_locked()

        if should_boot_connect:
            logger.info("Gjenoppretter WireGuard VPN-forbindelse «%s» ved oppstart...", self._profile_name)
            ok, err = self._apply_current_locked_snapshot()
            if not ok:
                logger.warning("Oppstartstilkobling av WireGuard feilet: %s", err)
        else:
            self._refresh_live_status(force=True)

        while not self._stop_event.wait(20.0):
            try:
                with self._lock:
                    want_on = bool(self._enabled and self._parsed_conf is not None)
                if want_on or Path("/sys/class/net/midio-wg0").exists():
                    st = self._refresh_live_status(force=True)
                    if want_on and not st.get("active") and not self.is_simulator:
                        logger.warning("WireGuard-grensesnittet midio-wg0 falt ned – kobler til på nytt...")
                        self._apply_current_locked_snapshot()
            except Exception as exc:
                logger.debug("WireGuard monitor-feil: %s", exc)

    def upload_config(
        self,
        raw_conf_text: str,
        profile_name: str = "",
        connect_now: bool = True,
        gateway_enabled: bool | None = None,
        routing_mode: str | None = None,
        kill_switch: bool | None = None,
        auto_connect: bool | None = None,
        allow_vpn_inbound: bool | None = None,
    ) -> tuple[bool, str, dict[str, Any]]:
        parsed = parse_wireguard_conf(raw_conf_text)
        with self._lock:
            ep_hint = ""
            if parsed["peers"] and parsed["peers"][0].get("endpoint"):
                ep_hint = str(parsed["peers"][0]["endpoint"]).rsplit(":", 1)[0].strip("[]")
            fallback_title = f"WireGuard ({ep_hint})" if ep_hint else "WireGuard VPN"
            self._profile_name = sanitize_profile_name(profile_name, fallback=fallback_title)
            self._parsed_conf = parsed
            self._updated_at = int(time.time())
            if gateway_enabled is not None:
                self._gateway_enabled = bool(gateway_enabled)
            if routing_mode is not None and str(routing_mode).strip().lower() in {"all", "gateway_only"}:
                self._routing_mode = str(routing_mode).strip().lower()
            if kill_switch is not None:
                self._kill_switch = bool(kill_switch)
            if auto_connect is not None:
                self._auto_connect = bool(auto_connect)
            if allow_vpn_inbound is not None:
                self._allow_vpn_inbound = bool(allow_vpn_inbound)
            if connect_now:
                self._enabled = True
                if self.is_simulator:
                    self._sim_connected_since = time.time()
            self._save_config_locked()

        ok = True
        err = ""
        if connect_now or self._live_state.get("active"):
            ok, err = self._apply_current_locked_snapshot()
        return ok, err, self.status(refresh=False)

    def update_options(self, options: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
        needs_reapply = False
        with self._lock:
            if "profile_name" in options and options["profile_name"] is not None:
                self._profile_name = sanitize_profile_name(str(options["profile_name"]), fallback=self._profile_name or "WireGuard VPN")
            if "auto_connect" in options and options["auto_connect"] is not None:
                self._auto_connect = bool(options["auto_connect"])

            for field, attr in (
                ("gateway_enabled", "_gateway_enabled"),
                ("kill_switch", "_kill_switch"),
                ("allow_vpn_inbound", "_allow_vpn_inbound"),
            ):
                if field in options and options[field] is not None:
                    new_v = bool(options[field])
                    if getattr(self, attr) != new_v:
                        setattr(self, attr, new_v)
                        needs_reapply = True

            if "routing_mode" in options and options["routing_mode"] is not None:
                rm = str(options["routing_mode"]).strip().lower()
                if rm not in {"all", "gateway_only"}:
                    raise ValueError("Ugyldig rutingmodus (velg 'all' eller 'gateway_only').")
                if self._routing_mode != rm:
                    self._routing_mode = rm
                    needs_reapply = True

            if "enabled" in options and options["enabled"] is not None:
                want_en = bool(options["enabled"])
                if want_en and self._parsed_conf is None:
                    raise ValueError("Last opp eller lim inn en WireGuard .conf-fil først.")
                if self._enabled != want_en:
                    self._enabled = want_en
                    if self.is_simulator and want_en:
                        self._sim_connected_since = time.time()
                    needs_reapply = True

            self._save_config_locked()
            is_currently_on = bool(self._enabled or self._live_state.get("active"))

        ok = True
        err = ""
        if needs_reapply and is_currently_on:
            ok, err = self._apply_current_locked_snapshot()
        else:
            self._notify_change()
        return ok, err, self.status(refresh=False)

    def connect(self) -> tuple[bool, str, dict[str, Any]]:
        with self._lock:
            if self._parsed_conf is None:
                return False, "Last opp eller lim inn en WireGuard .conf-fil først.", self.status(refresh=False)
            self._enabled = True
            if self.is_simulator:
                self._sim_connected_since = time.time()
            self._save_config_locked()
        ok, err = self._apply_current_locked_snapshot()
        return ok, err, self.status(refresh=False)

    def disconnect(self) -> tuple[bool, str, dict[str, Any]]:
        with self._lock:
            self._enabled = False
            self._sim_connected_since = 0.0
            self._save_config_locked()
        ok, err = self._apply_current_locked_snapshot()
        return ok, err, self.status(refresh=False)

    def delete_profile(self) -> tuple[bool, str, dict[str, Any]]:
        with self._lock:
            self._enabled = False
            self._parsed_conf = None
            self._profile_name = ""
            self._updated_at = 0
            self._sim_connected_since = 0.0
            self._save_config_locked()
        try:
            self.config_path.unlink(missing_ok=True)
        except OSError:
            pass
        ok, err = self._apply_current_locked_snapshot()
        return ok, err, self.status(refresh=False)

    def status(self, refresh: bool = True) -> dict[str, Any]:
        live = self._refresh_live_status(force=False) if refresh else dict(self._live_state)
        with self._lock:
            p_conf = self._parsed_conf
            has_profile = p_conf is not None
            iface_c = (p_conf or {}).get("interface") or {}
            peers_c = (p_conf or {}).get("peers") or []

            pub_peers: list[dict[str, Any]] = []
            live_by_pub = {str(lp.get("public_key") or ""): lp for lp in (live.get("peers") or [])}
            for p in peers_c:
                p_pub = str(p.get("public_key") or "")
                lp = live_by_pub.get(p_pub) or {}
                pub_peers.append({
                    "public_key": p_pub,
                    "public_key_masked": mask_wg_key(p_pub),
                    "has_preshared_key": bool(p.get("preshared_key")),
                    "endpoint": str(lp.get("endpoint") or p.get("endpoint") or ""),
                    "allowed_ips": list(p.get("allowed_ips") or []),
                    "persistent_keepalive": int(lp.get("persistent_keepalive") or p.get("persistent_keepalive") or 0),
                    "latest_handshake_ts": int(lp.get("latest_handshake_ts") or 0),
                    "rx_bytes": int(lp.get("rx_bytes") or 0),
                    "tx_bytes": int(lp.get("tx_bytes") or 0),
                })

            dns_list = list(iface_c.get("dns") or [])
            lan_ip = str(live.get("lan_ip") or "")
            is_full = bool((p_conf or {}).get("is_full_tunnel", False))
            all_allowed = list((p_conf or {}).get("all_allowed_ips") or [])

            recommended_dns = lan_ip if (self._gateway_enabled and lan_ip and (dns_list or is_full)) else (
                dns_list[0] if dns_list else "1.1.1.1"
            )

            return {
                "has_profile": has_profile,
                "profile_name": self._profile_name if has_profile else "",
                "enabled": bool(self._enabled and has_profile),
                "active": bool(live.get("active")),
                "wg_installed": bool(live.get("wg_installed", False)),
                "auto_connect": bool(self._auto_connect),
                "gateway_enabled": bool(self._gateway_enabled),
                "gateway_active": bool(live.get("active") and self._gateway_enabled),
                "routing_mode": self._routing_mode,
                "kill_switch": bool(self._kill_switch),
                "allow_vpn_inbound": bool(self._allow_vpn_inbound),
                "iface": str(live.get("iface") or ("midio-wg0" if live.get("active") else "")),
                "client_public_key": str(live.get("public_key") or iface_c.get("public_key") or ""),
                "private_key_masked": mask_wg_key(str(iface_c.get("private_key") or "")),
                "configured_addresses": list(iface_c.get("addresses") or []),
                "tunnel_ips": list(live.get("tunnel_ips") or iface_c.get("addresses") or []),
                "dns": dns_list,
                "mtu": iface_c.get("mtu"),
                "is_full_tunnel": is_full,
                "all_allowed_ips": all_allowed,
                "stripped_directives": list((p_conf or {}).get("stripped_directives") or []),
                "peers": pub_peers,
                "primary_endpoint": pub_peers[0]["endpoint"] if pub_peers else "",
                "rx_bytes": int(live.get("rx_bytes") or 0),
                "tx_bytes": int(live.get("tx_bytes") or 0),
                "latest_handshake_ts": int(live.get("latest_handshake_ts") or 0),
                "handshake_age_sec": live.get("handshake_age_sec"),
                "handshake_ok": bool(live.get("handshake_ok", False)),
                "lan_ip": lan_ip,
                "lan_iface": str(live.get("lan_iface") or ""),
                "lan_cidrs": list(live.get("lan_cidrs") or []),
                "gateway_guide": {
                    "gateway_ip": lan_ip,
                    "dns_ip": recommended_dns,
                    "vpn_dns_ips": dns_list,
                    "is_full_tunnel": is_full,
                    "routed_subnets": all_allowed,
                },
                "updated_at": self._updated_at,
                "last_error": str(live.get("last_error") or ""),
            }

    def shutdown(self) -> None:
        self._stop_event.set()
