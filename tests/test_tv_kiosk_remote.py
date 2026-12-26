"""Enhetstester for Interaktiv TV Web-app Kiosk, DRM-veksling og HDMI-CEC fjernkontrollstrøm."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import threading
import time
import unittest

from hostd.backends.video_player import VideoController
from hostd.daemon import MidioStateEngine
from hostd.hooks.run_tv_kiosk import (
    _build_transparent_1x1_xcursor_bytes,
    _prepare_clean_chromium_profile,
    _prepare_invisible_xcursor_theme,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


class TvKioskAndRemoteTests(unittest.TestCase):
    def test_video_controller_tv_ui_mode_persistence_and_drm_handoff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            vc = VideoController(
                run_dir=tpath / "run",
                media_dir=tpath / "media",
                state_dir=tpath / "state",
                is_simulator=True,
                device_name="Stue",
            )
            try:
                st0 = vc.status()
                self.assertEqual(st0["tv_ui_mode"], "classic")
                self.assertFalse(st0["tv_kiosk"]["active"])

                ok_bad, err_bad, _ = vc.set_tv_ui_mode("invalid_mode")
                self.assertFalse(ok_bad)
                self.assertIn("classic", err_bad)

                ok, err, st1 = vc.set_tv_ui_mode("webapp")
                self.assertTrue(ok, err)
                self.assertEqual(st1["tv_ui_mode"], "webapp")
                self.assertTrue(st1["tv_kiosk"]["active"])
                self.assertEqual(st1["active_display_state"], "webapp")

                # Simulert eksklusiv DRM-overlevering når HDMI-film/DVD/WebRTC starter og stopper
                vc._pause_uxplay_for_exclusive_drm()
                self.assertFalse(vc.status()["tv_kiosk"]["active"])
                vc._resume_uxplay_after_drm()
                self.assertTrue(vc.status()["tv_kiosk"]["active"])

                saved_cfg = json.loads((tpath / "state" / "conference_config.json").read_text(encoding="utf-8"))
                self.assertEqual(saved_cfg["tv_ui_mode"], "webapp")
            finally:
                vc._stop_event.set()

            # Verifiser at valgt modus huskes etter omstart
            vc2 = VideoController(
                run_dir=tpath / "run2",
                media_dir=tpath / "media",
                state_dir=tpath / "state",
                is_simulator=True,
                device_name="Stue",
            )
            try:
                self.assertEqual(vc2.get_tv_ui_mode(), "webapp")
                self.assertTrue(vc2.status()["tv_kiosk"]["active"])
            finally:
                vc2._stop_event.set()

    def test_clean_chromium_profile_clears_crash_bubbles_and_locks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prof = Path(tmp) / "kiosk-prof"
            (prof / "Default").mkdir(parents=True)
            (prof / "Default" / "Preferences").write_text(
                json.dumps({"profile": {"exit_type": "Crashed", "exited_cleanly": False}}),
                encoding="utf-8",
            )
            (prof / "SingletonLock").write_text("stale", encoding="utf-8")
            (prof / "Default" / "Login Data").write_bytes(b"sqlite")

            _prepare_clean_chromium_profile(prof)

            prefs = json.loads((prof / "Default" / "Preferences").read_text(encoding="utf-8"))
            self.assertEqual(prefs["profile"]["exit_type"], "Normal")
            self.assertTrue(prefs["profile"]["exited_cleanly"])
            self.assertFalse(prefs["credentials_enable_service"])
            self.assertFalse(prefs["credentials_enable_autosignin"])
            self.assertFalse(prefs["password_manager"]["passwords_leak_detection_enabled"])
            self.assertFalse(prefs["autofill"]["profile_enabled"])
            self.assertFalse(prefs["autofill"]["credit_card_enabled"])
            self.assertFalse((prof / "SingletonLock").exists())
            self.assertFalse((prof / "Default" / "Login Data").exists())

    def test_invisible_1x1_xcursor_theme_generation(self) -> None:
        raw = _build_transparent_1x1_xcursor_bytes()
        self.assertTrue(raw.startswith(b"Xcur"))
        self.assertEqual(len(raw), 68)
        self.assertEqual(raw[-4:], b"\x00\x00\x00\x00")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "cursors"
            theme = _prepare_invisible_xcursor_theme(base)
            self.assertEqual(theme, "midio-invisible")
            self.assertTrue((base / theme / "cursors" / "default").is_file())
            self.assertTrue((base / theme / "cursors" / "left_ptr").exists())

    def test_daemon_cec_remote_stream_in_webapp_mode_and_long_poll_wakeup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            daemon = MidioStateEngine(
                run_dir=tpath / "run",
                state_dir=tpath / "state",
                env_mode="dev",
            )
            try:
                res_set = daemon.handle_rpc({"cmd": "tv_ui_mode_set", "tv_ui_mode": "webapp"})
                self.assertTrue(res_set["ok"])
                self.assertEqual(res_set["tv"]["tv_ui_mode"], "webapp")

                # Første kall med since_seq=0 gir nåværende baseline-sekvens
                base = daemon.poll_tv_remote_events(since_seq=0, wait_sec=0.0)
                self.assertTrue(base["ok"])
                base_seq = int(base["seq"])

                # Send CEC-taster (piler, fargetast, talltast) i webapp-modus
                daemon._handle_cec_remote_key("down")
                daemon._handle_cec_remote_key("f_green")
                daemon._handle_cec_remote_key("num_4")

                polled = daemon.poll_tv_remote_events(since_seq=base_seq, wait_sec=0.0)
                keys = [ev["key"] for ev in polled["events"]]
                self.assertEqual(keys, ["down", "f_green", "num_4"])
                self.assertFalse(daemon.video.is_channel_strip_open())

                # Test umiddelbar oppvekking av ventende long-poll
                latest_seq = int(polled["seq"])
                box: dict[str, object] = {}

                def _waiter() -> None:
                    box["res"] = daemon.poll_tv_remote_events(since_seq=latest_seq, wait_sec=3.0)

                th = threading.Thread(target=_waiter, daemon=True)
                th.start()
                time.sleep(0.06)
                t0 = time.monotonic()
                daemon.handle_rpc({"cmd": "tv_remote_emit", "key": "select"})
                th.join(timeout=1.5)
                elapsed = time.monotonic() - t0
                self.assertLess(elapsed, 0.5)
                res_w = box.get("res")
                self.assertIsInstance(res_w, dict)
                assert isinstance(res_w, dict)
                self.assertEqual([e["key"] for e in res_w["events"]], ["select"])
            finally:
                daemon.video._stop_event.set()

    def test_frontend_tv_remote_assets_zero_trust_and_dom_hooks(self) -> None:
        base_html = (REPO_ROOT / "app" / "templates" / "base.html").read_text(encoding="utf-8")
        index_html = (REPO_ROOT / "app" / "templates" / "index.html").read_text(encoding="utf-8")
        tv_js = (REPO_ROOT / "app" / "static" / "js" / "tv-remote.js").read_text(encoding="utf-8")

        self.assertIn("js/tv-remote.js", base_html)
        self.assertIn('id="tv-ui-mode-classic-btn"', index_html)
        self.assertIn('id="tv-ui-mode-webapp-btn"', index_html)
        self.assertIn('id="global-search-scope-bar"', index_html)
        self.assertNotIn("innerHTML", tv_js)
        self.assertIn("activeRectCache", tv_js)
        self.assertIn("collectCandidatesFromScope", tv_js)
        for forbidden_cdn in ("https://cdn.", "unpkg.com", "jsdelivr.net", "cdnjs.cloudflare.com"):
            self.assertNotIn(forbidden_cdn, tv_js)

        app_js = (REPO_ROOT / "app" / "static" / "js" / "app.js").read_text(encoding="utf-8")
        self.assertIn("resolveContextualSearchScope", app_js)
        self.assertIn("matchesSmartSearch", app_js)
        self.assertIn("scoreSmartSearch", app_js)
        self.assertIn("wantMovies", app_js)
        self.assertIn('data-search-scope', app_js)

        input_css = (REPO_ROOT / "app" / "static" / "src" / "input.css").read_text(encoding="utf-8")
        self.assertIn("transition-duration: 0ms !important;", input_css)

        from hostd.hooks.run_tv_kiosk import _write_wlr_mode_lock_script
        with tempfile.TemporaryDirectory() as tmp:
            lock_py = _write_wlr_mode_lock_script(Path(tmp), low_mem=False)
            lock_src = lock_py.read_text(encoding="utf-8")
            self.assertIn('"--watch"', lock_src)
            self.assertIn("AF_NETLINK", lock_src)
            self.assertIn("'1920x1080'", lock_src)

    def test_fullscreen_cinema_osd_hud_navigation_and_action_dsp_mode(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            tpath = Path(tmp)
            daemon = MidioStateEngine(
                run_dir=tpath / "run",
                state_dir=tpath / "state",
                env_mode="dev",
            )
            try:
                # Simuler aktiv HDMI-film i fullskjerm
                daemon.video._active_media_kind = "video"
                daemon.video._sim_playing = True
                daemon._active_tv_movie = {
                    "kind": "movie",
                    "movie_uid": "mov_1",
                    "title": "After Earth",
                    "position_sec": 1245,
                    "duration_sec": 6000,
                    "paused": False,
                    "audio_idx": 0,
                    "audio_tracks": [{"label": "Engelsk 5.1"}],
                    "sub_key": "",
                    "subtitle_tracks": [{"key": "s1", "label": "Norsk", "mpv_sid": 1}],
                    "cinema_lights": True,
                    "cinema_fx": True,
                    "tv_audio_mode": "airplay_lipsync",
                }

                # 1. Trykk OK når HUD er lukket -> åpner Kino-HUD på knapp 0 (Pause) uten å avbryte filmen
                daemon._handle_cec_remote_key("select")
                hud_st = daemon.video._last_cinema_osd_state
                self.assertIsNotNone(hud_st)
                assert isinstance(hud_st, dict)
                self.assertEqual(hud_st["title"], "After Earth")
                self.assertEqual(hud_st["selected_idx"], 0)
                ass_str = daemon.video.build_cinema_osd_ass(hud_st)
                self.assertIn("After Earth", ass_str)
                self.assertIn("20:45", ass_str)  # 1245s = 20:45

                # 2. Bla til høyre til LYDMODUS (indeks 3) og bytt til Action / Tale
                daemon._handle_cec_remote_key("right")  # 1: Tidslinje
                daemon._handle_cec_remote_key("right")  # 2: Volum
                daemon._handle_cec_remote_key("right")  # 3: Lydmodus
                self.assertEqual(daemon.video._last_cinema_osd_state["selected_idx"], 3)
                daemon._handle_cec_remote_key("select")
                cur_dsp = daemon.backend.get_dsp_status()["profile"]
                self.assertEqual(cur_dsp, "action")
                self.assertEqual(daemon.video._last_cinema_osd_state["dsp_label"], "Action")

                # 3. Gul fargetast bytter direkte videre til neste lydmodus (Tale / Dialog)
                daemon._handle_cec_remote_key("f_yellow")
                self.assertEqual(daemon.backend.get_dsp_status()["profile"], "voice")

                # 4. Når Kino-HUD er åpen (både manuelt og auto_intro): Tilbake lukker KUN HUD og stopper ALDRI filmen
                daemon._handle_cec_remote_key("back")
                self.assertIsNone(daemon.video._last_cinema_osd_state)
                self.assertEqual(daemon.video._active_media_kind, "video")

                # 5. Umiddelbart CEC-etterprell (< 0.85s) etter å ha lukket HUD med Tilbake skal heller ikke stoppe filmen
                daemon._handle_cec_remote_key("back")
                self.assertEqual(daemon.video._active_media_kind, "video")

                # 6. Også under automatisk oppstarts-HUD (auto_intro=True) skal Tilbake kun lukke HUD-en
                daemon._show_cinema_hud(duration_sec=6.0, idx=0, auto_intro=True)
                self.assertIsNotNone(daemon.video._last_cinema_osd_state)
                daemon._handle_cec_remote_key("back")
                self.assertIsNone(daemon.video._last_cinema_osd_state)
                self.assertEqual(daemon.video._active_media_kind, "video")

                # 7. Når HUD er lukket og etterprell-vinduet er forbi: Tilbake avslutter filmen rent
                daemon._cinema_hud_closed_by_back_mono = time.monotonic() - 1.5
                daemon._handle_cec_remote_key("back")
                self.assertNotEqual(daemon.video._active_media_kind, "video")
                self.assertFalse(daemon.video._sim_playing)

                # 8. Standard TV-lydmodus for film skal være "hdmi" med fyldig kinovolum (85 %)
                self.assertEqual(daemon.movies.get_config()["tv_audio_mode"], "hdmi")
                self.assertEqual(daemon.movies.get_config()["cinema_volume_pct"], 85)

                # 9. Filmstart skal løfte volumet fra lavt radiovolum (32 %) til kinovolum (85 %), lagre endringer,
                #    og gjenopprette radiovolumet (32 %) når filmen stoppes
                daemon.set_volume(volume=32, muted=False)
                self.assertEqual(daemon.volume, 32)
                demo_movie = tpath / "state" / "movies" / "TestMovie.mp4"
                demo_movie.parent.mkdir(parents=True, exist_ok=True)
                demo_movie.write_bytes(b"\x00" * 64)
                daemon.movies._movies_by_uid["mov_demo"] = {
                    "uid": "mov_demo",
                    "path": str(demo_movie),
                    "title": "Test Movie",
                    "duration_sec": 3600,
                    "format_badge": "MP4",
                }
                res_play = daemon.play_movie_or_dvd_on_tv({"kind": "movie", "movie_uid": "mov_demo", "admin_bypass": True})
                self.assertTrue(res_play.get("ok"))
                self.assertEqual(daemon.volume, 85)

                daemon.set_volume(volume=90)
                self.assertEqual(daemon.movies.get_config()["cinema_volume_pct"], 90)

                daemon.stop_all()
                self.assertEqual(daemon.volume, 32)
            finally:
                daemon._stop_event.set()
                daemon.video._stop_event.set()

    def test_persistent_osd_ipc_socket_stays_open_across_overlays(self) -> None:
        """Sikrer at mpv osd-overlay sendes over en persistent UNIX-socket (så mpv ikke sletter HUD etter 1 frame)."""
        import json
        import socket

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            tpath = Path(tmp)
            daemon = MidioStateEngine(
                run_dir=tpath / "run",
                state_dir=tpath / "state",
                env_mode="dev",
            )
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock_path = daemon.video.ipc_sock
            sock_path.parent.mkdir(parents=True, exist_ok=True)
            srv.bind(str(sock_path))
            srv.listen(2)
            accepted_conns = 0
            received_cmds: list[list[object]] = []
            still_connected_after_two = False
            stop_srv = threading.Event()

            def _mock_mpv() -> None:
                nonlocal accepted_conns, still_connected_after_two
                srv.settimeout(2.0)
                try:
                    conn, _ = srv.accept()
                except OSError:
                    return
                accepted_conns += 1
                with conn:
                    conn.settimeout(2.0)
                    # Send asynkron mpv-hendelse først for å verifisere at _osd_ipc_cmd filtrerer events rent
                    conn.sendall(b'{"event":"playback-restart"}\n')
                    buf = b""
                    while not stop_srv.is_set():
                        try:
                            chunk = conn.recv(8192)
                        except OSError:
                            break
                        if not chunk:
                            break
                        buf += chunk
                        while b"\n" in buf:
                            ln, buf = buf.split(b"\n", 1)
                            msg = json.loads(ln.decode("utf-8"))
                            received_cmds.append(msg["command"])
                            if len(received_cmds) == 2:
                                still_connected_after_two = True
                            req_id = msg.get("request_id", 0)
                            conn.sendall((json.dumps({"data": {}, "request_id": req_id, "error": "success"}) + "\n").encode("utf-8"))

            th = threading.Thread(target=_mock_mpv, daemon=True)
            th.start()
            try:
                daemon.video.is_simulator = False
                daemon.video._active_media_kind = "video"
                snap = daemon._build_cinema_hud_snapshot(selected_idx=0)
                self.assertTrue(daemon.video.render_video_osd_hud(snap))
                snap2 = daemon._build_cinema_hud_snapshot(selected_idx=3)
                self.assertTrue(daemon.video.render_video_osd_hud(snap2))
                self.assertEqual(accepted_conns, 1)
                self.assertTrue(still_connected_after_two)
                self.assertIsNotNone(daemon.video._osd_ipc_sock)
                self.assertEqual(received_cmds[0][0], "osd-overlay")
                self.assertEqual(received_cmds[1][0], "osd-overlay")
                daemon.video._close_osd_ipc_sock()
                self.assertIsNone(daemon.video._osd_ipc_sock)
            finally:
                stop_srv.set()
                try:
                    srv.close()
                except OSError:
                    pass
                th.join(timeout=1.0)
                daemon._stop_event.set()
                daemon.video._stop_event.set()

    def test_cec_remote_twin_dedup_prevents_every_other_press_double_jump(self) -> None:
        """Sikrer 1-til-1 tvilling-absorbering mellom evdev og follower uten dobbelthopp eller svelging av raske klikk."""
        from hostd.backends.cec_remote import CecRemoteListener

        dispatched: list[str] = []
        cec = CecRemoteListener(on_remote_key=dispatched.append, is_simulator=True)
        try:
            # Trykk 1: evdev ankommer, etterfulgt av forsinket follower-tvilling 240 ms senere -> kun 1 steg!
            cec._dispatch_key("down", source="evdev", released_before=True, sync=True)
            time.sleep(0.24)
            cec._dispatch_key("down", source="follower", sync=True)
            self.assertEqual(dispatched, ["down"])

            # Trykk 2 kun 180 ms senere (selv før 0.55s gammelt vindu ville ha utløpt, og med omvendt rekkefølge):
            # skal registreres som steg 2, og tvillingen skal absorberes!
            time.sleep(0.18)
            cec._dispatch_key("down", source="follower", sync=True)
            time.sleep(0.05)
            cec._dispatch_key("down", source="evdev", released_before=True, sync=True)
            self.assertEqual(dispatched, ["down", "down"])

            # Sikre at mange enkelt-kilde-trykk (f.eks. kun evdev aktiv med EVIOCGRAB) aldri hoper opp en teller
            # som sluker neste trykk fra motsatt kilde etter 0.35s:
            for _ in range(4):
                time.sleep(0.14)
                cec._dispatch_key("down", source="evdev", released_before=True, sync=True)
            self.assertEqual(len(dispatched), 6)
            time.sleep(0.35)
            cec._dispatch_key("down", source="follower", sync=True)
            self.assertEqual(len(dispatched), 7)
        finally:
            cec.stop()

    def test_daemon_remote_poll_recovers_immediately_after_seq_reset(self) -> None:
        """Sikrer at SSE/long-poll med høy since_seq (f.eks. 104 etter omstart av hostd) resynkroniserer uten å miste trykk."""
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            daemon = MidioStateEngine(
                run_dir=tpath / "run",
                state_dir=tpath / "state",
                env_mode="dev",
            )
            try:
                daemon.handle_rpc({"cmd": "tv_ui_mode_set", "tv_ui_mode": "webapp"})
                daemon._handle_cec_remote_key("select")
                t0 = time.monotonic()
                res = daemon.poll_tv_remote_events(since_seq=104, wait_sec=5.0)
                elapsed = time.monotonic() - t0
                self.assertLess(elapsed, 0.5)
                self.assertTrue(res.get("ok"))
                self.assertTrue(res.get("reset"))
                self.assertEqual([e["key"] for e in res["events"]], ["select"])
            finally:
                daemon._stop_event.set()
                daemon.video._stop_event.set()

    def test_tv_filmer_i18n_and_widevine_drm_windows_chrome_spoofing(self) -> None:
        """Sikrer at TV-fanen heter TV/Filmer, og at Chromium får Widevine DRM, lyd, Windows Chrome UA og TV-utvidelse."""
        import importlib.util
        from hostd.hooks.run_tv_kiosk import DEFAULT_EXT_DIR, WINDOWS_CHROME_UA, _build_chromium_argv

        spec = importlib.util.spec_from_file_location("midio_i18n", REPO_ROOT / "app" / "i18n.py")
        assert spec and spec.loader
        i18n_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(i18n_mod)
        TRANSLATIONS = i18n_mod.UI_STRINGS

        self.assertEqual(TRANSLATIONS["nb"]["tab_tv"], "TV/Filmer")
        self.assertEqual(TRANSLATIONS["nb"]["nav_tv"], "TV/Filmer")
        self.assertEqual(TRANSLATIONS["en"]["tab_tv"], "TV/Movies")
        self.assertEqual(TRANSLATIONS["en"]["nav_tv"], "TV/Movies")

        i18n_js = (REPO_ROOT / "app" / "static" / "js" / "i18n.js").read_text(encoding="utf-8")
        self.assertIn('"tab_tv": "TV/Filmer"', i18n_js)
        self.assertIn('"tab_tv": "TV/Movies"', i18n_js)

        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            prof = tpath / "prof"
            cache = tpath / "cache"
            fake_wv = tpath / "WidevineCdm"
            fake_wv.mkdir(parents=True)
            (fake_wv / "manifest.json").write_text('{"version":"4.10.2662.3"}', encoding="utf-8")

            _prepare_clean_chromium_profile(prof, widevine_dir=fake_wv)
            wv_hint = json.loads(
                (prof / "WidevineCdm" / "latest-component-updated-widevine-cdm").read_text(encoding="utf-8")
            )
            self.assertEqual(wv_hint["Path"], str(fake_wv))

            prefs = json.loads((prof / "Default" / "Preferences").read_text(encoding="utf-8"))
            self.assertTrue(prefs["webkit"]["webprefs"]["encrypted_media_enabled"])
            self.assertEqual(
                prefs["profile"]["default_content_setting_values"]["protected_media_identifier"],
                1,
            )
            self.assertEqual(
                prefs["profile"]["default_content_setting_values"]["notifications"],
                1,
            )
            self.assertEqual(
                prefs["profile"]["default_content_setting_values"]["geolocation"],
                1,
            )

            argv = _build_chromium_argv(
                chromium_bin="/usr/bin/chromium",
                profile_dir=prof,
                cache_dir=cache,
                scale_factor="1.0",
                ext_dir=DEFAULT_EXT_DIR,
            )
            self.assertNotIn("--mute-audio", argv)
            # WebAuthn FIDO2 Passkey-QR krever at --deny-permission-prompts og --disable-background-networking IKKE settes
            self.assertNotIn("--deny-permission-prompts", argv)
            self.assertNotIn("--disable-background-networking", argv)
            self.assertIn(f"--user-agent={WINDOWS_CHROME_UA}", argv)
            self.assertIn("X11; CrOS aarch64", WINDOWS_CHROME_UA)
            self.assertIn("Chrome/156.0.0.0", WINDOWS_CHROME_UA)
            self.assertIn("--silent-debugger-extension-api", argv)
            self.assertIn(f"--load-extension={DEFAULT_EXT_DIR}", argv)
            self.assertTrue((prof / ".midio_drm_ua_v3").is_file())
            self.assertTrue((prof / ".midio_ext_sha256").is_file())

            # Verifiser at oppdatering av TV-utvidelsen tømmer mellomlagret MV3 Service Worker ScriptCache,
            # men lar Cookies (Netflix/NRK/Prime/Disney+-innlogging) ligge 100 % urørt!
            cookies_file = prof / "Default" / "Cookies"
            cookies_file.write_bytes(b"SQLite format 3\x00netflix_session_ok")
            sw_cache = prof / "Default" / "Service Worker" / "ScriptCache"
            sw_cache.mkdir(parents=True, exist_ok=True)
            (sw_cache / "old_bg.js").write_text("stale_v1_1_0", encoding="utf-8")
            prefs_with_sw = json.loads((prof / "Default" / "Preferences").read_text(encoding="utf-8"))
            prefs_with_sw["extensions"] = {
                "settings": {
                    "dodaponpcgklhcdinmfhcodblbpdejhb": {
                        "path": "/opt/midio/hostd/assets/tv_kiosk_ext",
                        "service_worker_registration_info": {"version": "1.1.0"},
                    }
                }
            }
            (prof / "Default" / "Preferences").write_text(json.dumps(prefs_with_sw), encoding="utf-8")
            (prof / ".midio_ext_sha256").write_text("old_sha256\n", encoding="utf-8")

            _prepare_clean_chromium_profile(prof, widevine_dir=fake_wv)
            self.assertFalse(sw_cache.exists())
            self.assertTrue(cookies_file.is_file())
            prefs_after = json.loads((prof / "Default" / "Preferences").read_text(encoding="utf-8"))
            self.assertNotIn(
                "dodaponpcgklhcdinmfhcodblbpdejhb",
                prefs_after["extensions"]["settings"],
            )

        ext_manifest = json.loads((DEFAULT_EXT_DIR / "manifest.json").read_text(encoding="utf-8"))
        self.assertIn("contentSettings", ext_manifest["permissions"])
        deploy_sh = (REPO_ROOT / "deploy" / "pi" / "deploy_update.sh").read_text(encoding="utf-8")
        self.assertIn('"NotificationsAllowedForUrls"', deploy_sh)
        self.assertIn('"https://[*.]netflix.com"', deploy_sh)
        self.assertIn('"https://[*.]nrk.no"', deploy_sh)
        self.assertIn('"https://[*.]primevideo.com"', deploy_sh)
        self.assertIn('"https://[*.]disneyplus.com"', deploy_sh)

        # Sikkerhetsrevisjon av Manifest V3 TV-utvidelsen (null innerHTML og null ekstern CDN)
        for ext_file in (
            "manifest.json",
            "rules.json",
            "ua_spoof.js",
            "qr_svg.js",
            "auth_frame_helper.js",
            "background.js",
            "streaming_hud.js",
        ):
            p = DEFAULT_EXT_DIR / ext_file
            self.assertTrue(p.is_file(), f"Mangler {ext_file}")
            txt = p.read_text(encoding="utf-8")
            self.assertNotIn("innerHTML", txt)
            for forbidden_cdn in ("https://cdn.", "unpkg.com", "jsdelivr.net", "cdnjs.cloudflare.com"):
                self.assertNotIn(forbidden_cdn, txt)

    def test_tv_streaming_services_allowlist_browser_cmds_and_red_button_exit(self) -> None:
        """Sikrer Zero Trust allowlist for NRK TV / Netflix / Prime Video / Disney+, input-kontroll og Rød-tast retur."""
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            daemon = MidioStateEngine(
                run_dir=tpath / "run",
                state_dir=tpath / "state",
                env_mode="dev",
            )
            try:
                daemon.set_volume(volume=28, muted=False)
                base_seq = int(daemon.poll_tv_remote_events(since_seq=0, wait_sec=0.0)["seq"])

                # Avvis ukjent / vilkårlig tjeneste (Zero Trust SSRF/open-redirect-vern)
                bad_res = daemon.handle_rpc({"cmd": "tv_streaming_control", "action": "open", "service": "evil_site"})
                self.assertFalse(bad_res["ok"])
                self.assertIsNone(daemon.get_status()["tv_streaming"])

                # Åpne alle 5 støttede tjenester (inkl. Apple TV+ tv.apple.com)
                expected_urls = {
                    "nrk_tv": "https://tv.nrk.no/",
                    "netflix": "https://www.netflix.com/",
                    "prime_video": "https://www.primevideo.com/",
                    "disney_plus": "https://www.disneyplus.com/",
                    "apple_tv": "https://tv.apple.com/no",
                }
                for svc_id, exp_url in expected_urls.items():
                    ok_res = daemon.handle_rpc({"cmd": "tv_streaming_control", "action": "open", "service": svc_id})
                    self.assertTrue(ok_res["ok"], svc_id)
                    self.assertEqual(ok_res["tv_streaming"]["url"], exp_url)

                # Volumet skal løftes fra lavt bakgrunnsvolum (28 %) til fyldig kinovolum (85 %), PipeWire skal rutes direkte
                # via midio_input_bus (owntone_sync_bus=False), og webapp-modus skal aktiveres
                self.assertEqual(daemon.volume, 85)
                self.assertFalse(daemon.backend._use_owntone_sync_bus)
                self.assertEqual(daemon.video.get_tv_ui_mode(), "webapp")
                self.assertEqual(daemon.get_status()["tv_streaming"]["service"], "apple_tv")

                # Test styreflate-bevegelse og tekstinnsending (med avvisning av kontrolltegn)
                bad_txt = daemon.handle_rpc(
                    {"cmd": "tv_streaming_control", "action": "input", "kind": "text", "text": "abc\nxyz"}
                )
                self.assertFalse(bad_txt["ok"])
                ok_move = daemon.handle_rpc(
                    {"cmd": "tv_streaming_control", "action": "input", "kind": "move", "dx": 120, "dy": -45}
                )
                self.assertTrue(ok_move["ok"])

                polled = daemon.poll_tv_remote_events(since_seq=base_seq, wait_sec=0.0)
                b_cmds = [ev for ev in polled["events"] if ev.get("type") == "browser_cmd"]
                self.assertGreaterEqual(len(b_cmds), 5)
                self.assertEqual(b_cmds[-1]["action"], "input")
                self.assertEqual(b_cmds[-1]["payload"]["dx"], 120)

                # Trykk på Rød fargetast (f_red) på TV-fjernkontrollen skal umiddelbart lukke strømmetjenesten til Midio
                # og gjenopprette opprinnelig volum (28 %)
                daemon._handle_cec_remote_key("f_red")
                self.assertIsNone(daemon.get_status()["tv_streaming"])
                self.assertEqual(daemon.volume, 28)
            finally:
                daemon._stop_event.set()
                daemon.video._stop_event.set()

    def test_tv_streaming_dsp_cinema_fx_and_multiroom_sync_controls(self) -> None:
        """Sikrer at strømming har sanntidskontroll for Kino-DSP, kinolys, eksplosjonsmodus og synkron multi-rom-lyd."""
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            daemon = MidioStateEngine(
                run_dir=tpath / "run",
                state_dir=tpath / "state",
                env_mode="dev",
            )
            try:
                open_res = daemon.handle_rpc({"cmd": "tv_streaming_control", "action": "open", "service": "netflix"})
                self.assertTrue(open_res["ok"])
                # AtmosphereEngine må regne strømming som aktiv medieavspilling for sanntids Eksplosjonsmodus
                self.assertTrue(daemon.atmosphere._is_playing_cb())

                snap0 = daemon.handle_rpc({"cmd": "tv_streaming_control", "action": "get_media_state"})
                self.assertTrue(snap0["ok"])
                self.assertIn("dsp_profile", snap0)
                self.assertIn("cinema_lights", snap0)
                self.assertIn("cinema_fx", snap0)
                self.assertIn("tv_audio_mode", snap0)
                self.assertIn("speakers", snap0)
                self.assertEqual(snap0["tv_audio_mode"], "hdmi")

                # 1. Bytt Kino-DSP / lydeffekt til Action
                dsp_res = daemon.handle_rpc(
                    {
                        "cmd": "tv_streaming_control",
                        "action": "media",
                        "sub_action": "set_dsp",
                        "profile": "action",
                    }
                )
                self.assertTrue(dsp_res["ok"])
                self.assertEqual(dsp_res["dsp_profile"], "action")
                self.assertEqual(daemon.backend.get_dsp_status()["profile"], "action")

                # Avvis ugyldig DSP-profil
                bad_dsp = daemon.handle_rpc(
                    {
                        "cmd": "tv_streaming_control",
                        "action": "media",
                        "sub_action": "set_dsp",
                        "profile": "invalid_eq",
                    }
                )
                self.assertFalse(bad_dsp["ok"])

                # 2. Slå på Kinolys og Eksplosjonsmodus (bass-/transient-reaktivt lys) under strømming
                lights_res = daemon.handle_rpc(
                    {
                        "cmd": "tv_streaming_control",
                        "action": "media",
                        "sub_action": "set_cinema_lights",
                        "enabled": True,
                    }
                )
                self.assertTrue(lights_res["ok"])
                self.assertTrue(lights_res["cinema_lights"])

                fx_res = daemon.handle_rpc(
                    {
                        "cmd": "tv_streaming_control",
                        "action": "media",
                        "sub_action": "set_cinema_fx",
                        "enabled": True,
                    }
                )
                self.assertTrue(fx_res["ok"])
                self.assertTrue(fx_res["cinema_fx"])
                self.assertTrue(daemon.atmosphere.is_cinema_fx_active())

                # 3. Slå på Synkron Multi-rom (AirPlay 2 + Bluetooth + TV)
                mr_res = daemon.handle_rpc(
                    {
                        "cmd": "tv_streaming_control",
                        "action": "media",
                        "sub_action": "set_audio_mode",
                        "mode": "multiroom",
                    }
                )
                self.assertTrue(mr_res["ok"])
                self.assertEqual(mr_res["tv_audio_mode"], "multiroom")
                self.assertEqual(daemon.get_status()["tv_streaming"]["tv_audio_mode"], "multiroom")

                # 4. Juster volum, Bilde-synk (Leppesynk) og TV↔AirPlay Rom-synk via strømme-HUD
                vol_res = daemon.handle_rpc(
                    {
                        "cmd": "tv_streaming_control",
                        "action": "media",
                        "sub_action": "set_volume",
                        "delta": -5,
                    }
                )
                self.assertTrue(vol_res["ok"])
                self.assertEqual(vol_res["volume"], 80)

                # Simuler aktiv AirPlay 2-bro -> tv_streaming_audio_delay_usec skal settes til 2 200 000 usec (2,20 s)
                delay_file = tpath / "run" / "tv_streaming_audio_delay_usec"
                self.assertEqual(delay_file.read_text(encoding="utf-8").strip(), "0")
                with daemon._lock:
                    daemon.inbound_airplay_bridge_active = True
                daemon._sync_tv_streaming_lipsync_file()
                self.assertEqual(delay_file.read_text(encoding="utf-8").strip(), "2200000")

                lip_res = daemon.handle_rpc(
                    {
                        "cmd": "tv_streaming_control",
                        "action": "media",
                        "sub_action": "adjust_lipsync",
                        "delta_sec": 0.1,
                    }
                )
                self.assertTrue(lip_res["ok"])
                self.assertAlmostEqual(lip_res["lipsync_delay_sec"], 2.30, places=2)
                self.assertEqual(delay_file.read_text(encoding="utf-8").strip(), "2300000")

                room_res = daemon.handle_rpc(
                    {
                        "cmd": "tv_streaming_control",
                        "action": "media",
                        "sub_action": "adjust_room_sync",
                        "delta_ms": -25,
                    }
                )
                self.assertTrue(room_res["ok"])
                self.assertEqual(room_res["airplay_trim_ms"], -25)

                # 5. Avslutt strømming -> eksplosjonsmodus og 2,2 s leppesynk-forsinkelse nullstilles rent
                home_res = daemon.handle_rpc({"cmd": "tv_streaming_control", "action": "home"})
                self.assertTrue(home_res["ok"])
                self.assertIsNone(daemon.get_status()["tv_streaming"])
                self.assertFalse(daemon.atmosphere.is_cinema_fx_active())
                self.assertFalse(daemon.atmosphere._is_playing_cb())
                self.assertEqual(delay_file.read_text(encoding="utf-8").strip(), "0")
            finally:
                daemon._stop_event.set()
                daemon.video._stop_event.set()

    def test_local_tv_kiosk_extension_hmac_token_bypasses_samesite_strict_safely(self) -> None:
        """Sikrer at lokal MV3 TV-utvidelse (127.0.0.1 + Sec-Fetch-Site: none) kan styre lyd/lys uten SameSite=Strict-cookie, mens cross-site og eksterne LAN-IP-er avvises."""
        import importlib.util
        import sys
        import types
        from unittest import mock
        from flask import Flask

        fake_app_pkg = types.ModuleType("app")
        fake_db_mod = types.ModuleType("app.db")
        fake_db_mod.get_db_conn = lambda: None  # type: ignore[attr-defined]
        fake_hostd_mod = types.ModuleType("app.hostd_client")
        fake_hostd_mod.hostd_rpc = lambda *a, **kw: {}  # type: ignore[attr-defined]

        with mock.patch.dict(
            sys.modules,
            {"app": fake_app_pkg, "app.db": fake_db_mod, "app.hostd_client": fake_hostd_mod},
        ):
            spec = importlib.util.spec_from_file_location("midio_auth_test", REPO_ROOT / "app" / "auth.py")
            assert spec and spec.loader
            auth_mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(auth_mod)

        is_local_tv_kiosk_extension_request = auth_mod.is_local_tv_kiosk_extension_request
        issue_tv_kiosk_token = auth_mod.issue_tv_kiosk_token
        has_verified_local_tv_kiosk_token = auth_mod.has_verified_local_tv_kiosk_token

        app = Flask(__name__)
        app.config["SECRET_KEY"] = "test-secret-key-for-tv-kiosk-hmac-256"

        with app.test_request_context(
            "/api/player/tv/streaming-state",
            base_url="http://127.0.0.1",
            headers={"Sec-Fetch-Site": "none"},
            environ_base={"REMOTE_ADDR": "172.24.1.1"},
        ):
            self.assertTrue(is_local_tv_kiosk_extension_request())
            tok = issue_tv_kiosk_token()
            self.assertTrue(tok.startswith("tvk1|"))

        with app.test_request_context(
            "/api/player/tv/streaming",
            method="POST",
            base_url="http://127.0.0.1",
            headers={"Sec-Fetch-Site": "none", "X-Midio-TV-Kiosk-Token": tok},
            environ_base={"REMOTE_ADDR": "172.24.1.1"},
        ):
            self.assertTrue(has_verified_local_tv_kiosk_token())

        # Cross-site nettside (f.eks. fra åpen fane) må avvises selv fra 127.0.0.1
        with app.test_request_context(
            "/api/player/tv/streaming",
            method="POST",
            base_url="http://127.0.0.1",
            headers={"Sec-Fetch-Site": "cross-site", "X-Midio-TV-Kiosk-Token": tok},
            environ_base={"REMOTE_ADDR": "172.24.1.1"},
        ):
            self.assertFalse(is_local_tv_kiosk_extension_request())
            self.assertFalse(has_verified_local_tv_kiosk_token())

        # Annen maskin på LAN (192.168.16.x) må avvises selv om den forfalsker Host og Sec-Fetch-Site
        with app.test_request_context(
            "/api/player/tv/streaming",
            method="POST",
            base_url="http://127.0.0.1",
            headers={"Sec-Fetch-Site": "none", "X-Midio-TV-Kiosk-Token": tok},
            environ_base={"REMOTE_ADDR": "192.168.16.176"},
        ):
            self.assertFalse(is_local_tv_kiosk_extension_request())
            self.assertFalse(has_verified_local_tv_kiosk_token())

    def test_pulse_lipsync_preload_shim_adds_dynamic_playback_delay_only_on_playback(self) -> None:
        """Kompilerer libmidio_pulse_lipsync.so og verifiserer pa_stream_get_latency@PULSE_0 med dynamisk 2,2 s AirPlay-synk."""
        import os
        import shutil
        import subprocess
        import sys
        from hostd.hooks.run_tv_kiosk import _ensure_pulse_lipsync_preload_so

        cc_bin = shutil.which("gcc") or shutil.which("cc")
        if not cc_bin:
            self.skipTest("Ingen C-kompilator tilgjengelig i testmiljøet")

        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            shim_so = _ensure_pulse_lipsync_preload_so(tpath)
            self.assertIsNotNone(shim_so)
            assert shim_so is not None

            # Bygg en minimal mock av libpulse.so.0 med PULSE_0 symbolversjon
            mock_c = tpath / "mock_pulse.c"
            mock_c.write_text(
                """
#include <stdint.h>
typedef uint64_t pa_usec_t;
struct pa_stream { int dir; };
int pa_stream_get_direction(const struct pa_stream *s) { return s ? s->dir : 0; }
int pa_stream_get_latency(const struct pa_stream *s, pa_usec_t *r_usec, int *neg) {
    if (!s || !r_usec) return -1;
    *r_usec = 42000ULL;
    if (neg) *neg = 0;
    return 0;
}
""",
                encoding="utf-8",
            )
            mock_ver = tpath / "mock_pulse.ver"
            mock_ver.write_text(
                "PULSE_0 { global: pa_stream_get_latency; pa_stream_get_direction; local: *; };\n",
                encoding="utf-8",
            )
            mock_so = tpath / "libmock_pulse.so"
            subprocess.run(
                [cc_bin, "-shared", "-fPIC", f"-Wl,--version-script={mock_ver}", str(mock_c), "-o", str(mock_so)],
                check=True,
            )

            delay_f = tpath / "delay_usec"
            delay_f.write_text("0\n", encoding="utf-8")

            runner_py = f"""
import ctypes, os, time
lib = ctypes.CDLL({str(mock_so)!r}, mode=ctypes.RTLD_GLOBAL)
shim = ctypes.CDLL(None)
class FakeStream(ctypes.Structure):
    _fields_ = [("dir", ctypes.c_int)]
play_s = FakeStream(1)
rec_s = FakeStream(2)
u = ctypes.c_uint64(0)
neg = ctypes.c_int(0)
fn = shim.pa_stream_get_latency
fn.argtypes = [ctypes.POINTER(FakeStream), ctypes.POINTER(ctypes.c_uint64), ctypes.POINTER(ctypes.c_int)]
fn.restype = ctypes.c_int

assert fn(ctypes.byref(play_s), ctypes.byref(u), ctypes.byref(neg)) == 0
d0 = u.value
open({str(delay_f)!r}, "w").write("2200000\\n")
time.sleep(0.16)
assert fn(ctypes.byref(play_s), ctypes.byref(u), ctypes.byref(neg)) == 0
d_play = u.value
assert fn(ctypes.byref(rec_s), ctypes.byref(u), ctypes.byref(neg)) == 0
d_rec = u.value
print(f"{{d0}},{{d_play}},{{d_rec}}")
"""
            env = dict(os.environ)
            env["LD_PRELOAD"] = f"{shim_so}:{mock_so}"
            env["MIDIO_PULSE_DELAY_FILE"] = str(delay_f)
            out = subprocess.check_output([sys.executable, "-c", runner_py], env=env, text=True).strip()
            self.assertEqual(out, "42000,2242000,42000")

    def test_streaming_audio_dropout_hardening_rt_eq_alsa_headroom_and_chromium_buffers(self) -> None:
        """Sikrer RT-prioritet på EQ-kjeden, 1024-kvantelås, ALSA HDMI-headroom, Chromium-lydbuffer og 0 bakgrunnsavbrudd."""
        from hostd.backends.eq_engine import build_pipewire_filter_chain_conf
        from hostd.backends.linux_pi import (
            _PIPEWIRE_QUANTUM_STABILITY_CONF,
            _WIREPLUMBER_ALSA_HEADROOM_CONF,
        )
        from hostd.hooks.run_tv_kiosk import _build_chromium_argv, _write_wlr_mode_lock_script

        # 1. PipeWire EQ filter-chain MÅ laste libpipewire-module-rt (rt.prio = 88) så Widevine aldri sulter ut HDMI-DSP
        eq_conf = build_pipewire_filter_chain_conf(
            node_name="midio_eq_hdmi",
            node_desc="Midio 10-Band EQ (hdmi)",
            target_sink_name="alsa_output.platform-107c701400.hdmi.hdmi-stereo",
            eff_bands=[0.0] * 10,
            preamp_db=0.0,
        )
        self.assertIn("libpipewire-module-rt", eq_conf)
        self.assertIn("rt.prio    = 88", eq_conf)
        self.assertIn("ifexists nofail", eq_conf)

        # 2. PipeWire kvantelås (min-quantum 1024) + WirePlumber vc4-hdmi ALSA-headroom (2048) og null suspend
        self.assertIn("default.clock.min-quantum   = 1024", _PIPEWIRE_QUANTUM_STABILITY_CONF)
        self.assertIn("api.alsa.headroom               = 2048", _WIREPLUMBER_ALSA_HEADROOM_CONF)
        self.assertIn("session.suspend-timeout-seconds = 0", _WIREPLUMBER_ALSA_HEADROOM_CONF)

        # 3. Chromium TV-kiosk bruker --audio-buffer-size=2048 og netlink-vakt uten 30s periodisk wlr-randr-polling
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            argv = _build_chromium_argv(
                chromium_bin="/usr/bin/chromium",
                profile_dir=tpath / "prof",
                cache_dir=tpath / "cache",
            )
            self.assertIn("--audio-buffer-size=2048", argv)
            lock_script = _write_wlr_mode_lock_script(tpath, low_mem=False).read_text(encoding="utf-8")
            self.assertIn("select.select([nl_sock], [], [])", lock_script)
            self.assertNotIn("select.select([nl_sock], [], [], 30.0)", lock_script)

            # 4. Mens Netflix strømmer skal shairport-sync wpctl-helbrederen IKKE kalle wpctl status i bakgrunnen
            daemon = MidioStateEngine(run_dir=tpath / "run", state_dir=tpath / "state", env_mode="dev")
            try:
                daemon.backend.is_simulator = False
                daemon._active_tv_streaming = {"service": "netflix", "name": "Netflix", "tv_audio_mode": "hdmi"}
                with unittest.mock.patch("hostd.daemon.subprocess.run") as mock_run:
                    daemon._tick_inbound_bridge_watchdog()
                    mock_run.assert_not_called()
            finally:
                daemon.shutdown()

    def test_apple_tv_plus_prime_eu_sso_and_zero_trust_qr_device_login(self) -> None:
        """Sikrer støtte for tv.apple.com, regionale Amazon EU-innloggingsdomener (amazon.co.uk) og Zero Trust QR-enhetsinnlogging."""
        from hostd.hooks.run_tv_kiosk import DEFAULT_EXT_DIR

        ext_manifest = json.loads((DEFAULT_EXT_DIR / "manifest.json").read_text(encoding="utf-8"))
        self.assertIn("https://*/*", ext_manifest["host_permissions"])
        rules_data = json.loads((DEFAULT_EXT_DIR / "rules.json").read_text(encoding="utf-8"))
        req_domains = set(rules_data[0]["condition"]["requestDomains"])
        for must_domain in ("amazon.co.uk", "amazon.de", "amazon.se", "apple.com", "cdn-apple.com", "mzstatic.com", "disney.com"):
            self.assertIn(must_domain, req_domains)

        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            daemon = MidioStateEngine(run_dir=tpath / "run", state_dir=tpath / "state", env_mode="dev")
            try:
                daemon.handle_rpc({"cmd": "tv_streaming_control", "action": "open", "service": "prime_video"})
                st = daemon.handle_rpc({"cmd": "tv_streaming_control", "action": "get_media_state"})
                self.assertTrue(st["ok"])
                code = st["device_login_code"]
                self.assertEqual(len(code), 6)
                self.assertIn(f"?tv_login={code}", st["device_login_url"])

                # Feil enhetskode skal avvises
                bad_code = daemon.handle_rpc(
                    {
                        "cmd": "tv_streaming_control",
                        "action": "device_login",
                        "code": "WRONG1",
                        "username": "bruker@eksempel.no",
                        "password": "HemmeligPassord!",
                    }
                )
                self.assertFalse(bad_code["ok"])

                base_seq = int(daemon.poll_tv_remote_events(since_seq=0, wait_sec=0.0)["seq"])
                ok_login = daemon.handle_rpc(
                    {
                        "cmd": "tv_streaming_control",
                        "action": "device_login",
                        "code": code,
                        "username": "bruker@eksempel.no",
                        "password": "HemmeligPassord!",
                    }
                )
                self.assertTrue(ok_login["ok"])

                # SSE/remote-poll skal ALDRI inneholde e-post eller passord – kun engangsbillett-ID!
                polled = daemon.poll_tv_remote_events(since_seq=base_seq, wait_sec=0.0)
                polled_raw = json.dumps(polled)
                self.assertNotIn("HemmeligPassord!", polled_raw)
                self.assertNotIn("bruker@eksempel.no", polled_raw)
                ready_ev = next(
                    ev for ev in polled["events"]
                    if ev.get("type") == "browser_cmd" and ev.get("action") == "device_login_ready"
                )
                ticket = ready_ev["payload"]["ticket"]
                self.assertGreater(len(ticket), 16)

                # Første claim returnerer legitimasjon og sletter den umiddelbart fra RAM (engangsbillett)
                claim1 = daemon.handle_rpc(
                    {"cmd": "tv_streaming_control", "action": "claim_device_login", "ticket": ticket}
                )
                self.assertTrue(claim1["ok"])
                self.assertEqual(claim1["username"], "bruker@eksempel.no")
                self.assertEqual(claim1["password"], "HemmeligPassord!")

                # Gjenbruk av samme billett skal alltid avvises
                claim2 = daemon.handle_rpc(
                    {"cmd": "tv_streaming_control", "action": "claim_device_login", "ticket": ticket}
                )
                self.assertFalse(claim2["ok"])
            finally:
                daemon.shutdown()

    def test_passkey_webauthn_wayland_control_2step_and_https_domain_qr(self) -> None:
        """Sikrer HTTPS QR-lenke (f.eks. midio.f20.be), 2-stegs Passkey-billett med e-post og Wayland wtype-styring av Passkey-dialog."""
        self.assertEqual(
            MidioStateEngine._extract_tls_domain_from_openssl_text(
                "subject=CN=midio.f20.be\nX509v3 Subject Alternative Name:\n    DNS:midio.f20.be\n"
            ),
            "midio.f20.be",
        )
        self.assertEqual(
            MidioStateEngine._extract_tls_domain_from_openssl_text("subject=CN=localhost\n    DNS:localhost, DNS:midio.local\n"),
            "",
        )
        self.assertEqual(MidioStateEngine._sanitize_https_domain("192.168.16.74:443"), "")
        self.assertEqual(MidioStateEngine._sanitize_https_domain("https://midio.f20.be:443/"), "midio.f20.be")

        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            daemon = MidioStateEngine(run_dir=tpath / "run", state_dir=tpath / "state", env_mode="dev")
            try:
                daemon.handle_rpc({"cmd": "tv_streaming_control", "action": "open", "service": "prime_video"})

                # Når brukeren åpner Midio via HTTPS-domene (f.eks. midio.f20.be), skal også TV-ens QR-kode bruke HTTPS-domenet
                st_https = daemon.handle_rpc(
                    {
                        "cmd": "tv_streaming_control",
                        "action": "get_media_state",
                        "preferred_https_host": "midio.f20.be:443",
                    }
                )
                self.assertTrue(st_https["ok"])
                code = st_https["device_login_code"]
                self.assertEqual(st_https["device_login_host"], "midio.f20.be")
                self.assertEqual(st_https["device_login_url"], f"https://midio.f20.be/?tv_login={code}")

                # Påfølgende kall fra lokal TV-kiosk (127.0.0.1 uten preferred_https_host) beholder HTTPS-domenet
                st_kiosk = daemon.handle_rpc({"cmd": "tv_streaming_control", "action": "get_media_state"})
                self.assertEqual(st_kiosk["device_login_url"], f"https://midio.f20.be/?tv_login={code}")

                # 2-stegs Passkey (e-post + login_mode='passkey') leveres kryptert via engangsbillett
                pk_req = daemon.handle_rpc(
                    {
                        "cmd": "tv_streaming_control",
                        "action": "device_login",
                        "code": code,
                        "login_mode": "passkey",
                        "username": "passkey.bruker@eksempel.no",
                    }
                )
                self.assertTrue(pk_req["ok"])
                polled = daemon.poll_tv_remote_events(since_seq=int(pk_req["seq"]) - 1, wait_sec=0.0)
                self.assertNotIn("passkey.bruker@eksempel.no", json.dumps(polled))
                ticket = polled["events"][-1]["payload"]["ticket"]
                claimed = daemon.handle_rpc(
                    {"cmd": "tv_streaming_control", "action": "claim_device_login", "ticket": ticket}
                )
                self.assertTrue(claimed["ok"])
                self.assertEqual(claimed["mode"], "passkey")
                self.assertEqual(claimed["username"], "passkey.bruker@eksempel.no")

                # Når Chromiums innebygde FIDO2 Passkey-dialog er aktiv, skal TV-fjernkontroll og mobil styre Wayland (wtype)
                act_res = daemon.handle_rpc(
                    {
                        "cmd": "tv_streaming_control",
                        "action": "media",
                        "sub_action": "set_webauthn_active",
                        "active": True,
                    }
                )
                self.assertTrue(act_res["ok"])
                self.assertTrue(daemon._is_tv_webauthn_modal_active())

                daemon._handle_cec_remote_key("down")
                daemon._handle_cec_remote_key("back")
                self.assertEqual(daemon._sim_last_wayland_keys[-2:], ["Down", "Escape"])
                self.assertFalse(daemon._is_tv_webauthn_modal_active())

                # Test eksplisitt avbryt-knapp fra mobilmodalen (cancel_webauthn)
                daemon.handle_rpc(
                    {
                        "cmd": "tv_streaming_control",
                        "action": "media",
                        "sub_action": "set_webauthn_active",
                        "active": True,
                    }
                )
                cancel_res = daemon.handle_rpc(
                    {
                        "cmd": "tv_streaming_control",
                        "action": "media",
                        "sub_action": "cancel_webauthn",
                    }
                )
                self.assertTrue(cancel_res["ok"])
                self.assertEqual(daemon._sim_last_wayland_keys[-1], "Escape")
                self.assertFalse(daemon._is_tv_webauthn_modal_active())
            finally:
                daemon.shutdown()


if __name__ == "__main__":
    unittest.main()
