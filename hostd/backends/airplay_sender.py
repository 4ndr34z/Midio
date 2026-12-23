"""AirPlay 2 Multi-rom Utsendingsmotor via OwnTone JSON REST API (med PC-simulator i dev-modus)."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import stat
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

logger = logging.getLogger("midio.airplay_sender")

SPEAKER_ID_RE = re.compile(r"^[0-9a-zA-Z_.:-]{1,80}$")
PIN_CODE_RE = re.compile(r"^[0-9]{4}$")
SAFE_OWNTONE_DEV_RE = re.compile(r'^[^"\r\n{}\x00\\]{1,80}$')
BRIDGE_FIFO_NAME = "midio_live_bridge"
SYNC_OUT_FIFO_CONTAINER_PATH = "/var/cache/owntone/midio_sync_out"
SYNC_OUT_FIFO_HOST_DEFAULT = "/var/lib/midio/owntone-cache/midio_sync_out"


def decode_avahi_escaped(escaped: str) -> str:
    """Dekoder Avahi sin desimale \\DDD-escaping (f.eks. 'Midio\\032TV' -> 'Midio TV', 'Kj\\195\\184kken' -> 'Kjøkken')."""
    out = bytearray()
    i = 0
    n = len(escaped)
    while i < n:
        if escaped[i] == "\\" and i + 3 < n and escaped[i + 1 : i + 4].isdigit():
            val = int(escaped[i + 1 : i + 4], 10)
            if 0 <= val <= 255:
                out.append(val)
                i += 4
                continue
        out.extend(escaped[i].encode("utf-8"))
        i += 1
    return out.decode("utf-8", errors="replace").strip()


def discover_lan_shairport_and_tv_peers(own_device_name: str) -> tuple[set[str], set[str]]:
    """Skanner Avahi _airplay._tcp for andre Midio/ShairportSync-bokser (som krever RAOP) og UxPlay TV-mottakere."""
    own_low = (own_device_name or "midio").strip().lower()
    exclude_names: set[str] = {own_device_name.strip() or "Midio", f"{own_device_name.strip() or 'Midio'} TV"}
    raop_peers: set[str] = set()

    if not shutil.which("avahi-browse"):
        return exclude_names, raop_peers

    try:
        raw = subprocess.run(
            ["avahi-browse", "-rtp", "_airplay._tcp"],
            capture_output=True,
            text=True,
            timeout=3.5,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return exclude_names, raop_peers

    for line in (raw or "").splitlines():
        if not line.startswith("=;"):
            continue
        cols = line.split(";")
        if len(cols) < 10:
            continue
        dev_name = decode_avahi_escaped(cols[3])
        if not dev_name or not SAFE_OWNTONE_DEV_RE.match(dev_name):
            continue
        txt_blob = ";".join(cols[9:])
        low_name = dev_name.lower()

        # UxPlay skjermdelingsmottakere (model=AppleTV3,2 med ' TV') skjules fra lyd-høyttalermenyen
        if "model=AppleTV3,2" in txt_blob and low_name.endswith(" tv"):
            exclude_names.add(dev_name)
            continue

        # ShairportSync-mottakere (andre Midio-enheter på LAN): OwnTone kjører NTP (fordi nqptp eier UDP 319/320),
        # så ShairportSync må kontaktes via RAOP (airplay2_disable = true) for 100 % stabil multi-rom-strømming!
        if "model=ShairportSync" in txt_blob:
            if low_name in {own_low, f"{own_low}.local"}:
                exclude_names.add(dev_name)
            else:
                raop_peers.add(dev_name)

    return exclude_names, raop_peers


def render_owntone_conf(exclude_names: set[str], raop_peers: set[str]) -> str:
    blocks: list[str] = [
        "# Autogenerert herdet OwnTone-konfigurasjon for Midio (127.0.0.1:3689)\n"
        "general {\n"
        '\tuid = "nobody"\n'
        '\tdb_path = "/var/cache/owntone/database.db"\n'
        '\tlogfile = "/dev/stderr"\n'
        "\tloglevel = warning\n"
        "\twebsocket_port = 0\n"
        '\ttrusted_networks = { "localhost", "127.0.0.1", "::1" }\n'
        "\tipv6 = yes\n"
        "\tspeaker_autoselect = no\n"
        "\thigh_resolution_clock = yes\n"
        "\tstart_buffer_ms = 2250\n"
        "}\n\n"
        "library {\n"
        '\tname = "Midio AirPlay 2"\n'
        "\tport = 3689\n"
        '\tdirectories = { "/srv/media" }\n'
        "\tpipe_autostart = false\n"
        "\tpipe_sample_rate = 44100\n"
        "\tpipe_bits_per_sample = 16\n"
        "}\n\n"
        "audio {\n"
        '\ttype = "disabled"\n'
        "}\n\n"
        "fifo {\n"
        '\tnickname = "Midio Synk"\n'
        f'\tpath = "{SYNC_OUT_FIFO_CONTAINER_PATH}"\n'
        "}\n"
    ]
    for ex_name in sorted(exclude_names):
        if SAFE_OWNTONE_DEV_RE.match(ex_name):
            blocks.append(f'airplay "{ex_name}" {{\n\texclude = true\n}}\n')
    for peer_name in sorted(raop_peers - exclude_names):
        if SAFE_OWNTONE_DEV_RE.match(peer_name):
            blocks.append(f'airplay "{peer_name}" {{\n\tairplay2_disable = true\n}}\n')
    blocks.append("mpd {\n\tport = 0\n\thttp_port = 0\n}\n")
    return "\n".join(blocks)


class OwnToneMultiroomController:
    """Styrer ekte synkronisert AirPlay 2 multi-rom-strømming via lokal OwnTone-tjeneste (127.0.0.1:3689)."""

    def __init__(self, env_mode: str, own_device_name: str = "Midio") -> None:
        self.env_mode = env_mode
        self.own_display_name = own_device_name.strip() or "Midio"
        self.own_device_name = self.own_display_name.lower()
        self.base_url = os.environ.get("MIDIO_OWNTONE_URL", "http://127.0.0.1:3689").rstrip("/")
        self._is_sim = env_mode == "dev" and os.environ.get("MIDIO_USE_REAL_OWNTONE") != "1"
        self._conf_lock = threading.Lock()
        self._known_raop_peers: set[str] = set()
        self._owntone_conf_path = Path(os.environ.get("MIDIO_OWNTONE_CONF", "/var/lib/midio/owntone.conf"))

        # Realistiske simulerte AirPlay 2-rom for lokal PC-testing
        self._sim_speakers: list[dict[str, Any]] = [
            {"id": "sim_kjokken_hp", "name": "Kjøkken (HomePod)", "type": "AirPlay 2", "selected": False, "volume": 50, "requires_auth": False},
            {"id": "sim_lampe", "name": "Lampehøytaler (Sonos)", "type": "AirPlay 2", "selected": False, "volume": 45, "requires_auth": False},
            {"id": "sim_soverom", "name": "Soverom (Sonos)", "type": "AirPlay 2", "selected": False, "volume": 40, "requires_auth": False},
            {"id": "sim_trening", "name": "Høytaler - Treningsrommet", "type": "AirPlay 2", "selected": False, "volume": 60, "requires_auth": False},
            {"id": "sim_soundbar", "name": "Soundbar", "type": "AirPlay 2", "selected": False, "volume": 50, "requires_auth": False},
        ]
        self._sim_playing_url = ""
        media_dir = Path(os.environ.get("MIDIO_OWNTONE_MEDIA_DIR", "/var/lib/midio/owntone-media"))
        self.media_dir = media_dir
        self.bridge_fifo_path = media_dir / BRIDGE_FIFO_NAME
        self.sync_out_fifo_path = Path(os.environ.get("MIDIO_OWNTONE_SYNC_FIFO", SYNC_OUT_FIFO_HOST_DEFAULT))
        self._bridge_pipe_uri_cache = ""
        self._last_master_volume: int | None = None
        self._pre_mute_volumes: dict[str, int] = {}

        if not self._is_sim:
            self.ensure_sync_out_fifo()
            threading.Thread(
                target=self.sync_owntone_config,
                kwargs={"allow_restart": True},
                name="midio-owntone-peer-sync",
                daemon=True,
            ).start()

    def ensure_sync_out_fifo(self) -> Path:
        """Sikrer at OwnTone sin klokkesynkroniserte PCM-utgangs-FIFO finnes med riktige rettigheter."""
        p = self.sync_out_fifo_path
        if self._is_sim:
            return p
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            if p.exists():
                st = p.stat()
                if not stat.S_ISFIFO(st.st_mode):
                    p.unlink()
                    os.mkfifo(p, 0o666)
                    try:
                        os.chmod(p, 0o666)
                    except OSError:
                        pass
                elif (st.st_mode & 0o666) != 0o666:
                    try:
                        os.chmod(p, 0o666)
                    except OSError:
                        pass
            else:
                os.mkfifo(p, 0o666)
                try:
                    os.chmod(p, 0o666)
                except OSError:
                    pass
        except OSError as exc:
            logger.debug("Kunne ikke forberede OwnTone synk-FIFO %s: %s", p, exc)
        return p

    def sync_owntone_config(self, extra_raop_names: set[str] | None = None, allow_restart: bool = True) -> bool:
        """Oppdager ShairportSync-mottakere (andre Midio-bokser) og setter airplay2_disable = true automatisk."""
        if self._is_sim:
            return False

        exclude_names, discovered_raop = discover_lan_shairport_and_tv_peers(self.own_display_name)
        with self._conf_lock:
            merged_raop = set(self._known_raop_peers) | discovered_raop | (extra_raop_names or set())
            conf_text = render_owntone_conf(exclude_names, merged_raop)

            existing = ""
            if self._owntone_conf_path.is_file():
                try:
                    existing = self._owntone_conf_path.read_text(encoding="utf-8")
                except OSError:
                    existing = ""

            if existing == conf_text:
                self._known_raop_peers = merged_raop
                return False

            if not allow_restart and existing:
                return False

            try:
                self.ensure_sync_out_fifo()
                self._owntone_conf_path.parent.mkdir(parents=True, exist_ok=True)
                # Skriv in-place (bevarer fil-inode for aktiv Docker single-file bind-mount!)
                with open(self._owntone_conf_path, "w", encoding="utf-8") as fh:
                    fh.write(conf_text)
                self._known_raop_peers = merged_raop
            except OSError as exc:
                logger.warning("Kunne ikke skrive %s: %s", self._owntone_conf_path, exc)
                return False

        if allow_restart and shutil.which("docker"):
            logger.info("Oppdaterte owntone.conf med RAOP-støtte for Midio/ShairportSync-enheter: %s", sorted(merged_raop))
            try:
                subprocess.run(
                    ["docker", "restart", "midio-owntone"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=10.0,
                    check=False,
                )
                for _ in range(12):
                    time.sleep(0.35)
                    if self.is_available():
                        break
                return True
            except (OSError, subprocess.SubprocessError):
                pass
        return False

    def _api(self, path: str, method: str = "GET", payload: dict[str, Any] | None = None, timeout: float = 3.0) -> tuple[int, Any]:
        url = f"{self.base_url}{path}"
        data = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace").strip()
                if not raw:
                    return resp.status, {}
                return resp.status, json.loads(raw)
        except urllib.error.HTTPError as exc:
            return exc.code, {}
        except (urllib.error.URLError, ValueError, OSError) as exc:
            logger.debug("OwnTone API utilgjengelig på %s: %s", path, exc)
            return 0, {}

    def is_available(self) -> bool:
        if self._is_sim:
            return True
        code, _ = self._api("/api/config", timeout=1.5)
        return code == 200

    def _raw_outputs(self) -> list[dict[str, Any]]:
        if self._is_sim:
            return []
        code, data = self._api("/api/outputs", timeout=2.0)
        if code != 200 or not isinstance(data, dict):
            return []
        outputs = data.get("outputs")
        return [it for it in outputs if isinstance(it, dict)] if isinstance(outputs, list) else []

    def get_local_sync_output(self) -> dict[str, Any] | None:
        """Finner OwnTone sin klokkesynkroniserte lokale FIFO-utgang ('Midio Synk') for <2 ms multirom-synk."""
        if self._is_sim:
            return None
        outputs = self._raw_outputs()
        # 1. Foretrekk OwnTone sin innebygde FIFO-utgang (støttes alltid i owntone/owntone:latest og bruker exakt obuf->pts + offset_ms!)
        fifo_outs = [
            it for it in outputs
            if str(it.get("type") or "").strip().lower() == "fifo"
        ]
        if fifo_outs:
            for it in fifo_outs:
                if "midio synk" in str(it.get("name") or "").strip().lower():
                    return it
            return fifo_outs[0]
        # 2. Fallback: PulseAudio/PipeWire-utgang dersom lokal OwnTone-bygg har libpulse
        pulse_outs = [
            it for it in outputs
            if str(it.get("type") or "").strip().lower() in {"pulseaudio", "pulse", "pipewire"}
        ]
        if not pulse_outs:
            return None
        for it in pulse_outs:
            low = str(it.get("name") or "").strip().lower()
            if "midio synk utgang" in low or "midio_owntone_out" in low:
                return it
        safe_outs = [
            it for it in pulse_outs
            if "midio_input_bus" not in str(it.get("name") or "").lower()
            and "midio multirom buss" not in str(it.get("name") or "").lower()
        ]
        return safe_outs[0] if safe_outs else None

    def has_local_sync_output(self) -> bool:
        return self.get_local_sync_output() is not None

    def set_local_sync_output(
        self,
        selected: bool,
        volume: int = 100,
        offset_ms: int | None = None,
    ) -> bool:
        """Aktiverer/deaktiverer OwnTone sin klokkesynkroniserte lokale synkutgang og sikrer riktig offset_ms før oppstart."""
        if self._is_sim:
            return False
        self.ensure_sync_out_fifo()
        out = self.get_local_sync_output()
        if out is None:
            return False
        out_id = str(out.get("id") or "").strip()
        if not out_id:
            return False

        # Sikre at ingen andre (uønskede) lokale utganger i OwnTone står på samtidig (forhindrer lydsløyfe!)
        for other in self._raw_outputs():
            otype = str(other.get("type") or "").strip().lower()
            oid = str(other.get("id") or "").strip()
            if otype in {"fifo", "pulseaudio", "pulse", "pipewire"} and oid and oid != out_id and other.get("selected"):
                self._api(f"/api/outputs/{urllib.parse.quote(oid)}", method="PUT", payload={"selected": False})

        want_sel = bool(selected)
        want_vol = max(0, min(100, int(volume)))
        want_off = max(-1500, min(1500, int(offset_ms))) if offset_ms is not None else None
        cur_sel = bool(out.get("selected", False))
        cur_off = int(out.get("offset_ms", 0))

        # VIKTIG: OwnTone sin fifo_session_make() leser device->offset_ms ved oppstart (selected=true),
        # og PUT /api/outputs/<id> behandler 'selected' FØR 'offset_ms'. Derfor må offset_ms alltid
        # settes i eget PUT-kall FØR selected=true!
        if want_off is not None and want_off != cur_off:
            if cur_sel and want_sel:
                self._api(f"/api/outputs/{urllib.parse.quote(out_id)}", method="PUT", payload={"selected": False}, timeout=3.0)
                cur_sel = False
            self._api(f"/api/outputs/{urllib.parse.quote(out_id)}", method="PUT", payload={"offset_ms": want_off}, timeout=3.0)

        # Unngå unødvendige kall hvis allerede i ønsket tilstand
        if cur_sel == want_sel and int(out.get("volume", 100)) == want_vol:
            return True

        code, _ = self._api(
            f"/api/outputs/{urllib.parse.quote(out_id)}",
            method="PUT",
            payload={"selected": want_sel, "volume": want_vol},
            timeout=3.0,
        )
        return 200 <= code < 300

    def list_speakers(self) -> list[dict[str, Any]]:
        if self._is_sim:
            return [dict(s) for s in self._sim_speakers]

        outputs = self._raw_outputs()
        if not outputs:
            return []

        result: list[dict[str, Any]] = []
        for item in outputs:
            out_id = str(item.get("id") or "").strip()
            name = str(item.get("name") or "").strip()
            out_type = str(item.get("type") or "").strip()
            if not out_id or not name:
                continue

            # Forhindre lydsløyfe: filtrer bort denne Pi-ens egen Shairport-Sync / UxPlay-mottaker
            lowered = name.lower()
            if out_type.lower().startswith("airplay") and lowered in {
                self.own_device_name,
                f"{self.own_device_name}.local",
                f"{self.own_device_name} tv",
            }:
                continue
            # Skjul interne/lokale PulseAudio/ALSA-utganger i OwnTone (styres automatisk via «TV (HDMI)» og Bluetooth)
            if out_type.lower() in {"fifo", "rcp", "chromecast", "alsa", "pulse", "pulseaudio", "pipewire"}:
                continue

            result.append({
                "id": out_id,
                "name": name,
                "type": "AirPlay 2",
                "selected": bool(item.get("selected", False)),
                "volume": max(0, min(100, int(item.get("volume", 50)))),
                "requires_auth": bool(item.get("requires_auth", False)),
            })

        result.sort(key=lambda x: (not x["selected"], x["name"].lower()))
        return result

    def has_selected_remote_speakers(self) -> bool:
        for sp in self.list_speakers():
            if sp["selected"] and sp["type"] == "AirPlay 2":
                return True
        return False

    def set_speaker_state(
        self,
        speaker_id: str,
        selected: bool | None = None,
        volume: int | None = None,
    ) -> tuple[bool, list[dict[str, Any]]]:
        if not SPEAKER_ID_RE.match(speaker_id or ""):
            return False, self.list_speakers()

        if self._is_sim:
            found = False
            for sp in self._sim_speakers:
                if sp["id"] == speaker_id:
                    if selected is not None:
                        sp["selected"] = bool(selected)
                    if volume is not None:
                        sp["volume"] = max(0, min(100, int(volume)))
                    found = True
                    break
            return found, self.list_speakers()

        payload: dict[str, Any] = {}
        if selected is not None:
            payload["selected"] = bool(selected)
        if volume is not None:
            payload["volume"] = max(0, min(100, int(volume)))
        if not payload:
            return True, self.list_speakers()

        target_name = ""
        if selected is True:
            for sp in self.list_speakers():
                if sp["id"] == speaker_id:
                    target_name = sp["name"]
                    break

        code, _ = self._api(f"/api/outputs/{urllib.parse.quote(speaker_id)}", method="PUT", payload=payload)
        # Selvreparasjon: hvis en nyoppstartet Midio/ShairportSync-boks avviste AirPlay 2 NTP (HTTP 400),
        # konfigurer RAOP (airplay2_disable = true) for høyttaleren og aktiver den på nytt!
        if code == 400 and selected is True and target_name:
            restarted = self.sync_owntone_config(extra_raop_names={target_name}, allow_restart=True)
            if restarted:
                for _ in range(10):
                    refreshed = self.list_speakers()
                    match = next((s for s in refreshed if s["name"].lower() == target_name.lower()), None)
                    if match is not None:
                        code, _ = self._api(
                            f"/api/outputs/{urllib.parse.quote(match['id'])}",
                            method="PUT",
                            payload=payload,
                        )
                        if 200 <= code < 300:
                            break
                    time.sleep(0.4)

        return (200 <= code < 300), self.list_speakers()

    def pair_speaker_pin(self, speaker_id: str, pin: str) -> bool:
        if not SPEAKER_ID_RE.match(speaker_id or "") or not PIN_CODE_RE.match(pin or ""):
            return False
        if self._is_sim:
            return True
        code, _ = self._api(
            f"/api/outputs/{urllib.parse.quote(speaker_id)}",
            method="PUT",
            payload={"pin": pin},
            timeout=5.0,
        )
        return 200 <= code < 300

    def play_stream(self, stream_url: str, volume: int | None = None) -> bool:
        if self._is_sim:
            self._sim_playing_url = stream_url
            return True

        encoded = urllib.parse.quote(stream_url, safe="")
        code, _ = self._api(
            f"/api/queue/items/add?uris={encoded}&clear=true&playback=start",
            method="POST",
            timeout=6.0,
        )
        if 200 <= code < 300:
            # OwnTone FIFO-piper (data_kind=pipe) kan bli stående i «pause» etter tidligere EOF ved købytte;
            # tving alltid player over i «play» dersom playback=start lot den bli i pause!
            p_code, p_data = self._api("/api/player", timeout=2.0)
            if p_code == 200 and isinstance(p_data, dict) and p_data.get("state") != "play":
                self._api("/api/player/play", method="PUT", timeout=2.5)

            # Ikke skaler ned individuelle AirPlay 2-høyttalervolumer ved strømstart!
            # Hold kun Midio Synk (FIFO) på 100 % unity-gain (eller 0 hvis dempet).
            is_muted = volume is not None and int(volume) <= 0
            if volume is not None and not is_muted:
                vol_i = max(0, min(100, int(volume)))
                self._last_master_volume = vol_i
                # Gjenopprett lyd dersom alle valgte AirPlay 2-rom var låst på 0 % (f.eks. etter demping før omstart)
                selected_ap = [sp for sp in self.list_speakers() if sp["selected"] and sp["type"] == "AirPlay 2"]
                if selected_ap and all(int(sp["volume"]) <= 0 for sp in selected_ap):
                    restore_v = min(65, max(20, int(round(vol_i * 0.58))))
                    for sp in selected_ap:
                        self._api(
                            f"/api/outputs/{urllib.parse.quote(sp['id'])}",
                            method="PUT",
                            payload={"volume": restore_v},
                            timeout=2.0,
                        )
            if is_muted:
                self.set_master_volume(0, muted=True)
            else:
                sync_out = self.get_local_sync_output()
                if sync_out is not None and sync_out.get("selected") and int(sync_out.get("volume", 100)) != 100:
                    oid = str(sync_out.get("id") or "").strip()
                    if oid:
                        self._api(
                            f"/api/outputs/{urllib.parse.quote(oid)}",
                            method="PUT",
                            payload={"volume": 100},
                            timeout=2.0,
                        )
        return 200 <= code < 300

    def ensure_playing(self) -> bool:
        """Sjekker at OwnTone faktisk er i 'play'-tilstand under aktiv bro; vekker den fra 'pause' ved behov."""
        if self._is_sim:
            return bool(self._sim_playing_url)
        code, data = self._api("/api/player", timeout=2.0)
        if code != 200 or not isinstance(data, dict):
            return True
        st = str(data.get("state") or "")
        if st == "play":
            return True
        if st == "pause" and int(data.get("item_id") or 0) > 0:
            p_code, _ = self._api("/api/player/play", method="PUT", timeout=2.5)
            return 200 <= p_code < 300
        return False

    def stop(self) -> None:
        if self._is_sim:
            self._sim_playing_url = ""
            return
        self._api("/api/player/stop", method="PUT", timeout=2.5)
        self._api("/api/queue/clear", method="PUT", timeout=2.5)

    def ensure_bridge_pipe_uri(self) -> str:
        """Oppretter (om nødvendig) og slår opp OwnTone library-URI for sanntids PCM-bro (midio_live_bridge)."""
        if self._is_sim:
            return "sim:pipe:bridge"

        try:
            self.bridge_fifo_path.parent.mkdir(parents=True, exist_ok=True)
            if self.bridge_fifo_path.exists() and not stat.S_ISFIFO(self.bridge_fifo_path.stat().st_mode):
                self.bridge_fifo_path.unlink()
            if not self.bridge_fifo_path.exists():
                os.mkfifo(self.bridge_fifo_path, 0o666)
                os.chmod(self.bridge_fifo_path, 0o666)
        except OSError as exc:
            logger.warning("Kunne ikke opprette OwnTone FIFO %s: %s", self.bridge_fifo_path, exc)
            return ""

        def _find_pipe_uri() -> str:
            code, data = self._api(
                f"/api/search?type=tracks&query={BRIDGE_FIFO_NAME}&limit=10",
                timeout=2.5,
            )
            if code != 200 or not isinstance(data, dict):
                return ""
            items = data.get("tracks", {}).get("items", [])
            if isinstance(items, list):
                for tr in items:
                    if not isinstance(tr, dict):
                        continue
                    path_str = str(tr.get("path") or "")
                    uri_str = str(tr.get("uri") or "").strip()
                    if uri_str and (tr.get("data_kind") == "pipe" or path_str.endswith(f"/{BRIDGE_FIFO_NAME}")):
                        return uri_str
            return ""

        if self._bridge_pipe_uri_cache:
            return self._bridge_pipe_uri_cache

        uri = _find_pipe_uri()
        if not uri:
            self.rescan_local_library()
            for _ in range(7):
                time.sleep(0.4)
                uri = _find_pipe_uri()
                if uri:
                    break
        if uri:
            self._bridge_pipe_uri_cache = uri
        return uri

    def sync_master_baseline(self, volume: int) -> None:
        """Holder master-referansen i synk selv når ingen AirPlay 2-høyttalere er aktive."""
        self._last_master_volume = max(0, min(100, int(volume)))

    def set_master_volume(self, volume: int, muted: bool = False) -> None:
        vol = max(0, min(100, int(volume)))
        if self._is_sim:
            self._last_master_volume = vol
            return

        # VIKTIG: Ikke bruk PUT /api/player/volume når Midio Synk (FIFO) er på 100 %!
        # OwnTone sin master-volumskalering bruker maks(outputs)=100 som nevner og halverer ellers
        # AirPlay 2-høyttalerne gang på gang ned mot 0–5 %. Juster i stedet valgte AirPlay-rom individuelt.
        selected_ap = [sp for sp in self.list_speakers() if sp["selected"] and sp["type"] == "AirPlay 2"]
        if not selected_ap:
            self._last_master_volume = vol
            return
        sync_out = self.get_local_sync_output()
        sync_oid = str(sync_out.get("id") or "").strip() if (sync_out is not None and sync_out.get("selected")) else ""

        if muted:
            if not self._pre_mute_volumes:
                self._pre_mute_volumes = {sp["id"]: int(sp["volume"]) for sp in selected_ap}
            for sp in selected_ap:
                self._api(
                    f"/api/outputs/{urllib.parse.quote(sp['id'])}",
                    method="PUT",
                    payload={"volume": 0},
                    timeout=2.0,
                )
            if sync_oid:
                self._api(
                    f"/api/outputs/{urllib.parse.quote(sync_oid)}",
                    method="PUT",
                    payload={"volume": 0},
                    timeout=2.0,
                )
            self._last_master_volume = vol
            return

        restored_vols = self._pre_mute_volumes
        self._pre_mute_volumes = {}
        all_zero = bool(selected_ap and vol > 0 and not restored_vols and all(int(sp["volume"]) <= 0 for sp in selected_ap))
        if all_zero:
            fallback_v = min(65, max(20, int(round(vol * 0.58))))
            for sp in selected_ap:
                self._api(
                    f"/api/outputs/{urllib.parse.quote(sp['id'])}",
                    method="PUT",
                    payload={"volume": fallback_v},
                    timeout=2.0,
                )
            self._last_master_volume = vol
        else:
            if self._last_master_volume is not None:
                delta = vol - self._last_master_volume
            else:
                avg_ap = int(round(sum(int(sp["volume"]) for sp in selected_ap) / len(selected_ap)))
                delta = vol - avg_ap
            self._last_master_volume = vol

            for sp in selected_ap:
                base_v = restored_vols.get(sp["id"], int(sp["volume"]))
                new_v = max(0, min(100, base_v + delta))
                if new_v != int(sp["volume"]):
                    self._api(
                        f"/api/outputs/{urllib.parse.quote(sp['id'])}",
                        method="PUT",
                        payload={"volume": new_v},
                        timeout=2.0,
                    )

        if sync_oid and int(sync_out.get("volume", 100)) != 100:
            self._api(
                f"/api/outputs/{urllib.parse.quote(sync_oid)}",
                method="PUT",
                payload={"volume": 100},
                timeout=2.0,
            )

    def apply_room_preset(self, preset_speakers: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Aktiverer en lagret rom-scene (og kobler fra rom som ikke inngår i scenen)."""
        by_id = {str(p.get("speaker_id") or ""): p for p in preset_speakers if isinstance(p, dict)}
        by_name = {str(p.get("name") or "").strip().lower(): p for p in preset_speakers if isinstance(p, dict)}

        current = self.list_speakers()
        for sp in current:
            if sp["type"] != "AirPlay 2":
                continue
            match = by_id.get(sp["id"]) or by_name.get(sp["name"].strip().lower())
            if match is not None:
                target_vol = max(0, min(100, int(match.get("volume", sp["volume"]))))
                self.set_speaker_state(sp["id"], selected=True, volume=target_vol)
            elif sp["selected"]:
                self.set_speaker_state(sp["id"], selected=False)
        return self.list_speakers()

    def seek_relative(self, delta_sec: int) -> bool:
        if self._is_sim:
            return True
        seek_ms = int(delta_sec) * 1000
        code, _ = self._api(f"/api/player/seek?seek_ms={seek_ms}", method="PUT", timeout=2.5)
        return 200 <= code < 300

    def get_player_progress(self) -> tuple[int, int]:
        if self._is_sim:
            return 0, 0
        code, data = self._api("/api/player", timeout=1.5)
        if code != 200 or not isinstance(data, dict):
            return 0, 0
        pos_sec = int(data.get("item_progress_ms") or 0) // 1000
        dur_sec = int(data.get("item_length_ms") or 0) // 1000
        return max(0, pos_sec), max(0, dur_sec)

    def is_player_healthy(self) -> bool:
        if self._is_sim:
            return True
        code, data = self._api("/api/player", timeout=2.0)
        if code != 200 or not isinstance(data, dict):
            return False
        return str(data.get("state") or "").strip().lower() == "play"

    def rescan_local_library(self) -> bool:
        if self._is_sim:
            return True
        code, _ = self._api("/api/update", method="PUT", timeout=3.0)
        return 200 <= code < 300

    def list_local_library(self, query: str = "") -> list[dict[str, Any]]:
        cleaned_q = (query or "").strip()
        if self._is_sim:
            demo_tracks = [
                {
                    "uri": "sim:track:1",
                    "path": "/app/hostd/assets/fallback_alarm.wav",
                    "folder": "",
                    "is_smb": False,
                    "title": "Nordisk Morgenakkord (Demo WAV)",
                    "artist": "Midio Studio",
                    "album": "Lokalt Hi-Fi Testbibliotek",
                    "duration_sec": 8,
                    "codec": "WAV 16-bit/44.1kHz",
                },
                {
                    "uri": "sim:track:2",
                    "path": "/app/hostd/assets/fallback_alarm.wav",
                    "folder": "",
                    "is_smb": False,
                    "title": "Quiet Winter Fjord (FLAC 24/96)",
                    "artist": "Nils Petter Molvær (Demo)",
                    "album": "NAS /srv/media/FLAC",
                    "duration_sec": 8,
                    "codec": "FLAC",
                },
            ]
            if self.media_dir.is_dir():
                sim_media_root = str(self.media_dir.resolve())
                audio_exts_sim = {
                    ".flac", ".mp3", ".m4a", ".wav", ".ogg", ".opus",
                    ".aac", ".alac", ".aiff", ".aif", ".ape", ".wv", ".dsf", ".dff",
                }
                for root_dir, dirs, files in os.walk(self.media_dir):
                    dirs[:] = sorted(
                        d for d in dirs
                        if not d.startswith((".", "@", "#"))
                        and d.strip().lower() not in {"__macosx", "$recycle.bin", "system volume information", "lost+found"}
                    )
                    for fname in sorted(files):
                        ext = os.path.splitext(fname)[1].lower()
                        if fname.startswith(".") or ext not in audio_exts_sim:
                            continue
                        full_p = os.path.abspath(os.path.join(root_dir, fname))
                        rel = os.path.relpath(os.path.dirname(full_p), sim_media_root).replace("\\", "/")
                        rel_folder = "" if rel in (".", "") or rel.startswith("..") else rel[:160]
                        f_parts = [p for p in rel_folder.split("/") if p]
                        is_smb_t = bool(f_parts and f_parts[0] == "SMB")
                        meta_parts = f_parts[1:] if is_smb_t else f_parts
                        stem = os.path.splitext(fname)[0]
                        clean_t = re.sub(r"^\s*\d{1,3}\s*[-._)]\s*", "", stem).strip() or stem
                        demo_tracks.append({
                            "uri": f"file://{full_p}",
                            "path": full_p,
                            "folder": rel_folder,
                            "is_smb": is_smb_t,
                            "title": clean_t[:200],
                            "artist": (meta_parts[0] if len(meta_parts) >= 2 else ("SMB Musikk" if is_smb_t else "Lokalt Bibliotek"))[:160],
                            "album": (meta_parts[-1] if meta_parts else ("SMB" if is_smb_t else ""))[:160],
                            "duration_sec": 0,
                            "codec": ext.lstrip(".").upper()[:20],
                        })
            if not cleaned_q:
                return demo_tracks
            low = cleaned_q.lower()
            return [
                t for t in demo_tracks
                if low in t["title"].lower()
                or low in t["artist"].lower()
                or low in str(t.get("album") or "").lower()
                or low in str(t.get("folder") or "").lower()
            ]

        if cleaned_q:
            enc = urllib.parse.quote(cleaned_q, safe="")
            code, data = self._api(f"/api/search?type=tracks&query={enc}&limit=1500", timeout=3.5)
            items = data.get("tracks", {}).get("items", []) if code == 200 and isinstance(data, dict) else []
        else:
            code, data = self._api(
                "/api/search?type=tracks&expression=media_kind+is+music&limit=1500",
                timeout=3.5,
            )
            items = data.get("tracks", {}).get("items", []) if code == 200 and isinstance(data, dict) else []

        media_root_str = str(self.media_dir.resolve()) if self.media_dir.exists() else "/var/lib/midio/owntone-media"

        def _rel_folder_for(hp: str) -> str:
            if not hp:
                return ""
            try:
                rel = os.path.relpath(os.path.dirname(os.path.abspath(hp)), media_root_str)
                if rel in (".", "") or rel.startswith(".."):
                    return ""
                return rel.replace("\\", "/")[:160]
            except ValueError:
                return ""

        results: list[dict[str, Any]] = []
        seen_paths: set[str] = set()
        if isinstance(items, list):
            for tr in items:
                if not isinstance(tr, dict):
                    continue
                uri = str(tr.get("uri") or "").strip()
                if not uri:
                    continue
                host_path = str(tr.get("path") or "").strip()
                if tr.get("data_kind") == "pipe" or BRIDGE_FIFO_NAME in host_path:
                    continue
                # Map OwnTone container /srv/media til vertens /var/lib/midio/owntone-media for lokal mpv
                if host_path.startswith("/srv/media/"):
                    host_path = "/var/lib/midio/owntone-media/" + host_path[len("/srv/media/"):]
                if host_path and not os.path.isfile(host_path):
                    continue
                if host_path:
                    seen_paths.add(os.path.abspath(host_path))
                rel_folder = _rel_folder_for(host_path)
                folder_parts = [p for p in rel_folder.split("/") if p]
                is_smb_track = bool(folder_parts and folder_parts[0] == "SMB")
                meta_parts = folder_parts[1:] if is_smb_track else folder_parts
                raw_artist = str(tr.get("artist") or "").strip()
                if not raw_artist or raw_artist == "Unknown artist":
                    raw_artist = meta_parts[0] if len(meta_parts) >= 2 else ("SMB Musikk" if is_smb_track else "Lokalt Bibliotek")
                raw_album = str(tr.get("album") or "").strip()
                if raw_album == "Unknown album":
                    raw_album = ""
                if not raw_album and meta_parts:
                    raw_album = meta_parts[-1]
                results.append({
                    "uri": uri,
                    "path": host_path,
                    "folder": rel_folder,
                    "is_smb": is_smb_track,
                    "title": str(tr.get("title") or "Ukjent spor")[:200],
                    "artist": raw_artist[:160],
                    "album": raw_album[:160],
                    "duration_sec": max(0, int(tr.get("length_ms") or 0) // 1000),
                    "codec": str(tr.get("type") or "FLAC").upper()[:20],
                })

        # Direkte filsystem-fallback: viser nyopplastede filer og SMB-shares på 0 ms selv før OwnTone har ferdigindeksert
        audio_exts = {
            ".flac", ".mp3", ".m4a", ".wav", ".ogg", ".opus",
            ".aac", ".alac", ".aiff", ".aif", ".ape", ".wv", ".dsf", ".dff",
        }
        q_low = cleaned_q.lower()
        if self.media_dir.is_dir():
            for root_dir, dirs, files in os.walk(self.media_dir):
                dirs[:] = sorted(
                    d for d in dirs
                    if not d.startswith((".", "@", "#"))
                    and d.strip().lower() not in {"__macosx", "$recycle.bin", "system volume information", "lost+found"}
                )
                for fname in sorted(files):
                    if fname.startswith(".") or fname.endswith(".midio_part") or fname == BRIDGE_FIFO_NAME:
                        continue
                    ext = os.path.splitext(fname)[1].lower()
                    if ext not in audio_exts:
                        continue
                    full_p = os.path.abspath(os.path.join(root_dir, fname))
                    if full_p in seen_paths:
                        continue
                    rel_folder = _rel_folder_for(full_p)
                    stem = os.path.splitext(fname)[0]
                    clean_title = re.sub(r"^\s*\d{1,3}\s*[-._)]\s*", "", stem).strip() or stem
                    folder_parts = [p for p in rel_folder.split("/") if p]
                    is_smb_track = bool(folder_parts and folder_parts[0] == "SMB")
                    meta_parts = folder_parts[1:] if is_smb_track else folder_parts
                    inferred_artist = meta_parts[0] if len(meta_parts) >= 2 else ("SMB Musikk" if is_smb_track else "Lokalt Bibliotek")
                    inferred_album = meta_parts[-1] if meta_parts else ("SMB" if is_smb_track else "")
                    if q_low and q_low not in f"{clean_title} {inferred_artist} {inferred_album} {rel_folder} {fname}".lower():
                        continue
                    results.append({
                        "uri": f"file://{full_p}",
                        "path": full_p,
                        "folder": rel_folder,
                        "is_smb": is_smb_track,
                        "title": clean_title[:200],
                        "artist": inferred_artist[:160],
                        "album": inferred_album[:160],
                        "duration_sec": 0,
                        "codec": ext.lstrip(".").upper()[:20],
                    })
                    if len(results) >= 2000:
                        return results
        return results
