"""AirPlay 2 Multi-rom Utsendingsmotor via OwnTone JSON REST API (med PC-simulator i dev-modus)."""

from __future__ import annotations

import json
import logging
import os
import re
import stat
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

logger = logging.getLogger("midio.airplay_sender")

SPEAKER_ID_RE = re.compile(r"^[0-9a-zA-Z_.:-]{1,80}$")
PIN_CODE_RE = re.compile(r"^[0-9]{4}$")
BRIDGE_FIFO_NAME = "midio_live_bridge"


class OwnToneMultiroomController:
    """Styrer ekte synkronisert AirPlay 2 multi-rom-strømming via lokal OwnTone-tjeneste (127.0.0.1:3689)."""

    def __init__(self, env_mode: str, own_device_name: str = "Midio") -> None:
        self.env_mode = env_mode
        self.own_device_name = own_device_name.strip().lower()
        self.base_url = os.environ.get("MIDIO_OWNTONE_URL", "http://127.0.0.1:3689").rstrip("/")
        self._is_sim = env_mode == "dev" and os.environ.get("MIDIO_USE_REAL_OWNTONE") != "1"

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
        self.bridge_fifo_path = media_dir / BRIDGE_FIFO_NAME
        self._bridge_pipe_uri_cache = ""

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

    def list_speakers(self) -> list[dict[str, Any]]:
        if self._is_sim:
            return [dict(s) for s in self._sim_speakers]

        code, data = self._api("/api/outputs", timeout=2.0)
        if code != 200 or not isinstance(data, dict):
            return []

        outputs = data.get("outputs")
        if not isinstance(outputs, list):
            return []

        result: list[dict[str, Any]] = []
        for item in outputs:
            if not isinstance(item, dict):
                continue
            out_id = str(item.get("id") or "").strip()
            name = str(item.get("name") or "").strip()
            out_type = str(item.get("type") or "").strip()
            if not out_id or not name:
                continue

            # Forhindre lydsløyfe: filtrer kun bort denne Pi-ens egen Shairport-Sync / UxPlay-mottaker!
            lowered = name.lower()
            if out_type.lower().startswith("airplay") and lowered in {
                self.own_device_name,
                f"{self.own_device_name}.local",
                f"{self.own_device_name} tv",
            }:
                continue
            if out_type.lower() in {"fifo", "rcp", "chromecast"}:
                continue

            display_type = "Lokal Pi" if out_type.lower() in {"alsa", "pulse", "pulseaudio", "pipewire"} else "AirPlay 2"
            result.append({
                "id": out_id,
                "name": "Raspberry Pi (Lokal utgang)" if display_type == "Lokal Pi" else name,
                "type": display_type,
                "selected": bool(item.get("selected", False)),
                "volume": max(0, min(100, int(item.get("volume", 50)))),
                "requires_auth": bool(item.get("requires_auth", False)),
            })

        # Sorter slik at Lokal Pi eller valgte rom vises øverst, deretter alfabetisk
        result.sort(key=lambda x: (0 if x["type"] == "Lokal Pi" else 1, not x["selected"], x["name"].lower()))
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

        code, _ = self._api(f"/api/outputs/{urllib.parse.quote(speaker_id)}", method="PUT", payload=payload)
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
        if 200 <= code < 300 and volume is not None:
            self.set_master_volume(volume)
        return 200 <= code < 300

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

    def set_master_volume(self, volume: int, muted: bool = False) -> None:
        vol = 0 if muted else max(0, min(100, int(volume)))
        if self._is_sim:
            return
        self._api(f"/api/player/volume?volume={vol}", method="PUT", timeout=2.0)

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
                    "title": "Nordisk Morgenakkord (Demo WAV)",
                    "artist": "Midio Studio",
                    "album": "Lokalt Hi-Fi Testbibliotek",
                    "duration_sec": 8,
                    "codec": "WAV 16-bit/44.1kHz",
                },
                {
                    "uri": "sim:track:2",
                    "path": "/app/hostd/assets/fallback_alarm.wav",
                    "title": "Quiet Winter Fjord (FLAC 24/96)",
                    "artist": "Nils Petter Molvær (Demo)",
                    "album": "NAS /srv/media/FLAC",
                    "duration_sec": 8,
                    "codec": "FLAC",
                },
            ]
            if not cleaned_q:
                return demo_tracks
            low = cleaned_q.lower()
            return [t for t in demo_tracks if low in t["title"].lower() or low in t["artist"].lower()]

        if cleaned_q:
            enc = urllib.parse.quote(cleaned_q, safe="")
            code, data = self._api(f"/api/search?type=tracks&query={enc}&limit=120", timeout=3.0)
            items = data.get("tracks", {}).get("items", []) if code == 200 and isinstance(data, dict) else []
        else:
            code, data = self._api(
                "/api/search?type=tracks&expression=media_kind+is+music&limit=120",
                timeout=3.0,
            )
            items = data.get("tracks", {}).get("items", []) if code == 200 and isinstance(data, dict) else []

        results: list[dict[str, Any]] = []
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
                raw_artist = str(tr.get("artist") or "").strip()
                if not raw_artist or raw_artist == "Unknown artist":
                    raw_artist = "Lokalt Bibliotek"
                raw_album = str(tr.get("album") or "").strip()
                if raw_album == "Unknown album":
                    raw_album = ""
                results.append({
                    "uri": uri,
                    "path": host_path,
                    "title": str(tr.get("title") or "Ukjent spor")[:200],
                    "artist": raw_artist[:160],
                    "album": raw_album[:160],
                    "duration_sec": max(0, int(tr.get("length_ms") or 0) // 1000),
                    "codec": str(tr.get("type") or "FLAC").upper()[:20],
                })
        return results
