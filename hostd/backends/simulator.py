"""Utviklings- og simulator-backend for PC-testing (bruker lokal mpv hvis installert + realistisk maskinvaresimulering)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable

from hostd.backends.eq_engine import EqualizerManager, PRESET_LABELS
from hostd.backends.linux_pi import (
    DEFAULT_AUDIO_SYNC,
    DSP_PROFILES,
    MAC_RE,
    SINK_ID_RE,
    LinuxPiBackend,
    MpvIpcController,
    compute_sync_delays_ms,
    solve_calibrated_audio_sync,
)


class SimulatorBackend:
    """Lokal PC-simulator som spiller ekte radio hvis mpv finnes, og simulerer DAC-utganger, AirPlay 2, Spotify og Bluetooth."""

    is_simulator = True

    def __init__(
        self,
        run_dir: Path,
        fallback_wav_path: Path,
        on_external_metadata: Callable[[str, dict[str, str]], None],
        state_dir: Path | None = None,
    ) -> None:
        self.run_dir = run_dir
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir = state_dir or self.run_dir
        self.state_dir.mkdir(parents=True, exist_ok=True)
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
        self._master_volume = 55
        self.cec_auto_wake = False
        self.eq = EqualizerManager(state_dir=self.state_dir, run_dir=self.run_dir, is_simulator=True)
        self._selected_sink = "hifiberry_dacplus_i2s"
        self._hdmi_selected = False
        self._hdmi_volume = 65
        self._audio_sync: dict[str, int] = dict(DEFAULT_AUDIO_SYNC)
        self._has_remote_airplay = False
        self._use_owntone_sync_bus = False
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
        self._bt_speakers: dict[str, dict[str, Any]] = {
            "04:FE:A1:7B:22:90": {
                "mac": "04:FE:A1:7B:22:90",
                "name": "JBL Flip 6 (Bluetooth)",
                "selected": False,
                "connected": True,
                "volume": 55,
                "linked_room_id": "",
                "linked_room_name": "",
            }
        }
        self._bt_discoverable_catalog = [
            {"mac": "04:FE:A1:7B:22:90", "name": "JBL Flip 6 (Bluetooth)", "is_audio_sink": True},
            {"mac": "2C:41:A1:99:14:08", "name": "Bose SoundLink Flex", "is_audio_sink": True},
            {"mac": "F8:4E:17:63:B1:CC", "name": "Sony SRS-XB23", "is_audio_sink": True},
        ]

    def _current_primary_eq_output_key(self) -> str:
        if self._hdmi_selected:
            return "hdmi"
        sel_bt = [v for v in self._bt_speakers.values() if v.get("selected")]
        if sel_bt:
            return f"bt:{sel_bt[0]['mac']}"
        for s in self._sinks:
            if s["id"] == self._selected_sink:
                return str(s["type"])
        return "default"

    def _list_known_eq_outputs(self) -> list[dict[str, str]]:
        seen: set[str] = set()
        items: list[dict[str, str]] = []

        def _add(k: str, lbl: str) -> None:
            sk = self.eq.sanitize_output_key(k)
            if sk not in seen:
                seen.add(sk)
                items.append({"key": sk, "label": lbl})

        _add("hdmi", "TV (HDMI)")
        for s in self._sinks:
            _add(str(s["type"]), str(s["label"]))
        for mac, entry in self._bt_speakers.items():
            _add(f"bt:{mac}", f"{entry.get('name') or mac} (BT)")
        _add("default", "Standard lydutgang")
        return items

    def _refresh_eq_runtime(self) -> None:
        out_key = self._current_primary_eq_output_key()
        self.eq.set_active_output_key(out_key)
        if self.mpv.is_available():
            self.mpv.set_dsp_filter(self.eq.build_mpv_filter_for_output(out_key, self._master_volume))

    def play_stream(
        self,
        url: str,
        volume: int,
        muted: bool,
        loop: bool = False,
        start_sec: int = 0,
        speed: float = 1.0,
    ) -> bool:
        self._active_url = url
        self._simulated_playing = True
        self._sim_started_at = time.time()
        self._sim_offset_sec = max(0, int(start_sec))
        self._sim_speed = max(0.5, min(2.5, round(float(speed or 1.0), 2)))
        self._master_volume = max(0, min(100, int(volume)))
        out_key = self._current_primary_eq_output_key()
        self.eq.set_active_output_key(out_key)
        if self.mpv.is_available():
            af_str = self.eq.build_mpv_filter_for_output(out_key, self._master_volume)
            ok = self.mpv.play_url(url, loop=loop, start_sec=start_sec, af_filter=af_str, speed=self._sim_speed)
            self.mpv.set_volume(volume, muted)
            return ok
        return True

    def seek_relative(self, delta_sec: int) -> bool:
        self._sim_offset_sec = max(0, self._sim_offset_sec + int(delta_sec))
        if self.mpv.is_available():
            return self.mpv.seek_relative(delta_sec)
        return True

    def seek_absolute(self, target_sec: float) -> bool:
        self._sim_started_at = time.time()
        self._sim_offset_sec = max(0, int(target_sec))
        if self.mpv.is_available():
            return self.mpv.seek_absolute(target_sec)
        return True

    def set_playback_speed(self, speed: float) -> bool:
        self._sim_speed = max(0.5, min(2.5, round(float(speed or 1.0), 2)))
        if self.mpv.is_available():
            return self.mpv.set_speed(self._sim_speed)
        return True

    def get_playback_progress(self) -> tuple[int, int]:
        if self.mpv.is_available():
            return self.mpv.get_position_and_duration()
        if not self._simulated_playing:
            return 0, 0
        pos = max(0, int(time.time() - self._sim_started_at) + self._sim_offset_sec)
        return pos, 1200

    def get_playback_chapter(self) -> int | None:
        return None

    def get_playback_chapter_progress(self) -> tuple[int, float, float] | None:
        return None

    def set_dsp_profile(self, profile: str) -> bool:
        p = (profile or "").strip().lower()
        if p not in DSP_PROFILES and p not in PRESET_LABELS:
            return False
        self._dsp_profile = p
        out_key = self._current_primary_eq_output_key()
        self.eq.set_preset(p, output_key=out_key)
        self._refresh_eq_runtime()
        return True

    def set_eq_config(
        self,
        *,
        output_key: str | None = None,
        bands: list[Any] | None = None,
        preset: str | None = None,
        loudness_enabled: bool | None = None,
        reset: bool = False,
    ) -> dict[str, Any]:
        target_key = output_key or self._current_primary_eq_output_key()
        self.eq.set_eq_config(
            output_key=target_key,
            bands=bands,
            preset=preset,
            loudness_enabled=loudness_enabled,
            reset=reset,
        )
        cur_preset, _b, _l = self.eq.get_curve_for_output(self._current_primary_eq_output_key())
        self._dsp_profile = cur_preset
        self._refresh_eq_runtime()
        return self.get_dsp_status(output_key=target_key)

    def set_crossover_config(self, cfg: dict[str, Any]) -> dict[str, Any]:
        self.eq.set_crossover_config(cfg)
        self._refresh_eq_runtime()
        return self.get_dsp_status()

    def export_eq_profiles(self) -> dict[str, Any]:
        return self.eq.export_all()

    def import_eq_profiles(self, data: dict[str, Any]) -> dict[str, Any]:
        self.eq.import_all(data)
        self._refresh_eq_runtime()
        return self.get_dsp_status()

    def get_dsp_status(self, output_key: str | None = None) -> dict[str, Any]:
        active_key = output_key or self._current_primary_eq_output_key()
        if output_key is None:
            self.eq.set_active_output_key(active_key)
        st = self.eq.get_status(
            output_key=active_key,
            volume_pct=self._master_volume,
            known_outputs=self._list_known_eq_outputs(),
        )
        self._dsp_profile = str(st.get("profile") or "flat")
        return st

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
        self._master_volume = max(0, min(100, int(volume)))
        if self.mpv.is_available():
            self.mpv.set_volume(volume, muted)
        self._refresh_eq_runtime()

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

    def set_owntone_sync_bus_active(self, active: bool) -> bool:
        self._use_owntone_sync_bus = bool(active)
        return True

    def get_audio_sync_config(self) -> dict[str, Any]:
        has_bt = self.has_selected_bluetooth_speakers()
        has_hdmi = bool(self._hdmi_selected) or (not has_bt and not self._has_remote_airplay)
        delays = compute_sync_delays_ms(
            has_airplay=bool(self._has_remote_airplay),
            has_bt=has_bt,
            has_wired_or_hdmi=has_hdmi,
            sync_cfg=self._audio_sync,
            owntone_master_sync=bool(self._use_owntone_sync_bus),
        )
        return {
            **self._audio_sync,
            "mode": "owntone_master" if self._use_owntone_sync_bus else "pipewire_local",
            "owntone_offset_ms": delays["owntone_offset_ms"],
            "active_hdmi_delay_ms": delays["hdmi_delay_ms"],
            "active_bt_delay_ms": delays["bt_delay_ms"],
        }

    def set_audio_sync_config(
        self,
        airplay_delay_ms: int | None = None,
        airplay_trim_ms: int | None = None,
        bt_latency_ms: int | None = None,
        hdmi_latency_ms: int | None = None,
        reset: bool = False,
    ) -> dict[str, Any]:
        if reset:
            self._audio_sync = dict(DEFAULT_AUDIO_SYNC)
        if airplay_delay_ms is not None:
            self._audio_sync["airplay_delay_ms"] = max(500, min(4000, int(airplay_delay_ms)))
        if airplay_trim_ms is not None:
            self._audio_sync["airplay_trim_ms"] = max(-800, min(800, int(airplay_trim_ms)))
        if bt_latency_ms is not None:
            self._audio_sync["bt_latency_ms"] = max(0, min(800, int(bt_latency_ms)))
        if hdmi_latency_ms is not None:
            self._audio_sync["hdmi_latency_ms"] = max(0, min(800, int(hdmi_latency_ms)))
        return self.get_audio_sync_config()

    def set_sync_calibration_override(self, override: dict[str, Any] | None) -> dict[str, Any]:
        return self.get_audio_sync_config()

    def apply_calibrated_delay(
        self,
        *,
        target: str,
        reference: str,
        measured_delay_ms: int,
    ) -> dict[str, Any]:
        has_bt = self.has_selected_bluetooth_speakers()
        has_hdmi = bool(self._hdmi_selected) or (not has_bt and not self._has_remote_airplay)
        self._audio_sync = solve_calibrated_audio_sync(
            self._audio_sync,
            target=target,
            reference=reference,
            measured_delay_ms=measured_delay_ms,
            has_airplay=bool(self._has_remote_airplay),
            has_bt=has_bt,
            has_hdmi=has_hdmi,
            owntone_master_sync=bool(self._use_owntone_sync_bus),
        )
        return self.get_audio_sync_config()

    def has_selected_hdmi_speaker(self) -> bool:
        return bool(self._hdmi_selected)

    def list_hdmi_speakers(self) -> list[dict[str, Any]]:
        return [{
            "id": "local_hdmi",
            "name": "TV (HDMI)",
            "type": "HDMI TV",
            "selected": bool(self._hdmi_selected),
            "connected": True,
            "volume": max(0, min(100, int(self._hdmi_volume))),
            "requires_auth": False,
        }]

    def set_hdmi_speaker_state(
        self,
        selected: bool | None = None,
        volume: int | None = None,
    ) -> tuple[bool, str]:
        if selected is not None:
            self._hdmi_selected = bool(selected)
        if volume is not None:
            self._hdmi_volume = max(0, min(100, int(volume)))
        return True, ""

    def apply_hdmi_room_preset(self, preset_speakers: list[dict[str, Any]]) -> None:
        entry = next(
            (
                p for p in preset_speakers
                if isinstance(p, dict) and str(p.get("speaker_id") or p.get("id") or "").lower() == "local_hdmi"
            ),
            None,
        )
        if entry is not None:
            self._hdmi_selected = True
            if entry.get("volume") is not None:
                self._hdmi_volume = max(0, min(100, int(entry["volume"])))
        else:
            self._hdmi_selected = False

    def has_selected_bluetooth_speakers(self) -> bool:
        return any(bool(v.get("selected")) for v in self._bt_speakers.values())

    def list_bluetooth_speakers(self) -> list[dict[str, Any]]:
        res = []
        for mac, it in self._bt_speakers.items():
            res.append({
                "id": LinuxPiBackend.mac_to_speaker_id(mac),
                "mac": mac,
                "name": it["name"],
                "type": "Bluetooth",
                "selected": bool(it.get("selected", False)),
                "connected": bool(it.get("connected", True)),
                "volume": max(0, min(100, int(it.get("volume", 60)))),
                "requires_auth": False,
                "linked_room_id": str(it.get("linked_room_id") or ""),
                "linked_room_name": str(it.get("linked_room_name") or ""),
            })
        res.sort(key=lambda x: (not x["selected"], x["name"].lower()))
        return res

    def scan_bluetooth_speakers(self, duration_sec: int = 7) -> list[dict[str, Any]]:
        found = []
        for item in self._bt_discoverable_catalog:
            mac = item["mac"]
            found.append({
                "mac": mac,
                "speaker_id": LinuxPiBackend.mac_to_speaker_id(mac),
                "name": item["name"],
                "is_audio_sink": True,
                "paired": mac in self._bt_speakers,
                "connected": mac in self._bt_speakers,
                "already_added": mac in self._bt_speakers,
            })
        return found

    def pair_bluetooth_speaker(
        self,
        mac: str,
        name: str = "",
        linked_room_id: str = "",
        linked_room_name: str = "",
    ) -> tuple[bool, str]:
        clean_mac = (mac or "").strip().upper()
        if not MAC_RE.match(clean_mac):
            return False, "Ugyldig Bluetooth MAC-adresse."
        resolved_name = (name or "").strip() or next(
            (d["name"] for d in self._bt_discoverable_catalog if d["mac"] == clean_mac),
            f"Bluetooth-høyttaler ({clean_mac[-5:]})",
        )
        self._bt_speakers[clean_mac] = {
            "mac": clean_mac,
            "name": resolved_name[:80],
            "selected": True,
            "connected": True,
            "volume": 60,
            "linked_room_id": (linked_room_id or "")[:80],
            "linked_room_name": (linked_room_name or "")[:80],
        }
        return True, resolved_name

    def set_bluetooth_speaker_state(
        self,
        speaker_id: str,
        selected: bool | None = None,
        volume: int | None = None,
        linked_room_id: str | None = None,
        linked_room_name: str | None = None,
    ) -> tuple[bool, str]:
        mac = LinuxPiBackend.speaker_id_to_mac(speaker_id)
        if not mac or mac not in self._bt_speakers:
            return False, "Fant ikke Bluetooth-høyttaleren."
        entry = self._bt_speakers[mac]
        if linked_room_id is not None:
            entry["linked_room_id"] = str(linked_room_id).strip()[:80]
        if linked_room_name is not None:
            entry["linked_room_name"] = str(linked_room_name).strip()[:80]
        if volume is not None:
            entry["volume"] = max(0, min(100, int(volume)))
        if selected is not None:
            entry["selected"] = bool(selected)
            entry["connected"] = True
        return True, ""

    def sync_bluetooth_for_airplay_room(
        self,
        room_id: str,
        room_name: str,
        room_selected: bool,
        room_volume: int | None = None,
    ) -> bool:
        rid = (room_id or "").strip()
        rname = (room_name or "").strip().lower()
        changed = False
        for entry in self._bt_speakers.values():
            if (rid and entry.get("linked_room_id") == rid) or (
                rname and str(entry.get("linked_room_name") or "").strip().lower() == rname
            ):
                entry["selected"] = bool(room_selected)
                if room_selected and room_volume is not None:
                    entry["volume"] = max(0, min(100, int(room_volume)))
                changed = True
        return changed

    def apply_bluetooth_room_preset(
        self,
        preset_speakers: list[dict[str, Any]],
        active_airplay_speakers: list[dict[str, Any]],
    ) -> None:
        by_id = {str(p.get("speaker_id") or ""): p for p in preset_speakers if isinstance(p, dict)}
        by_name = {str(p.get("name") or "").strip().lower(): p for p in preset_speakers if isinstance(p, dict)}
        active_room_ids = {str(s.get("id") or "") for s in active_airplay_speakers if s.get("selected") and s.get("type") == "AirPlay 2"}
        active_room_names = {str(s.get("name") or "").strip().lower() for s in active_airplay_speakers if s.get("selected") and s.get("type") == "AirPlay 2"}

        for mac, entry in self._bt_speakers.items():
            sid = LinuxPiBackend.mac_to_speaker_id(mac)
            direct_match = by_id.get(sid) or by_name.get(entry["name"].strip().lower())
            room_linked = (
                bool(entry.get("linked_room_id")) and entry["linked_room_id"] in active_room_ids
            ) or (
                bool(entry.get("linked_room_name")) and entry["linked_room_name"].strip().lower() in active_room_names
            )
            if direct_match is not None:
                entry["selected"] = True
                entry["volume"] = max(0, min(100, int(direct_match.get("volume", entry["volume"]))))
            elif room_linked:
                entry["selected"] = True
            else:
                entry["selected"] = False

    def remove_bluetooth_speaker(self, speaker_id_or_mac: str) -> bool:
        mac = LinuxPiBackend.speaker_id_to_mac(speaker_id_or_mac)
        if not mac or mac not in self._bt_speakers:
            return False
        self._bt_speakers.pop(mac, None)
        return True

    def set_remote_airplay_active(self, active: bool) -> None:
        self._has_remote_airplay = bool(active)

    def is_inbound_pipe_feeder_active(self) -> bool:
        return getattr(self, "_sim_pipe_active", False)

    def start_inbound_pipe_feeder(self, fifo_path: Path) -> bool:
        self._sim_pipe_active = True
        return True

    def stop_inbound_pipe_feeder(self) -> None:
        self._sim_pipe_active = False

    def flush_inbound_pipe_feeder(self) -> None:
        pass

    def shutdown(self) -> None:
        self._sim_pipe_active = False
        if self.mpv.is_available():
            self.mpv.shutdown()
