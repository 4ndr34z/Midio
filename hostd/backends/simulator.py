"""Utviklings- og simulator-backend for PC-testing (bruker lokal mpv hvis installert + realistisk maskinvaresimulering)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable

from hostd.backends.linux_pi import DSP_PROFILES, MAC_RE, SINK_ID_RE, MpvIpcController


class SimulatorBackend:
    """Lokal PC-simulator som spiller ekte radio hvis mpv finnes, og simulerer DAC-utganger, AirPlay 2, Spotify og Bluetooth."""

    is_simulator = True

    def __init__(
        self,
        run_dir: Path,
        fallback_wav_path: Path,
        on_external_metadata: Callable[[str, dict[str, str]], None],
    ) -> None:
        self.run_dir = run_dir
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.artwork_dir = self.run_dir / "artwork"
        self.artwork_dir.mkdir(parents=True, exist_ok=True)
        self.fallback_wav_path = fallback_wav_path
        self.on_external_metadata = on_external_metadata
        self.mpv = MpvIpcController(self.run_dir / "mpv.sock")

        self._simulated_playing = False
        self._active_url = ""
        self._sim_started_at = 0.0
        self._sim_offset_sec = 0
        self._dsp_profile = "flat"
        self.cec_auto_wake = False
        self._selected_sink = "hifiberry_dacplus_i2s"
        self._sinks = [
            {"id": "hifiberry_dacplus_i2s", "label": "HiFiBerry DAC+ Pro (I2S HAT)", "type": "i2s_dac"},
            {"id": "usb_audio_dac", "label": "USB Hi-Res Audio DAC", "type": "usb_dac"},
            {"id": "vc4_hdmi_0", "label": "HDMI 0 (Forsterker / Lydplanke)", "type": "hdmi"},
            {"id": "bcm2835_headphones", "label": "3,5 mm Minijack (Analog utgang)", "type": "minijack"},
        ]
        self._bt_pairing_until = 0.0
        self._bt_devices = [
            {"mac": "A4:83:E7:21:9C:10", "name": "Andreas sin iPhone", "connected": False},
            {"mac": "DC:A6:32:8F:04:55", "name": "MacBook Pro", "connected": False},
        ]

    def play_stream(self, url: str, volume: int, muted: bool, loop: bool = False, start_sec: int = 0) -> bool:
        self._active_url = url
        self._simulated_playing = True
        self._sim_started_at = time.time()
        self._sim_offset_sec = max(0, int(start_sec))
        if self.mpv.is_available():
            af_str = DSP_PROFILES.get(self._dsp_profile, DSP_PROFILES["flat"])["af"]
            ok = self.mpv.play_url(url, loop=loop, start_sec=start_sec, af_filter=af_str)
            self.mpv.set_volume(volume, muted)
            return ok
        return True

    def seek_relative(self, delta_sec: int) -> bool:
        self._sim_offset_sec = max(0, self._sim_offset_sec + int(delta_sec))
        if self.mpv.is_available():
            return self.mpv.seek_relative(delta_sec)
        return True

    def get_playback_progress(self) -> tuple[int, int]:
        if self.mpv.is_available():
            return self.mpv.get_position_and_duration()
        if not self._simulated_playing:
            return 0, 0
        pos = max(0, int(time.time() - self._sim_started_at) + self._sim_offset_sec)
        return pos, 1200

    def set_dsp_profile(self, profile: str) -> bool:
        if profile not in DSP_PROFILES:
            return False
        self._dsp_profile = profile
        if self.mpv.is_available():
            self.mpv.set_dsp_filter(DSP_PROFILES[profile]["af"])
        return True

    def get_dsp_status(self) -> dict[str, Any]:
        return {
            "profile": self._dsp_profile,
            "active": self._dsp_profile,
            "profiles": [{"id": k, "label": v["label"]} for k, v in DSP_PROFILES.items()],
        }

    def cec_power(self, turn_on: bool) -> bool:
        return True

    def get_cec_status(self) -> dict[str, Any]:
        return {
            "available": True,
            "auto_wake": self.cec_auto_wake,
        }

    def play_fallback_alarm(self, volume: int) -> bool:
        return self.play_stream(str(self.fallback_wav_path), volume=volume, muted=False, loop=True)

    def stop_radio(self) -> None:
        self._simulated_playing = False
        self._active_url = ""
        if self.mpv.is_available():
            self.mpv.stop()

    def is_stream_healthy(self) -> bool:
        if self.mpv.is_available():
            return self.mpv.is_actively_playing()
        return self._simulated_playing

    def get_radio_icy_title(self) -> str:
        if self.mpv.is_available():
            return self.mpv.get_icy_title()
        return ""

    def interrupt_external_source(self, source_to_stop: str) -> None:
        if source_to_stop == "bluetooth":
            for dev in self._bt_devices:
                dev["connected"] = False

    def set_master_volume(self, volume: int, muted: bool) -> None:
        if self.mpv.is_available():
            self.mpv.set_volume(volume, muted)

    def list_audio_outputs(self) -> list[dict[str, Any]]:
        return [
            {
                "id": s["id"],
                "label": s["label"],
                "type": s["type"],
                "active": s["id"] == self._selected_sink,
            }
            for s in self._sinks
        ]

    def select_audio_output(self, sink_id: str) -> bool:
        if not SINK_ID_RE.match(sink_id):
            return False
        for s in self._sinks:
            if s["id"] == sink_id:
                self._selected_sink = sink_id
                return True
        return False

    def start_bluetooth_pairing(self, duration_sec: int = 120) -> dict[str, Any]:
        dur = max(30, min(300, int(duration_sec)))
        self._bt_pairing_until = time.time() + dur
        return self.bluetooth_status()

    def stop_bluetooth_pairing(self) -> dict[str, Any]:
        self._bt_pairing_until = 0.0
        return self.bluetooth_status()

    def bluetooth_status(self) -> dict[str, Any]:
        remaining = max(0, int(self._bt_pairing_until - time.time()))
        return {
            "pairing_active": remaining > 0,
            "pairing_remaining_sec": remaining,
            "devices": list(self._bt_devices),
        }

    def remove_bluetooth_device(self, mac: str) -> bool:
        if not MAC_RE.match(mac):
            return False
        before = len(self._bt_devices)
        self._bt_devices = [d for d in self._bt_devices if d["mac"].upper() != mac.upper()]
        return len(self._bt_devices) < before

    def set_simulated_bt_connected(self, connected: bool) -> None:
        if self._bt_devices:
            self._bt_devices[0]["connected"] = connected

    def shutdown(self) -> None:
        if self.mpv.is_available():
            self.mpv.shutdown()
