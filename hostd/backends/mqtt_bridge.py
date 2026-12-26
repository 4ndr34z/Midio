"""100 % ren stdlib MQTT v3.1.1-klient med full Home Assistant Auto-Discovery for Midio (0 eksterne pakker)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import ipaddress
import json
import logging
import os
import re
import shutil
import socket
import ssl
import struct
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger("midio.mqtt")

_SAFE_HOST_RE = re.compile(r"^[A-Za-z0-9.-]{1,253}$")
_SAFE_PREFIX_RE = re.compile(r"^[A-Za-z0-9_-]{2,40}$")
HA_DISCOVERY_ENTITY_COUNT = 16


class MqttConnackError(ConnectionError):
    """Strukturert feil når MQTT-broker avviser CONNECT med ikke-null CONNACK-kode."""

    def __init__(self, rc: int) -> None:
        self.rc = int(rc)
        code, msg = describe_connack_code(self.rc)
        self.error_code = code
        super().__init__(msg)


def describe_connack_code(rc: int) -> tuple[str, str]:
    if rc == 1:
        return "bad_protocol", "MQTT-broker avviste protokollversjonen (kode 1)."
    if rc == 2:
        return "identifier_rejected", "MQTT-broker avviste klient-ID (kode 2)."
    if rc == 3:
        return "server_unavailable", "MQTT-tjenesten er ikke klar på brokeren ennå (kode 3)."
    if rc in (4, 5):
        return (
            "auth_failed",
            "Feil brukernavn eller passord (bruk en Home Assistant-brukerkonto for Mosquitto).",
        )
    return "connack_rejected", f"MQTT-broker avviste pålogging (CONNACK kode {rc})."


def classify_mqtt_exception(exc: BaseException) -> tuple[str, str]:
    if isinstance(exc, MqttConnackError):
        return exc.error_code, str(exc)
    if isinstance(exc, ssl.SSLError):
        return "tls_error", "TLS-feil mot MQTT-broker (bruk port 1883 uten TLS på lokalnettet)."
    if isinstance(exc, socket.gaierror):
        return "dns_failed", "Fant ikke vertsnavnet på lokalnettet (prøv «Søk på lokalnettet» for IP-adresse)."
    if isinstance(exc, ConnectionRefusedError):
        return "connection_refused", "Tilkobling avvist på MQTT-porten (sjekk at Mosquitto broker kjører)."
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return "timeout", "Tidsavbrudd mot MQTT-broker (sjekk IP-adresse, VLAN og brannmur)."
    msg = str(exc or "").strip()
    low = msg.lower()
    if "errno 111" in low or "connection refused" in low:
        return "connection_refused", "Tilkobling avvist på MQTT-porten (sjekk at Mosquitto broker kjører)."
    if "timed out" in low or "timeout" in low:
        return "timeout", "Tidsavbrudd mot MQTT-broker (sjekk IP-adresse, VLAN og brannmur)."
    return "network_error", (msg[:160] or "Kunne ikke koble til MQTT-broker.")


def is_private_lan_ipv4(raw_ip: str) -> bool:
    try:
        ip_obj = ipaddress.ip_address((raw_ip or "").strip())
    except ValueError:
        return False
    return bool(
        isinstance(ip_obj, ipaddress.IPv4Address)
        and ip_obj.is_private
        and not ip_obj.is_loopback
        and not ip_obj.is_link_local
        and not ip_obj.is_multicast
        and not ip_obj.is_unspecified
    )


def resolve_private_lan_host(host: str) -> str:
    """Løser opp og validerer at et vertsnavn eller en IP peker til en privat RFC1918 LAN IPv4 (SSRF-vern)."""
    clean = (host or "").strip()[:253]
    if not clean or not _SAFE_HOST_RE.match(clean):
        raise ValueError("Ugyldig vertsnavn eller IP-adresse.")
    if is_private_lan_ipv4(clean):
        return clean
    try:
        ip_candidate = ipaddress.ip_address(clean)
    except ValueError:
        ip_candidate = None
    if ip_candidate is not None:
        raise ValueError("Kun lokale privatnett-adresser (LAN) støttes.")
    infos = socket.getaddrinfo(clean, None, socket.AF_INET, socket.SOCK_STREAM)
    for info in infos:
        resolved = str(info[4][0] or "").strip()
        if is_private_lan_ipv4(resolved):
            return resolved
    raise ValueError("Vertsnavnet peker ikke til en lokal privatnett-adresse (LAN).")


def _tcp_port_open(ip_str: str, port: int, timeout_s: float = 0.25) -> bool:
    try:
        with socket.create_connection((ip_str, int(port)), timeout=timeout_s):
            return True
    except OSError:
        return False


def _http_fetch_snippet(ip_str: str, port: int, path: str = "/", timeout_s: float = 0.75) -> str:
    url = f"http://{ip_str}:{port}{path}" if port != 80 else f"http://{ip_str}{path}"
    req = urllib.request.Request(url, headers={"User-Agent": "Midio-HA-Discovery/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return resp.read(3072).decode("utf-8", errors="ignore")
    except Exception:
        return ""


def probe_homeassistant_host(
    ip_str: str,
    *,
    hostname_hint: str = "",
    mqtt_port: int = 1883,
    timeout_s: float = 0.65,
    assume_ha: bool = False,
) -> dict[str, Any] | None:
    """Undersøker om en privat LAN-IP kjører Home Assistant (8123 / 80 / Observer 4357) og/eller MQTT (1883)."""
    if not is_private_lan_ipv4(ip_str):
        return None
    m_port = int(mqtt_port) if 1 <= int(mqtt_port) <= 65535 else 1883
    mqtt_open = _tcp_port_open(ip_str, m_port, timeout_s=min(0.45, timeout_s))
    obs_open = _tcp_port_open(ip_str, 4357, timeout_s=min(0.35, timeout_s))
    p8123_open = _tcp_port_open(ip_str, 8123, timeout_s=min(0.35, timeout_s))

    ha_observer = False
    if obs_open:
        obs_html = _http_fetch_snippet(ip_str, 4357, "/", timeout_s=timeout_s).lower()
        if "home assistant observer" in obs_html:
            ha_observer = True

    ha_port: int | None = None
    if p8123_open:
        body_8123 = _http_fetch_snippet(ip_str, 8123, "/", timeout_s=timeout_s).lower()
        if "<title>home assistant</title>" in body_8123 or "ha-launch-screen" in body_8123 or ha_observer or assume_ha:
            ha_port = 8123

    # Støtt Home Assistant satt opp på port 80 (f.eks. nyere HAOS / custom port) uten falske positiver
    if ha_port is None and (ha_observer or assume_ha or _tcp_port_open(ip_str, 80, timeout_s=min(0.3, timeout_s))):
        body_80 = _http_fetch_snippet(ip_str, 80, "/", timeout_s=timeout_s).lower()
        if "<title>home assistant</title>" in body_80 or "ha-launch-screen" in body_80:
            ha_port = 80

    is_ha = bool(ha_port is not None or ha_observer or assume_ha)
    if not is_ha and not mqtt_open:
        return None

    if ha_port == 80:
        ha_url = f"http://{ip_str}"
    elif ha_port is not None:
        ha_url = f"http://{ip_str}:{ha_port}"
    elif ha_observer:
        ha_url = f"http://{ip_str}:8123"
    else:
        ha_url = ""

    clean_hint = (hostname_hint or "").strip().rstrip(".")
    return {
        "ip": ip_str,
        "hostname": clean_hint,
        "is_homeassistant": is_ha,
        "ha_port": ha_port,
        "ha_web_url": ha_url,
        "ha_observer": ha_observer,
        "mqtt_open": mqtt_open,
        "mqtt_port": m_port,
    }


def discover_lan_homeassistant_and_mqtt(own_lan_ip: str = "") -> list[dict[str, Any]]:
    """Oppdager Home Assistant-instanser og MQTT-brokere på lokalnettet (mDNS, DNS, ARP og /24-probe)."""
    candidates: dict[str, dict[str, Any]] = {}

    def _register(raw_ip: str, *, hostname: str = "", mqtt_port: int = 1883, assume_ha: bool = False) -> None:
        cip = (raw_ip or "").strip()
        if not is_private_lan_ipv4(cip):
            return
        cur = candidates.get(cip)
        if cur is None:
            candidates[cip] = {
                "hostname": (hostname or "").strip().rstrip(".")[:120],
                "mqtt_port": int(mqtt_port) if 1 <= int(mqtt_port) <= 65535 else 1883,
                "assume_ha": bool(assume_ha),
                "high_priority": True,
            }
        else:
            if hostname and not cur["hostname"]:
                cur["hostname"] = hostname.strip().rstrip(".")[:120]
            if assume_ha:
                cur["assume_ha"] = True
            if mqtt_port and mqtt_port != 1883:
                cur["mqtt_port"] = int(mqtt_port)
            cur["high_priority"] = True

    # 1. mDNS / Avahi (_home-assistant._tcp og _mqtt._tcp) + parallelle vertsnavn-oppslag (maks ~1.3s)
    avahi = shutil.which("avahi-browse")

    def _run_avahi(svc_type: str, is_ha_svc: bool) -> list[tuple[str, str, int, bool]]:
        hits: list[tuple[str, str, int, bool]] = []
        if not avahi:
            return hits
        try:
            res = subprocess.run(
                [avahi, "-rtkp", svc_type],
                capture_output=True,
                text=True,
                timeout=1.3,
                check=False,
            )
            for line in (res.stdout or "").splitlines():
                if not line.startswith("="):
                    continue
                parts = line.split(";")
                if len(parts) >= 9:
                    host_col = parts[6].strip()
                    ip_col = parts[7].strip()
                    try:
                        port_col = int(parts[8].strip())
                    except ValueError:
                        port_col = 1883
                    hits.append((ip_col, host_col, (port_col if not is_ha_svc else 1883), is_ha_svc))
        except Exception:
            pass
        return hits

    def _try_resolve_name(host_guess: str, is_ha_guess: bool) -> tuple[str, str, bool] | None:
        try:
            resolved = resolve_private_lan_host(host_guess)
            return (resolved, host_guess, is_ha_guess)
        except Exception:
            return None

    disc_pool = ThreadPoolExecutor(max_workers=6)
    try:
        avahi_futs = [
            disc_pool.submit(_run_avahi, "_home-assistant._tcp", True),
            disc_pool.submit(_run_avahi, "_mqtt._tcp", False),
        ]
        dns_futs = [
            disc_pool.submit(_try_resolve_name, "homeassistant.local", True),
            disc_pool.submit(_try_resolve_name, "homeassistant", True),
            disc_pool.submit(_try_resolve_name, "mqtt.local", False),
            disc_pool.submit(_try_resolve_name, "mosquitto.local", False),
        ]
        for fut in avahi_futs:
            try:
                for ip_col, host_col, m_port, is_ha_svc in fut.result(timeout=1.5):
                    _register(ip_col, hostname=host_col, mqtt_port=m_port, assume_ha=is_ha_svc)
            except Exception:
                pass
        dns_deadline = time.monotonic() + 1.2
        for fut in dns_futs:
            rem = max(0.05, dns_deadline - time.monotonic())
            try:
                item = fut.result(timeout=rem)
                if item:
                    _register(item[0], hostname=item[1], assume_ha=item[2])
            except Exception:
                pass
    finally:
        disc_pool.shutdown(wait=False, cancel_futures=True)

    # 2. ARP-nabotabell (alltid raskt) + full /24-sweep dersom mDNS ikke allerede fant enheter på dette subnettet
    arp_ips: list[str] = []
    arp_file = Path("/proc/net/arp")
    if arp_file.is_file():
        try:
            for line in arp_file.read_text(encoding="utf-8", errors="ignore").splitlines()[1:]:
                cols = line.split()
                if len(cols) >= 4 and cols[2] != "0x0" and cols[3] != "00:00:00:00:00:00":
                    ip_col = cols[0].strip()
                    if is_private_lan_ipv4(ip_col) and ip_col not in candidates and ip_col not in arp_ips:
                        arp_ips.append(ip_col)
        except OSError:
            pass

    sweep_ips: list[str] = list(arp_ips)
    own_prefix = ".".join(own_lan_ip.strip().split(".")[:3]) if is_private_lan_ipv4(own_lan_ip) else ""
    has_same_subnet_mdns_hit = bool(
        own_prefix and any(ip_k.startswith(f"{own_prefix}.") for ip_k in candidates)
    )
    if own_prefix and not has_same_subnet_mdns_hit:
        for host_num in range(1, 255):
            ip_cand = f"{own_prefix}.{host_num}"
            if ip_cand != own_lan_ip and ip_cand not in candidates and ip_cand not in sweep_ips:
                sweep_ips.append(ip_cand)

    def _fast_precheck(ip_cand: str) -> str | None:
        # Sjekk MQTT (1883), HA Web (8123) og HAOS Observer (4357 - fanger også HAOS på port 80!)
        for p in (1883, 8123, 4357):
            if _tcp_port_open(ip_cand, p, timeout_s=0.12):
                return ip_cand
        return None

    if sweep_ips:
        with ThreadPoolExecutor(max_workers=min(64, len(sweep_ips))) as pool:
            for hit_ip in pool.map(_fast_precheck, sweep_ips):
                if hit_ip:
                    _register(hit_ip)

    if not candidates:
        return []

    found: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=min(12, len(candidates))) as pool:
        futs = {
            pool.submit(
                probe_homeassistant_host,
                ip_key,
                hostname_hint=meta["hostname"],
                mqtt_port=meta["mqtt_port"],
                timeout_s=0.7,
                assume_ha=meta["assume_ha"],
            ): ip_key
            for ip_key, meta in candidates.items()
        }
        for fut in as_completed(futs):
            try:
                info = fut.result()
                if info:
                    found.append(info)
            except Exception:
                pass

    found.sort(
        key=lambda item: (
            0 if (item.get("is_homeassistant") and item.get("mqtt_open")) else (1 if item.get("is_homeassistant") else 2),
            tuple(int(part) for part in str(item.get("ip") or "0.0.0.0").split(".")),
        )
    )
    return found


def _encode_varlen(length: int) -> bytes:
    out = bytearray()
    val = max(0, int(length))
    while True:
        digit = val % 128
        val //= 128
        if val > 0:
            digit |= 0x80
        out.append(digit)
        if val == 0:
            break
    return bytes(out)


def _encode_str(s: str) -> bytes:
    raw = (s or "").encode("utf-8")
    return struct.pack("!H", len(raw)) + raw


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("MQTT-forbindelse lukket av broker")
        buf.extend(chunk)
    return bytes(buf)


def _read_packet(sock: socket.socket) -> tuple[int, bytes]:
    first = _recv_exact(sock, 1)[0]
    mult = 1
    rem_len = 0
    for _ in range(4):
        b = _recv_exact(sock, 1)[0]
        rem_len += (b & 0x7F) * mult
        if (b & 0x80) == 0:
            break
        mult *= 128
    payload = _recv_exact(sock, rem_len) if rem_len > 0 else b""
    return first, payload


def _build_connect_packet(
    *,
    client_id: str,
    keepalive_sec: int,
    will_topic: str,
    will_payload: str,
    username: str = "",
    password: str = "",
) -> bytes:
    var_hdr = bytearray()
    var_hdr.extend(_encode_str("MQTT"))
    var_hdr.append(0x04)  # MQTT v3.1.1
    # Flags: Clean Session (0x02) | Will Flag (0x04) | Will Retain (0x20)
    flags = 0x02 | 0x04 | 0x20
    if username:
        flags |= 0x80
        if password:
            flags |= 0x40
    var_hdr.append(flags)
    var_hdr.extend(struct.pack("!H", keepalive_sec))

    body = bytearray()
    body.extend(_encode_str(client_id))
    body.extend(_encode_str(will_topic))
    body.extend(_encode_str(will_payload))
    if username:
        body.extend(_encode_str(username))
        if password:
            body.extend(_encode_str(password))

    full = bytes(var_hdr) + bytes(body)
    return bytes([0x10]) + _encode_varlen(len(full)) + full


def _build_publish_packet(topic: str, payload: str | bytes, retain: bool = False) -> bytes:
    raw_pay = payload.encode("utf-8") if isinstance(payload, str) else payload
    hdr_byte = 0x30 | (0x01 if retain else 0x00)
    body = _encode_str(topic) + raw_pay
    return bytes([hdr_byte]) + _encode_varlen(len(body)) + body


def _build_subscribe_packet(packet_id: int, topics: list[str]) -> bytes:
    body = bytearray(struct.pack("!H", packet_id & 0xFFFF))
    for t in topics:
        body.extend(_encode_str(t))
        body.append(0x00)  # QoS 0
    return bytes([0x82]) + _encode_varlen(len(body)) + bytes(body)


class MidioMqttBridge:
    """Selvstendig lokal MQTT + Home Assistant Auto-Discovery bro for Midio."""

    def __init__(
        self,
        *,
        state_dir: Path,
        node_id: str,
        device_name: str,
        hostname_local: str,
        on_command: Callable[[str, str], None],
    ) -> None:
        self.state_dir = state_dir
        self.config_path = self.state_dir / "mqtt_config.json"
        self.node_id = re.sub(r"[^a-z0-9_]", "_", (node_id or "midio").lower()).strip("_")[:32] or "midio"
        self.device_name = device_name or "Midio"
        self.hostname_local = hostname_local or "midio.local"
        self.on_command = on_command

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._reconnect_event = threading.Event()
        self._sock: socket.socket | None = None
        self._connected = False
        self._last_error = ""
        self._last_error_code = ""
        self._entity_count = HA_DISCOVERY_ENTITY_COUNT
        self._messages_tx = 0
        self._messages_rx = 0

        self._cfg: dict[str, Any] = {
            "enabled": False,
            "broker_host": "",
            "broker_port": 1883,
            "use_tls": False,
            "username": "",
            "password": "",
            "discovery_prefix": "homeassistant",
            "topic_prefix": "midio",
        }
        self._favorite_names: list[str] = []
        self._scene_names: list[str] = ["Kun denne boksen", "Grupper hele flåten"]
        self._last_state_json = ""
        self._last_light_hex = ""
        self._last_discovery_sig = ""

        self._load()
        self._thread = threading.Thread(target=self._worker_loop, name="midio-mqtt-bridge", daemon=True)
        self._thread.start()

    def _load(self) -> None:
        if not self.config_path.is_file():
            return
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._apply_cfg_locked(raw)
        except (OSError, ValueError):
            pass

    def _apply_cfg_locked(self, raw: dict[str, Any]) -> None:
        if "enabled" in raw:
            self._cfg["enabled"] = bool(raw["enabled"])
        if "broker_host" in raw:
            h = str(raw.get("broker_host") or "").strip()[:253]
            if not h:
                self._cfg["broker_host"] = ""
            elif _SAFE_HOST_RE.match(h):
                self._cfg["broker_host"] = h
            else:
                raise ValueError("Ugyldig MQTT broker-vertsnavn eller IP-adresse.")
        if "broker_port" in raw and raw["broker_port"] is not None:
            p = int(raw["broker_port"])
            if p < 1 or p > 65535:
                raise ValueError("MQTT-port må være mellom 1 og 65535.")
            self._cfg["broker_port"] = p
        if "use_tls" in raw:
            self._cfg["use_tls"] = bool(raw["use_tls"])
        if "username" in raw:
            self._cfg["username"] = str(raw.get("username") or "").strip()[:120]
        if "password" in raw and raw.get("password") != "********":
            self._cfg["password"] = str(raw.get("password") or "")[:200]
        if "discovery_prefix" in raw:
            dp = str(raw.get("discovery_prefix") or "homeassistant").strip()
            if _SAFE_PREFIX_RE.match(dp):
                self._cfg["discovery_prefix"] = dp
        if "topic_prefix" in raw:
            tp = str(raw.get("topic_prefix") or "midio").strip()
            if _SAFE_PREFIX_RE.match(tp):
                self._cfg["topic_prefix"] = tp

    def configure(self, updates: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._apply_cfg_locked(updates)
            try:
                self.state_dir.mkdir(parents=True, exist_ok=True)
                tmp = self.config_path.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(self._cfg, ensure_ascii=False, indent=2), encoding="utf-8")
                os.chmod(tmp, 0o600)
                tmp.replace(self.config_path)
            except OSError as exc:
                logger.warning("Kunne ikke lagre mqtt_config.json: %s", exc)
            s = self._sock
            self._sock = None
            self._connected = False
        if s is not None:
            try:
                s.close()
            except OSError:
                pass
        self._reconnect_event.set()
        return self.status()

    def update_device_identity(self, device_name: str, hostname_local: str) -> None:
        with self._lock:
            self.device_name = device_name or self.device_name
            self.hostname_local = hostname_local or self.hostname_local
            self._last_discovery_sig = ""

    def update_catalog_options(self, favorite_names: list[str], scene_names: list[str]) -> None:
        clean_favs = [str(x).strip()[:60] for x in favorite_names if str(x).strip()][:24]
        clean_scenes = ["Kun denne boksen", "Grupper hele flåten"] + [
            str(x).strip()[:60] for x in scene_names if str(x).strip()
        ][:16]
        with self._lock:
            changed = (clean_favs != self._favorite_names) or (clean_scenes != self._scene_names)
            self._favorite_names = clean_favs
            self._scene_names = clean_scenes
            conn = self._connected
        if changed and conn:
            self.publish_ha_discovery()

    def status(self) -> dict[str, Any]:
        with self._lock:
            safe_cfg = dict(self._cfg)
            has_pw = bool(safe_cfg.get("password"))
            safe_cfg["password"] = "********" if has_pw else ""
            safe_cfg["has_password"] = has_pw
            return {
                "enabled": bool(self._cfg["enabled"]),
                "connected": self._connected,
                "node_id": self.node_id,
                "base_topic": f"{self._cfg['topic_prefix']}/{self.node_id}",
                "last_error": self._last_error,
                "last_error_code": self._last_error_code,
                "entity_count": self._entity_count,
                "messages_tx": self._messages_tx,
                "messages_rx": self._messages_rx,
                "config": safe_cfg,
            }

    def _send_packet(self, pkt: bytes) -> bool:
        with self._lock:
            s = self._sock
            if s is None or not self._connected:
                return False
            try:
                s.sendall(pkt)
                self._messages_tx += 1
                return True
            except OSError as exc:
                self._last_error = str(exc)[:140]
                self._connected = False
                try:
                    s.close()
                except OSError:
                    pass
                self._sock = None
                return False

    def publish_event(self, event_type: str, payload: dict[str, Any]) -> None:
        with self._lock:
            if not self._connected:
                return
            base = f"{self._cfg['topic_prefix']}/{self.node_id}"
        self._send_packet(_build_publish_packet(f"{base}/event/{event_type}", json.dumps(payload, ensure_ascii=False), retain=False))

    def publish_state(self, status_dict: dict[str, Any], force: bool = False) -> None:
        with self._lock:
            if not self._connected:
                return
            base = f"{self._cfg['topic_prefix']}/{self.node_id}"

        src = str(status_dict.get("source") or "idle")
        playing = bool(status_dict.get("playing"))
        st_obj = status_dict.get("current_station") or {}
        st_name = str(st_obj.get("name") or "")
        title = str(status_dict.get("track_title") or st_name or "Klar")
        artist = str(status_dict.get("track_artist") or "")
        now_label = f"{artist} – {title}".strip(" –") if artist else title
        tv_obj = status_dict.get("tv") or {}
        casting = bool(src in {"webrtc", "screencast", "miracast", "video"} or tv_obj.get("webrtc_active") or tv_obj.get("screencast_active"))
        dsp = status_dict.get("dsp") or {}
        atm = status_dict.get("atmosphere") or {}
        ss = atm.get("soundscape") or {}
        primary_hex = str(atm.get("primary_hex") or "#f59e0b")
        primary_rgb = atm.get("primary_rgb") if isinstance(atm.get("primary_rgb"), list) and len(atm.get("primary_rgb")) == 3 else [245, 158, 11]

        state_payload = {
            "play": "ON" if playing else "OFF",
            "mute": "ON" if status_dict.get("muted") else "OFF",
            "volume": int(status_dict.get("volume", 55)),
            "source": src,
            "station": st_name,
            "now_playing": now_label[:120],
            "artist": artist[:80],
            "title": title[:80],
            "eq_preset": str(dsp.get("profile") or "flat"),
            "loudness": "ON" if dsp.get("loudness_enabled") else "OFF",
            "tv_casting": "ON" if casting else "OFF",
            "soundscape": str(ss.get("mode") or "off"),
            "mood": str(atm.get("active_mood_label") or "Av"),
            "album_hex": primary_hex,
            "album_rgb": primary_rgb,
        }
        encoded = json.dumps(state_payload, ensure_ascii=False, sort_keys=True)
        light_topic = str((atm.get("config") or {}).get("mqtt_light_topic") or "").strip()
        cinema_fx_live = bool(atm.get("cinema_override_active") and atm.get("cinema_fx_enabled"))
        send_light = False
        with self._lock:
            if not force and encoded == self._last_state_json:
                return
            self._last_state_json = encoded
            if playing and light_topic and not cinema_fx_live and primary_hex != self._last_light_hex:
                self._last_light_hex = primary_hex
                send_light = True
        self._send_packet(_build_publish_packet(f"{base}/state", encoded, retain=True))
        if send_light and "/" in light_topic and not light_topic.startswith("$"):
            light_msg = json.dumps(
                {"state": "ON", "color": {"r": int(primary_rgb[0]), "g": int(primary_rgb[1]), "b": int(primary_rgb[2])}},
                ensure_ascii=False,
            )
            self._send_packet(_build_publish_packet(light_topic, light_msg, retain=False))

    def publish_direct_light_command(
        self,
        topic: str,
        rgb: tuple[int, int, int],
        brightness_pct: int,
        transition_s: float = 0.0,
    ) -> None:
        clean_t = (topic or "").strip()
        if not clean_t or "/" not in clean_t or clean_t.startswith("$"):
            return
        with self._lock:
            if not self._connected:
                return
        bri_254 = max(1, min(254, int(round((max(1, min(100, int(brightness_pct))) / 100.0) * 254))))
        trans_val: int | float = 0 if transition_s <= 0.01 else round(float(transition_s), 2)
        payload = json.dumps(
            {
                "state": "ON",
                "brightness": bri_254,
                "color": {
                    "r": max(0, min(255, int(rgb[0]))),
                    "g": max(0, min(255, int(rgb[1]))),
                    "b": max(0, min(255, int(rgb[2]))),
                },
                "transition": trans_val,
            },
            ensure_ascii=False,
        )
        self._send_packet(_build_publish_packet(clean_t, payload, retain=False))

    def publish_ha_discovery(self) -> None:
        with self._lock:
            if not self._connected:
                return
            dp = str(self._cfg["discovery_prefix"])
            tp = str(self._cfg["topic_prefix"])
            nid = self.node_id
            dev_name = self.device_name
            host_loc = self.hostname_local
            favs = list(self._favorite_names) or ["NRK P1"]
            scenes = list(self._scene_names)

        base = f"{tp}/{nid}"
        avail_topic = f"{base}/availability"
        state_topic = f"{base}/state"
        dev_block = {
            "identifiers": [f"midio_{nid}"],
            "name": dev_name,
            "manufacturer": "Midio Hi-Fi",
            "model": "Midio Multi-Room & TV Streamer",
            "sw_version": "2.7 TrueRoom",
            "configuration_url": f"https://{host_loc}",
        }

        entities: list[tuple[str, str, dict[str, Any]]] = [
            (
                "switch",
                "play",
                {
                    "name": "Avspilling",
                    "icon": "mdi:play-pause",
                    "state_topic": state_topic,
                    "value_template": "{{ value_json.play }}",
                    "command_topic": f"{base}/cmd/play",
                    "payload_on": "ON",
                    "payload_off": "OFF",
                },
            ),
            (
                "switch",
                "mute",
                {
                    "name": "Demp lyd",
                    "icon": "mdi:volume-mute",
                    "state_topic": state_topic,
                    "value_template": "{{ value_json.mute }}",
                    "command_topic": f"{base}/cmd/mute",
                    "payload_on": "ON",
                    "payload_off": "OFF",
                },
            ),
            (
                "switch",
                "loudness",
                {
                    "name": "Kvelds-Loudness",
                    "icon": "mdi:ear-hearing",
                    "state_topic": state_topic,
                    "value_template": "{{ value_json.loudness }}",
                    "command_topic": f"{base}/cmd/loudness",
                    "payload_on": "ON",
                    "payload_off": "OFF",
                },
            ),
            (
                "number",
                "volume",
                {
                    "name": "Mastervolum",
                    "icon": "mdi:volume-high",
                    "min": 0,
                    "max": 100,
                    "step": 1,
                    "unit_of_measurement": "%",
                    "state_topic": state_topic,
                    "value_template": "{{ value_json.volume }}",
                    "command_topic": f"{base}/cmd/volume",
                },
            ),
            (
                "select",
                "station",
                {
                    "name": "Favorittkanal",
                    "icon": "mdi:radio",
                    "options": favs,
                    "state_topic": state_topic,
                    "value_template": "{{ value_json.station }}",
                    "command_topic": f"{base}/cmd/station",
                },
            ),
            (
                "select",
                "scene",
                {
                    "name": "Rom-scene & Flåte",
                    "icon": "mdi:speaker-multiple",
                    "options": scenes,
                    "command_topic": f"{base}/cmd/scene",
                },
            ),
            (
                "select",
                "eq_preset",
                {
                    "name": "Lydprofil (10-bånds EQ)",
                    "icon": "mdi:tune-vertical",
                    "options": ["flat", "warm", "voice", "action", "night", "bass", "custom"],
                    "state_topic": state_topic,
                    "value_template": "{{ value_json.eq_preset }}",
                    "command_topic": f"{base}/cmd/eq_preset",
                },
            ),
            (
                "button",
                "nrk_restart",
                {
                    "name": "Start NRK-program fra begynnelsen",
                    "icon": "mdi:restart",
                    "command_topic": f"{base}/cmd/nrk_restart",
                    "payload_press": "PRESS",
                },
            ),
            (
                "button",
                "linein",
                {
                    "name": "Start Platespiller / Line-In",
                    "icon": "mdi:album",
                    "command_topic": f"{base}/cmd/linein",
                    "payload_press": "PRESS",
                },
            ),
            (
                "sensor",
                "source",
                {
                    "name": "Aktiv kilde",
                    "icon": "mdi:audio-input-stereo-minijack",
                    "state_topic": state_topic,
                    "value_template": "{{ value_json.source }}",
                },
            ),
            (
                "sensor",
                "now_playing",
                {
                    "name": "Spilles nå",
                    "icon": "mdi:music-note",
                    "state_topic": state_topic,
                    "value_template": "{{ value_json.now_playing }}",
                },
            ),
            (
                "binary_sensor",
                "tv_casting",
                {
                    "name": "TV Skjermdeling aktiv",
                    "device_class": "running",
                    "icon": "mdi:television-play",
                    "state_topic": state_topic,
                    "value_template": "{{ value_json.tv_casting }}",
                    "payload_on": "ON",
                    "payload_off": "OFF",
                },
            ),
            (
                "select",
                "mood",
                {
                    "name": "Stemning",
                    "icon": "mdi:creation",
                    "options": ["Av", "Peiskveld", "Regn & Ro", "Nattskog", "Vinyl & Lounge", "Albumglød", "Fest & Energi"],
                    "state_topic": state_topic,
                    "value_template": "{{ value_json.mood }}",
                    "command_topic": f"{base}/cmd/mood",
                },
            ),
            (
                "select",
                "soundscape",
                {
                    "name": "Nordisk Lydlandskap",
                    "icon": "mdi:pine-tree",
                    "options": ["off", "fireplace", "coastal_rain", "night_forest", "vinyl_warmth"],
                    "state_topic": state_topic,
                    "value_template": "{{ value_json.soundscape }}",
                    "command_topic": f"{base}/cmd/soundscape",
                },
            ),
            (
                "sensor",
                "album_palette",
                {
                    "name": "Albumcover Fargepalett",
                    "icon": "mdi:palette",
                    "state_topic": state_topic,
                    "value_template": "{{ value_json.album_hex }}",
                },
            ),
            (
                "button",
                "intercom_dinner",
                {
                    "name": "Hus-Intercom: Middagen er klar!",
                    "icon": "mdi:bullhorn",
                    "command_topic": f"{base}/cmd/intercom",
                    "payload_press": "dinner",
                },
            ),
        ]

        with self._lock:
            self._entity_count = len(entities)

        for comp, obj_id, spec in entities:
            full_uid = f"midio_{nid}_{obj_id}"
            cfg_payload = {
                **spec,
                "unique_id": full_uid,
                "object_id": full_uid,
                "availability_topic": avail_topic,
                "payload_available": "online",
                "payload_not_available": "offline",
                "device": dev_block,
            }
            disc_topic = f"{dp}/{comp}/{full_uid}/config"
            self._send_packet(_build_publish_packet(disc_topic, json.dumps(cfg_payload, ensure_ascii=False), retain=True))

    def republish_now(self, status_dict: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            is_conn = self._connected
        if not is_conn:
            self._reconnect_event.set()
            return {
                "republished": False,
                "entity_count": self._entity_count,
                "mqtt": self.status(),
            }
        self.publish_ha_discovery()
        if isinstance(status_dict, dict):
            self.publish_state(status_dict, force=True)
        return {
            "republished": True,
            "entity_count": self._entity_count,
            "mqtt": self.status(),
        }

    def test_connection(self, raw_cfg: dict[str, Any]) -> dict[str, Any]:
        """Tester MQTT-forbindelse og Home Assistant-tilstedeværelse uten å endre lagret oppsett."""
        with self._lock:
            saved_host = str(self._cfg.get("broker_host") or "").strip()
            saved_port = int(self._cfg.get("broker_port") or 1883)
            saved_tls = bool(self._cfg.get("use_tls"))
            saved_user = str(self._cfg.get("username") or "")
            saved_pw = str(self._cfg.get("password") or "")
            tp = str(self._cfg.get("topic_prefix") or "midio")

        host = str(raw_cfg.get("broker_host") if "broker_host" in raw_cfg else saved_host).strip()[:253]
        if not host or not _SAFE_HOST_RE.match(host):
            return {
                "ok": False,
                "stage": "invalid_input",
                "error_code": "invalid_input",
                "message": "Skriv inn IP-adresse eller bruk «Søk på lokalnettet» først.",
                "ha_detected": False,
                "ha_web_url": "",
                "mqtt_port_open": False,
            }
        try:
            port = int(raw_cfg.get("broker_port") if raw_cfg.get("broker_port") not in (None, "") else saved_port)
        except (TypeError, ValueError):
            port = 0
        if port < 1 or port > 65535:
            return {
                "ok": False,
                "stage": "invalid_input",
                "error_code": "invalid_input",
                "message": "MQTT-port må være et tall mellom 1 og 65535 (standard er 1883).",
                "ha_detected": False,
                "ha_web_url": "",
                "mqtt_port_open": False,
            }

        use_tls = bool(raw_cfg["use_tls"]) if "use_tls" in raw_cfg else saved_tls
        user = str(raw_cfg.get("username") if "username" in raw_cfg else saved_user).strip()[:120]
        raw_pw = raw_cfg.get("password")
        if raw_pw == "********":
            pw = saved_pw if (saved_host and host.lower() == saved_host.lower()) else ""
        else:
            pw = str(raw_pw or "")[:200]

        try:
            resolved_ip = resolve_private_lan_host(host)
        except socket.gaierror:
            return {
                "ok": False,
                "stage": "dns_failed",
                "error_code": "dns_failed",
                "message": f"Fant ikke «{host}» på lokalnettet. Klikk «Søk på lokalnettet» for å finne IP-adressen.",
                "ha_detected": False,
                "ha_web_url": "",
                "mqtt_port_open": False,
            }
        except ValueError as exc:
            return {
                "ok": False,
                "stage": "invalid_input",
                "error_code": "invalid_input",
                "message": str(exc),
                "ha_detected": False,
                "ha_web_url": "",
                "mqtt_port_open": False,
            }

        ha_info = probe_homeassistant_host(resolved_ip, hostname_hint=host, mqtt_port=port, timeout_s=0.75)
        ha_detected = bool(ha_info and ha_info.get("is_homeassistant"))
        ha_web_url = str((ha_info or {}).get("ha_web_url") or "")
        mqtt_open = bool(ha_info and ha_info.get("mqtt_open"))

        t0 = time.monotonic()
        test_sock: socket.socket | None = None
        try:
            test_sock = socket.create_connection((resolved_ip, port), timeout=3.5)
            if use_tls:
                ctx = ssl.create_default_context()
                test_sock = ctx.wrap_socket(test_sock, server_hostname=host)
            test_sock.settimeout(4.0)

            avail_topic = f"{tp}/{self.node_id}/availability"
            conn_pkt = _build_connect_packet(
                client_id=f"midio-probe-{self.node_id}"[:23],
                keepalive_sec=15,
                will_topic=avail_topic,
                will_payload="online",
                username=user,
                password=pw,
            )
            test_sock.sendall(conn_pkt)
            hdr, pay = _read_packet(test_sock)
            if (hdr & 0xF0) != 0x20 or len(pay) < 2 or pay[1] != 0:
                rc = pay[1] if len(pay) >= 2 else -1
                raise MqttConnackError(rc)
            try:
                test_sock.sendall(b"\xe0\x00")
            except OSError:
                pass
            latency_ms = max(1, int(round((time.monotonic() - t0) * 1000)))
            return {
                "ok": True,
                "stage": "connected",
                "error_code": "",
                "latency_ms": latency_ms,
                "resolved_ip": resolved_ip,
                "ha_detected": ha_detected,
                "ha_web_url": ha_web_url,
                "mqtt_port_open": True,
                "entity_count": self._entity_count,
                "message": f"MQTT-tilkobling vellykket ({latency_ms} ms)!",
            }
        except Exception as exc:
            err_code, err_msg = classify_mqtt_exception(exc)
            stage = err_code
            if err_code == "connection_refused" and ha_detected:
                stage = "mqtt_missing_on_ha"
                err_msg = (
                    f"Home Assistant ble funnet på {ha_web_url or resolved_ip}, men MQTT-port {port} er ikke åpen ennå. "
                    "Installer og start «Mosquitto broker» under Settings → Add-ons i Home Assistant."
                )
            return {
                "ok": False,
                "stage": stage,
                "error_code": err_code,
                "resolved_ip": resolved_ip,
                "ha_detected": ha_detected,
                "ha_web_url": ha_web_url,
                "mqtt_port_open": mqtt_open,
                "message": err_msg,
            }
        finally:
            if test_sock is not None:
                try:
                    test_sock.close()
                except OSError:
                    pass

    def _worker_loop(self) -> None:
        keepalive = 40
        backoff = 3.0
        while not self._stop_event.is_set():
            self._reconnect_event.clear()
            with self._lock:
                enabled = bool(self._cfg["enabled"])
                host = str(self._cfg["broker_host"]).strip()
                port = int(self._cfg["broker_port"])
                use_tls = bool(self._cfg["use_tls"])
                user = str(self._cfg["username"])
                pw = str(self._cfg["password"])
                tp = str(self._cfg["topic_prefix"])
                dp = str(self._cfg["discovery_prefix"])

            if not enabled or not host:
                self._reconnect_event.wait(4.0)
                continue

            base = f"{tp}/{self.node_id}"
            avail_topic = f"{base}/availability"
            raw_sock: socket.socket | None = None
            try:
                raw_sock = socket.create_connection((host, port), timeout=6.0)
                if use_tls:
                    ctx = ssl.create_default_context()
                    raw_sock = ctx.wrap_socket(raw_sock, server_hostname=host)
                raw_sock.settimeout(8.0)

                conn_pkt = _build_connect_packet(
                    client_id=f"midio-{self.node_id}",
                    keepalive_sec=keepalive,
                    will_topic=avail_topic,
                    will_payload="offline",
                    username=user,
                    password=pw,
                )
                raw_sock.sendall(conn_pkt)
                hdr, pay = _read_packet(raw_sock)
                if (hdr & 0xF0) != 0x20 or len(pay) < 2 or pay[1] != 0:
                    rc = pay[1] if len(pay) >= 2 else -1
                    raise MqttConnackError(rc)

                with self._lock:
                    self._sock = raw_sock
                    self._connected = True
                    self._last_error = ""
                    self._last_error_code = ""
                    self._last_state_json = ""
                backoff = 3.0

                # Publiser online + Home Assistant Auto-Discovery + abonner på kommandoer
                self._send_packet(_build_publish_packet(avail_topic, "online", retain=True))
                sub_pkt = _build_subscribe_packet(1, [f"{base}/cmd/#", f"{dp}/status"])
                self._send_packet(sub_pkt)
                self.publish_ha_discovery()
                try:
                    self.on_command("__connected__", "")
                except Exception:
                    pass

                raw_sock.settimeout(15.0)
                last_ping = time.monotonic()
                while not self._stop_event.is_set() and not self._reconnect_event.is_set():
                    now = time.monotonic()
                    if (now - last_ping) >= (keepalive * 0.65):
                        if not self._send_packet(b"\xc0\x00"):  # PINGREQ
                            break
                        last_ping = now
                    try:
                        p_hdr, p_body = _read_packet(raw_sock)
                    except socket.timeout:
                        continue
                    pkt_type = p_hdr & 0xF0
                    if pkt_type == 0x30 and len(p_body) >= 2:  # PUBLISH
                        t_len = struct.unpack("!H", p_body[:2])[0]
                        pos = 2 + t_len
                        if pos <= len(p_body):
                            topic_str = p_body[2:pos].decode("utf-8", errors="replace")
                            if ((p_hdr >> 1) & 0x03) > 0 and pos + 2 <= len(p_body):
                                pos += 2  # Packet ID ved QoS 1/2
                            val_str = p_body[pos:].decode("utf-8", errors="replace").strip()
                            with self._lock:
                                self._messages_rx += 1
                            if topic_str == f"{dp}/status" and val_str.lower() == "online":
                                self.publish_ha_discovery()
                                self.on_command("__connected__", "")
                            elif topic_str.startswith(f"{base}/cmd/"):
                                action = topic_str[len(f"{base}/cmd/") :].strip()
                                try:
                                    self.on_command(action, val_str)
                                except Exception as exc:
                                    logger.warning("MQTT-kommando '%s' feilet: %s", action, exc)
                    elif pkt_type == 0xE0:  # DISCONNECT
                        break
            except Exception as exc:
                err_code, err_msg = classify_mqtt_exception(exc)
                with self._lock:
                    self._last_error_code = err_code
                    self._last_error = err_msg[:160]
                    self._connected = False
                    self._sock = None
            finally:
                with self._lock:
                    self._connected = False
                    if self._sock is raw_sock:
                        self._sock = None
                if raw_sock is not None:
                    try:
                        raw_sock.close()
                    except OSError:
                        pass

            self._reconnect_event.wait(min(30.0, backoff))
            backoff = min(30.0, backoff * 1.6)

    def shutdown(self) -> None:
        self._stop_event.set()
        self._reconnect_event.set()
        with self._lock:
            s = self._sock
            if s is not None and self._connected:
                base = f"{self._cfg['topic_prefix']}/{self.node_id}"
                try:
                    s.sendall(_build_publish_packet(f"{base}/availability", "offline", retain=True))
                    s.sendall(b"\xe0\x00")
                except OSError:
                    pass
            self._connected = False
            self._sock = None
        if s is not None:
            try:
                s.close()
            except OSError:
                pass
