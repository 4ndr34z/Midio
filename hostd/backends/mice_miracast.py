"""MS-MICE & Wi-Fi Display (Miracast over Infrastructure + Wi-Fi P2P Nærhetsfyr + WFD RTSP M1-M7 -> MPEG-TS)."""

from __future__ import annotations

import ipaddress
import logging
import os
import re
import shutil
import socket
import struct
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger("midio.mice_miracast")

MICE_TCP_PORT = 7250
DEFAULT_WFD_RTSP_PORT = 7236
DEFAULT_RTP_UDP_PORT = 19250

# MS-MICE kommandoer ([MS-MICE] seksjon 2.2.2)
MICE_CMD_SOURCE_READY = 0x01
MICE_CMD_STOP_PROJECTION = 0x02
MICE_CMD_SECURITY_HANDSHAKE = 0x03
MICE_CMD_PIN_CHALLENGE = 0x04
MICE_CMD_PIN_RESPONSE = 0x05

# MS-MICE TLV-typer ([MS-MICE] seksjon 2.2.3)
TLV_FRIENDLY_NAME = 0x00
TLV_RTSP_PORT = 0x02
TLV_SOURCE_ID = 0x03
TLV_SECURITY_TOKEN = 0x04
TLV_SECURITY_OPTIONS = 0x05


def build_ms_mice_wsc_ie(hostname: str) -> bytes:
    """Bygger Microsoft [MS-MICE] WSC Vendor Extension IE (00-50-F2, 0x2001 Capability, 0x2002 Host Name)."""
    clean_host = (hostname or "midio").split(".")[0].strip()[:32] or "midio"
    host_bytes = clean_host.encode("utf-8")

    # Sub-attributter inne i Microsoft Vendor Extension (OUI 00:50:F2):
    # 0x2001 (Capability): len=1, val=0x01 (Miracast over Infrastructure støttet uten tvungen DTLS)
    cap_attr = struct.pack("!HHB", 0x2001, 1, 0x01)
    # 0x2002 (Host Name): len=N, val=ukvalifisert vertsnavn
    host_attr = struct.pack("!HH", 0x2002, len(host_bytes)) + host_bytes
    ms_vendor_payload = b"\x00\x50\xf2" + cap_attr + host_attr

    # WSC Version (0x104A = 0x10) + WSC Vendor Extension (0x1049)
    wsc_ver = struct.pack("!HHB", 0x104A, 1, 0x10)
    wsc_ext = struct.pack("!HH", 0x1049, len(ms_vendor_payload)) + ms_vendor_payload
    ie_body = b"\x00\x50\xf2\x04" + wsc_ver + wsc_ext
    return bytes([0xDD, len(ie_body)]) + ie_body


def build_wfd_sink_ie(rtsp_port: int = DEFAULT_WFD_RTSP_PORT) -> bytes:
    """Bygger Wi-Fi Display IE (OUI 50:6F:9A, Type 0x0A) med Subelement 0 = Primary Sink + Session Available."""
    # Device Info (2 bytes): bits 0-1 = 01 (Primary Sink), bits 4-5 = 01 (Available for WFD Session) -> 0x0011
    subelem0 = struct.pack("!BH", 0x00, 6) + struct.pack("!HHH", 0x0011, int(rtsp_port), 200)
    ie_body = b"\x50\x6f\x9a\x0a" + subelem0
    return bytes([0xDD, len(ie_body)]) + ie_body


def parse_mice_message(raw: bytes) -> dict[str, Any] | None:
    """Parser en binær [MS-MICE]-pakke fra TCP port 7250."""
    if len(raw) < 4:
        return None
    msg_size, version, command = struct.unpack("!HBB", raw[:4])
    if version != 0x01 or msg_size < 4 or len(raw) < msg_size:
        return None

    tlvs: dict[int, bytes] = {}
    pos = 4
    end = msg_size
    while pos + 3 <= end:
        t_type = raw[pos]
        t_len = struct.unpack("!H", raw[pos + 1 : pos + 3])[0]
        pos += 3
        if pos + t_len > end:
            break
        tlvs[t_type] = raw[pos : pos + t_len]
        pos += t_len

    friendly_name = ""
    if TLV_FRIENDLY_NAME in tlvs:
        friendly_name = tlvs[TLV_FRIENDLY_NAME].decode("utf-16-le", errors="replace").rstrip("\x00").strip()

    rtsp_port = DEFAULT_WFD_RTSP_PORT
    if TLV_RTSP_PORT in tlvs and len(tlvs[TLV_RTSP_PORT]) == 2:
        rtsp_port = struct.unpack("!H", tlvs[TLV_RTSP_PORT])[0]

    source_id_hex = tlvs[TLV_SOURCE_ID].hex() if TLV_SOURCE_ID in tlvs else ""
    return {
        "size": msg_size,
        "version": version,
        "command": command,
        "friendly_name": friendly_name[:80],
        "rtsp_port": rtsp_port,
        "source_id": source_id_hex,
        "tlvs": tlvs,
    }


def strip_rtp_to_mpegts(packet: bytes) -> bytes:
    """Pakker ut ren 188-byte MPEG-TS-nyttelast fra en UDP RTP-pakke (RFC 2250 Payload Type 33)."""
    n = len(packet)
    if n < 12:
        return b""
    # Hvis kilden sender rå MPEG-TS direkte over UDP uten RTP-header
    if packet[0] == 0x47 and (n % 188 == 0):
        return packet

    b0 = packet[0]
    version = (b0 >> 6) & 0x03
    if version != 2:
        return b""
    padding = (b0 >> 5) & 0x01
    extension = (b0 >> 4) & 0x01
    csrc_count = b0 & 0x0F

    offset = 12 + (csrc_count * 4)
    if offset > n:
        return b""

    if extension:
        if offset + 4 > n:
            return b""
        ext_words = struct.unpack("!H", packet[offset + 2 : offset + 4])[0]
        offset += 4 + (ext_words * 4)
        if offset > n:
            return b""

    end = n
    if padding:
        pad_len = packet[n - 1]
        if 0 < pad_len <= (n - offset):
            end -= pad_len

    payload = packet[offset:end]
    if not payload:
        return b""
    # Synkroniser til første 0x47 MPEG-TS sync-byte dersom nødvendig
    if payload[0] != 0x47:
        sync_idx = payload.find(b"\x47")
        if sync_idx < 0:
            return b""
        payload = payload[sync_idx:]
    # Trim til hele 188-byte MPEG-TS-pakker slik at dekoderen aldri mister pakkesynk
    aligned_len = (len(payload) // 188) * 188
    if aligned_len <= 0:
        return b""
    return payload[:aligned_len]


_DOCKER_INTERNAL_NET = ipaddress.IPv4Network("172.24.0.0/14")


def _normalize_ip_str(ip_str: str) -> str:
    cleaned = (ip_str or "").strip()
    if cleaned.startswith("::ffff:"):
        cleaned = cleaned[7:]
    if "%" in cleaned:
        cleaned = cleaned.split("%", 1)[0]
    try:
        return str(ipaddress.ip_address(cleaned))
    except ValueError:
        return cleaned


def _pick_free_local_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as tmp:
        tmp.bind(("127.0.0.1", 0))
        return int(tmp.getsockname()[1])


def _is_lan_peer_ip(ip_str: str) -> bool:
    """Zero-Trust SSRF-vern: tillat kun tilbakekobling til ekte LAN/link-local-klienter (avviser loopback og Docker-subnett)."""
    cleaned = _normalize_ip_str(ip_str)
    try:
        ip_obj = ipaddress.ip_address(cleaned)
        if ip_obj.is_loopback or ip_obj.is_multicast or ip_obj.is_unspecified:
            return False
        if isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in _DOCKER_INTERNAL_NET:
            return False
        return bool(ip_obj.is_private or ip_obj.is_link_local)
    except ValueError:
        return False


class MiceMiracastReceiver:
    """Innebygd MS-MICE (TCP 7250 + _display._tcp + Wi-Fi P2P IE) og WFD RTSP M1-M7 mottaker for Windows & Linux."""

    def __init__(
        self,
        run_dir: Path,
        device_name: str,
        low_mem: bool = False,
        is_simulator: bool = False,
        on_stream_start: Callable[[str, str], bool | None] | None = None,
        on_stream_stop: Callable[[], None] | None = None,
    ) -> None:
        self.run_dir = run_dir
        self.device_name = device_name
        self.low_mem = low_mem
        self.is_simulator = is_simulator
        self.on_stream_start = on_stream_start
        self.on_stream_stop = on_stream_stop

        self.rtp_port = DEFAULT_RTP_UDP_PORT

        self._lock = threading.RLock()
        self._enabled = False
        self._streaming = False
        self._active_client_name = ""
        self._active_client_ip = ""
        self._session_gen = 0
        self._session_thread: threading.Thread | None = None

        self._server_sock: socket.socket | None = None
        self._accept_thread: threading.Thread | None = None
        self._p2p_thread: threading.Thread | None = None
        self._avahi_proc: subprocess.Popen[bytes] | None = None
        self._stop_event = threading.Event()
        self._session_abort = threading.Event()
        self._rtsp_sock: socket.socket | None = None

    def start(self) -> bool:
        with self._lock:
            if self._enabled:
                return True
            self._enabled = True
            self._stop_event.clear()

            if self.is_simulator:
                return True

            try:
                srv = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
                srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    srv.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
                except OSError:
                    pass
                srv.bind(("::", MICE_TCP_PORT))
                srv.listen(4)
            except OSError:
                try:
                    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    srv.bind(("0.0.0.0", MICE_TCP_PORT))
                    srv.listen(4)
                except OSError as exc:
                    logger.warning("Kunne ikke binde MS-MICE TCP port %d: %s", MICE_TCP_PORT, exc)
                    self._enabled = False
                    return False

            self._server_sock = srv
            self._start_avahi_publisher_locked()

            self._accept_thread = threading.Thread(
                target=self._accept_loop,
                name="midio-mice-tcp7250",
                daemon=True,
            )
            self._accept_thread.start()

            self._p2p_thread = threading.Thread(
                target=self._p2p_proximity_loop,
                name="midio-wfd-p2p-beacon",
                daemon=True,
            )
            self._p2p_thread.start()
            logger.info("MS-MICE / Miracast-mottaker aktiv på TCP %d (_display._tcp)", MICE_TCP_PORT)
            return True

    def stop(self) -> None:
        with self._lock:
            self._enabled = False
            self._stop_event.set()
            self._session_abort.set()
            if self._server_sock is not None:
                try:
                    self._server_sock.close()
                except OSError:
                    pass
                self._server_sock = None
            if self._rtsp_sock is not None:
                try:
                    self._rtsp_sock.close()
                except OSError:
                    pass
                self._rtsp_sock = None
            self._stop_avahi_publisher_locked()
            self._clear_p2p_wfd_ies()
            self._streaming = False
            self._active_client_name = ""
            self._active_client_ip = ""

    def abort_active_session(self) -> None:
        """Avbryter pågående Miracast-strøm uten å skru av selve lytteren på port 7250."""
        self._session_abort.set()
        with self._lock:
            if self._rtsp_sock is not None:
                try:
                    self._rtsp_sock.close()
                except OSError:
                    pass
                self._rtsp_sock = None

    def _start_avahi_publisher_locked(self) -> None:
        self._stop_avahi_publisher_locked()
        if not shutil.which("avahi-publish-service"):
            return
        svc_name = f"{self.device_name} TV"
        try:
            self._avahi_proc = subprocess.Popen(
                ["avahi-publish-service", svc_name, "_display._tcp", str(MICE_TCP_PORT)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            logger.warning("Kunne ikke starte avahi-publish-service for _display._tcp: %s", exc)

    def _stop_avahi_publisher_locked(self) -> None:
        if self._avahi_proc is not None:
            if self._avahi_proc.poll() is None:
                try:
                    self._avahi_proc.terminate()
                    self._avahi_proc.wait(timeout=1.5)
                except (OSError, subprocess.SubprocessError):
                    try:
                        self._avahi_proc.kill()
                    except OSError:
                        pass
            self._avahi_proc = None

    def _p2p_proximity_loop(self) -> None:
        """Konfigurerer WFD Primary Sink-subelement på p2p-dev-wlan0 for Windows Win+K / Miracast-oppdagelse."""
        if not shutil.which("busctl"):
            return
        # wpa_supplicant WFDIEs D-Bus-egenskapen forventer rå 9-bytes WFD Subelement 0 (00 00 06 00 11 1c 44 00 c8)
        wfd_subelem0 = struct.pack("!BH", 0x00, 6) + struct.pack("!HHH", 0x0011, DEFAULT_WFD_RTSP_PORT, 200)
        byte_args = [str(len(wfd_subelem0)), *(str(b) for b in wfd_subelem0)]

        # Sett globale WFDIEs på wpa_supplicant (tillatt via /etc/dbus-1/system.d/midio-wfd.conf)
        try:
            subprocess.run(
                [
                    "busctl", "--system", "set-property",
                    "fi.w1.wpa_supplicant1", "/fi/w1/wpa_supplicant1",
                    "fi.w1.wpa_supplicant1", "WFDIEs",
                    "ay", *byte_args,
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3.0,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass

        # Finn NetworkManager sin p2p-dev-wlan0 sti og hold P2P-lytting varm når ingen strømmer
        p2p_path = self._find_nm_p2p_device_path()
        while not self._stop_event.is_set():
            if p2p_path and not self._streaming:
                try:
                    subprocess.run(
                        [
                            "busctl", "--system", "call",
                            "org.freedesktop.NetworkManager", p2p_path,
                            "org.freedesktop.NetworkManager.Device.WifiP2P", "StartFind",
                            "a{sv}", "1", "timeout", "i", "25",
                        ],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=3.0,
                        check=False,
                    )
                except (OSError, subprocess.SubprocessError):
                    pass
            for _ in range(32):
                if self._stop_event.is_set():
                    return
                time.sleep(1.0)

    @staticmethod
    def _find_nm_p2p_device_path() -> str:
        try:
            tree = subprocess.run(
                ["busctl", "--system", "tree", "--list", "org.freedesktop.NetworkManager"],
                capture_output=True,
                text=True,
                timeout=2.5,
                check=False,
            ).stdout
            for ln in (tree or "").splitlines():
                p = ln.strip()
                if p.startswith("/org/freedesktop/NetworkManager/Devices/"):
                    prop = subprocess.run(
                        [
                            "busctl", "--system", "get-property",
                            "org.freedesktop.NetworkManager", p,
                            "org.freedesktop.NetworkManager.Device", "Interface",
                        ],
                        capture_output=True,
                        text=True,
                        timeout=1.5,
                        check=False,
                    ).stdout
                    if "p2p-dev-" in (prop or ""):
                        return p
        except (OSError, subprocess.SubprocessError):
            pass
        return ""

    @staticmethod
    def _clear_p2p_wfd_ies() -> None:
        if not shutil.which("busctl"):
            return
        try:
            subprocess.run(
                [
                    "busctl", "--system", "set-property",
                    "fi.w1.wpa_supplicant1", "/fi/w1/wpa_supplicant1",
                    "fi.w1.wpa_supplicant1", "WFDIEs",
                    "ay", "0",
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2.5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass

    def _accept_loop(self) -> None:
        while not self._stop_event.is_set():
            srv = self._server_sock
            if srv is None:
                break
            try:
                conn, addr = srv.accept()
            except OSError:
                break
            raw_ip = str(addr[0])
            scope_id = int(addr[3]) if len(addr) >= 4 else 0
            peer_ip = _normalize_ip_str(raw_ip)
            is_ipv6 = ":" in peer_ip
            if not _is_lan_peer_ip(peer_ip):
                logger.warning("Avviste MS-MICE-tilkobling fra ikke-lokal IP: %s", peer_ip)
                try:
                    conn.close()
                except OSError:
                    pass
                continue

            threading.Thread(
                target=self._handle_mice_control_client,
                args=(conn, peer_ip, scope_id, is_ipv6),
                name=f"mice-client-{peer_ip}",
                daemon=True,
            ).start()

    def _handle_mice_control_client(
        self,
        conn: socket.socket,
        peer_ip: str,
        scope_id: int = 0,
        is_ipv6: bool = False,
    ) -> None:
        # Hold TCP 7250-kontrollforbindelsen åpen under hele økten (GNOME Network Displays forventer persistent MICE-socket)
        conn.settimeout(2.0)
        buf = b""
        try:
            while not self._stop_event.is_set():
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                buf += chunk
                while len(buf) >= 4:
                    msg_len = struct.unpack("!H", buf[:2])[0]
                    if msg_len < 4 or msg_len > 8192:
                        return
                    if len(buf) < msg_len:
                        break
                    pkt = buf[:msg_len]
                    buf = buf[msg_len:]
                    parsed = parse_mice_message(pkt)
                    if not parsed:
                        continue

                    cmd = parsed["command"]
                    if cmd == MICE_CMD_SOURCE_READY:
                        client_name = parsed["friendly_name"] or peer_ip
                        rtsp_port = int(parsed["rtsp_port"] or DEFAULT_WFD_RTSP_PORT)
                        if not (1024 <= rtsp_port <= 65535):
                            logger.warning("Ugyldig MS-MICE RTSP-port %d fra %s", rtsp_port, peer_ip)
                            return
                        logger.info("MS-MICE SOURCE_READY fra «%s» (%s:%d)", client_name, peer_ip, rtsp_port)
                        # Avbryt eventuell gammel økt rent («Sist startet vinner») og vent på opprydding før ny startes
                        self.abort_active_session()
                        with self._lock:
                            prev_thread = self._session_thread
                        if prev_thread is not None and prev_thread.is_alive():
                            prev_thread.join(timeout=2.0)
                        with self._lock:
                            self._session_gen += 1
                            gen = self._session_gen
                            self._session_abort.clear()
                            sess_t = threading.Thread(
                                target=self._run_wfd_rtsp_and_rtp_session,
                                args=(peer_ip, rtsp_port, client_name, gen, scope_id, is_ipv6),
                                name=f"wfd-rtsp-{peer_ip}",
                                daemon=True,
                            )
                            self._session_thread = sess_t
                        sess_t.start()
                    elif cmd == MICE_CMD_STOP_PROJECTION:
                        with self._lock:
                            is_owner = bool(self._active_client_ip and self._active_client_ip == peer_ip)
                        if is_owner:
                            logger.info("MS-MICE STOP_PROJECTION fra %s", peer_ip)
                            self.abort_active_session()
                        else:
                            logger.warning("Ignorerte uautorisert MS-MICE STOP_PROJECTION fra %s", peer_ip)
                        return
                    else:
                        logger.debug("Mottok MS-MICE kommando 0x%02x fra %s", cmd, peer_ip)
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _connect_rtsp_socket(self, source_ip: str, rtsp_port: int, scope_id: int, is_ipv6: bool) -> socket.socket:
        if is_ipv6:
            sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
            sock.settimeout(6.0)
            sock.connect((source_ip, rtsp_port, 0, scope_id))
            return sock
        return socket.create_connection((source_ip, rtsp_port), timeout=6.0)

    def _run_wfd_rtsp_and_rtp_session(
        self,
        source_ip: str,
        rtsp_port: int,
        client_name: str,
        session_gen: int = 0,
        scope_id: int = 0,
        is_ipv6: bool = False,
    ) -> None:
        """Gjennomfører WFD RTSP M1–M7 forhandling og videresender ren MPEG-TS atomisk over lokal UDP til mpv."""
        udp_sock: socket.socket | None = None
        tx_sock: socket.socket | None = None
        rtsp: socket.socket | None = None
        notified_start = False

        try:
            # 1. Klargjør UDP RTP-mottaker (IPv4 eller IPv6) og lokal loopback UDP MPEG-TS-port for mpv
            if is_ipv6:
                udp_sock = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
                udp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    udp_sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
                except OSError:
                    pass
                udp_sock.bind(("::", 0))
            else:
                udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                udp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                udp_sock.bind(("0.0.0.0", 0))
            try:
                udp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 262_144)
            except OSError:
                pass
            local_rtp_port = int(udp_sock.getsockname()[1])
            udp_sock.settimeout(1.0)

            local_ts_port = _pick_free_local_udp_port()
            # Merk: FFmpeg udp:// fifo_size måles i antall 188-byte TS-pakker! 1024 pakker ≈ 192 KB (hindrer flersekunders kø)
            local_media_url = f"udp://127.0.0.1:{local_ts_port}?fifo_size=1024&buffer_size=262144&overrun_nonfatal=1"
            tx_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                tx_sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 262_144)
            except OSError:
                pass

            # 2. Koble til kildens WFD RTSP-port
            rtsp = self._connect_rtsp_socket(source_ip, rtsp_port, scope_id, is_ipv6)
            rtsp.settimeout(8.0)
            with self._lock:
                self._rtsp_sock = rtsp
                self._streaming = True
                self._active_client_name = client_name
                self._active_client_ip = source_ip

            cseq_out = 0
            host_uri = f"[{source_ip}]" if is_ipv6 else source_ip
            presentation_url = f"rtsp://{host_uri}/wfd1.0/streamid=0"
            session_id = ""
            pending_method_by_cseq: dict[int, str] = {}

            def _send_rtsp(raw_text: str) -> None:
                rtsp.sendall(raw_text.encode("utf-8"))

            def _send_request(method: str, uri: str, extra_headers: list[str]) -> int:
                nonlocal cseq_out
                cseq_out += 1
                pending_method_by_cseq[cseq_out] = method
                lines = [f"{method} {uri} RTSP/1.0", f"CSeq: {cseq_out}", "User-Agent: Midio-WFD-Sink/1.0"]
                lines.extend(extra_headers)
                _send_rtsp("\r\n".join(lines) + "\r\n\r\n")
                return cseq_out

            def _ensure_player_ready() -> bool:
                nonlocal notified_start
                if notified_start:
                    return True
                notified_start = True
                if self.on_stream_start is not None:
                    res = self.on_stream_start(client_name, local_media_url)
                    if res is False:
                        logger.warning("Miracast-avspiller klarte ikke å starte for «%s»", client_name)
                        return False
                return True

            # Start UDP RTP -> lokal MPEG-TS UDP loopback pumpetråd (atomiske 188-byte-justerte datagrammer, 0 FIFO-blokkering)
            rtp_pump_stop = threading.Event()
            rtp_packets_seen = 0

            def _rtp_pump() -> None:
                nonlocal rtp_packets_seen
                last_pkt_ts = time.monotonic()
                while not rtp_pump_stop.is_set() and not self._session_abort.is_set():
                    try:
                        pkt, sender_addr = udp_sock.recvfrom(65535)
                    except socket.timeout:
                        if rtp_packets_seen > 0 and (time.monotonic() - last_pkt_ts) > 12.0:
                            logger.info("Miracast RTP-tidsavbrudd (12s uten pakker) fra %s", source_ip)
                            self._session_abort.set()
                            break
                        continue
                    except OSError:
                        break

                    sender_ip = _normalize_ip_str(str(sender_addr[0]))
                    if sender_ip != source_ip:
                        continue

                    ts_bytes = strip_rtp_to_mpegts(pkt)
                    if not ts_bytes:
                        continue
                    last_pkt_ts = time.monotonic()
                    rtp_packets_seen += 1
                    if rtp_packets_seen == 1:
                        logger.info("Mottar Miracast RTP/MPEG-TS fra «%s» (%s -> lokal UDP :%d)", client_name, source_ip, local_ts_port)

                    try:
                        tx_sock.sendto(ts_bytes, ("127.0.0.1", local_ts_port))
                    except OSError:
                        continue

            pump_thread = threading.Thread(target=_rtp_pump, name=f"wfd-rtp-{source_ip}", daemon=True)
            pump_thread.start()

            # 3. Les og besvar WFD RTSP M1–M7 + M16 Keep-Alive
            rx_buf = b""
            rtsp.settimeout(2.0)

            while not self._session_abort.is_set() and not self._stop_event.is_set():
                try:
                    chunk = rtsp.recv(4096)
                    if not chunk:
                        break
                    rx_buf += chunk
                except socket.timeout:
                    continue
                except OSError:
                    break

                while b"\r\n\r\n" in rx_buf:
                    hdr_raw, rest = rx_buf.split(b"\r\n\r\n", 1)
                    hdr_text = hdr_raw.decode("utf-8", errors="replace")
                    hdr_lines = hdr_text.splitlines()
                    first_line = hdr_lines[0].strip() if hdr_lines else ""
                    headers: dict[str, str] = {}
                    for hln in hdr_lines[1:]:
                        if ":" in hln:
                            hk, hv = hln.split(":", 1)
                            headers[hk.strip().lower()] = hv.strip()
                    content_len = 0
                    if "content-length" in headers:
                        try:
                            content_len = max(0, min(65536, int(headers["content-length"])))
                        except ValueError:
                            content_len = 0
                    if len(rest) < content_len:
                        break

                    body_text = rest[:content_len].decode("utf-8", errors="replace")
                    rx_buf = rest[content_len:]
                    cseq_val = headers.get("cseq", "1")
                    req_session = headers.get("session", "").strip()

                    # A. RTSP-svar fra kilden på våre egne forespørsler (M2, M6 SETUP, M7 PLAY)
                    if first_line.startswith("RTSP/"):
                        try:
                            resp_cseq = int(cseq_val)
                        except ValueError:
                            resp_cseq = -1
                        orig_method = pending_method_by_cseq.pop(resp_cseq, "")
                        is_ok = " 200 " in first_line
                        if not is_ok:
                            logger.warning("WFD RTSP %s fikk avslag fra %s: %s", orig_method or "RESP", source_ip, first_line)
                            if orig_method in {"SETUP", "PLAY"}:
                                self._session_abort.set()
                                break
                            continue

                        if orig_method == "SETUP":
                            raw_sess = headers.get("session", "")
                            session_id = raw_sess.split(";", 1)[0].strip() or "1"
                            # Start mpv og frigi DRM fra UxPlay FØR M7 PLAY slik at aller første keyframe fanges!
                            if not _ensure_player_ready():
                                self._session_abort.set()
                                break
                            _send_request("PLAY", presentation_url, [f"Session: {session_id}"])
                        continue

                    # B. Innkommende RTSP-forespørsel fra kilden (M1 OPTIONS, M3 GET_PARAMETER, M4/M5 SET_PARAMETER, M16 Keep-Alive)
                    parts = first_line.split()
                    method = parts[0].upper() if parts else ""

                    if method == "OPTIONS":
                        _send_rtsp(
                            f"RTSP/1.0 200 OK\r\n"
                            f"CSeq: {cseq_val}\r\n"
                            f"Public: org.wfa.wfd1.0, GET_PARAMETER, SET_PARAMETER\r\n\r\n"
                        )
                        # M2: Send Sink -> Source OPTIONS tilbake
                        _send_request("OPTIONS", "*", ["Require: org.wfa.wfd1.0"])

                    elif method == "GET_PARAMETER":
                        if not body_text.strip():
                            # M16 Keep-Alive (ekko Session-header hvis kilden sendte den)
                            sess_line = f"Session: {req_session}\r\n" if req_session else ""
                            _send_rtsp(f"RTSP/1.0 200 OK\r\nCSeq: {cseq_val}\r\n{sess_line}\r\n")
                            continue

                        # Støtt både Constrained Baseline (01) og High (02) -> 03 for full kompatibilitet med
                        # GNOME Network Displays (OpenH264 / x264 / VA-API) og Windows 10/11, men foretrekk
                        # 1080p30 (0x38) / 720p30 (0x28) og begrens CEA til <= 1080p30 / 720p60 (0x000000FF)
                        # slik at software-dekoding på Pi vc4 holder null etterslep!
                        native_code = "28" if self.low_mem else "38"  # 720p30 / 1080p30
                        level_mask = "07" if self.low_mem else "0F"   # opptil H.264 Level 3.2 / 4.0
                        cea_mask = "0000007F" if self.low_mem else "000000FF"
                        cap_map = {
                            "wfd_audio_codecs": "LPCM 00000003 00, AAC 00000001 00",
                            "wfd_video_formats": f"{native_code} 00 03 {level_mask} {cea_mask} 157C7FFF 00000FFF 00 0000 0000 00 none none",
                            "wfd_3d_video_formats": "none",
                            "wfd_content_protection": "none",
                            "wfd_display_edid": "none",
                            "wfd_coupled_sink": "none",
                            "wfd_client_rtp_ports": f"RTP/AVP/UDP;unicast {local_rtp_port} 0 mode=play",
                            "wfd_uibc_capability": "none",
                            "wfd_uibc_setting": "disable",
                            "wfd_connector_type": "05",
                            "wfd_standby_resume_capability": "none",
                            "wfd_route": "primary",
                            "wfd_i2c": "none",
                        }
                        requested = [ln.strip() for ln in body_text.splitlines() if ln.strip()]
                        out_lines: list[str] = []
                        for req_param in requested:
                            key_low = req_param.lower().rstrip(":")
                            if key_low in cap_map:
                                out_lines.append(f"{req_param.rstrip(':')}: {cap_map[key_low]}")
                        if not out_lines:
                            out_lines = [
                                f"wfd_audio_codecs: {cap_map['wfd_audio_codecs']}",
                                f"wfd_video_formats: {cap_map['wfd_video_formats']}",
                                f"wfd_client_rtp_ports: {cap_map['wfd_client_rtp_ports']}",
                            ]
                        resp_body = "\r\n".join(out_lines) + "\r\n"
                        resp_bytes = resp_body.encode("utf-8")
                        _send_rtsp(
                            f"RTSP/1.0 200 OK\r\n"
                            f"CSeq: {cseq_val}\r\n"
                            f"Content-Type: text/parameters\r\n"
                            f"Content-Length: {len(resp_bytes)}\r\n\r\n"
                            + resp_body
                        )

                    elif method == "SET_PARAMETER":
                        m_url = re.search(r"wfd_presentation_URL:\s*(\S+)", body_text, re.IGNORECASE)
                        if m_url and m_url.group(1).lower() != "none":
                            cand_url = m_url.group(1).strip()
                            if cand_url.startswith("rtsp://"):
                                presentation_url = cand_url

                        m_trig = re.search(r"wfd_trigger_method:\s*(\S+)", body_text, re.IGNORECASE)
                        sess_line = f"Session: {req_session}\r\n" if req_session else ""
                        _send_rtsp(f"RTSP/1.0 200 OK\r\nCSeq: {cseq_val}\r\n{sess_line}\r\n")

                        if m_trig:
                            trig = m_trig.group(1).strip().upper()
                            if trig == "SETUP":
                                _send_request(
                                    "SETUP",
                                    presentation_url,
                                    [f"Transport: RTP/AVP/UDP;unicast;client_port={local_rtp_port}"],
                                )
                            elif trig == "PLAY" and session_id:
                                if _ensure_player_ready():
                                    _send_request("PLAY", presentation_url, [f"Session: {session_id}"])
                            elif trig == "PAUSE" and session_id:
                                _send_request("PAUSE", presentation_url, [f"Session: {session_id}"])
                            elif trig == "TEARDOWN":
                                if session_id:
                                    _send_request("TEARDOWN", presentation_url, [f"Session: {session_id}"])
                                break
                    else:
                        _send_rtsp(f"RTSP/1.0 200 OK\r\nCSeq: {cseq_val}\r\n\r\n")

            rtp_pump_stop.set()
            pump_thread.join(timeout=1.5)
        except OSError as exc:
            logger.info("WFD Miracast-økt mot %s avsluttet: %s", source_ip, exc)
        except Exception as exc:
            logger.warning("Uventet feil i WFD Miracast-økt mot %s: %s", source_ip, exc)
        finally:
            if rtsp is not None:
                try:
                    rtsp.close()
                except OSError:
                    pass
            if udp_sock is not None:
                try:
                    udp_sock.close()
                except OSError:
                    pass
            if tx_sock is not None:
                try:
                    tx_sock.close()
                except OSError:
                    pass

            is_latest_session = False
            with self._lock:
                if self._rtsp_sock is rtsp:
                    self._rtsp_sock = None
                if session_gen == 0 or self._session_gen == session_gen:
                    self._streaming = False
                    self._active_client_name = ""
                    self._active_client_ip = ""
                    is_latest_session = True

            if notified_start and is_latest_session and self.on_stream_stop is not None:
                self.on_stream_stop()

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "enabled": self._enabled,
                "streaming": self._streaming,
                "port": MICE_TCP_PORT,
                "client_name": self._active_client_name,
                "client_ip": self._active_client_ip,
            }
