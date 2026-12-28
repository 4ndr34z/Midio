#!/usr/bin/env python3
"""midio-hostd: Autoritativ lyd-, kilde-, alarm- og HomeKit-daemon over lokal UNIX-socket."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import array
import base64
import collections
import datetime as dt
import io
import ipaddress
import json
import logging
import math
import os
import random
import re
import secrets
import shutil
import signal
import socket
import socketserver
import ssl
import struct
import subprocess
import sys
import threading
import time
import urllib.request
import wave
from pathlib import Path
from typing import Any

# Sørg for at pakkeroten er importerbar ved direkte kjøring
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from hostd.backends.airplay_sender import OwnToneMultiroomController
from hostd.backends.atmosphere import AtmosphereEngine, MOOD_LABEL_TO_ID, MOOD_PRESETS
from hostd.backends.audio_meter import PipeWireAudioMeter
from hostd.backends.audiobook_engine import AudiobookEngine
from hostd.backends.ble_proximity import detect_primary_lan_ipv4
from hostd.backends.cec_remote import CecRemoteListener
from hostd.backends.follow_me import FollowMeProximityCoordinator
from hostd.backends.hardware_controls import HardwareControlsManager
from hostd.backends.homekit_bridge import HomeKitBridgeManager
from hostd.backends.hw_diagnostics import run_hardware_diagnostics
from hostd.backends.linux_pi import LinuxPiBackend
from hostd.backends.lyrics_client import SHARED_LYRICS_CACHE, get_active_lyric_window
from hostd.backends.movie_engine import MovieEngine
from hostd.backends.mqtt_bridge import MidioMqttBridge, discover_lan_homeassistant_and_mqtt
from hostd.backends.nfs_server import NfsServerManager
from hostd.backends.rtlsdr_radio import RtlSdrRadioController
from hostd.backends.simulator import SimulatorBackend
from hostd.backends.squeezelite_receiver import SqueezeliteController
from hostd.backends.sync_calibrator import CalibrationAudioServer, get_chirp_spec, get_trueroom_spec
from hostd.backends.system_updater import SystemUpdateManager
from hostd.backends.usb_cd import UsbCdController
from hostd.backends.usb_linein import UsbLineInController
from hostd.backends.usbip_manager import UsbIpManager
from hostd.backends.video_player import VideoController
from hostd.backends.vinyl_id import VinylIdRecognizer
from hostd.backends.vinyl_ripper import VinylStudioRipper
from hostd.backends.wireguard_vpn import WireGuardVpnManager
from hostd.icy_watcher import IcyStreamWatcher
from hostd.live_metadata import enrich_live_playback_metadata, resolve_live_art_file

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("midio.hostd")


class MidioStateEngine:
    """Trådsikker tilstandsmaskin («Sist startet vinner»), sleep-timer og vekkerklokke."""

    def __init__(self, run_dir: Path, state_dir: Path, env_mode: str) -> None:
        self.run_dir = run_dir
        self.state_dir = state_dir
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.cache_file = self.state_dir / "schedules_cache.json"
        self.fallback_wav = ROOT_DIR / "hostd" / "assets" / "fallback_alarm.wav"

        self._lock = threading.RLock()
        self._playback_io_lock = threading.Lock()
        self._optical_io_lock = threading.RLock()
        self._state_cond = threading.Condition(self._lock)
        self._aux_cache_ts = 0.0
        self._aux_cache_data: dict[str, Any] = {}
        self.state_rev = 1
        self.library_rev = 1
        self._last_stale_heal_mono: dict[str, float] = {}
        self._fade_generation = 0
        self._stop_event = threading.Event()

        self.device_name = os.environ.get("MIDIO_DEVICE_NAME", "Midio").strip() or "Midio"
        self.source = "idle"  # idle | radio | podcast | library | airplay | spotify | bluetooth | alarm
        self.playing = False
        self.volume = 55
        self.pre_fade_volume = 55
        self.muted = False

        self.current_station: dict[str, Any] | None = None
        self.current_podcast: dict[str, Any] | None = None
        self.media_position_sec = 0
        self.media_duration_sec = 0
        self._media_pos_float = 0.0
        self._media_pos_sampled_ts = 0.0
        self.active_stream_url = ""
        self.current_library_path = ""
        self.current_library_uri = ""
        self.using_airplay_sender = False
        self.using_local_backend = False
        self.inbound_airplay_bridge_active = False
        self.inbound_user_agent = ""
        self.track_title = ""
        self.track_artist = ""
        self.track_album = ""
        self.artwork_file = ""
        self.radio_icy_raw = ""
        self.radio_icy_art_url = ""
        self.alarm_fallback_active = False

        self.sleep_until_ts = 0.0
        self.sleep_fade_active = False
        self.sleep_end_of_chapter = False
        self.sleep_eoc_target_chapter = -1
        self.current_audiobook: dict[str, Any] | None = None
        self.last_stopped_audiobook: dict[str, Any] | None = None

        self.stations_by_slug: dict[str, dict[str, Any]] = {}
        self.alarms: list[dict[str, Any]] = []
        self._fired_alarms: dict[int, str] = {}
        self._fleet_last_pushed_sig = ""
        self._fleet_peer_meta_active_until = 0.0
        self._live_meta_lock = threading.Lock()
        self._live_meta_event = threading.Event()
        self._live_display_meta: dict[str, str] = {}
        self.track_started_ts = time.time()
        self._last_timed_track_sig = ""
        self.lyrics_offset_sec = 0.0
        self._last_user_activity_mono = time.monotonic()
        self._cec_auto_standby_sent = False
        self._load_cached_schedules()

        if env_mode == "dev":
            self.backend: LinuxPiBackend | SimulatorBackend = SimulatorBackend(
                run_dir=self.run_dir,
                fallback_wav_path=self.fallback_wav,
                on_external_metadata=self._on_external_metadata,
                state_dir=self.state_dir,
            )
        else:
            self.backend = LinuxPiBackend(
                run_dir=self.run_dir,
                fallback_wav_path=self.fallback_wav,
                on_external_metadata=self._on_external_metadata,
                state_dir=self.state_dir,
            )

        self.airplay_sender = OwnToneMultiroomController(
            env_mode=env_mode,
            own_device_name=self.device_name,
            state_dir=self.state_dir,
        )
        saved_master_vol, saved_master_muted = self.airplay_sender.get_saved_master_state()
        if saved_master_vol is not None:
            self.volume = saved_master_vol
            self.pre_fade_volume = saved_master_vol
            self.muted = saved_master_muted
        self.airplay_sender.sync_master_baseline(self.volume)
        self.backend.set_remote_airplay_active(
            self.airplay_sender.is_available() and self.airplay_sender.has_selected_remote_speakers()
        )
        self._live_meta_lock = threading.Lock()
        self._live_meta_event = threading.Event()
        self._live_display_meta: dict[str, str] = {}

        self.sync_cal_server = CalibrationAudioServer()
        self._sync_cal_lock = threading.Lock()
        self._sync_cal_session: dict[str, Any] | None = None
        self._sync_cal_timer: threading.Timer | None = None

        self.video = VideoController(
            run_dir=self.run_dir,
            media_dir=Path("/var/lib/midio/owntone-media"),
            is_simulator=self.backend.is_simulator,
            state_dir=self.state_dir,
            device_name=self.device_name,
            on_miracast_start=self._on_miracast_start,
            on_miracast_stop=self._on_miracast_stop,
            on_webrtc_stop=self._on_webrtc_stop,
            on_video_stop=self._on_video_stop,
            get_now_playing_summary=self._get_now_playing_summary,
            get_now_playing_display=self._get_now_playing_display,
        )

        self.homekit = HomeKitBridgeManager(
            state_dir=self.state_dir,
            device_name=self.device_name,
            on_play_favorite=self._homekit_play_slug,
            on_stop=self.stop_all,
        )
        favorites = [s for s in self.stations_by_slug.values() if s.get("is_favorite")]
        self.homekit.start(favorites)

        self.hw_controls = HardwareControlsManager(
            on_volume_step=self._hw_volume_step,
            on_toggle_mute=self._hw_toggle_mute,
            on_toggle_play=self._hw_toggle_play,
            on_cycle_favorite=self._hw_cycle_favorite,
        )
        self.updater = SystemUpdateManager(
            state_dir=self.state_dir,
            midio_root=ROOT_DIR,
            is_simulator=self.backend.is_simulator,
        )
        self._last_auto_update_date = ""
        self.icy_watcher = IcyStreamWatcher(on_metadata=self._on_icy_stream_metadata)

        self._cec_cfg_file = self.state_dir / "cec_remote_config.json"
        self._cec_strip_index = 0
        self._cec_strip_mode = "channels"  # "channels" | "cd_tracks"
        self._paused_cd_state: dict[str, Any] | None = None
        self._cec_num_buf = ""
        self._cec_num_timer: threading.Timer | None = None
        self._cec_cd_play_timer: threading.Timer | None = None
        self._tv_remote_cond = threading.Condition()
        self._tv_remote_seq = 1
        self._tv_remote_events: collections.deque[dict[str, Any]] = collections.deque(maxlen=64)
        self._cinema_hud_lock = threading.RLock()
        self._cinema_hud_open = False
        self._cinema_hud_auto_intro = False
        self._cinema_hud_closed_by_back_mono = 0.0
        self._cinema_hud_until = 0.0
        self._cinema_hud_idx = 0
        self._cinema_hud_notice = ""
        self._cinema_hud_worker_running = False
        self._pre_movie_vol_snap: tuple[int, int] | None = None
        self._tv_streaming_state_file = self.state_dir / "tv_streaming_state.json"
        self._active_tv_streaming: dict[str, Any] | None = self._load_tv_streaming_state()
        self._pre_streaming_vol_snap: tuple[int, int] | None = None
        self._tv_device_login_code = ""
        self._tv_device_login_exp_mono = 0.0
        self._pending_tv_device_login: dict[str, Any] | None = None
        self._tv_webauthn_active_until_mono = 0.0
        self._learned_https_domain = ""
        self._cached_tls_domain = ""
        self._cached_tls_domain_exp_mono = 0.0
        self._sim_last_wayland_keys: list[str] = []
        self.cec_remote = CecRemoteListener(
            on_remote_key=self._handle_cec_remote_key,
            is_simulator=self.backend.is_simulator,
            osd_name=self.device_name,
        )
        self._load_cec_config()

        self.room_presets_cache: list[dict[str, Any]] = []
        self._trueroom_lock = threading.Lock()
        self._trueroom_session: dict[str, Any] | None = None
        self._trueroom_timer: threading.Timer | None = None
        self.audio_meter = PipeWireAudioMeter(is_simulator=self.backend.is_simulator)
        self.line_in = UsbLineInController(
            state_dir=self.state_dir,
            is_simulator=self.backend.is_simulator,
            on_auto_trigger=self._on_linein_auto_trigger,
            on_auto_silence_stop=self._on_linein_auto_stop,
        )
        self.vinyl_id = VinylIdRecognizer(
            run_dir=self.run_dir,
            state_dir=self.state_dir,
            is_simulator=self.backend.is_simulator,
            is_linein_playing_cb=lambda: bool(self.playing and self.source == "line_in"),
            on_match_cb=self._on_vinyl_id_match,
        )
        self.usb_cd = UsbCdController(
            run_dir=self.run_dir,
            state_dir=self.state_dir,
            library_root=(self.state_dir / "owntone-media") if self.backend.is_simulator else Path("/var/lib/midio/owntone-media"),
            is_simulator=self.backend.is_simulator,
            on_disc_inserted_cb=self._on_cd_inserted,
            on_rip_finished_cb=self._on_cd_rip_finished,
            on_state_change_cb=self._on_cd_state_changed,
            is_busy_cb=lambda: bool(
                (self.playing and self.source == "cd")
                or (hasattr(self, "movies") and self.movies.is_optical_dvd_active())
            ),
            dev_io_lock=self._optical_io_lock,
        )
        self.rtlsdr = RtlSdrRadioController(
            run_dir=self.run_dir,
            state_dir=self.state_dir,
            is_simulator=self.backend.is_simulator,
        )
        self.squeezelite = SqueezeliteController(
            state_dir=self.state_dir,
            device_name=self.device_name,
            is_simulator=self.backend.is_simulator,
        )
        self.wireguard = WireGuardVpnManager(
            state_dir=self.state_dir,
            is_simulator=self.backend.is_simulator,
            on_state_change=self._on_cd_state_changed,
        )
        self.usbip = UsbIpManager(
            state_dir=self.state_dir,
            is_simulator=self.backend.is_simulator,
            on_state_change=self._on_cd_state_changed,
            get_fleet_peers=lambda: self.discover_lan_midio_peers(force=False),
        )
        self.nfs_server = NfsServerManager(
            state_dir=self.state_dir,
            is_simulator=self.backend.is_simulator,
            on_state_change=self._on_cd_state_changed,
            get_fleet_peers=lambda: self.discover_lan_midio_peers(force=False),
        )
        lib_root_path = (self.state_dir / "owntone-media") if self.backend.is_simulator else Path("/var/lib/midio/owntone-media")
        if self.backend.is_simulator and "MIDIO_OWNTONE_MEDIA_DIR" not in os.environ:
            self.airplay_sender.media_dir = lib_root_path
        self._music_smb_root = lib_root_path / "SMB"
        self._sim_music_smb_mounted = False
        self._sim_music_smb_source = ""
        self.vinyl_ripper = VinylStudioRipper(
            run_dir=self.run_dir,
            state_dir=self.state_dir,
            library_root=lib_root_path,
            is_simulator=self.backend.is_simulator,
            resolve_input_cb=self.line_in.resolve_active_input,
            get_acoustid_key_cb=lambda: str(self.vinyl_id._cfg.get("acoustid_client_key") or ""),
            on_state_change_cb=self._on_cd_state_changed,
        )
        self.atmosphere = AtmosphereEngine(
            state_dir=self.state_dir,
            is_simulator=self.backend.is_simulator,
            get_bass_energy_cb=self._get_live_bass_energy,
            get_audio_bands_cb=self._get_live_audio_bands,
            get_audio_frame_cb=self._get_live_audio_frame,
            get_audio_lead_sec_cb=self._get_live_audio_lead_sec,
            is_playing_cb=lambda: bool(self.playing or self._active_tv_streaming is not None),
            publish_mqtt_light_cb=self._publish_mqtt_atmosphere_light,
        )
        self.audio_meter.set_on_frame_callback(self.atmosphere.notify_audio_frame)
        self.follow_me = FollowMeProximityCoordinator(
            state_dir=self.state_dir,
            self_node_label=self.device_name,
            is_simulator=self.backend.is_simulator,
            is_bt_audio_busy_cb=lambda: bool(self.playing and self.backend.has_selected_bluetooth_speakers()),
            on_handoff_target_cb=self._on_follow_me_handoff,
        )
        self.audiobooks = AudiobookEngine(
            run_dir=self.run_dir,
            state_dir=self.state_dir,
            is_simulator=self.backend.is_simulator,
            on_state_change_cb=self.bump_library_rev,
        )
        self.movies = MovieEngine(
            run_dir=self.run_dir,
            state_dir=self.state_dir,
            is_simulator=self.backend.is_simulator,
            is_cd_busy_cb=lambda: bool((self.playing and self.source == "cd") or self.usb_cd._rip_state.get("active")),
            on_state_change_cb=self._on_movie_or_optical_state_changed,
            optical_io_lock=self._optical_io_lock,
        )
        self.usb_cd._is_busy_cb = lambda: bool(
            (self.playing and self.source == "cd") or self.movies.is_optical_dvd_active()
        )
        self._active_tv_movie: dict[str, Any] | None = None
        self._tv_movie_starting = False
        self._last_tv_movie_save_mono = 0.0
        self._ab_nas_boot_file = self.state_dir / "ab_nas_boot.json"
        self._movie_nas_boot_file = self.state_dir / "movie_nas_boot.json"
        self._music_smb_boot_file = self.state_dir / "music_smb_boot.json"
        self._media_scan_cfg_file = self.state_dir / "media_scan_config.json"
        self._media_scan_cfg: dict[str, Any] = {
            "interval_mode": "daily",  # "daily" | "6h" | "1h" | "manual"
            "last_auto_scan_ts": 0,
            "last_music_scan_ts": 0,
        }
        self._music_scanning = False
        self._load_media_scan_config()
        threading.Thread(target=self._auto_remount_audiobook_nas_on_boot, name="ab-nas-boot", daemon=True).start()
        threading.Thread(target=self._auto_remount_movie_nas_on_boot, name="movie-nas-boot", daemon=True).start()
        threading.Thread(target=self._auto_remount_music_smb_on_boot, name="music-smb-boot", daemon=True).start()
        threading.Thread(target=self._tv_movie_monitor_loop, name="tv-movie-monitor", daemon=True).start()
        if not self.backend.is_simulator:
            threading.Thread(target=self._media_auto_scan_loop, name="media-auto-scan", daemon=True).start()
        self._web_announcement_banner: dict[str, Any] | None = None

        # Sangtekst-klokke (Live Lyrics) + Sosial Jukebox / Fest-kø
        self.track_started_ts = time.time()
        self._last_timed_track_sig = ""
        self.lyrics_offset_sec = 0.0
        self._last_play_start_ts = 0.0
        self._radio_dead_ticks = 0
        self._jukebox_cfg_file = self.state_dir / "jukebox_config.json"
        self._jukebox_cfg: dict[str, Any] = {
            "enabled": False,
            "require_pin": True,
            "pin_code": f"{secrets.randbelow(9000) + 1000:04d}",
            "max_per_guest": 5,
            "allow_podcasts": True,
        }
        self._load_jukebox_config()
        self._play_queue: list[dict[str, Any]] = []
        self._queue_seq = 0
        host_short_init = socket.gethostname().split(".")[0].strip().lower() or "midio"
        self.mqtt = MidioMqttBridge(
            state_dir=self.state_dir,
            node_id=host_short_init,
            device_name=self.device_name,
            hostname_local=f"{host_short_init}.local",
            on_command=self._handle_mqtt_command,
        )

        self._avahi_pub_proc: subprocess.Popen[bytes] | None = None
        self._fleet_cache_ts = 0.0
        self._fleet_cache_peers: list[dict[str, Any]] = []
        self._cec_rooms_cache: list[dict[str, Any]] = []
        self._last_user_activity_mono = time.monotonic()
        self._cec_auto_standby_sent = False
        self._track_history_file = self.state_dir / "track_history.json"
        self._track_history: list[dict[str, Any]] = []
        self._last_history_sig = ""
        self._pending_history_cand: tuple[str, float, dict[str, Any]] | None = None
        self._fleet_last_pushed_sig = ""
        self._fleet_peer_meta_active_until = 0.0
        self._announce_lock = threading.Lock()
        self._announce_active = False
        self._piper_lock = threading.Lock()
        self._piper_voice: Any = None
        self._repair_wireplumber_stream_volumes()
        self._load_track_history()
        self._start_avahi_fleet_publisher()

        self._scheduler_thread = threading.Thread(
            target=self._background_loop,
            name="midio-scheduler",
            daemon=True,
        )
        self._scheduler_thread.start()

        self._live_meta_thread = threading.Thread(
            target=self._live_metadata_worker_loop,
            name="midio-live-meta",
            daemon=True,
        )
        self._live_meta_thread.start()

        self._tv_viz_thread = threading.Thread(
            target=self._tv_viz_render_loop,
            name="midio-tv-viz-fps",
            daemon=True,
        )
        self._tv_viz_thread.start()
        self._sync_tv_streaming_lipsync_file()

        threading.Thread(
            target=self._init_sync_bus_worker,
            name="midio-init-sync-bus",
            daemon=True,
        ).start()

    def _init_sync_bus_worker(self) -> None:
        """Aktiverer OwnTone Master-synk (FIFO) og gjenoppretter lagrede høyttalervolumer så snart OwnTone er oppe."""
        for _ in range(25):
            if self._stop_event.is_set():
                return
            if self.airplay_sender.is_available():
                self.airplay_sender.restore_saved_speaker_volumes(only_selected=False, seed_missing=True)
                if not self.backend.is_simulator and self.airplay_sender.is_player_healthy() and self.airplay_sender.has_selected_remote_speakers():
                    with self._lock:
                        if not self.playing and self.source == "idle" and self._active_tv_streaming is None:
                            self.playing = True
                            self.source = "radio"
                            self.using_airplay_sender = True
                            if not self.current_station and self.stations_by_slug:
                                favs = sorted(
                                    [s for s in self.stations_by_slug.values() if s.get("is_favorite")],
                                    key=lambda x: int(x.get("favorite_order", 100)),
                                )
                                self.current_station = dict(favs[0] if favs else next(iter(self.stations_by_slug.values())))
                                self.active_stream_url = str(self.current_station.get("stream_url") or "")
                                self.track_artist = str(self.current_station.get("name") or "Nettradio")
                                self.track_title = str(self.current_station.get("subtitle") or "Spiller via AirPlay 2")
                if self.airplay_sender.has_local_sync_output():
                    self._active_engine_targets()
                with self._lock:
                    self._bump_rev_locked()
                return
            time.sleep(1.0)

    def _load_cached_schedules(self) -> None:
        if not self.cache_file.exists():
            return
        try:
            data = json.loads(self.cache_file.read_text(encoding="utf-8"))
            for st in data.get("stations", []):
                if isinstance(st, dict) and st.get("slug"):
                    self.stations_by_slug[str(st["slug"])] = st
            if isinstance(data.get("alarms"), list):
                self.alarms = data["alarms"]
        except (OSError, ValueError):
            pass

    def sync_catalog(
        self,
        stations: list[dict[str, Any]],
        alarms: list[dict[str, Any]],
        room_presets: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            self.stations_by_slug = {
                str(s["slug"]): s for s in stations if isinstance(s, dict) and s.get("slug")
            }
            self.alarms = [a for a in alarms if isinstance(a, dict)]
            if isinstance(room_presets, list):
                self.room_presets_cache = [p for p in room_presets if isinstance(p, dict)]
            favorites = sorted(
                [s for s in self.stations_by_slug.values() if s.get("is_favorite")],
                key=lambda x: int(x.get("favorite_order", 100)),
            )
            self.homekit.favorites = favorites[:8]
            fav_names = [str(s.get("name") or "") for s in favorites]
            scene_names = [str(p.get("name") or "") for p in self.room_presets_cache]
            try:
                self.cache_file.write_text(
                    json.dumps(
                        {"stations": stations, "alarms": alarms, "room_presets": self.room_presets_cache},
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
            except OSError:
                pass
        if hasattr(self, "mqtt"):
            self.mqtt.update_catalog_options(fav_names, scene_names)
        return {"ok": True, "stations_synced": len(self.stations_by_slug), "alarms_synced": len(self.alarms)}

    def _bump_rev_locked(self) -> None:
        self.state_rev += 1
        self._state_cond.notify_all()
        if hasattr(self, "_live_meta_event"):
            self._live_meta_event.set()
        if hasattr(self, "video"):
            self.video.notify_media_state_changed()

    def _hw_volume_step(self, delta: int) -> None:
        with self._lock:
            target = max(0, min(100, self.volume + delta))
        self.set_volume(volume=target, muted=False)

    def _hw_toggle_mute(self) -> None:
        with self._lock:
            next_mute = not self.muted
        self.set_volume(muted=next_mute)

    def _hw_toggle_play(self) -> None:
        with self._lock:
            is_playing = self.playing
            favs = sorted(
                [s for s in self.stations_by_slug.values() if s.get("is_favorite")],
                key=lambda x: int(x.get("favorite_order", 100)),
            )
        if is_playing:
            self.stop_all()
        elif favs:
            self.play_station(favs[0])

    def _hw_cycle_favorite(self, step: int) -> None:
        with self._lock:
            favs = sorted(
                [s for s in self.stations_by_slug.values() if s.get("is_favorite")],
                key=lambda x: int(x.get("favorite_order", 100)),
            )
            cur_slug = str((self.current_station or {}).get("slug") or "")
        if not favs:
            return
        slugs = [str(f["slug"]) for f in favs]
        if cur_slug in slugs:
            idx = (slugs.index(cur_slug) + step) % len(favs)
        else:
            idx = 0
        self.play_station(favs[idx])

    def _homekit_play_slug(self, slug: str) -> None:
        st = self.stations_by_slug.get(slug)
        if st:
            self.play_station(st)

    # --- HDMI-CEC TV-fjernkontroll inn + visuell kanalstripe ---
    def _load_cec_config(self) -> None:
        remote_enabled = True
        volume_sync = False
        if self._cec_cfg_file.is_file():
            try:
                raw = json.loads(self._cec_cfg_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    if "auto_wake" in raw:
                        self.backend.cec_auto_wake = bool(raw.get("auto_wake"))
                    if "remote_enabled" in raw:
                        remote_enabled = bool(raw.get("remote_enabled", True))
                    if "volume_sync" in raw:
                        volume_sync = bool(raw.get("volume_sync", False))
            except (OSError, ValueError):
                pass
        self.cec_remote.configure(enabled=remote_enabled, volume_sync=volume_sync)

    def _save_cec_config(self) -> None:
        st = self.cec_remote.status()
        payload = {
            "auto_wake": bool(self.backend.cec_auto_wake),
            "remote_enabled": bool(st.get("remote_enabled", True)),
            "volume_sync": bool(st.get("volume_sync", False)),
        }
        try:
            tmp = self._cec_cfg_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self._cec_cfg_file)
        except OSError:
            pass

    _TV_VIZ_MODES: tuple[tuple[str, str, str, str], ...] = (
        ("cover", "COVER", "Stort Albumcover", "Standard plateomslag"),
        ("vu", "VU", "Analog Stereo VU", "Tandberg / McIntosh"),
        ("spectrum", "24-RTA", "24-Bånds RTA", "Sanntids frekvens"),
        ("spectrum3d", "3D", "3D Spektrum Graf", "Isometrisk Waterfall"),
        ("lyrics", "TEKST", "Live Sangtekst", "Synkronisert tekst"),
    )

    @classmethod
    def _build_cec_tv_viz_items(cls, active_mode: str = "") -> list[dict[str, Any]]:
        cur = (active_mode or "cover").strip().lower()
        items: list[dict[str, Any]] = []
        for mode_id, badge, title, sub in cls._TV_VIZ_MODES:
            is_act = mode_id == cur
            items.append(
                {
                    "kind": "tv_viz_option",
                    "viz_mode": mode_id,
                    "badge": f"✓ {badge}" if is_act else badge,
                    "name": title,
                    "region": ("AKTIV PÅ TV · " + sub)[:24] if is_act else sub,
                }
            )
        return items

    def _resolve_audio_meter_target_sink(self) -> str:
        """Velger PipeWire-buss som bærer den faktiske hørbare lyden (inkludert OwnTone Master-synk)."""
        if getattr(self.backend, "_use_owntone_sync_bus", False):
            return "midio_owntone_out"
        with self._lock:
            use_loc = bool(self.using_local_backend)
            use_ap = bool(self.using_airplay_sender)
            bridge_on = bool(self.inbound_airplay_bridge_active)
            cur_src = str(self.source or "idle")
            is_muted = bool(self.muted)
            is_playing = bool(self.playing)
        if (
            is_playing
            and not use_loc
            and use_ap
            and not bridge_on
            and cur_src in {"radio", "podcast", "library", "nas", "alarm"}
            and self.airplay_sender.is_available()
            and self.airplay_sender.has_local_sync_output()
        ):
            # Aktiver lydløs PipeWire-tapping av OwnTone-utgangen når kun AirPlay 2-høyttalere spiller intern strøm
            if self.backend.set_owntone_sync_bus_active(True):
                sync_cfg = self.backend.get_audio_sync_config()
                self.airplay_sender.set_local_sync_output(
                    selected=True,
                    volume=(0 if is_muted else 100),
                    offset_ms=int(sync_cfg.get("owntone_offset_ms", 0)),
                )
                return "midio_owntone_out"
        return "midio_input_bus"

    def set_tv_now_playing_viz(self, mode: str, include_status: bool = True) -> dict[str, Any]:
        clean = (mode or "cover").strip().lower()
        if clean not in {"cover", "vu", "spectrum", "spectrum3d", "lyrics"}:
            return {"ok": False, "error": "Ugyldig TV-visningsmodus."}
        self.video.tv_widgets.configure({"now_playing_viz": clean})
        self._invalidate_aux_cache()
        with self._lock:
            playing_now = bool(self.playing)
            self._bump_rev_locked()

        def _apply_hud_async() -> None:
            is_live = clean in {"vu", "spectrum", "spectrum3d"}
            if playing_now and is_live:
                cap_sink = self._resolve_audio_meter_target_sink()
                self.audio_meter.set_playback_state(True, tv_viz_active=True, capture_target=cap_sink)
                snap = self.audio_meter.get_snapshot(mark_subscriber=False)
                if self.video.blit_live_visualizer_frame(snap):
                    return
            with self.video._lock:
                self.video._last_hud_signature = ""
            self.video._refresh_standby_hud_if_idle(force=True)

        threading.Thread(target=_apply_hud_async, name="tv-viz-switch", daemon=True).start()
        resp: dict[str, Any] = {"ok": True, "mode": clean}
        if include_status:
            resp["status"] = self.get_status()
        return resp

    def _tv_viz_render_loop(self) -> None:
        """Sanntids ~12 FPS oppdatering av Analog VU, 24-bånds RTA og 3D Spektrum direkte til /dev/fb0."""
        last_seq = -1
        last_mode = ""
        while not self._stop_event.is_set():
            with self._lock:
                playing_now = bool(self.playing)
                cur_src = str(self.source or "idle")
            if not playing_now or cur_src in {"video", "screencast", "webrtc", "miracast"}:
                last_seq = -1
                time.sleep(0.35)
                continue
            np_viz = self.video.tv_widgets.get_now_playing_viz()
            if np_viz not in {"vu", "spectrum", "spectrum3d"}:
                last_seq = -1
                last_mode = np_viz
                time.sleep(0.30)
                continue

            # Gi TV-fjernkontrollens meny-stripe førsteprioritet mens brukeren blar med fjernkontrollen
            if self.video.is_channel_strip_open():
                time.sleep(0.18)

            t0 = time.monotonic()
            try:
                cap_sink = self._resolve_audio_meter_target_sink()
                self.audio_meter.set_playback_state(True, tv_viz_active=True, capture_target=cap_sink)
                snap = self.audio_meter.get_snapshot(mark_subscriber=False)
                cur_seq = int(snap.get("seq", 0))
                if cur_seq != last_seq or np_viz != last_mode:
                    if self.video.blit_live_visualizer_frame(snap):
                        last_seq = cur_seq
                        last_mode = np_viz
            except Exception as exc:
                logger.debug("TV-viz 12fps feil: %s", exc)
            elapsed = time.monotonic() - t0
            time.sleep(max(0.025, 0.085 - elapsed))

    def _build_cec_room_items(self) -> list[dict[str, Any]]:
        """Bygger hurtigmeny for Rom-scener og enkelt-høyttalere på TV-skjermen fra varm RAM-cache (0 ms I/O)."""
        with self._lock:
            scenes = list(self.room_presets_cache)
            speakers = list(self._cec_rooms_cache)
        items: list[dict[str, Any]] = []
        for sc in scenes[:6]:
            sp_list = sc.get("speakers_json") if isinstance(sc.get("speakers_json"), list) else []
            items.append(
                {
                    "kind": "cec_room_scene",
                    "badge": "SCENE",
                    "name": str(sc.get("name") or "Rom-scene")[:26],
                    "region": f"Aktiver scene ({len(sp_list)} rom)"[:24],
                    "speakers_json": sp_list,
                }
            )
        items.append(
            {
                "kind": "cec_room_scene",
                "badge": "SCENE",
                "name": "Kun TV (HDMI)",
                "region": "Slå av andre rom",
                "speakers_json": [{"id": "local_hdmi", "name": "TV (HDMI)", "type": "HDMI TV", "volume": 55}],
            }
        )
        for sp in speakers:
            sid = str(sp.get("id") or "")
            if not sid:
                continue
            sel = bool(sp.get("selected"))
            vol = max(0, min(100, int(sp.get("volume", 50))))
            sp_type = str(sp.get("type") or "Rom")
            items.append(
                {
                    "kind": "cec_speaker",
                    "speaker_id": sid,
                    "selected": sel,
                    "volume": vol,
                    "badge": "✓ PÅ" if sel else "AV",
                    "name": str(sp.get("name") or sid)[:26],
                    "region": f"{'AKTIV' if sel else 'AV'} · {vol}% · {sp_type}"[:24],
                }
            )
        return items

    def _open_cec_rooms_strip(self, selected_idx: int = 0) -> None:
        r_items = self._build_cec_room_items()
        if not r_items:
            def _warm_and_open() -> None:
                self.list_all_speakers()
                ri = self._build_cec_room_items()
                if ri:
                    self._cec_strip_mode = "rooms"
                    self._cec_strip_index = 0
                    self.video.show_channel_strip(
                        ri,
                        0,
                        duration_sec=7.0,
                        hint="ROM & HØYTTALERE · OK SLÅR AV/PÅ  ·  CH+/CH− ROMVOLUM  ·  PIL NED TILBAKE",
                    )
            threading.Thread(target=_warm_and_open, name="cec-rooms-warm", daemon=True).start()
            return
        idx = max(0, min(len(r_items) - 1, int(selected_idx)))
        self._cec_strip_mode = "rooms"
        self._cec_strip_index = idx
        self.video.show_channel_strip(
            r_items,
            idx,
            duration_sec=7.0,
            hint="ROM & HØYTTALERE · OK SLÅR AV/PÅ  ·  CH+/CH− ROMVOLUM  ·  PIL NED TILBAKE",
        )

    def _ordered_cec_channels(self) -> list[dict[str, Any]]:
        with self._lock:
            all_stations = list(self.stations_by_slug.values())
            active_rooms_cnt = sum(1 for s in self._cec_rooms_cache if s.get("selected"))
        favs = sorted(
            [s for s in all_stations if s.get("is_favorite")],
            key=lambda x: int(x.get("favorite_order", 100)),
        )
        base = favs if favs else sorted(
            all_stations,
            key=lambda x: (int(x.get("favorite_order", 999)), str(x.get("name") or "")),
        )[:12]
        rooms_card = {
            "kind": "tv_rooms_picker",
            "slug": "__tv_rooms__",
            "badge": "ROM",
            "name": "Rom & Høyttalere",
            "region": (f"{active_rooms_cnt} aktive rom" if active_rooms_cnt > 0 else "Velg rom og scener")[:22],
        }
        cur_viz = self.video.tv_widgets.get_now_playing_viz()
        viz_lbl = next((m[2] for m in self._TV_VIZ_MODES if m[0] == cur_viz), "Albumcover")
        viz_card = {
            "kind": "tv_viz_picker",
            "slug": "__tv_viz__",
            "badge": "3D/VU",
            "name": "TV-Visning (VU / RTA / 3D)",
            "region": f"Aktiv: {viz_lbl}"[:22],
        }
        disc = self.usb_cd.get_current_disc()
        if disc:
            tr_cnt = len(disc.get("tracks") or [])
            cd_card = {
                "kind": "cd_source",
                "slug": "__usb_cd__",
                "badge": "CD",
                "name": str(disc.get("album") or "USB CD-Spiller"),
                "region": f"{disc.get('artist') or 'Lyd-CD'} ({tr_cnt} spor)"[:22],
            }
            return [cd_card] + base + [rooms_card, viz_card]
        return base + [rooms_card, viz_card]

    def _build_cec_cd_track_items(self, disc: dict[str, Any]) -> list[dict[str, Any]]:
        tracks = list(disc.get("tracks") or [])
        total = max(1, len(tracks))
        items: list[dict[str, Any]] = []
        with self._lock:
            cd_now = bool(self.playing and self.source == "cd")
        if not cd_now:
            res_info = self.usb_cd.get_disc_resume(str(disc.get("discid") or ""))
            if res_info and int(res_info.get("track_num") or 0) >= 1:
                rt = int(res_info["track_num"])
                items.append(
                    {
                        "kind": "cd_resume",
                        "track_num": rt,
                        "offset_sec": float(res_info.get("offset_sec") or 0.0),
                        "badge": "▶ FORTSETT",
                        "name": f"Spor {rt}: {res_info.get('title') or f'Spor {rt:02d}'}"[:28],
                        "region": f"Fortsett fra {res_info.get('mmss') or '00:00'}",
                    }
                )
        for idx, tr in enumerate(tracks):
            t_no = int(tr.get("num") or (idx + 1))
            dur = max(0, int(tr.get("duration_sec") or 0))
            mm, ss = dur // 60, dur % 60
            items.append(
                {
                    "kind": "cd_track",
                    "track_num": t_no,
                    "badge": str(t_no),
                    "name": str(tr.get("title") or f"Spor {t_no:02d}"),
                    "region": f"SPOR {t_no:02d}/{total} · {mm}:{ss:02d}",
                }
            )
        shuf_on = bool(getattr(self.usb_cd, "_shuffle", False))
        rep_mode = str(getattr(self.usb_cd, "_repeat", "off") or "off")
        rep_labels = {"off": "Av", "one": "Gjenta spor", "all": "Gjenta plate"}
        items.append(
            {
                "kind": "cd_toggle_shuffle",
                "badge": "✓ SHUFFLE" if shuf_on else "SHUFFLE",
                "name": "Tilfeldig rekkefølge: " + ("PÅ" if shuf_on else "AV"),
                "region": "Trykk OK for å veksle",
            }
        )
        items.append(
            {
                "kind": "cd_cycle_repeat",
                "badge": "✓ REPEAT" if rep_mode != "off" else "REPEAT",
                "name": f"Gjenta: {rep_labels.get(rep_mode, 'Av')}",
                "region": "Trykk OK (Av / Spor / Plate)",
            }
        )
        return items

    def _current_cd_track_idx_and_pos(self, disc: dict[str, Any]) -> tuple[int, float]:
        tracks = list(disc.get("tracks") or [])
        if not tracks:
            return 0, 0.0
        prog = self.usb_cd.get_playback_progress()
        if prog is not None:
            return max(0, min(len(tracks) - 1, int(prog[0]))), max(0.0, float(prog[1]))
        paused = self._paused_cd_state
        if paused and paused.get("discid") == disc.get("discid"):
            p_no = int(paused.get("track_num") or 1)
            for idx, tr in enumerate(tracks):
                if int(tr.get("num") or (idx + 1)) == p_no:
                    return idx, max(0.0, float(paused.get("offset_sec") or 0.0))
        return 0, 0.0

    def _cancel_cec_num_timer(self) -> None:
        t = self._cec_num_timer
        self._cec_num_timer = None
        if t is not None:
            t.cancel()

    def _cancel_cec_cd_play_timer(self) -> None:
        t = self._cec_cd_play_timer
        self._cec_cd_play_timer = None
        if t is not None:
            t.cancel()

    def _schedule_cec_cd_play(self, track_num: int, delay_sec: float = 0.0, start_offset_sec: float = 0.0) -> None:
        """Starter CD-spor asynkront (og slår sammen raske Next/CH±-trykk) slik at CEC-tråden aldri blokkeres."""
        self._cancel_cec_cd_play_timer()
        t_no = max(1, int(track_num))
        off_f = max(0.0, float(start_offset_sec))
        if delay_sec <= 0.0:
            threading.Thread(
                target=self.play_cd_disc,
                kwargs={"track_num": t_no, "start_offset_sec": off_f},
                name="cec-cd-play",
                daemon=True,
            ).start()
            return

        def _fire() -> None:
            self._cec_cd_play_timer = None
            self.play_cd_disc(track_num=t_no, start_offset_sec=off_f)

        tmr = threading.Timer(delay_sec, _fire)
        tmr.daemon = True
        self._cec_cd_play_timer = tmr
        tmr.start()

    def _commit_cec_cd_number(self) -> None:
        self._cancel_cec_num_timer()
        raw = self._cec_num_buf
        self._cec_num_buf = ""
        if not raw or not raw.isdigit():
            return
        want_no = int(raw)
        disc = self.usb_cd.get_current_disc()
        if not disc or want_no < 1:
            return
        items = [it for it in self._build_cec_cd_track_items(disc) if it.get("kind") == "cd_track"]
        if not items:
            return
        idx = max(0, min(len(items) - 1, want_no - 1))
        t_no = int(items[idx]["track_num"])
        self._cec_strip_mode = "cd_tracks"
        self._cec_strip_index = idx
        self.video.show_channel_strip(
            items,
            idx,
            duration_sec=4.0,
            hint=f"CD DIREKTEVALG · SPOR {t_no}/{len(items)}",
        )
        self._schedule_cec_cd_play(t_no, delay_sec=0.0)

    def _cec_step_cd_track(self, step: int, restart_threshold_sec: float = 0.0) -> bool:
        disc = self.usb_cd.get_current_disc()
        if not disc:
            return False
        all_items = self._build_cec_cd_track_items(disc)
        items = [it for it in all_items if it.get("kind") == "cd_track"]
        if not items:
            return False
        shuf_on = bool(self.usb_cd.status().get("shuffle"))
        if self._cec_cd_play_timer is not None and self._cec_strip_mode == "cd_tracks":
            target_idx = (self._cec_strip_index + step) % len(items)
        else:
            cur_idx, rel_pos = self._current_cd_track_idx_and_pos(disc)
            if step < 0 and restart_threshold_sec > 0.0 and rel_pos >= restart_threshold_sec:
                target_idx = cur_idx
            elif shuf_on and step > 0 and len(items) > 1:
                cands = [i for i in range(len(items)) if i != cur_idx]
                target_idx = random.choice(cands)
            else:
                target_idx = (cur_idx + step) % len(items)
        t_no = int(items[target_idx]["track_num"])
        self._cec_strip_mode = "cd_tracks"
        self._cec_strip_index = target_idx
        self.video.show_channel_strip(
            items,
            target_idx,
            duration_sec=4.0,
            hint=f"CD-SPOR {t_no}/{len(items)}  ·  PIL VENSTRE/HØYRE FOR SPORLISTE  ·  PIL OPP FOR RADIO",
        )
        self._schedule_cec_cd_play(t_no, delay_sec=0.22)
        return True

    def _cec_toggle_play_pause_async(self) -> None:
        threading.Thread(target=self._cec_toggle_play_pause, name="cec-play-pause", daemon=True).start()

    def _cec_toggle_play_pause(self) -> None:
        with self._lock:
            src = self.source
            is_playing = self.playing
            cur_st = dict(self.current_station) if isinstance(self.current_station, dict) else None
        if src in {"video", "webrtc", "screencast"} and is_playing:
            self.video.toggle_pause()
            with self._lock:
                self._bump_rev_locked()
            return
        disc = self.usb_cd.get_current_disc()
        if src == "cd" and is_playing:
            if disc:
                c_idx, rel_pos = self._current_cd_track_idx_and_pos(disc)
                tracks = list(disc.get("tracks") or [])
                t_no = int(tracks[c_idx].get("num") or (c_idx + 1)) if tracks else 1
                self._paused_cd_state = {
                    "discid": disc.get("discid"),
                    "track_num": t_no,
                    "offset_sec": rel_pos,
                }
                mm, ss = int(rel_pos) // 60, int(rel_pos) % 60
                items = self._build_cec_cd_track_items(disc)
                self.stop_all()
                if items:
                    self._cec_strip_mode = "cd_tracks"
                    self._cec_strip_index = c_idx
                    self.video.show_channel_strip(
                        items,
                        c_idx,
                        duration_sec=4.5,
                        hint=f"CD PAUSET ({mm}:{ss:02d})  ·  TRYKK OK ELLER PLAY FOR Å FORTSETTE",
                    )
                return
            self.stop_all()
            return
        if is_playing:
            self.stop_all()
        elif disc and self._paused_cd_state and self._paused_cd_state.get("discid") == disc.get("discid"):
            st = dict(self._paused_cd_state)
            self.play_cd_disc(track_num=int(st.get("track_num") or 1), start_offset_sec=float(st.get("offset_sec") or 0.0))
        elif cur_st and cur_st.get("stream_url"):
            self.play_station(cur_st)
        elif disc:
            self.play_cd_disc(track_num=1)
        else:
            chans = self._ordered_cec_channels()
            radio_chans = [c for c in chans if c.get("kind") != "cd_source"]
            if radio_chans:
                self.play_station(radio_chans[0])

    TV_STREAMING_SERVICES: dict[str, dict[str, str]] = {
        "nrk_tv": {
            "id": "nrk_tv",
            "name": "NRK TV",
            "url": "https://tv.nrk.no/",
        },
        "netflix": {
            "id": "netflix",
            "name": "Netflix",
            "url": "https://www.netflix.com/",
        },
        "prime_video": {
            "id": "prime_video",
            "name": "Prime Video",
            "url": "https://www.primevideo.com/",
        },
        "disney_plus": {
            "id": "disney_plus",
            "name": "Disney+",
            "url": "https://www.disneyplus.com/",
        },
        "apple_tv": {
            "id": "apple_tv",
            "name": "Apple TV+",
            "url": "https://tv.apple.com/no",
        },
    }

    _ALLOWED_STREAMING_INPUT_KEYS: set[str] = {
        "Enter",
        "Escape",
        "Space",
        "Backspace",
        "Tab",
        "ArrowUp",
        "ArrowDown",
        "ArrowLeft",
        "ArrowRight",
        "KeyF",
        "KeyM",
        "BrowserBack",
    }

    def _push_tv_remote_event(self, key: str, source: str = "cec") -> int:
        clean_k = str(key or "").strip().lower()[:32]
        if not clean_k:
            return 0
        with self._tv_remote_cond:
            self._tv_remote_seq += 1
            seq = self._tv_remote_seq
            self._tv_remote_events.append(
                {
                    "seq": seq,
                    "type": "key",
                    "key": clean_k,
                    "source": source,
                    "ts": round(time.time(), 3),
                }
            )
            self._tv_remote_cond.notify_all()
        return seq

    def _push_tv_browser_cmd(self, action: str, payload: dict[str, Any] | None = None) -> int:
        clean_act = str(action or "").strip().lower()[:32]
        if not clean_act:
            return 0
        with self._tv_remote_cond:
            self._tv_remote_seq += 1
            seq = self._tv_remote_seq
            self._tv_remote_events.append(
                {
                    "seq": seq,
                    "type": "browser_cmd",
                    "action": clean_act,
                    "payload": dict(payload or {}),
                    "ts": round(time.time(), 3),
                }
            )
            self._tv_remote_cond.notify_all()
        return seq

    def _load_tv_streaming_state(self) -> dict[str, Any] | None:
        if not self._tv_streaming_state_file.is_file():
            return None
        try:
            raw = json.loads(self._tv_streaming_state_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                svc_id = str(raw.get("service") or "").strip().lower()
                svc = self.TV_STREAMING_SERVICES.get(svc_id)
                if svc:
                    t_mode = str(raw.get("tv_audio_mode") or "hdmi").strip().lower()
                    if t_mode not in {"hdmi", "multiroom"}:
                        t_mode = "hdmi"
                    return {
                        "service": svc["id"],
                        "name": svc["name"],
                        "url": svc["url"],
                        "started_at": int(raw.get("started_at") or int(time.time())),
                        "cinema_lights": bool(raw.get("cinema_lights", False)),
                        "cinema_fx": bool(raw.get("cinema_fx", False)),
                        "tv_audio_mode": t_mode,
                    }
        except (OSError, ValueError, TypeError):
            pass
        return None

    def _save_tv_streaming_state(self, state: dict[str, Any] | None) -> None:
        try:
            if state is None:
                if self._tv_streaming_state_file.exists():
                    self._tv_streaming_state_file.unlink()
            else:
                self._tv_streaming_state_file.parent.mkdir(parents=True, exist_ok=True)
                self._tv_streaming_state_file.write_text(
                    json.dumps(state, ensure_ascii=False),
                    encoding="utf-8",
                )
        except OSError:
            pass

    def _apply_tv_streaming_cinema_lights(self) -> None:
        with self._lock:
            ts = dict(self._active_tv_streaming) if isinstance(self._active_tv_streaming, dict) else None
        if not ts:
            if self._active_tv_movie is None:
                self.atmosphere.set_cinema_override(False)
            return
        m_cfg = self.movies.get_config()
        c_on = bool(ts.get("cinema_lights", False))
        fx_on = bool(ts.get("cinema_fx", False))
        if not c_on and not fx_on:
            self.atmosphere.set_cinema_override(False)
            return
        bri = int(m_cfg.get("cinema_brightness_pct", 18) if c_on else 35)
        fx_int = int(m_cfg.get("cinema_fx_intensity_pct", 85))
        self.atmosphere.set_cinema_override(
            True,
            bri_pct=bri,
            fx_enabled=fx_on,
            fx_intensity_pct=fx_int,
            paused=False,
        )
        self._sync_audio_meter_tap()

    def _sync_tv_streaming_lipsync_file(self) -> int:
        """Oppdaterer /run/midio/tv_streaming_audio_delay_usec for Chromiums PulseAudio leppesynk-modul mot AirPlay 2."""
        with self._lock:
            is_stream_mr = bool(
                isinstance(self._active_tv_streaming, dict)
                and self._active_tv_streaming.get("tv_audio_mode") == "multiroom"
                and self.inbound_airplay_bridge_active
            )
        if is_stream_mr:
            raw_sec = abs(float(self.movies.get_config().get("airplay_lipsync_delay_sec", -2.20)))
            delay_usec = int(round(max(0.0, min(5.0, raw_sec)) * 1_000_000))
        else:
            delay_usec = 0

        target = self.run_dir / "tv_streaming_audio_delay_usec"
        prev = getattr(self, "_last_streaming_delay_usec", None)
        if prev == delay_usec and target.is_file():
            return delay_usec
        try:
            self.run_dir.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(".tmp")
            tmp.write_text(f"{delay_usec}\n", encoding="utf-8")
            os.chmod(tmp, 0o644)
            tmp.replace(target)
            self._last_streaming_delay_usec = delay_usec
        except OSError:
            pass
        return delay_usec

    _ALLOWED_WAYLAND_WTYPE_KEYS: set[str] = {
        "Escape",
        "Return",
        "Tab",
        "Up",
        "Down",
        "Left",
        "Right",
    }

    def _is_tv_webauthn_modal_active(self) -> bool:
        with self._lock:
            return time.monotonic() < float(self._tv_webauthn_active_until_mono or 0.0)

    def _send_wayland_key_to_tv_kiosk(self, wtype_key: str) -> bool:
        """Sender ekte Wayland virtuelt tastetrykk (wtype) til Chromiums innebygde C++ FIDO2 Passkey-dialog på TV-en."""
        if wtype_key not in self._ALLOWED_WAYLAND_WTYPE_KEYS:
            return False
        if self.backend.is_simulator:
            self._sim_last_wayland_keys.append(wtype_key)
            return True
        wtype_bin = shutil.which("wtype")
        if not wtype_bin:
            return False
        xdg_dir = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
        if not xdg_dir.is_dir():
            return False
        w_sock_name = ""
        if (xdg_dir / "wayland-0").exists():
            w_sock_name = "wayland-0"
        else:
            try:
                for p in sorted(xdg_dir.glob("wayland-*")):
                    if not p.name.endswith(".lock"):
                        w_sock_name = p.name
                        break
            except OSError:
                return False
        if not w_sock_name:
            return False
        env = dict(os.environ)
        env["XDG_RUNTIME_DIR"] = str(xdg_dir)
        env["WAYLAND_DISPLAY"] = w_sock_name
        try:
            res = subprocess.run(
                [wtype_bin, "-k", wtype_key],
                env=env,
                capture_output=True,
                timeout=1.5,
                check=False,
            )
            return res.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    @staticmethod
    def _sanitize_https_domain(candidate: str) -> str:
        raw = str(candidate or "").strip().lower()
        if not raw:
            return ""
        if "://" in raw:
            raw = raw.split("://", 1)[1]
        raw = raw.split("/", 1)[0].strip()
        if raw.startswith("["):
            return ""
        if ":" in raw:
            raw = raw.split(":", 1)[0].strip()
        raw = raw.strip(".")
        if not raw or len(raw) > 253:
            return ""
        try:
            ipaddress.ip_address(raw)
            return ""
        except ValueError:
            pass
        if raw == "localhost" or raw.endswith((".localhost", ".local", ".invalid", ".example")):
            return ""
        if not re.match(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$", raw):
            return ""
        return raw

    @classmethod
    def _extract_tls_domain_from_openssl_text(cls, cert_text: str) -> str:
        txt = str(cert_text or "")
        for m in re.finditer(r"DNS:([^\s,]+)", txt):
            cand = m.group(1).strip()
            if cand.startswith("*."):
                continue
            clean = cls._sanitize_https_domain(cand)
            if clean:
                return clean
        for m in re.finditer(r"CN\s*=\s*([^\s,/\r\n]+)", txt):
            cand = m.group(1).strip()
            if cand.startswith("*."):
                continue
            clean = cls._sanitize_https_domain(cand)
            if clean:
                return clean
        return ""

    def _detect_local_tls_domain(self) -> str:
        for env_k in ("MIDIO_PUBLIC_DOMAIN", "MIDIO_TLS_DOMAIN"):
            env_dom = self._sanitize_https_domain(os.environ.get(env_k, ""))
            if env_dom:
                return env_dom
        with self._lock:
            if self._learned_https_domain:
                return self._learned_https_domain
            now_m = time.monotonic()
            if now_m < self._cached_tls_domain_exp_mono:
                return self._cached_tls_domain
        if self.backend.is_simulator:
            return ""

        detected = ""
        openssl_bin = shutil.which("openssl")
        if openssl_bin:
            try:
                ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                ssl_ctx.check_hostname = False
                ssl_ctx.verify_mode = ssl.CERT_NONE
                with socket.create_connection(("127.0.0.1", 443), timeout=0.30) as raw_sock:
                    with ssl_ctx.wrap_socket(raw_sock) as tls_sock:
                        der_bytes = tls_sock.getpeercert(binary_form=True)
                if der_bytes:
                    res = subprocess.run(
                        [openssl_bin, "x509", "-inform", "DER", "-noout", "-ext", "subjectAltName", "-subject"],
                        input=der_bytes,
                        capture_output=True,
                        timeout=1.2,
                        check=False,
                    )
                    if res.returncode == 0 and res.stdout:
                        detected = self._extract_tls_domain_from_openssl_text(res.stdout.decode("utf-8", "ignore"))
            except (OSError, ssl.SSLError, subprocess.SubprocessError):
                detected = ""

        with self._lock:
            self._cached_tls_domain = detected
            self._cached_tls_domain_exp_mono = time.monotonic() + 300.0
        return detected

    def _ensure_tv_device_login_code_locked(self, *, rotate: bool = False) -> str:
        now_m = time.monotonic()
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        if rotate or not self._tv_device_login_code or now_m >= self._tv_device_login_exp_mono:
            self._tv_device_login_code = "".join(secrets.choice(alphabet) for _ in range(6))
            self._tv_device_login_exp_mono = now_m + 1800.0
        return self._tv_device_login_code

    @staticmethod
    def _detect_primary_lan_ip() -> str:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("192.168.1.1", 80))
                ip = str(s.getsockname()[0] or "").strip()
                if ip and not ip.startswith("127."):
                    return ip
        except OSError:
            pass
        return ""

    def _build_tv_streaming_media_snapshot(self) -> dict[str, Any]:
        dsp_st = self.backend.get_dsp_status()
        dsp_prof = str(dsp_st.get("profile") or "flat").strip().lower()
        speakers = self.list_all_speakers()
        sync_cfg = self.backend.get_audio_sync_config()
        lan_ip = self._detect_primary_lan_ip()
        raw_host = socket.gethostname().split(".")[0].strip() or "midio"
        mdns_host = f"{raw_host}.local"
        tls_domain = self._detect_local_tls_domain()
        with self._lock:
            ts = dict(self._active_tv_streaming) if isinstance(self._active_tv_streaming, dict) else None
            m_cfg = self.movies.get_config()
            c_lights = bool(ts.get("cinema_lights")) if ts else bool(m_cfg.get("cinema_lights_enabled", False))
            c_fx = bool(ts.get("cinema_fx")) if ts else bool(m_cfg.get("cinema_fx_enabled", False))
            a_mode = str(ts.get("tv_audio_mode") or "hdmi") if ts else "hdmi"
            vol = int(self.volume)
            muted = bool(self.muted)
            bridge_on = bool(self.inbound_airplay_bridge_active)
            lipsync_sec = round(abs(float(m_cfg.get("airplay_lipsync_delay_sec", -2.20))), 2)
            dev_code = self._ensure_tv_device_login_code_locked()
            webauthn_act = time.monotonic() < float(self._tv_webauthn_active_until_mono or 0.0)
        if tls_domain:
            login_url = f"https://{tls_domain}/?tv_login={dev_code}"
            login_host = tls_domain
        else:
            qr_host = lan_ip or mdns_host
            login_url = f"http://{qr_host}/?tv_login={dev_code}"
            login_host = mdns_host
        return {
            "ok": True,
            "tv_streaming": ts,
            "device_login_code": dev_code,
            "device_login_url": login_url,
            "device_login_host": login_host,
            "device_login_tls_domain": tls_domain,
            "device_login_ip": lan_ip,
            "webauthn_active": webauthn_act,
            "volume": vol,
            "muted": muted,
            "dsp_profile": dsp_prof,
            "dsp_label": self._dsp_profile_short_label(dsp_prof),
            "dsp_profiles": [{"id": pid, "label": lbl} for pid, lbl in self._CINEMA_DSP_PROFILES],
            "cinema_lights": c_lights,
            "cinema_fx": c_fx,
            "tv_audio_mode": a_mode,
            "multiroom_bridge_active": bridge_on,
            "lipsync_delay_sec": lipsync_sec,
            "airplay_trim_ms": int(sync_cfg.get("airplay_trim_ms", 0)),
            "speakers": [
                {
                    "id": str(sp.get("id") or ""),
                    "name": str(sp.get("name") or "Høyttaler"),
                    "type": str(sp.get("type") or ""),
                    "selected": bool(sp.get("selected")),
                    "volume": int(sp.get("volume", 60)),
                }
                for sp in speakers
            ],
        }

    def _clear_active_tv_streaming_locked(self, send_home_cmd: bool = True) -> None:
        if self._active_tv_streaming is None:
            return
        was_multiroom = self._active_tv_streaming.get("tv_audio_mode") == "multiroom" or bool(self.inbound_airplay_bridge_active)
        self._active_tv_streaming = None
        self._save_tv_streaming_state(None)
        if self._active_tv_movie is None:
            self.atmosphere.set_cinema_override(False)
        snap = self._pre_streaming_vol_snap
        self._pre_streaming_vol_snap = None
        cur_vol, cur_muted = int(self.volume), bool(self.muted)
        prev_hdmi_restore: int | None = None
        if snap is not None:
            prev_master, prev_hdmi = snap
            self.volume = max(0, min(100, int(prev_master)))
            if not self.sleep_fade_active:
                self.pre_fade_volume = self.volume
            cur_vol = int(self.volume)
            prev_hdmi_restore = max(0, min(100, int(prev_hdmi)))
        if was_multiroom and not self.playing:
            self.inbound_airplay_bridge_active = False
            self.using_airplay_sender = False

        def _restore_stream_hw() -> None:
            self._sync_tv_streaming_lipsync_file()
            if was_multiroom and not self.playing:
                self.backend.stop_inbound_pipe_feeder()
                self.airplay_sender.stop()
            if prev_hdmi_restore is not None and not self.backend.has_selected_bluetooth_speakers():
                self.backend.set_hdmi_speaker_state(volume=prev_hdmi_restore)
            self._active_engine_targets()
            self._apply_live_volume_targets(cur_vol, cur_muted, persist_speakers=False)
            self._sync_tv_streaming_lipsync_file()

        threading.Thread(target=_restore_stream_hw, name="stream-vol-restore", daemon=True).start()
        if send_home_cmd:
            self._push_tv_browser_cmd("home", {})

    def control_tv_streaming(self, req: dict[str, Any]) -> dict[str, Any]:
        action = str(req.get("action") or "").strip().lower()
        if action == "open":
            service_id = str(req.get("service") or "").strip().lower()
            svc = self.TV_STREAMING_SERVICES.get(service_id)
            if not svc:
                return {"ok": False, "error": "Ugyldig strømmetjeneste."}

            with self._lock:
                need_stop = bool(self.playing) or (self._active_tv_movie is not None)
            if need_stop or bool(self.atmosphere.soundscape.status().get("active")):
                self.stop_all()

            if self.video.get_tv_ui_mode() != "webapp":
                self.video.set_tv_ui_mode("webapp")

            has_bt_sp = self.backend.has_selected_bluetooth_speakers()
            hdmi_vol_fn = getattr(self.backend, "get_hdmi_volume", None)
            cur_hdmi_vol = int(hdmi_vol_fn()) if callable(hdmi_vol_fn) else int(self.volume)
            m_cfg = self.movies.get_config()
            cine_vol = max(15, min(100, int(m_cfg.get("cinema_volume_pct", 85))))
            if not has_bt_sp:
                self.backend.set_hdmi_speaker_state(selected=True, volume=cine_vol)

            with self._lock:
                prev_stream = dict(self._active_tv_streaming) if isinstance(self._active_tv_streaming, dict) else None
                if not has_bt_sp:
                    if self._pre_streaming_vol_snap is None:
                        self._pre_streaming_vol_snap = (int(self.volume), cur_hdmi_vol)
                    self.volume = cine_vol
                    if not self.sleep_fade_active:
                        self.pre_fade_volume = cine_vol
                self.muted = False
                vol = int(self.volume)
                c_lights = bool(prev_stream["cinema_lights"]) if prev_stream and "cinema_lights" in prev_stream else bool(m_cfg.get("cinema_lights_enabled", False))
                c_fx = bool(prev_stream["cinema_fx"]) if prev_stream and "cinema_fx" in prev_stream else bool(m_cfg.get("cinema_fx_enabled", False))
                a_mode = str(prev_stream.get("tv_audio_mode") or "hdmi") if prev_stream else "hdmi"
                if a_mode not in {"hdmi", "multiroom"}:
                    a_mode = "hdmi"
                self._active_tv_streaming = {
                    "service": svc["id"],
                    "name": svc["name"],
                    "url": svc["url"],
                    "started_at": int(time.time()),
                    "cinema_lights": c_lights,
                    "cinema_fx": c_fx,
                    "tv_audio_mode": a_mode,
                }
                self._tv_webauthn_active_until_mono = 0.0
                stream_snap = dict(self._active_tv_streaming)
                self._save_tv_streaming_state(stream_snap)
                self._last_user_activity_mono = time.monotonic()
                self._cec_auto_standby_sent = False
                self._bump_rev_locked()

            # Aktiver ev. kinolys/eksplosjonsmodus og rut PipeWire (direkte HDMI 0 ms eller synkron AirPlay 2 + BT + TV)
            self._apply_tv_streaming_cinema_lights()
            self._active_engine_targets()
            self.backend.set_master_volume(vol, False)
            if stream_snap.get("tv_audio_mode") == "multiroom":
                threading.Thread(target=self._reconcile_live_output_engines, name="stream-open-multiroom", daemon=True).start()
            threading.Thread(
                target=self.cec_remote.claim_active_source,
                kwargs={"wake_tv": True},
                name="cec-stream-wake",
                daemon=True,
            ).start()
            seq = self._push_tv_browser_cmd(
                "navigate",
                {"service": svc["id"], "name": svc["name"], "url": svc["url"]},
            )
            return {
                "ok": True,
                "seq": seq,
                "tv_streaming": stream_snap,
                "status": self.get_status(),
            }

        if action == "home":
            with self._lock:
                self._tv_webauthn_active_until_mono = 0.0
                self._clear_active_tv_streaming_locked(send_home_cmd=False)
                self._last_user_activity_mono = time.monotonic()
                self._bump_rev_locked()
            self._sync_tv_streaming_lipsync_file()
            seq = self._push_tv_browser_cmd("home", {})
            return {
                "ok": True,
                "seq": seq,
                "tv_streaming": None,
                "status": self.get_status(),
            }

        if action == "input":
            kind = str(req.get("kind") or "").strip().lower()
            payload_out: dict[str, Any] = {"kind": kind}
            if kind == "move":
                try:
                    dx = max(-640, min(640, int(round(float(req.get("dx") or 0)))))
                    dy = max(-640, min(640, int(round(float(req.get("dy") or 0)))))
                except (TypeError, ValueError):
                    return {"ok": False, "error": "Ugyldige pekerkoordinater."}
                payload_out["dx"] = dx
                payload_out["dy"] = dy
            elif kind == "click":
                pass
            elif kind == "scroll":
                try:
                    dy = max(-1400, min(1400, int(round(float(req.get("dy") or 0)))))
                except (TypeError, ValueError):
                    return {"ok": False, "error": "Ugyldig rulleverdi."}
                payload_out["dy"] = dy
            elif kind == "key":
                k_name = str(req.get("key") or "").strip()
                if k_name not in self._ALLOWED_STREAMING_INPUT_KEYS:
                    return {"ok": False, "error": "Ugyldig tastekommando."}
                if self._is_tv_webauthn_modal_active():
                    input_wtype_map = {
                        "Escape": "Escape",
                        "BrowserBack": "Escape",
                        "Enter": "Return",
                        "Tab": "Tab",
                        "ArrowUp": "Up",
                        "ArrowDown": "Down",
                        "ArrowLeft": "Left",
                        "ArrowRight": "Right",
                    }
                    if k_name in input_wtype_map:
                        if k_name in {"Escape", "BrowserBack"}:
                            with self._lock:
                                self._tv_webauthn_active_until_mono = 0.0
                        ok_w = self._send_wayland_key_to_tv_kiosk(input_wtype_map[k_name])
                        self._last_user_activity_mono = time.monotonic()
                        self._cec_auto_standby_sent = False
                        return {
                            "ok": True,
                            "seq": self._tv_remote_seq,
                            "wayland_key": input_wtype_map[k_name],
                            "delivered": ok_w,
                        }
                payload_out["key"] = k_name
            elif kind == "text":
                raw_txt = str(req.get("text") or "")
                if not raw_txt or len(raw_txt) > 256:
                    return {"ok": False, "error": "Tekst må være mellom 1 og 256 tegn."}
                if any(ord(ch) < 32 and ch not in ("\t",) for ch in raw_txt):
                    return {"ok": False, "error": "Teksten inneholder ugyldige kontrolltegn."}
                payload_out["text"] = raw_txt
                payload_out["submit"] = bool(req.get("submit", False))
            else:
                return {"ok": False, "error": "Ugyldig inndatatype."}

            self._last_user_activity_mono = time.monotonic()
            self._cec_auto_standby_sent = False
            seq = self._push_tv_browser_cmd("input", payload_out)
            return {"ok": True, "seq": seq}

        if action == "device_login":
            raw_code = re.sub(r"[^A-Za-z0-9]", "", str(req.get("code") or "")).upper()
            with self._lock:
                expected_code = self._ensure_tv_device_login_code_locked()
            if not raw_code or not secrets.compare_digest(raw_code, expected_code):
                return {
                    "ok": False,
                    "error": "Ugyldig eller utløpt enhetskode. Åpne QR-koden på TV-en på nytt (Grønn tast).",
                }
            username = str(req.get("username") or "").strip()[:160]
            password = str(req.get("password") or "")[:160]
            otp = re.sub(r"\s+", "", str(req.get("otp") or ""))[:24]
            login_mode = str(req.get("login_mode") or "credentials").strip().lower()[:24]
            if login_mode not in {"credentials", "otp", "passkey"}:
                login_mode = "credentials"
            if login_mode == "credentials" and not username and not password and not otp:
                return {"ok": False, "error": "Skriv inn e-post/brukernavn, passord eller engangskode."}
            if login_mode == "otp" and not otp:
                return {"ok": False, "error": "Skriv inn engangskoden (2FA)."}
            for val_chk in (username, password, otp):
                if any(ord(ch) < 32 for ch in val_chk):
                    return {"ok": False, "error": "Inndata inneholder ugyldige kontrolltegn."}

            ticket = secrets.token_urlsafe(24)
            with self._lock:
                self._pending_tv_device_login = {
                    "ticket": ticket,
                    "mode": login_mode,
                    "username": username,
                    "password": password,
                    "otp": otp,
                    "expires_mono": time.monotonic() + 25.0,
                }
                self._last_user_activity_mono = time.monotonic()
                self._cec_auto_standby_sent = False
            # Send kun engangsbillett-ID over SSE – legitimasjon kan kun hentes én gang lokalt på 127.0.0.1 av TV-kiosken!
            seq = self._push_tv_browser_cmd("device_login_ready", {"ticket": ticket, "mode": login_mode})
            return {"ok": True, "seq": seq}

        if action == "claim_device_login":
            want_ticket = str(req.get("ticket") or "").strip()
            if not want_ticket or len(want_ticket) > 80:
                return {"ok": False, "error": "Ugyldig billett."}
            now_m = time.monotonic()
            with self._lock:
                pend = self._pending_tv_device_login
                if (
                    not isinstance(pend, dict)
                    or now_m > float(pend.get("expires_mono") or 0.0)
                    or not secrets.compare_digest(str(pend.get("ticket") or ""), want_ticket)
                ):
                    if isinstance(pend, dict) and now_m > float(pend.get("expires_mono") or 0.0):
                        self._pending_tv_device_login = None
                    return {"ok": False, "error": "Innloggingsbillett utløpt eller allerede brukt."}
                self._pending_tv_device_login = None
            return {
                "ok": True,
                "mode": str(pend.get("mode") or "credentials"),
                "username": str(pend.get("username") or ""),
                "password": str(pend.get("password") or ""),
                "otp": str(pend.get("otp") or ""),
            }

        if action == "get_media_state":
            pref_https = self._sanitize_https_domain(str(req.get("preferred_https_host") or ""))
            if pref_https:
                with self._lock:
                    self._learned_https_domain = pref_https
            return self._build_tv_streaming_media_snapshot()

        if action == "media":
            sub = str(req.get("sub_action") or "").strip().lower()
            self._last_user_activity_mono = time.monotonic()
            self._cec_auto_standby_sent = False

            if sub == "set_webauthn_active":
                is_act = bool(req.get("active", False))
                with self._lock:
                    self._tv_webauthn_active_until_mono = (time.monotonic() + 120.0) if is_act else 0.0
                return {"ok": True, "webauthn_active": is_act}

            if sub == "cancel_webauthn":
                with self._lock:
                    self._tv_webauthn_active_until_mono = 0.0
                ok_w = self._send_wayland_key_to_tv_kiosk("Escape")
                return {"ok": True, "webauthn_active": False, "delivered": ok_w}

            if sub == "set_dsp":
                prof = str(req.get("profile") or "").strip().lower()
                valid_ids = {p[0] for p in self._CINEMA_DSP_PROFILES}
                if prof == "cycle":
                    self._cycle_cinema_dsp_profile(1)
                elif prof in valid_ids:
                    self.backend.set_dsp_profile(prof)
                    with self._lock:
                        self._bump_rev_locked()
                else:
                    return {"ok": False, "error": "Ugyldig lydprofil."}
                snap = self._build_tv_streaming_media_snapshot()
                snap["status"] = self.get_status()
                return snap

            if sub in {"set_cinema_lights", "set_cinema_fx"}:
                field = "cinema_lights" if sub == "set_cinema_lights" else "cinema_fx"
                cfg_key = "cinema_lights_enabled" if field == "cinema_lights" else "cinema_fx_enabled"
                with self._lock:
                    cur_val = bool((self._active_tv_streaming or {}).get(field, self.movies.get_config().get(cfg_key, False)))
                    next_val = bool(req["enabled"]) if "enabled" in req and req["enabled"] is not None else (not cur_val)
                    if isinstance(self._active_tv_streaming, dict):
                        self._active_tv_streaming[field] = next_val
                        self._save_tv_streaming_state(dict(self._active_tv_streaming))
                    self._bump_rev_locked()
                self.movies.update_config({cfg_key: next_val})
                self._apply_tv_streaming_cinema_lights()
                snap = self._build_tv_streaming_media_snapshot()
                snap["status"] = self.get_status()
                return snap

            if sub == "set_audio_mode":
                mode = str(req.get("mode") or "").strip().lower()
                if mode not in {"hdmi", "multiroom"}:
                    return {"ok": False, "error": "Ugyldig lydruting (bruk 'hdmi' eller 'multiroom')."}
                # Hvis brukeren slår på multiroom og ingen eksterne AirPlay-høyttalere er valgt ennå, behold klar for valg
                with self._lock:
                    if isinstance(self._active_tv_streaming, dict):
                        self._active_tv_streaming["tv_audio_mode"] = mode
                        self._save_tv_streaming_state(dict(self._active_tv_streaming))
                    self._bump_rev_locked()
                self._reconcile_live_output_engines()
                snap = self._build_tv_streaming_media_snapshot()
                snap["status"] = self.get_status()
                return snap

            if sub == "toggle_speaker":
                sid = str(req.get("speaker_id") or "").strip()
                if not sid:
                    return {"ok": False, "error": "Mangler høyttaler-ID."}
                sel = bool(req["selected"]) if "selected" in req and req["selected"] is not None else None
                vol_in = int(req["volume"]) if "volume" in req and req["volume"] is not None else None
                is_remote_ap = sid.lower() != "local_hdmi" and not sid.lower().startswith("bt_")
                if is_remote_ap and sel is True:
                    with self._lock:
                        if isinstance(self._active_tv_streaming, dict):
                            self._active_tv_streaming["tv_audio_mode"] = "multiroom"
                            self._save_tv_streaming_state(dict(self._active_tv_streaming))
                res_sp = self.update_airplay_speaker(speaker_id=sid, selected=sel, volume=vol_in)
                if not res_sp.get("ok"):
                    return {"ok": False, "error": res_sp.get("error") or "Kunne ikke oppdatere høyttaler."}
                if is_remote_ap and sel is False and not self.airplay_sender.has_selected_remote_speakers():
                    with self._lock:
                        if isinstance(self._active_tv_streaming, dict):
                            self._active_tv_streaming["tv_audio_mode"] = "hdmi"
                            self._save_tv_streaming_state(dict(self._active_tv_streaming))
                    self._reconcile_live_output_engines()
                snap = self._build_tv_streaming_media_snapshot()
                snap["status"] = self.get_status()
                return snap

            if sub == "set_volume":
                if "delta" in req and req["delta"] is not None:
                    self._hw_volume_step(int(req["delta"]))
                else:
                    v_arg = int(req["volume"]) if "volume" in req and req["volume"] is not None else None
                    m_arg = bool(req["muted"]) if "muted" in req and req["muted"] is not None else None
                    self.set_volume(volume=v_arg, muted=m_arg)
                snap = self._build_tv_streaming_media_snapshot()
                snap["status"] = self.get_status()
                return snap

            if sub == "adjust_lipsync":
                cur_sec = abs(float(self.movies.get_config().get("airplay_lipsync_delay_sec", -2.20)))
                if "delay_sec" in req and req["delay_sec"] is not None:
                    next_sec = round(max(0.0, min(4.5, abs(float(req["delay_sec"])))), 2)
                else:
                    delta_s = float(req.get("delta_sec") or 0.0)
                    next_sec = round(max(0.0, min(4.5, cur_sec + delta_s)), 2)
                self.movies.update_config({"airplay_lipsync_delay_sec": -next_sec})
                self._sync_tv_streaming_lipsync_file()
                with self._lock:
                    self._bump_rev_locked()
                snap = self._build_tv_streaming_media_snapshot()
                snap["status"] = self.get_status()
                return snap

            if sub == "adjust_room_sync":
                cur_trim = int(self.backend.get_audio_sync_config().get("airplay_trim_ms", 0))
                if "trim_ms" in req and req["trim_ms"] is not None:
                    next_trim = max(-800, min(800, int(req["trim_ms"])))
                else:
                    next_trim = max(-800, min(800, cur_trim + int(req.get("delta_ms") or 0)))
                self.backend.set_audio_sync_config(airplay_trim_ms=next_trim)
                with self._lock:
                    self._bump_rev_locked()
                snap = self._build_tv_streaming_media_snapshot()
                snap["status"] = self.get_status()
                return snap

            return {"ok": False, "error": "Ugyldig lyd-/stemningshandling."}

        return {"ok": False, "error": "Ugyldig strømmehandling."}

    def poll_tv_remote_events(self, since_seq: int = 0, wait_sec: float = 0.0) -> dict[str, Any]:
        wait_clamped = max(0.0, min(14.0, float(wait_sec or 0.0)))
        with self._lock:
            stream_snap = dict(self._active_tv_streaming) if isinstance(self._active_tv_streaming, dict) else None
        with self._tv_remote_cond:
            if since_seq <= 0:
                return {
                    "ok": True,
                    "seq": self._tv_remote_seq,
                    "events": [],
                    "tv_ui_mode": self.video.get_tv_ui_mode(),
                    "tv_streaming": stream_snap,
                }
            if since_seq > self._tv_remote_seq:
                # midio-hostd har startet på nytt siden klientens forrige sekvens -> resynkroniser uten å blokkere
                return {
                    "ok": True,
                    "seq": self._tv_remote_seq,
                    "events": list(self._tv_remote_events),
                    "reset": True,
                    "tv_ui_mode": self.video.get_tv_ui_mode(),
                    "tv_streaming": stream_snap,
                }
            events = [ev for ev in self._tv_remote_events if int(ev["seq"]) > since_seq]
            if not events and wait_clamped > 0.0:
                self._tv_remote_cond.wait(timeout=wait_clamped)
                events = [ev for ev in self._tv_remote_events if int(ev["seq"]) > since_seq]
            return {
                "ok": True,
                "seq": self._tv_remote_seq,
                "events": events,
                "tv_ui_mode": self.video.get_tv_ui_mode(),
                "tv_streaming": stream_snap,
            }

    def _handle_cec_remote_key(self, key: str) -> None:
        self._last_user_activity_mono = time.monotonic()
        self._cec_auto_standby_sent = False
        if hasattr(self, "mqtt"):
            self.mqtt.publish_event("cec", {"key": key})

        v_kind = getattr(self.video, "_active_media_kind", "idle")
        ux_mirroring = bool(getattr(self.video, "_uxplay_client_connected", False))

        # Når en HDMI-film, DVD eller nettvideo spilles i fullskjerm på TV-en: styr filmen med interaktiv Kino-HUD
        if v_kind == "video":
            self._handle_cec_cinema_video_key(key)
            return

        # Interaktiv Web-app på TV: videresend navigasjons-, farge-, tall- og medietaster til TV-nettleseren i sanntid
        if (
            self.video.get_tv_ui_mode() == "webapp"
            and v_kind not in {"video", "webrtc", "screencast", "miracast"}
            and not ux_mirroring
        ):
            if key == "f_red" and self._active_tv_streaming is not None:
                self.control_tv_streaming({"action": "home"})
                return
            if key == "volume_up":
                self._hw_volume_step(4)
                self._push_tv_remote_event(key)
                return
            if key == "volume_down":
                self._hw_volume_step(-4)
                self._push_tv_remote_event(key)
                return
            if key == "mute":
                self._hw_toggle_mute()
                self._push_tv_remote_event(key)
                return
            if self._active_tv_streaming is not None and self._is_tv_webauthn_modal_active():
                cec_wtype_map = {
                    "back": "Escape",
                    "select": "Return",
                    "up": "Up",
                    "down": "Down",
                    "left": "Left",
                    "right": "Right",
                }
                if key in cec_wtype_map:
                    if key == "back":
                        with self._lock:
                            self._tv_webauthn_active_until_mono = 0.0
                    self._send_wayland_key_to_tv_kiosk(cec_wtype_map[key])
                    return
            if key == "eject":
                threading.Thread(target=self.usb_cd.eject_disc, name="cec-eject", daemon=True).start()
                self._push_tv_remote_event(key)
                return
            self._push_tv_remote_event(key)
            return

        disc = self.usb_cd.get_current_disc()
        cd_items = self._build_cec_cd_track_items(disc) if disc else []
        chans = self._ordered_cec_channels()
        with self._lock:
            cur_slug = "__usb_cd__" if self.source == "cd" else str((self.current_station or {}).get("slug") or "")
            cur_src = self.source
            is_playing = self.playing

        # Talltaster 0–9: direkte sporvalg på CD (1–2 siffer, f.eks. 1 + 4 -> Spor 14) eller hurtigvalg av favorittkanal
        if key.startswith("num_"):
            digit = key[-1]
            strip_open = self.video.is_channel_strip_open()
            in_cd_ctx = bool(
                cd_items
                and (
                    cur_src == "cd"
                    or (strip_open and self._cec_strip_mode == "cd_tracks")
                    or (not is_playing and self._paused_cd_state and disc and self._paused_cd_state.get("discid") == disc.get("discid"))
                )
            )
            if in_cd_ctx:
                self._cancel_cec_num_timer()
                if not self._cec_num_buf and digit == "0":
                    return
                self._cec_num_buf = (self._cec_num_buf + digit)[:2]
                val = int(self._cec_num_buf)
                if len(self._cec_num_buf) >= 2 or (val * 10) > len(cd_items):
                    self._commit_cec_cd_number()
                else:
                    preview_idx = max(0, min(len(cd_items) - 1, val - 1))
                    self._cec_strip_mode = "cd_tracks"
                    self._cec_strip_index = preview_idx
                    self.video.show_channel_strip(
                        cd_items,
                        preview_idx,
                        duration_sec=4.0,
                        hint=f"CD DIREKTEVALG: SPOR {self._cec_num_buf}_  ·  TAST NESTE SIFFER ELLER TRYKK OK",
                    )
                    tmr = threading.Timer(1.3, self._commit_cec_cd_number)
                    tmr.daemon = True
                    self._cec_num_timer = tmr
                    tmr.start()
                return
            if digit != "0" and chans:
                audio_chans = [c for c in chans if c.get("kind") not in {"tv_viz_picker", "tv_rooms_picker"}]
                pick_i = int(digit) - 1
                if 0 <= pick_i < len(audio_chans):
                    chosen = audio_chans[pick_i]
                    self._cec_strip_mode = "channels"
                    self._cec_strip_index = chans.index(chosen) if chosen in chans else pick_i
                    self.video.show_channel_strip(chans, self._cec_strip_index, duration_sec=4.0)
                    if chosen.get("kind") == "cd_source":
                        self._schedule_cec_cd_play(1, delay_sec=0.0)
                    else:
                        threading.Thread(target=self.play_station, args=(chosen,), name="cec-num-radio", daemon=True).start()
            return

        if key == "eject":
            self._cancel_cec_num_timer()
            self._cec_num_buf = ""
            self._paused_cd_state = None
            self.video.clear_channel_strip()
            threading.Thread(target=self.usb_cd.eject_disc, name="cec-eject", daemon=True).start()
            return

        if key in {"f_red", "f_green", "f_yellow", "f_blue"}:
            if key in {"f_red", "f_yellow"}:
                cur_viz = self.video.tv_widgets.get_now_playing_viz()
                order = [m[0] for m in self._TV_VIZ_MODES]
                next_idx = (order.index(cur_viz) + 1) % len(order) if cur_viz in order else 0
                next_mode = order[next_idx]
                v_items = self._build_cec_tv_viz_items(next_mode)
                self._cec_strip_mode = "tv_viz"
                self._cec_strip_index = next_idx
                self.video.show_channel_strip(
                    v_items,
                    next_idx,
                    duration_sec=4.5,
                    hint="TV-VISNING (VU / 24-RTA / 3D SPEKTRUM) · RØD/GUL ELLER PIL VENSTRE/HØYRE + OK",
                )
                self.set_tv_now_playing_viz(next_mode, include_status=False)
                return
            if key == "f_green" and disc:
                if cd_items:
                    c_idx, _ = self._current_cd_track_idx_and_pos(disc)
                    self._cec_strip_mode = "cd_tracks"
                    self._cec_strip_index = c_idx
                    self.video.show_channel_strip(
                        cd_items,
                        c_idx,
                        duration_sec=6.0,
                        hint="CD-VELGER · PIL VENSTRE/HØYRE + OK  ·  0–9 DIREKTE SPOR  ·  PIL OPP FOR RADIO",
                    )
                if cur_src != "cd" or not is_playing:
                    self._schedule_cec_cd_play(1, delay_sec=0.0)
                return
            if key == "f_blue" and chans:
                if self.video.is_channel_strip_open() and self._cec_strip_mode == "channels":
                    self._open_cec_rooms_strip(0)
                    return
                slugs = [str(c.get("slug") or "") for c in chans]
                self._cec_strip_mode = "channels"
                self._cec_strip_index = slugs.index(cur_slug) if cur_slug in slugs else 0
                self.video.show_channel_strip(
                    chans,
                    self._cec_strip_index,
                    duration_sec=6.0,
                    hint="KILDE & RADIO · PIL OPP FOR ROM/HØYTTALERE" + ("  ·  PIL NED FOR CD-SPOR" if cd_items else ""),
                )
                return

        if key in {"up", "down", "left", "right"}:
            strip_open = self.video.is_channel_strip_open()
            has_paused_cd = bool(
                disc and not is_playing and self._paused_cd_state and self._paused_cd_state.get("discid") == disc.get("discid")
            )
            if not strip_open:
                want_cd_strip = bool(cd_items and (cur_src == "cd" or has_paused_cd or (key == "down" and not is_playing)))
                if want_cd_strip and disc:
                    c_idx, _ = self._current_cd_track_idx_and_pos(disc)
                    self._cec_strip_mode = "cd_tracks"
                    self._cec_strip_index = c_idx
                    self.video.show_channel_strip(
                        cd_items,
                        c_idx,
                        duration_sec=6.0,
                        hint="CD-VELGER · PIL VENSTRE/HØYRE + OK  ·  0–9 DIREKTE SPOR  ·  PIL OPP FOR RADIO",
                    )
                    return
                if not chans:
                    return
                slugs = [str(c.get("slug") or "") for c in chans]
                self._cec_strip_mode = "channels"
                self._cec_strip_index = slugs.index(cur_slug) if cur_slug in slugs else 0
                self.video.show_channel_strip(
                    chans,
                    self._cec_strip_index,
                    duration_sec=6.0,
                    hint="TV-FJERNKONTROLL · PIL VENSTRE/HØYRE + OK" + ("  ·  PIL NED FOR CD-SPOR" if cd_items else ""),
                )
                return

            # Stripen er allerede åpen: Pil Opp / Pil Ned bytter mellom Rom, Visninger, CD-spor og Radio/Kilder!
            if self._cec_strip_mode == "rooms":
                r_items = self._build_cec_room_items()
                if key == "down" and chans:
                    slugs = [str(c.get("slug") or "") for c in chans]
                    self._cec_strip_mode = "channels"
                    self._cec_strip_index = slugs.index(cur_slug) if cur_slug in slugs else 0
                    self.video.show_channel_strip(
                        chans,
                        self._cec_strip_index,
                        duration_sec=6.0,
                        hint="KILDE & RADIO · PIL OPP FOR ROM/HØYTTALERE" + ("  ·  PIL NED FOR CD-SPOR" if cd_items else ""),
                    )
                    return
                if r_items:
                    step = -1 if key in {"left", "up"} else 1
                    self._cec_strip_index = (self._cec_strip_index + step) % len(r_items)
                    self._open_cec_rooms_strip(self._cec_strip_index)
                return

            if self._cec_strip_mode == "tv_viz":
                v_items = self._build_cec_tv_viz_items(self.video.tv_widgets.get_now_playing_viz())
                if key == "up" and chans:
                    slugs = [str(c.get("slug") or "") for c in chans]
                    self._cec_strip_mode = "channels"
                    self._cec_strip_index = slugs.index(cur_slug) if cur_slug in slugs else 0
                    self.video.show_channel_strip(
                        chans,
                        self._cec_strip_index,
                        duration_sec=6.0,
                        hint="KILDE & RADIO · PIL VENSTRE/HØYRE + OK" + ("  ·  PIL NED FOR CD-SPOR" if cd_items else ""),
                    )
                    return
                step = -1 if key in {"left", "up"} else 1
                self._cec_strip_index = (self._cec_strip_index + step) % len(v_items)
                self.video.show_channel_strip(
                    v_items,
                    self._cec_strip_index,
                    duration_sec=5.5,
                    hint="TV-VISNING · TRYKK OK FOR Å VELGE  ·  PIL OPP FOR RADIO/KILDER",
                )
                return

            if self._cec_strip_mode == "cd_tracks" and cd_items:
                if key == "up" and chans:
                    slugs = [str(c.get("slug") or "") for c in chans]
                    self._cec_strip_mode = "channels"
                    self._cec_strip_index = slugs.index(cur_slug) if cur_slug in slugs else 0
                    self.video.show_channel_strip(
                        chans,
                        self._cec_strip_index,
                        duration_sec=6.0,
                        hint="KILDE & RADIO · PIL VENSTRE/HØYRE + OK  ·  PIL NED FOR CD-SPOR",
                    )
                    return
                step = -1 if key in {"left", "up"} else 1
                self._cec_strip_index = (self._cec_strip_index + step) % len(cd_items)
                self.video.show_channel_strip(
                    cd_items,
                    self._cec_strip_index,
                    duration_sec=6.0,
                    hint="CD-VELGER · PIL VENSTRE/HØYRE + OK  ·  0–9 DIREKTE SPOR  ·  PIL OPP FOR RADIO",
                )
                return

            if not chans:
                return
            if key == "up":
                self._open_cec_rooms_strip(0)
                return
            if key == "down" and cd_items and disc:
                c_idx, _ = self._current_cd_track_idx_and_pos(disc)
                self._cec_strip_mode = "cd_tracks"
                self._cec_strip_index = c_idx
                self.video.show_channel_strip(
                    cd_items,
                    c_idx,
                    duration_sec=6.0,
                    hint="CD-VELGER · PIL VENSTRE/HØYRE + OK  ·  0–9 DIREKTE SPOR  ·  PIL OPP FOR RADIO",
                )
                return
            step = -1 if key == "left" else 1
            self._cec_strip_index = (self._cec_strip_index + step) % len(chans)
            self.video.show_channel_strip(
                chans,
                self._cec_strip_index,
                duration_sec=6.0,
                hint="TV-FJERNKONTROLL · PIL OPP FOR ROM/HØYTTALERE" + ("  ·  PIL NED FOR CD-SPOR" if cd_items else ""),
            )
            return

        if key == "select":
            if self._cec_num_buf:
                self._commit_cec_cd_number()
                return
            if self.video.is_channel_strip_open():
                if self._cec_strip_mode == "rooms":
                    r_items = self._build_cec_room_items()
                    if r_items:
                        idx = self._cec_strip_index % len(r_items)
                        chosen_r = r_items[idx]
                        if chosen_r.get("kind") == "cec_room_scene":
                            sp_json = list(chosen_r.get("speakers_json") or [])
                            self.video.show_channel_strip(
                                r_items,
                                idx,
                                duration_sec=6.0,
                                hint=f"AKTIVERER ROM-SCENE: {chosen_r.get('name','').upper()}...",
                            )
                            def _apply_sc_bg() -> None:
                                self.apply_room_preset(sp_json)
                                if self.video.is_channel_strip_open() and self._cec_strip_mode == "rooms":
                                    self._open_cec_rooms_strip(idx)
                            threading.Thread(target=_apply_sc_bg, name="cec-room-scene", daemon=True).start()
                        elif chosen_r.get("kind") == "cec_speaker":
                            sid = str(chosen_r.get("speaker_id") or "")
                            new_sel = not bool(chosen_r.get("selected"))
                            with self._lock:
                                for sp_c in self._cec_rooms_cache:
                                    if str(sp_c.get("id") or "") == sid:
                                        sp_c["selected"] = new_sel
                            self._open_cec_rooms_strip(idx)
                            def _toggle_sp_bg() -> None:
                                self.update_airplay_speaker(sid, selected=new_sel)
                                if self.video.is_channel_strip_open() and self._cec_strip_mode == "rooms":
                                    self._open_cec_rooms_strip(idx)
                            threading.Thread(target=_toggle_sp_bg, name="cec-room-toggle", daemon=True).start()
                    return
                if self._cec_strip_mode == "tv_viz":
                    v_items = self._build_cec_tv_viz_items()
                    idx = self._cec_strip_index % len(v_items)
                    chosen_mode = str(v_items[idx]["viz_mode"])
                    self.video.clear_channel_strip()
                    self.set_tv_now_playing_viz(chosen_mode, include_status=False)
                    return
                if self._cec_strip_mode == "cd_tracks" and cd_items:
                    idx = self._cec_strip_index % len(cd_items)
                    picked = cd_items[idx]
                    p_kind = str(picked.get("kind") or "")
                    if p_kind == "cd_toggle_shuffle":
                        new_shuf = not bool(getattr(self.usb_cd, "_shuffle", False))
                        self.usb_cd.set_play_modes(shuffle=new_shuf)
                        with self._lock:
                            self._bump_rev_locked()
                        refreshed = self._build_cec_cd_track_items(disc) if disc else cd_items
                        self.video.show_channel_strip(
                            refreshed,
                            idx % max(1, len(refreshed)),
                            duration_sec=6.0,
                            hint=f"CD SHUFFLE: {'PÅ' if new_shuf else 'AV'} · PIL VENSTRE/HØYRE + OK",
                        )
                        return
                    if p_kind == "cd_cycle_repeat":
                        cur_rep = str(getattr(self.usb_cd, "_repeat", "off") or "off")
                        rep_order = ["off", "all", "one"]
                        next_rep = rep_order[(rep_order.index(cur_rep) + 1) % len(rep_order)] if cur_rep in rep_order else "all"
                        self.usb_cd.set_play_modes(repeat=next_rep)
                        with self._lock:
                            self._bump_rev_locked()
                        refreshed = self._build_cec_cd_track_items(disc) if disc else cd_items
                        self.video.show_channel_strip(
                            refreshed,
                            idx % max(1, len(refreshed)),
                            duration_sec=6.0,
                            hint=f"CD REPEAT: {next_rep.upper()} · PIL VENSTRE/HØYRE + OK",
                        )
                        return
                    t_no = int(picked["track_num"])
                    off_res = float(picked.get("offset_sec") or 0.0) if p_kind == "cd_resume" else 0.0
                    self.video.clear_channel_strip()
                    self._schedule_cec_cd_play(t_no, delay_sec=0.0, start_offset_sec=off_res)
                    return
                if chans:
                    idx = self._cec_strip_index % len(chans)
                    chosen = chans[idx]
                    if chosen.get("kind") == "tv_rooms_picker":
                        self._open_cec_rooms_strip(0)
                        return
                    if chosen.get("kind") == "tv_viz_picker":
                        cur_viz = self.video.tv_widgets.get_now_playing_viz()
                        v_items = self._build_cec_tv_viz_items(cur_viz)
                        order = [m[0] for m in self._TV_VIZ_MODES]
                        self._cec_strip_mode = "tv_viz"
                        self._cec_strip_index = order.index(cur_viz) if cur_viz in order else 0
                        self.video.show_channel_strip(
                            v_items,
                            self._cec_strip_index,
                            duration_sec=6.0,
                            hint="VELG TV-VISNING (VU / 24-RTA / 3D SPEKTRUM) · PIL VENSTRE/HØYRE + OK",
                        )
                        return
                    self.video.clear_channel_strip()
                    if chosen.get("kind") == "cd_source":
                        if disc and self._paused_cd_state and self._paused_cd_state.get("discid") == disc.get("discid"):
                            st = dict(self._paused_cd_state)
                            self._schedule_cec_cd_play(
                                int(st.get("track_num") or 1),
                                delay_sec=0.0,
                                start_offset_sec=float(st.get("offset_sec") or 0.0),
                            )
                        else:
                            res_cd = self.usb_cd.get_disc_resume(str((disc or {}).get("discid") or ""))
                            if res_cd and int(res_cd.get("track_num") or 0) >= 1:
                                self._schedule_cec_cd_play(
                                    int(res_cd["track_num"]),
                                    delay_sec=0.0,
                                    start_offset_sec=float(res_cd.get("offset_sec") or 0.0),
                                )
                            else:
                                self._schedule_cec_cd_play(1, delay_sec=0.0)
                    else:
                        threading.Thread(target=self.play_station, args=(chosen,), name="cec-radio-play", daemon=True).start()
                    return
            self._cec_toggle_play_pause_async()
            return

        if key in {"channel_up", "channel_down"}:
            if self.video.is_channel_strip_open() and self._cec_strip_mode == "rooms":
                r_items = self._build_cec_room_items()
                if r_items:
                    idx = self._cec_strip_index % len(r_items)
                    chosen_r = r_items[idx]
                    if chosen_r.get("kind") == "cec_speaker":
                        sid = str(chosen_r.get("speaker_id") or "")
                        delta_v = 5 if key == "channel_up" else -5
                        new_v = max(0, min(100, int(chosen_r.get("volume", 50)) + delta_v))
                        with self._lock:
                            for sp_c in self._cec_rooms_cache:
                                if str(sp_c.get("id") or "") == sid:
                                    sp_c["volume"] = new_v
                        self._open_cec_rooms_strip(idx)
                        threading.Thread(
                            target=self.update_airplay_speaker,
                            kwargs={"speaker_id": sid, "volume": new_v},
                            name="cec-room-vol",
                            daemon=True,
                        ).start()
                return
            if cur_src == "cd" and cd_items:
                self._cec_step_cd_track(1 if key == "channel_up" else -1)
                return
            audio_chans = [c for c in chans if c.get("kind") not in {"tv_viz_picker", "tv_rooms_picker"}]
            if not audio_chans:
                return
            slugs = [str(c.get("slug") or "") for c in audio_chans]
            step = 1 if key == "channel_up" else -1
            if cur_slug in slugs:
                next_a_idx = (slugs.index(cur_slug) + step) % len(audio_chans)
            else:
                next_a_idx = 0 if step > 0 else (len(audio_chans) - 1)
            chosen = audio_chans[next_a_idx]
            self._cec_strip_index = chans.index(chosen) if chosen in chans else next_a_idx
            self._cec_strip_mode = "channels"
            self.video.show_channel_strip(
                chans,
                self._cec_strip_index,
                duration_sec=4.0,
                hint="Direkte kilde-/kanalvalg (CH+/CH−)  ·  Piltaster for oversikt",
            )
            if chosen.get("kind") == "cd_source":
                self._schedule_cec_cd_play(1, delay_sec=0.18)
            else:
                threading.Thread(target=self.play_station, args=(chosen,), name="cec-radio-play", daemon=True).start()
            return

        if key == "play":
            if cur_src in {"video", "webrtc", "screencast"} and is_playing and self.video._paused:
                self.video.toggle_pause()
            elif not is_playing:
                self._cec_toggle_play_pause_async()
            return

        if key == "pause":
            if cur_src in {"video", "webrtc", "screencast"} and is_playing:
                self.video.toggle_pause()
            elif is_playing:
                self._cec_toggle_play_pause_async()
            return

        if key == "play_pause":
            self._cec_toggle_play_pause_async()
            return

        if key in {"stop", "back"}:
            self._cancel_cec_num_timer()
            self._cancel_cec_cd_play_timer()
            self._cec_num_buf = ""
            strip_closed = self.video.clear_channel_strip()
            if key == "stop":
                self._paused_cd_state = None
                threading.Thread(target=self.stop_all, name="cec-stop", daemon=True).start()
                return
            if strip_closed:
                return
            if cur_src in {"video", "screencast", "webrtc", "miracast"}:
                self.stop_all()
            return

        if key in {"next", "prev", "forward", "rewind"}:
            if cur_src == "cd" and (is_playing or disc):
                if key in {"next", "prev"}:
                    self._cec_step_cd_track(
                        1 if key == "next" else -1,
                        restart_threshold_sec=(5.0 if key == "prev" and is_playing else 0.0),
                    )
                elif is_playing:
                    self.seek_media(15 if key == "forward" else -15)
                return
            if cur_src in {"podcast", "library", "nas", "video"} and is_playing:
                delta = 30 if key in {"next", "forward"} else -15
                self.seek_media(delta)
            elif chans:
                self._handle_cec_remote_key("channel_up" if key in {"next", "forward"} else "channel_down")
            return

        if key == "volume_up":
            self._hw_volume_step(4)
        elif key == "volume_down":
            self._hw_volume_step(-4)
        elif key == "mute":
            self._hw_toggle_mute()

    # --- Enhetsidentitet (.local) & Midio-flåte mDNS ---
    def _start_avahi_fleet_publisher(self) -> None:
        self._stop_avahi_fleet_publisher()
        if self.backend.is_simulator or not shutil.which("avahi-publish-service"):
            return
        host_short = socket.gethostname().split(".")[0].strip() or "midio"
        try:
            self._avahi_pub_proc = subprocess.Popen(
                [
                    "avahi-publish-service",
                    self.device_name,
                    "_midio._tcp",
                    "443",
                    "midio=1",
                    f"host={host_short}.local",
                    f"name={self.device_name}",
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            self._avahi_pub_proc = None

    def _stop_avahi_fleet_publisher(self) -> None:
        proc = self._avahi_pub_proc
        self._avahi_pub_proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=0.5)
            except (OSError, subprocess.SubprocessError):
                try:
                    proc.kill()
                except OSError:
                    pass

    def get_device_identity(self) -> dict[str, Any]:
        host_short = socket.gethostname().split(".")[0].strip().lower() or "midio"
        lan_ip = "192.168.1.50" if self.backend.is_simulator else detect_primary_lan_ipv4()
        tv_st = self.video.status(include_pin=False)
        room_name = str((tv_st.get("conference") or {}).get("room_name") or f"{self.device_name} TV")
        return {
            "hostname": host_short,
            "hostname_local": f"{host_short}.local",
            "display_name": self.device_name,
            "room_name": room_name,
            "lan_ip": "" if lan_ip.startswith("127.") else lan_ip,
        }

    def rename_device(self, hostname: str, display_name: str) -> dict[str, Any]:
        clean_host = (hostname or "").strip().lower()
        if clean_host.endswith(".local"):
            clean_host = clean_host[:-6].strip()
        if not re.match(r"^[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?$", clean_host) or clean_host in {"localhost", "broadcasthost"}:
            return {
                "ok": False,
                "error": "Ugyldig nettverksnavn. Bruk 1–32 små bokstaver (a–z), tall (0–9) eller bindestrek.",
            }
        clean_disp = re.sub(r"[\r\n\t\"`$;|&<>]", "", (display_name or "").strip())[:40]
        if not clean_disp:
            clean_disp = clean_host.replace("-", " ").title()

        if self.backend.is_simulator:
            self.device_name = clean_disp
            self.video.device_name = clean_disp
            self.video.configure_conference(room_name=f"{clean_disp} TV")
            with self._lock:
                self._bump_rev_locked()
            return {
                "ok": True,
                "hostname": clean_host,
                "hostname_local": f"{clean_host}.local",
                "display_name": clean_disp,
                "identity": self.get_device_identity(),
            }

        hook_path = ROOT_DIR / "hostd" / "hooks" / "rename_device.py"
        if not hook_path.is_file():
            return {"ok": False, "error": "rename_device.py mangler på systemet."}

        try:
            res = subprocess.run(
                [
                    "sudo",
                    "-n",
                    "/usr/bin/python3",
                    str(hook_path),
                    "--hostname",
                    clean_host,
                    "--display-name",
                    clean_disp,
                ],
                capture_output=True,
                text=True,
                timeout=45.0,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return {"ok": False, "error": f"Kunne ikke kjøre navnebytte: {exc}"}

        out_json: dict[str, Any] = {}
        for ln in reversed((res.stdout or "").splitlines()):
            ln_s = ln.strip()
            if ln_s.startswith("{") and ln_s.endswith("}"):
                try:
                    out_json = json.loads(ln_s)
                    break
                except ValueError:
                    pass

        if res.returncode != 0 or not out_json.get("ok"):
            err = str(out_json.get("error") or (res.stderr or res.stdout or "").strip() or "Navnebytte feilet")[:220]
            return {"ok": False, "error": err}

        os.environ["MIDIO_DEVICE_NAME"] = clean_disp
        self.device_name = clean_disp
        self.video.device_name = clean_disp
        self.cec_remote.set_osd_name(clean_disp)
        self.mqtt.update_device_identity(clean_disp, f"{clean_host}.local")
        self.video._load_config()
        self.video._write_uxplayrc()
        self._start_avahi_fleet_publisher()
        try:
            subprocess.run(
                ["docker", "exec", "midio-nginx", "nginx", "-s", "reload"],
                capture_output=True,
                timeout=6.0,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass

        self._invalidate_aux_cache()
        with self._lock:
            self._bump_rev_locked()
        self.video._refresh_standby_hud_if_idle(force=True)
        return {
            "ok": True,
            "hostname": clean_host,
            "hostname_local": f"{clean_host}.local",
            "display_name": clean_disp,
            "tls_updated": bool(out_json.get("tls_updated")),
            "identity": self.get_device_identity(),
        }

    def discover_lan_midio_peers(self, force: bool = False) -> list[dict[str, Any]]:
        """Oppdager andre Midio-bokser på lokalnettet via Avahi mDNS (_midio._tcp & _raop._tcp) + /healthz-verifisering."""
        now = time.monotonic()
        if not force and self._fleet_cache_ts > 0 and (now - self._fleet_cache_ts) < 12.0:
            return list(self._fleet_cache_peers)

        if self.backend.is_simulator:
            sim_peers = [
                {
                    "ip": "192.168.1.62",
                    "hostname": "kjokken",
                    "hostname_local": "kjokken.local",
                    "display_name": "Kjøkken",
                    "fleet_id": "sim-kjokken-01",
                    "playing": False,
                    "source": "idle",
                    "track_title": "",
                    "track_artist": "",
                    "volume": 50,
                    "muted": False,
                }
            ]
            self._fleet_cache_peers = sim_peers
            self._fleet_cache_ts = now
            return list(sim_peers)

        topo = self.get_network_topology()
        own_ips = set(topo.get("wlan0_ips") or []) | set(topo.get("eth_ips") or []) | set(topo.get("hotspot_ips") or [])
        try:
            ip_out = subprocess.run(
                ["ip", "-4", "-o", "addr", "show"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            ).stdout or ""
            for ln in ip_out.splitlines():
                m_ip = re.search(r"\binet\s+(\d+\.\d+\.\d+\.\d+)/", ln)
                if m_ip:
                    own_ips.add(m_ip.group(1))
        except (OSError, subprocess.SubprocessError):
            pass
        own_host = socket.gethostname().split(".")[0].strip().lower()

        candidates: dict[str, dict[str, str]] = {}  # ip -> {"hostname_local": ..., "hint_name": ...}
        if shutil.which("avahi-browse"):
            def _run_avahi_svc(svc_name: str) -> tuple[str, str]:
                try:
                    r = subprocess.run(
                        ["avahi-browse", "-tprk", svc_name],
                        capture_output=True,
                        text=True,
                        timeout=2.6,
                        check=False,
                    )
                    return svc_name, (r.stdout or "")
                except (OSError, subprocess.SubprocessError):
                    return svc_name, ""

            with ThreadPoolExecutor(max_workers=3) as av_pool:
                av_results = list(av_pool.map(_run_avahi_svc, ("_midio._tcp", "_raop._tcp", "_workstation._tcp")))

            for svc, out_txt in av_results:
                for line in out_txt.splitlines():
                    if not line.startswith("="):
                        continue
                    cols = line.split(";")
                    if len(cols) < 9:
                        continue
                    proto = cols[2]
                    raw_name = cols[3]
                    host_fqdn = cols[6].strip().lower()
                    ip_str = cols[7].strip()
                    if proto != "IPv4" or not ip_str or ip_str in own_ips:
                        continue
                    try:
                        ip_obj = ipaddress.ip_address(ip_str)
                        if not (ip_obj.is_private and not ip_obj.is_loopback and not ip_obj.is_link_local):
                            continue
                    except ValueError:
                        continue
                    h_short = host_fqdn.split(".")[0].strip()
                    if h_short and h_short == own_host:
                        continue
                    clean_hint = raw_name.replace("\\064", "@").split("@", 1)[-1].replace("\\032", " ").strip()
                    entry = candidates.setdefault(
                        ip_str,
                        {
                            "hostname": h_short or ip_str,
                            "hostname_local": f"{h_short}.local" if h_short else ip_str,
                            "hint_name": clean_hint[:40],
                        },
                    )
                    if svc == "_midio._tcp" and clean_hint:
                        entry["hint_name"] = clean_hint[:40]

        if not candidates:
            self._fleet_cache_peers = []
            self._fleet_cache_ts = now
            return []

        ssl_ctx = ssl.create_default_context()
        ssl_ctx.check_hostname = False
        ssl_ctx.verify_mode = ssl.CERT_NONE

        def _probe_candidate(item: tuple[str, dict[str, str]]) -> dict[str, Any] | None:
            ip_addr, meta = item
            # Rask TCP-port-sjekk (0.45s) så ikke-Midio AirPlay-høyttalere / mobiler med brannmur aldri blokkerer i 12 sek
            has_443 = False
            has_80 = False
            for p_num in (443, 80):
                try:
                    with socket.create_connection((ip_addr, p_num), timeout=0.45):
                        if p_num == 443:
                            has_443 = True
                            break
                        has_80 = True
                except OSError:
                    continue
            if not has_443 and not has_80:
                return None

            probe_urls: list[str] = []
            if has_443:
                probe_urls.extend([
                    f"https://{ip_addr}/api/player/fleet/hello",
                    f"https://{ip_addr}/healthz",
                ])
            if has_80:
                probe_urls.extend([
                    f"http://{ip_addr}/api/player/fleet/hello",
                    f"http://{ip_addr}/healthz",
                ])

            for url in probe_urls:
                try:
                    req = urllib.request.Request(url, headers={"User-Agent": "MidioFleet/1.0", "Accept": "application/json"})
                    if url.startswith("https://"):
                        resp_cm = urllib.request.urlopen(req, timeout=2.8, context=ssl_ctx)
                    else:
                        resp_cm = urllib.request.urlopen(req, timeout=2.0)
                    with resp_cm as resp:
                        body = json.loads(resp.read(16384).decode("utf-8", errors="replace"))
                        if not isinstance(body, dict):
                            continue
                        if body.get("service") == "midio" and body.get("ok"):
                            h_s = str(body.get("hostname") or meta["hostname"]).strip().lower()
                            return {
                                "ip": ip_addr,
                                "hostname": h_s,
                                "hostname_local": str(body.get("hostname_local") or f"{h_s}.local"),
                                "display_name": str(body.get("display_name") or meta["hint_name"] or h_s.title()),
                                "fleet_id": str(body.get("fleet_id") or ""),
                                "playing": bool(body.get("playing")),
                                "source": str(body.get("source") or "idle"),
                                "track_title": str(body.get("track_title") or ""),
                                "track_artist": str(body.get("track_artist") or ""),
                                "station_name": str(body.get("station_name") or ""),
                                "volume": int(body.get("volume", 55)),
                                "muted": bool(body.get("muted", False)),
                                "usbip": body.get("usbip") if isinstance(body.get("usbip"), dict) else None,
                                "nfs": body.get("nfs") if isinstance(body.get("nfs"), dict) else None,
                            }
                        if body.get("service") == "midio-web" and (body.get("ok") or body.get("status") == "ok"):
                            h_s = meta["hostname"]
                            return {
                                "ip": ip_addr,
                                "hostname": h_s,
                                "hostname_local": meta["hostname_local"],
                                "display_name": meta["hint_name"] or h_s.title(),
                                "fleet_id": "",
                                "playing": False,
                                "source": "idle",
                                "track_title": "",
                                "track_artist": "",
                                "station_name": "",
                                "volume": 55,
                                "muted": False,
                            }
                except Exception:
                    continue
            return None

        discovered: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=min(16, len(candidates))) as pool:
            for res_peer in pool.map(_probe_candidate, list(candidates.items())):
                if res_peer is not None:
                    discovered.append(res_peer)

        discovered.sort(key=lambda x: str(x.get("display_name") or x.get("hostname") or "").lower())
        self._fleet_cache_peers = discovered
        self._fleet_cache_ts = now
        return list(discovered)

    # --- Kildebytte («Sist startet vinner») ---
    def _interrupt_previous_locked(self, next_source: str) -> None:
        self._fade_generation += 1
        self._radio_dead_ticks = 0
        if self._active_tv_streaming is not None:
            self._clear_active_tv_streaming_locked(send_home_cmd=True)
        prev = self.source
        inbound_sources = {"airplay", "spotify", "bluetooth", "line_in", "screencast", "webrtc", "miracast", "video", "cd", "audiobook"}
        internal_sources = {"radio", "podcast", "library", "nas", "dab_fm", "alarm"}
        if prev == "audiobook" and next_source != "audiobook":
            if self.current_audiobook:
                snap = dict(self.current_audiobook)
                snap["stopped_at"] = time.time()
                self.last_stopped_audiobook = snap
            self.current_audiobook = None
            self.sleep_end_of_chapter = False
            self.sleep_eoc_target_chapter = -1
            self.backend.set_playback_speed(1.0)
            self.backend.stop_radio()
            self.backend.stop_inbound_pipe_feeder()
            self.inbound_airplay_bridge_active = False
            if self.using_airplay_sender and next_source not in inbound_sources:
                self.airplay_sender.stop()
                self.using_airplay_sender = False
        if prev == "cd" and next_source != "cd":
            self.usb_cd.stop_playback()
            self.backend.stop_inbound_pipe_feeder()
            self.inbound_airplay_bridge_active = False
        if prev == "line_in" and next_source != "line_in":
            self.line_in.stop_routing()
            self.backend.stop_inbound_pipe_feeder()
            self.inbound_airplay_bridge_active = False
        if prev == "dab_fm" and next_source != "dab_fm":
            self.rtlsdr.stop()
            self.backend.stop_inbound_pipe_feeder()
            self.inbound_airplay_bridge_active = False
        if prev in internal_sources and next_source not in internal_sources:
            self.backend.stop_radio()
            if self.using_airplay_sender:
                self.airplay_sender.stop()
                self.using_airplay_sender = False
        elif prev in {"video", "screencast", "webrtc", "miracast"} and next_source != prev:
            self._finalize_active_tv_movie_locked()
            self.backend.stop_inbound_pipe_feeder()
            self.inbound_airplay_bridge_active = False
            if next_source not in {"miracast", "webrtc"}:
                self.video.stop()
            if next_source not in internal_sources | inbound_sources:
                self.airplay_sender.stop()
                self.using_airplay_sender = False
        elif prev in {"airplay", "spotify", "bluetooth"} and prev != next_source:
            self.backend.stop_inbound_pipe_feeder()
            self.inbound_airplay_bridge_active = False
            self.backend.interrupt_external_source(prev)
            if next_source not in internal_sources | inbound_sources:
                self.airplay_sender.stop()
                self.using_airplay_sender = False
        self.alarm_fallback_active = False
        self._media_pos_float = 0.0
        self._media_pos_sampled_ts = 0.0
        if next_source != "podcast":
            self.current_podcast = None
        if next_source != "audiobook":
            self.current_audiobook = None
        if next_source != "library":
            self.current_library_path = ""
            self.current_library_uri = ""
        if next_source not in {"podcast", "library", "audiobook"}:
            self.media_position_sec = 0
            self.media_duration_sec = 0
        self.radio_icy_raw = ""
        self.radio_icy_art_url = ""
        if next_source != prev:
            self.artwork_file = ""
            if hasattr(self, "_live_meta_lock"):
                with self._live_meta_lock:
                    self._live_display_meta = {}

    def list_all_speakers(self) -> list[dict[str, Any]]:
        ap = self.airplay_sender.list_speakers()
        bt = self.backend.list_bluetooth_speakers()
        hdmi = self.backend.list_hdmi_speakers()
        merged = hdmi + ap + bt
        merged.sort(
            key=lambda x: (
                0 if x.get("type") in {"HDMI TV", "Lokal Pi"} else (1 if x.get("selected") else 2),
                0 if x.get("type") == "HDMI TV" else (1 if x.get("type") == "Bluetooth" else 2),
                str(x.get("name") or "").lower(),
            )
        )
        with self._lock:
            self._cec_rooms_cache = [dict(sp) for sp in merged]
        return merged

    def _is_downstream_owntone_airplay_locked(self) -> bool:
        """Sann når denne Pi-en mottar AirPlay-strøm fra en annen Midio/OwnTone-boks (skal kun spilles lokalt/BT, aldri videresendes i sløyfe)."""
        if not self.playing or self.source != "airplay":
            return False
        ua = (self.inbound_user_agent or "").lower()
        return "owntone" in ua or "forked-daapd" in ua

    def _is_video_bus_unity_gain(self) -> bool:
        """Sann når lokal PipeWire multirom-buss (midio_input_bus) styrer volum/mute per fysisk utgang."""
        fn = getattr(self.backend, "_is_pipewire_bus_active", None)
        return bool(callable(fn) and fn())

    def _active_engine_targets(self) -> tuple[bool, bool]:
        """Returnerer (want_airplay_owntone, want_local_mpv_pipewire).

        - Kun Pi / HDMI / Bluetooth (ingen AirPlay 2): (False, True)
        - Kun AirPlay 2 (ingen HDMI, ingen BT): (True, False)
        - AirPlay 2 + TV (HDMI) / Bluetooth med OwnTone Master-synk (midio_owntone_out): (True, False) -> 100 % synkront!
        - AirPlay 2 + TV (HDMI) / Bluetooth (fallback uten OwnTone PulseAudio): (True, True) -> Unified PCM Bus
        """
        with self._lock:
            downstream_receiver = self._is_downstream_owntone_airplay_locked()
            vid_active_now = bool(
                (self.playing and self.source == "video")
                or getattr(self.video, "_active_media_kind", "") == "video"
            )
            tv_mode_now = (
                self._active_tv_movie.get("tv_audio_mode")
                if isinstance(self._active_tv_movie, dict)
                else self.movies.get_config().get("tv_audio_mode", "hdmi")
            )
            streaming_hdmi_only = bool(
                self._active_tv_streaming is not None
                and str(self._active_tv_streaming.get("tv_audio_mode") or "hdmi") != "multiroom"
            )
            hdmi_only_video = bool(
                (vid_active_now and tv_mode_now == "hdmi")
                or streaming_hdmi_only
            )
            is_muted = bool(self.muted)
        if downstream_receiver or hdmi_only_video:
            self.backend.set_owntone_sync_bus_active(False)
            self.backend.set_remote_airplay_active(False)
            if self.airplay_sender.is_available():
                self.airplay_sender.set_local_sync_output(selected=False)
            return False, True

        want_airplay = self.airplay_sender.is_available() and self.airplay_sender.has_selected_remote_speakers()
        has_local_extra = self.backend.has_selected_bluetooth_speakers() or self.backend.has_selected_hdmi_speaker()

        if want_airplay and has_local_extra and self.airplay_sender.has_local_sync_output():
            self.backend.set_remote_airplay_active(True)
            if self.backend.set_owntone_sync_bus_active(True):
                sync_cfg = self.backend.get_audio_sync_config()
                ok_sync = self.airplay_sender.set_local_sync_output(
                    selected=True,
                    volume=(0 if is_muted else 100),
                    offset_ms=int(sync_cfg.get("owntone_offset_ms", 0)),
                )
                if ok_sync:
                    return True, False
            self.backend.set_owntone_sync_bus_active(False)

        self.backend.set_owntone_sync_bus_active(False)
        self.backend.set_remote_airplay_active(want_airplay)
        if self.airplay_sender.is_available():
            self.airplay_sender.set_local_sync_output(selected=False)
        want_local = (not want_airplay) or has_local_extra
        return want_airplay, want_local

    @staticmethod
    def _is_owntone_native_uri(uri: str) -> bool:
        """OwnTone /api/queue/items/add godtar KUN library:* og spotify:* (aldri rå http://, https:// eller file://)."""
        return str(uri or "").strip().startswith(("library:", "spotify:"))

    def _start_internal_playback_io_locked(
        self,
        ap_target: str,
        loc_target: str,
        want_airplay: bool,
        want_local: bool,
        vol: int,
        muted: bool,
        start_sec: int = 0,
        active_src: str = "radio",
    ) -> tuple[bool, bool]:
        """Starter intern avspilling. Alle http(s)://- og file://-strømmer dekodes via mpv -> midio_live_bridge -> OwnTone."""
        self._last_play_start_ts = time.time()
        enforce_saved = active_src != "alarm"
        is_owntone_native = self._is_owntone_native_uri(ap_target)
        # Synkron multi-rom (AirPlay 2 + HDMI TV / Bluetooth), ELLER enhver ikke-library URI (nettradio, podkast, NAS HTTP, lokal fil):
        if want_airplay and loc_target and (want_local or not is_owntone_native):
            ok_loc = self.backend.play_stream(loc_target, volume=100, muted=False, loop=False, start_sec=start_sec)
            pipe_uri = self.airplay_sender.ensure_bridge_pipe_uri()
            ok_bridge = False
            if ok_loc and pipe_uri and self.backend.start_inbound_pipe_feeder(self.airplay_sender.bridge_fifo_path):
                ok_bridge = self.airplay_sender.play_stream(
                    pipe_uri,
                    volume=(0 if muted else vol),
                    enforce_saved_volumes=enforce_saved,
                )
                if not ok_bridge:
                    self.backend.stop_inbound_pipe_feeder()
            if not (ok_loc and ok_bridge) and ok_loc and not want_local:
                self.backend.stop_radio()
            return (ok_loc and ok_bridge), ok_bridge

        # Kun AirPlay 2 ELLER kun lokal HDMI/Bluetooth
        self.backend.stop_inbound_pipe_feeder()
        ok_ap = True
        ok_loc = True
        if want_airplay and ap_target:
            ok_ap = self.airplay_sender.play_stream(
                ap_target,
                volume=(0 if muted else vol),
                enforce_saved_volumes=enforce_saved,
            )
            if ok_ap and start_sec > 5 and active_src in {"podcast", "library"}:
                self.airplay_sender.seek_relative(start_sec)
        else:
            self.airplay_sender.stop()

        if want_local and loc_target:
            ok_loc = self.backend.play_stream(loc_target, volume=vol, muted=muted, loop=False, start_sec=start_sec)
        else:
            self.backend.stop_radio()

        ok = ok_ap if want_airplay else ok_loc
        return ok, False

    def _reconcile_live_output_engines(self) -> None:
        """Starter/stopper AirPlay 2 (OwnTone), synkron multirom PCM-bro og lokal PipeWire/HDMI/BT sømløst midt i avspilling."""
        try:
            self._reconcile_live_output_engines_inner()
        finally:
            self._sync_tv_streaming_lipsync_file()
            self._sync_audio_meter_tap()

    def _reconcile_live_output_engines_inner(self) -> None:
        want_airplay, want_local = self._active_engine_targets()
        with self._lock:
            if (
                self.source == "video"
                and isinstance(self._active_tv_movie, dict)
                and self._active_tv_movie.get("tv_audio_mode") == "hdmi"
            ):
                want_airplay = False
        sdr_mode = self.rtlsdr.status().get("active_mode")
        ss_active = bool(self.atmosphere.soundscape.status().get("active"))
        with self._lock:
            active_src = self.source
            is_playing = self.playing
            streaming_multiroom = bool(
                isinstance(self._active_tv_streaming, dict)
                and self._active_tv_streaming.get("tv_audio_mode") == "multiroom"
            )
            is_fm_bus = active_src == "dab_fm" and sdr_mode == "fm"
            is_standalone_ss = (not is_playing or active_src == "idle") and ss_active
            is_inbound_ext = is_standalone_ss or streaming_multiroom or (
                is_playing
                and (
                    active_src in {"airplay", "spotify", "bluetooth", "line_in", "screencast", "webrtc", "miracast", "video", "cd", "audiobook"}
                    or is_fm_bus
                )
            )
            is_live_internal = (
                is_playing
                and (active_src in {"radio", "podcast", "library", "nas", "alarm"} or (active_src == "dab_fm" and not is_fm_bus))
                and not self.alarm_fallback_active
            )
            was_bridge = self.inbound_airplay_bridge_active
            vol, muted = self.volume, self.muted

            if not is_inbound_ext and not is_live_internal:
                self.inbound_airplay_bridge_active = False
                self.using_airplay_sender = want_airplay
                self.using_local_backend = False
                if not was_bridge:
                    return

        # 1. Innkommende / buss-basert strømming (CD 2x PCM, Nordisk Lydlandskap alene, AirPlay 2, Spotify, Bluetooth, Line-In, FM SDR, /cast, Miracast, HDMI-video):
        #    PipeWire (midio_input_bus) ruter allerede synkront til HDMI/Bluetooth; her videresendes
        #    PCM-strømmen sanntids til OwnTone FIFO dersom ett eller flere eksterne AirPlay 2-rom er valgt!
        if is_inbound_ext:
            with self._playback_io_lock:
                ss_still = bool(self.atmosphere.soundscape.status().get("active"))
                with self._lock:
                    stream_mr_still = bool(
                        isinstance(self._active_tv_streaming, dict)
                        and self._active_tv_streaming.get("tv_audio_mode") == "multiroom"
                    )
                    still_ext = (
                        ((not self.playing or self.source == "idle") and ss_still)
                        or stream_mr_still
                        or (
                            self.playing
                            and (
                                self.source in {"airplay", "spotify", "bluetooth", "line_in", "screencast", "webrtc", "miracast", "video", "cd", "audiobook"}
                                or (self.source == "dab_fm" and self.rtlsdr.status().get("active_mode") == "fm")
                            )
                        )
                    )
                    vol, muted = self.volume, self.muted
                if not still_ext:
                    self.backend.stop_inbound_pipe_feeder()
                    if was_bridge and not self.playing:
                        self.airplay_sender.stop()
                    with self._lock:
                        self.inbound_airplay_bridge_active = False
                    return

                if want_airplay:
                    feeder_alive = self.backend.is_inbound_pipe_feeder_active()
                    owntone_playing = (
                        self.airplay_sender.ensure_playing()
                        if (was_bridge and feeder_alive)
                        else False
                    )
                    ok_bridge = bool(was_bridge and feeder_alive and owntone_playing)
                    if not ok_bridge:
                        pipe_uri = self.airplay_sender.ensure_bridge_pipe_uri()
                        if pipe_uri and self.backend.start_inbound_pipe_feeder(self.airplay_sender.bridge_fifo_path):
                            ok_bridge = self.airplay_sender.play_stream(pipe_uri, volume=(0 if muted else vol))
                            if ok_bridge and (active_src == "video" or stream_mr_still):
                                # Tøm PCM som samlet seg opp mens OwnTone utførte AirPlay 2 RTSP-oppkobling
                                self.backend.flush_inbound_pipe_feeder()
                            elif not ok_bridge:
                                self.backend.stop_inbound_pipe_feeder()
                    if not ok_bridge:
                        self.backend.set_owntone_sync_bus_active(False)
                        self.backend.set_remote_airplay_active(False)
                    with self._lock:
                        self.inbound_airplay_bridge_active = ok_bridge
                        self.using_airplay_sender = ok_bridge
                        self.using_local_backend = False
                        self._bump_rev_locked()
                else:
                    self.backend.stop_inbound_pipe_feeder()
                    if was_bridge:
                        self.airplay_sender.stop()
                    with self._lock:
                        self.inbound_airplay_bridge_active = False
                        self.using_airplay_sender = False
                        self.using_local_backend = False
                        self._bump_rev_locked()

                # Synkroniser automatisk mpv leppesynk-forsinkelse når en TV-film / DVD spiller og AirPlay 2 slås av/på
                apply_vid_delay: float | None = None
                apply_bus_comp: float = 0.0
                bus_unity_now = self._is_video_bus_unity_gain()
                with self._lock:
                    if self.playing and self.source == "video" and isinstance(self._active_tv_movie, dict):
                        ap_on = bool(self.inbound_airplay_bridge_active)
                        t_mode = str(self._active_tv_movie.get("tv_audio_mode") or "hdmi")
                        cfg_d = float(self.movies.get_config().get("airplay_lipsync_delay_sec", -2.20))
                        eff_d = cfg_d if (t_mode == "airplay_lipsync" and ap_on) else 0.0
                        apply_bus_comp = -0.030 if (bus_unity_now and not ap_on) else 0.0
                        self._active_tv_movie["airplay_active"] = ap_on
                        self._active_tv_movie["configured_delay_sec"] = cfg_d
                        if float(self._active_tv_movie.get("audio_delay_sec", 0.0)) != eff_d:
                            self._active_tv_movie["audio_delay_sec"] = eff_d
                            apply_vid_delay = eff_d
                        self._bump_rev_locked()
                if apply_vid_delay is not None:
                    self.video.set_audio_delay(apply_vid_delay, bus_latency_comp_sec=apply_bus_comp)
            return

        if not is_live_internal:
            with self._playback_io_lock:
                self.backend.stop_inbound_pipe_feeder()
                if was_bridge:
                    self.airplay_sender.stop()
            return

        # 2. Intern avspilling (Radio, Podkast, Lokalt FLAC-bibliotek, Alarm)
        with self._lock:
            url = self.active_stream_url
            if active_src == "alarm" and not url and self.current_station:
                url = str(self.current_station.get("stream_url") or "")
            lib_uri = self.current_library_uri
            lib_path = self.current_library_path
            was_airplay = self.using_airplay_sender
            was_local = self.using_local_backend
            vol, muted = self.volume, self.muted
            pos = self.media_position_sec if active_src in {"podcast", "library", "nas", "cd"} else 0

        ap_target = lib_uri if active_src in {"library", "nas"} else url
        loc_target = (lib_path or url) if active_src in {"library", "nas"} else url
        is_owntone_native = self._is_owntone_native_uri(ap_target)
        want_unified_bridge = bool(want_airplay and loc_target and (want_local or not is_owntone_native))

        with self._playback_io_lock:
            if want_unified_bridge:
                feeder_alive = self.backend.is_inbound_pipe_feeder_active()
                if not (was_local or was_bridge):
                    self.backend.play_stream(loc_target, volume=100, muted=False, loop=False, start_sec=pos)
                else:
                    self.backend.mpv.set_volume(100, False)
                if not was_bridge or not feeder_alive:
                    pipe_uri = self.airplay_sender.ensure_bridge_pipe_uri()
                    ok_bridge = False
                    if pipe_uri and self.backend.start_inbound_pipe_feeder(self.airplay_sender.bridge_fifo_path):
                        ok_bridge = self.airplay_sender.play_stream(pipe_uri, volume=(0 if muted else vol))
                        if not ok_bridge:
                            self.backend.stop_inbound_pipe_feeder()
                else:
                    ok_bridge = True
                with self._lock:
                    self.inbound_airplay_bridge_active = ok_bridge
                    self.using_airplay_sender = ok_bridge
                    self.using_local_backend = want_local
                    self._bump_rev_locked()
                return

            # Ikke lenger samkjørt bro-modus (enten kun AirPlay 2 med library:* URI ELLER kun lokal HDMI/BT)
            if was_bridge:
                self.backend.stop_inbound_pipe_feeder()
                if not want_airplay:
                    self.airplay_sender.stop()

            ok_ap = True
            if want_airplay and (not was_airplay or was_bridge) and ap_target and is_owntone_native:
                ok_ap = self.airplay_sender.play_stream(ap_target, volume=(0 if muted else vol))
                if ok_ap and pos > 5 and active_src in {"podcast", "library", "nas"}:
                    self.airplay_sender.seek_relative(pos)
                elif not ok_ap:
                    logger.warning("OwnTone play_stream feilet under omruting; beholder lokal HDMI/BT-avspilling")
                    self.backend.set_owntone_sync_bus_active(False)
                    self.backend.set_remote_airplay_active(False)
                    want_airplay = False
                    want_local = True
            elif not want_airplay and was_airplay:
                self.airplay_sender.stop()

            if want_local and not (was_local or was_bridge) and loc_target:
                self.backend.play_stream(loc_target, volume=vol, muted=muted, loop=False, start_sec=pos)
            elif want_local and (was_local or was_bridge):
                self.backend.set_master_volume(vol, muted)
            elif not want_local and (was_local or was_bridge):
                self.backend.stop_radio()

            with self._lock:
                self.inbound_airplay_bridge_active = False
                self.using_airplay_sender = want_airplay
                self.using_local_backend = want_local
                self._bump_rev_locked()

    def play_station(self, station: dict[str, Any]) -> dict[str, Any]:
        url = str(station.get("stream_url", "")).strip()
        if not url:
            return {"ok": False, "error": "Mangler strømme-URL"}

        want_airplay, want_local = self._active_engine_targets()

        with self._lock:
            self._interrupt_previous_locked("radio")
            self.source = "radio"
            self.playing = True
            self.active_stream_url = url
            self.using_airplay_sender = want_airplay
            self.using_local_backend = want_local
            self.current_station = {
                "id": station.get("id"),
                "slug": station.get("slug", ""),
                "name": station.get("name", "Nettradio"),
                "subtitle": station.get("subtitle", ""),
                "stream_url": url,
                "category": station.get("category", "nrk"),
                "region": station.get("region", ""),
                "nrk_channel_id": station.get("nrk_channel_id", ""),
                "logo_filename": station.get("logo_filename", ""),
                "accent_color": station.get("accent_color", "#f59e0b"),
                "codec": station.get("codec", "AAC"),
                "bitrate": station.get("bitrate", 192),
            }
            self.track_title = str(station.get("subtitle", "")).strip() or "Kobler til strøm..."
            self.track_artist = str(station.get("name", ""))
            self.track_album = str(station.get("region", ""))
            self.artwork_file = ""
            vol = self.volume
            muted = self.muted
            play_gen = self._fade_generation

        with self._playback_io_lock:
            with self._lock:
                if self._fade_generation != play_gen:
                    return {"ok": True, "status": self.get_status()}
            ok, bridge_on = self._start_internal_playback_io_locked(
                ap_target=url,
                loc_target=url,
                want_airplay=want_airplay,
                want_local=want_local,
                vol=vol,
                muted=muted,
                start_sec=0,
                active_src="radio",
            )
        with self._lock:
            self.inbound_airplay_bridge_active = bridge_on if ok else False
            if not ok and self.source == "radio":
                self.playing = False
                self.source = "idle"
            self._bump_rev_locked()
        return {"ok": ok, "status": self.get_status()}

    def play_podcast_episode(self, episode: dict[str, Any]) -> dict[str, Any]:
        url = str(episode.get("audio_url") or "").strip()
        if not url:
            return {"ok": False, "error": "Mangler lydfil-URL for episode."}

        start_sec = max(0, int(episode.get("start_sec") or 0))
        dur_sec = max(0, int(episode.get("duration_sec") or 0))
        want_airplay, want_local = self._active_engine_targets()

        with self._lock:
            self._interrupt_previous_locked("podcast")
            self.source = "podcast"
            self.playing = True
            self.active_stream_url = url
            self.using_airplay_sender = want_airplay
            self.using_local_backend = want_local
            self.current_station = {
                "slug": str(episode.get("feed_slug") or ""),
                "name": str(episode.get("feed_title") or "Podkast"),
                "logo_filename": str(episode.get("logo_filename") or ""),
                "codec": "PODKAST",
                "bitrate": 192,
            }
            persistent_url = str(episode.get("persistent_url") or url).strip() or url
            self.current_podcast = {
                "episode_uid": str(episode.get("episode_uid") or ""),
                "feed_id": episode.get("feed_id"),
                "feed_title": str(episode.get("feed_title") or "Podkast"),
                "episode_title": str(episode.get("title") or "Episode"),
                "audio_url": persistent_url,
            }
            self.media_position_sec = start_sec
            self.media_duration_sec = dur_sec
            self.track_artist = str(episode.get("feed_title") or "Norsk Podkast")
            self.track_title = str(episode.get("title") or "Episode")
            self.track_album = str(episode.get("subtitle") or "")
            self.artwork_file = ""
            vol, muted = self.volume, self.muted
            play_gen = self._fade_generation
            self._bump_rev_locked()

        with self._playback_io_lock:
            with self._lock:
                if self._fade_generation != play_gen:
                    return {"ok": True, "status": self.get_status()}
            ok, bridge_on = self._start_internal_playback_io_locked(
                ap_target=url,
                loc_target=url,
                want_airplay=want_airplay,
                want_local=want_local,
                vol=vol,
                muted=muted,
                start_sec=start_sec,
                active_src="podcast",
            )
        with self._lock:
            self.inbound_airplay_bridge_active = bridge_on if ok else False
            if not ok and self.source == "podcast":
                self.playing = False
                self.source = "idle"
            self._bump_rev_locked()
        return {"ok": ok, "status": self.get_status()}

    def _resolve_library_track_artwork(self, local_path: str) -> str:
        """Henter cover.jpg / folder.jpg fra mappen eller innebygd FLAC/MP3-omslag til /run/midio."""
        if not local_path or not os.path.isfile(local_path):
            return ""
        run_dir = Path("/run/midio")
        if not run_dir.is_dir():
            return ""
        out_file = run_dir / f"lib_cover_{int(time.time() * 1000) % 100000}.jpg"
        track_dir = Path(local_path).parent
        for cand_name in ("cover.jpg", "cover.jpeg", "cover.png", "cover.webp", "folder.jpg", "front.jpg", "album.jpg"):
            cand = track_dir / cand_name
            if cand.is_file() and cand.stat().st_size <= 8 * 1024 * 1024:
                out_ext = cand.suffix.lower() or ".jpg"
                dst = out_file.with_suffix(out_ext)
                try:
                    for old in run_dir.glob("lib_cover_*"):
                        old.unlink(missing_ok=True)
                    shutil.copyfile(cand, dst)
                    return str(dst)
                except OSError:
                    break
        ffmpeg_bin = shutil.which("ffmpeg")
        if ffmpeg_bin:
            try:
                for old in run_dir.glob("lib_cover_*"):
                    old.unlink(missing_ok=True)
                subprocess.run(
                    [ffmpeg_bin, "-y", "-loglevel", "error", "-i", local_path, "-an", "-vframes", "1", str(out_file)],
                    timeout=2.5,
                    check=False,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                if out_file.is_file() and out_file.stat().st_size > 256:
                    return str(out_file)
            except (OSError, subprocess.SubprocessError):
                pass
        return ""

    def play_library_track(self, track: dict[str, Any]) -> dict[str, Any]:
        uri = str(track.get("uri") or "").strip()
        local_path = str(track.get("path") or "").strip()
        if not uri and not local_path:
            return {"ok": False, "error": "Mangler filsti eller biblioteks-URI."}

        art_path = self._resolve_library_track_artwork(local_path)
        want_airplay, want_local = self._active_engine_targets()
        if not local_path and self.airplay_sender.is_available():
            want_airplay = True
            want_local = False

        with self._lock:
            self._interrupt_previous_locked("library")
            self.source = "library"
            self.playing = True
            self.active_stream_url = uri or local_path
            self.current_library_path = local_path
            self.current_library_uri = uri
            self.using_airplay_sender = want_airplay
            self.using_local_backend = want_local
            self.current_station = None
            self.media_position_sec = 0
            self.media_duration_sec = max(0, int(track.get("duration_sec") or 0))
            self.track_artist = str(track.get("artist") or "Lokalt Bibliotek")
            self.track_title = str(track.get("title") or "Lydspor")
            self.track_album = str(track.get("album") or track.get("codec") or "FLAC")
            self.artwork_file = art_path
            vol, muted = self.volume, self.muted
            self._bump_rev_locked()

        with self._playback_io_lock:
            ok, bridge_on = self._start_internal_playback_io_locked(
                ap_target=uri,
                loc_target=local_path,
                want_airplay=want_airplay,
                want_local=want_local,
                vol=vol,
                muted=muted,
                start_sec=0,
                active_src="library",
            )
        with self._lock:
            self.inbound_airplay_bridge_active = bridge_on if ok else False
            if not ok and self.source == "library":
                self.playing = False
                self.source = "idle"
            self._bump_rev_locked()
        return {"ok": ok, "status": self.get_status()}

    def seek_media(self, delta_sec: int) -> dict[str, Any]:
        clamped = max(-21600, min(21600, int(delta_sec)))
        with self._lock:
            cur_src = self.source
            cur_pos_now = self.media_position_sec
        if cur_src == "audiobook":
            return self.seek_audiobook_absolute(max(0, cur_pos_now + clamped))
        with self._lock:
            use_multi = self.using_airplay_sender and not self.inbound_airplay_bridge_active
            use_loc = self.using_local_backend or self.inbound_airplay_bridge_active
            self.media_position_sec = max(0, self.media_position_sec + clamped)
            self._media_pos_float = float(self.media_position_sec)
            self._media_pos_sampled_ts = time.time()
            self._bump_rev_locked()
        if cur_src == "video":
            ok = self.video.seek_relative(clamped)
            self._flush_tv_airplay_bridge_if_active()
            with self._lock:
                if isinstance(self._active_tv_movie, dict):
                    self._active_tv_movie["position_sec"] = self.media_position_sec
                self._bump_rev_locked()
        elif cur_src == "cd":
            ok = self.usb_cd.seek_relative(clamped)
        else:
            ok_ap = self.airplay_sender.seek_relative(clamped) if use_multi else False
            ok_loc = self.backend.seek_relative(clamped) if use_loc else False
            ok = ok_ap or ok_loc
        return {"ok": ok, "position_sec": self.media_position_sec, "status": self.get_status()}

    _NAS_SLOT_DIR_RE = re.compile(r"^nas_[a-z0-9]{1,16}$")

    @staticmethod
    def _extract_boot_cache_connections(raw_obj: Any) -> list[dict[str, Any]]:
        if isinstance(raw_obj, dict):
            raw_list = raw_obj.get("connections")
            if isinstance(raw_list, list):
                return [
                    dict(c)
                    for c in raw_list
                    if isinstance(c, dict) and c.get("enabled", True) and c.get("host") and c.get("share")
                ]
            if raw_obj.get("enabled") and raw_obj.get("host") and raw_obj.get("share"):
                return [dict(raw_obj)]
        elif isinstance(raw_obj, list):
            return [
                dict(c)
                for c in raw_obj
                if isinstance(c, dict) and c.get("enabled", True) and c.get("host") and c.get("share")
            ]
        return []

    def _update_nas_boot_cache_file(
        self,
        boot_file: Path,
        cfg: dict[str, Any] | None,
        *,
        connections: list[dict[str, Any]] | None = None,
        remove_slot_id: str = "",
    ) -> None:
        try:
            clean_rm = str(remove_slot_id or "").strip().lower()
            existing: list[dict[str, Any]] = []
            if boot_file.is_file():
                try:
                    existing = self._extract_boot_cache_connections(json.loads(boot_file.read_text(encoding="utf-8")))
                except Exception:
                    existing = []

            if connections is not None:
                final_list = self._extract_boot_cache_connections(connections)
            elif cfg is None:
                if clean_rm:
                    final_list = [
                        c for c in existing if str(c.get("slot_id") or c.get("id") or "").strip().lower() != clean_rm
                    ]
                else:
                    final_list = []
            elif isinstance(cfg.get("connections"), list):
                final_list = self._extract_boot_cache_connections(cfg["connections"])
            elif not cfg.get("enabled"):
                slot_c = str(cfg.get("slot_id") or cfg.get("id") or clean_rm).strip().lower()
                if slot_c:
                    final_list = [
                        c for c in existing if str(c.get("slot_id") or c.get("id") or "").strip().lower() != slot_c
                    ]
                else:
                    final_list = []
            else:
                entry = dict(cfg)
                slot_c = str(entry.get("slot_id") or entry.get("id") or "").strip().lower()
                if slot_c:
                    entry["slot_id"] = slot_c
                    replaced = False
                    final_list = []
                    for prev in existing:
                        prev_slot = str(prev.get("slot_id") or prev.get("id") or "").strip().lower()
                        if prev_slot == slot_c or (
                            not prev_slot
                            and prev.get("host") == entry.get("host")
                            and prev.get("share") == entry.get("share")
                            and str(prev.get("subdir") or "") == str(entry.get("subdir") or "")
                        ):
                            final_list.append(entry)
                            replaced = True
                        else:
                            final_list.append(prev)
                    if not replaced:
                        final_list.append(entry)
                else:
                    final_list = [entry]

            if not final_list:
                boot_file.unlink(missing_ok=True)
                return

            primary = dict(final_list[0])
            payload = {**primary, "enabled": True, "connections": final_list}
            self.state_dir.mkdir(parents=True, exist_ok=True)
            tmp = boot_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.chmod(tmp, 0o600)
            tmp.replace(boot_file)
        except OSError:
            pass

    def _ensure_boot_cache_mounts(self, target_kind: str, *, require_writable: bool = False) -> bool:
        file_map = {
            "audiobooks": self._ab_nas_boot_file,
            "movies": self._movie_nas_boot_file,
            "music": self._music_smb_boot_file,
        }
        bf = file_map.get(target_kind)
        if not bf or not bf.is_file():
            return False
        try:
            conns = self._extract_boot_cache_connections(json.loads(bf.read_text(encoding="utf-8")))
        except Exception:
            return False
        if not conns:
            return False

        if target_kind == "audiobooks":
            st = self.audiobooks.get_nas_mount_status()
            mount_fn = self.audiobooks.mount_nas_share
        elif target_kind == "movies":
            st = self.movies.get_nas_mount_status()
            mount_fn = self.movies.mount_nas_share
        else:
            st = self.get_music_smb_status()
            mount_fn = self.mount_music_smb

        mounts_map = st.get("mounts") if isinstance(st.get("mounts"), dict) else {}
        mounted_any = False
        for c in conns:
            slot = str(c.get("slot_id") or c.get("id") or "").strip().lower()
            cur_m = mounts_map.get(slot) if slot else (mounts_map.get("legacy") or (st if st.get("mounted") else None))
            already_ok = bool(
                isinstance(cur_m, dict)
                and cur_m.get("mounted")
                and not cur_m.get("stale")
                and (not require_writable or cur_m.get("writable", st.get("writable", True)))
            )
            if not already_ok:
                res = mount_fn(c)
                if res.get("ok"):
                    mounted_any = True
        return mounted_any

    # --- Dedikert Lydbok-avspilling (mpv + scaletempo2 + synkron AirPlay 2 PCM-bro) ---
    def _auto_remount_audiobook_nas_on_boot(self) -> None:
        time.sleep(3.5)
        try:
            if self._ensure_boot_cache_mounts("audiobooks"):
                return
            self.audiobooks.start_background_scan(force=False, reason="boot")
        except Exception as exc:
            logger.debug("Auto-remount av lydbok-NAS ved boot feilet: %s", exc)

    def save_audiobook_nas_boot_cache(
        self,
        cfg: dict[str, Any] | None,
        *,
        connections: list[dict[str, Any]] | None = None,
        remove_slot_id: str = "",
    ) -> None:
        self._update_nas_boot_cache_file(
            self._ab_nas_boot_file,
            cfg,
            connections=connections,
            remove_slot_id=remove_slot_id,
        )

    def _auto_remount_movie_nas_on_boot(self) -> None:
        time.sleep(4.2)
        try:
            if self._ensure_boot_cache_mounts("movies", require_writable=True):
                return
            self.movies.start_background_scan(force=False, reason="boot")
        except Exception as exc:
            logger.debug("Auto-remount av film-NAS ved boot feilet: %s", exc)

    def save_movie_nas_boot_cache(
        self,
        cfg: dict[str, Any] | None,
        *,
        connections: list[dict[str, Any]] | None = None,
        remove_slot_id: str = "",
    ) -> None:
        self._update_nas_boot_cache_file(
            self._movie_nas_boot_file,
            cfg,
            connections=connections,
            remove_slot_id=remove_slot_id,
        )

    # --- SMB/CIFS & NFS Musikkbibliotek (/var/lib/midio/owntone-media/SMB) ---
    def _nas_hook_path(self) -> Path:
        cand = Path("/opt/midio/hostd/hooks/manage_audiobook_nas.py")
        if cand.is_file():
            return cand
        return Path(__file__).resolve().parent / "hooks" / "manage_audiobook_nas.py"

    def bump_library_rev(self) -> int:
        with self._lock:
            self.library_rev += 1
            self._bump_rev_locked()
            return self.library_rev

    def _heal_stale_nas_mount_async(self, target_kind: str) -> None:
        """Selvreparerer stale CIFS/NFS-montering i bakgrunnen (remount fra boot-cache, eller ren avmontering)."""
        if self.backend.is_simulator or target_kind not in {"movies", "music"}:
            return
        now_m = time.monotonic()
        with self._lock:
            if (now_m - float(self._last_stale_heal_mono.get(target_kind, 0.0))) < 25.0:
                return
            self._last_stale_heal_mono[target_kind] = now_m

        def _worker() -> None:
            try:
                if target_kind == "movies":
                    st_now = self.movies.get_nas_mount_status()
                    stale_slots = list(st_now.get("stale_slots") or [])
                    remounted = self._ensure_boot_cache_mounts("movies")
                    if not remounted:
                        for s_key in stale_slots:
                            self.movies.unmount_nas_share("" if s_key == "legacy" else s_key)
                elif target_kind == "music":
                    st_now = self.get_music_smb_status()
                    stale_slots = list(st_now.get("stale_slots") or [])
                    remounted = self._ensure_boot_cache_mounts("music")
                    if not remounted:
                        for s_key in stale_slots:
                            self.unmount_music_smb("" if s_key == "legacy" else s_key)
                self.bump_library_rev()
            except Exception as exc:
                logger.debug("Selvreparasjon av stale %s-NAS feilet: %s", target_kind, exc)

        threading.Thread(target=_worker, name=f"heal-stale-{target_kind}", daemon=True).start()

    @classmethod
    def _read_proc_mount_info(cls, mount_point: Path, *, include_free: bool = True) -> dict[str, Any]:
        """Leser monteringsstatus direkte fra /proc/mounts (inkl. <mount_point>/nas_* undermapper) på <0.1 ms."""
        target = str(mount_point)
        prefix = target + "/"
        try:
            lines = Path("/proc/mounts").read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
        mounts: dict[str, dict[str, Any]] = {}
        stale_slots: list[str] = []
        total_free_b = 0
        any_writable = False
        any_live = False
        for ln in lines:
            parts = ln.split()
            if len(parts) < 3:
                continue
            mp = parts[1].replace("\\040", " ")
            slot_key = ""
            if mp == target:
                slot_key = "legacy"
            elif mp.startswith(prefix):
                rel = mp[len(prefix) :]
                if "/" not in rel and cls._NAS_SLOT_DIR_RE.match(rel):
                    slot_key = rel
            if not slot_key:
                continue
            mp_path = Path(mp)
            opts_list = parts[3].split(",") if len(parts) >= 4 else []
            writable = "rw" in opts_list
            stale = False
            free_b = 0
            if include_free:
                try:
                    os.stat(mp_path)
                    if writable:
                        writable = os.access(mp_path, os.W_OK)
                    free_b = int(shutil.disk_usage(mp_path).free)
                except OSError:
                    stale = True
                    writable = False
                    free_b = 0
            if stale:
                stale_slots.append(slot_key)
            else:
                any_live = True
                total_free_b = max(total_free_b, free_b)
                if writable:
                    any_writable = True
            mounts[slot_key] = {
                "mounted": not stale,
                "stale": stale,
                "slot_id": "" if slot_key == "legacy" else slot_key,
                "writable": writable,
                "free_bytes": free_b,
                "source": parts[0].replace("\\040", " "),
                "target": mp,
                "fstype": parts[2],
            }
        if mounts:
            live_list = [m for m in mounts.values() if m.get("mounted")]
            sources = [m["source"] for m in (live_list or list(mounts.values())) if m.get("source")]
            first_fs = (live_list[0] if live_list else next(iter(mounts.values()))).get("fstype", "")
            return {
                "ok": True,
                "mounted": any_live,
                "mounted_count": len(live_list),
                "stale": len(stale_slots) > 0,
                "stale_slots": stale_slots,
                "writable": any_writable,
                "free_bytes": total_free_b,
                "source": sources[0] if sources else "",
                "sources": sources,
                "target": target,
                "fstype": first_fs,
                "mounts": mounts,
            }
        return {
            "ok": True,
            "mounted": False,
            "mounted_count": 0,
            "stale": False,
            "stale_slots": [],
            "writable": False,
            "free_bytes": 0,
            "source": "",
            "sources": [],
            "target": target,
            "fstype": "",
            "mounts": {},
        }

    def get_music_smb_status(self, *, include_free: bool = True) -> dict[str, Any]:
        if self.backend.is_simulator:
            sim_mounts: dict[str, dict[str, Any]] = dict(getattr(self, "_sim_music_smb_mounts", None) or {})
            has_files = self._music_smb_root.is_dir() and any(self._music_smb_root.iterdir())
            legacy_mounted = bool(self._sim_music_smb_mounted or (has_files and not sim_mounts))
            if legacy_mounted and not sim_mounts:
                src0 = self._sim_music_smb_source or "simulator://smb/music"
                sim_mounts = {
                    "legacy": {
                        "mounted": True,
                        "slot_id": "",
                        "writable": True,
                        "source": src0,
                        "target": str(self._music_smb_root),
                        "fstype": "sim",
                    }
                }
            mounted = len(sim_mounts) > 0
            free_b = 0
            if include_free and mounted and self._music_smb_root.is_dir():
                try:
                    free_b = int(shutil.disk_usage(self._music_smb_root).free)
                except OSError:
                    free_b = 0
            sources = [m["source"] for m in sim_mounts.values() if m.get("source")]
            return {
                "ok": True,
                "mounted": mounted,
                "mounted_count": len(sim_mounts),
                "writable": mounted,
                "free_bytes": free_b,
                "target": str(self._music_smb_root),
                "source": sources[0] if sources else "",
                "sources": sources,
                "fstype": "sim" if mounted else "",
                "mounts": sim_mounts,
            }
        return self._read_proc_mount_info(self._music_smb_root, include_free=include_free)

    def _resolve_writable_music_smb_dir(self, preferred_slot_id: str = "") -> Path | None:
        smb_st = self.get_music_smb_status()
        if not smb_st.get("mounted") or not smb_st.get("writable"):
            return None
        mounts = smb_st.get("mounts") if isinstance(smb_st.get("mounts"), dict) else {}
        if preferred_slot_id and preferred_slot_id in mounts:
            cand = Path(str(mounts[preferred_slot_id].get("target") or ""))
            if mounts[preferred_slot_id].get("mounted") and mounts[preferred_slot_id].get("writable") and os.access(cand, os.W_OK):
                return cand
        for info in mounts.values():
            if isinstance(info, dict) and info.get("mounted") and info.get("writable"):
                cand = Path(str(info.get("target") or ""))
                if os.access(cand, os.W_OK):
                    return cand
        if os.access(self._music_smb_root, os.W_OK) and (self.backend.is_simulator or "legacy" in mounts):
            return self._music_smb_root
        return None

    def mount_music_smb(self, cfg: dict[str, Any]) -> dict[str, Any]:
        raw_slot = str(cfg.get("slot_id") or cfg.get("id") or "").strip().lower()
        slot_id = raw_slot if self._NAS_SLOT_DIR_RE.match(raw_slot) else ""
        if self.backend.is_simulator:
            self._music_smb_root.mkdir(parents=True, exist_ok=True)
            target_dir = (self._music_smb_root / slot_id) if slot_id else self._music_smb_root
            target_dir.mkdir(parents=True, exist_ok=True)
            sub = str(cfg.get("subdir") or "").strip("/")
            share_disp = f"{cfg.get('share', '')}/{sub}".strip("/")
            src_str = f"//{cfg.get('host', '')}/{share_disp}"
            auth_m = str(cfg.get("auth_mode") or ("anonymous" if not cfg.get("username") else "credentials"))
            sim_mounts = dict(getattr(self, "_sim_music_smb_mounts", None) or {})
            if slot_id:
                sim_mounts.pop("legacy", None)
                sim_mounts[slot_id] = {
                    "mounted": True,
                    "slot_id": slot_id,
                    "writable": True,
                    "source": src_str,
                    "target": str(target_dir),
                    "fstype": "sim",
                    "auth_mode": auth_m,
                }
            else:
                sim_mounts = {
                    "legacy": {
                        "mounted": True,
                        "slot_id": "",
                        "writable": True,
                        "source": src_str,
                        "target": str(self._music_smb_root),
                        "fstype": "sim",
                        "auth_mode": auth_m,
                    }
                }
            self._sim_music_smb_mounts = sim_mounts
            self._sim_music_smb_mounted = True
            self._sim_music_smb_source = src_str
            with self._lock:
                self._bump_rev_locked()
            return {
                "ok": True,
                "mounted": True,
                "slot_id": slot_id,
                "mounted_count": len(sim_mounts),
                "target": str(target_dir),
                "source": src_str,
                "fstype": "sim",
                "auth_mode": auth_m,
                "mounts": sim_mounts,
            }
        hook = self._nas_hook_path()
        payload = {
            "target": "music",
            "slot_id": slot_id,
            "protocol": str(cfg.get("protocol") or "smb").strip().lower(),
            "auth_mode": str(cfg.get("auth_mode") or "").strip().lower(),
            "host": str(cfg.get("host") or "").strip(),
            "share": str(cfg.get("share") or "").strip(),
            "subdir": str(cfg.get("subdir") or "").strip(),
            "username": str(cfg.get("username") or "").strip(),
            "password": str(cfg.get("password") or ""),
            "domain": str(cfg.get("domain") or "").strip(),
            "smb_version": str(cfg.get("smb_version") or "auto").strip().lower(),
            "uid": os.getuid(),
            "gid": os.getgid(),
        }
        try:
            res = subprocess.run(
                ["sudo", "-n", "/usr/bin/python3", str(hook), "mount"],
                input=json.dumps(payload, ensure_ascii=False),
                capture_output=True,
                text=True,
                timeout=22.0,
                check=False,
            )
            data = json.loads((res.stdout or "{}").strip() or "{}")
            if isinstance(data, dict):
                if data.get("ok"):
                    self.airplay_sender.rescan_local_library()
                    with self._lock:
                        self._bump_rev_locked()
                return data
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            return {"ok": False, "error": f"Kunne ikke montere SMB-musikkmappe: {exc}"}
        return {"ok": False, "error": "Ukjent feil ved SMB-montering."}

    def unmount_music_smb(self, slot_id: str = "") -> dict[str, Any]:
        clean_slot = str(slot_id or "").strip().lower()
        if clean_slot and not self._NAS_SLOT_DIR_RE.match(clean_slot):
            return {"ok": False, "error": "Ugyldig tilkoblings-ID."}
        if self.backend.is_simulator:
            sim_mounts = dict(getattr(self, "_sim_music_smb_mounts", None) or {})
            if clean_slot:
                sim_mounts.pop(clean_slot, None)
                slot_dir = self._music_smb_root / clean_slot
                if slot_dir.is_dir() and not any(slot_dir.iterdir()):
                    slot_dir.rmdir()
            else:
                sim_mounts.clear()
            self._sim_music_smb_mounts = sim_mounts
            self._sim_music_smb_mounted = len(sim_mounts) > 0
            if not self._sim_music_smb_mounted:
                self._sim_music_smb_source = ""
            with self._lock:
                self._bump_rev_locked()
            return self.get_music_smb_status()
        hook = self._nas_hook_path()
        try:
            if clean_slot:
                res = subprocess.run(
                    ["sudo", "-n", "/usr/bin/python3", str(hook), "mount"],
                    input=json.dumps({"action": "unmount_slot", "target": "music", "slot_id": clean_slot}, ensure_ascii=False),
                    capture_output=True,
                    text=True,
                    timeout=12.0,
                    check=False,
                )
            else:
                res = subprocess.run(
                    ["sudo", "-n", "/usr/bin/python3", str(hook), "unmount", "--target", "music"],
                    capture_output=True,
                    text=True,
                    timeout=10.0,
                    check=False,
                )
            data = json.loads((res.stdout or "{}").strip() or "{}")
            self.airplay_sender.rescan_local_library()
            with self._lock:
                self._bump_rev_locked()
            if isinstance(data, dict):
                return data
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            return {"ok": False, "error": f"Kunne ikke koble fra SMB-musikkmappe: {exc}"}
        return self.get_music_smb_status()

    def browse_nas_directory(self, cfg: dict[str, Any]) -> dict[str, Any]:
        target_key = str(cfg.get("target") or "movies").strip().lower()
        if target_key not in {"music", "audiobooks", "movies"}:
            return {"ok": False, "error": "Ugyldig mål for mappevelger."}
        proto = str(cfg.get("protocol") or "smb").strip().lower()
        if proto not in {"smb", "nfs"}:
            return {"ok": False, "error": "Protokoll må være 'smb' eller 'nfs'."}

        if self.backend.is_simulator:
            from hostd.hooks.manage_audiobook_nas import (
                _SHARE_RE,
                _natural_sort_key,
                _resolve_nas_ip,
                parse_smb_location_fields,
                scan_local_browse_directory,
            )

            norm_host, norm_share, norm_subdir = parse_smb_location_fields(
                str(cfg.get("host") or ""),
                str(cfg.get("share") or ""),
                str(cfg.get("subdir") or ""),
            )
            if bool(cfg.get("list_shares")):
                norm_share = ""
                norm_subdir = ""
            try:
                _resolve_nas_ip(norm_host)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}

            sim_server_root = self.state_dir / "sim-remote-nas" / norm_host
            if not sim_server_root.is_dir():
                sim_server_root = self.state_dir / "sim-remote-nas"
            sim_server_root.mkdir(parents=True, exist_ok=True)

            if not norm_share:
                entries = []
                for child in sorted(sim_server_root.iterdir(), key=lambda p: _natural_sort_key(p.name)):
                    if child.is_dir() and not child.name.startswith("."):
                        disp = ("/" + child.name) if proto == "nfs" else child.name
                        entries.append(
                            {
                                "kind": "share",
                                "name": disp,
                                "share": child.name,
                                "subdir": "",
                                "comment": "",
                                "already_mounted": False,
                            }
                        )
                return {
                    "ok": True,
                    "mode": "shares",
                    "target": target_key,
                    "protocol": proto,
                    "host": norm_host,
                    "share": "",
                    "subdir": "",
                    "parent_subdir": None,
                    "entries": entries,
                }

            combined_share = f"{norm_share}/{norm_subdir}".strip("/") if norm_subdir else norm_share
            if (
                not combined_share
                or ".." in combined_share.split("/")
                or any(ord(ch) < 32 for ch in combined_share)
                or not _SHARE_RE.match(combined_share)
            ):
                return {"ok": False, "error": "Ugyldig delt mappenavn eller undermappe."}
            share_root = sim_server_root / norm_share
            if not share_root.is_dir():
                return {"ok": False, "error": f"Fant ikke den delte mappen «{norm_share}» på serveren."}
            try:
                return scan_local_browse_directory(
                    share_root,
                    norm_subdir,
                    target_key=target_key,
                    norm_host=norm_host,
                    norm_share=norm_share,
                    proto=proto,
                )
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}

        hook = self._nas_hook_path()
        payload = {
            "action": "browse",
            "target": target_key,
            "protocol": proto,
            "list_shares": bool(cfg.get("list_shares", False)),
            "auth_mode": str(cfg.get("auth_mode") or "").strip().lower(),
            "host": str(cfg.get("host") or "").strip(),
            "share": str(cfg.get("share") or "").strip(),
            "subdir": str(cfg.get("subdir") or "").strip(),
            "username": str(cfg.get("username") or "").strip(),
            "password": str(cfg.get("password") or ""),
            "domain": str(cfg.get("domain") or "").strip(),
            "smb_version": str(cfg.get("smb_version") or "auto").strip().lower(),
            "uid": os.getuid(),
            "gid": os.getgid(),
        }
        try:
            res = subprocess.run(
                ["sudo", "-n", "/usr/bin/python3", str(hook), "mount"],
                input=json.dumps(payload, ensure_ascii=False),
                capture_output=True,
                text=True,
                timeout=24.0,
                check=False,
            )
            data = json.loads((res.stdout or "{}").strip() or "{}")
            if isinstance(data, dict) and ("ok" in data):
                return data
            err_fb = (res.stderr or res.stdout or "").strip()[:200]
            return {"ok": False, "error": err_fb or "Kunne ikke bla i nettverksmappen."}
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            return {"ok": False, "error": f"Kunne ikke bla i nettverksmappen: {exc}"}

    def _auto_remount_music_smb_on_boot(self) -> None:
        time.sleep(4.0)
        try:
            if self._ensure_boot_cache_mounts("music", require_writable=True):
                return
            self.airplay_sender.rescan_local_library()
            self._media_scan_cfg["last_music_scan_ts"] = int(time.time())
        except Exception as exc:
            logger.debug("Auto-remount av musikk-SMB ved boot feilet: %s", exc)

    # --- Sletting og Flytting av Sanger mellom Lokal lagring og NAS (/var/lib/midio/owntone-media <-> SMB) ---
    _ALLOWED_MUSIC_MANAGE_EXTS = {
        ".flac", ".mp3", ".m4a", ".wav", ".ogg", ".opus",
        ".aac", ".alac", ".aiff", ".aif", ".ape", ".wv", ".dsf", ".dff",
    }

    def _resolve_managed_music_file(self, raw_path: str) -> tuple[Path, Path, Path, bool]:
        """Validerer at lydfilen ligger trygt innenfor musikkroten, og returnerer `(src_res, media_root_res, smb_root_res, is_nas)`."""
        clean = (raw_path or "").strip()
        if not clean:
            raise ValueError("Mangler filsti for lydsporet.")
        media_root = self.airplay_sender.media_dir
        media_root.mkdir(parents=True, exist_ok=True)
        media_root_res = media_root.resolve(strict=True)
        smb_root = self._music_smb_root
        smb_root_res = smb_root.resolve(strict=False)

        if clean.startswith("/srv/media/"):
            cand = media_root / clean[len("/srv/media/"):]
        elif clean.startswith("/"):
            cand = Path(clean)
        else:
            cand = media_root / clean

        if cand.is_symlink():
            raise ValueError("Symlinker kan ikke endres eller slettes.")
        try:
            src_res = cand.resolve(strict=True)
        except OSError as exc:
            raise ValueError("Lydfilen finnes ikke lenger på disken.") from exc

        if not src_res.is_file() or not src_res.is_relative_to(media_root_res):
            raise ValueError("Ugyldig filsti utenfor musikkbiblioteket.")
        if src_res.name.startswith(".") or src_res.suffix.lower() not in self._ALLOWED_MUSIC_MANAGE_EXTS:
            raise ValueError("Filtypen kan ikke endres eller slettes herfra.")

        is_nas = src_res.is_relative_to(smb_root_res)
        return src_res, media_root_res, smb_root_res, is_nas

    @classmethod
    def _cleanup_empty_music_dirs(cls, start_dir: Path, stop_root: Path) -> None:
        try:
            stop_res = stop_root.resolve()
            cur = start_dir.resolve()
            while cur != stop_res and cur.is_relative_to(stop_res):
                if cur.parent == stop_res and cls._NAS_SLOT_DIR_RE.match(cur.name):
                    break
                if any(cur.iterdir()):
                    break
                cur.rmdir()
                cur = cur.parent
        except OSError:
            pass

    def delete_library_track(self, raw_path: str) -> dict[str, Any]:
        clean_in = (raw_path or "").strip()
        try:
            src_res, media_root_res, smb_root_res, is_nas = self._resolve_managed_music_file(raw_path)
        except ValueError as exc:
            # Hvis sangen allerede er fjernet på disken, oppdater biblioteket og returner ok så visningen synkroniseres!
            if "finnes ikke lenger" in str(exc) and clean_in:
                self.airplay_sender.rescan_local_library()
                self.bump_library_rev()
                return {"ok": True, "deleted_name": Path(clean_in).name, "already_deleted": True}
            return {"ok": False, "error": str(exc)}

        if is_nas:
            smb_st = self.get_music_smb_status()
            if not smb_st.get("mounted"):
                return {"ok": False, "error": "NAS-musikkmappen er ikke tilkoblet."}
            if not smb_st.get("writable") or not os.access(src_res.parent, os.W_OK):
                return {
                    "ok": False,
                    "error": "NAS-musikkmappen er skrivebeskyttet på nettverksserveren. Gi skrivetilgang (Read/Write) på NAS-delingen.",
                }

        with self._lock:
            is_cur = self.playing and self.source in {"library", "nas"} and self.current_library_path == str(src_res)
        if is_cur:
            self.stop_all()

        # Slett også tilhørende .lrc-tekstfil med samme filstamme dersom den finnes
        lrc_cand = src_res.with_suffix(".lrc")
        stop_root = smb_root_res if is_nas else media_root_res
        try:
            src_res.unlink()
            if lrc_cand.is_file() and not lrc_cand.is_symlink():
                lrc_cand.unlink(missing_ok=True)
            # Hvis dette var siste sang i en albummappe og kun cover.jpg står igjen, fjern cover.jpg så tom mappe ryddes rent
            remaining = [p for p in src_res.parent.iterdir()] if src_res.parent.is_dir() else []
            if len(remaining) == 1 and remaining[0].is_file() and remaining[0].name.lower() in {"cover.jpg", "folder.jpg"}:
                remaining[0].unlink(missing_ok=True)
            self._cleanup_empty_music_dirs(src_res.parent, stop_root)
        except PermissionError:
            return {
                "ok": False,
                "error": "Tilgang avvist ved sletting. Sjekk at NAS-delingen tillater skriving og sletting.",
            }
        except OSError as exc:
            return {"ok": False, "error": f"Kunne ikke slette lydfilen: {exc}"}

        self.airplay_sender.rescan_local_library()
        self.bump_library_rev()
        return {"ok": True, "deleted_name": src_res.name, "was_nas": is_nas}

    def move_library_track(self, raw_path: str, target_storage: str) -> dict[str, Any]:
        dest_kind = str(target_storage or "").strip().lower()
        if dest_kind not in {"local", "nas"}:
            return {"ok": False, "error": "Målplassering må være 'local' eller 'nas'."}
        try:
            src_res, media_root_res, smb_root_res, is_nas = self._resolve_managed_music_file(raw_path)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}

        src_kind = "nas" if is_nas else "local"
        if src_kind == dest_kind:
            return {"ok": False, "error": "Sangen ligger allerede på valgt lagringssted."}

        smb_st = self.get_music_smb_status()
        if not smb_st.get("mounted"):
            return {
                "ok": False,
                "error": "NAS-musikkmappe er ikke tilkoblet. Koble til delt mappe under Innstillinger → Lagring først.",
            }
        writable_smb_dir = self._resolve_writable_music_smb_dir()
        if (dest_kind == "nas" and not writable_smb_dir) or (is_nas and not os.access(src_res.parent, os.W_OK)):
            return {
                "ok": False,
                "error": "NAS-musikkmappen er skrivebeskyttet på nettverksserveren. Gi skrivetilgang (Read/Write) på NAS-delingen.",
            }

        src_base = smb_root_res if is_nas else media_root_res
        dst_base = (writable_smb_dir.resolve(strict=False) if writable_smb_dir else smb_root_res) if dest_kind == "nas" else media_root_res
        rel_path = src_res.relative_to(src_base)
        if any(p.startswith(".") or p == ".." for p in rel_path.parts):
            return {"ok": False, "error": "Ugyldig relativ filsti."}
        if dest_kind == "local" and rel_path.parts and rel_path.parts[0].upper() == "SMB":
            rel_path = Path(*rel_path.parts[1:]) if len(rel_path.parts) > 1 else Path(src_res.name)
        if is_nas and len(rel_path.parts) > 1 and self._NAS_SLOT_DIR_RE.match(rel_path.parts[0]):
            rel_path = Path(*rel_path.parts[1:])

        dst_path = (dst_base / rel_path).resolve(strict=False)
        if not dst_path.is_relative_to(dst_base) or (dest_kind == "local" and dst_path.is_relative_to(smb_root_res)):
            return {"ok": False, "error": "Ugyldig målsti."}
        if dst_path.exists():
            suf = 2
            while True:
                cand = dst_path.with_name(f"{dst_path.stem} ({suf}){dst_path.suffix}")
                if not cand.exists():
                    dst_path = cand
                    break
                suf += 1

        try:
            src_size = src_res.stat().st_size
            free_dst = shutil.disk_usage(dst_base).free
            reserve_b = 64 * 1024 * 1024 if not self.backend.is_simulator else 512 * 1024
            if free_dst < src_size + reserve_b:
                where_lbl = "NAS" if dest_kind == "nas" else "lokal lagring"
                return {"ok": False, "error": f"For lite ledig plass på {where_lbl} til å flytte sangen."}
        except OSError as exc:
            return {"ok": False, "error": f"Kunne ikke sjekke lagringsplass: {exc}"}

        with self._lock:
            is_cur = self.playing and self.source in {"library", "nas"} and self.current_library_path == str(src_res)
        if is_cur:
            self.stop_all()

        tmp_dst = dst_path.parent / f".{dst_path.name}.moving.midio_part"
        try:
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_dst.unlink(missing_ok=True)
            with src_res.open("rb") as f_in, tmp_dst.open("wb") as f_out:
                shutil.copyfileobj(f_in, f_out, length=512 * 1024)
                f_out.flush()
                os.fsync(f_out.fileno())
            if tmp_dst.stat().st_size != src_size:
                tmp_dst.unlink(missing_ok=True)
                return {"ok": False, "error": "Størrelseskontroll feilet under kopiering – originalfilen er urørt."}
            os.replace(tmp_dst, dst_path)

            # Kopier/flytt medfølgende .lrc og cover.jpg i samme albummappe
            lrc_src = src_res.with_suffix(".lrc")
            if lrc_src.is_file() and not lrc_src.is_symlink():
                lrc_dst = dst_path.with_suffix(".lrc")
                if not lrc_dst.exists():
                    shutil.copyfile(lrc_src, lrc_dst)
                lrc_src.unlink(missing_ok=True)
            cov_src = src_res.parent / "cover.jpg"
            cov_dst = dst_path.parent / "cover.jpg"
            if cov_src.is_file() and not cov_src.is_symlink() and not cov_dst.exists():
                try:
                    shutil.copyfile(cov_src, cov_dst)
                except OSError:
                    pass

            src_res.unlink()
            remaining = [p for p in src_res.parent.iterdir()] if src_res.parent.is_dir() else []
            if len(remaining) == 1 and remaining[0].is_file() and remaining[0].name.lower() in {"cover.jpg", "folder.jpg"}:
                remaining[0].unlink(missing_ok=True)
            self._cleanup_empty_music_dirs(src_res.parent, src_base)
        except PermissionError:
            tmp_dst.unlink(missing_ok=True)
            return {
                "ok": False,
                "error": "Tilgang avvist på NAS-mappen. Sjekk at NAS-delingen har skrivetilgang (Read/Write).",
            }
        except OSError as exc:
            tmp_dst.unlink(missing_ok=True)
            return {"ok": False, "error": f"Flytting av sang feilet: {exc}"}

        self.airplay_sender.rescan_local_library()
        self.bump_library_rev()
        return {
            "ok": True,
            "moved_name": dst_path.name,
            "new_path": str(dst_path),
            "target_storage": dest_kind,
        }

    def _load_media_scan_config(self) -> None:
        if not self._media_scan_cfg_file.is_file():
            return
        try:
            raw = json.loads(self._media_scan_cfg_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                mode = str(raw.get("interval_mode") or "daily").strip().lower()
                if mode in {"daily", "6h", "1h", "manual"}:
                    self._media_scan_cfg["interval_mode"] = mode
                if raw.get("last_auto_scan_ts"):
                    self._media_scan_cfg["last_auto_scan_ts"] = int(raw["last_auto_scan_ts"])
                if raw.get("last_music_scan_ts"):
                    self._media_scan_cfg["last_music_scan_ts"] = int(raw["last_music_scan_ts"])
        except (OSError, ValueError, TypeError):
            pass

    def _save_media_scan_config(self) -> None:
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            tmp = self._media_scan_cfg_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._media_scan_cfg, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self._media_scan_cfg_file)
        except OSError:
            pass

    def set_media_scan_interval(self, interval_mode: str) -> dict[str, Any]:
        clean = str(interval_mode or "daily").strip().lower()
        if clean not in {"daily", "6h", "1h", "manual"}:
            clean = "daily"
        self._media_scan_cfg["interval_mode"] = clean
        self._save_media_scan_config()
        return self.get_media_scan_status()

    def get_media_scan_status(self) -> dict[str, Any]:
        ab_scan = self.audiobooks.get_scan_status()
        mv_scan = self.movies.get_scan_status()
        last_ab = int(ab_scan.get("last_scan_ts") or 0)
        last_mv = int(mv_scan.get("last_scan_ts") or 0)
        last_mu = int(self._media_scan_cfg.get("last_music_scan_ts") or 0)
        return {
            "ok": True,
            "interval_mode": self._media_scan_cfg.get("interval_mode", "daily"),
            "last_auto_scan_ts": int(self._media_scan_cfg.get("last_auto_scan_ts") or 0),
            "last_scan_ts": max(last_ab, last_mv, last_mu),
            "audiobooks": ab_scan,
            "movies": mv_scan,
            "music": {
                "scanning": bool(self._music_scanning),
                "last_scan_ts": last_mu,
            },
        }

    def trigger_media_scan(self, target: str = "all", reason: str = "manual") -> dict[str, Any]:
        tgt = str(target or "all").strip().lower()
        if tgt not in {"all", "music", "audiobooks", "movies"}:
            tgt = "all"

        def _bg_music_and_remount() -> None:
            try:
                if tgt in {"all", "movies"}:
                    if self._ensure_boot_cache_mounts("movies"):
                        self.movies.start_background_scan(force=True, reason=reason)
                if tgt in {"all", "audiobooks"}:
                    if self._ensure_boot_cache_mounts("audiobooks"):
                        self.audiobooks.start_background_scan(force=True, reason=reason)
                if tgt in {"all", "music"}:
                    self._music_scanning = True
                    self._ensure_boot_cache_mounts("music")
                    self.airplay_sender.rescan_local_library()
                    self._media_scan_cfg["last_music_scan_ts"] = int(time.time())
                    self._save_media_scan_config()
            finally:
                self._music_scanning = False

        if tgt in {"all", "audiobooks"}:
            self.audiobooks.start_background_scan(force=True, reason=reason)
        if tgt in {"all", "movies"}:
            self.movies.start_background_scan(force=True, reason=reason)

        if self.backend.is_simulator:
            _bg_music_and_remount()
        else:
            if tgt in {"all", "music"}:
                self._music_scanning = True
            threading.Thread(target=_bg_music_and_remount, name="midio-media-rescan", daemon=True).start()

        if reason == "scheduled":
            self._media_scan_cfg["last_auto_scan_ts"] = int(time.time())
            self._save_media_scan_config()

        return self.get_media_scan_status()

    def _media_auto_scan_loop(self) -> None:
        # Vent til oppstartsmontering av SMB er ferdig før periodisk planlegger starter
        if self._stop_event.wait(25.0):
            return
        if not self._media_scan_cfg.get("last_auto_scan_ts"):
            self._media_scan_cfg["last_auto_scan_ts"] = int(time.time())
            self._save_media_scan_config()

        interval_map = {
            "1h": 3600,
            "6h": 21600,
            "daily": 86400,
        }
        while not self._stop_event.wait(60.0):
            mode = str(self._media_scan_cfg.get("interval_mode") or "daily").strip().lower()
            period_sec = interval_map.get(mode)
            if not period_sec:
                continue
            last_ts = int(self._media_scan_cfg.get("last_auto_scan_ts") or 0)
            now_ts = int(time.time())
            if (now_ts - last_ts) >= period_sec:
                logger.info("Starter planlagt automatisk skanning av musikk og lydbøker (%s)...", mode)
                self.trigger_media_scan(target="all", reason="scheduled")

    def save_music_smb_boot_cache(
        self,
        cfg: dict[str, Any] | None,
        *,
        connections: list[dict[str, Any]] | None = None,
        remove_slot_id: str = "",
    ) -> None:
        self._update_nas_boot_cache_file(
            self._music_smb_boot_file,
            cfg,
            connections=connections,
            remove_slot_id=remove_slot_id,
        )

    def play_audiobook(
        self,
        *,
        book_uid: str,
        start_sec: int = 0,
        speed: float = 1.0,
        profile_id: int = 1,
        profile_slug: str = "felles",
        profile_name: str = "Felles",
    ) -> dict[str, Any]:
        target = self.audiobooks.resolve_playback_target(book_uid, start_sec)
        if not target:
            return {"ok": False, "error": "Fant ikke lydboken i arkivet."}

        book = target["book"]
        chap = target["chapter"]
        clamped_speed = max(0.75, min(2.0, round(float(speed or 1.0), 2)))
        want_airplay, _want_local = self._active_engine_targets()

        with self._lock:
            self._interrupt_previous_locked("audiobook")
            self.source = "audiobook"
            self.playing = True
            self.active_stream_url = str(target["abs_path"])
            self.using_local_backend = True
            self.using_airplay_sender = want_airplay
            self.current_station = {
                "slug": book["book_uid"],
                "name": book["author"],
                "subtitle": book["title"],
                "codec": str(book.get("codec") or "M4B")[:16],
                "bitrate": 128,
                "accent_color": "#f59e0b",
            }
            self.current_audiobook = {
                "book_uid": book["book_uid"],
                "content_sig": book.get("content_sig") or "",
                "profile_id": int(profile_id or 1),
                "profile_slug": str(profile_slug or "felles")[:64],
                "profile_name": str(profile_name or "Felles")[:80],
                "title": book["title"],
                "author": book["author"],
                "narrator": book.get("narrator") or "",
                "source_kind": book["source_kind"],
                "rel_path": book["rel_path"],
                "cover_id": book.get("cover_id") or "",
                "cover_url": book.get("cover_url") or "",
                "chapter_index": int(chap.get("index") or 0),
                "chapter_title": str(chap.get("title") or book["title"]),
                "chapter_start_sec": int(chap.get("start_sec") or 0),
                "chapter_end_sec": int(chap.get("end_sec") or book["duration_sec"]),
                "chapter_count": int(book.get("chapter_count") or 1),
                "file_index": int(target["file_index"]),
                "file_rel_path": str(target["file_rel_path"]),
                "file_start_sec": int(target["file_start_sec"]),
                "file_position_sec": int(target["file_offset_sec"]),
                "book_position_sec": int(target["book_position_sec"]),
                "book_duration_sec": int(book["duration_sec"]),
                "playback_speed": clamped_speed,
                "completed": False,
            }
            self.media_position_sec = int(target["book_position_sec"])
            self.media_duration_sec = int(book["duration_sec"])
            self._media_pos_float = float(self.media_position_sec)
            self._media_pos_sampled_ts = time.time()
            self._last_play_start_ts = time.time()
            self.track_title = f"{book['title']} · {chap.get('title') or 'Kapittel 1'}"[:200]
            self.track_artist = book["author"][:160]
            self.track_album = (f"Lest av {book['narrator']}" if book.get("narrator") else "Lydbok")[:160]
            self.artwork_file = str(target.get("artwork_file") or "")
            vol, muted = self.volume, self.muted
            self._bump_rev_locked()

        with self._playback_io_lock:
            ok_loc = self.backend.play_stream(
                str(target["abs_path"]),
                volume=(100 if want_airplay else vol),
                muted=(False if want_airplay else muted),
                loop=False,
                start_sec=int(target["file_offset_sec"]),
                speed=clamped_speed,
            )
            ok_bridge = False
            if ok_loc and want_airplay:
                pipe_uri = self.airplay_sender.ensure_bridge_pipe_uri()
                if pipe_uri and self.backend.start_inbound_pipe_feeder(self.airplay_sender.bridge_fifo_path):
                    ok_bridge = self.airplay_sender.play_stream(pipe_uri, volume=(0 if muted else vol))
                    if not ok_bridge:
                        self.backend.stop_inbound_pipe_feeder()
            else:
                self.backend.stop_inbound_pipe_feeder()
                if self.using_airplay_sender:
                    self.airplay_sender.stop()

        with self._lock:
            self.inbound_airplay_bridge_active = ok_bridge
            self.using_airplay_sender = ok_bridge
            self._bump_rev_locked()
        return {"ok": ok_loc, "status": self.get_status()}

    def seek_audiobook_absolute(self, book_position_sec: int) -> dict[str, Any]:
        with self._lock:
            ab = dict(self.current_audiobook) if (self.source == "audiobook" and self.playing and self.current_audiobook) else None
            vol, muted = self.volume, self.muted
            want_airplay = self.inbound_airplay_bridge_active
        if not ab:
            return {"ok": False, "error": "Ingen aktiv lydbok spilles nå."}

        target = self.audiobooks.resolve_playback_target(ab["book_uid"], book_position_sec)
        if not target:
            return {"ok": False, "error": "Fant ikke kapittelposisjon."}

        same_file = int(target["file_index"]) == int(ab.get("file_index", -1))
        if same_file:
            ok = self.backend.seek_absolute(float(target["file_offset_sec"]))
        else:
            with self._playback_io_lock:
                ok = self.backend.play_stream(
                    str(target["abs_path"]),
                    volume=(100 if want_airplay else vol),
                    muted=(False if want_airplay else muted),
                    loop=False,
                    start_sec=int(target["file_offset_sec"]),
                    speed=float(ab.get("playback_speed") or 1.0),
                )

        chap = target["chapter"]
        book = target["book"]
        with self._lock:
            if self.source == "audiobook" and self.current_audiobook:
                self.active_stream_url = str(target["abs_path"])
                self.current_audiobook.update(
                    {
                        "chapter_index": int(chap.get("index") or 0),
                        "chapter_title": str(chap.get("title") or book["title"]),
                        "chapter_start_sec": int(chap.get("start_sec") or 0),
                        "chapter_end_sec": int(chap.get("end_sec") or book["duration_sec"]),
                        "file_index": int(target["file_index"]),
                        "file_rel_path": str(target["file_rel_path"]),
                        "file_start_sec": int(target["file_start_sec"]),
                        "file_position_sec": int(target["file_offset_sec"]),
                        "book_position_sec": int(target["book_position_sec"]),
                    }
                )
                if self.sleep_end_of_chapter:
                    self.sleep_eoc_target_chapter = int(chap.get("index") or 0)
                self.media_position_sec = int(target["book_position_sec"])
                self._media_pos_float = float(self.media_position_sec)
                self._media_pos_sampled_ts = time.time()
                self._last_play_start_ts = time.time()
                self.track_title = f"{book['title']} · {chap.get('title') or ''}"[:200]
                self._bump_rev_locked()
        return {"ok": ok, "position_sec": int(target["book_position_sec"]), "status": self.get_status()}

    def step_audiobook_chapter(self, *, delta: int = 0, chapter_index: int | None = None) -> dict[str, Any]:
        with self._lock:
            ab = dict(self.current_audiobook) if (self.source == "audiobook" and self.playing and self.current_audiobook) else None
        if not ab:
            return {"ok": False, "error": "Ingen aktiv lydbok spilles nå."}
        book = self.audiobooks.get_book(ab["book_uid"])
        if not book:
            return {"ok": False, "error": "Fant ikke lydbokdata."}
        chapters = book.get("chapters") or []
        if not chapters:
            return {"ok": False, "error": "Lydboken har ingen kapitler."}

        cur_idx = int(ab.get("chapter_index") or 0)
        if chapter_index is not None:
            next_idx = max(0, min(len(chapters) - 1, int(chapter_index)))
        elif delta < 0:
            # Hvis man er mer enn 8 sek ut i kapittelet, hopp først til starten av nåværende kapittel
            in_chap_elapsed = int(ab.get("book_position_sec") or 0) - int(ab.get("chapter_start_sec") or 0)
            next_idx = cur_idx if in_chap_elapsed > 8 else max(0, cur_idx - 1)
        else:
            next_idx = max(0, min(len(chapters) - 1, cur_idx + int(delta)))

        return self.seek_audiobook_absolute(int(chapters[next_idx]["start_sec"]))

    def set_audiobook_speed(self, speed: float) -> dict[str, Any]:
        clamped = max(0.75, min(2.0, round(float(speed or 1.0), 2)))
        ok = True
        with self._lock:
            is_ab = self.source == "audiobook" and self.playing and self.current_audiobook is not None
            if is_ab and self.current_audiobook is not None:
                self.current_audiobook["playback_speed"] = clamped
                self._bump_rev_locked()
        if is_ab:
            ok = self.backend.set_playback_speed(clamped)
        return {"ok": ok, "playback_speed": clamped, "status": self.get_status()}

    def _get_now_playing_summary(self) -> str:
        with self._lock:
            if not self.playing or self.source in {"idle", "video", "screencast", "webrtc", "miracast"}:
                return ""
            artist = (self.track_artist or "").strip()
            title = (self.track_title or "").strip()
            if artist and title:
                return f"{artist} – {title}"[:88]
            return (title or artist)[:88]

    @staticmethod
    def _resolve_station_logo_path(logo_filename: str) -> str:
        clean = (logo_filename or "").strip()
        if not clean or "/" in clean or "\\" in clean or ".." in clean:
            return ""
        for base in (Path("/var/lib/midio/logos"), ROOT_DIR / "app" / "static" / "logos"):
            try:
                base_res = base.resolve()
                cand = (base_res / clean).resolve()
                if base_res in cand.parents and cand.is_file():
                    return str(cand)
            except OSError:
                continue
        return ""

    def _media_identity_key_locked(self) -> str:
        st_slug = str((self.current_station or {}).get("slug") or "")
        return f"{self.source}|{st_slug}|{self.active_stream_url}|{self.radio_icy_raw}|{self.track_artist}|{self.track_title}"

    def _live_metadata_worker_loop(self) -> None:
        """Henter sanntids låtmetadata og albumbilder i bakgrunnen for HDMI «Spiller nå» (også uten åpent web-UI)."""
        last_poll_ts = 0.0
        last_identity = ""
        while not self._stop_event.is_set():
            triggered = self._live_meta_event.wait(timeout=4.0)
            self._live_meta_event.clear()
            if self._stop_event.is_set():
                return

            with self._lock:
                is_media = self.playing and self.source in {"radio", "podcast", "library", "airplay", "spotify", "bluetooth", "alarm"}
                if not is_media or self.alarm_fallback_active:
                    with self._live_meta_lock:
                        self._live_display_meta = {}
                    last_identity = ""
                    continue

                identity = self._media_identity_key_locked()
                now = time.monotonic()
                poll_interval = 11.0 if self.source in {"radio", "alarm"} else 45.0
                if identity == last_identity and not (triggered and (now - last_poll_ts) >= 2.0) and (now - last_poll_ts) < poll_interval:
                    continue

                snapshot: dict[str, Any] = {
                    "playing": True,
                    "source": self.source,
                    "alarm_fallback_active": self.alarm_fallback_active,
                    "station": dict(self.current_station) if isinstance(self.current_station, dict) else None,
                    "track": {
                        "title": self.track_title,
                        "artist": self.track_artist,
                        "album": self.track_album,
                        "artwork_file": self.artwork_file,
                        "icy_raw": self.radio_icy_raw,
                        "icy_art_url": self.radio_icy_art_url,
                    },
                }

            try:
                enrich_live_playback_metadata(snapshot)
            except Exception as exc:
                logger.debug("Bakgrunns-metadataoppslag feilet: %s", exc)
                continue

            last_poll_ts = time.monotonic()
            last_identity = identity

            tr = snapshot.get("track") if isinstance(snapshot.get("track"), dict) else {}
            live_art_url = str(tr.get("live_artwork_url") or "").strip()
            resolved_file = resolve_live_art_file(live_art_url) if live_art_url else None
            enriched = {
                "identity": identity,
                "source": str(snapshot.get("source") or ""),
                "artist": str(tr.get("artist") or "").strip(),
                "title": str(tr.get("title") or "").strip(),
                "album": str(tr.get("album") or "").strip(),
                "program_title": str(tr.get("program_title") or "").strip(),
                "artwork_path": str(resolved_file) if resolved_file is not None else "",
            }

            changed = False
            with self._live_meta_lock:
                if enriched != self._live_display_meta:
                    self._live_display_meta = enriched
                    changed = True

            if changed:
                self._refresh_atmosphere_palette()
                if hasattr(self, "video"):
                    self.video.notify_media_state_changed()

    def _get_now_playing_display(self) -> dict[str, Any]:
        """Returnerer komplett «Spiller nå»-datagrunnlag (inkl. albumbilde og kanallogo) for HDMI-skjermen."""
        with self._lock:
            if not self.playing or self.source in {"idle", "video", "screencast", "webrtc", "miracast"}:
                return {"active": False, "jukebox_info": self._get_jukebox_hud_info()}

            src = self.source
            st = dict(self.current_station) if isinstance(self.current_station, dict) else {}
            title = (self.track_title or "").strip()
            artist = (self.track_artist or "").strip()
            album = (self.track_album or "").strip()
            art_token = (self.artwork_file or "").strip()
            pos_sec = int(self.media_position_sec or 0)
            dur_sec = int(self.media_duration_sec or 0)
            vol = int(self.volume)
            muted = bool(self.muted)
            multi_ap = bool(self.using_airplay_sender)
            alarm_fb = bool(self.alarm_fallback_active)
            identity = self._media_identity_key_locked()

        program_title = ""
        live_art_path = ""
        with self._live_meta_lock:
            cached = dict(self._live_display_meta)
        if cached and cached.get("identity") == identity and not alarm_fb:
            if cached.get("title"):
                title = cached["title"]
            if cached.get("artist"):
                artist = cached["artist"]
            if cached.get("album"):
                album = cached["album"]
            program_title = cached.get("program_title", "")
            live_art_path = cached.get("artwork_path", "")

        artwork_path = ""
        artwork_sig = ""
        if art_token:
            tok_path = Path(art_token)
            if str(tok_path).startswith(str(self.run_dir)) and tok_path.is_file():
                try:
                    st_info = tok_path.stat()
                    if st_info.st_size >= 128:
                        artwork_path = str(tok_path)
                        artwork_sig = f"run:{tok_path.name}:{st_info.st_mtime_ns}:{st_info.st_size}"
                except OSError:
                    pass
            if not artwork_path:
                ap_cover = self.run_dir / "artwork" / "airplay_cover.bin"
                try:
                    st_info = ap_cover.stat()
                    if st_info.st_size >= 128:
                        artwork_path = str(ap_cover)
                        artwork_sig = f"ap:{st_info.st_mtime_ns}:{st_info.st_size}"
                except OSError:
                    pass
        if not artwork_path and live_art_path and Path(live_art_path).is_file():
            try:
                st_info = Path(live_art_path).stat()
                artwork_path = live_art_path
                artwork_sig = f"live:{live_art_path}:{st_info.st_mtime_ns}:{st_info.st_size}"
            except OSError:
                pass

        # Oppdater låtens tidsklokke og hent synkronisert sangtekst (ikke-blokkerende for TV HUD)
        t_sig = f"{src}::{artist.lower()}::{title.lower()}"
        with self._lock:
            if t_sig != self._last_timed_track_sig:
                self._last_timed_track_sig = t_sig
                self.track_started_ts = time.time()
            elapsed_est = self._current_lyrics_elapsed_sec_locked(lookahead_sec=0.55)
            lyr_off = float(self.lyrics_offset_sec)
            lib_p = self.current_library_path

        lyrics_info: dict[str, Any] | None = None
        lyr_res = SHARED_LYRICS_CACHE.lookup(
            artist=artist,
            title=title,
            album=album,
            duration_sec=dur_sec,
            source=src,
            library_path=lib_p,
            non_blocking=True,
        )
        if lyr_res.get("found") and lyr_res.get("synced") and lyr_res.get("lines"):
            lyrics_info = get_active_lyric_window(lyr_res["lines"], elapsed_est, lyr_off)
        elif lyr_res.get("found") and lyr_res.get("plain_lines"):
            pl = lyr_res["plain_lines"]
            idx_est = min(len(pl) - 1, max(0, int(elapsed_est // 5.5)))
            lyrics_info = {
                "index": idx_est,
                "prev": pl[idx_est - 1] if idx_est > 0 else "",
                "current": pl[idx_est],
                "next1": pl[idx_est + 1] if idx_est + 1 < len(pl) else "",
                "next2": pl[idx_est + 2] if idx_est + 2 < len(pl) else "",
            }

        station_logo_path = self._resolve_station_logo_path(str(st.get("logo_filename") or ""))
        out_tags: list[str] = []
        if self.backend.has_selected_hdmi_speaker():
            out_tags.append("TV (HDMI)")
        if multi_ap:
            out_tags.append("AIRPLAY 2")
        if self.backend.has_selected_bluetooth_speakers():
            out_tags.append("BLUETOOTH")
        multi_label = " + ".join(out_tags) if out_tags else ""

        return {
            "active": True,
            "source": src,
            "title": title,
            "artist": artist,
            "album": album,
            "program_title": program_title,
            "station_name": str(st.get("name") or "").strip(),
            "codec": str(st.get("codec") or "").strip(),
            "bitrate": int(st.get("bitrate") or 0) if str(st.get("bitrate") or "").isdigit() else 0,
            "accent_color": str(st.get("accent_color") or "").strip(),
            "artwork_path": artwork_path,
            "artwork_sig": artwork_sig,
            "station_logo_path": station_logo_path,
            "position_sec": pos_sec,
            "duration_sec": dur_sec,
            "volume": vol,
            "muted": muted,
            "multiroom_label": multi_label,
            "lyrics_info": lyrics_info,
            "jukebox_info": self._get_jukebox_hud_info(),
        }

    def _on_miracast_start(self, client_name: str) -> None:
        if self.backend.cec_auto_wake:
            self.backend.cec_power(True)
        with self._lock:
            self._interrupt_previous_locked("miracast")
            self.source = "miracast"
            self.playing = True
            self.active_stream_url = ""
            self.current_station = None
            self.track_artist = "Miracast / MS-MICE"
            self.track_title = f"Skjermdeling fra {client_name}"[:160] if client_name else "Trådløs Skjermdeling"
            self.track_album = "Direktestrøm (H.264 + Lyd) til HDMI-TV"
            self.artwork_file = ""
            self._invalidate_aux_cache()
            self._bump_rev_locked()
        threading.Thread(target=self._reconcile_live_output_engines, name="miracast-audio-bridge", daemon=True).start()

    def _on_miracast_stop(self) -> None:
        need_reconcile = False
        with self._lock:
            if self.source == "miracast":
                self.source = "idle"
                self.playing = False
                self.track_artist = ""
                self.track_title = ""
                self.track_album = ""
                self.artwork_file = ""
                self._invalidate_aux_cache()
                self._bump_rev_locked()
                need_reconcile = True
        if need_reconcile:
            threading.Thread(target=self._reconcile_live_output_engines, name="miracast-stop-bridge", daemon=True).start()

    def play_tv_video(
        self,
        target: str,
        title: str,
        subtitle: str = "Fullskjerms HDMI-video",
        pin: str = "",
        admin_bypass: bool = False,
    ) -> dict[str, Any]:
        if not admin_bypass and not self.video.verify_room_pin(pin):
            return {"ok": False, "error_code": "invalid_room_pin", "error": "Krever gyldig 4-sifret Rom-PIN eller Admin i Møteromsmodus."}

        if self.backend.cec_auto_wake:
            self.backend.cec_power(True)
        with self._lock:
            self._interrupt_previous_locked("video")
            self.source = "video"
            self.playing = True
            self.active_stream_url = ""
            self.using_airplay_sender = False
            self.current_station = None
            self.media_position_sec = 0
            self.media_duration_sec = 0
            self.track_artist = "Midio TV (HDMI)"
            self.track_title = title[:200] or "HDMI-video"
            self.track_album = subtitle[:200]
            self.artwork_file = ""
            vol, muted = self.volume, self.muted
            self._bump_rev_locked()

        ok = self.video.play_video(target, volume=vol, muted=muted)
        if ok:
            threading.Thread(target=self._reconcile_live_output_engines, name="video-audio-bridge", daemon=True).start()
            self._schedule_initial_cinema_hud()
        return {"ok": ok, "status": self.get_status()}

    def _on_webrtc_stop(self) -> None:
        need_reconcile = False
        with self._lock:
            if self.source in {"screencast", "webrtc"}:
                self.source = "idle"
                self.playing = False
                self.track_artist = ""
                self.track_title = ""
                self.track_album = ""
                self.artwork_file = ""
                self._invalidate_aux_cache()
                self._bump_rev_locked()
                need_reconcile = True
        if need_reconcile:
            threading.Thread(target=self._reconcile_live_output_engines, name="webrtc-stop-bridge", daemon=True).start()

    def _finalize_active_tv_movie_locked(self) -> None:
        tm = self._active_tv_movie
        self._active_tv_movie = None
        self.movies.set_dvd_tv_playing(False)
        self.movies.set_tv_movie_playing(False)
        self.atmosphere.set_cinema_override(False)
        vol_restore = self._pre_movie_vol_snap
        self._pre_movie_vol_snap = None
        if vol_restore is not None:
            prev_master, prev_hdmi = vol_restore
            self.volume = prev_master
            if not self.sleep_fade_active:
                self.pre_fade_volume = prev_master
            cur_muted = bool(self.muted)

            def _restore_hw_vol() -> None:
                if not self.backend.has_selected_bluetooth_speakers():
                    self.backend.set_hdmi_speaker_state(volume=prev_hdmi)
                self.backend.set_master_volume(prev_master, cur_muted)
                self.airplay_sender.sync_master_baseline(prev_master)

            threading.Thread(target=_restore_hw_vol, name="movie-vol-restore", daemon=True).start()
        if isinstance(tm, dict) and tm.get("kind") == "movie" and tm.get("movie_uid"):
            pos = int(tm.get("position_sec") or self.media_position_sec or 0)
            dur = int(tm.get("duration_sec") or self.media_duration_sec or 0)
            if pos >= 5:
                self.movies.save_progress(
                    profile_slug=str(tm.get("profile_slug") or "felles"),
                    movie_uid=str(tm["movie_uid"]),
                    position_sec=pos,
                    duration_sec=dur,
                    audio_idx=int(tm.get("audio_idx") or 0),
                    sub_key=str(tm.get("sub_key") or ""),
                )

    def _apply_tv_movie_cinema_lights(self, *, paused: bool = False) -> None:
        with self._lock:
            tm = dict(self._active_tv_movie) if isinstance(self._active_tv_movie, dict) else None
        if not tm:
            self.atmosphere.set_cinema_override(False)
            return
        m_cfg = self.movies.get_config()
        c_on = bool(tm.get("cinema_lights", False))
        fx_on = bool(tm.get("cinema_fx", m_cfg.get("cinema_fx_enabled", True)))
        if not c_on and not fx_on:
            self.atmosphere.set_cinema_override(False)
            return
        bri = int(
            m_cfg.get("pause_brightness_pct", 38)
            if paused
            else (m_cfg.get("cinema_brightness_pct", 18) if c_on else 35)
        )
        fx_int = int(m_cfg.get("cinema_fx_intensity_pct", 85))
        self.atmosphere.set_cinema_override(
            True,
            bri_pct=bri,
            fx_enabled=fx_on,
            fx_intensity_pct=fx_int,
            paused=paused,
        )
        self._sync_audio_meter_tap()

    def _tv_movie_monitor_loop(self) -> None:
        while True:
            time.sleep(2.5)
            with self._lock:
                is_tv_mov = (
                    not self._tv_movie_starting
                    and self.source == "video"
                    and self.playing
                    and isinstance(self._active_tv_movie, dict)
                )
            if not is_tv_mov:
                continue
            prog = self.video.get_playback_progress()
            if prog.get("eof") or (not prog.get("active") and not self.backend.is_simulator):
                self._on_video_stop()
                continue
            pos = int(prog.get("position_sec") or 0)
            dur = int(prog.get("duration_sec") or 0)
            paused = bool(prog.get("paused", False))
            chap = int(prog.get("chapter") or 0)
            chaps = int(prog.get("chapters") or 0)
            need_save = False
            save_snap: dict[str, Any] | None = None
            prev_paused = False
            with self._lock:
                if self.source == "video" and isinstance(self._active_tv_movie, dict):
                    prev_paused = bool(self._active_tv_movie.get("paused", False))
                    self._active_tv_movie["position_sec"] = pos
                    if dur > 0:
                        self._active_tv_movie["duration_sec"] = dur
                        self.media_duration_sec = dur
                    self._active_tv_movie["paused"] = paused
                    self._active_tv_movie["chapter"] = chap
                    if chaps > 0:
                        self._active_tv_movie["chapters"] = chaps
                    self.media_position_sec = pos
                    now_m = time.monotonic()
                    if (
                        self._active_tv_movie.get("kind") == "movie"
                        and pos >= 10
                        and ((now_m - self._last_tv_movie_save_mono) >= 8.0 or paused != prev_paused)
                    ):
                        self._last_tv_movie_save_mono = now_m
                        need_save = True
                        save_snap = dict(self._active_tv_movie)
            if paused != prev_paused:
                self._apply_tv_movie_cinema_lights(paused=paused)
            if not paused:
                self._tick_inbound_bridge_watchdog()
            if need_save and save_snap:
                self.movies.save_progress(
                    profile_slug=str(save_snap.get("profile_slug") or "felles"),
                    movie_uid=str(save_snap["movie_uid"]),
                    position_sec=pos,
                    duration_sec=int(save_snap.get("duration_sec") or 0),
                    audio_idx=int(save_snap.get("audio_idx") or 0),
                    sub_key=str(save_snap.get("sub_key") or ""),
                )

    def _compute_effective_tv_audio_delay(self, tv_audio_mode: str) -> tuple[float, bool, float]:
        """Returnerer (effektiv_mpv_audio_delay_sec, airplay_er_aktiv, lagret_lipsync_delay_sec)."""
        m_cfg = self.movies.get_config()
        cfg_delay = float(m_cfg.get("airplay_lipsync_delay_sec", -2.20))
        has_ap = bool(self.airplay_sender.is_available() and self.airplay_sender.has_selected_remote_speakers())
        if tv_audio_mode == "airplay_lipsync" and has_ap:
            return cfg_delay, True, cfg_delay
        return 0.0, False, cfg_delay

    def _flush_tv_airplay_bridge_if_active(self) -> None:
        with self._lock:
            bridge_on = bool(self.inbound_airplay_bridge_active)
        if bridge_on and hasattr(self.backend, "flush_inbound_pipe_feeder"):
            self.backend.flush_inbound_pipe_feeder()

    def play_movie_or_dvd_on_tv(self, req: dict[str, Any]) -> dict[str, Any]:
        pin = str(req.get("pin") or "")
        admin_bypass = bool(req.get("admin_bypass", False))
        if not admin_bypass and not self.video.verify_room_pin(pin):
            return {
                "ok": False,
                "error_code": "invalid_room_pin",
                "error": "Krever gyldig 4-sifret Rom-PIN eller Admin i Møteromsmodus.",
            }

        kind = str(req.get("kind") or "movie").strip().lower()
        prof_slug = str(req.get("profile_slug") or "felles").strip().lower() or "felles"
        m_cfg = self.movies.get_config()
        cinema_lights = bool(req.get("cinema_lights", m_cfg.get("cinema_lights_enabled", True)))
        cinema_fx = bool(req.get("cinema_fx", m_cfg.get("cinema_fx_enabled", True)))
        tv_audio_mode = str(req.get("tv_audio_mode") or m_cfg.get("tv_audio_mode") or "hdmi").strip().lower()
        if tv_audio_mode not in {"hdmi", "airplay_lipsync"}:
            tv_audio_mode = "hdmi"
        audio_delay, ap_active, cfg_delay = self._compute_effective_tv_audio_delay(tv_audio_mode)

        audio_idx = max(0, int(req.get("audio_idx") or 0))
        sub_key = str(req.get("sub_key") or "").strip()
        start_sec = max(0, int(float(req.get("start_sec") or 0)))

        dvd_device = ""
        extra_targets: list[str] = []
        mpv_aid: int | None = audio_idx + 1
        mpv_sid: int | str | None = "no"
        ext_sub_path = ""
        movie_uid = ""
        dvd_title_num = 1
        title = "Film"
        subtitle = "HDMI Fullskjerm"
        dur_sec = 0
        audio_tracks: list[dict[str, Any]] = []
        sub_tracks: list[dict[str, Any]] = []
        chapters_cnt = 0

        if kind == "dvd":
            if self.movies.get_dvd_rip_status().get("active"):
                return {"ok": False, "error": "Kan ikke spille DVD mens ripping pågår."}
            self.movies.stop_all_dvd_browser_streams()
            dvd_st = self.movies.get_dvd_status()
            disc = dvd_st.get("disc") or {}
            dvd_title_num = max(1, int(req.get("dvd_title") or disc.get("main_title_num") or 1))
            dvd_device = self.movies.dvd_device
            # mpv stream_dvdnav bruker 0-indeksert tittelnummer (dvd://0 == lsdvd Title 1)
            target = f"dvd://{max(0, dvd_title_num - 1)}"
            title = str(disc.get("title") or f"DVD Tittel {dvd_title_num}")
            subtitle = f"DVD-ROM • Tittel {dvd_title_num}"
            dur_sec = int(disc.get("main_duration_sec") or 0)
            audio_tracks = list(disc.get("audio_tracks") or [])
            sub_tracks = list(disc.get("subtitle_tracks") or [])
            for t in disc.get("titles") or []:
                if int(t.get("title_num") or 0) == dvd_title_num:
                    dur_sec = int(t.get("duration_sec") or dur_sec)
                    chapters_cnt = int(t.get("chapters") or 0)
                    break
            if sub_key:
                for st in sub_tracks:
                    if str(st.get("key")) == sub_key:
                        mpv_sid = int(st.get("mpv_sid") or 1)
                        break
        else:
            movie_uid = str(req.get("movie_uid") or "").strip()
            mov = self.movies.get_movie(movie_uid)
            if not mov or not self.movies.is_safe_media_path(Path(mov["path"])):
                return {"ok": False, "error": "Fant ikke valgt film i biblioteket."}
            src_path = Path(mov["path"])
            part_paths_raw = [
                str(pp)
                for pp in (mov.get("part_paths") or [])
                if pp and self.movies.is_safe_media_path(Path(str(pp)))
            ]
            parts_meta = list(mov.get("parts") or [])
            title = str(mov.get("official_title") or mov.get("title") or "Film")
            yr = mov.get("year")
            fmt = str(mov.get("format_badge") or "VIDEO")
            subtitle = f"{fmt}{f' • {yr}' if yr else ''} • HDMI Kino"
            dur_sec = int(mov.get("duration_sec") or 0)
            audio_tracks = list(mov.get("audio_tracks") or [])
            sub_tracks = list(mov.get("subtitle_tracks") or [])
            chapters_cnt = len(mov.get("chapters") or [])

            if mov.get("is_dvd_folder") or mov.get("is_dvd_image") or src_path.suffix.lower() in {".iso", ".img"}:
                dvd_device = str(src_path)
                main_t = int(mov.get("dvd_main_title") or 0)
                target = f"dvd://{main_t - 1}" if main_t > 1 else "dvd://"
            elif len(part_paths_raw) > 1:
                # Flerdelt film (CD1 + CD2): finn riktig startfil ved gjenopptak og kø resten sømløst i mpv
                chosen_idx = 0
                rem_seek = start_sec
                if rem_seek > 0 and len(parts_meta) == len(part_paths_raw):
                    acc = 0
                    for p_i, pm in enumerate(parts_meta):
                        p_dur = max(0, int(pm.get("duration_sec") or 0))
                        if p_dur > 0 and rem_seek >= acc + p_dur and p_i + 1 < len(part_paths_raw):
                            acc += p_dur
                            chosen_idx = p_i + 1
                        else:
                            rem_seek = max(0, rem_seek - acc)
                            chosen_idx = p_i
                            break
                target = part_paths_raw[chosen_idx]
                extra_targets = part_paths_raw[chosen_idx + 1 :]
                start_sec = rem_seek
            else:
                target = str(src_path)

            if sub_key:
                for st in sub_tracks:
                    if str(st.get("key")) == sub_key:
                        if st.get("kind") == "external" and st.get("path"):
                            ext_sub_path = str(st["path"])
                        else:
                            mpv_sid = int(st.get("mpv_sid") or 1)
                        break

        if self.backend.cec_auto_wake:
            self.backend.cec_power(True)
        # Sørg alltid for at lokal HDMI-lyd på TV-en er på med fyldig kinovolum (standard 85 %) når film/DVD spilles,
        # og lagre lavt bakgrunns-/radiovolum så det gjenopprettes automatisk når filmen stoppes!
        has_bt_sp = self.backend.has_selected_bluetooth_speakers()
        hdmi_vol_fn = getattr(self.backend, "get_hdmi_volume", None)
        cur_hdmi_vol = int(hdmi_vol_fn()) if callable(hdmi_vol_fn) else int(self.volume)
        use_cinema_vol = bool(tv_audio_mode == "hdmi" and not has_bt_sp)
        cine_vol = max(15, min(100, int(m_cfg.get("cinema_volume_pct", 85))))
        if not has_bt_sp:
            self.backend.set_hdmi_speaker_state(
                selected=True,
                volume=(cine_vol if use_cinema_vol else None),
            )

        tv_movie_meta = {
            "kind": kind,
            "movie_uid": movie_uid,
            "dvd_title": dvd_title_num,
            "title": title,
            "subtitle": subtitle,
            "profile_slug": prof_slug,
            "position_sec": start_sec,
            "duration_sec": dur_sec,
            "paused": False,
            "audio_idx": audio_idx,
            "sub_key": sub_key,
            "audio_tracks": audio_tracks,
            "subtitle_tracks": [{k: v for k, v in s.items() if k != "path"} for s in sub_tracks],
            "chapter": 0,
            "chapters": chapters_cnt,
            "cinema_lights": cinema_lights,
            "cinema_fx": cinema_fx,
            "tv_audio_mode": tv_audio_mode,
            "airplay_active": ap_active,
            "audio_delay_sec": audio_delay,
            "configured_delay_sec": cfg_delay,
        }

        # Slå automatisk av ev. aktiv bakgrunns-soundscape (peis/regn) når film eller DVD startes
        if bool(self.atmosphere.soundscape.status().get("active")):
            self.atmosphere.set_soundscape("off")

        # Kopier film- eller DVD-cover til /run/midio/movie_cover.jpg så Spiller-bunnlinje, Fullskjerm og Hjem-temaer viser plakaten
        art_token = ""
        src_poster = (
            self.movies.get_dvd_poster_path()
            if kind == "dvd"
            else self.movies.get_poster_path(movie_uid)
        )
        if src_poster is not None and src_poster.is_file():
            try:
                dst_cov = self.run_dir / "movie_cover.jpg"
                shutil.copyfile(src_poster, dst_cov)
                art_token = f"movie_cover.jpg:{int(src_poster.stat().st_mtime)}"
            except OSError:
                art_token = ""

        with self._lock:
            self._interrupt_previous_locked("video")
            self._tv_movie_starting = True
            self.source = "video"
            self.playing = True
            self.active_stream_url = ""
            self.using_airplay_sender = False
            self.current_station = None
            self.media_position_sec = start_sec
            self.media_duration_sec = dur_sec
            self.track_artist = "Midio Kino (HDMI)"
            self.track_title = title[:200]
            self.track_album = subtitle[:200]
            self.artwork_file = art_token
            self._active_tv_movie = tv_movie_meta
            self._last_tv_movie_save_mono = time.monotonic()
            if use_cinema_vol:
                if self._pre_movie_vol_snap is None:
                    self._pre_movie_vol_snap = (int(self.volume), cur_hdmi_vol)
                self.volume = cine_vol
                if not self.sleep_fade_active:
                    self.pre_fade_volume = cine_vol
            vol, muted = self.volume, self.muted
            self._bump_rev_locked()

        self.movies.set_tv_movie_playing(True)
        if kind == "dvd":
            self.movies.set_dvd_tv_playing(True)

        # Sikre at lokal PipeWire-buss (midio_input_bus -> midio_eq_hdmi -> TV) og HDMI-volum er aktivert FØR første filmrute spilles
        self._active_engine_targets()
        self.backend.set_master_volume(vol, muted)
        bus_unity = self._is_video_bus_unity_gain()
        bus_comp = -0.030 if (bus_unity and not ap_active) else 0.0

        try:
            ok = self.video.play_movie_target(
                target,
                extra_targets=extra_targets,
                dvd_device=dvd_device,
                start_sec=start_sec,
                mpv_aid=mpv_aid,
                mpv_sid=mpv_sid,
                ext_sub_path=ext_sub_path,
                audio_delay_sec=audio_delay,
                bus_latency_comp_sec=bus_comp,
                volume=(100 if bus_unity else vol),
                muted=(False if bus_unity else muted),
            )
        finally:
            with self._lock:
                self._tv_movie_starting = False
        if not ok:
            with self._lock:
                self._finalize_active_tv_movie_locked()
                if self.source == "video":
                    self.source = "idle"
                    self.playing = False
                    self._bump_rev_locked()
            return {"ok": False, "error": "Kunne ikke starte filmavspilling på HDMI-TV."}

        self._apply_tv_movie_cinema_lights(paused=False)
        threading.Thread(target=self._reconcile_live_output_engines, name="movie-tv-audio", daemon=True).start()
        self._schedule_initial_cinema_hud()
        return {"ok": True, "tv_movie": tv_movie_meta, "status": self.get_status()}

    def control_tv_movie(self, req: dict[str, Any]) -> dict[str, Any]:
        action = str(req.get("action") or "").strip().lower()
        if action == "stop":
            return self.stop_all()
        if action == "toggle_pause":
            paused = self.video.toggle_pause()
            if paused:
                self._flush_tv_airplay_bridge_if_active()
            with self._lock:
                if isinstance(self._active_tv_movie, dict):
                    self._active_tv_movie["paused"] = paused
                self._bump_rev_locked()
            self._apply_tv_movie_cinema_lights(paused=paused)
            return {"ok": True, "paused": paused, "status": self.get_status()}
        if action == "seek_rel":
            delta = max(-3600, min(3600, int(req.get("delta_sec") or 0)))
            ok = self.video.seek_relative(delta)
            self._flush_tv_airplay_bridge_if_active()
            with self._lock:
                if isinstance(self._active_tv_movie, dict):
                    new_p = max(0, int(self._active_tv_movie.get("position_sec") or 0) + delta)
                    self._active_tv_movie["position_sec"] = new_p
                    self.media_position_sec = new_p
                self._bump_rev_locked()
            return {"ok": ok, "status": self.get_status()}
        if action == "seek_abs":
            pos = max(0.0, float(req.get("position_sec") or 0.0))
            ok = self.video.seek_absolute(pos)
            self._flush_tv_airplay_bridge_if_active()
            with self._lock:
                if isinstance(self._active_tv_movie, dict):
                    self._active_tv_movie["position_sec"] = int(round(pos))
                    self.media_position_sec = int(round(pos))
                self._bump_rev_locked()
            return {"ok": ok, "status": self.get_status()}
        if action == "chapter_prev":
            ok_ch = self.video.step_chapter(-1)
            self._flush_tv_airplay_bridge_if_active()
            return {"ok": ok_ch, "status": self.get_status()}
        if action == "chapter_next":
            ok_ch = self.video.step_chapter(1)
            self._flush_tv_airplay_bridge_if_active()
            return {"ok": ok_ch, "status": self.get_status()}
        if action == "set_audio":
            a_idx = max(0, int(req.get("audio_idx") or 0))
            ok = self.video.set_audio_track(a_idx + 1)
            with self._lock:
                if isinstance(self._active_tv_movie, dict):
                    self._active_tv_movie["audio_idx"] = a_idx
                self._bump_rev_locked()
            return {"ok": ok, "status": self.get_status()}
        if action == "set_sub":
            sub_key = str(req.get("sub_key") or "").strip()
            ext_path = ""
            mpv_sid: int | str = "no"
            with self._lock:
                tm = dict(self._active_tv_movie) if isinstance(self._active_tv_movie, dict) else None
            if tm and sub_key:
                if tm.get("kind") == "movie" and tm.get("movie_uid"):
                    full_mov = self.movies.get_movie(str(tm["movie_uid"])) or {}
                    tracks = full_mov.get("subtitle_tracks") or []
                else:
                    tracks = tm.get("subtitle_tracks") or []
                for st in tracks:
                    if str(st.get("key")) == sub_key:
                        if st.get("kind") == "external" and st.get("path"):
                            ext_path = str(st["path"])
                        else:
                            mpv_sid = int(st.get("mpv_sid") or 1)
                        break
            ok = self.video.set_subtitle_track(mpv_sid, ext_sub_path=ext_path)
            with self._lock:
                if isinstance(self._active_tv_movie, dict):
                    self._active_tv_movie["sub_key"] = sub_key
                self._bump_rev_locked()
            return {"ok": ok, "status": self.get_status()}
        if action == "set_cinema_lights":
            en = bool(req.get("enabled", True))
            self.movies.update_config({"cinema_lights_enabled": en})
            paused_now = False
            with self._lock:
                if isinstance(self._active_tv_movie, dict):
                    self._active_tv_movie["cinema_lights"] = en
                    paused_now = bool(self._active_tv_movie.get("paused", False))
                self._bump_rev_locked()
            self._apply_tv_movie_cinema_lights(paused=paused_now)
            return {"ok": True, "status": self.get_status()}
        if action == "set_cinema_fx":
            fx_en = bool(req.get("enabled", True))
            upd_fx: dict[str, Any] = {"cinema_fx_enabled": fx_en}
            if "intensity_pct" in req and req.get("intensity_pct") is not None:
                upd_fx["cinema_fx_intensity_pct"] = int(req["intensity_pct"])
            self.movies.update_config(upd_fx)
            paused_now = False
            with self._lock:
                if isinstance(self._active_tv_movie, dict):
                    self._active_tv_movie["cinema_fx"] = fx_en
                    paused_now = bool(self._active_tv_movie.get("paused", False))
                self._bump_rev_locked()
            self._apply_tv_movie_cinema_lights(paused=paused_now)
            return {"ok": True, "status": self.get_status()}
        if action == "set_tv_audio_mode":
            mode = str(req.get("tv_audio_mode") or "hdmi").strip().lower()
            if mode not in {"hdmi", "airplay_lipsync"}:
                mode = "hdmi"
            self.movies.update_config({"tv_audio_mode": mode})
            delay, ap_on, cfg_d = self._compute_effective_tv_audio_delay(mode)
            if mode == "hdmi" or (not ap_on and not self.backend.has_selected_bluetooth_speakers()):
                self.backend.set_hdmi_speaker_state(selected=True)
            bus_comp = -0.030 if (self._is_video_bus_unity_gain() and not ap_on) else 0.0
            self.video.set_audio_delay(delay, bus_latency_comp_sec=bus_comp)
            with self._lock:
                if isinstance(self._active_tv_movie, dict):
                    self._active_tv_movie["tv_audio_mode"] = mode
                    self._active_tv_movie["airplay_active"] = ap_on
                    self._active_tv_movie["audio_delay_sec"] = delay
                    self._active_tv_movie["configured_delay_sec"] = cfg_d
                self._bump_rev_locked()
            threading.Thread(target=self._reconcile_live_output_engines, name="movie-audio-switch", daemon=True).start()
            return {"ok": True, "status": self.get_status()}
        if action == "set_audio_delay":
            delay = max(-4.5, min(2.0, round(float(req.get("delay_sec") or 0.0), 2)))
            self.movies.update_config({"airplay_lipsync_delay_sec": delay})
            with self._lock:
                cur_mode = (
                    str(self._active_tv_movie.get("tv_audio_mode") or "hdmi")
                    if isinstance(self._active_tv_movie, dict)
                    else "hdmi"
                )
            eff_d, ap_on, _ = self._compute_effective_tv_audio_delay(cur_mode)
            bus_comp = -0.030 if (self._is_video_bus_unity_gain() and not ap_on) else 0.0
            ok = self.video.set_audio_delay(eff_d, bus_latency_comp_sec=bus_comp)
            with self._lock:
                if isinstance(self._active_tv_movie, dict):
                    self._active_tv_movie["airplay_active"] = ap_on
                    self._active_tv_movie["audio_delay_sec"] = eff_d
                    self._active_tv_movie["configured_delay_sec"] = delay
                self._bump_rev_locked()
            return {"ok": ok, "status": self.get_status()}
        return {"ok": False, "error": "Ukjent filmhandling."}

    _CINEMA_DSP_PROFILES: tuple[tuple[str, str], ...] = (
        ("action", "Action"),
        ("voice", "Tale / Dialog"),
        ("night", "Nattmodus"),
        ("warm", "Varm"),
        ("bass", "Bass"),
        ("flat", "Flat"),
    )

    def _dsp_profile_short_label(self, profile: str) -> str:
        clean = (profile or "flat").strip().lower()
        for pid, lbl in self._CINEMA_DSP_PROFILES:
            if pid == clean:
                return lbl
        if clean == "custom":
            return "Egen EQ"
        return "Flat"

    def _build_cinema_hud_snapshot(self, selected_idx: int = 0, notice: str = "") -> dict[str, Any]:
        prog = self.video.get_playback_progress()
        dsp_st = self.backend.get_dsp_status()
        dsp_prof = str(dsp_st.get("profile") or "flat").strip().lower()
        dsp_lbl = self._dsp_profile_short_label(dsp_prof)

        with self._lock:
            tm = dict(self._active_tv_movie) if isinstance(self._active_tv_movie, dict) else {}
            title = str(tm.get("title") or self.track_title or "Midio Kino")
            live_p = int(prog.get("position_sec") or 0) if prog.get("active") else 0
            pos_sec = live_p if live_p > 0 else int(tm.get("position_sec") or self.media_position_sec or 0)
            dur_sec = int(prog.get("duration_sec") or tm.get("duration_sec") or self.media_duration_sec or 0)
            paused = bool(prog.get("paused") if prog.get("active") else tm.get("paused", False))
            vol = int(self.volume)
            muted = bool(self.muted)

        vol_lbl = "Dempet" if muted else f"{vol}%"

        # Undertekst-etikett
        sub_tracks = list(tm.get("subtitle_tracks") or [])
        cur_sub_key = str(tm.get("sub_key") or "")
        sub_lbl = "Av"
        if cur_sub_key and sub_tracks:
            for st in sub_tracks:
                if str(st.get("key")) == cur_sub_key:
                    sub_lbl = str(st.get("label") or "På")[:16]
                    break
        elif not sub_tracks:
            sub_lbl = "Ingen"

        # Lydspor-etikett
        audio_tracks = list(tm.get("audio_tracks") or [])
        cur_a_idx = int(tm.get("audio_idx") or 0)
        if audio_tracks and 0 <= cur_a_idx < len(audio_tracks):
            audio_lbl = str(audio_tracks[cur_a_idx].get("label") or f"Spor {cur_a_idx + 1}")[:16]
        elif audio_tracks:
            audio_lbl = f"Spor 1/{len(audio_tracks)}"
        else:
            audio_lbl = "Standard"

        # Lydutgang-etikett
        out_mode = str(tm.get("tv_audio_mode") or "hdmi")
        cfg_ls_d = float(tm.get("configured_delay_sec") or self.movies.get_config().get("airplay_lipsync_delay_sec", -2.20))
        if out_mode == "hdmi":
            out_lbl = "Kun HDMI-TV"
            out_hint = "OK: BYTT MELLOM KUN HDMI-TV (DIREKTE LEPPESYNK) OG TV + AIRPLAY-ROM"
        else:
            out_lbl = f"TV+Rom ({cfg_ls_d:+.1f}s)"
            out_hint = "OK: BYTT TIL KUN HDMI-TV  •  PIL OPP/NED: FINJUSTER AIRPLAY-LEPPESYNK (±0.10 SEK)"

        # Kinolys / Eksplosjonslys
        c_lights = bool(tm.get("cinema_lights", False))
        c_fx = bool(tm.get("cinema_fx", False))
        if c_lights and c_fx:
            lights_lbl = "Lys + FX"
        elif c_lights:
            lights_lbl = "Kun lys"
        else:
            lights_lbl = "Av"

        buttons = [
            {
                "id": "play_pause",
                "label": "AVSPILLING",
                "value": "Spill videre" if paused else "Pause",
                "hint": "OK: PAUSE ELLER FORTSETT FILMEN  •  TILBAKE: LUKK MENY (TRYKK IGJEN FOR Å AVSLUTTE)",
            },
            {
                "id": "seek",
                "label": "TIDSLINJE",
                "value": "-30s / +30s",
                "hint": "OK: SPOL +30 SEK  •  PIL OPP: +60 SEK  •  PIL NED: -30 SEK",
            },
            {
                "id": "volume",
                "label": "VOLUM",
                "value": vol_lbl,
                "hint": "PIL OPP / OK: HØYERE VOLUM (+5%)  •  PIL NED: LAVERE VOLUM (-5%)  •  GRØNN: VOLUM",
            },
            {
                "id": "dsp",
                "label": "LYDMODUS",
                "value": dsp_lbl,
                "hint": "OK ELLER PIL OPP/NED: BYTT LYD (ACTION • TALE • NATT • VARM • BASS • FLAT)  •  GUL: LYDMODUS",
            },
            {
                "id": "subtitles",
                "label": "UNDERTEKST",
                "value": sub_lbl,
                "hint": "OK ELLER PIL OPP/NED: BYTT UNDERTEKST / SKRU AV  •  BLÅ: UNDERTEKST",
            },
            {
                "id": "audio_track",
                "label": "LYDSPOR",
                "value": audio_lbl,
                "hint": "OK ELLER PIL OPP/NED: BYTT LYDSPOR PÅ FILMEN ELLER DVD-EN",
            },
            {
                "id": "audio_out",
                "label": "LYDUTGANG",
                "value": out_lbl,
                "hint": out_hint,
            },
            {
                "id": "cinema_lights",
                "label": "KINOLYS",
                "value": lights_lbl,
                "hint": "OK ELLER RØD TAST: VEKSLE SMARTHJEM-KINOLYS OG EKSPLOSJONSLYS (LYS+FX / KUN LYS / AV)",
            },
            {
                "id": "stop",
                "label": "AVSLUTT",
                "value": "Stopp film",
                "hint": "TRYKK OK FOR Å AVSLUTTE FILMEN OG GÅ TILBAKE TIL MIDIO",
            },
        ]
        idx_c = selected_idx % len(buttons)
        active_hint = notice or str(buttons[idx_c].get("hint") or "")
        return {
            "title": title,
            "paused": paused,
            "position_sec": pos_sec,
            "duration_sec": dur_sec,
            "dsp_profile": dsp_prof,
            "dsp_label": dsp_lbl,
            "vol_label": vol_lbl,
            "selected_idx": idx_c,
            "buttons": buttons,
            "hint": active_hint,
        }

    def _schedule_initial_cinema_hud(self) -> None:
        def _delayed() -> None:
            time.sleep(0.85)
            if getattr(self.video, "_active_media_kind", "") == "video":
                if not self.backend.is_simulator:
                    threading.Thread(
                        target=self.cec_remote.claim_active_source,
                        kwargs={"wake_tv": False},
                        name="cinema-cec-reclaim",
                        daemon=True,
                    ).start()
                self._show_cinema_hud(
                    duration_sec=7.0,
                    idx=0,
                    notice="KINO-HUD: PIL VENSTRE/HØYRE + OK FOR LYDMODUS, VOLUM OG TEKST  •  TILBAKE: SKJUL MENY",
                    auto_intro=True,
                )

        threading.Thread(target=_delayed, name="cinema-hud-intro", daemon=True).start()

    def _show_cinema_hud(
        self,
        duration_sec: float = 6.5,
        idx: int | None = None,
        notice: str = "",
        *,
        auto_intro: bool = False,
    ) -> None:
        with self._cinema_hud_lock:
            if idx is not None:
                self._cinema_hud_idx = idx % 9
            self._cinema_hud_open = True
            self._cinema_hud_auto_intro = bool(auto_intro)
            self._cinema_hud_until = time.monotonic() + max(2.0, float(duration_sec))
            self._cinema_hud_notice = notice
            cur_idx = self._cinema_hud_idx
            need_worker = not self._cinema_hud_worker_running
            if need_worker:
                self._cinema_hud_worker_running = True

        snap = self._build_cinema_hud_snapshot(selected_idx=cur_idx, notice=notice)
        self.video.render_video_osd_hud(snap)

        if need_worker:
            threading.Thread(target=self._cinema_hud_refresh_loop, name="cinema-hud-loop", daemon=True).start()

    def _hide_cinema_hud(self) -> None:
        with self._cinema_hud_lock:
            self._cinema_hud_open = False
            self._cinema_hud_auto_intro = False
            self._cinema_hud_until = 0.0
            self._cinema_hud_notice = ""
        self.video.clear_video_osd_hud()

    def _cinema_hud_refresh_loop(self) -> None:
        try:
            while not self._stop_event.is_set():
                time.sleep(1.0)
                if getattr(self.video, "_active_media_kind", "") != "video":
                    self._hide_cinema_hud()
                    return
                with self._cinema_hud_lock:
                    if not self._cinema_hud_open:
                        return
                    if time.monotonic() >= self._cinema_hud_until:
                        self._cinema_hud_open = False
                        self._cinema_hud_notice = ""
                        expired = True
                        cur_idx = self._cinema_hud_idx
                        cur_notice = ""
                    else:
                        expired = False
                        cur_idx = self._cinema_hud_idx
                        cur_notice = self._cinema_hud_notice
                if expired:
                    self.video.clear_video_osd_hud()
                    return
                snap = self._build_cinema_hud_snapshot(selected_idx=cur_idx, notice=cur_notice)
                self.video.render_video_osd_hud(snap)
        finally:
            with self._cinema_hud_lock:
                self._cinema_hud_worker_running = False

    def _cycle_cinema_dsp_profile(self, step: int = 1) -> str:
        cur = str(self.backend.get_dsp_status().get("profile") or "flat").strip().lower()
        ids = [p[0] for p in self._CINEMA_DSP_PROFILES]
        next_idx = (ids.index(cur) + step) % len(ids) if cur in ids else 0
        chosen_id, chosen_lbl = self._CINEMA_DSP_PROFILES[next_idx]
        self.backend.set_dsp_profile(chosen_id)
        with self._lock:
            self._bump_rev_locked()
        return chosen_lbl

    def _cycle_cinema_subtitle(self, step: int = 1) -> str:
        with self._lock:
            tm = dict(self._active_tv_movie) if isinstance(self._active_tv_movie, dict) else None
        if not tm:
            return "Ingen undertekster"
        tracks = list(tm.get("subtitle_tracks") or [])
        if not tracks:
            return "Ingen undertekster på denne filmen"
        keys = [""] + [str(t.get("key") or "") for t in tracks if t.get("key")]
        labels = ["Av"] + [str(t.get("label") or "På") for t in tracks if t.get("key")]
        cur_k = str(tm.get("sub_key") or "")
        next_i = (keys.index(cur_k) + step) % len(keys) if cur_k in keys else (1 if len(keys) > 1 else 0)
        self.control_tv_movie({"action": "set_sub", "sub_key": keys[next_i]})
        return labels[next_i]

    def _cycle_cinema_audio_track(self, step: int = 1) -> str:
        with self._lock:
            tm = dict(self._active_tv_movie) if isinstance(self._active_tv_movie, dict) else None
        if not tm:
            return "Standard lydspor"
        tracks = list(tm.get("audio_tracks") or [])
        if len(tracks) <= 1:
            return str(tracks[0].get("label") if tracks else "Kun 1 lydspor")
        cur_a = int(tm.get("audio_idx") or 0)
        next_a = (cur_a + step) % len(tracks)
        self.control_tv_movie({"action": "set_audio", "audio_idx": next_a})
        return str(tracks[next_a].get("label") or f"Spor {next_a + 1}")

    def _toggle_cinema_audio_out_mode(self) -> str:
        with self._lock:
            tm = dict(self._active_tv_movie) if isinstance(self._active_tv_movie, dict) else None
        cur_m = str((tm or {}).get("tv_audio_mode") or "hdmi")
        next_m = "hdmi" if cur_m != "hdmi" else "airplay_lipsync"
        self.control_tv_movie({"action": "set_tv_audio_mode", "tv_audio_mode": next_m})
        return "Kun HDMI-TV (Direkte 0 ms synk)" if next_m == "hdmi" else "TV + Romhøyttalere (AirPlay Synk)"

    def _nudge_cinema_lipsync_delay(self, delta_sec: float) -> str:
        base = float(self.movies.get_config().get("airplay_lipsync_delay_sec", -2.20))
        next_d = max(-4.5, min(2.0, round(base + delta_sec, 2)))
        self.control_tv_movie({"action": "set_audio_delay", "delay_sec": next_d})
        return f"AirPlay leppesynk: {next_d:+.2f} sek"

    def _cycle_cinema_lights_and_fx(self) -> str:
        with self._lock:
            tm = dict(self._active_tv_movie) if isinstance(self._active_tv_movie, dict) else None
        c_on = bool((tm or {}).get("cinema_lights", False))
        fx_on = bool((tm or {}).get("cinema_fx", False))
        if c_on and fx_on:
            self.control_tv_movie({"action": "set_cinema_fx", "enabled": False})
            return "Kun dempet kinolys (Eksplosjonslys av)"
        if c_on and not fx_on:
            self.control_tv_movie({"action": "set_cinema_lights", "enabled": False})
            return "Kinolys av"
        self.control_tv_movie({"action": "set_cinema_lights", "enabled": True})
        self.control_tv_movie({"action": "set_cinema_fx", "enabled": True})
        return "Kinolys + Eksplosjonslys på"

    def _handle_cec_cinema_video_key(self, key: str) -> None:
        """Håndterer alle TV-fjernkontrolltaster under fullskjerms HDMI-video med interaktiv Kino-HUD."""
        now_m = time.monotonic()
        with self._cinema_hud_lock:
            is_open = bool(self._cinema_hud_open and now_m < self._cinema_hud_until)
            closed_back_ago = now_m - self._cinema_hud_closed_by_back_mono
            cur_idx = self._cinema_hud_idx

        # 1. Direkte medietaster, volum og fargetast-snarveier (fungerer både med lukket og åpen HUD!)
        if key == "stop":
            self._hide_cinema_hud()
            self.stop_all()
            return
        if key in {"play", "pause", "play_pause"}:
            res_p = self.control_tv_movie({"action": "toggle_pause"})
            is_p = bool(res_p.get("paused", self.video._paused))
            self._show_cinema_hud(duration_sec=(25.0 if is_p else 4.5), idx=0)
            return
        if key in {"volume_up", "volume_down"}:
            self._hw_volume_step(4 if key == "volume_up" else -4)
            self._show_cinema_hud(duration_sec=5.0, idx=2)
            return
        if key == "mute":
            self._hw_toggle_mute()
            self._show_cinema_hud(duration_sec=5.0, idx=2)
            return
        if key in {"forward", "rewind", "next", "prev", "channel_up", "channel_down"}:
            delta = 30 if key in {"forward", "next", "channel_up"} else -15
            self.control_tv_movie({"action": "seek_rel", "delta_sec": delta})
            lbl = "+30 sek" if delta > 0 else "-15 sek"
            self._show_cinema_hud(duration_sec=4.5, idx=1, notice=f"SPOLTE {lbl}")
            return
        if key == "f_yellow":
            new_dsp = self._cycle_cinema_dsp_profile(1)
            self._show_cinema_hud(duration_sec=6.0, idx=3, notice=f"LYDMODUS SATT TIL: {new_dsp.upper()}")
            return
        if key == "f_green":
            self._show_cinema_hud(duration_sec=7.0, idx=2)
            return
        if key == "f_blue":
            new_sub = self._cycle_cinema_subtitle(1)
            self._show_cinema_hud(duration_sec=6.0, idx=4, notice=f"UNDERTEKST: {new_sub.upper()}")
            return
        if key == "f_red":
            new_fx = self._cycle_cinema_lights_and_fx()
            self._show_cinema_hud(duration_sec=6.0, idx=7, notice=new_fx.upper())
            return

        # 2. Når Kino-HUD er LUKKET: åpne ved OK / Opp / Ned, spol direkte ved Venstre / Høyre
        if not is_open:
            if key in {"select", "up", "down"}:
                self._show_cinema_hud(duration_sec=7.5, idx=0)
                return
            if key in {"left", "right"}:
                delta = -15 if key == "left" else 30
                self.control_tv_movie({"action": "seek_rel", "delta_sec": delta})
                self._show_cinema_hud(
                    duration_sec=4.5,
                    idx=1,
                    notice=f"SPOLTE {'+30 SEK' if delta > 0 else '-15 SEK'}  •  PIL OPP/NED FOR KINO-MENY",
                )
                return
            if key == "back":
                # Ignorer ev. tregt CEC-etterprell rett etter at brukeren lukket en åpen Kino-HUD med Tilbake
                if closed_back_ago < 0.85:
                    return
                self._hide_cinema_hud()
                self.stop_all()
                return
            return

        # 3. Når Kino-HUD er ÅPEN (både ved filmstart og ved manuell åpning): Tilbake lukker KUN HUD, stopper aldri filmen!
        if key == "back":
            with self._cinema_hud_lock:
                self._cinema_hud_closed_by_back_mono = time.monotonic()
            self._hide_cinema_hud()
            return
        if key in {"left", "right"}:
            step = -1 if key == "left" else 1
            self._show_cinema_hud(duration_sec=7.5, idx=(cur_idx + step) % 9)
            return

        if key in {"select", "up", "down"}:
            step_dir = -1 if key == "down" else 1
            if cur_idx == 0:  # Avspilling (Pause / Spill)
                if key == "up":
                    self._hide_cinema_hud()
                    return
                res_p = self.control_tv_movie({"action": "toggle_pause"})
                is_p = bool(res_p.get("paused", self.video._paused))
                self._show_cinema_hud(duration_sec=(25.0 if is_p else 5.0), idx=0)
            elif cur_idx == 1:  # Tidslinje / Spoling
                delta = -30 if key == "down" else (60 if key == "up" else 30)
                self.control_tv_movie({"action": "seek_rel", "delta_sec": delta})
                sign_s = f"+{delta}s" if delta > 0 else f"{delta}s"
                self._show_cinema_hud(duration_sec=7.0, idx=1, notice=f"SPOLTE {sign_s}")
            elif cur_idx == 2:  # Volum
                v_delta = -5 if key == "down" else 5
                self._hw_volume_step(v_delta)
                self._show_cinema_hud(duration_sec=7.0, idx=2, notice=f"VOLUM: {self.volume}%")
            elif cur_idx == 3:  # Lydmodus (Action / Tale / Natt / Varm / Bass / Flat)
                new_dsp = self._cycle_cinema_dsp_profile(step_dir)
                self._show_cinema_hud(duration_sec=7.5, idx=3, notice=f"LYDMODUS SATT TIL: {new_dsp.upper()}")
            elif cur_idx == 4:  # Undertekst
                new_sub = self._cycle_cinema_subtitle(step_dir)
                self._show_cinema_hud(duration_sec=7.5, idx=4, notice=f"UNDERTEKST: {new_sub.upper()}")
            elif cur_idx == 5:  # Lydspor
                new_aud = self._cycle_cinema_audio_track(step_dir)
                self._show_cinema_hud(duration_sec=7.5, idx=5, notice=f"LYDSPOR: {new_aud.upper()}")
            elif cur_idx == 6:  # Lydutgang (Kun HDMI-TV vs. TV + Rom + direkte leppesynk-finjustering)
                with self._lock:
                    cur_am = str((self._active_tv_movie or {}).get("tv_audio_mode") or "hdmi")
                if key in {"up", "down"} and cur_am == "airplay_lipsync":
                    ls_msg = self._nudge_cinema_lipsync_delay(0.10 if key == "up" else -0.10)
                    self._show_cinema_hud(duration_sec=7.5, idx=6, notice=ls_msg.upper())
                else:
                    new_out = self._toggle_cinema_audio_out_mode()
                    self._show_cinema_hud(duration_sec=7.5, idx=6, notice=f"LYDUTGANG: {new_out.upper()}")
            elif cur_idx == 7:  # Kinolys & Eksplosjonslys
                new_l = self._cycle_cinema_lights_and_fx()
                self._show_cinema_hud(duration_sec=7.5, idx=7, notice=new_l.upper())
            elif cur_idx == 8:  # Avslutt film
                if key == "select":
                    self._hide_cinema_hud()
                    self.stop_all()
                elif key == "up":
                    self._hide_cinema_hud()
                else:
                    self._show_cinema_hud(duration_sec=7.0, idx=8)

    def _on_video_stop(self) -> None:
        self._hide_cinema_hud()
        need_reconcile = False
        with self._lock:
            self._finalize_active_tv_movie_locked()
            if self.source == "video":
                self.source = "idle"
                self.playing = False
                self.track_artist = ""
                self.track_title = ""
                self.track_album = ""
                self.artwork_file = ""
                self._invalidate_aux_cache()
                self._bump_rev_locked()
                need_reconcile = True
        if getattr(self.video, "_active_media_kind", "") == "video":
            self.video.stop()
        if need_reconcile:
            threading.Thread(target=self._reconcile_live_output_engines, name="video-stop-bridge", daemon=True).start()

    def start_tv_webrtc(
        self,
        offer_sdp: str,
        label: str = "PC / Nettleser Skjermdeling",
        pin: str = "",
        admin_bypass: bool = False,
    ) -> dict[str, Any]:
        if not admin_bypass and not self.video.verify_room_pin(pin):
            return {"ok": False, "error_code": "invalid_room_pin", "error": "Feil eller manglende 4-sifret Rom-PIN fra TV-skjermen."}

        if self.backend.cec_auto_wake:
            self.backend.cec_power(True)

        # Avbryt eventuell pågående radio/podkast/video/AirPlay FØR GStreamer webrtcbin tar DRM og lyd
        with self._lock:
            self._interrupt_previous_locked("webrtc")
            self.source = "screencast"
            self.playing = True
            self.active_stream_url = ""
            self.using_airplay_sender = False
            self.current_station = None
            self.track_artist = "WebRTC Skjermdeling"
            self.track_title = label[:160]
            self.track_album = "Sanntids WebRTC (UDP) til HDMI-TV"
            self.artwork_file = ""
            vol, muted = self.volume, self.muted
            self._invalidate_aux_cache()
            self._bump_rev_locked()

        res = self.video.start_webrtc_receiver(offer_sdp=offer_sdp, volume=vol, muted=muted)
        if not res.get("ok"):
            with self._lock:
                if self.source == "screencast" and self.track_artist == "WebRTC Skjermdeling":
                    self.source = "idle"
                    self.playing = False
                    self.track_artist = ""
                    self.track_title = ""
                    self.track_album = ""
                    self._invalidate_aux_cache()
                    self._bump_rev_locked()
            return {
                "ok": False,
                "unavailable": bool(res.get("unavailable", False)),
                "error": str(res.get("error") or "WebRTC-mottaker utilgjengelig."),
            }

        threading.Thread(target=self._reconcile_live_output_engines, name="webrtc-audio-bridge", daemon=True).start()
        return {
            "ok": True,
            "type": "answer",
            "sdp": res["sdp"],
            "cast_token": res.get("cast_token", ""),
            "status": self.get_status(),
        }

    def start_tv_screencast(
        self,
        label: str = "PC / Nettleser Skjermdeling",
        pin: str = "",
        admin_bypass: bool = False,
    ) -> dict[str, Any]:
        if not admin_bypass and not self.video.verify_room_pin(pin):
            return {"ok": False, "error_code": "invalid_room_pin", "error": "Feil eller manglende 4-sifret Rom-PIN fra TV-skjermen."}

        if self.backend.cec_auto_wake:
            self.backend.cec_power(True)
        with self._lock:
            self._interrupt_previous_locked("screencast")
            self.source = "screencast"
            self.playing = True
            self.active_stream_url = ""
            self.using_airplay_sender = False
            self.current_station = None
            self.track_artist = "Trådløs Skjermdeling"
            self.track_title = label[:160]
            self.track_album = "Direktestrøm til HDMI-TV"
            self.artwork_file = ""
            vol, muted = self.volume, self.muted
            self._invalidate_aux_cache()
            self._bump_rev_locked()

        ok, pipe_path, cast_token = self.video.start_screencast_receiver(volume=vol, muted=muted)
        if ok:
            threading.Thread(target=self._reconcile_live_output_engines, name="cast-audio-bridge", daemon=True).start()
        return {"ok": ok, "pipe_path": pipe_path, "cast_token": cast_token, "status": self.get_status()}

    def control_tv_playback(self, action: str) -> dict[str, Any]:
        if action == "toggle_pause":
            paused = self.video.toggle_pause()
            with self._lock:
                self._bump_rev_locked()
            return {"ok": True, "paused": paused, "status": self.get_status()}
        if action == "subtitles":
            return {"ok": self.video.cycle_subtitles(), "status": self.get_status()}
        if action == "audio_track":
            return {"ok": self.video.cycle_audio_track(), "status": self.get_status()}
        return {"ok": False, "error": "Ukjent TV-handling"}

    def apply_room_preset(self, preset_speakers: list[dict[str, Any]]) -> dict[str, Any]:
        ap_speakers = self.airplay_sender.apply_room_preset(preset_speakers)
        self.backend.apply_bluetooth_room_preset(preset_speakers, ap_speakers)
        self.backend.apply_hdmi_room_preset(preset_speakers)
        self._reconcile_live_output_engines()
        with self._lock:
            self._bump_rev_locked()
        return {"ok": True, "airplay_speakers": self.list_all_speakers(), "status": self.get_status()}

    def update_airplay_speaker(
        self,
        speaker_id: str,
        selected: bool | None = None,
        volume: int | None = None,
        linked_room_id: str | None = None,
        linked_room_name: str | None = None,
    ) -> dict[str, Any]:
        sid = (speaker_id or "").strip()
        if sid.lower() == "local_hdmi":
            ok, err_msg = self.backend.set_hdmi_speaker_state(selected=selected, volume=volume)
            if not ok:
                return {
                    "ok": False,
                    "error": err_msg or "Kunne ikke aktivere TV (HDMI)-lyd.",
                    "airplay_speakers": self.list_all_speakers(),
                }
            if selected is None:
                with self._lock:
                    self._bump_rev_locked()
                return {"ok": True, "airplay_speakers": self.list_all_speakers(), "status": self.get_status()}
        elif sid.lower().startswith("bt_"):
            ok, err_msg = self.backend.set_bluetooth_speaker_state(
                sid,
                selected=selected,
                volume=volume,
                linked_room_id=linked_room_id,
                linked_room_name=linked_room_name,
            )
            # Hvis brukeren nettopp knyttet Bluetooth-høyttaleren til et AirPlay-rom som allerede er PÅ, aktiver den med én gang!
            if ok and linked_room_id:
                ap_list = self.airplay_sender.list_speakers()
                target_room = next((r for r in ap_list if r["id"] == linked_room_id), None)
                if target_room and target_room.get("selected"):
                    self.backend.set_bluetooth_speaker_state(sid, selected=True)
            if not ok:
                return {
                    "ok": False,
                    "error": err_msg or "Kunne ikke oppdatere Bluetooth-høyttaler.",
                    "airplay_speakers": self.list_all_speakers(),
                }
        else:
            ok, ap_speakers = self.airplay_sender.set_speaker_state(sid, selected=selected, volume=volume)
            if not ok:
                return {
                    "ok": False,
                    "error": "Kunne ikke oppdatere AirPlay 2-høyttaler.",
                    "airplay_speakers": self.list_all_speakers(),
                }
            # Automatisk rom-kobling: når et AirPlay-rom skrus av/på, skrus tilknyttede Bluetooth-høyttalere av/på samtidig!
            if selected is not None:
                toggled_room = next((r for r in ap_speakers if r["id"] == sid), None)
                r_name = str(toggled_room["name"]) if toggled_room else ""
                self.backend.sync_bluetooth_for_airplay_room(sid, r_name, bool(selected))
                with self._lock:
                    if isinstance(self._active_tv_streaming, dict):
                        if bool(selected):
                            self._active_tv_streaming["tv_audio_mode"] = "multiroom"
                        elif not self.airplay_sender.has_selected_remote_speakers():
                            self._active_tv_streaming["tv_audio_mode"] = "hdmi"
                        self._save_tv_streaming_state(dict(self._active_tv_streaming))

        self._reconcile_live_output_engines()
        with self._lock:
            self._bump_rev_locked()
        return {"ok": True, "airplay_speakers": self.list_all_speakers(), "status": self.get_status()}

    def handle_external_event(
        self,
        source: str,
        event: str,
        title: str = "",
        artist: str = "",
        album: str = "",
    ) -> dict[str, Any]:
        if source not in {"airplay", "spotify", "bluetooth"}:
            return {"ok": False, "error": "Ukjent kilde"}

        need_reconcile = False
        with self._lock:
            if event == "start":
                self._interrupt_previous_locked(source)
                self.source = source
                self.playing = True
                self.current_station = None
                labels = {
                    "airplay": ("AirPlay 2", "Strømmer fra Apple-enhet"),
                    "spotify": ("Spotify Connect", "Strømmer via Spotify"),
                    "bluetooth": ("Bluetooth Audio", "Tilkoblet via Bluetooth A2DP"),
                }
                default_artist, default_title = labels[source]
                self.track_title = title or default_title
                self.track_artist = artist or default_artist
                self.track_album = album
                if source == "bluetooth" and isinstance(self.backend, SimulatorBackend):
                    self.backend.set_simulated_bt_connected(True)
                self._bump_rev_locked()
                need_reconcile = True
            elif event == "stop":
                if self.source == source:
                    self.source = "idle"
                    self.playing = False
                    self.inbound_user_agent = ""
                    self.track_title = ""
                    self.track_artist = ""
                    self.track_album = ""
                    self.artwork_file = ""
                    self._bump_rev_locked()
                    need_reconcile = True
                if source == "bluetooth" and isinstance(self.backend, SimulatorBackend):
                    self.backend.set_simulated_bt_connected(False)

        if need_reconcile:
            threading.Thread(
                target=self._reconcile_live_output_engines,
                name="ext-event-bridge",
                daemon=True,
            ).start()

        return {"ok": True, "status": self.get_status()}

    def _on_external_metadata(self, source: str, meta: dict[str, str]) -> None:
        ev = meta.get("_event", "")
        if ev == "volume_delta":
            with self._lock:
                if not self.playing or self.source != source:
                    return
                cur_vol = self.volume
            if meta.get("mute") == "1":
                threading.Thread(target=self.set_volume, kwargs={"muted": True}, daemon=True).start()
            else:
                try:
                    delta = int(meta.get("delta") or "0")
                except ValueError:
                    delta = 0
                if delta != 0:
                    next_vol = max(0, min(100, cur_vol + delta))
                    threading.Thread(
                        target=self.set_volume,
                        kwargs={"volume": next_vol, "muted": False},
                        daemon=True,
                    ).start()
            return

        need_reconcile = False
        with self._lock:
            if ev == "stop":
                if self.source == source:
                    self.source = "idle"
                    self.playing = False
                    self.inbound_user_agent = ""
                    self.track_title = ""
                    self.track_artist = ""
                    self.track_album = ""
                    self.artwork_file = ""
                    self._invalidate_aux_cache()
                    self._bump_rev_locked()
                    need_reconcile = True
            else:
                if "user_agent" in meta and meta.get("user_agent"):
                    new_ua = str(meta["user_agent"])
                    if new_ua != self.inbound_user_agent:
                        self.inbound_user_agent = new_ua
                        need_reconcile = True
                if self.source != source:
                    if source in {"airplay", "bluetooth"} and (ev == "start" or meta.get("title") or meta.get("artist")):
                        self._interrupt_previous_locked(source)
                        self.source = source
                        self.playing = True
                        if self._fleet_peer_meta_active_until <= time.monotonic():
                            self.current_station = None
                        self._invalidate_aux_cache()
                        need_reconcile = True
                    else:
                        return
                # Ikke la OwnTone RAOP-pipe («inbound.pcm») overskrive rik CD/Radio/Vinyl-metadata dyttet fra master-Midio!
                if self._is_downstream_owntone_airplay_locked() and self._fleet_peer_meta_active_until > time.monotonic():
                    self._bump_rev_locked()
                else:
                    if meta.get("title"):
                        if meta["title"] != self.track_title:
                            self.track_started_ts = time.time()
                        self.track_title = meta["title"]
                    if meta.get("artist"):
                        self.track_artist = meta["artist"]
                    if "album" in meta and meta.get("album") is not None:
                        self.track_album = meta.get("album", "")
                    if "artwork" in meta and meta.get("artwork") is not None:
                        self.artwork_file = meta.get("artwork", "")
                    self._bump_rev_locked()

        self._live_meta_event.set()
        if hasattr(self, "atmosphere"):
            try:
                self._refresh_atmosphere_palette()
            except Exception:
                pass
        if hasattr(self, "video"):
            try:
                self.video.notify_media_state_changed()
            except Exception:
                pass

        if need_reconcile:
            threading.Thread(
                target=self._reconcile_live_output_engines,
                name="ext-meta-bridge",
                daemon=True,
            ).start()

    def stop_all(self) -> dict[str, Any]:
        with self._lock:
            if self.source == "audiobook" and self.current_audiobook:
                snap = dict(self.current_audiobook)
                snap["stopped_at"] = time.time()
                self.last_stopped_audiobook = snap
            if self._active_tv_movie is not None:
                self._finalize_active_tv_movie_locked()
            if self._active_tv_streaming is not None:
                self._clear_active_tv_streaming_locked(send_home_cmd=True)
            prev = self.source
            self._fade_generation += 1
            self.source = "idle"
            self.playing = False
            self.current_station = None
            self.current_audiobook = None
            self.sleep_end_of_chapter = False
            self.sleep_eoc_target_chapter = -1
            self.track_title = ""
            self.track_artist = ""
            self.track_album = ""
            self.artwork_file = ""
            self.radio_icy_raw = ""
            self.radio_icy_art_url = ""
            self.alarm_fallback_active = False
            was_sleep_fade = bool(self.sleep_fade_active)
            if was_sleep_fade:
                self.volume = self.pre_fade_volume
                self.sleep_fade_active = False
            restored_master_vol = int(self.volume)

        if was_sleep_fade:
            self.airplay_sender.sync_master_baseline(restored_master_vol)

        self.icy_watcher.set_target("")
        self.line_in.stop_routing()
        self.rtlsdr.stop()
        self.usb_cd.stop_playback()
        self.atmosphere.soundscape.set_soundscape(mode="off")
        self._cancel_trueroom_resources()
        # Tilbakestill midlertidig VU/RTA/3D-visning til standard Albumcover når avspillingen stoppes
        if self.video.tv_widgets.get_now_playing_viz() != "cover":
            self.video.tv_widgets.configure({"now_playing_viz": "cover"})

        with self._playback_io_lock:
            if prev == "audiobook":
                self.backend.set_playback_speed(1.0)
            self.backend.stop_inbound_pipe_feeder()
            self.backend.stop_radio()
            self.airplay_sender.stop()
            if was_sleep_fade or prev == "alarm":
                self.airplay_sender.restore_saved_speaker_volumes(only_selected=False, seed_missing=False)
            self.video.stop()
        self._cancel_sync_cal_resources()
        with self._lock:
            self.inbound_airplay_bridge_active = False
            self.using_airplay_sender = False
            self.using_local_backend = False
            self.active_stream_url = ""
            self.current_library_path = ""
            self.current_library_uri = ""
            self.current_podcast = None
            self.media_position_sec = 0
            self.media_duration_sec = 0
            self._bump_rev_locked()
        if prev in {"airplay", "spotify", "bluetooth"}:
            self.backend.interrupt_external_source(prev)
        return {"ok": True, "status": self.get_status()}

    def set_volume(self, volume: int | None = None, muted: bool | None = None) -> dict[str, Any]:
        with self._lock:
            if volume is not None:
                self.volume = max(0, min(100, int(volume)))
                if not self.sleep_fade_active:
                    self.pre_fade_volume = self.volume
            if muted is not None:
                self.muted = bool(muted)
            vol, is_muted = self.volume, self.muted
            hdmi_only_video = bool(
                (
                    self.playing
                    and self.source == "video"
                    and (not isinstance(self._active_tv_movie, dict) or self._active_tv_movie.get("tv_audio_mode") == "hdmi")
                )
                or (
                    isinstance(self._active_tv_streaming, dict)
                    and self._active_tv_streaming.get("tv_audio_mode") != "multiroom"
                )
            )
            should_persist = not self.sleep_fade_active and self.source != "alarm"
            self._bump_rev_locked()

        if hdmi_only_video and volume is not None:
            self.movies.update_config({"cinema_volume_pct": vol})
            if not self.backend.has_selected_bluetooth_speakers():
                self.backend.set_hdmi_speaker_state(volume=vol)

        self._apply_live_volume_targets(vol, is_muted, persist_speakers=(should_persist and not hdmi_only_video))
        if should_persist and not hdmi_only_video:
            self.airplay_sender.save_master_state(vol, is_muted)
        return {"ok": True, "volume": vol, "muted": is_muted}

    def _current_lyrics_elapsed_sec_locked(self, lookahead_sec: float = 0.0) -> float:
        """Returnerer nøyaktig, sanntids-interpolert avspillingstid (sekunder) justert for CD spin-up og AirPlay 2-bro."""
        if not self.playing:
            return round(float(self._media_pos_float or self.media_position_sec), 2) if self.source in {"library", "nas", "cd", "podcast"} else 0.0
        if self.source in {"library", "nas", "cd", "podcast"}:
            if self._media_pos_sampled_ts <= 0.0 and self.media_position_sec <= 0:
                return 0.0
            base_f = self._media_pos_float if self._media_pos_sampled_ts > 0.0 else float(max(0, int(self.media_position_sec)))
            interp = max(0.0, min(4.5, time.time() - self._media_pos_sampled_ts)) if self._media_pos_sampled_ts > 0.0 else 0.0
            raw = base_f + interp
        else:
            raw = max(0.0, time.time() - self.track_started_ts)
        # Når lokal PCM rutes via pw-record -> OwnTone FIFO -> AirPlay 2-rom, har høyttalerne ~2.2 s buffer-latens
        if self.inbound_airplay_bridge_active and raw > 0.0:
            raw = max(0.0, raw - 2.2)
        if raw > 0.0 and lookahead_sec != 0.0:
            raw = max(0.0, raw + lookahead_sec)
        return round(raw, 2)

    def _apply_live_volume_targets(
        self,
        vol: int,
        is_muted: bool,
        *,
        persist_speakers: bool = True,
        scale_ratio: float | None = None,
    ) -> None:
        self.backend.set_master_volume(vol, is_muted)
        if self._is_video_bus_unity_gain():
            self.video.set_volume(100, False)
        else:
            self.video.set_volume(vol, is_muted)
        with self._lock:
            use_multi = bool(self.using_airplay_sender)
            hdmi_only_video = bool(
                (
                    self.playing
                    and self.source == "video"
                    and (not isinstance(self._active_tv_movie, dict) or self._active_tv_movie.get("tv_audio_mode") == "hdmi")
                )
                or (
                    isinstance(self._active_tv_streaming, dict)
                    and self._active_tv_streaming.get("tv_audio_mode") != "multiroom"
                )
            )
        if not hdmi_only_video and (
            use_multi or (self.airplay_sender.is_available() and self.airplay_sender.has_selected_remote_speakers())
        ):
            self.airplay_sender.set_master_volume(
                vol,
                is_muted,
                persist_speakers=persist_speakers,
                scale_ratio=scale_ratio,
            )
        elif scale_ratio is None:
            self.airplay_sender.sync_master_baseline(vol)

    def set_sleep_timer(self, minutes: int, mode: str = "minutes") -> dict[str, Any]:
        clean_mode = (mode or "minutes").strip().lower()
        mins = max(0, min(240, int(minutes)))
        restore_apply: tuple[int, bool] | None = None
        with self._lock:
            if clean_mode == "end_of_chapter":
                if self.source == "audiobook" and self.playing and self.current_audiobook:
                    self.sleep_until_ts = 0.0
                    self.sleep_end_of_chapter = True
                    self.sleep_eoc_target_chapter = int(self.current_audiobook.get("chapter_index") or 0)
                    if not self.sleep_fade_active:
                        self.pre_fade_volume = self.volume
                    self.sleep_fade_active = False
                    self._bump_rev_locked()
                else:
                    return {"ok": False, "error": "«Ved kapittelslutt» krever at en lydbok spilles av."}
            elif mins == 0:
                self.sleep_until_ts = 0.0
                self.sleep_end_of_chapter = False
                self.sleep_eoc_target_chapter = -1
                if self.sleep_fade_active:
                    self.volume = self.pre_fade_volume
                    self.sleep_fade_active = False
                    restore_apply = (self.volume, self.muted)
                self._bump_rev_locked()
            else:
                self.sleep_end_of_chapter = False
                self.sleep_eoc_target_chapter = -1
                self.sleep_until_ts = time.time() + (mins * 60)
                if not self.sleep_fade_active:
                    self.pre_fade_volume = self.volume
                self.sleep_fade_active = False
                self._bump_rev_locked()
        if restore_apply is not None:
            self._apply_live_volume_targets(restore_apply[0], restore_apply[1])
        return {
            "ok": True,
            "sleep_mode": "end_of_chapter" if self.sleep_end_of_chapter else ("timer" if self.sleep_until_ts > 0 else "off"),
            "sleep_remaining_sec": self._sleep_remaining_sec(),
        }

    def _sleep_remaining_sec(self) -> int:
        if self.sleep_end_of_chapter and self.source == "audiobook" and self.playing and self.current_audiobook:
            ch_end = int(self.current_audiobook.get("chapter_end_sec") or 0)
            b_pos = int(self.current_audiobook.get("book_position_sec") or self.media_position_sec)
            spd = max(0.5, float(self.current_audiobook.get("playback_speed") or 1.0))
            return max(1, int(round(max(0, ch_end - b_pos) / spd)))
        if self.sleep_until_ts <= 0:
            return 0
        return max(0, int(self.sleep_until_ts - time.time()))

    # --- Vekkerklokke med Rom-scene, Fade-In og Offline Fallback ---
    def trigger_alarm(self, alarm: dict[str, Any], force_fallback: bool = False) -> dict[str, Any]:
        station_slug = str(alarm.get("station_slug", ""))
        station = self.stations_by_slug.get(station_slug)
        if not station and self.stations_by_slug:
            station = next(iter(self.stations_by_slug.values()))

        # Hvis alarmen er knyttet til en rom-scene, aktiver både AirPlay 2-, Bluetooth- og TV (HDMI)-høyttalere i rommet
        preset_speakers = alarm.get("room_preset_speakers")
        if isinstance(preset_speakers, list):
            ap_applied = self.airplay_sender.apply_room_preset(preset_speakers)
            self.backend.apply_bluetooth_room_preset(preset_speakers, ap_applied)
            self.backend.apply_hdmi_room_preset(preset_speakers)
        elif alarm.get("room_preset_id") is None and "room_preset_id" in alarm:
            # Eksplisitt «Kun lokal Pi» valgt på alarmen
            ap_applied = self.airplay_sender.apply_room_preset([])
            self.backend.apply_bluetooth_room_preset([], ap_applied)
            self.backend.apply_hdmi_room_preset([])

        want_airplay, want_local = self._active_engine_targets()
        target_vol = max(10, min(100, int(alarm.get("target_volume", 55))))
        fade_sec = max(0, min(300, int(alarm.get("fade_in_sec", 45))))
        label = str(alarm.get("label", "Vekkerklokke"))

        with self._lock:
            self._interrupt_previous_locked("alarm")
            self._fade_generation += 1
            gen = self._fade_generation
            self.source = "alarm"
            self.playing = True
            self.muted = False
            self.active_stream_url = str(station["stream_url"]) if station else ""
            self.using_airplay_sender = want_airplay and not force_fallback
            self.using_local_backend = want_local or force_fallback
            start_vol = 8 if fade_sec > 0 else target_vol
            self.volume = start_vol
            self.pre_fade_volume = target_vol
            self.current_station = station
            self.track_artist = f"Alarm: {label}"
            self.track_title = station["name"] if station else "Lokal vekketone"
            self.track_album = "Myk oppvåkning aktiv" if fade_sec > 0 else ""
            self._bump_rev_locked()

        self.backend.set_master_volume(start_vol, False)
        self.airplay_sender.sync_master_baseline(target_vol)
        if force_fallback or not station:
            with self._lock:
                self.alarm_fallback_active = True
                self.using_airplay_sender = False
                self.using_local_backend = True
                self.track_title = "Lokal fallback-vekketone (nettverksreserve)"
                self._bump_rev_locked()
            self.backend.play_fallback_alarm(start_vol)
        else:
            st_url = str(station["stream_url"])
            if want_airplay:
                self.airplay_sender.restore_saved_speaker_volumes(only_selected=True, seed_missing=True)
                if fade_sec > 0:
                    init_ratio = max(0.08, min(1.0, float(start_vol) / float(max(1, target_vol))))
                    self.airplay_sender.set_master_volume(
                        start_vol,
                        False,
                        persist_speakers=False,
                        scale_ratio=init_ratio,
                    )
            with self._playback_io_lock:
                _, bridge_on = self._start_internal_playback_io_locked(
                    ap_target=st_url,
                    loc_target=st_url,
                    want_airplay=want_airplay,
                    want_local=want_local,
                    vol=start_vol,
                    muted=False,
                    start_sec=0,
                    active_src="alarm",
                )
            with self._lock:
                self.inbound_airplay_bridge_active = bridge_on

        threading.Thread(
            target=self._run_alarm_fade_and_watchdog,
            args=(gen, start_vol, target_vol, fade_sec, force_fallback or not station),
            name="alarm-fade-watchdog",
            daemon=True,
        ).start()
        return {"ok": True, "status": self.get_status()}

    def _run_alarm_fade_and_watchdog(
        self,
        generation: int,
        start_vol: int,
        target_vol: int,
        fade_sec: int,
        already_fallback: bool,
    ) -> None:
        started = time.time()
        checked_fallback = already_fallback
        steps = max(1, fade_sec)

        while not self._stop_event.is_set():
            time.sleep(1.0)
            with self._lock:
                if self._fade_generation != generation or self.source != "alarm" or not self.playing:
                    return
                use_ap = bool(self.using_airplay_sender)
                use_loc = bool(self.using_local_backend)
            elapsed = time.time() - started

            # Offline-sikring etter 10 sekunder hvis radiostrømmen feiler (både lokalt og på AirPlay 2)
            if not checked_fallback and elapsed >= 10.0:
                checked_fallback = True
                with self._lock:
                    bridge_now = bool(self.inbound_airplay_bridge_active)
                stream_ok = (
                    self.airplay_sender.is_player_healthy()
                    if (use_ap and not (use_loc or bridge_now))
                    else self.backend.is_stream_healthy()
                )
                if not stream_ok:
                    logger.warning("Radiostrøm svarte ikke innen 10s under alarm – bytter til lokal vekketone!")
                    with self._lock:
                        if self._fade_generation == generation and self.source == "alarm":
                            self.alarm_fallback_active = True
                            self.using_local_backend = True
                            self.track_title = "Lokal fallback-vekketone (strøm utilgjengelig)"
                            cur_vol = self.volume
                            self._bump_rev_locked()
                        else:
                            return
                    self.backend.play_fallback_alarm(cur_vol)
                    if use_ap:
                        pipe_uri = self.airplay_sender.ensure_bridge_pipe_uri()
                        if pipe_uri and self.backend.start_inbound_pipe_feeder(self.airplay_sender.bridge_fifo_path):
                            ok_fb_ap = self.airplay_sender.play_stream(pipe_uri, volume=cur_vol)
                            with self._lock:
                                self.inbound_airplay_bridge_active = ok_fb_ap
                                self.using_airplay_sender = ok_fb_ap

            if fade_sec > 0 and elapsed <= fade_sec:
                ratio = min(1.0, elapsed / float(steps))
                new_vol = int(round(start_vol + (target_vol - start_vol) * ratio))
                sp_ratio = max(0.08, min(1.0, float(new_vol) / float(max(1, target_vol))))
                with self._lock:
                    if self._fade_generation == generation and self.source == "alarm":
                        self.volume = new_vol
                self._apply_live_volume_targets(new_vol, False, persist_speakers=False, scale_ratio=sp_ratio)
            elif elapsed > max(fade_sec, 11.0):
                with self._lock:
                    if self._fade_generation == generation and self.source == "alarm":
                        self.volume = target_vol
                        self.track_album = ""
                self._apply_live_volume_targets(target_vol, False, persist_speakers=False, scale_ratio=1.0)
                self.airplay_sender.sync_master_baseline(target_vol)
                return

    def _background_loop(self) -> None:
        tick_count = 0
        while not self._stop_event.is_set():
            time.sleep(1.0)
            tick_count += 1
            try:
                self._tick_sleep_timer()
                self._tick_alarms()
                self._tick_icy_metadata()
                self._tick_media_progress()
                with self._lock:
                    playing_now = bool(self.playing)
                    streaming_now = self._active_tv_streaming is not None
                ss_now = bool(self.atmosphere.soundscape.status().get("active"))
                if (
                    playing_now
                    or streaming_now
                    or ss_now
                    or self.video._active_media_kind not in {"idle", "hud"}
                    or self.video._uxplay_client_connected
                ):
                    self._last_user_activity_mono = time.monotonic()
                    self._cec_auto_standby_sent = False
                else:
                    sb_min = self.video.tv_widgets.get_auto_cec_standby_min()
                    if sb_min > 0 and not self._cec_auto_standby_sent:
                        if (time.monotonic() - self._last_user_activity_mono) >= (sb_min * 60.0):
                            self._cec_auto_standby_sent = True
                            logger.info("Ingen aktivitet på %d min – setter TV i HDMI-CEC standby.", sb_min)
                            threading.Thread(target=self.cec_remote.standby_tv, name="auto-cec-standby", daemon=True).start()

                w_bundle = self.video.tv_widgets.get_hud_overlay_bundle()
                np_viz = str(w_bundle.get("now_playing_viz") or "cover")
                tv_lyr_on = bool(w_bundle.get("tv_lyrics_enabled", True))
                tv_viz_on = self._sync_audio_meter_tap(np_viz=np_viz)
                if tv_viz_on:
                    with self.video._lock:
                        self.video._live_viz_snapshot = self.audio_meter.get_snapshot(mark_subscriber=False)
                    self.video._refresh_standby_hud_if_idle(force=False)
                elif playing_now and (tv_lyr_on or np_viz == "lyrics"):
                    self.video._refresh_standby_hud_if_idle(force=False)
                if tick_count % 2 == 0:
                    self._tick_dab_and_radio_fallback()
                    self._tick_track_history()
                    self._tick_fleet_peer_metadata_sync()
                    self._refresh_atmosphere_palette()
                    if self.mqtt.status().get("connected"):
                        self.mqtt.publish_state(self.get_status())
                if tick_count % 4 == 0:
                    self._tick_inbound_bridge_watchdog()
                    with self._lock:
                        can_learn_vol = (
                            bool(self.playing)
                            and bool(self.using_airplay_sender)
                            and self.source not in {"idle", "alarm", "calibration"}
                            and not self.sleep_fade_active
                            and not self._announce_active
                            and not self.muted
                            and (time.time() - self._last_play_start_ts) >= 6.0
                        )
                    if can_learn_vol:
                        self.airplay_sender.learn_live_playing_volumes()
                if tick_count % 8 == 0:
                    self._tick_follow_me_peer_rssi()
                if tick_count % 30 == 0:
                    self._tick_nightly_auto_update()
                if tick_count % 60 == 0:
                    with self._lock:
                        idle_now = not self.playing and self.source == "idle" and self._active_tv_streaming is None
                    if idle_now:
                        self.airplay_sender.sync_owntone_config(allow_restart=True)
            except Exception as exc:
                logger.debug("Bakgrunnssjekk-feil: %s", exc)

    def _publish_mqtt_atmosphere_light(
        self,
        topic: str,
        rgb: tuple[int, int, int],
        brightness_pct: int,
        transition_s: float = 0.0,
    ) -> None:
        if hasattr(self, "mqtt") and self.mqtt is not None:
            self.mqtt.publish_direct_light_command(topic, rgb, brightness_pct, transition_s=transition_s)

    def _sync_audio_meter_tap(self, np_viz: str | None = None) -> bool:
        """Sikrer umiddelbar PipeWire-lydtapping på riktig buss (midio_input_bus vs midio_owntone_out) når Eksplosjonsmodus / VU er aktiv."""
        with self._lock:
            playing_now = bool(self.playing)
            streaming_now = self._active_tv_streaming is not None
        if np_viz is None:
            try:
                np_viz = str(self.video.tv_widgets.get_now_playing_viz() or "cover")
            except Exception:
                np_viz = "cover"
        media_active_now = playing_now or streaming_now
        tv_viz_on = playing_now and np_viz in {"vu", "spectrum", "spectrum3d"}
        smart_light_on = media_active_now and self._is_smart_light_music_reactive()
        need_meter_tap = media_active_now and (
            tv_viz_on
            or smart_light_on
            or self.audio_meter.is_wanted(tv_viz_active=tv_viz_on)
        )
        cap_sink = self._resolve_audio_meter_target_sink() if need_meter_tap else ""
        self.audio_meter.set_playback_state(
            media_active_now,
            tv_viz_active=(tv_viz_on or smart_light_on),
            capture_target=cap_sink,
        )
        return tv_viz_on

    def _is_smart_light_music_reactive(self) -> bool:
        cfg_atm = self.atmosphere._cfg
        mqtt_topic = str(cfg_atm.get("mqtt_light_topic") or "").strip()
        any_light = bool(
            (cfg_atm.get("wled_enabled") and cfg_atm.get("wled_host"))
            or (cfg_atm.get("hue_enabled") and cfg_atm.get("hue_app_key"))
            or (
                cfg_atm.get("ha_enabled")
                and cfg_atm.get("ha_url")
                and cfg_atm.get("ha_token")
                and cfg_atm.get("ha_entity_ids")
            )
            or (mqtt_topic and "/" in mqtt_topic and not mqtt_topic.startswith("$"))
        )
        if not any_light:
            return False
        if self.atmosphere.is_cinema_fx_active():
            return True
        return bool(cfg_atm.get("wled_bass_reactive") or cfg_atm.get("active_mood") in {"album_glow", "party_pulse"})

    def _get_live_audio_lead_sec(self) -> float:
        """Hvor mange sekunder VU-tappet PipeWire-buss ligger foran de faktiske AirPlay 2-høyttalerne / TV-bildet (låsefri)."""
        if not (self.playing or self._active_tv_streaming is not None):
            return 0.0
        if getattr(self.backend, "_use_owntone_sync_bus", False):
            try:
                sync_cfg = self.backend.get_audio_sync_config()
                off_ms = int(sync_cfg.get("owntone_offset_ms", 0))
                if off_ms < 0:
                    return round(max(0.0, min(1.8, (-off_ms - 45) / 1000.0)), 3)
            except Exception:
                pass
            return 0.0
        if self.source == "video" and isinstance(self._active_tv_movie, dict):
            vid_d = float(self._active_tv_movie.get("audio_delay_sec") or 0.0)
            if vid_d < -0.05:
                return round(min(3.2, abs(vid_d)), 3)
            return 0.0
        if not self.inbound_airplay_bridge_active or self.using_local_backend:
            return 0.0
        try:
            sync_cfg = self.backend.get_audio_sync_config()
            raw_ms = int(sync_cfg.get("airplay_delay_ms", 2000)) + int(sync_cfg.get("airplay_trim_ms", 0))
            return round(max(0.0, min(3.2, raw_ms / 1000.0)), 3)
        except Exception:
            return 1.8

    def _get_live_audio_frame(self) -> dict[str, Any]:
        if not (self.playing or self._active_tv_streaming is not None):
            return {"active": False, "seq": 0, "spectrum": []}
        light_active = self._is_smart_light_music_reactive()
        return self.audio_meter.get_snapshot(mark_subscriber=light_active)

    def _get_live_audio_bands(self) -> tuple[float, float, float]:
        if not (self.playing or self._active_tv_streaming is not None):
            return (0.0, 0.0, 0.0)
        light_active = self._is_smart_light_music_reactive()
        snap = self.audio_meter.get_snapshot(mark_subscriber=light_active)
        spec = snap.get("spectrum")
        if isinstance(spec, list) and len(spec) >= 12:
            n = len(spec)
            b_end = min(5, n)
            m_end = min(14, n)
            bass = sum(float(x) for x in spec[:b_end]) / max(1, b_end)
            mid = sum(float(x) for x in spec[b_end:m_end]) / max(1, m_end - b_end)
            high = sum(float(x) for x in spec[m_end:]) / max(1, n - m_end) if n > m_end else mid * 0.5
            return (
                round(max(0.0, min(1.0, bass)), 3),
                round(max(0.0, min(1.0, mid)), 3),
                round(max(0.0, min(1.0, high)), 3),
            )
        if isinstance(spec, list) and len(spec) >= 4:
            bass = round(max(0.0, min(1.0, sum(float(x) for x in spec[:4]) / 4.0)), 3)
            return (bass, round(bass * 0.75, 3), round(bass * 0.45, 3))
        return (0.0, 0.0, 0.0)

    def _get_live_bass_energy(self) -> float:
        return self._get_live_audio_bands()[0]

    def _refresh_atmosphere_palette(self) -> None:
        with self._lock:
            art_f = str(self.artwork_file or "")
            acc = str((self.current_station or {}).get("accent_color") or "")
            identity = self._media_identity_key_locked()
            alarm_fb = bool(self.alarm_fallback_active)
        live_art = ""
        if not alarm_fb:
            with self._live_meta_lock:
                if self._live_display_meta.get("identity") == identity:
                    live_art = str(self._live_display_meta.get("artwork_path") or "")
        art_path = ""
        for candidate in (art_f, live_art):
            if not candidate:
                continue
            if Path(candidate).is_file():
                art_path = candidate
                break
            res = resolve_live_art_file(candidate)
            if res:
                art_path = str(res)
                break
        self.atmosphere.update_artwork(art_path or None, fallback_accent=acc)

    def _set_web_banner(self, message: str, title: str = "KUNNGJØRING", duration_sec: float = 14.0) -> None:
        now = time.time()
        with self._lock:
            self._web_announcement_banner = {
                "id": secrets.token_hex(4),
                "title": (title or "KUNNGJØRING").strip()[:36],
                "message": (message or "").strip()[:140],
                "created_at": now,
                "expires_at": now + max(4.0, min(45.0, float(duration_sec))),
            }
            self._bump_rev_locked()

    def _get_active_web_banner_locked(self) -> dict[str, Any] | None:
        b = self._web_announcement_banner
        if not isinstance(b, dict):
            return None
        if float(b.get("expires_at") or 0.0) <= time.time():
            self._web_announcement_banner = None
            return None
        return dict(b)

    def _tick_follow_me_peer_rssi(self) -> None:
        st_fm = self.follow_me.status()
        if not st_fm.get("enabled") or not st_fm.get("tracked_hash") or self.backend.is_simulator:
            return
        t_hash = str(st_fm["tracked_hash"])
        peers = self.discover_lan_midio_peers(force=False)
        readings: list[dict[str, Any]] = []
        ssl_ctx = ssl.create_default_context()
        ssl_ctx.check_hostname = False
        ssl_ctx.verify_mode = ssl.CERT_NONE
        for p in peers:
            p_ip = str(p.get("ip") or "").strip()
            if not p_ip:
                continue
            p_id = str(p.get("fleet_id") or p.get("hostname") or p_ip)
            p_name = str(p.get("display_name") or p.get("hostname") or p_ip)
            for proto in ("https", "http"):
                url = f"{proto}://{p_ip}/api/player/fleet/presence-rssi?hash={t_hash}"
                try:
                    req = urllib.request.Request(
                        url,
                        headers={"Accept": "application/json", "User-Agent": "MidioFollowMe/1.0", "X-Midio-Fleet-Sync": "1"},
                    )
                    cm = urllib.request.urlopen(req, timeout=1.6, context=ssl_ctx) if proto == "https" else urllib.request.urlopen(req, timeout=1.4)
                    with cm as resp:
                        data = json.loads(resp.read(16_384).decode("utf-8", errors="replace"))
                        if isinstance(data, dict) and data.get("ok"):
                            readings.append({
                                "peer_id": p_id,
                                "name": p_name,
                                "host": str(p.get("hostname_local") or p_ip),
                                "rssi_dbm": data.get("rssi_dbm") if data.get("fresh") else None,
                                "updated_at": data.get("updated_at") or time.time(),
                            })
                            break
                except Exception:
                    continue
        if readings:
            self.follow_me.update_peer_readings(readings)

    def _on_follow_me_handoff(self, target_owner_id: str) -> None:
        """Utfører myk 2-sekunders sample-synkronisert volum-crossfade mellom Midio-bokser når brukeren bytter rom."""
        with self._lock:
            is_play = bool(self.playing)
            base_vol = max(20, min(90, int(self.volume)))
        if not is_play:
            return
        mode = str(self.follow_me.status().get("config", {}).get("mode") or "move")
        peers = self.discover_lan_midio_peers(force=False)
        logger.info("Følg meg i huset: bruker beveget seg til '%s' (modus=%s) – fader lyd mykt over!", target_owner_id, mode)

        if target_owner_id == "self":
            if mode == "move":
                self.fleet_sync_group(enable=False)
            self._set_web_banner(f"Lyden fulgte deg til {self.device_name}", title="FØLG MEG I HUSET", duration_sec=8.0)
            return

        hit = next(
            (
                p
                for p in peers
                if target_owner_id in {str(p.get("fleet_id") or ""), str(p.get("hostname") or ""), str(p.get("ip") or "")}
            ),
            None,
        )
        if not hit:
            return
        peer_label = str(hit.get("display_name") or hit.get("hostname") or target_owner_id)
        self.fleet_sync_group(peer_names=[peer_label], enable=True, group_volume=base_vol)
        if mode == "move" and not self.backend.is_simulator:
            # I 'move'-modus dempes lokalt HDMI-rom forsiktig slik at lyden følger brukeren inn i naboboksen uten å vekke forlatt rom
            if self.backend.has_selected_hdmi_speaker():
                self.backend.set_hdmi_speaker_state(selected=False)
        self._set_web_banner(f"Lyden fulgte deg til {peer_label}", title="FØLG MEG I HUSET", duration_sec=8.0)

    def _tick_inbound_bridge_watchdog(self) -> None:
        ss_active = bool(self.atmosphere.soundscape.status().get("active"))
        with self._lock:
            bridge_on = self.inbound_airplay_bridge_active
            cur_src = self.source
            is_playing = self.playing
            stream_mr = bool(
                isinstance(self._active_tv_streaming, dict)
                and self._active_tv_streaming.get("tv_audio_mode") == "multiroom"
            )
            is_active = (is_playing and cur_src != "idle") or ss_active or stream_mr
        if is_active and bridge_on:
            if not self.backend.is_inbound_pipe_feeder_active():
                self._reconcile_live_output_engines()
            elif not self.airplay_sender.ensure_playing():
                self._reconcile_live_output_engines()

        # Selvreparasjon: hvis pipewire-pulse noen gang har blitt restartet mister shairport-sync (audio_pa)
        # sin faste pa_context og forsvinner fra wpctl status selv om systemd-tjenesten kjører.
        # Unngå hyppige wpctl-kall (maks 1 gang per 60 s, og aldri mens TV-strømming eller film spiller aktivt!).
        with self._lock:
            tv_media_busy = bool(self._active_tv_streaming is not None or (self.playing and self.source == "video"))
        if not self.backend.is_simulator and not tv_media_busy and shutil.which("wpctl"):
            now = time.monotonic()
            last_heal = getattr(self, "_last_shairport_heal_ts", 0.0)
            if (now - last_heal) >= 60.0:
                self._last_shairport_heal_ts = now
                try:
                    sp_act = subprocess.run(
                        ["systemctl", "is-active", "--quiet", "shairport-sync.service"],
                        timeout=1.5,
                        check=False,
                    )
                    if sp_act.returncode == 0:
                        uid = os.getuid()
                        env = dict(os.environ)
                        env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid}")
                        wp = subprocess.run(
                            ["wpctl", "status"],
                            capture_output=True,
                            text=True,
                            timeout=2.0,
                            env=env,
                            check=False,
                        )
                        if wp.returncode == 0 and "PipeWire" in wp.stdout and "Shairport Sync" not in wp.stdout:
                            logger.warning("shairport-sync mangler PipeWire-tilkobling – restarter shairport-sync.service automatisk.")
                            subprocess.run(
                                ["sudo", "-n", "/usr/bin/systemctl", "restart", "shairport-sync.service"],
                                timeout=4.0,
                                check=False,
                            )
                except Exception:
                    pass

    def _tick_nightly_auto_update(self) -> None:
        if not self.updater.auto_update_enabled or self.backend.is_simulator:
            return
        now = dt.datetime.now()
        today_iso = now.date().isoformat()
        if self._last_auto_update_date == today_iso:
            return
        if not (now.hour == 4 and 10 <= now.minute <= 25):
            return

        with self._lock:
            if self.playing or self.source != "idle" or self._active_tv_streaming is not None:
                return
            alarms_snapshot = list(self.alarms)

        # Sjekk at ingen vekkerklokke skal ringe de neste 60 minuttene
        now_mins = now.hour * 60 + now.minute
        weekday_bit = 1 << now.weekday()
        for al in alarms_snapshot:
            if not al.get("is_enabled"):
                continue
            if not (int(al.get("days_bitmask", 0)) & weekday_bit):
                continue
            parts = str(al.get("alarm_time", "00:00"))[:5].split(":")
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                al_mins = int(parts[0]) * 60 + int(parts[1])
                if 0 <= (al_mins - now_mins) <= 60:
                    return

        self._last_auto_update_date = today_iso
        st = self.updater.get_status(force_check=True)
        if st.get("update_available"):
            logger.info("Nattlig auto-oppdatering: ny versjon %s funnet – starter oppgradering!", st.get("latest_sha"))
            self.updater.start_upgrade()
        else:
            threading.Thread(
                target=self.updater.prune_docker_build_cache,
                name="midio-nightly-docker-prune",
                daemon=True,
            ).start()

    def _tick_media_progress(self) -> None:
        with self._lock:
            if self.source not in {"podcast", "library", "nas", "cd", "audiobook"} or not self.playing:
                return
            cur_src = self.source
            use_multi = self.using_airplay_sender and not self.inbound_airplay_bridge_active
            since_start = time.time() - self._last_play_start_ts
            has_queue = len(self._play_queue) > 0
            cur_pos = self.media_position_sec
            cur_dur = self.media_duration_sec
            ab_snap = dict(self.current_audiobook) if (self.source == "audiobook" and self.current_audiobook) else None

        if cur_src == "audiobook" and ab_snap:
            f_pos, f_dur = self.backend.get_playback_progress()
            book = self.audiobooks.get_book(ab_snap["book_uid"])
            if not book:
                return
            chapters = book.get("chapters") or []
            files = book.get("files") or []
            f_idx = int(ab_snap.get("file_index") or 0)
            f_start = int(ab_snap.get("file_start_sec") or 0)
            total_dur = max(1, int(book.get("duration_sec") or 1))

            if f_pos > 0 or f_dur > 0:
                book_pos = min(total_dur, max(0, f_start + f_pos))
                active_chap = chapters[0] if chapters else {"index": 0, "title": book["title"], "start_sec": 0, "end_sec": total_dur}
                for ch in chapters:
                    if ch["start_sec"] <= book_pos < ch["end_sec"]:
                        active_chap = ch
                        break
                else:
                    if chapters and book_pos >= chapters[-1]["start_sec"]:
                        active_chap = chapters[-1]

                with self._lock:
                    if self.source == "audiobook" and self.playing and self.current_audiobook:
                        old_ch = int(self.current_audiobook.get("chapter_index") or 0)
                        new_ch = int(active_chap.get("index") or 0)
                        self.current_audiobook.update(
                            {
                                "chapter_index": new_ch,
                                "chapter_title": str(active_chap.get("title") or book["title"]),
                                "chapter_start_sec": int(active_chap.get("start_sec") or 0),
                                "chapter_end_sec": int(active_chap.get("end_sec") or total_dur),
                                "file_position_sec": int(f_pos),
                                "book_position_sec": int(book_pos),
                                "book_duration_sec": total_dur,
                            }
                        )
                        self.media_position_sec = int(book_pos)
                        self.media_duration_sec = total_dur
                        self._media_pos_float = float(book_pos)
                        self._media_pos_sampled_ts = time.time()
                        new_t = f"{book['title']} · {active_chap.get('title') or ''}"[:200]
                        if self.track_title != new_t or old_ch != new_ch or (book_pos % 4 == 0):
                            self.track_title = new_t
                            self._bump_rev_locked()
                return

            # Sjekk om nåværende lydfil i en mappebasert lydbok nettopp ble ferdigspilt
            if since_start >= 2.5 and not self.backend.is_stream_healthy():
                if f_idx + 1 < len(files):
                    nxt_start = int(files[f_idx + 1]["start_sec"])
                    self.seek_audiobook_absolute(nxt_start)
                else:
                    with self._lock:
                        if self.current_audiobook:
                            self.current_audiobook["book_position_sec"] = total_dur
                            self.current_audiobook["completed"] = True
                    self.stop_all()
            return

        if cur_src == "cd":
            ch_prog = self.usb_cd.get_playback_progress()
            if ch_prog is not None:
                ch_idx, rel_pos_f, ch_dur_f = ch_prog
                disc = self.usb_cd.get_current_disc() or {}
                tracks = list(disc.get("tracks") or [])
                if tracks and 0 <= ch_idx < len(tracks):
                    active_tr = tracks[ch_idx]
                    t_no = int(active_tr.get("num") or (ch_idx + 1))
                    tr_dur = max(1, int(round(ch_dur_f)) if ch_dur_f > 1.0 else int(active_tr.get("duration_sec") or 0))
                    rel_pos_i = min(tr_dur, max(0, int(rel_pos_f)))
                    new_title = str(active_tr.get("title") or f"Spor {t_no:02d}")[:160]
                    new_artist = str(active_tr.get("artist") or disc.get("artist") or "Lyd-CD")[:140]
                    new_album = f"{disc.get('album') or 'Lyd-CD'} (Spor {t_no}/{len(tracks)})"[:160]
                    now_ts = time.time()
                    with self._lock:
                        if self.source == "cd" and self.playing:
                            was_unstarted = self._media_pos_sampled_ts <= 0.0
                            pred_f = (
                                self._media_pos_float + max(0.0, now_ts - self._media_pos_sampled_ts)
                                if not was_unstarted
                                else 0.0
                            )
                            drift = abs(rel_pos_f - pred_f)
                            self._media_pos_float = min(float(tr_dur), rel_pos_f)
                            self._media_pos_sampled_ts = now_ts
                            self.media_position_sec = rel_pos_i
                            self.media_duration_sec = tr_dur
                            meta_changed = self.track_title != new_title or self.track_album != new_album
                            if meta_changed:
                                self.track_title = new_title
                                self.track_artist = new_artist
                                self.track_album = new_album
                                self.track_started_ts = max(0.0, now_ts - rel_pos_f)
                            if meta_changed or was_unstarted or drift >= 1.2 or (rel_pos_i % 4 == 0):
                                self._bump_rev_locked()
                        self.usb_cd.save_current_resume_position(force_disk=False)
            elif since_start >= 10.5 and not self.backend.is_simulator and not self.usb_cd.is_playing():
                # CD-platen er ferdigspilt eller skuffen ble løst ut fysisk på spilleren
                self.stop_all()
                self.usb_cd.rescan_now()
            # Returner alltid for CD slik at full 78-minutters plate-posisjon aldri overskriver spor-posisjonen
            return

        pos, dur = (
            self.airplay_sender.get_player_progress()
            if use_multi
            else self.backend.get_playback_progress()
        )
        if pos > 0 or dur > 0:
            now_ts = time.time()
            with self._lock:
                if self.source == cur_src and self.playing:
                    was_unstarted = self._media_pos_sampled_ts <= 0.0
                    pred_f = (
                        self._media_pos_float + max(0.0, now_ts - self._media_pos_sampled_ts)
                        if not was_unstarted
                        else 0.0
                    )
                    if pos > 0:
                        drift = abs(float(pos) - pred_f)
                        self.media_position_sec = pos
                        self._media_pos_float = float(pos)
                        self._media_pos_sampled_ts = now_ts
                        if was_unstarted or drift >= 1.5 or (pos % 4 == 0):
                            self._bump_rev_locked()
                    if dur > 0:
                        self.media_duration_sec = dur
            return

        # Automatisk neste låt i køen (Fest-Jukebox / NAS-album / CD-spor) når aktivt spor er ferdigspilt
        if has_queue and since_start >= 4.5 and not self.backend.is_simulator:
            still_alive = (
                self.airplay_sender.get_player_progress()[1] > 0
                if use_multi
                else self.backend.is_stream_healthy()
            )
            near_end = (cur_dur > 10 and cur_pos >= max(3, cur_dur - 4)) or cur_pos >= 5
            if not still_alive and near_end:
                self.queue_play_next()

    def _tick_dab_and_radio_fallback(self) -> None:
        with self._lock:
            cur_src = self.source
            is_playing = self.playing
            use_loc = self.using_local_backend or self.inbound_airplay_bridge_active
            since_start = time.time() - self._last_play_start_ts

        if is_playing and cur_src == "dab_fm":
            dls = self.rtlsdr.get_live_dab_dls()
            if dls:
                with self._lock:
                    if self.source == "dab_fm" and dls != self.track_album:
                        self.track_album = dls
                        self._bump_rev_locked()
            return

        # Automatisk offline DAB+ / FM nød-beredskap dersom nettradiostrømmen faller ut og RTL-SDR står i Pi-en
        if is_playing and cur_src == "radio" and not self.backend.is_simulator and since_start >= 10.0 and use_loc:
            if not self.backend.is_stream_healthy():
                with self._lock:
                    self._radio_dead_ticks += 1
                    dead_cnt = self._radio_dead_ticks
                if dead_cnt >= 6 and self.rtlsdr.is_emergency_ready():
                    logger.warning("Nettradiostrøm utilgjengelig i 12+ sek – svitsjer automatisk til offline DAB+/FM-beredskap!")
                    self.trigger_rtlsdr_emergency_fallback()
            else:
                with self._lock:
                    self._radio_dead_ticks = 0

    def _tick_sleep_timer(self) -> None:
        fade_apply: tuple[int, bool, float] | None = None
        ss_active = bool(self.atmosphere.soundscape.status().get("active"))
        restore_vol: int | None = None
        with self._lock:
            if self.sleep_end_of_chapter:
                if self.source != "audiobook" or not self.playing or not self.current_audiobook:
                    self.sleep_end_of_chapter = False
                    self.sleep_eoc_target_chapter = -1
                    return
                cur_ch = int(self.current_audiobook.get("chapter_index") or 0)
                ch_end = int(self.current_audiobook.get("chapter_end_sec") or 0)
                b_pos = int(self.current_audiobook.get("book_position_sec") or self.media_position_sec)
                spd = max(0.5, float(self.current_audiobook.get("playback_speed") or 1.0))
                rem = (ch_end - b_pos) / spd
                if (self.sleep_eoc_target_chapter >= 0 and cur_ch != self.sleep_eoc_target_chapter) or rem <= 0.8:
                    self.sleep_end_of_chapter = False
                    self.sleep_eoc_target_chapter = -1
                    restore_vol = self.pre_fade_volume
                    self.sleep_fade_active = False
                elif rem <= 25.0:
                    self.sleep_fade_active = True
                    fade_ratio = max(0.04, min(1.0, rem / 25.0))
                    faded = max(3, int(round(self.pre_fade_volume * fade_ratio)))
                    self.volume = faded
                    fade_apply = (faded, self.muted, fade_ratio)
                else:
                    return
            else:
                if self.sleep_until_ts <= 0:
                    return
                rem = self.sleep_until_ts - time.time()
                if rem <= 0:
                    self.sleep_until_ts = 0.0
                    restore_vol = self.pre_fade_volume
                    self.sleep_fade_active = False
                elif rem <= 25.0 and (self.playing or ss_active):
                    self.sleep_fade_active = True
                    fade_ratio = max(0.04, min(1.0, rem / 25.0))
                    faded = max(3, int(round(self.pre_fade_volume * fade_ratio)))
                    self.volume = faded
                    fade_apply = (faded, self.muted, fade_ratio)
                else:
                    return

        if fade_apply is not None:
            self._apply_live_volume_targets(
                fade_apply[0],
                fade_apply[1],
                persist_speakers=False,
                scale_ratio=fade_apply[2],
            )
            return

        if restore_vol is not None:
            self.stop_all()
            with self._lock:
                self.volume = max(0, min(100, int(restore_vol)))
                self.pre_fade_volume = self.volume
                cur_muted = bool(self.muted)
                self._bump_rev_locked()
            self.backend.set_master_volume(self.volume, cur_muted)
            self.video.set_volume(self.volume, cur_muted)
            self.airplay_sender.sync_master_baseline(self.volume)
            self.airplay_sender.restore_saved_speaker_volumes(only_selected=False, seed_missing=False)

    def _tick_alarms(self) -> None:
        now = dt.datetime.now()
        today_iso = now.date().isoformat()
        hhmm = now.strftime("%H:%M")
        weekday_bit = 1 << now.weekday()  # Man=1, Tir=2, ..., Søn=64

        with self._lock:
            alarms_snapshot = list(self.alarms)

        for alarm in alarms_snapshot:
            if not alarm.get("is_enabled"):
                continue
            alarm_id = int(alarm.get("id", 0))
            alarm_time = str(alarm.get("alarm_time", ""))[:5]
            days_mask = int(alarm.get("days_bitmask", 0))
            if alarm_time == hhmm and (days_mask & weekday_bit):
                if self._fired_alarms.get(alarm_id) != today_iso:
                    self._fired_alarms[alarm_id] = today_iso
                    logger.info("Utløser planlagt alarm #%s (%s)", alarm_id, alarm.get("label"))
                    self.trigger_alarm(alarm)

    def _on_icy_stream_metadata(self, stream_url: str, title: str, art_url: str) -> None:
        clean_title = (title or "").strip()
        clean_art = (art_url or "").strip()
        if not clean_title:
            return
        with self._lock:
            if not self.playing or self.source not in {"radio", "alarm"} or self.alarm_fallback_active:
                return
            if self.active_stream_url != stream_url:
                return
            changed = False
            if clean_title != self.radio_icy_raw:
                self.radio_icy_raw = clean_title
                self.track_title = clean_title
                changed = True
            if clean_art and clean_art != self.radio_icy_art_url:
                self.radio_icy_art_url = clean_art
                changed = True
            if changed:
                self._bump_rev_locked()

    def _tick_icy_metadata(self) -> None:
        with self._lock:
            is_radio = self.playing and self.source in {"radio", "alarm"} and not self.alarm_fallback_active
            url = self.active_stream_url if is_radio else ""
            use_loc = self.using_local_backend or self.inbound_airplay_bridge_active

        if not is_radio or not url:
            self.icy_watcher.set_target("")
            return

        if use_loc:
            self.icy_watcher.set_target("")
            icy = self.backend.get_radio_icy_title()
            if icy:
                with self._lock:
                    if self.playing and self.source in {"radio", "alarm"} and icy != self.radio_icy_raw:
                        self.radio_icy_raw = icy
                        self.track_title = icy
                        self._bump_rev_locked()
        else:
            self.icy_watcher.set_target(url)

    def wait_status(self, since_rev: int, timeout_sec: float = 15.0) -> dict[str, Any]:
        wait_max = max(0.5, min(25.0, float(timeout_sec)))
        with self._state_cond:
            if since_rev > 0 and self.state_rev == since_rev:
                self._state_cond.wait(timeout=wait_max)
        # Frigi _state_cond (_lock) FØR get_status() kalles, slik at OwnTone/lyd/TV-spørringer aldri blokkerer andre RPC-er!
        return self.get_status()

    def _invalidate_aux_cache(self) -> None:
        self._aux_cache_ts = 0.0

    def _collect_aux_status_now(self) -> dict[str, Any]:
        return {
            "tv": self.video.status(),
            "audio_outputs": self.backend.list_audio_outputs(),
            "bluetooth": self.backend.bluetooth_status(),
        }

    def _get_cached_aux_status(self) -> dict[str, Any]:
        now = time.monotonic()
        if self._aux_cache_data and (now - self._aux_cache_ts) < 6.0:
            return self._aux_cache_data
        if not hasattr(self, "_aux_refresh_lock"):
            self._aux_refresh_lock = threading.Lock()
            self._aux_refresh_inflight = False
        # Når vi allerede har et gyldig cache-bilde, oppdater i bakgrunnen slik at get_status() ALDRI blokkerer hostd.sock!
        if self._aux_cache_data:
            if not self._aux_refresh_inflight:
                self._aux_refresh_inflight = True

                def _bg_refresh() -> None:
                    try:
                        with self._aux_refresh_lock:
                            fresh_bg = self._collect_aux_status_now()
                            self._aux_cache_data = fresh_bg
                            self._aux_cache_ts = time.monotonic()
                    except Exception:
                        pass
                    finally:
                        self._aux_refresh_inflight = False

                threading.Thread(target=_bg_refresh, name="aux-status-refresh", daemon=True).start()
            return self._aux_cache_data

        with self._aux_refresh_lock:
            if self._aux_cache_data and (time.monotonic() - self._aux_cache_ts) < 6.0:
                return self._aux_cache_data
            fresh = self._collect_aux_status_now()
            self._aux_cache_data = fresh
            self._aux_cache_ts = time.monotonic()
            return fresh

    def get_status(self) -> dict[str, Any]:
        if not self.backend.is_simulator:
            now_m = time.monotonic()
            with self._lock:
                cur_rev = self.state_rev
                cached_tup = getattr(self, "_fast_status_cache", None)
                if (
                    cached_tup is not None
                    and cached_tup[0] == cur_rev
                    and (now_m - cached_tup[1]) < 0.22
                ):
                    return dict(cached_tup[2])

        speakers = self.list_all_speakers()
        has_extra = any(sp.get("selected") and sp.get("type") in {"AirPlay 2", "Bluetooth", "HDMI TV"} for sp in speakers)
        aux = self._get_cached_aux_status()
        atm_st = self.atmosphere.status()
        dsp_st = self.backend.get_dsp_status()
        sync_st = self.backend.get_audio_sync_config()
        cec_st = {**self.backend.get_cec_status(), **self.cec_remote.status()}
        line_in_st = self.line_in.status()
        vinyl_id_st = self.vinyl_id.status()
        vinyl_studio_st = self.vinyl_ripper.status()
        usb_cd_st = self.usb_cd.status()
        rtlsdr_st = self.rtlsdr.status()
        squeezelite_st = self.squeezelite.status()
        wireguard_st = self.wireguard.status(refresh=False)
        usbip_st = self.usbip.status(refresh=False)
        nfs_st = self.nfs_server.status(refresh=False)
        homekit_st = self.homekit.status()
        follow_me_st = self.follow_me.status()
        mqtt_st = self.mqtt.status()
        hw_knob_st = self.hw_controls.status()
        movie_nas_st = self.movies.get_nas_mount_status(include_free=False)
        music_smb_st = self.get_music_smb_status(include_free=False)
        dvd_st = self.movies.get_dvd_status()
        dvd_rip_st = self.movies.get_dvd_rip_status()
        ab_cd_rip_st = self.audiobooks.get_cd_rip_status()
        with self._lock:
            status_out = {
                "state_rev": self.state_rev,
                "device_name": self.device_name,
                "is_simulator": self.backend.is_simulator,
                "mpv_installed": self.backend.mpv.is_available(),
                "source": self.source,
                "playing": self.playing,
                "volume": self.volume,
                "muted": self.muted,
                "station": self.current_station,
                "podcast": self.current_podcast,
                "audiobook": self.current_audiobook,
                "last_stopped_audiobook": self.last_stopped_audiobook,
                "audiobook_cd_rip": ab_cd_rip_st,
                "media_position_sec": self.media_position_sec,
                "media_duration_sec": self.media_duration_sec,
                "track": {
                    "title": self.track_title,
                    "artist": self.track_artist,
                    "album": self.track_album,
                    "artwork_file": self.artwork_file,
                    "icy_raw": self.radio_icy_raw,
                    "icy_art_url": self.radio_icy_art_url,
                },
                "alarm_fallback_active": self.alarm_fallback_active,
                "sleep_mode": "end_of_chapter" if self.sleep_end_of_chapter else ("timer" if self.sleep_until_ts > 0 else "off"),
                "sleep_remaining_sec": self._sleep_remaining_sec(),
                "multiroom_active": self.using_airplay_sender or has_extra,
                "airplay_speakers": speakers,
                "dsp": dsp_st,
                "audio_sync": sync_st,
                "tv_now_playing_viz": self.video.tv_widgets.get_now_playing_viz(),
                "tv_night_dim_mode": str(self.video.tv_widgets._cfg.get("night_dim_mode", "auto")),
                "tv_auto_cec_standby_min": int(self.video.tv_widgets.get_auto_cec_standby_min()),
                "track_history_count": len(self._track_history),
                "cec": cec_st,
                "device_identity": {
                    "hostname": socket.gethostname().split(".")[0].strip().lower() or "midio",
                    "hostname_local": f"{socket.gethostname().split('.')[0].strip().lower() or 'midio'}.local",
                    "display_name": self.device_name,
                },
                "tv": aux["tv"],
                "tv_movie": dict(self._active_tv_movie) if isinstance(self._active_tv_movie, dict) else None,
                "tv_streaming": dict(self._active_tv_streaming) if isinstance(self._active_tv_streaming, dict) else None,
                "dvd": dvd_st,
                "dvd_rip": dvd_rip_st,
                "movie_nas_mount": movie_nas_st,
                "music_smb_mount": music_smb_st,
                "library_rev": self.library_rev,
                "hardware_knob": hw_knob_st,
                "audio_outputs": aux["audio_outputs"],
                "bluetooth": aux["bluetooth"],
                "homekit": homekit_st,
                "line_in": line_in_st,
                "vinyl_id": vinyl_id_st,
                "vinyl_studio": vinyl_studio_st,
                "usb_cd": usb_cd_st,
                "rtlsdr": rtlsdr_st,
                "squeezelite": squeezelite_st,
                "wireguard": wireguard_st,
                "usbip": usbip_st,
                "nfs_server": nfs_st,
                "jukebox": self.jukebox_status(),
                "atmosphere": atm_st,
                "follow_me": follow_me_st,
                "announcement_banner": self._get_active_web_banner_locked(),
                "track_elapsed_sec": self._current_lyrics_elapsed_sec_locked(),
                "lyrics_offset_sec": round(float(self.lyrics_offset_sec), 2),
                "mqtt": mqtt_st,
            }
            if not self.backend.is_simulator:
                self._fast_status_cache = (self.state_rev, time.monotonic(), dict(status_out))
            return status_out

    # --- Platespiller / USB Line-In, TrueRoom Romkorreksjon, Flåte-synkgruppe & MQTT ---
    def _on_linein_auto_trigger(self, dev: dict[str, Any]) -> None:
        with self._lock:
            if self.playing and self.source in {"alarm", "screencast", "webrtc", "miracast", "video", "calibration", "line_in"}:
                return
        logger.info("USB Platespiller / Line-In signal oppdaget på '%s' – starter trådløs avspilling!", dev.get("name"))
        self.start_line_in()

    def _on_linein_auto_stop(self) -> None:
        with self._lock:
            if self.source != "line_in" or not self.playing:
                return
        logger.info("USB Platespiller / Line-In stillhet nådd – avslutter linjeavspilling.")
        self.stop_all()

    def start_line_in(self, preset_speakers: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        dev = self.line_in.resolve_active_input()
        if not dev:
            return {"ok": False, "error": "Fant ingen tilkoblet USB-platespiller eller lydinngang."}

        li_cfg = self.line_in.status().get("config", {})
        preset_id = int(li_cfg.get("auto_preset_id") or 0)
        if preset_speakers is None and preset_id > 0:
            with self._lock:
                found_p = next((p for p in self.room_presets_cache if int(p.get("id") or 0) == preset_id), None)
            if found_p and isinstance(found_p.get("speakers_json"), list):
                preset_speakers = list(found_p["speakers_json"])

        if isinstance(preset_speakers, list) and preset_speakers:
            ap_speakers = self.airplay_sender.apply_room_preset(preset_speakers)
            self.backend.apply_bluetooth_room_preset(preset_speakers, ap_speakers)
            self.backend.apply_hdmi_room_preset(preset_speakers)

        want_airplay, want_local = self._active_engine_targets()
        with self._lock:
            self._interrupt_previous_locked("line_in")
            self.source = "line_in"
            self.playing = True
            self.current_station = None
            self.active_stream_url = ""
            self.track_title = "Platespiller / Line-In"
            self.track_artist = str(dev.get("name") or "USB Audio In")
            self.track_album = "Direkte vinyl- og linjelyd via 10-bånds EQ"
            self.artwork_file = ""
            self._bump_rev_locked()

        ok = self.line_in.start_routing(
            local_target_sink="midio_input_bus",
            want_local=True,
            bridge_fifo_path=self.airplay_sender.bridge_fifo_path if (want_airplay and dev.get("driver") == "alsa") else None,
            want_airplay_bridge=bool(want_airplay and dev.get("driver") == "alsa"),
        )
        if not ok:
            with self._lock:
                self.source = "idle"
                self.playing = False
                self._bump_rev_locked()
            return {"ok": False, "error": "Kunne ikke åpne USB-lydinngangen."}

        self.vinyl_id.notify_needle_drop()
        threading.Thread(target=self._reconcile_live_output_engines, name="linein-bridge", daemon=True).start()
        return {"ok": True, "line_in": self.line_in.status(), "status": self.get_status()}

    # --- Vinyl-ID, Live Lyrics, NAS FLAC, Sosial Jukebox / Fest-kø, USB CD & RTL-SDR DAB+/FM ---
    def _on_vinyl_id_match(self, match: dict[str, Any]) -> None:
        with self._lock:
            if not self.playing or self.source != "line_in":
                return
            self.track_artist = str(match.get("artist") or self.track_artist)[:140]
            self.track_title = str(match.get("title") or self.track_title)[:160]
            if match.get("album"):
                self.track_album = f"{match['album']} • Vinyl-ID"[:160]
            if match.get("artwork_file"):
                self.artwork_file = str(match["artwork_file"])
            self.track_started_ts = time.time()
            self._last_timed_track_sig = f"line_in::{self.track_artist.lower()}::{self.track_title.lower()}"
            self._bump_rev_locked()
        if hasattr(self, "video"):
            self.video.notify_media_state_changed()

    def _load_jukebox_config(self) -> None:
        if not self._jukebox_cfg_file.is_file():
            return
        try:
            data = json.loads(self._jukebox_cfg_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._jukebox_cfg["enabled"] = bool(data.get("enabled", False))
                self._jukebox_cfg["require_pin"] = bool(data.get("require_pin", True))
                pin = "".join(ch for ch in str(data.get("pin_code") or "") if ch.isdigit())[:4]
                if len(pin) == 4:
                    self._jukebox_cfg["pin_code"] = pin
                self._jukebox_cfg["max_per_guest"] = max(1, min(25, int(data.get("max_per_guest", 5))))
                self._jukebox_cfg["allow_podcasts"] = bool(data.get("allow_podcasts", True))
        except (OSError, ValueError):
            pass

    def _save_jukebox_config_locked(self) -> None:
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            tmp = self._jukebox_cfg_file.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self._jukebox_cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            os.chmod(tmp, 0o600)
            tmp.replace(self._jukebox_cfg_file)
        except OSError as exc:
            logger.warning("Kunne ikke lagre jukebox_config.json: %s", exc)

    def _get_jukebox_hud_info(self) -> dict[str, Any]:
        host_short = socket.gethostname().split(".")[0].strip().lower() or "midio"
        with self._lock:
            en = bool(self._jukebox_cfg.get("enabled"))
            req_pin = bool(self._jukebox_cfg.get("require_pin", True))
            pin = str(self._jukebox_cfg.get("pin_code") or "") if req_pin else ""
            q_len = len(self._play_queue)
            nxt_lbl = ""
            if self._play_queue:
                top = self._play_queue[0]
                nxt_lbl = f"{top.get('artist','')} – {top.get('title','')}".strip(" –")[:42]
        jb_url = f"https://{host_short}.local/jukebox" + (f"?pin={pin}" if pin else "")
        return {
            "enabled": en,
            "url": jb_url,
            "pin": pin,
            "queue_count": q_len,
            "next_label": nxt_lbl,
        }

    def jukebox_status(self, include_pin: bool = True) -> dict[str, Any]:
        host_short = socket.gethostname().split(".")[0].strip().lower() or "midio"
        with self._lock:
            cfg = dict(self._jukebox_cfg)
            q_copy = [
                {
                    "id": it["id"],
                    "kind": it["kind"],
                    "title": it["title"],
                    "artist": it["artist"],
                    "album": it.get("album", ""),
                    "duration_sec": it.get("duration_sec", 0),
                    "cover_url": it.get("cover_url", ""),
                    "votes": len(it.get("voters", [])),
                    "added_by": it.get("added_by", "Gjest"),
                }
                for it in self._play_queue
            ]
        pin_val = str(cfg.get("pin_code") or "") if cfg.get("require_pin") else ""
        return {
            "enabled": bool(cfg["enabled"]),
            "require_pin": bool(cfg["require_pin"]),
            "pin_code": pin_val if include_pin else "",
            "max_per_guest": int(cfg["max_per_guest"]),
            "allow_podcasts": bool(cfg["allow_podcasts"]),
            "guest_url": f"https://{host_short}.local/jukebox" + (f"?pin={pin_val}" if (include_pin and pin_val) else ""),
            "queue_count": len(q_copy),
            "queue": q_copy,
        }

    def jukebox_configure(self, raw: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if "enabled" in raw and raw["enabled"] is not None:
                self._jukebox_cfg["enabled"] = bool(raw["enabled"])
            if "require_pin" in raw and raw["require_pin"] is not None:
                self._jukebox_cfg["require_pin"] = bool(raw["require_pin"])
            if raw.get("rotate_pin"):
                self._jukebox_cfg["pin_code"] = f"{secrets.randbelow(9000) + 1000:04d}"
            elif "pin_code" in raw and raw["pin_code"]:
                p = "".join(ch for ch in str(raw["pin_code"]) if ch.isdigit())[:4]
                if len(p) == 4:
                    self._jukebox_cfg["pin_code"] = p
            if "max_per_guest" in raw and raw["max_per_guest"] is not None:
                try:
                    self._jukebox_cfg["max_per_guest"] = max(1, min(25, int(raw["max_per_guest"])))
                except (TypeError, ValueError):
                    pass
            if "allow_podcasts" in raw and raw["allow_podcasts"] is not None:
                self._jukebox_cfg["allow_podcasts"] = bool(raw["allow_podcasts"])
            self._save_jukebox_config_locked()
            self._bump_rev_locked()
        if hasattr(self, "video"):
            self.video._refresh_standby_hud_if_idle(force=True)
        return {"ok": True, "jukebox": self.jukebox_status()}

    def _sort_queue_locked(self) -> None:
        # Sorter fest-kø etter antall stemmer synkende, deretter opprinnelig rekkefølge (seq)
        self._play_queue.sort(key=lambda it: (-len(it.get("voters", [])), int(it.get("seq", 0))))

    def queue_add(self, item: dict[str, Any], guest_token: str = "", guest_name: str = "") -> dict[str, Any]:
        kind = str(item.get("kind") or "library").strip().lower()
        if kind not in {"library", "nas", "podcast", "cd"}:
            return {"ok": False, "error": "Ugyldig medietype for kø."}
        title = str(item.get("title") or "").strip()[:180]
        if not title:
            return {"ok": False, "error": "Mangler tittel."}

        g_tok = (guest_token or "host").strip()[:64]
        should_start_now = False
        with self._lock:
            if g_tok != "host":
                if kind == "podcast" and not self._jukebox_cfg.get("allow_podcasts", True):
                    return {"ok": False, "error": "Verten har deaktivert podkaster i fest-køen."}
                active_by_guest = sum(1 for q in self._play_queue if q.get("guest_token") == g_tok)
                max_g = int(self._jukebox_cfg.get("max_per_guest", 5))
                if active_by_guest >= max_g:
                    return {"ok": False, "error": f"Du har allerede {max_g} ønsker i køen."}

            # Hvis nøyaktig samme URI allerede ligger i køen, gi den en stemme i stedet for duplikat!
            dedup_key = str(item.get("uri") or item.get("stream_url") or item.get("audio_url") or item.get("path") or "")
            if dedup_key:
                for existing in self._play_queue:
                    if existing.get("dedup_key") == dedup_key:
                        if g_tok not in existing["voters"]:
                            existing["voters"].append(g_tok)
                            self._sort_queue_locked()
                            self._bump_rev_locked()
                        return {"ok": True, "upvoted_existing": True, "jukebox": self.jukebox_status()}

            self._queue_seq += 1
            q_id = f"q_{self._queue_seq}_{secrets.token_hex(3)}"
            entry = {
                "id": q_id,
                "seq": self._queue_seq,
                "kind": kind,
                "title": title,
                "artist": str(item.get("artist") or "")[:140],
                "album": str(item.get("album") or "")[:140],
                "duration_sec": max(0, int(item.get("duration_sec") or 0)),
                "cover_url": str(item.get("cover_url") or "")[:300],
                "uri": str(item.get("uri") or "")[:600],
                "path": str(item.get("path") or "")[:500],
                "stream_url": str(item.get("stream_url") or "")[:900],
                "audio_url": str(item.get("audio_url") or "")[:900],
                "episode_uid": str(item.get("episode_uid") or "")[:160],
                "track_num": int(item.get("track_num") or 0),
                "dedup_key": dedup_key[:600],
                "guest_token": g_tok,
                "added_by": (guest_name or ("Vert" if g_tok == "host" else "Gjest")).strip()[:32],
                "voters": [g_tok],
            }
            self._play_queue.append(entry)
            self._sort_queue_locked()
            # Start avspilling umiddelbart kun hvis anlegget er helt ledig (avbryt ALDRI pågående sang!)
            if not self.playing and self.source == "idle":
                should_start_now = True
            self._bump_rev_locked()

        if should_start_now:
            return self.queue_play_next()
        if hasattr(self, "video"):
            self.video._refresh_standby_hud_if_idle(force=False)
        return {"ok": True, "jukebox": self.jukebox_status()}

    def queue_vote(self, item_id: str, guest_token: str) -> dict[str, Any]:
        g_tok = (guest_token or "guest").strip()[:64]
        with self._lock:
            hit = next((q for q in self._play_queue if q["id"] == item_id), None)
            if not hit:
                return {"ok": False, "error": "Fant ikke låten i køen."}
            if g_tok not in hit["voters"]:
                hit["voters"].append(g_tok)
                self._sort_queue_locked()
                self._bump_rev_locked()
        return {"ok": True, "jukebox": self.jukebox_status()}

    def queue_remove(self, item_id: str) -> dict[str, Any]:
        with self._lock:
            before = len(self._play_queue)
            self._play_queue = [q for q in self._play_queue if q["id"] != item_id]
            if len(self._play_queue) != before:
                self._bump_rev_locked()
        return {"ok": True, "jukebox": self.jukebox_status()}

    def queue_clear(self) -> dict[str, Any]:
        with self._lock:
            self._play_queue.clear()
            self._bump_rev_locked()
        return {"ok": True, "jukebox": self.jukebox_status()}

    def queue_play_next(self) -> dict[str, Any]:
        cd_next_track: int | None = None
        with self._lock:
            if not self._play_queue:
                if self.source == "cd" and self.playing:
                    disc = self.usb_cd.get_current_disc() or {}
                    tracks = list(disc.get("tracks") or [])
                    ch_prog = self.usb_cd.get_playback_progress()
                    ch_idx = ch_prog[0] if ch_prog is not None else None
                    if tracks and ch_idx is not None and (ch_idx + 1) < len(tracks):
                        cd_next_track = int(tracks[ch_idx + 1].get("num") or (ch_idx + 2))
                if cd_next_track is None:
                    return {"ok": False, "error": "Køen er tom.", "jukebox": self.jukebox_status()}
            else:
                nxt = self._play_queue.pop(0)
                self._bump_rev_locked()

        if cd_next_track is not None:
            res = self.play_cd_disc(track_num=cd_next_track, populate_queue=False)
            res["jukebox"] = self.jukebox_status()
            return res

        kind = nxt.get("kind")
        if kind == "nas":
            res = self.play_nas_track(nxt)
        elif kind == "podcast":
            res = self.play_podcast_episode(
                {
                    "episode_uid": nxt.get("episode_uid") or nxt["id"],
                    "feed_title": nxt.get("artist") or "Podkast",
                    "title": nxt["title"],
                    "subtitle": nxt.get("album") or "",
                    "audio_url": nxt.get("audio_url") or nxt.get("stream_url") or nxt.get("uri"),
                    "duration_sec": nxt.get("duration_sec", 0),
                    "start_sec": 0,
                }
            )
        elif kind == "cd":
            res = self.play_cd_disc(track_num=max(1, int(nxt.get("track_num") or 1)), populate_queue=False)
        else:
            res = self.play_library_track(nxt)
        res["jukebox"] = self.jukebox_status()
        return res

    def play_nas_track(self, track: dict[str, Any], queue_rest: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """Spiller tapsfri FLAC/ALAC/MP3-strøm direkte fra Navidrome / OpenSubsonic / Jellyfin NAS."""
        stream_url = str(track.get("stream_url") or track.get("uri") or "").strip()
        if not stream_url or not stream_url.startswith(("http://", "https://")):
            return {"ok": False, "error": "Mangler gyldig NAS-strømme-URL."}

        want_airplay, want_local = self._active_engine_targets()
        with self._lock:
            self._interrupt_previous_locked("nas")
            self.source = "nas"
            self.playing = True
            self.active_stream_url = stream_url
            self.current_library_uri = stream_url
            self.current_library_path = ""
            self.using_airplay_sender = want_airplay
            self.using_local_backend = want_local
            self.current_station = {
                "name": str(track.get("server_label") or "NAS Musikkbibliotek")[:64],
                "codec": str(track.get("codec") or "FLAC")[:16],
                "bitrate": int(track.get("bitrate") or 0),
                "accent_color": "#a78bfa",
            }
            self.media_position_sec = 0
            self.media_duration_sec = max(0, int(track.get("duration_sec") or 0))
            self.track_artist = str(track.get("artist") or "NAS Bibliotek")[:140]
            self.track_title = str(track.get("title") or "Lydspor")[:180]
            self.track_album = str(track.get("album") or "FLAC")[:160]
            self.artwork_file = ""
            self.track_started_ts = time.time()
            if isinstance(queue_rest, list):
                # Legg resten av albumet/spillelisten etter nåværende spor (uten å slette evt. gjeste-stemmer med >1 stemme)
                self._play_queue = [q for q in self._play_queue if q.get("guest_token") != "host"]
                for qt in queue_rest[:150]:
                    if not isinstance(qt, dict) or not qt.get("stream_url"):
                        continue
                    self._queue_seq += 1
                    self._play_queue.append(
                        {
                            "id": f"q_{self._queue_seq}_{secrets.token_hex(2)}",
                            "seq": self._queue_seq,
                            "kind": "nas",
                            "title": str(qt.get("title") or "Spor")[:180],
                            "artist": str(qt.get("artist") or self.track_artist)[:140],
                            "album": str(qt.get("album") or self.track_album)[:140],
                            "duration_sec": max(0, int(qt.get("duration_sec") or 0)),
                            "cover_url": str(qt.get("cover_url") or "")[:300],
                            "uri": "",
                            "path": "",
                            "stream_url": str(qt.get("stream_url"))[:900],
                            "audio_url": "",
                            "episode_uid": "",
                            "track_num": 0,
                            "dedup_key": str(qt.get("stream_url"))[:600],
                            "guest_token": "host",
                            "added_by": "Album",
                            "voters": [],
                        }
                    )
            vol, muted = self.volume, self.muted
            self._bump_rev_locked()

        with self._playback_io_lock:
            ok, bridge_on = self._start_internal_playback_io_locked(
                ap_target=stream_url,
                loc_target=stream_url,
                want_airplay=want_airplay,
                want_local=want_local,
                vol=vol,
                muted=muted,
                start_sec=0,
                active_src="nas",
            )
        with self._lock:
            self.inbound_airplay_bridge_active = bridge_on if ok else False
            if not ok and self.source == "nas":
                self.playing = False
                self.source = "idle"
            self._bump_rev_locked()
        return {"ok": ok, "status": self.get_status()}

    def _on_cd_inserted(self, disc: dict[str, Any], action: str) -> None:
        if action == "play":
            self.play_cd_disc(track_num=1, populate_queue=True)

    def _on_cd_state_changed(self) -> None:
        cd_st = self.usb_cd.status()
        stop_cd_now = False
        with self._lock:
            if not cd_st.get("disc_present"):
                self._paused_cd_state = None
                if self.source == "cd" and self.playing:
                    stop_cd_now = True
            self._bump_rev_locked()
        if stop_cd_now:
            threading.Thread(target=self.stop_all, name="cd-hot-eject-stop", daemon=True).start()

    def _on_movie_or_optical_state_changed(self) -> None:
        self.bump_library_rev()
        self._on_cd_state_changed()

    def _on_cd_rip_finished(self, info: dict[str, Any]) -> None:
        logger.info("CD-ripping til FLAC fullført: %s", info.get("dest_dir"))
        # Be OwnTone oppdatere lokalt FLAC-bibliotek slik at den rippede CD-en er spillbar med det samme
        try:
            urllib.request.urlopen(
                urllib.request.Request("http://127.0.0.1:3689/api/update", method="PUT"),
                timeout=3.0,
            ).close()
        except Exception:
            pass
        self.bump_library_rev()

    def play_cd_disc(
        self,
        track_num: int = 1,
        populate_queue: bool = True,
        start_offset_sec: float = 0.0,
        resume: bool = False,
    ) -> dict[str, Any]:
        disc = self.usb_cd.get_current_disc()
        if not disc:
            return {"ok": False, "error": "Ingen lyd-CD er satt inn i USB CD-spilleren."}
        if resume:
            res_entry = self.usb_cd.get_disc_resume(str(disc.get("discid") or ""))
            if res_entry:
                track_num = max(1, int(res_entry.get("track_num") or 1))
                start_offset_sec = max(0.0, float(res_entry.get("offset_sec") or 0.0))
        tracks = list(disc.get("tracks") or [])
        t_idx = max(0, min(len(tracks) - 1, int(track_num) - 1)) if tracks else 0
        tr = tracks[t_idx] if tracks else {"num": 1, "title": "Spor 01", "artist": "Lyd-CD", "duration_sec": 0}
        t_no = int(tr.get("num") or (t_idx + 1))
        off_f = max(0.0, float(start_offset_sec))

        want_airplay, _want_local = self._active_engine_targets()
        with self._lock:
            was_cd_bridge = bool(self.inbound_airplay_bridge_active)
            self._paused_cd_state = None
            self._interrupt_previous_locked("cd")

        if was_cd_bridge:
            # Tøm gammel låts FIFO-buffer øyeblikkelig (<1 ms) så nytt CD-spor høres uten 3–4s etterslep!
            self.backend.flush_inbound_pipe_feeder()

        ok_cd, cd_err = self.usb_cd.start_playback(track_num=t_no, start_offset_sec=off_f)
        if not ok_cd:
            return {"ok": False, "error": cd_err or "Kunne ikke starte CD-avspilling."}

        with self._lock:
            self._last_play_start_ts = time.time()
            self.source = "cd"
            self.playing = True
            self.active_stream_url = ""
            self.using_airplay_sender = want_airplay
            self.using_local_backend = False
            self.current_station = {
                "name": "USB CD-Spiller",
                "codec": "PCM 16-BIT",
                "bitrate": 1411,
                "accent_color": "#38bdf8",
            }
            self.media_position_sec = int(off_f)
            self._media_pos_float = off_f
            self._media_pos_sampled_ts = time.time()
            self.media_duration_sec = int(tr.get("duration_sec") or 0)
            self.track_artist = str(tr.get("artist") or disc.get("artist") or "Lyd-CD")[:140]
            self.track_title = str(tr.get("title") or f"Spor {t_no:02d}")[:160]
            self.track_album = f"{disc.get('album') or 'Lyd-CD'} (Spor {t_no}/{max(1, len(tracks))})"[:160]
            self.artwork_file = str(disc.get("artwork_file") or "")
            self.track_started_ts = max(0.0, time.time() - off_f)
            if populate_queue:
                self._play_queue = [q for q in self._play_queue if q.get("kind") != "cd"]
            vol, muted = self.volume, self.muted
            self._bump_rev_locked()

        self.backend.set_master_volume(vol, muted)
        if want_airplay:
            self.airplay_sender.set_master_volume(vol, muted)
        threading.Thread(target=self._reconcile_live_output_engines, name="cd-output-bridge", daemon=True).start()
        return {"ok": True, "usb_cd": self.usb_cd.status(), "status": self.get_status()}

    def play_rtlsdr_fm(self, mhz: float, label: str = "", emergency: bool = False) -> dict[str, Any]:
        with self._lock:
            self._interrupt_previous_locked("dab_fm")
        ok, msg_or_lbl = self.rtlsdr.start_fm(mhz, label=label)
        if not ok:
            return {"ok": False, "error": msg_or_lbl}
        with self._lock:
            self.source = "dab_fm"
            self.playing = True
            self.active_stream_url = ""
            self.current_station = {
                "name": "FM Antenne (Offline)",
                "codec": "WBFM SDR",
                "bitrate": 0,
                "accent_color": "#10b981",
            }
            self.track_title = msg_or_lbl
            self.track_artist = "Offline Nød-beredskap (RTL-SDR)" if emergency else "Luftbåren FM-radio (RTL-SDR)"
            self.track_album = f"{float(mhz):.1f} MHz • 100 % uten internett"
            self.artwork_file = ""
            self._bump_rev_locked()
        threading.Thread(target=self._reconcile_live_output_engines, name="fm-sdr-bridge", daemon=True).start()
        return {"ok": True, "rtlsdr": self.rtlsdr.status(), "status": self.get_status()}

    def play_rtlsdr_dab(self, block: str, sid: str = "", label: str = "", emergency: bool = False) -> dict[str, Any]:
        with self._lock:
            self._interrupt_previous_locked("dab_fm")
        ok, stream_url, disp_lbl = self.rtlsdr.start_dab_stream(block, sid=sid, label=label)
        if not ok:
            return {"ok": False, "error": disp_lbl}

        if self.backend.is_simulator:
            stream_url = str(self.fallback_wav)
        want_airplay, want_local = self._active_engine_targets()
        with self._lock:
            self.source = "dab_fm"
            self.playing = True
            self.active_stream_url = stream_url
            self.using_airplay_sender = want_airplay
            self.using_local_backend = want_local
            self.current_station = {
                "name": f"DAB+ Blokk {block.upper()}",
                "codec": "DAB+ AAC",
                "bitrate": 96,
                "accent_color": "#10b981",
            }
            self.track_title = disp_lbl
            self.track_artist = "Offline DAB+ Beredskap" if emergency else f"Luftbåren DAB+ ({block.upper()})"
            self.track_album = "Direkte fra eteren via RTL-SDR (uten internett)"
            self.artwork_file = ""
            vol, muted = self.volume, self.muted
            self._bump_rev_locked()

        with self._playback_io_lock:
            ok_io, bridge_on = self._start_internal_playback_io_locked(
                ap_target=stream_url,
                loc_target=stream_url,
                want_airplay=want_airplay,
                want_local=want_local,
                vol=vol,
                muted=muted,
                start_sec=0,
                active_src="dab_fm",
            )
        with self._lock:
            self.inbound_airplay_bridge_active = bridge_on
        return {"ok": ok_io, "rtlsdr": self.rtlsdr.status(), "status": self.get_status()}

    def trigger_rtlsdr_emergency_fallback(self) -> dict[str, Any]:
        cfg = self.rtlsdr.status().get("config") or {}
        if str(cfg.get("fallback_mode") or "dab") == "dab":
            res = self.play_rtlsdr_dab(
                block=str(cfg.get("fallback_dab_block") or "12D"),
                sid=str(cfg.get("fallback_dab_sid") or ""),
                label=str(cfg.get("fallback_dab_label") or "NRK P1"),
                emergency=True,
            )
            if res.get("ok"):
                return res
        return self.play_rtlsdr_fm(
            mhz=float(cfg.get("fallback_fm_mhz") or 91.8),
            label=f"FM Beredskap ({cfg.get('fallback_fm_mhz', 91.8)} MHz)",
            emergency=True,
        )

    def _cancel_trueroom_resources(self) -> None:
        with self._trueroom_lock:
            timer = self._trueroom_timer
            self._trueroom_timer = None
            sess = self._trueroom_session
            self._trueroom_session = None
        if timer is not None:
            timer.cancel()
        if isinstance(sess, dict) and isinstance(sess.get("prev_dsp"), dict):
            prev = sess["prev_dsp"]
            self.backend.set_eq_config(
                output_key=str(prev.get("output_key") or "default"),
                bands=prev.get("bands_db") if isinstance(prev.get("bands_db"), list) else None,
                preset=str(prev.get("profile") or "flat"),
            )

    def start_trueroom_calibration(self, output_key: str | None = None) -> dict[str, Any]:
        """Starter 12-sekunders Midio TrueRoom frekvenssveip med flat 0 dB EQ for rommåling."""
        self._cancel_sync_cal_resources()
        self._cancel_trueroom_resources()

        cur_dsp = self.backend.get_dsp_status(output_key=output_key)
        target_out = str(output_key or cur_dsp.get("output_key") or "default")
        with self._lock:
            resume_station = dict(self.current_station) if (self.playing and self.source == "radio" and isinstance(self.current_station, dict)) else None
            vol = max(32, min(78, int(self.volume)))
            self._interrupt_previous_locked("calibration")
            self.source = "calibration"
            self.playing = True
            self.current_station = None
            self.track_title = "Midio TrueRoom Romkalibrering"
            self.track_artist = "Hold mobilen i lytteposisjon (12 sek)"
            self.track_album = f"Måler akustisk respons for {target_out}"
            self.artwork_file = ""
            self._bump_rev_locked()

        # Sett aktiv utgang midlertidig til 0 dB Flat slik at vi måler rå høyttaler + stue
        self.backend.set_eq_config(output_key=target_out, preset="flat", reset=True)
        sweep_url = self.sync_cal_server.start_trueroom()
        want_airplay, want_local = self._active_engine_targets()

        with self._playback_io_lock:
            ok, bridge_on = self._start_internal_playback_io_locked(
                ap_target=sweep_url,
                loc_target=sweep_url,
                want_airplay=want_airplay,
                want_local=want_local,
                vol=vol,
                muted=False,
                start_sec=0,
                active_src="radio",
            )
        with self._lock:
            self.inbound_airplay_bridge_active = bridge_on

        if not ok:
            self.backend.set_eq_config(
                output_key=target_out,
                bands=cur_dsp.get("bands_db") if isinstance(cur_dsp.get("bands_db"), list) else None,
                preset=str(cur_dsp.get("profile") or "flat"),
            )
            return {"ok": False, "error": "Kunne ikke starte TrueRoom-frekvenssveip."}

        t = threading.Timer(19.0, self.finish_trueroom_calibration)
        t.daemon = True
        with self._trueroom_lock:
            self._trueroom_session = {
                "output_key": target_out,
                "prev_dsp": cur_dsp,
                "resume_station": resume_station,
            }
            self._trueroom_timer = t
        t.start()
        return {
            "ok": True,
            "output_key": target_out,
            "sweep_spec": get_trueroom_spec(),
            "status": self.get_status(),
        }

    def finish_trueroom_calibration(
        self,
        *,
        apply: bool = False,
        output_key: str | None = None,
        correction_bands: list[float] | None = None,
    ) -> dict[str, Any]:
        with self._trueroom_lock:
            sess = dict(self._trueroom_session) if isinstance(self._trueroom_session, dict) else None
            timer = self._trueroom_timer
            self._trueroom_session = None
            self._trueroom_timer = None
        if timer is not None:
            timer.cancel()

        with self._playback_io_lock:
            self.backend.stop_inbound_pipe_feeder()
            self.backend.stop_radio()
            self.airplay_sender.stop()
        self.sync_cal_server.stop()

        target_out = str(output_key or (sess or {}).get("output_key") or "default")
        if apply and isinstance(correction_bands, list) and len(correction_bands) == 10:
            clean_bands = [round(max(-12.0, min(12.0, float(v))), 1) for v in correction_bands]
            dsp_st = self.backend.set_eq_config(output_key=target_out, preset="custom", bands=clean_bands)
        elif sess and isinstance(sess.get("prev_dsp"), dict):
            prev = sess["prev_dsp"]
            dsp_st = self.backend.set_eq_config(
                output_key=target_out,
                bands=prev.get("bands_db") if isinstance(prev.get("bands_db"), list) else None,
                preset=str(prev.get("profile") or "flat"),
            )
        else:
            dsp_st = self.backend.get_dsp_status(output_key=target_out)

        with self._lock:
            if self.source == "calibration":
                self.source = "idle"
                self.playing = False
                self.track_title = ""
                self.track_artist = ""
                self.track_album = ""
            self._bump_rev_locked()

        resume_st = (sess or {}).get("resume_station")
        if isinstance(resume_st, dict) and resume_st.get("stream_url"):
            try:
                self.play_station(resume_st)
            except Exception:
                pass

        return {
            "ok": True,
            "applied": bool(apply and isinstance(correction_bands, list) and len(correction_bands) == 10),
            "dsp": dsp_st,
            "status": self.get_status(),
        }

    def fleet_sync_group(
        self,
        *,
        peer_names: list[str] | None = None,
        enable: bool = True,
        group_volume: int | None = None,
    ) -> dict[str, Any]:
        """Synkroniserer denne Midio-boksen med én eller flere andre Midio-bokser på LAN via OwnTone RAOP master-klokke."""
        target_names = [str(n).strip() for n in (peer_names or []) if str(n).strip()]
        if not target_names:
            discovered = self.discover_lan_midio_peers(force=False)
            target_names = [str(p.get("display_name") or p.get("hostname") or "").strip() for p in discovered if p.get("display_name") or p.get("hostname")]

        # I simulator-modus: sørg for at simulerte flåte-bokser finnes i OwnTone-høyttalerlisten for testing
        if self.airplay_sender._is_sim and target_names:
            existing_low = {str(s.get("name") or "").lower() for s in self.airplay_sender._sim_speakers}
            for nm in target_names:
                if nm.lower() not in existing_low:
                    self.airplay_sender._sim_speakers.append({
                        "id": f"sim_fleet_{re.sub(r'[^a-z0-9]+', '_', nm.lower())}",
                        "name": nm,
                        "type": "AirPlay 2",
                        "selected": False,
                        "volume": 55,
                        "requires_auth": False,
                    })

        speakers = self.airplay_sender.list_speakers()
        target_low = {n.lower() for n in target_names}

        def _matches_peer(sp: dict[str, Any]) -> bool:
            nm = str(sp.get("name") or "").strip().lower()
            if not nm:
                return False
            if not target_low:
                return False
            return any(nm == tl or nm.startswith(f"{tl} ") or tl in nm for tl in target_low)

        matched = [sp for sp in speakers if _matches_peer(sp)]
        if enable and not matched and not self.airplay_sender._is_sim:
            # Oppdater OwnTone RAOP-peer-konfigurasjon slik at nystartet shairport-sync på naboboksen fanges opp
            self.airplay_sender.sync_owntone_config(allow_restart=True)
            time.sleep(1.1)
            speakers = self.airplay_sender.list_speakers()
            matched = [sp for sp in speakers if _matches_peer(sp)]

        if enable and not matched:
            return {
                "ok": False,
                "error": "Fant ikke naboboksens AirPlay-mottaker på nettverket ennå. Sjekk at begge boksene er på samme LAN.",
            }

        vol_to_apply = max(0, min(100, int(group_volume))) if group_volume is not None else None
        grouped_ids: list[str] = []
        for sp in matched:
            sid = str(sp.get("id") or "")
            if not sid:
                continue
            self.airplay_sender.set_speaker_state(
                sid,
                selected=bool(enable),
                volume=(vol_to_apply if vol_to_apply is not None else None),
            )
            grouped_ids.append(sid)

        # Sørg også for at lokal høyttaler på master-boksen spiller synkront sammen med gruppen via OwnTone Master-klokke
        if vol_to_apply is not None:
            self.set_volume(volume=vol_to_apply, muted=False)
        self._reconcile_live_output_engines()
        with self._lock:
            self._bump_rev_locked()
        res_status = self.get_status()
        threading.Thread(
            target=self._tick_fleet_peer_metadata_sync,
            kwargs={"force": True},
            name="fleet-meta-push",
            daemon=True,
        ).start()
        return {
            "ok": True,
            "grouped": bool(enable),
            "matched_speakers": [sp.get("name") for sp in matched],
            "grouped_speaker_ids": grouped_ids,
            "status": res_status,
        }

    # --- Låthistorikk («Hva het den låten på radioen?»), Flåte-metadatasynk & Intercom/Kunngjøring ---
    def _load_track_history(self) -> None:
        if not self._track_history_file.is_file():
            return
        try:
            data = json.loads(self._track_history_file.read_text(encoding="utf-8"))
            if isinstance(data, list):
                self._track_history = [x for x in data if isinstance(x, dict)][:100]
                if self._track_history:
                    top = self._track_history[0]
                    self._last_history_sig = (
                        f"{str(top.get('source') or '').lower()}|"
                        f"{str(top.get('artist') or '').lower()}|"
                        f"{str(top.get('title') or '').lower()}"
                    )
        except Exception as exc:
            logger.warning("Kunne ikke lese track_history.json: %s", exc)

    def _save_track_history_locked(self) -> None:
        try:
            self._track_history_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._track_history_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._track_history[:100], ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self._track_history_file)
        except OSError as exc:
            logger.warning("Kunne ikke lagre track_history.json: %s", exc)

    def _tick_track_history(self) -> None:
        with self._lock:
            playing = bool(self.playing)
            src = str(self.source or "idle")
            title = str(self.track_title or "").strip()
            artist = str(self.track_artist or "").strip()
            album = str(self.track_album or "").strip()
            st = dict(self.current_station) if isinstance(self.current_station, dict) else {}
            identity = self._media_identity_key_locked()

        if not playing or src in {"idle", "screencast", "webrtc", "miracast", "video", "calibration", "alarm"}:
            self._pending_history_cand = None
            return

        with self._live_meta_lock:
            live_cached = dict(self._live_display_meta)
        if live_cached and live_cached.get("identity") == identity:
            if live_cached.get("title"):
                title = str(live_cached["title"]).strip()
            if live_cached.get("artist"):
                artist = str(live_cached["artist"]).strip()
            if live_cached.get("album"):
                album = str(live_cached["album"]).strip()

        st_name = str(st.get("name") or "").strip()
        st_sub = str(st.get("subtitle") or "").strip()
        st_reg = str(st.get("region") or "").strip()
        st_slug = str(st.get("slug") or "").strip()
        t_low = title.lower()
        generic_titles = {
            "",
            "direkte",
            "nettradio",
            "strømmer fra apple-enhet",
            "strømmer via spotify",
            "tilkoblet via bluetooth a2dp",
            "inbound.pcm",
            "ukjent",
            "unknown",
            "lyd-cd",
            "linjeinngang",
            "platespiller",
            "usb platespiller",
            "usb cd-spiller",
        }
        if (
            t_low in generic_titles
            or (st_name and t_low == st_name.lower())
            or (st_sub and t_low == st_sub.lower())
            or (src == "radio" and st_name and artist.lower() == st_name.lower() and (not album or album.lower() == st_reg.lower()))
        ):
            self._pending_history_cand = None
            return

        sig = f"{src}|{artist.lower()}|{t_low}"
        if sig == self._last_history_sig:
            self._pending_history_cand = None
            return

        now_m = time.monotonic()
        cand = self._pending_history_cand
        if cand is None or cand[0] != sig:
            now_dt = dt.datetime.now()
            entry = {
                "ts": int(time.time()),
                "time_str": now_dt.strftime("%H:%M"),
                "date_str": now_dt.strftime("%d.%m"),
                "source": src,
                "station_name": st_name,
                "station_slug": st_slug,
                "title": title[:160],
                "artist": artist[:140],
                "album": album[:140],
            }
            self._pending_history_cand = (sig, now_m, entry)
            return

        if (now_m - cand[1]) < 6.0:
            return

        entry = dict(cand[2])
        now_dt = dt.datetime.now()
        entry["ts"] = int(time.time())
        entry["time_str"] = now_dt.strftime("%H:%M")
        entry["date_str"] = now_dt.strftime("%d.%m")
        self._pending_history_cand = None
        with self._lock:
            self._last_history_sig = sig
            self._track_history.insert(0, entry)
            if len(self._track_history) > 100:
                del self._track_history[100:]
            self._save_track_history_locked()
            self._bump_rev_locked()

    def get_track_history(self, limit: int = 100) -> list[dict[str, Any]]:
        lim = max(1, min(100, int(limit)))
        with self._lock:
            return [dict(x) for x in self._track_history[:lim]]

    def clear_track_history(self) -> dict[str, Any]:
        with self._lock:
            self._track_history.clear()
            self._last_history_sig = ""
            self._pending_history_cand = None
            self._save_track_history_locked()
            self._bump_rev_locked()
        return {"ok": True, "history": []}

    def _active_selected_fleet_peers(self) -> list[dict[str, Any]]:
        with self._lock:
            rooms = [dict(r) for r in self._cec_rooms_cache if r.get("selected") and r.get("type") == "AirPlay 2"]
        if not rooms:
            return []
        now = time.monotonic()
        if (now - self._fleet_cache_ts) > 45.0:
            peers = self.discover_lan_midio_peers(force=False)
        else:
            peers = list(self._fleet_cache_peers)
        if not peers:
            return []
        matched_peers: list[dict[str, Any]] = []
        seen_ips: set[str] = set()
        for sp in rooms:
            sp_nm = str(sp.get("name") or "").strip().lower()
            if not sp_nm:
                continue
            for p in peers:
                p_ip = str(p.get("ip") or "").strip()
                if not p_ip or p_ip in seen_ips:
                    continue
                p_disp = str(p.get("display_name") or "").strip().lower()
                p_host = str(p.get("hostname") or "").strip().lower()
                if (p_disp and (sp_nm == p_disp or p_disp in sp_nm or sp_nm in p_disp)) or (
                    p_host and (sp_nm == p_host or p_host in sp_nm)
                ):
                    seen_ips.add(p_ip)
                    matched_peers.append(dict(p))
        return matched_peers

    def _post_peer_sync_meta(self, peer_ip: str, payload: dict[str, Any]) -> bool:
        try:
            ip_obj = ipaddress.ip_address(peer_ip.strip())
            if not (ip_obj.is_private and not ip_obj.is_loopback and not ip_obj.is_link_local):
                return False
        except ValueError:
            return False
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        ssl_ctx = ssl.create_default_context()
        ssl_ctx.check_hostname = False
        ssl_ctx.verify_mode = ssl.CERT_NONE
        for url in (f"https://{peer_ip}/api/player/fleet/sync-meta", f"http://{peer_ip}/api/player/fleet/sync-meta"):
            try:
                req = urllib.request.Request(
                    url,
                    data=raw,
                    method="POST",
                    headers={
                        "Content-Type": "application/json",
                        "Accept": "application/json",
                        "User-Agent": "MidioFleetSync/1.0",
                        "X-Midio-Fleet-Sync": "1",
                    },
                )
                if url.startswith("https://"):
                    cm = urllib.request.urlopen(req, timeout=1.8, context=ssl_ctx)
                else:
                    cm = urllib.request.urlopen(req, timeout=1.5)
                with cm as resp:
                    if 200 <= getattr(resp, "status", 200) < 300:
                        return True
            except Exception:
                continue
        return False

    def _tick_fleet_peer_metadata_sync(self, force: bool = False) -> None:
        if self.backend.is_simulator:
            return
        with self._lock:
            if self._is_downstream_owntone_airplay_locked():
                return
            playing = bool(self.playing)
            src = str(self.source or "idle")
            title = str(self.track_title or "")
            artist = str(self.track_artist or "")
            album = str(self.track_album or "")
            art_file = str(self.artwork_file or "")
            pos_sec = int(self.media_position_sec or 0)
            dur_sec = int(self.media_duration_sec or 0)
            st_name = str((self.current_station or {}).get("name") or "") if isinstance(self.current_station, dict) else ""
            identity = self._media_identity_key_locked()

        with self._live_meta_lock:
            live_cached = dict(self._live_display_meta)
        if live_cached and live_cached.get("identity") == identity:
            if live_cached.get("title"):
                title = str(live_cached["title"])
            if live_cached.get("artist"):
                artist = str(live_cached["artist"])
            if live_cached.get("album"):
                album = str(live_cached["album"])
            if live_cached.get("artwork_path"):
                art_file = str(live_cached["artwork_path"])

        peers = self._active_selected_fleet_peers()
        if not playing or not peers or src in {"idle", "screencast", "webrtc", "miracast", "video", "calibration"}:
            if self._fleet_last_pushed_sig:
                prev_peers = list(self._fleet_cache_peers)
                self._fleet_last_pushed_sig = ""
                for p in prev_peers:
                    p_ip = str(p.get("ip") or "")
                    if p_ip:
                        self._post_peer_sync_meta(p_ip, {"clear": True, "master_name": self.device_name})
            return

        pos_bucket = int(pos_sec // 12)
        peer_key = ",".join(sorted(str(p.get("ip") or "") for p in peers))
        sig = f"{peer_key}|{src}|{title}|{artist}|{album}|{art_file}|{dur_sec}|{pos_bucket}"
        if not force and sig == self._fleet_last_pushed_sig:
            return
        self._fleet_last_pushed_sig = sig

        cover_b64 = ""
        if art_file:
            p_art = Path(art_file)
            try:
                if p_art.is_file() and p_art.stat().st_size <= 460_000:
                    cover_b64 = base64.b64encode(p_art.read_bytes()).decode("ascii")
            except OSError:
                cover_b64 = ""

        host_short = socket.gethostname().split(".")[0].strip().lower() or "midio"
        payload = {
            "master_name": self.device_name,
            "master_host": f"{host_short}.local",
            "source_kind": src,
            "title": title[:160],
            "artist": artist[:140],
            "album": album[:160],
            "station_name": st_name[:80],
            "position_sec": pos_sec,
            "duration_sec": dur_sec,
            "cover_b64": cover_b64,
        }
        for p in peers:
            p_ip = str(p.get("ip") or "")
            if p_ip:
                self._post_peer_sync_meta(p_ip, payload)

    def apply_fleet_peer_metadata(self, payload: dict[str, Any]) -> dict[str, Any]:
        ann = payload.get("announcement")
        if isinstance(ann, dict) and str(ann.get("message") or "").strip():
            ann_msg = str(ann.get("message") or "").strip()[:140]
            ann_title = str(ann.get("title") or "KUNNGJØRING").strip()[:36]
            ann_dur = float(ann.get("duration_sec") or 12.0)
            self.video.show_announcement_banner(
                ann_msg,
                title=ann_title,
                duration_sec=ann_dur,
            )
            self._set_web_banner(ann_msg, title=ann_title, duration_sec=max(12.0, ann_dur))
            if ann.get("play_local"):
                self.play_intercom_announcement(
                    message=str(ann.get("message") or "")[:140],
                    preset=str(ann.get("preset") or "chime")[:24],
                    audio_b64=str(ann.get("audio_b64") or ""),
                    also_peers=False,
                    skip_banner=True,
                    announce_volume=int(ann.get("announce_volume") or 70),
                )
            if not payload.get("title") and not payload.get("clear"):
                return {"ok": True}

        if payload.get("clear"):
            with self._lock:
                self._fleet_peer_meta_active_until = 0.0
                if self._is_downstream_owntone_airplay_locked():
                    self.current_station = None
                    self._bump_rev_locked()
            return {"ok": True}

        master_name = str(payload.get("master_name") or "Midio").strip()[:40]
        src_kind = str(payload.get("source_kind") or "cd").strip().lower()[:24]
        title = str(payload.get("title") or "").strip()[:160]
        artist = str(payload.get("artist") or "").strip()[:140]
        album = str(payload.get("album") or "").strip()[:160]
        st_name = str(payload.get("station_name") or "").strip()[:80]
        pos_sec = max(0, min(86400, int(payload.get("position_sec") or 0)))
        dur_sec = max(0, min(86400, int(payload.get("duration_sec") or 0)))
        cover_b64 = str(payload.get("cover_b64") or "").strip()

        saved_art = ""
        if cover_b64 and len(cover_b64) <= 700_000:
            try:
                raw_img = base64.b64decode(cover_b64, validate=False)
                ext = ""
                if raw_img.startswith(b"\xff\xd8\xff"):
                    ext = ".jpg"
                elif raw_img.startswith(b"\x89PNG\r\n\x1a\n"):
                    ext = ".png"
                if ext and len(raw_img) <= 500_000:
                    target_art = self.run_dir / f"fleet_peer_cover{ext}"
                    tmp_art = target_art.with_suffix(ext + ".tmp")
                    tmp_art.write_bytes(raw_img)
                    tmp_art.replace(target_art)
                    saved_art = str(target_art)
            except Exception:
                saved_art = ""

        src_labels = {
            "cd": "USB CD · TAPSFRI PCM",
            "line_in": "PLATESPILLER · PCM",
            "radio": st_name or "NETTRADIO",
            "podcast": "PODKAST",
            "library": "LOKALT BIBLIOTEK",
            "nas": "NAS MUSIKK",
            "dab_fm": st_name or "DAB+ / FM",
        }
        badge_lbl = f"{master_name} · {src_labels.get(src_kind, src_kind.upper())}"[:64]

        with self._lock:
            if self.source in {"airplay", "idle"}:
                self._fleet_peer_meta_active_until = time.monotonic() + 32.0
                if title:
                    self.track_title = title
                if artist:
                    self.track_artist = artist
                self.track_album = album
                if saved_art:
                    self.artwork_file = saved_art
                self.media_position_sec = pos_sec
                self._media_pos_float = float(pos_sec)
                self._media_pos_sampled_ts = time.time()
                self.media_duration_sec = dur_sec
                if pos_sec > 0:
                    self.track_started_ts = max(0.0, time.time() - float(pos_sec))
                self.current_station = {
                    "name": badge_lbl,
                    "codec": "RAOP PCM",
                    "bitrate": 1411,
                    "accent_color": "#38bdf8",
                }
                self._bump_rev_locked()
        return {"ok": True}

    def _synthesize_chime_s16le(self, preset: str = "chime") -> bytes:
        rate = 44100
        notes_map: dict[str, list[tuple[float, float]]] = {
            "dinner": [(523.25, 0.22), (659.25, 0.22), (783.99, 0.42)],
            "doorbell": [(659.25, 0.30), (523.25, 0.48)],
            "alert": [(880.0, 0.18), (0.0, 0.06), (880.0, 0.32)],
            "chime": [(587.33, 0.22), (880.0, 0.40)],
        }
        seq = notes_map.get(preset, notes_map["chime"])
        buf = array.array("h")
        two_pi = 2.0 * math.pi
        for freq, dur in seq:
            n_frames = max(1, int(rate * dur))
            if freq <= 1.0:
                buf.extend([0] * (n_frames * 2))
                continue
            w1 = two_pi * freq / rate
            w2 = two_pi * (freq * 2.0) / rate
            attack = max(1, int(rate * 0.012))
            for i in range(n_frames):
                t_sec = i / rate
                env = (i / attack) if i < attack else math.exp(-4.2 * t_sec / max(0.18, dur))
                val = (0.76 * math.sin(w1 * i) + 0.24 * math.sin(w2 * i)) * env * 13500.0
                s = max(-32000, min(32000, int(val)))
                buf.append(s)
                buf.append(s)
        return buf.tobytes()

    def _get_or_load_piper_voice(self) -> Any:
        model_candidates = [
            self.state_dir / "tts" / "no_NO-talesyntese-medium.onnx",
            Path("/var/lib/midio/tts/no_NO-talesyntese-medium.onnx"),
        ]
        model_path = next((p for p in model_candidates if p.is_file() and p.stat().st_size > 100_000), None)
        if model_path is None:
            return None
        with self._piper_lock:
            if self._piper_voice is not None:
                return self._piper_voice
            try:
                try:
                    from piper_tts.voice import PiperVoice  # type: ignore[import-not-found]
                except ImportError:
                    from piper.voice import PiperVoice  # type: ignore[import-not-found]
                self._piper_voice = PiperVoice.load(str(model_path))
                logger.info("Lastet lokal norsk nevral talesyntese (Piper): %s", model_path)
                return self._piper_voice
            except Exception as exc:
                logger.warning("Kunne ikke laste Piper norsk stemmemodell (%s): %s", model_path, exc)
                return None

    def _synthesize_norwegian_tts_s16le(self, raw_text: str) -> bytes:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            return b""
        normalized = str(raw_text or "").replace("–", ", ").replace("—", ", ")
        tts_text = re.sub(r"[^\w\sæøåÆØÅ.,!?:;-]", " ", normalized)
        tts_text = re.sub(r"\s+", " ", tts_text).strip(" ,.-")
        if not tts_text:
            return b""

        wav_bytes = b""
        # 1. Foretrekk 100 % lokal norsk nevral stemme (Piper ONNX: no_NO-talesyntese-medium)
        voice = self._get_or_load_piper_voice()
        if voice is not None:
            try:
                with self._piper_lock:
                    buf = io.BytesIO()
                    with wave.open(buf, "wb") as wf:
                        if hasattr(voice, "synthesize_wav"):
                            voice.synthesize_wav(tts_text, wf)
                        else:
                            voice.synthesize(tts_text, wf)
                    wav_bytes = buf.getvalue()
            except Exception as exc:
                logger.warning("Piper nevral TTS-syntese feilet: %s", exc)
                wav_bytes = b""

        # 2. Fallback til lokal espeak-ng dersom Piper-modell ikke er tilgjengelig
        if not wav_bytes:
            espeak = shutil.which("espeak-ng") or shutil.which("espeak")
            if espeak:
                try:
                    p_tts = subprocess.run(
                        [espeak, "-v", "nb", "-s", "148", "--stdout", tts_text],
                        capture_output=True,
                        timeout=4.0,
                        check=False,
                    )
                    if p_tts.returncode == 0 and p_tts.stdout:
                        wav_bytes = p_tts.stdout
                except Exception:
                    wav_bytes = b""

        if not wav_bytes:
            return b""

        try:
            # Opp-miks mono -> stereo FØR kompressor/limiter (unngår ffmpeg sin -3 dB pan-demping etter limiter)
            # + 2.6 kHz taletydelighet (presence EQ) + kringkastingskompressor så talen høres krystallklart i hele rommet!
            p_ff = subprocess.run(
                [
                    ffmpeg,
                    "-nostdin",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    "pipe:0",
                    "-af",
                    "aformat=channel_layouts=stereo,highpass=f=95,equalizer=f=2600:t=q:w=1.1:g=3.5,acompressor=threshold=-28dB:ratio=5:attack=3:release=55:makeup=13dB,volume=2.4,alimiter=limit=0.97:level=false",
                    "-f",
                    "s16le",
                    "-ar",
                    "44100",
                    "-ac",
                    "2",
                    "pipe:1",
                ],
                input=wav_bytes,
                capture_output=True,
                timeout=5.0,
                check=False,
            )
            if p_ff.returncode == 0 and p_ff.stdout:
                return p_ff.stdout[:2_800_000]
        except Exception as exc:
            logger.warning("TTS PCM-konvertering feilet: %s", exc)
        return b""

    def _repair_wireplumber_stream_volumes(self) -> None:
        """Sikrer at WirePlumber stream-properties aldri har lagret nedskalert volum på media.role:Music/DSP/Notification."""
        if self.backend.is_simulator:
            return
        try:
            wp_props = Path.home() / ".local" / "state" / "wireplumber" / "stream-properties"
            if wp_props.is_file():
                lines = wp_props.read_text(encoding="utf-8", errors="replace").splitlines()
                cleaned = [
                    ln for ln in lines
                    if not (ln.startswith("Output/Audio:media.role:") and "1.000000, 1.000000" not in ln)
                ]
                if len(cleaned) != len(lines):
                    wp_props.write_text("\n".join(cleaned) + "\n", encoding="utf-8")
                    subprocess.run(
                        ["systemctl", "--user", "restart", "wireplumber"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=4.0,
                        check=False,
                    )
                    time.sleep(0.8)
            pw_dump = shutil.which("pw-dump")
            wpctl = shutil.which("wpctl")
            if pw_dump and wpctl:
                res = subprocess.run([pw_dump], capture_output=True, text=True, timeout=1.5, check=False)
                if res.returncode == 0 and res.stdout:
                    for obj in json.loads(res.stdout):
                        if isinstance(obj, dict) and obj.get("type") == "PipeWire:Interface:Node":
                            props = ((obj.get("info") or {}).get("props") or {})
                            if props.get("media.class") == "Stream/Output/Audio" and isinstance(obj.get("id"), int):
                                subprocess.run(
                                    [wpctl, "set-volume", str(obj["id"]), "1.00"],
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL,
                                    timeout=0.6,
                                    check=False,
                                )
        except Exception as exc:
            logger.debug("WirePlumber stream-unity sjekk advarsel: %s", exc)

    def _boost_speakers_for_intercom(self, min_vol: int = 70) -> list[tuple[str, int]]:
        """Løfter valgte høyttalere midlertidig opp til kunngjøringsvolum dersom de står lavt på bakgrunnsmusikk."""
        if self.backend.is_simulator:
            return []
        target = max(40, min(95, int(min_vol)))
        saved: list[tuple[str, int]] = []
        try:
            speakers = self.list_all_speakers()
            selected = [sp for sp in speakers if sp.get("selected")]
            for sp in selected:
                sid = str(sp.get("id") or "").strip()
                if not sid:
                    continue
                cur_v = max(0, min(100, int(sp.get("volume", 50))))
                if cur_v >= target:
                    continue
                if sid.lower() == "local_hdmi":
                    ok, _ = self.backend.set_hdmi_speaker_state(volume=target)
                elif sid.lower().startswith("bt_"):
                    ok, _ = self.backend.set_bluetooth_speaker_state(sid, volume=target)
                else:
                    ok, _ = self.airplay_sender.set_speaker_state(sid, volume=target, persist_volume=False)
                if ok:
                    saved.append((sid, cur_v))
            if not selected:
                with self._lock:
                    cur_master = int(self.volume)
                    is_muted = bool(self.muted)
                if not is_muted and cur_master < target:
                    self.backend.set_master_volume(target, False)
                    saved.append(("__master__", cur_master))
        except Exception as exc:
            logger.debug("Intercom høyttalerboost advarsel: %s", exc)
        return saved

    def _restore_speakers_after_intercom(self, saved: list[tuple[str, int]]) -> None:
        if not saved or self.backend.is_simulator:
            return
        for sid, orig_v in saved:
            try:
                if sid == "__master__":
                    with self._lock:
                        is_muted = bool(self.muted)
                    self.backend.set_master_volume(orig_v, is_muted)
                elif sid.lower() == "local_hdmi":
                    self.backend.set_hdmi_speaker_state(volume=orig_v)
                elif sid.lower().startswith("bt_"):
                    self.backend.set_bluetooth_speaker_state(sid, volume=orig_v)
                else:
                    self.airplay_sender.set_speaker_state(sid, volume=orig_v, persist_volume=False)
            except Exception:
                pass

    def play_intercom_announcement(
        self,
        message: str = "",
        preset: str = "chime",
        audio_b64: str = "",
        also_peers: bool = False,
        skip_banner: bool = False,
        announce_volume: int = 70,
    ) -> dict[str, Any]:
        target_ann_vol = max(40, min(95, int(announce_volume or 70)))
        clean_preset = str(preset or "chime").strip().lower()
        if clean_preset not in {"dinner", "doorbell", "alert", "chime"}:
            clean_preset = "chime"
        clean_msg = str(message or "").strip()[:140]
        default_labels = {
            "dinner": "🍽️ Middagen er klar!",
            "doorbell": "🚪 Noen er ved døra",
            "alert": "⏰ Viktig beskjed!",
            "chime": "🎙️ Talemelding",
        }
        banner_msg = clean_msg or default_labels.get(clean_preset, "🔔 Kunngjøring")

        if not skip_banner:
            self.video.show_announcement_banner(banner_msg, title="KUNNGJØRING", duration_sec=12.0)
            self._set_web_banner(banner_msg, title=f"INTERCOM · {self.device_name.upper()}", duration_sec=14.0)

        # Dekod evt. innspilt mikrofon-lyd (WebM/Opus/MP4/WAV) ELLER syntetiser naturlig norsk tale (Piper / espeak-ng)
        voice_pcm = b""
        ffmpeg = shutil.which("ffmpeg")
        if audio_b64 and len(audio_b64) <= 3_800_000 and ffmpeg:
            try:
                raw_in = base64.b64decode(audio_b64, validate=False)
                if 64 <= len(raw_in) <= 2_800_000:
                    proc = subprocess.run(
                        [
                            ffmpeg,
                            "-nostdin",
                            "-hide_banner",
                            "-loglevel",
                            "error",
                            "-i",
                            "pipe:0",
                            "-af",
                            "aformat=channel_layouts=stereo,highpass=f=95,equalizer=f=2600:t=q:w=1.1:g=3.0,acompressor=threshold=-28dB:ratio=5:attack=3:release=55:makeup=12dB,volume=2.2,alimiter=limit=0.97:level=false",
                            "-f",
                            "s16le",
                            "-ar",
                            "44100",
                            "-ac",
                            "2",
                            "pipe:1",
                        ],
                        input=raw_in,
                        capture_output=True,
                        timeout=6.0,
                        check=False,
                    )
                    if proc.returncode == 0 and proc.stdout:
                        # Maks 18 sekunder talemelding (44100 * 4 * 18 = 3 175 200 byte)
                        voice_pcm = proc.stdout[:3_175_200]
            except Exception as exc:
                logger.warning("Intercom lyddekoding feilet: %s", exc)
        elif banner_msg:
            voice_pcm = self._synthesize_norwegian_tts_s16le(banner_msg)

        chime_pcm = self._synthesize_chime_s16le(clean_preset)
        pad_short = b"\x00" * (int(44100 * 0.18) * 4)
        pad_tail = b"\x00" * (int(44100 * 0.28) * 4)
        full_pcm = chime_pcm + (pad_short + voice_pcm if voice_pcm else b"") + pad_tail

        if also_peers and not self.backend.is_simulator:
            def _forward_peers() -> None:
                grouped_ips = {str(p.get("ip") or "") for p in self._active_selected_fleet_peers()}
                all_peers = self.discover_lan_midio_peers(force=False)
                for p in all_peers:
                    p_ip = str(p.get("ip") or "")
                    if not p_ip:
                        continue
                    # Hvis naboboksen allerede mottar synkron AirPlay-lyd fra oss, send kun TV-banner (unngå dobbel lyd)
                    ann_obj: dict[str, Any] = {
                        "message": banner_msg,
                        "title": f"FRA {self.device_name.upper()}",
                        "duration_sec": 10.0,
                        "play_local": (p_ip not in grouped_ips),
                        "preset": clean_preset,
                        "announce_volume": target_ann_vol,
                    }
                    if p_ip not in grouped_ips and audio_b64 and len(audio_b64) <= 1_800_000:
                        ann_obj["audio_b64"] = audio_b64
                    self._post_peer_sync_meta(p_ip, {"announcement": ann_obj})

            threading.Thread(target=_forward_peers, name="intercom-peers", daemon=True).start()

        if self.backend.is_simulator:
            return {
                "ok": True,
                "message": banner_msg,
                "preset": clean_preset,
                "has_voice": bool(voice_pcm),
                "announce_volume": target_ann_vol,
                "duration_sec": round(len(full_pcm) / (44100.0 * 4.0), 2),
            }

        audio_dur_sec = round(len(full_pcm) / (44100.0 * 4.0), 2)

        def _worker() -> None:
            if not self._announce_lock.acquire(timeout=0.5):
                return
            self._announce_active = True
            direct_owntone_wav = False
            ducked_mpv = False
            ducked_cd = False
            boosted_speakers: list[tuple[str, int]] = []
            orig_url = ""
            orig_lib_uri = ""
            orig_station_url = ""
            try:
                want_airplay, _want_local = self._active_engine_targets()
                with self._lock:
                    was_playing = bool(self.playing)
                    was_bridge = bool(self.inbound_airplay_bridge_active)
                    was_local = bool(self.using_local_backend)
                    was_cd = bool(self.playing and self.source == "cd")
                    cur_vol = max(target_ann_vol, int(self.volume))
                    is_muted = bool(self.muted)
                    orig_url = str(self.active_stream_url or "")
                    orig_lib_uri = str(self.current_library_uri or "")
                    if isinstance(self.current_station, dict):
                        orig_station_url = str(self.current_station.get("stream_url") or "")

                # Sikre at AirPlay 2-høyttalere også hører Intercom via midio_live_bridge når systemet er i hvile eller spiller library:*
                temp_intercom_bridge = False
                if want_airplay and not was_bridge and not is_muted:
                    pipe_uri = self.airplay_sender.ensure_bridge_pipe_uri()
                    if pipe_uri and self.backend.start_inbound_pipe_feeder(self.airplay_sender.bridge_fifo_path):
                        if self.airplay_sender.play_stream(pipe_uri, volume=cur_vol):
                            temp_intercom_bridge = True
                            direct_owntone_wav = True
                        else:
                            self.backend.stop_inbound_pipe_feeder()

                if not is_muted:
                    # Spill krystallklar PCM til midio_input_bus (som rutes til både HDMI/BT og ev. aktiv/midlertidig AirPlay 2-bro!)
                    if was_playing:
                        if was_local or was_bridge:
                            self.backend.mpv.set_volume(15, False)
                            ducked_mpv = True
                        if was_cd:
                            self.usb_cd.set_ducked(True)
                            ducked_cd = True
                    boosted_speakers = self._boost_speakers_for_intercom(min_vol=target_ann_vol)
                    pw_cat = shutil.which("pw-cat") or shutil.which("pw-play")
                    if pw_cat and pw_cat.endswith("pw-cat"):
                        subprocess.run(
                            [
                                pw_cat,
                                "-p",
                                "--raw",
                                "--media-role",
                                "Notification",
                                "--volume",
                                "1.0",
                                "--target",
                                "midio_input_bus",
                                "--rate",
                                "44100",
                                "--channels",
                                "2",
                                "--format",
                                "s16",
                                "--latency",
                                "100ms",
                                "-",
                            ],
                            input=full_pcm,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=26.0,
                            check=False,
                        )
                    if (was_bridge or temp_intercom_bridge) and want_airplay:
                        time.sleep(2.2)
                    if temp_intercom_bridge:
                        self.backend.stop_inbound_pipe_feeder()
            except Exception as exc:
                logger.warning("Intercom-avspilling feilet: %s", exc)
            finally:
                # 1. Gjenopprett nøyaktig opprinnelig romvolum (f.eks. 34 % / 49 %) FØR musikken skrus opp eller radiostrømmen gjenopptas!
                if boosted_speakers:
                    self._restore_speakers_after_intercom(boosted_speakers)
                # 2. Skru opp evt. ducket CD / mpv
                if ducked_cd:
                    self.usb_cd.set_ducked(False)
                if ducked_mpv:
                    try:
                        self.backend.mpv.set_volume(100, False)
                    except Exception:
                        pass
                # 3. Lukk midlertidig WAV-endepunkt og gjenoppta hovedstrømmen i OwnTone ved det opprinnelige bakgrunnsvolumet
                if direct_owntone_wav:
                    with self._sync_cal_lock:
                        cal_busy = self._sync_cal_session is not None
                    with self._trueroom_lock:
                        tr_busy = self._trueroom_session is not None
                    if not cal_busy and not tr_busy:
                        self.sync_cal_server.stop()

                    still_playing = False
                    resume_target = ""
                    resume_pos = 0
                    resume_src = "idle"
                    resume_vol = 55
                    resume_muted = False
                    with self._playback_io_lock:
                        with self._lock:
                            still_playing = bool(self.playing)
                            resume_src = str(self.source or "idle")
                            resume_vol = int(self.volume)
                            resume_muted = bool(self.muted)
                            resume_pos = int(self.media_position_sec or 0) if resume_src in {"podcast", "library", "nas"} else 0
                            resume_target = (
                                (self.current_library_uri if resume_src in {"library", "nas"} else self.active_stream_url)
                                or orig_lib_uri
                                or orig_url
                                or orig_station_url
                            )
                            if still_playing:
                                self.using_airplay_sender = False
                                self.inbound_airplay_bridge_active = False
                        if not still_playing:
                            self.airplay_sender.stop()
                    if still_playing:
                        self._reconcile_live_output_engines()
                        want_ap_after, _ = self._active_engine_targets()
                        with self._lock:
                            ap_restored = bool(self.using_airplay_sender or self.inbound_airplay_bridge_active)
                        if want_ap_after and not ap_restored and resume_target and self._is_owntone_native_uri(resume_target):
                            ok_res = self.airplay_sender.play_stream(
                                resume_target,
                                volume=(0 if resume_muted else resume_vol),
                            )
                            if ok_res:
                                if resume_pos > 5 and resume_src in {"podcast", "library", "nas"}:
                                    self.airplay_sender.seek_relative(resume_pos)
                                with self._lock:
                                    self.using_airplay_sender = True
                                    self._bump_rev_locked()
                self._announce_active = False
                self._announce_lock.release()

        threading.Thread(target=_worker, name="midio-intercom", daemon=True).start()
        return {
            "ok": True,
            "message": banner_msg,
            "preset": clean_preset,
            "has_voice": bool(voice_pcm),
            "announce_volume": target_ann_vol,
            "duration_sec": audio_dur_sec,
        }

    def _handle_mqtt_command(self, action: str, value: str) -> None:
        act = (action or "").strip().lower()
        val = (value or "").strip()
        if act == "__connected__":
            self.mqtt.publish_state(self.get_status(), force=True)
            return
        if act == "play":
            if val.upper() in {"ON", "1", "TRUE", "PLAY"}:
                with self._lock:
                    already = self.playing
                if not already:
                    self._cec_toggle_play_pause()
            else:
                self.stop_all()
        elif act == "mute":
            self.set_volume(muted=(val.upper() in {"ON", "1", "TRUE"}))
        elif act == "loudness":
            self.backend.set_eq_config(loudness_enabled=(val.upper() in {"ON", "1", "TRUE"}))
        elif act == "volume":
            try:
                self.set_volume(volume=max(0, min(100, int(round(float(val))))), muted=False)
            except ValueError:
                pass
        elif act == "station":
            with self._lock:
                st_list = list(self.stations_by_slug.values())
            hit = next((s for s in st_list if str(s.get("name") or "").lower() == val.lower()), None)
            if hit:
                self.play_station(hit)
        elif act == "scene":
            if val.lower().startswith("kun denne"):
                self.apply_room_preset([])
            elif "flåte" in val.lower() or "fleet" in val.lower():
                self.fleet_sync_group(enable=True)
            else:
                with self._lock:
                    found_p = next((p for p in self.room_presets_cache if str(p.get("name") or "").lower() == val.lower()), None)
                if found_p and isinstance(found_p.get("speakers_json"), list):
                    self.apply_room_preset(list(found_p["speakers_json"]))
        elif act == "eq_preset":
            if val.lower() in {"flat", "warm", "voice", "action", "night", "bass", "custom"}:
                self.backend.set_eq_config(preset=val.lower())
        elif act == "linein":
            self.start_line_in()
        elif act == "mood":
            self.apply_mood_scene(val)
        elif act == "soundscape":
            self.atmosphere.configure({"active_mood": "off"})
            self.atmosphere.soundscape.set_soundscape(mode=val.lower() or "off")
        elif act == "intercom":
            if val.startswith("{"):
                try:
                    ic_obj = json.loads(val)
                    if isinstance(ic_obj, dict):
                        self.play_intercom_announcement(
                            message=str(ic_obj.get("message") or "")[:140],
                            preset=str(ic_obj.get("preset") or "chime")[:24],
                            also_peers=bool(ic_obj.get("also_peers", True)),
                            announce_volume=int(ic_obj.get("announce_volume") or 72),
                        )
                except Exception:
                    pass
            elif val.lower() in {"dinner", "doorbell", "alert", "chime"}:
                self.play_intercom_announcement(preset=val.lower(), also_peers=True)
            elif val:
                self.play_intercom_announcement(message=val[:140], preset="chime", also_peers=True)
        elif act == "nrk_restart":
            with self._lock:
                cur_st = dict(self.current_station) if isinstance(self.current_station, dict) else None
            if cur_st:
                try:
                    from hostd.nrk_live_guide import normalize_nrk_channel_id, resolve_nrk_restart_playback

                    nrk_ch = normalize_nrk_channel_id(
                        str(cur_st.get("nrk_channel_id") or ""),
                        str(cur_st.get("stream_url") or ""),
                    )
                    if nrk_ch:
                        rst = resolve_nrk_restart_playback(nrk_ch, str(cur_st.get("name") or ""))
                        self.play_podcast_episode({
                            "episode_uid": f"nrk_dvr:{rst['program_id']}",
                            "feed_title": rst["feed_title"],
                            "title": rst["title"],
                            "subtitle": rst["subtitle"],
                            "audio_url": rst["audio_url"],
                            "persistent_url": rst["audio_url"],
                            "duration_sec": rst["duration_sec"],
                            "start_sec": 0,
                        })
                except Exception as exc:
                    logger.warning("MQTT NRK-restart feilet: %s", exc)
        self.mqtt.publish_state(self.get_status())

    def apply_mood_scene(self, raw_mood: str) -> dict[str, Any]:
        """Aktiverer en helhetlig 1-trykks Stemning (Lydlandskap + Hi-Fi EQ + Loudness + Romlys)."""
        mood_id = MOOD_LABEL_TO_ID.get((raw_mood or "off").strip().lower(), "off")
        preset = MOOD_PRESETS.get(mood_id, MOOD_PRESETS["off"])

        was_active = bool(self.atmosphere.soundscape.status().get("active"))
        ss_mode = str(preset.get("soundscape") or "off")
        ss_vol = preset.get("ss_vol")
        ss_st = self.atmosphere.soundscape.set_soundscape(
            mode=ss_mode,
            volume_pct=(int(ss_vol) if ss_vol is not None else None),
        )

        eq_p = preset.get("eq_preset")
        loud = preset.get("loudness")
        if eq_p is not None or loud is not None:
            eq_kw: dict[str, Any] = {}
            if eq_p is not None:
                eq_kw["preset"] = str(eq_p)
            if loud is not None:
                eq_kw["loudness_enabled"] = bool(loud)
            try:
                self.backend.set_eq_config(**eq_kw)
            except Exception:
                pass

        atm_updates: dict[str, Any] = {"active_mood": mood_id}
        if preset.get("brightness_pct") is not None:
            bri = int(preset["brightness_pct"])
            atm_updates["hue_brightness_pct"] = bri
            atm_updates["ha_brightness_pct"] = bri
        if preset.get("bass_reactive") is not None:
            atm_updates["wled_bass_reactive"] = bool(preset["bass_reactive"])

        self._refresh_atmosphere_palette()
        atm_st = self.atmosphere.configure(atm_updates)
        if mood_id in {"album_glow", "party_pulse"}:
            with self._lock:
                playing_now = bool(self.playing)
            if playing_now:
                cap_sink = self._resolve_audio_meter_target_sink()
                np_viz_cur = self.video.tv_widgets.get_now_playing_viz()
                self.audio_meter.get_snapshot(mark_subscriber=True)
                self.audio_meter.set_playback_state(
                    True,
                    tv_viz_active=(np_viz_cur in {"vu", "spectrum", "spectrum3d"}),
                    capture_target=cap_sink,
                )

        now_active = bool(ss_st.get("active"))
        with self._lock:
            self._bump_rev_locked()
        if was_active != now_active:
            threading.Thread(
                target=self._reconcile_live_output_engines,
                name="mood-soundscape-bridge",
                daemon=True,
            ).start()
        if self.mqtt.status().get("connected"):
            self.mqtt.publish_state(self.get_status(), force=True)
        return {"ok": True, "mood": mood_id, "soundscape": ss_st, "atmosphere": atm_st}

    def _cancel_sync_cal_resources(self) -> None:
        with self._sync_cal_lock:
            timer = self._sync_cal_timer
            self._sync_cal_timer = None
            had_session = self._sync_cal_session is not None
            self._sync_cal_session = None
        if timer is not None:
            timer.cancel()
        if had_session:
            self.backend.set_sync_calibration_override(None)
        self.sync_cal_server.stop()

    def _build_cal_override(self, reference: str, target: str, isolate_local: bool, delay_ms: int) -> dict[str, Any]:
        if reference == "airplay":
            d = max(0, min(2000, int(delay_ms)))
            ov: dict[str, Any] = {
                "target": target,
                "isolate_local": isolate_local,
            }
            if target == "hdmi":
                ov["hdmi_delay_ms"] = d
            else:
                ov["bt_delay_ms"] = d
            return ov
        # Lokal HDMI + Bluetooth uten AirPlay: hold BT på 350 ms base slik at netto (hdmi - bt) kan være negativ eller positiv
        bt_base = 350
        net = max(-350, min(1450, int(delay_ms)))
        return {
            "target": "hdmi",
            "isolate_local": False,
            "bt_delay_ms": bt_base,
            "hdmi_delay_ms": max(0, min(2000, bt_base + net)),
        }

    def start_audio_sync_calibration(
        self,
        *,
        target: str = "auto",
        delay_ms: int | None = None,
    ) -> dict[str, Any]:
        """Starter akustisk mikrofonsynk ved å spille kalibrerings-chirp gjennom aktiv multirom-lydkjede."""
        self._cancel_sync_cal_resources()

        has_airplay = self.airplay_sender.is_available() and self.airplay_sender.has_selected_remote_speakers()
        has_hdmi = self.backend.has_selected_hdmi_speaker()
        has_bt = self.backend.has_selected_bluetooth_speakers()
        active_paths = int(has_airplay) + int(has_hdmi) + int(has_bt)
        if active_paths < 2:
            return {
                "ok": False,
                "error": "Velg minst to høyttalere (f.eks. TV (HDMI) + AirPlay 2 eller Bluetooth) før mikrofonsynk.",
            }

        req_target = str(target or "auto").strip().lower()
        if has_airplay:
            reference = "airplay"
            if req_target == "bt" and has_bt:
                cal_target = "bt"
            elif req_target == "hdmi" and has_hdmi:
                cal_target = "hdmi"
            else:
                cal_target = "hdmi" if has_hdmi else "bt"
            isolate_local = bool(has_hdmi and has_bt)
        else:
            reference = "bt"
            cal_target = "hdmi"
            isolate_local = False

        # Lagre forrige radio-tilstand så vi kan gjenoppta etterpå
        with self._lock:
            resume_station = (
                dict(self.current_station)
                if (self.playing and self.source == "radio" and isinstance(self.current_station, dict))
                else None
            )
            cur_vol = max(35, min(85, int(self.volume or 55)))
            self._interrupt_previous_locked("calibration")
            self.muted = False
            self.source = "calibration"
            self.playing = True
            self.track_title = "Akustisk lydsynk-kalibrering"
            self.track_artist = "Midio Mikrofonsynk"
            self.track_album = ""
            self.artwork_file = ""
            self._bump_rev_locked()

        want_airplay, want_local = self._active_engine_targets()
        sync_cfg = self.backend.get_audio_sync_config()
        if reference == "airplay":
            base_delay_ms = int(
                sync_cfg.get("active_hdmi_delay_ms", 0)
                if cal_target == "hdmi"
                else sync_cfg.get("active_bt_delay_ms", 0)
            )
            start_delay_ms = max(0, min(2000, int(delay_ms))) if delay_ms is not None else base_delay_ms
        else:
            base_delay_ms = int(sync_cfg.get("active_hdmi_delay_ms", 0)) - int(sync_cfg.get("active_bt_delay_ms", 0))
            start_delay_ms = max(-350, min(1450, int(delay_ms))) if delay_ms is not None else base_delay_ms

        ov = self._build_cal_override(reference, cal_target, isolate_local, start_delay_ms)
        self.backend.set_sync_calibration_override(ov)
        wav_url = self.sync_cal_server.start()

        with self._playback_io_lock:
            ok, bridge_active = self._start_internal_playback_io_locked(
                ap_target=wav_url,
                loc_target=wav_url,
                want_airplay=want_airplay,
                want_local=want_local,
                vol=cur_vol,
                muted=False,
                start_sec=0,
                active_src="calibration",
            )
            with self._lock:
                self.using_airplay_sender = want_airplay
                self.using_local_backend = want_local
                self.inbound_airplay_bridge_active = bridge_active
                self._bump_rev_locked()

        if not ok:
            self._cancel_sync_cal_resources()
            with self._lock:
                self.source = "idle"
                self.playing = False
                self._bump_rev_locked()
            return {"ok": False, "error": "Kunne ikke starte kalibreringstonen på valgte høyttalere."}

        def _timeout_cleanup() -> None:
            logger.info("Avslutter uferdig mikrofonsynk-kalibrering automatisk etter 60 s.")
            self.finish_audio_sync_calibration(apply=False)

        timer = threading.Timer(60.0, _timeout_cleanup)
        timer.daemon = True
        timer.start()

        session = {
            "target": cal_target,
            "reference": reference,
            "isolate_local": isolate_local,
            "mode": str(sync_cfg.get("mode") or "pipewire_local"),
            "base_delay_ms": base_delay_ms,
            "active_delay_ms": start_delay_ms,
            "resume_station": resume_station,
            "available_targets": [
                t for t, active in (("hdmi", has_hdmi), ("bt", has_bt)) if active and t != reference
            ],
        }
        with self._sync_cal_lock:
            self._sync_cal_session = session
            self._sync_cal_timer = timer

        return {
            "ok": True,
            "session": {
                "target": cal_target,
                "reference": reference,
                "mode": session["mode"],
                "base_delay_ms": base_delay_ms,
                "active_delay_ms": start_delay_ms,
                "available_targets": session["available_targets"],
                "chirp": get_chirp_spec(),
            },
            "audio_sync": self.backend.get_audio_sync_config(),
        }

    def step_audio_sync_calibration(self, *, delay_ms: Any) -> dict[str, Any]:
        """Oppdaterer midlertidig lokal loopback-forsinkelse under pågående kalibrering uten å stoppe OwnTone."""
        with self._sync_cal_lock:
            session = dict(self._sync_cal_session) if isinstance(self._sync_cal_session, dict) else None
        if session is None:
            return {"ok": False, "error": "Ingen aktiv mikrofonsynk-kalibrering."}

        try:
            d_val = int(round(float(delay_ms)))
        except (TypeError, ValueError):
            return {"ok": False, "error": "Ugyldig forsinkelsesverdi."}

        reference = str(session["reference"])
        target = str(session["target"])
        isolate_local = bool(session["isolate_local"])
        clamped = max(0, min(2000, d_val)) if reference == "airplay" else max(-350, min(1450, d_val))
        ov = self._build_cal_override(reference, target, isolate_local, clamped)
        cfg = self.backend.set_sync_calibration_override(ov)

        with self._sync_cal_lock:
            if isinstance(self._sync_cal_session, dict):
                self._sync_cal_session["active_delay_ms"] = clamped

        return {
            "ok": True,
            "active_delay_ms": clamped,
            "audio_sync": cfg,
        }

    def finish_audio_sync_calibration(
        self,
        *,
        apply: bool = False,
        measured_delay_ms: Any = None,
    ) -> dict[str, Any]:
        """Avslutter mikrofonsynk, lagrer eventuell målt forsinkelse, og gjenopptar tidligere radio ved behov."""
        with self._sync_cal_lock:
            session = dict(self._sync_cal_session) if isinstance(self._sync_cal_session, dict) else None
            timer = self._sync_cal_timer
            self._sync_cal_session = None
            self._sync_cal_timer = None
        if timer is not None:
            timer.cancel()

        with self._playback_io_lock:
            self.backend.stop_inbound_pipe_feeder()
            self.backend.stop_radio()
            self.airplay_sender.stop()
        self.sync_cal_server.stop()

        if apply and session is not None and measured_delay_ms is not None:
            try:
                m_val = int(round(float(measured_delay_ms)))
            except (TypeError, ValueError):
                m_val = None
            if m_val is not None:
                cfg = self.backend.apply_calibrated_delay(
                    target=str(session["target"]),
                    reference=str(session["reference"]),
                    measured_delay_ms=m_val,
                )
            else:
                cfg = self.backend.set_sync_calibration_override(None)
        else:
            cfg = self.backend.set_sync_calibration_override(None)

        if cfg.get("mode") == "owntone_master" and self.airplay_sender.is_available():
            with self._lock:
                is_muted = bool(self.muted)
            self.airplay_sender.set_local_sync_output(
                selected=True,
                volume=(0 if is_muted else 100),
                offset_ms=int(cfg.get("owntone_offset_ms", -900)),
            )

        with self._lock:
            if self.source == "calibration":
                self.source = "idle"
                self.playing = False
                self.track_title = ""
                self.track_artist = ""
                self.track_album = ""
            self._bump_rev_locked()

        resume_station = session.get("resume_station") if isinstance(session, dict) else None
        if isinstance(resume_station, dict) and resume_station.get("stream_url"):
            try:
                self.play_station(resume_station)
            except Exception as exc:
                logger.warning("Kunne ikke gjenoppta radio etter kalibrering: %s", exc)

        return {
            "ok": True,
            "applied": bool(apply and session is not None and measured_delay_ms is not None),
            "audio_sync": self.backend.get_audio_sync_config(),
            "status": self.get_status(),
        }

    def get_network_topology(self) -> dict[str, Any]:
        """Returnerer vertens nettverksgrensesnitt og CIDR-subnett for Zero Trust nettverkslås (wlan0 / eth0 / USB-hotspot)."""
        hs_iface = ""
        hs_active = False
        try:
            hs_st = self.video.usb_hotspot.status(include_secret=False)
            hs_iface = str(hs_st.get("iface") or "").strip()
            hs_active = bool(hs_st.get("active"))
        except Exception:
            pass

        if self.backend.is_simulator:
            return {
                "ok": True,
                "is_simulator": True,
                "wlan0_cidrs": ["192.168.1.0/24"],
                "eth_cidrs": [],
                "hotspot_cidrs": ["10.42.0.0/24"],
                "wlan0_ips": ["192.168.1.50"],
                "eth_ips": [],
                "hotspot_ips": ["10.42.0.1"] if hs_active else [],
                "hotspot_iface": hs_iface or "wlan1",
                "hotspot_active": hs_active,
                "default_iface": "wlan0",
                "default_kind": "wlan0",
            }

        wlan0_cidrs: list[str] = []
        eth_cidrs: list[str] = []
        hotspot_cidrs: list[str] = ["10.42.0.0/24"]
        wlan0_ips: list[str] = []
        eth_ips: list[str] = []
        hotspot_ips: list[str] = []
        default_iface = ""

        ip_bin = shutil.which("ip") or ("/usr/sbin/ip" if Path("/usr/sbin/ip").is_file() else "/sbin/ip")
        if ip_bin and Path(ip_bin).is_file():
            try:
                res = subprocess.run(
                    [ip_bin, "-j", "addr", "show"],
                    capture_output=True,
                    text=True,
                    timeout=3.0,
                    check=False,
                )
                if res.returncode == 0 and res.stdout.strip():
                    entries = json.loads(res.stdout)
                    if isinstance(entries, list):
                        for item in entries:
                            if not isinstance(item, dict):
                                continue
                            ifname = str(item.get("ifname") or "").strip()
                            if not ifname or ifname == "lo" or ifname.startswith(("docker", "br-", "veth", "virbr")):
                                continue
                            addr_info = item.get("addr_info") or []
                            for a in addr_info:
                                if not isinstance(a, dict):
                                    continue
                                local_ip = str(a.get("local") or "").strip()
                                prefix = a.get("prefixlen")
                                if not local_ip or prefix is None:
                                    continue
                                try:
                                    net = ipaddress.ip_network(f"{local_ip}/{int(prefix)}", strict=False)
                                except ValueError:
                                    continue
                                if net.is_loopback or net.is_link_local:
                                    continue
                                cidr = str(net)
                                is_hotspot_if = bool(
                                    (hs_iface and ifname == hs_iface)
                                    or (cidr == "10.42.0.0/24" and ifname.startswith("wl") and ifname != "wlan0")
                                )
                                if is_hotspot_if:
                                    if cidr not in hotspot_cidrs:
                                        hotspot_cidrs.append(cidr)
                                    if local_ip not in hotspot_ips:
                                        hotspot_ips.append(local_ip)
                                elif ifname == "wlan0" or (ifname.startswith("wl") and not is_hotspot_if):
                                    if cidr not in wlan0_cidrs:
                                        wlan0_cidrs.append(cidr)
                                    if local_ip not in wlan0_ips:
                                        wlan0_ips.append(local_ip)
                                elif ifname.startswith(("eth", "end", "enp", "enx", "eno")):
                                    if cidr not in eth_cidrs:
                                        eth_cidrs.append(cidr)
                                    if local_ip not in eth_ips:
                                        eth_ips.append(local_ip)
            except (OSError, subprocess.SubprocessError, ValueError):
                pass

            try:
                rres = subprocess.run(
                    [ip_bin, "-j", "route", "show", "default"],
                    capture_output=True,
                    text=True,
                    timeout=3.0,
                    check=False,
                )
                if rres.returncode == 0 and rres.stdout.strip():
                    routes = json.loads(rres.stdout)
                    if isinstance(routes, list) and routes:
                        routes_sorted = sorted(
                            (
                                r
                                for r in routes
                                if isinstance(r, dict)
                                and r.get("dev")
                                and not str(r.get("dev")).startswith(("midio-wg", "wg"))
                            ),
                            key=lambda r: int(r.get("metric", 0) or 0),
                        )
                        if routes_sorted:
                            default_iface = str(routes_sorted[0].get("dev") or "").strip()
            except (OSError, subprocess.SubprocessError, ValueError):
                pass

        default_kind = "other"
        if hs_iface and default_iface == hs_iface:
            default_kind = "hotspot"
        elif default_iface == "wlan0" or default_iface.startswith("wl"):
            default_kind = "wlan0"
        elif default_iface.startswith(("eth", "end", "enp", "enx", "eno")):
            default_kind = "eth0"

        return {
            "ok": True,
            "is_simulator": False,
            "wlan0_cidrs": wlan0_cidrs,
            "eth_cidrs": eth_cidrs,
            "hotspot_cidrs": hotspot_cidrs,
            "wlan0_ips": wlan0_ips,
            "eth_ips": eth_ips,
            "hotspot_ips": hotspot_ips,
            "hotspot_iface": hs_iface,
            "hotspot_active": hs_active,
            "default_iface": default_iface,
            "default_kind": default_kind,
        }

    def handle_rpc(self, req: dict[str, Any]) -> dict[str, Any]:
        cmd = str(req.get("cmd", ""))
        if cmd == "status":
            return {"ok": True, "status": self.get_status()}
        if cmd == "get_browser_stream_target":
            with self._lock:
                st_url = self.active_stream_url
                if self.source == "alarm" and not st_url and self.current_station:
                    st_url = str(self.current_station.get("stream_url") or "")
                return {
                    "ok": True,
                    "playing": self.playing,
                    "source": self.source,
                    "stream_url": st_url,
                    "library_path": self.current_library_path,
                    "alarm_fallback_active": self.alarm_fallback_active,
                    "position_sec": self.media_position_sec,
                    "state_rev": self.state_rev,
                }
        if cmd == "wait_status":
            s_rev = int(req.get("since_rev", 0))
            t_sec = float(req.get("timeout_sec", 15.0))
            if bool(req.get("only_if_changed", False)) and s_rev > 0:
                wait_max = max(0.5, min(25.0, t_sec))
                with self._state_cond:
                    if self.state_rev == s_rev:
                        self._state_cond.wait(timeout=wait_max)
                    cur_rev = self.state_rev
                if cur_rev == s_rev:
                    return {"ok": True, "unchanged": True, "state_rev": cur_rev}
                return {"ok": True, "status": self.get_status()}
            return {
                "ok": True,
                "status": self.wait_status(
                    since_rev=s_rev,
                    timeout_sec=t_sec,
                ),
            }
        if cmd == "airplay_speaker_set":
            return self.update_airplay_speaker(
                speaker_id=str(req.get("speaker_id", "")),
                selected=req.get("selected"),
                volume=req.get("volume"),
                linked_room_id=req.get("linked_room_id"),
                linked_room_name=req.get("linked_room_name"),
            )
        if cmd == "bt_speakers_scan":
            discovered = self.backend.scan_bluetooth_speakers(int(req.get("duration_sec", 7)))
            return {"ok": True, "discovered": discovered}
        if cmd == "bt_speaker_pair":
            ok, msg_or_name = self.backend.pair_bluetooth_speaker(
                mac=str(req.get("mac", "")),
                name=str(req.get("name", "")),
                linked_room_id=str(req.get("linked_room_id", "")),
                linked_room_name=str(req.get("linked_room_name", "")),
            )
            self._invalidate_aux_cache()
            if ok:
                self._reconcile_live_output_engines()
                with self._lock:
                    self._bump_rev_locked()
                return {"ok": True, "speaker_name": msg_or_name, "status": self.get_status()}
            return {"ok": False, "error": msg_or_name, "status": self.get_status()}
        if cmd == "bt_speaker_remove":
            ok = self.backend.remove_bluetooth_speaker(str(req.get("speaker_id") or req.get("mac") or ""))
            self._invalidate_aux_cache()
            self._reconcile_live_output_engines()
            with self._lock:
                self._bump_rev_locked()
            return {"ok": ok, "status": self.get_status()}
        if cmd == "apply_room_preset":
            speakers_list = req.get("speakers")
            if not isinstance(speakers_list, list):
                return {"ok": False, "error": "Ugyldig rom-liste"}
            return self.apply_room_preset(speakers_list)
        if cmd == "airplay_speaker_pin":
            ok = self.airplay_sender.pair_speaker_pin(
                speaker_id=str(req.get("speaker_id", "")),
                pin=str(req.get("pin", "")),
            )
            return {"ok": ok, "airplay_speakers": self.list_all_speakers()}
        if cmd == "play_station":
            station = req.get("station")
            if not isinstance(station, dict):
                return {"ok": False, "error": "Ugyldig stasjonsobjekt"}
            return self.play_station(station)
        if cmd == "play_podcast":
            ep = req.get("episode")
            if not isinstance(ep, dict):
                return {"ok": False, "error": "Ugyldig episodeobjekt"}
            return self.play_podcast_episode(ep)
        if cmd == "play_library_track":
            tr = req.get("track")
            if not isinstance(tr, dict):
                return {"ok": False, "error": "Ugyldig sporobjekt"}
            return self.play_library_track(tr)
        if cmd == "seek_media":
            return self.seek_media(int(req.get("delta_sec", 0)))
        if cmd == "library_list":
            smb_st = self.get_music_smb_status()
            if smb_st.get("stale"):
                self._heal_stale_nas_mount_async("music")
            return {
                "ok": True,
                "tracks": self.airplay_sender.list_local_library(str(req.get("query", ""))),
                "smb_mount": smb_st,
            }
        if cmd == "library_delete":
            return self.delete_library_track(str(req.get("path") or ""))
        if cmd == "library_move":
            return self.move_library_track(
                str(req.get("path") or ""),
                str(req.get("target_storage") or ""),
            )
        if cmd == "library_rescan":
            self.trigger_media_scan(target="music", reason="manual")
            return {"ok": True, "media_scan": self.get_media_scan_status()}
        if cmd == "media_scan_status":
            return self.get_media_scan_status()
        if cmd == "media_scan_config":
            return self.set_media_scan_interval(str(req.get("interval_mode") or "daily"))
        if cmd == "media_scan_run":
            return self.trigger_media_scan(target=str(req.get("target") or "all"), reason="manual")
        if cmd == "music_smb_status":
            return {"ok": True, "smb_mount": self.get_music_smb_status()}
        if cmd == "music_smb_mount":
            cfg_in = req.get("config") if isinstance(req.get("config"), dict) else {}
            boot_conns = req.get("boot_connections") if isinstance(req.get("boot_connections"), list) else None
            res_m = self.mount_music_smb(cfg_in)
            if res_m.get("ok"):
                if boot_conns is not None:
                    self.save_music_smb_boot_cache(None, connections=boot_conns)
                else:
                    self.save_music_smb_boot_cache({**cfg_in, "enabled": True})
                self.bump_library_rev()
            return res_m
        if cmd == "music_smb_unmount":
            slot_id = str(req.get("slot_id") or "").strip().lower()
            boot_conns = req.get("boot_connections") if isinstance(req.get("boot_connections"), list) else None
            if boot_conns is not None:
                self.save_music_smb_boot_cache(None, connections=boot_conns)
            elif slot_id:
                self.save_music_smb_boot_cache(None, remove_slot_id=slot_id)
            else:
                self.save_music_smb_boot_cache(None)
            res_u = self.unmount_music_smb(slot_id)
            self.bump_library_rev()
            return res_u
        if cmd == "tv_list_videos":
            return {
                "ok": True,
                "videos": self.video.list_local_videos(),
                "tv": self.video.status(include_pin=bool(req.get("include_pin", False))),
            }
        if cmd == "tv_conference_get":
            return {
                "ok": True,
                "tv": self.video.status(include_pin=bool(req.get("include_pin", False))),
            }
        if cmd == "tv_conference_config":
            tv_st = self.video.configure_conference(
                mode=req.get("mode"),
                show_standby_hud=req.get("show_standby_hud"),
                ble_proximity=req.get("ble_proximity"),
                mice_enabled=req.get("mice_enabled"),
                room_name=req.get("room_name"),
                rotate_pin_now=bool(req.get("rotate_pin_now", False)),
                texts=req.get("texts") if isinstance(req.get("texts"), dict) else None,
                reset_texts=bool(req.get("reset_texts", False)),
                cast_url=req.get("cast_url"),
                cast_display_url=req.get("cast_display_url"),
                tv_ui_mode=req.get("tv_ui_mode"),
            )
            self._invalidate_aux_cache()
            with self._lock:
                self._bump_rev_locked()
            return {"ok": True, "tv": tv_st, "status": self.get_status()}
        if cmd == "tv_ui_mode_set":
            ok_ui, err_ui, tv_st = self.video.set_tv_ui_mode(str(req.get("tv_ui_mode") or "classic"))
            self._invalidate_aux_cache()
            with self._lock:
                self._bump_rev_locked()
            return {
                "ok": ok_ui,
                "error": err_ui,
                "tv": tv_st,
                "status": self.get_status(),
            }
        if cmd == "tv_remote_poll":
            try:
                since_seq = int(req.get("since_seq") or 0)
            except (TypeError, ValueError):
                since_seq = 0
            try:
                wait_sec = float(req.get("wait_sec") or 0.0)
            except (TypeError, ValueError):
                wait_sec = 0.0
            return self.poll_tv_remote_events(since_seq=since_seq, wait_sec=wait_sec)
        if cmd == "tv_remote_emit":
            allowed_keys = {
                "up", "down", "left", "right", "select", "back",
                "play", "pause", "play_pause", "stop", "next", "prev",
                "forward", "rewind", "channel_up", "channel_down",
                "volume_up", "volume_down", "mute", "eject",
                "f_red", "f_green", "f_yellow", "f_blue",
                "num_0", "num_1", "num_2", "num_3", "num_4",
                "num_5", "num_6", "num_7", "num_8", "num_9",
            }
            rk = str(req.get("key") or "").strip().lower()
            if rk not in allowed_keys:
                return {"ok": False, "error": "Ugyldig fjernkontrolltast."}
            if bool(req.get("ui_only", False)):
                seq = self._push_tv_remote_event(rk, source="virtual")
                return {"ok": True, "seq": seq}
            self._handle_cec_remote_key(rk)
            return {"ok": True, "seq": self._tv_remote_seq}
        if cmd == "tv_streaming_control":
            return self.control_tv_streaming(req)
        if cmd == "tv_rotate_pin":
            new_pin = self.video.rotate_pin(restart_uxplay=bool(req.get("restart_uxplay", True)))
            self._invalidate_aux_cache()
            with self._lock:
                self._bump_rev_locked()
            return {"ok": True, "pin_code": new_pin}
        if cmd == "tv_hotspot_config":
            ok_hs, err_hs, tv_st = self.video.configure_hotspot(
                enabled=req.get("enabled"),
                ssid=req.get("ssid"),
                password=req.get("password"),
                isolate_lan=req.get("isolate_lan"),
                regenerate_password=bool(req.get("regenerate_password", False)),
                security_type=req.get("security_type"),
            )
            self._invalidate_aux_cache()
            with self._lock:
                self._bump_rev_locked()
            return {
                "ok": ok_hs,
                "error": err_hs,
                "tv": tv_st,
                "status": self.get_status(),
            }
        if cmd == "tv_hotspot_qr":
            return {"ok": True, "svg": self.video.get_hotspot_qr_svg()}
        if cmd == "network_topology":
            return self.get_network_topology()
        if cmd == "tv_verify_pin":
            valid = self.video.verify_room_pin(str(req.get("pin", "")))
            return {"ok": True, "valid": valid}
        if cmd == "tv_check_access":
            acc = self.video.fast_access_state(str(req.get("cast_token", "")))
            with self._lock:
                cur_src = self.source
                is_play = self.playing
            return {
                "ok": True,
                "require_pin": acc["require_pin"],
                "uxplay_streaming": acc["uxplay_streaming"],
                "source": cur_src,
                "playing": is_play,
                "owns_cast": acc["owns_cast"],
            }
        if cmd == "tv_cast_qr":
            svg = self.video.get_cast_qr_svg(
                base_url=str(req.get("base_url", "")),
                include_pin=bool(req.get("include_pin", False)),
            )
            return {"ok": True, "svg": svg}
        if cmd == "tv_play_video":
            return self.play_tv_video(
                target=str(req.get("target", "")),
                title=str(req.get("title", "HDMI-video")),
                subtitle=str(req.get("subtitle", "Fullskjerms HDMI-video")),
                pin=str(req.get("pin", "")),
                admin_bypass=bool(req.get("admin_bypass", False)),
            )
        if cmd == "tv_control":
            return self.control_tv_playback(str(req.get("action", "")))
        if cmd == "tv_screencast_start":
            return self.start_tv_screencast(
                label=str(req.get("label", "PC / Nettleser Skjermdeling")),
                pin=str(req.get("pin", "")),
                admin_bypass=bool(req.get("admin_bypass", False)),
            )
        if cmd == "tv_webrtc_offer":
            return self.start_tv_webrtc(
                offer_sdp=str(req.get("sdp", "")),
                label=str(req.get("label", "PC / Nettleser Skjermdeling")),
                pin=str(req.get("pin", "")),
                admin_bypass=bool(req.get("admin_bypass", False)),
            )
        if cmd == "tv_receiver_set":
            ok = self.video.set_receiver_service(
                receiver=str(req.get("receiver", "")),
                enabled=bool(req.get("enabled", False)),
            )
            self._invalidate_aux_cache()
            with self._lock:
                self._bump_rev_locked()
            return {
                "ok": ok,
                "tv": self.video.status(include_pin=bool(req.get("include_pin", False))),
                "status": self.get_status(),
            }
        if cmd == "hw_test":
            report = run_hardware_diagnostics(
                is_simulator=bool(self.backend.is_simulator),
                owntone_available=self.airplay_sender.is_available(),
            )
            return {"ok": True, "hardware": report}
        if cmd == "update_status":
            return {"ok": True, "updater": self.updater.get_status(force_check=bool(req.get("force_check", False)))}
        if cmd == "update_start":
            return self.updater.start_upgrade()
        if cmd == "update_config":
            return {"ok": True, "updater": self.updater.set_auto_update(bool(req.get("auto_update_enabled", False)))}
        if cmd == "reload_tls":
            if self.backend.is_simulator:
                return {"ok": True, "reloaded": "simulator"}
            try:
                res = subprocess.run(
                    ["docker", "exec", "midio-nginx", "nginx", "-s", "reload"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=8,
                    text=True,
                    check=False,
                )
                return {"ok": res.returncode == 0, "detail": (res.stdout or res.stderr).strip()[:200]}
            except (OSError, subprocess.SubprocessError) as exc:
                return {"ok": False, "error": str(exc)[:200]}
        if cmd == "set_dsp":
            ok = self.backend.set_dsp_profile(str(req.get("profile", "flat")))
            with self._lock:
                self._bump_rev_locked()
            return {"ok": ok, "dsp": self.backend.get_dsp_status()}
        if cmd == "get_eq":
            out_k = req.get("output_key")
            return {"ok": True, "dsp": self.backend.get_dsp_status(output_key=(str(out_k) if out_k else None))}
        if cmd == "set_eq":
            dsp_st = self.backend.set_eq_config(
                output_key=(str(req["output_key"]) if req.get("output_key") else None),
                bands=(req["bands"] if isinstance(req.get("bands"), list) else None),
                preset=(str(req["preset"]) if req.get("preset") else None),
                loudness_enabled=(bool(req["loudness_enabled"]) if "loudness_enabled" in req and req["loudness_enabled"] is not None else None),
                reset=bool(req.get("reset", False)),
            )
            with self._lock:
                self._bump_rev_locked()
            return {"ok": True, "dsp": dsp_st, "status": self.get_status()}
        if cmd == "eq_export":
            return {"ok": True, "dsp_eq": self.backend.export_eq_profiles()}
        if cmd == "eq_import":
            raw_eq = req.get("dsp_eq")
            if not isinstance(raw_eq, dict):
                return {"ok": False, "error": "Ugyldig EQ-data"}
            dsp_st = self.backend.import_eq_profiles(raw_eq)
            with self._lock:
                self._bump_rev_locked()
            return {"ok": True, "dsp": dsp_st}
        if cmd == "tv_widgets_get":
            return {
                "ok": True,
                "widgets": self.video.tv_widgets.status(
                    include_locations=True,
                    refresh_network=bool(req.get("refresh", True)),
                ),
            }
        if cmd == "tv_weather_search":
            return {
                "ok": True,
                "results": self.video.tv_widgets.search_weather_locations(
                    str(req.get("query") or ""),
                    limit=int(req.get("limit") or 12),
                ),
            }
        if cmd == "tv_widgets_config":
            cfg_in = req.get("config")
            if not isinstance(cfg_in, dict):
                return {"ok": False, "error": "Ugyldig widget-konfigurasjon"}
            try:
                self.video.tv_widgets.configure(cfg_in)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            with self.video._lock:
                self.video._last_hud_signature = ""
            self._invalidate_aux_cache()
            with self._lock:
                self._bump_rev_locked()
            self.video._refresh_standby_hud_if_idle(force=True)
            return {
                "ok": True,
                "widgets": self.video.tv_widgets.status(include_locations=True, refresh_network=True),
            }
        if cmd == "tv_photo_upload":
            temp_fn = str(req.get("temp_filename") or "").strip()
            orig_name = str(req.get("original_name") or "photo")[:80]
            if not re.match(r"^upload_[0-9a-f]{16,32}\.bin$", temp_fn):
                return {"ok": False, "error": "Ugyldig midlertidig bildefil."}
            staging_path = (self.run_dir / temp_fn).resolve()
            if staging_path.parent != self.run_dir.resolve() or not staging_path.is_file():
                return {"ok": False, "error": "Fant ikke opplastet bildefil."}
            try:
                raw_bytes = staging_path.read_bytes()
            except OSError as exc:
                return {"ok": False, "error": str(exc)}
            finally:
                try:
                    staging_path.unlink()
                except OSError:
                    pass
            try:
                item = self.video.tv_widgets.add_uploaded_photo(raw_bytes, original_name=orig_name)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            with self.video._lock:
                self.video._last_hud_signature = ""
            self._invalidate_aux_cache()
            with self._lock:
                self._bump_rev_locked()
            self.video._refresh_standby_hud_if_idle(force=True)
            return {
                "ok": True,
                "photo": item,
                "widgets": self.video.tv_widgets.status(include_locations=True, refresh_network=False),
            }
        if cmd == "tv_photo_delete":
            ok_del = self.video.tv_widgets.delete_uploaded_photo(str(req.get("filename") or ""))
            with self.video._lock:
                self.video._last_hud_signature = ""
            self._invalidate_aux_cache()
            with self._lock:
                self._bump_rev_locked()
            self.video._refresh_standby_hud_if_idle(force=True)
            return {
                "ok": ok_del,
                "widgets": self.video.tv_widgets.status(include_locations=True, refresh_network=False),
            }
        if cmd == "tv_photo_thumb":
            b64 = self.video.tv_widgets.get_uploaded_photo_thumb_b64(str(req.get("filename") or ""))
            return {"ok": bool(b64), "thumb_b64": b64}
        if cmd == "device_identity_get":
            return {"ok": True, "identity": self.get_device_identity()}
        if cmd == "device_rename":
            return self.rename_device(
                hostname=str(req.get("hostname") or ""),
                display_name=str(req.get("display_name") or ""),
            )
        if cmd == "fleet_discover":
            return {
                "ok": True,
                "peers": self.discover_lan_midio_peers(force=bool(req.get("force", False))),
                "identity": self.get_device_identity(),
            }
        if cmd == "fleet_sync_group":
            p_names = req.get("peer_names") if isinstance(req.get("peer_names"), list) else None
            g_vol = req.get("group_volume")
            return self.fleet_sync_group(
                peer_names=p_names,
                enable=bool(req.get("enable", True)),
                group_volume=(int(g_vol) if g_vol is not None else None),
            )
        if cmd == "get_audio_viz":
            with self._lock:
                playing_now = bool(self.playing)
            cap_sink = self._resolve_audio_meter_target_sink() if playing_now else ""
            np_viz_cur = self.video.tv_widgets.get_now_playing_viz()
            self.audio_meter.set_playback_state(
                playing_now,
                tv_viz_active=(playing_now and np_viz_cur in {"vu", "spectrum", "spectrum3d"}),
                capture_target=cap_sink,
            )
            return {"ok": True, "viz": self.audio_meter.get_snapshot(mark_subscriber=True)}
        if cmd == "set_tv_viz":
            return self.set_tv_now_playing_viz(str(req.get("mode") or "cover"))
        if cmd == "trueroom_start":
            out_k = str(req.get("output_key") or "").strip() or None
            return self.start_trueroom_calibration(output_key=out_k)
        if cmd == "trueroom_finish":
            c_bands = req.get("correction_bands") if isinstance(req.get("correction_bands"), list) else None
            out_k = str(req.get("output_key") or "").strip() or None
            return self.finish_trueroom_calibration(
                apply=bool(req.get("apply", False)),
                output_key=out_k,
                correction_bands=c_bands,
            )
        if cmd == "linein_status":
            return {"ok": True, "line_in": self.line_in.status()}
        if cmd == "linein_config":
            cfg_in = req.get("config") if isinstance(req.get("config"), dict) else req
            return {"ok": True, "line_in": self.line_in.configure(cfg_in)}
        if cmd == "linein_start":
            presets_in = req.get("preset_speakers") if isinstance(req.get("preset_speakers"), list) else None
            return self.start_line_in(preset_speakers=presets_in)
        if cmd == "linein_simulate":
            return {"ok": True, "line_in": self.line_in.simulate_needle_drop(float(req.get("duration_sec", 18.0))), "status": self.get_status()}
        if cmd == "vinyl_id_status":
            return {"ok": True, "vinyl_id": self.vinyl_id.status()}
        if cmd == "vinyl_id_config":
            cfg_in = req.get("config") if isinstance(req.get("config"), dict) else req
            return {"ok": True, "vinyl_id": self.vinyl_id.configure(cfg_in)}
        if cmd == "vinyl_id_identify":
            return {"ok": True, "vinyl_id": self.vinyl_id.trigger_manual_identify(), "status": self.get_status()}
        if cmd == "vinyl_id_simulate":
            return {
                "ok": True,
                "vinyl_id": self.vinyl_id.simulate_match(
                    artist=str(req.get("artist") or "Miles Davis"),
                    title=str(req.get("title") or "So What"),
                    album=str(req.get("album") or "Kind of Blue"),
                ),
                "status": self.get_status(),
            }
        if cmd == "set_crossover":
            cfg_in = req.get("config") if isinstance(req.get("config"), dict) else req
            dsp_st = self.backend.set_crossover_config(cfg_in)
            with self._lock:
                self._bump_rev_locked()
            return {"ok": True, "dsp": dsp_st, "status": self.get_status()}
        if cmd == "lyrics_lookup":
            with self._lock:
                a_cur = str(req.get("artist") if req.get("artist") is not None else self.track_artist)
                t_cur = str(req.get("title") if req.get("title") is not None else self.track_title)
                al_cur = str(req.get("album") if req.get("album") is not None else self.track_album)
                dur_cur = int(req.get("duration_sec") if req.get("duration_sec") is not None else self.media_duration_sec)
                src_cur = str(req.get("source") or self.source)
                lib_cur = self.current_library_path
                el_cur = self._current_lyrics_elapsed_sec_locked()
                off_cur = float(self.lyrics_offset_sec)
            lyr = SHARED_LYRICS_CACHE.lookup(
                artist=a_cur,
                title=t_cur,
                album=al_cur,
                duration_sec=dur_cur,
                source=src_cur,
                library_path=lib_cur,
                non_blocking=False,
            )
            return {
                "ok": True,
                "lyrics": lyr,
                "track_elapsed_sec": el_cur,
                "lyrics_offset_sec": round(off_cur, 2),
            }
        if cmd == "lyrics_offset":
            try:
                off = max(-60.0, min(60.0, float(req.get("offset_sec", 0.0))))
            except (TypeError, ValueError):
                off = 0.0
            with self._lock:
                self.lyrics_offset_sec = round(off, 2)
                self._bump_rev_locked()
            return {"ok": True, "lyrics_offset_sec": self.lyrics_offset_sec}
        if cmd == "play_nas_track":
            tr_in = req.get("track") if isinstance(req.get("track"), dict) else {}
            q_rest = req.get("queue_rest") if isinstance(req.get("queue_rest"), list) else None
            return self.play_nas_track(tr_in, queue_rest=q_rest)
        if cmd == "jukebox_status":
            return {"ok": True, "jukebox": self.jukebox_status(include_pin=bool(req.get("include_pin", True)))}
        if cmd == "jukebox_config":
            cfg_in = req.get("config") if isinstance(req.get("config"), dict) else req
            return self.jukebox_configure(cfg_in)
        if cmd == "queue_add":
            item_in = req.get("item") if isinstance(req.get("item"), dict) else {}
            return self.queue_add(
                item_in,
                guest_token=str(req.get("guest_token") or ""),
                guest_name=str(req.get("guest_name") or ""),
            )
        if cmd == "queue_vote":
            return self.queue_vote(
                item_id=str(req.get("item_id") or ""),
                guest_token=str(req.get("guest_token") or ""),
            )
        if cmd == "queue_remove":
            return self.queue_remove(str(req.get("item_id") or ""))
        if cmd == "queue_clear":
            return self.queue_clear()
        if cmd == "queue_next":
            return self.queue_play_next()
        if cmd == "cd_status":
            return {"ok": True, "usb_cd": self.usb_cd.status()}
        if cmd == "cd_rescan":
            with self._lock:
                was_cd = self.source == "cd" and self.playing
            if was_cd:
                self.stop_all()
            st_cd = self.usb_cd.rescan_now()
            with self._lock:
                self._bump_rev_locked()
            return {"ok": True, "usb_cd": st_cd, "status": self.get_status()}
        if cmd == "cd_config":
            cfg_in = req.get("config") if isinstance(req.get("config"), dict) else req
            return {"ok": True, "usb_cd": self.usb_cd.configure(cfg_in)}
        if cmd == "cd_play":
            return self.play_cd_disc(
                track_num=max(1, int(req.get("track_num") or 1)),
                populate_queue=bool(req.get("populate_queue", True)),
                start_offset_sec=max(0.0, float(req.get("start_offset_sec") or 0.0)),
                resume=bool(req.get("resume", False)),
            )
        if cmd == "cd_mode":
            st_cd = self.usb_cd.set_play_modes(
                shuffle=(bool(req["shuffle"]) if "shuffle" in req and req["shuffle"] is not None else None),
                repeat=(str(req["repeat"]) if "repeat" in req and req["repeat"] is not None else None),
            )
            with self._lock:
                self._bump_rev_locked()
            return {"ok": True, "usb_cd": st_cd, "status": self.get_status()}
        if cmd == "track_history_get":
            return {"ok": True, "history": self.get_track_history(limit=int(req.get("limit") or 100))}
        if cmd == "track_history_clear":
            return self.clear_track_history()
        if cmd == "fleet_apply_peer_meta":
            return self.apply_fleet_peer_metadata(req)
        if cmd == "intercom_announce":
            return self.play_intercom_announcement(
                message=str(req.get("message") or ""),
                preset=str(req.get("preset") or "chime"),
                audio_b64=str(req.get("audio_b64") or ""),
                also_peers=bool(req.get("also_peers", False)),
                announce_volume=int(req.get("announce_volume") or 70),
            )
        if cmd == "tv_night_dim":
            raw_m = str(req.get("mode") or "cycle").strip().lower()
            cur_m = str(self.video.tv_widgets._cfg.get("night_dim_mode") or "auto")
            if raw_m == "cycle":
                order = ["off", "auto", "on"]
                next_m = order[(order.index(cur_m) + 1) % len(order)] if cur_m in order else "auto"
            elif raw_m in {"off", "auto", "on"}:
                next_m = raw_m
            else:
                next_m = "auto"
            cfg_out = self.video.tv_widgets.configure({"night_dim_mode": next_m})
            self.video._refresh_standby_hud_if_idle(force=True)
            with self._lock:
                self._bump_rev_locked()
            return {"ok": True, "night_dim_mode": next_m, "widgets": cfg_out, "status": self.get_status()}
        if cmd == "cd_rip":
            req_storage = "nas" if str(req.get("storage") or "local").strip().lower() == "nas" else "local"
            if req_storage == "nas":
                smb_st = self.get_music_smb_status()
                if not smb_st.get("mounted"):
                    return {
                        "ok": False,
                        "error": "NAS-musikkmappe er ikke tilkoblet. Koble til delt mappe under Innstillinger → Lagring først.",
                        "usb_cd": self.usb_cd.status(),
                    }
                writable_cd_nas = self._resolve_writable_music_smb_dir()
                if not smb_st.get("writable") or not writable_cd_nas:
                    return {
                        "ok": False,
                        "error": "NAS-musikkmappen er skrivebeskyttet på nettverksserveren.",
                        "usb_cd": self.usb_cd.status(),
                    }
            else:
                writable_cd_nas = None
            ok_rip, msg_rip = self.usb_cd.start_rip_to_flac(
                storage=req_storage,
                target_root=(writable_cd_nas or self._music_smb_root) if req_storage == "nas" else self.usb_cd.library_root,
            )
            return {"ok": ok_rip, "message": msg_rip, "error": "" if ok_rip else msg_rip, "usb_cd": self.usb_cd.status()}
        if cmd == "cd_cancel_rip":
            return {"ok": True, "usb_cd": self.usb_cd.cancel_rip()}
        if cmd == "cd_eject":
            with self._lock:
                was_cd = self.source == "cd" and self.playing
            if was_cd:
                self.stop_all()
            ok_ej = self.usb_cd.eject_disc()
            return {"ok": ok_ej, "usb_cd": self.usb_cd.status(), "status": self.get_status()}
        if cmd == "cd_simulate":
            return {"ok": True, "usb_cd": self.usb_cd.simulate_insert_disc(), "status": self.get_status()}
        if cmd == "rtlsdr_status":
            return {"ok": True, "rtlsdr": self.rtlsdr.status()}
        if cmd == "rtlsdr_config":
            cfg_in = req.get("config") if isinstance(req.get("config"), dict) else req
            return {"ok": True, "rtlsdr": self.rtlsdr.configure(cfg_in)}
        if cmd == "rtlsdr_play_fm":
            return self.play_rtlsdr_fm(
                mhz=float(req.get("mhz") or 91.8),
                label=str(req.get("label") or ""),
            )
        if cmd == "rtlsdr_play_dab":
            return self.play_rtlsdr_dab(
                block=str(req.get("block") or "12D"),
                sid=str(req.get("sid") or ""),
                label=str(req.get("label") or ""),
            )
        if cmd == "rtlsdr_scan_dab":
            blks = req.get("blocks") if isinstance(req.get("blocks"), list) else None
            return {"ok": True, "rtlsdr": self.rtlsdr.scan_dab_channels(blocks=blks)}
        if cmd == "squeezelite_status":
            return {"ok": True, "squeezelite": self.squeezelite.status()}
        if cmd == "squeezelite_config":
            cfg_in = req.get("config") if isinstance(req.get("config"), dict) else req
            try:
                return {"ok": True, "squeezelite": self.squeezelite.configure(cfg_in)}
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
        if cmd == "mqtt_status":
            return {"ok": True, "mqtt": self.mqtt.status()}
        if cmd == "mqtt_config":
            cfg_in = req.get("config") if isinstance(req.get("config"), dict) else req
            try:
                return {"ok": True, "mqtt": self.mqtt.configure(cfg_in)}
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
        if cmd == "mqtt_discover":
            own_ip = "" if self.backend.is_simulator else detect_primary_lan_ipv4()
            return {"ok": True, "devices": discover_lan_homeassistant_and_mqtt(own_lan_ip=own_ip)}
        if cmd == "mqtt_test":
            cfg_in = req.get("config") if isinstance(req.get("config"), dict) else req
            return {"ok": True, "test": self.mqtt.test_connection(cfg_in)}
        if cmd == "mqtt_republish":
            return {"ok": True, **self.mqtt.republish_now(self.get_status())}
        if cmd == "set_audio_sync":
            if not self.backend.is_simulator:
                self._active_engine_targets()
            cfg = self.backend.set_audio_sync_config(
                airplay_delay_ms=req.get("airplay_delay_ms"),
                airplay_trim_ms=req.get("airplay_trim_ms"),
                bt_latency_ms=req.get("bt_latency_ms"),
                hdmi_latency_ms=req.get("hdmi_latency_ms"),
                reset=bool(req.get("reset", False)),
            )
            # Sikre at OwnTone sin lokale synk-FIFO bruker forventet lead-offset dersom Master-synk er aktiv
            if cfg.get("mode") == "owntone_master" and self.airplay_sender.is_available():
                with self._lock:
                    is_muted = bool(self.muted)
                self.airplay_sender.set_local_sync_output(
                    selected=True,
                    volume=(0 if is_muted else 100),
                    offset_ms=int(cfg.get("owntone_offset_ms", -900)),
                )
            with self._lock:
                self._bump_rev_locked()
            return {"ok": True, "audio_sync": cfg, "status": self.get_status()}
        if cmd == "sync_cal_start":
            return self.start_audio_sync_calibration(
                target=str(req.get("target") or "auto"),
                delay_ms=req.get("delay_ms"),
            )
        if cmd == "sync_cal_step":
            return self.step_audio_sync_calibration(
                delay_ms=req.get("delay_ms"),
            )
        if cmd == "sync_cal_finish":
            return self.finish_audio_sync_calibration(
                apply=bool(req.get("apply", False)),
                measured_delay_ms=req.get("measured_delay_ms"),
            )
        if cmd == "cec_control":
            cfg_changed = False
            if "auto_wake" in req and req["auto_wake"] is not None:
                self.backend.cec_auto_wake = bool(req["auto_wake"])
                cfg_changed = True
            rem_en = req.get("remote_enabled") if "remote_enabled" in req else None
            vol_sy = req.get("volume_sync") if "volume_sync" in req else None
            if rem_en is not None or vol_sy is not None:
                self.cec_remote.configure(
                    enabled=(bool(rem_en) if rem_en is not None else None),
                    volume_sync=(bool(vol_sy) if vol_sy is not None else None),
                )
                cfg_changed = True
            if cfg_changed:
                self._save_cec_config()
            action = str(req.get("action", ""))
            ok = True
            if action in {"wake", "claim"}:
                ok = self.cec_remote.claim_active_source(wake_tv=(action == "wake"))
                if not ok:
                    ok = self.backend.cec_power(True)
            elif action == "standby":
                ok = self.cec_remote.standby_tv() or self.backend.cec_power(False)
            elif action == "simulate_key":
                ok = self.cec_remote.simulate_key(str(req.get("key") or ""))
            with self._lock:
                self._bump_rev_locked()
            return {"ok": ok, "cec": {**self.backend.get_cec_status(), **self.cec_remote.status()}}
        if cmd == "configure_knob":
            cfg = req.get("config")
            if not isinstance(cfg, dict):
                return {"ok": False, "error": "Ugyldig kontrollkonfigurasjon"}
            try:
                st = self.hw_controls.configure(cfg)
                return {"ok": True, "hardware_knob": st}
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
        if cmd == "stop":
            return self.stop_all()
        if cmd == "set_volume":
            return self.set_volume(req.get("volume"), req.get("muted"))
        if cmd == "set_sleep_timer":
            return self.set_sleep_timer(int(req.get("minutes", 0)), str(req.get("mode") or "minutes"))
        if cmd == "audiobooks_list":
            books = self.audiobooks.list_books(
                query=str(req.get("query") or ""),
                force_rescan=bool(req.get("force_rescan", False)),
            )
            return {
                "ok": True,
                "books": books,
                "scan": self.audiobooks.get_scan_status(),
                "nas_mount": self.audiobooks.get_nas_mount_status(),
            }
        if cmd == "audiobook_get":
            b = self.audiobooks.get_book(str(req.get("book_uid") or ""))
            if not b:
                return {"ok": False, "error": "Fant ikke lydboken."}
            return {"ok": True, "book": b}
        if cmd == "audiobook_transcode_aac":
            return self.audiobooks.ensure_aac_compat_file(
                str(req.get("book_uid") or ""),
                int(req.get("file_index") or 0),
            )
        if cmd == "audiobook_play":
            return self.play_audiobook(
                book_uid=str(req.get("book_uid") or ""),
                start_sec=max(0, int(req.get("start_sec") or 0)),
                speed=float(req.get("speed") or 1.0),
                profile_id=int(req.get("profile_id") or 1),
                profile_slug=str(req.get("profile_slug") or "felles"),
                profile_name=str(req.get("profile_name") or "Felles"),
            )
        if cmd == "audiobook_seek":
            return self.seek_audiobook_absolute(max(0, int(req.get("position_sec") or 0)))
        if cmd == "audiobook_chapter":
            ch_idx = req.get("chapter_index")
            return self.step_audiobook_chapter(
                delta=int(req.get("delta") or 0),
                chapter_index=(int(ch_idx) if ch_idx is not None else None),
            )
        if cmd == "audiobook_speed":
            return self.set_audiobook_speed(float(req.get("speed") or 1.0))
        if cmd == "audiobook_ack_stopped":
            with self._lock:
                self.last_stopped_audiobook = None
            return {"ok": True}
        if cmd == "audiobook_update_meta":
            cov_b64 = str(req.get("cover_b64") or "").strip()
            cov_bytes = None
            if cov_b64:
                try:
                    cov_bytes = base64.b64decode(cov_b64, validate=True)
                except Exception:
                    cov_bytes = None
            updated = self.audiobooks.save_book_override_metadata(
                str(req.get("book_uid") or ""),
                title=req.get("title"),
                author=req.get("author"),
                narrator=req.get("narrator"),
                description=req.get("description"),
                cover_bytes=cov_bytes,
            )
            if not updated:
                return {"ok": False, "error": "Fant ikke lydboken å oppdatere."}
            return {"ok": True, "book": updated}
        if cmd == "audiobook_nas_status":
            return {"ok": True, "nas_mount": self.audiobooks.get_nas_mount_status()}
        if cmd == "audiobook_nas_mount":
            cfg_in = req.get("config") if isinstance(req.get("config"), dict) else {}
            boot_conns = req.get("boot_connections") if isinstance(req.get("boot_connections"), list) else None
            res_m = self.audiobooks.mount_nas_share(cfg_in)
            if res_m.get("ok"):
                if boot_conns is not None:
                    self.save_audiobook_nas_boot_cache(None, connections=boot_conns)
                else:
                    self.save_audiobook_nas_boot_cache({**cfg_in, "enabled": True})
                self.bump_library_rev()
            return res_m
        if cmd == "audiobook_nas_unmount":
            slot_id = str(req.get("slot_id") or "").strip().lower()
            boot_conns = req.get("boot_connections") if isinstance(req.get("boot_connections"), list) else None
            if boot_conns is not None:
                self.save_audiobook_nas_boot_cache(None, connections=boot_conns)
            elif slot_id:
                self.save_audiobook_nas_boot_cache(None, remove_slot_id=slot_id)
            else:
                self.save_audiobook_nas_boot_cache(None)
            res_u = self.audiobooks.unmount_nas_share(slot_id)
            self.bump_library_rev()
            return res_u
        if cmd == "audiobook_cd_rip_status":
            return {"ok": True, "cd_rip": self.audiobooks.get_cd_rip_status()}
        if cmd == "audiobook_cd_rip_start":
            if self.playing and self.source == "cd":
                self.stop_all()
            meta_in = req.get("meta") if isinstance(req.get("meta"), dict) else {}
            return self.audiobooks.start_cd_disc_rip(
                usb_cd=self.usb_cd,
                meta=meta_in,
                on_done_cb=self._on_cd_state_changed,
            )
        if cmd == "audiobook_cd_rip_finalize":
            meta_in = req.get("meta") if isinstance(req.get("meta"), dict) else {}
            return self.audiobooks.finalize_cd_m4b(meta=meta_in)
        if cmd == "audiobook_cd_rip_cancel":
            return {"ok": True, "cd_rip": self.audiobooks.cancel_cd_rip()}
        if cmd == "movies_catalog":
            if req.get("force_rescan"):
                if self.backend.is_simulator:
                    self.movies.scan_now(reason="manual", blocking=True)
                else:
                    self.movies.start_background_scan(force=True, reason="manual")
            snap = self.movies.get_catalog_snapshot(profile_slug=str(req.get("profile_slug") or "felles"))
            if isinstance(snap.get("nas_mount"), dict) and snap["nas_mount"].get("stale"):
                self._heal_stale_nas_mount_async("movies")
            with self._lock:
                snap["tv_movie"] = dict(self._active_tv_movie) if isinstance(self._active_tv_movie, dict) else None
                snap["tv_streaming"] = dict(self._active_tv_streaming) if isinstance(self._active_tv_streaming, dict) else None
                snap["library_rev"] = self.library_rev
            return snap
        if cmd == "movies_rescan":
            ms = self.trigger_media_scan(target="movies", reason="manual")
            return {"ok": True, "started": True, "scan": ms.get("movies", self.movies.get_scan_status()), "media_scan": ms}
        if cmd == "movies_get_one":
            mov = self.movies.get_movie(str(req.get("movie_uid") or ""))
            if not mov:
                return {"ok": False, "error": "Fant ikke filmen."}
            pub = {k: v for k, v in mov.items() if k != "path"}
            pub["subtitle_tracks"] = [{sk: sv for sk, sv in s.items() if sk != "path"} for s in (mov.get("subtitle_tracks") or [])]
            return {"ok": True, "movie": pub}
        if cmd == "movies_subtitle_vtt":
            vtt = self.movies.extract_subtitle_vtt(
                str(req.get("movie_uid") or ""),
                str(req.get("sub_key") or ""),
                float(req.get("start_sec") or 0.0),
            )
            if vtt is None:
                return {"ok": False, "error": "Fant ikke undertekstsporet."}
            return {"ok": True, "vtt": vtt}
        if cmd == "movies_save_progress":
            return self.movies.save_progress(
                profile_slug=str(req.get("profile_slug") or "felles"),
                movie_uid=str(req.get("movie_uid") or ""),
                position_sec=float(req.get("position_sec") or 0.0),
                duration_sec=float(req.get("duration_sec") or 0.0),
                audio_idx=req.get("audio_idx"),
                sub_key=req.get("sub_key"),
            )
        if cmd == "movies_update_config":
            cfg_in = req.get("config") if isinstance(req.get("config"), dict) else req
            saved_cfg = self.movies.update_config(cfg_in)
            paused_now = False
            has_tv_mov = False
            with self._lock:
                if isinstance(self._active_tv_movie, dict):
                    has_tv_mov = True
                    if "cinema_lights_enabled" in cfg_in:
                        self._active_tv_movie["cinema_lights"] = bool(saved_cfg.get("cinema_lights_enabled"))
                    if "cinema_fx_enabled" in cfg_in:
                        self._active_tv_movie["cinema_fx"] = bool(saved_cfg.get("cinema_fx_enabled"))
                    paused_now = bool(self._active_tv_movie.get("paused", False))
                    self._bump_rev_locked()
            if has_tv_mov:
                self._apply_tv_movie_cinema_lights(paused=paused_now)
            return {"ok": True, "config": saved_cfg}
        if cmd == "movies_prepare_browser_stream":
            b_kind = str(req.get("kind") or "").strip().lower()
            should_stop = False
            with self._lock:
                if self.playing:
                    if self.source != "video":
                        should_stop = True
                    elif (
                        b_kind == "dvd"
                        and isinstance(self._active_tv_movie, dict)
                        and self._active_tv_movie.get("kind") == "dvd"
                    ):
                        should_stop = True
            if should_stop or bool(self.atmosphere.soundscape.status().get("active")):
                self.stop_all()
            return {"ok": True}
        if cmd == "movies_hls_playlist":
            b_kind = str(req.get("kind") or "").strip().lower()
            should_stop = False
            with self._lock:
                if self.playing:
                    if self.source != "video":
                        should_stop = True
                    elif (
                        b_kind == "dvd"
                        and isinstance(self._active_tv_movie, dict)
                        and self._active_tv_movie.get("kind") == "dvd"
                    ):
                        should_stop = True
            if should_stop or bool(self.atmosphere.soundscape.status().get("active")):
                self.stop_all()
            return self.movies.ensure_hls_playlist(req)
        if cmd == "movies_hls_touch":
            ok_t = self.movies.touch_hls_segment(str(req.get("sid") or ""), str(req.get("seg_name") or ""))
            return {"ok": ok_t}
        if cmd == "movies_hls_stop":
            self.movies.stop_hls_session(str(req.get("sid") or ""))
            return {"ok": True}
        if cmd == "movies_fx_pulse":
            fx_snap = self.atmosphere.trigger_cinema_fx_impulse(
                fx_kind=str(req.get("fx_kind") or "explosion"),
                strength=float(req.get("strength") or 0.85),
                color_hex=str(req.get("color_hex") or ""),
            )
            return {"ok": True, "fx": fx_snap}
        if cmd == "movies_play_tv":
            return self.play_movie_or_dvd_on_tv(req)
        if cmd == "movies_control_tv":
            return self.control_tv_movie(req)
        if cmd == "movie_nas_status":
            return {"ok": True, "nas_mount": self.movies.get_nas_mount_status()}
        if cmd == "nas_browse":
            cfg_in = req.get("config") if isinstance(req.get("config"), dict) else req
            return self.browse_nas_directory(cfg_in)
        if cmd == "movie_nas_mount":
            cfg_in = req.get("config") if isinstance(req.get("config"), dict) else {}
            boot_conns = req.get("boot_connections") if isinstance(req.get("boot_connections"), list) else None
            res_m = self.movies.mount_nas_share(cfg_in)
            if res_m.get("ok"):
                if boot_conns is not None:
                    self.save_movie_nas_boot_cache(None, connections=boot_conns)
                else:
                    self.save_movie_nas_boot_cache({**cfg_in, "enabled": True})
                self.bump_library_rev()
            return res_m
        if cmd == "movie_nas_unmount":
            slot_id = str(req.get("slot_id") or "").strip().lower()
            boot_conns = req.get("boot_connections") if isinstance(req.get("boot_connections"), list) else None
            if boot_conns is not None:
                self.save_movie_nas_boot_cache(None, connections=boot_conns)
            elif slot_id:
                self.save_movie_nas_boot_cache(None, remove_slot_id=slot_id)
            else:
                self.save_movie_nas_boot_cache(None)
            res_u = self.movies.unmount_nas_share(slot_id)
            self.bump_library_rev()
            return res_u
        if cmd == "dvd_status":
            return {"ok": True, "dvd": self.movies.get_dvd_status(), "dvd_rip": self.movies.get_dvd_rip_status()}
        if cmd == "dvd_eject":
            if self.source == "video" and isinstance(self._active_tv_movie, dict) and self._active_tv_movie.get("kind") == "dvd":
                self.stop_all()
            return self.movies.eject_dvd()
        if cmd == "movies_delete":
            m_uid = str(req.get("movie_uid") or "").strip()
            with self._lock:
                is_cur_tv = (
                    self.source == "video"
                    and isinstance(self._active_tv_movie, dict)
                    and self._active_tv_movie.get("movie_uid") == m_uid
                )
            if is_cur_tv:
                self.stop_all()
            res_del = self.movies.delete_movie(m_uid)
            if res_del.get("ok"):
                self.bump_library_rev()
            return res_del
        if cmd == "movies_move":
            m_uid = str(req.get("movie_uid") or "").strip()
            with self._lock:
                is_cur_tv = (
                    self.source == "video"
                    and isinstance(self._active_tv_movie, dict)
                    and self._active_tv_movie.get("movie_uid") == m_uid
                )
            if is_cur_tv:
                self.stop_all()
            res_mv = self.movies.move_movie(m_uid, str(req.get("target_storage") or ""))
            if res_mv.get("ok"):
                self.bump_library_rev()
            return res_mv
        if cmd == "dvd_rip_start":
            if self.source == "video" and isinstance(self._active_tv_movie, dict) and self._active_tv_movie.get("kind") == "dvd":
                self.stop_all()
            return self.movies.start_dvd_rip(
                title_num=req.get("title_num"),
                rip_mode=str(req.get("rip_mode") or "main"),
                storage=str(req.get("storage") or "local"),
                custom_title=str(req.get("custom_title") or ""),
            )
        if cmd == "dvd_rip_cancel":
            return self.movies.cancel_dvd_rip()
        if cmd == "dvd_rip_status":
            return {"ok": True, "dvd_rip": self.movies.get_dvd_rip_status()}
        if cmd == "select_output":
            sink_id = str(req.get("sink_id", ""))
            ok = self.backend.select_audio_output(sink_id)
            self._invalidate_aux_cache()
            return {"ok": ok, "audio_outputs": self.backend.list_audio_outputs()}
        if cmd == "bt_pair_start":
            self._invalidate_aux_cache()
            return {"ok": True, "bluetooth": self.backend.start_bluetooth_pairing(int(req.get("duration_sec", 120)))}
        if cmd == "bt_pair_stop":
            self._invalidate_aux_cache()
            return {"ok": True, "bluetooth": self.backend.stop_bluetooth_pairing()}
        if cmd == "bt_remove":
            ok = self.backend.remove_bluetooth_device(str(req.get("mac", "")))
            self._invalidate_aux_cache()
            return {"ok": ok, "bluetooth": self.backend.bluetooth_status()}
        if cmd == "sync_catalog":
            return self.sync_catalog(
                req.get("stations") or [],
                req.get("alarms") or [],
                req.get("room_presets"),
            )
        if cmd == "test_alarm":
            alarm = req.get("alarm")
            if not isinstance(alarm, dict):
                return {"ok": False, "error": "Ugyldig alarmdata"}
            return self.trigger_alarm(alarm, force_fallback=bool(req.get("force_fallback", False)))
        if cmd == "external_event":
            return self.handle_external_event(
                source=str(req.get("source", "")),
                event=str(req.get("event", "start")),
                title=str(req.get("title", ""))[:200],
                artist=str(req.get("artist", ""))[:200],
                album=str(req.get("album", ""))[:200],
            )
        if cmd == "resolve_lan_host":
            raw_host = str(req.get("host") or "").strip().lower().rstrip(".")
            if not re.match(r"^[a-z0-9][a-z0-9.-]{0,120}[a-z0-9]$", raw_host) or raw_host in {"localhost", "ip6-localhost"}:
                return {"ok": False, "error": "Ugyldig vertsnavn"}
            resolved_ip = ""
            if raw_host.endswith(".local") and shutil.which("avahi-resolve-host-name"):
                try:
                    av = subprocess.run(
                        ["avahi-resolve-host-name", "-4", raw_host],
                        capture_output=True,
                        text=True,
                        timeout=2.5,
                        check=False,
                    )
                    parts = (av.stdout or "").strip().split()
                    if len(parts) >= 2:
                        resolved_ip = parts[1].strip()
                except Exception:
                    pass
            if not resolved_ip:
                try:
                    infos = socket.getaddrinfo(raw_host, None, socket.AF_INET, socket.SOCK_STREAM)
                    if infos:
                        resolved_ip = str(infos[0][4][0])
                except OSError:
                    pass
            if not resolved_ip:
                return {"ok": False, "error": f"Fant ikke '{raw_host}' på nettverket"}
            try:
                ip_obj = ipaddress.ip_address(resolved_ip)
                if ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_multicast or str(ip_obj).startswith("169.254."):
                    return {"ok": False, "error": "Blokkert nettverksadresse"}
            except ValueError:
                return {"ok": False, "error": "Ugyldig IP-svar"}
            return {"ok": True, "host": raw_host, "ip": str(ip_obj)}
        if cmd == "vinyl_rip_status":
            return {"ok": True, "vinyl_studio": self.vinyl_ripper.status()}
        if cmd == "vinyl_rip_start":
            opts = req.get("options") if isinstance(req.get("options"), dict) else req
            ok_v, msg_v = self.vinyl_ripper.start_session(opts)
            with self._lock:
                self._bump_rev_locked()
            return {"ok": ok_v, "message": msg_v, "vinyl_studio": self.vinyl_ripper.status()}
        if cmd == "vinyl_rip_stop":
            st_v = self.vinyl_ripper.stop_session()
            with self._lock:
                self._bump_rev_locked()
            return {"ok": True, "vinyl_studio": st_v}
        if cmd == "atmosphere_status":
            self._refresh_atmosphere_palette()
            return {"ok": True, "atmosphere": self.atmosphere.status()}
        if cmd == "atmosphere_config":
            cfg_in = req.get("config") if isinstance(req.get("config"), dict) else req
            try:
                st_atm = self.atmosphere.configure(cfg_in)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            with self._lock:
                self._bump_rev_locked()
            return {"ok": True, "atmosphere": st_atm}
        if cmd == "atmosphere_hue_discover":
            res_disc = self.atmosphere.discover_hue()
            with self._lock:
                self._bump_rev_locked()
            return res_disc
        if cmd == "atmosphere_hue_pair":
            try:
                res_pair = self.atmosphere.pair_hue_bridge(str(req.get("bridge_ip") or ""))
            except (ValueError, ConnectionError, PermissionError) as exc:
                return {"ok": False, "error": str(exc)}
            with self._lock:
                self._bump_rev_locked()
            return res_pair
        if cmd == "atmosphere_hue_groups":
            try:
                res_grp = self.atmosphere.refresh_hue_groups()
            except (ValueError, ConnectionError, PermissionError) as exc:
                return {"ok": False, "error": str(exc)}
            with self._lock:
                self._bump_rev_locked()
            return res_grp
        if cmd == "atmosphere_hue_test":
            try:
                res_tst = self.atmosphere.test_hue_lights()
            except (ValueError, ConnectionError, PermissionError) as exc:
                return {"ok": False, "error": str(exc)}
            return res_tst
        if cmd == "atmosphere_hue_unpair":
            res_unp = self.atmosphere.unpair_hue_bridge()
            with self._lock:
                self._bump_rev_locked()
            return res_unp
        if cmd == "atmosphere_mood_set":
            return self.apply_mood_scene(str(req.get("mood") or "off"))
        if cmd == "atmosphere_ha_connect":
            try:
                res_ha = self.atmosphere.connect_and_fetch_ha_lights(
                    ha_url=str(req.get("ha_url") or ""),
                    ha_token=str(req.get("ha_token") or ""),
                    ha_entity_ids=req.get("ha_entity_ids") if isinstance(req.get("ha_entity_ids"), list) else None,
                    ha_enabled=req.get("ha_enabled") if "ha_enabled" in req else None,
                )
            except (ValueError, ConnectionError, PermissionError) as exc:
                return {"ok": False, "error": str(exc)}
            with self._lock:
                self._bump_rev_locked()
            return res_ha
        if cmd == "atmosphere_ha_select":
            eids = req.get("ha_entity_ids") if isinstance(req.get("ha_entity_ids"), list) else []
            upd: dict[str, Any] = {"ha_entity_ids": eids}
            if "ha_enabled" in req:
                upd["ha_enabled"] = bool(req.get("ha_enabled"))
            try:
                st_ha = self.atmosphere.configure(upd, allow_ha_credentials=True)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            with self._lock:
                self._bump_rev_locked()
            return {"ok": True, "atmosphere": st_ha}
        if cmd == "atmosphere_ha_test":
            try:
                return self.atmosphere.test_ha_lights()
            except (ValueError, ConnectionError, PermissionError) as exc:
                return {"ok": False, "error": str(exc)}
        if cmd == "atmosphere_ha_unpair":
            res_hau = self.atmosphere.unpair_ha_lights()
            with self._lock:
                self._bump_rev_locked()
            return res_hau
        if cmd == "soundscape_set":
            was_active = bool(self.atmosphere.soundscape.status().get("active"))
            ss_st = self.atmosphere.soundscape.set_soundscape(
                mode=str(req["mode"]) if req.get("mode") is not None else None,
                volume_pct=int(req["volume_pct"]) if req.get("volume_pct") is not None else None,
            )
            if req.get("mode") is not None:
                ss_to_mood = {
                    "off": "off",
                    "fireplace": "fireplace",
                    "coastal_rain": "rain_calm",
                    "night_forest": "night_forest",
                    "vinyl_warmth": "vinyl_lounge",
                }
                mapped_mood = ss_to_mood.get(str(req.get("mode") or "off").strip().lower())
                if mapped_mood is not None:
                    self.atmosphere.configure({"active_mood": mapped_mood})
            self.atmosphere._hue_wake_event.set()
            now_active = bool(ss_st.get("active"))
            with self._lock:
                self._bump_rev_locked()
            if was_active != now_active:
                threading.Thread(
                    target=self._reconcile_live_output_engines,
                    name="soundscape-bridge",
                    daemon=True,
                ).start()
            return {"ok": True, "soundscape": ss_st, "atmosphere": self.atmosphere.status()}
        if cmd == "follow_me_status":
            return {"ok": True, "follow_me": self.follow_me.status()}
        if cmd == "follow_me_scan":
            devs = self.follow_me.scan_nearby_devices()
            return {"ok": True, "discovered": devs, "follow_me": self.follow_me.status()}
        if cmd == "follow_me_config":
            cfg_in = req.get("config") if isinstance(req.get("config"), dict) else req
            try:
                st_fm = self.follow_me.configure(cfg_in)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            with self._lock:
                self._bump_rev_locked()
            return {"ok": True, "follow_me": st_fm}
        if cmd == "follow_me_peer_rssi":
            return {"ok": True, **self.follow_me.get_rssi_for_hash(str(req.get("mac_hash") or ""))}
        if cmd == "wireguard_status":
            return {"ok": True, "wireguard": self.wireguard.status(refresh=bool(req.get("refresh", True)))}
        if cmd == "wireguard_upload":
            try:
                ok_wg, err_wg, st_wg = self.wireguard.upload_config(
                    raw_conf_text=str(req.get("conf_text") or ""),
                    profile_name=str(req.get("profile_name") or ""),
                    connect_now=bool(req.get("connect_now", True)),
                    gateway_enabled=req.get("gateway_enabled"),
                    routing_mode=req.get("routing_mode"),
                    kill_switch=req.get("kill_switch"),
                    auto_connect=req.get("auto_connect"),
                    allow_vpn_inbound=req.get("allow_vpn_inbound"),
                )
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            self._invalidate_aux_cache()
            with self._lock:
                self._bump_rev_locked()
            return {"ok": ok_wg, "error": err_wg, "wireguard": st_wg}
        if cmd == "wireguard_config":
            opts_in = req.get("config") if isinstance(req.get("config"), dict) else req
            try:
                ok_wg, err_wg, st_wg = self.wireguard.update_options(opts_in)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            self._invalidate_aux_cache()
            with self._lock:
                self._bump_rev_locked()
            return {"ok": ok_wg, "error": err_wg, "wireguard": st_wg}
        if cmd == "wireguard_connect":
            ok_wg, err_wg, st_wg = self.wireguard.connect()
            self._invalidate_aux_cache()
            with self._lock:
                self._bump_rev_locked()
            return {"ok": ok_wg, "error": err_wg, "wireguard": st_wg}
        if cmd == "wireguard_disconnect":
            ok_wg, err_wg, st_wg = self.wireguard.disconnect()
            self._invalidate_aux_cache()
            with self._lock:
                self._bump_rev_locked()
            return {"ok": ok_wg, "error": err_wg, "wireguard": st_wg}
        if cmd == "wireguard_delete":
            ok_wg, err_wg, st_wg = self.wireguard.delete_profile()
            self._invalidate_aux_cache()
            with self._lock:
                self._bump_rev_locked()
            return {"ok": ok_wg, "error": err_wg, "wireguard": st_wg}
        if cmd == "usbip_status":
            st_u = self.usbip.status(refresh=bool(req.get("refresh", True)))
            fleet_ex = self.usbip.discover_fleet_exports() if bool(req.get("discover_fleet", False)) else []
            return {"ok": True, "usbip": st_u, "fleet_exports": fleet_ex}
        if cmd == "usbip_server_config":
            ok_u, err_u, st_u = self.usbip.configure_server(
                server_enabled=req.get("server_enabled"),
                tcp_port=req.get("tcp_port"),
                access_mode=req.get("access_mode"),
                allowed_cidrs=req.get("allowed_cidrs"),
            )
            self._invalidate_aux_cache()
            with self._lock:
                self._bump_rev_locked()
            return {"ok": ok_u, "error": err_u, "usbip": st_u}
        if cmd == "usbip_export_device":
            ok_u, err_u, st_u = self.usbip.set_device_exported(
                busid=str(req.get("busid") or ""),
                export=bool(req.get("export", True)),
            )
            self._invalidate_aux_cache()
            with self._lock:
                self._bump_rev_locked()
            return {"ok": ok_u, "error": err_u, "usbip": st_u}
        if cmd == "usbip_scan_remote":
            if bool(req.get("fleet", False)):
                self.discover_lan_midio_peers(force=True)
                return {"ok": True, "fleet_exports": self.usbip.discover_fleet_exports()}
            port_in = req.get("port")
            port_val = int(port_in) if port_in not in (None, "", 0) else None
            ok_u, err_u, res_u = self.usbip.scan_remote_host(
                raw_target=str(req.get("host") or ""),
                port_override=port_val,
            )
            return {"ok": ok_u, "error": err_u, **res_u}
        if cmd == "usbip_attach":
            port_in = req.get("port")
            port_val = int(port_in) if port_in not in (None, "", 0) else None
            ok_u, err_u, st_u = self.usbip.attach_remote_device(
                raw_host=str(req.get("host") or ""),
                port=port_val,
                busid=str(req.get("busid") or ""),
                label=str(req.get("label") or ""),
                vid_pid=str(req.get("vid_pid") or ""),
                category=str(req.get("category") or "other"),
                peer_name=str(req.get("peer_name") or ""),
                auto_reconnect=bool(req.get("auto_reconnect", True)),
            )
            self._invalidate_aux_cache()
            with self._lock:
                self._bump_rev_locked()
            return {"ok": ok_u, "error": err_u, "usbip": st_u}
        if cmd == "usbip_detach":
            p_raw = req.get("port")
            vhci_p = int(p_raw) if p_raw not in (None, "") else None
            ok_u, err_u, st_u = self.usbip.detach_remote_device(
                vhci_port=vhci_p,
                import_id=str(req.get("import_id") or ""),
                forget_auto_reconnect=bool(req.get("forget_auto_reconnect", True)),
            )
            self._invalidate_aux_cache()
            with self._lock:
                self._bump_rev_locked()
            return {"ok": ok_u, "error": err_u, "usbip": st_u}
        if cmd == "usbip_import_autoconnect":
            ok_u, err_u, st_u = self.usbip.set_import_auto_reconnect(
                import_id=str(req.get("import_id") or ""),
                auto_reconnect=bool(req.get("auto_reconnect", True)),
            )
            with self._lock:
                self._bump_rev_locked()
            return {"ok": ok_u, "error": err_u, "usbip": st_u}
        if cmd == "usbip_sync_fleet_imports":
            ok_u, err_u, st_u = self.usbip.sync_fleet_imports(
                items=req.get("items") if isinstance(req.get("items"), list) else [],
            )
            self._invalidate_aux_cache()
            with self._lock:
                self._bump_rev_locked()
            return {"ok": ok_u, "error": err_u, "usbip": st_u}
        if cmd == "usbip_release_for_peer":
            ok_u, err_u, st_u = self.usbip.release_import_for_peer(
                import_id=str(req.get("import_id") or ""),
            )
            self._invalidate_aux_cache()
            with self._lock:
                self._bump_rev_locked()
            return {"ok": ok_u, "error": err_u, "usbip": st_u}
        if cmd == "nfs_server_status":
            st_n = self.nfs_server.status(refresh=bool(req.get("refresh", True)))
            fleet_sh = self.nfs_server.discover_fleet_shares() if bool(req.get("discover_fleet", False)) else []
            return {"ok": True, "nfs_server": st_n, "fleet_shares": fleet_sh}
        if cmd == "nfs_server_config":
            ok_n, err_n, st_n = self.nfs_server.configure_server(
                server_enabled=req.get("server_enabled"),
                access_mode=req.get("access_mode"),
                allowed_cidrs=req.get("allowed_cidrs"),
                auto_share_usb=req.get("auto_share_usb"),
                auto_usb_mode=req.get("auto_usb_mode"),
            )
            self._invalidate_aux_cache()
            with self._lock:
                self._bump_rev_locked()
            return {"ok": ok_n, "error": err_n, "nfs_server": st_n}
        if cmd == "nfs_share_toggle":
            ok_n, err_n, st_n = self.nfs_server.set_share_state(
                kind=str(req.get("kind") or ""),
                share_id=str(req.get("id") or ""),
                enabled=req.get("enabled"),
                mode=req.get("mode"),
            )
            self._invalidate_aux_cache()
            with self._lock:
                self._bump_rev_locked()
            return {"ok": ok_n, "error": err_n, "nfs_server": st_n}
        if cmd == "nfs_usb_mount":
            ok_n, err_n, st_n = self.nfs_server.mount_usb(str(req.get("id") or ""))
            self.movies.start_background_scan(force=False, reason="usb_mount")
            with self._lock:
                self._bump_rev_locked()
            return {"ok": ok_n, "error": err_n, "nfs_server": st_n}
        if cmd == "nfs_usb_unmount":
            ok_n, err_n, st_n = self.nfs_server.unmount_usb(str(req.get("id") or ""))
            self.movies.start_background_scan(force=False, reason="usb_unmount")
            with self._lock:
                self._bump_rev_locked()
            return {"ok": ok_n, "error": err_n, "nfs_server": st_n}
        if cmd == "nfs_discover_fleet":
            self.discover_lan_midio_peers(force=True)
            return {"ok": True, "fleet_shares": self.nfs_server.discover_fleet_shares()}
        return {"ok": False, "error": f"Ukjent kommando: {cmd}"}

    def shutdown(self) -> None:
        self._stop_event.set()
        self._live_meta_event.set()
        with self._state_cond:
            self._state_cond.notify_all()
        if hasattr(self, "_live_meta_thread") and self._live_meta_thread.is_alive():
            self._live_meta_thread.join(timeout=1.5)
        self._stop_avahi_fleet_publisher()
        self.audio_meter.shutdown()
        self.vinyl_ripper.shutdown()
        self.atmosphere.shutdown()
        self.follow_me.shutdown()
        self.vinyl_id.shutdown()
        self.usb_cd.shutdown()
        self.rtlsdr.stop()
        self.squeezelite.shutdown()
        self.wireguard.shutdown()
        self.usbip.shutdown()
        self.nfs_server.shutdown()
        self.line_in.shutdown()
        self.mqtt.shutdown()
        self.cec_remote.stop()
        self.hw_controls.shutdown()
        self.video.shutdown()
        self.homekit.stop()
        self.backend.shutdown()


class ThreadedUnixStreamServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 128


def make_handler(engine: MidioStateEngine) -> type[socketserver.StreamRequestHandler]:
    active_rpc_sem = threading.BoundedSemaphore(24)
    long_poll_cmds = {"wait_status", "tv_remote_wait"}

    class RpcHandler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            raw = self.rfile.readline(6_291_456)
            if not raw:
                return
            try:
                req = json.loads(raw.decode("utf-8"))
                if not isinstance(req, dict):
                    resp = {"ok": False, "error": "Forventet JSON-objekt"}
                elif str(req.get("cmd") or "") in long_poll_cmds:
                    resp = engine.handle_rpc(req)
                else:
                    with active_rpc_sem:
                        resp = engine.handle_rpc(req)
            except Exception as exc:
                logger.warning("RPC-feil: %s", exc)
                resp = {"ok": False, "error": "Intern RPC-feil"}
            try:
                self.wfile.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

    return RpcHandler


def main() -> int:
    env_mode = os.environ.get("MIDIO_ENV", "prod").strip().lower()
    run_dir = Path(os.environ.get("MIDIO_RUN_DIR", "/run/midio"))
    state_dir = Path(os.environ.get("MIDIO_STATE_DIR", "/var/lib/midio"))
    sock_path = Path(os.environ.get("MIDIO_HOSTD_SOCK", str(run_dir / "hostd.sock")))

    sock_path.parent.mkdir(parents=True, exist_ok=True)
    if sock_path.exists():
        sock_path.unlink()

    engine = MidioStateEngine(run_dir=run_dir, state_dir=state_dir, env_mode=env_mode)
    server = ThreadedUnixStreamServer(str(sock_path), make_handler(engine))
    os.chmod(sock_path, 0o666)

    def _handle_sig(_signum: int, _frame: Any) -> None:
        logger.info("Avslutter midio-hostd...")
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)

    logger.info("midio-hostd klar på %s (modus=%s)", sock_path, env_mode)
    try:
        server.serve_forever()
    finally:
        engine.shutdown()
        if sock_path.exists():
            try:
                sock_path.unlink()
            except OSError:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
