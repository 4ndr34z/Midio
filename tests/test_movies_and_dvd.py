"""Enhets- og integrasjonstester for Filmbibliotek (.mkv, .avi, .mpg, .mp4), Undertekster, DVD-ROM og Kinomodus."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from hostd.backends.movie_engine import (
    MovieEngine,
    convert_ass_to_webvtt,
    convert_srt_or_vtt_to_webvtt,
    is_optical_disc_image,
    parse_movie_filename,
)
from hostd.hooks.manage_audiobook_nas import MOUNT_TARGETS, _resolve_target_point


def _has_ffmpeg() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


class MovieFilenameAndSubtitleTests(unittest.TestCase):
    def test_smart_movie_and_series_filename_parsing(self) -> None:
        root = Path("/tmp/movies")
        m1 = parse_movie_filename(root / "The.Matrix.1999.1080p.BluRay.x264-GROUP.mkv", root)
        self.assertEqual(m1["title"], "The Matrix")
        self.assertEqual(m1["year"], 1999)
        self.assertFalse(m1["is_series"])
        self.assertEqual(m1["format_badge"], "MKV")
        self.assertEqual(m1["quality_badge"], "1080p")

        s1 = parse_movie_filename(root / "Fleksnes.S01E02.Radioten.720p.DVDRip.avi", root)
        self.assertTrue(s1["is_series"])
        self.assertEqual(s1["series_title"], "Fleksnes")
        self.assertEqual(s1["season_num"], 1)
        self.assertEqual(s1["episode_num"], 2)
        self.assertEqual(s1["episode_title"], "Radioten")
        self.assertEqual(s1["format_badge"], "AVI")

    def test_srt_and_ass_to_webvtt_with_seek_offset(self) -> None:
        srt = (
            "1\r\n"
            "00:00:01,000 --> 00:00:03,500\r\n"
            "Hei på deg – æøå!\r\n\r\n"
            "2\r\n"
            "00:00:05,250 --> 00:00:08,000\r\n"
            "Andre replikk i filmen.\r\n"
        )
        vtt_0 = convert_srt_or_vtt_to_webvtt(srt, start_offset_sec=0.0)
        self.assertTrue(vtt_0.startswith("WEBVTT\n"))
        self.assertIn("00:00:01.000 --> 00:00:03.500", vtt_0)
        self.assertIn("Hei på deg – æøå!", vtt_0)

        # Ved spoling til 4.0s skal første replikk droppes og andre replikk forskyves til 00:00:01.250 -> 00:00:04.000
        vtt_seek = convert_srt_or_vtt_to_webvtt(srt, start_offset_sec=4.0)
        self.assertNotIn("Hei på deg", vtt_seek)
        self.assertIn("00:00:01.250 --> 00:00:04.000", vtt_seek)
        self.assertIn("Andre replikk i filmen.", vtt_seek)

        ass = (
            "[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:00:10.00,0:00:13.50,Default,,0,0,0,,{\\i1}Norsk ASS-tekst{\\i0}\\NLinje 2\n"
        )
        ass_vtt = convert_ass_to_webvtt(ass, start_offset_sec=8.0)
        self.assertIn("00:00:02.000 --> 00:00:05.500", ass_vtt)
        self.assertIn("Norsk ASS-tekst\nLinje 2", ass_vtt)

    def test_lsdvd_commercial_disc_parser(self) -> None:
        sample = """Disc Title: FLAKLYPA_GRAND_PRIX
Title: 01, Length: 00:00:29.000 Chapters: 01, Cells: 01, Audio streams: 01, Subpictures: 00
Title: 02, Length: 01:28:15.120 Chapters: 18, Cells: 20, Audio streams: 02, Subpictures: 03
Title: 03, Length: 00:12:40.000 Chapters: 04, Cells: 04, Audio streams: 01, Subpictures: 01
Longest track: 02
"""
        parsed = MovieEngine.parse_lsdvd_output(sample)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed["title"], "Flaklypa Grand Prix")
        self.assertEqual(parsed["main_title_num"], 2)
        self.assertEqual(len(parsed["titles"]), 3)
        self.assertEqual(parsed["main_duration_sec"], 1 * 3600 + 28 * 60 + 15)
        # Korte bonusspor (< 60s) skal vise sekunder («29 sek»), aldri «0 min»
        self.assertIn("29 sek", parsed["titles"][0]["label"])
        self.assertNotIn("0 min", parsed["titles"][0]["label"])
        self.assertTrue(parsed["titles"][1]["is_main"])
        self.assertIn("Flaklypa Grand Prix", parsed["titles"][1]["label"])

    def test_nas_hook_movies_target_whitelisted(self) -> None:
        self.assertIn("movies", MOUNT_TARGETS)
        key, mp = _resolve_target_point("movies")
        self.assertEqual(key, "movies")
        self.assertEqual(mp, Path("/var/lib/midio/movies-nas"))


@unittest.skipUnless(_has_ffmpeg(), "Krever ffmpeg og ffprobe på testmaskinen")
class MovieEngineMultiFormatAndStreamingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.run_dir = self.base / "run"
        self.state_dir = self.base / "state"
        self.movies_dir = self.base / "movies"
        self.nas_dir = self.base / "movies-nas"
        self.posters_dir = self.base / "posters"
        self.movies_dir.mkdir(parents=True)
        self.nas_dir.mkdir(parents=True)

        # 1. Generer Matroska (.mkv) med H.264 + 2 lydspor (nor/eng) + innebygd SRT-undertekst
        srt_emb = self.base / "emb.srt"
        srt_emb.write_text("1\n00:00:00,300 --> 00:00:02,200\nInnebygd MKV-undertekst!\n", encoding="utf-8")
        self.mkv_path = self.movies_dir / "Kon-Tiki.2012.1080p.BluRay.x264.mkv"
        subprocess.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc=duration=2.5:size=320x180:rate=15",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=2.5",
                "-f", "lavfi", "-i", "sine=frequency=660:duration=2.5",
                "-i", str(srt_emb),
                "-map", "0:v:0", "-map", "1:a:0", "-map", "2:a:0", "-map", "3:s:0",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "ac3", "-b:a", "128k",
                "-c:s", "srt",
                "-metadata:s:a:0", "language=nor",
                "-metadata:s:a:1", "language=eng",
                "-metadata:s:s:0", "language=nor",
                str(self.mkv_path),
            ],
            check=True,
        )

        # 2. Generer AVI (.avi) med MPEG-4 (Xvid-stil) + ekstern CP1252 nordisk .srt
        self.avi_path = self.movies_dir / "Olsenbanden.1969.DVDRip.XviD.avi"
        subprocess.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc=duration=2.2:size=320x240:rate=15",
                "-f", "lavfi", "-i", "sine=frequency=330:duration=2.2",
                "-c:v", "mpeg4", "-q:v", "6",
                "-c:a", "aac", "-b:a", "96k",
                str(self.avi_path),
            ],
            check=True,
        )
        ext_srt = self.movies_dir / "Olsenbanden.1969.DVDRip.XviD.no.srt"
        ext_srt.write_bytes(
            "1\r\n00:00:00,400 --> 00:00:02,000\r\nEgon har en plan på Kjøkkenet – ÆØÅ!\r\n".encode("cp1252")
        )

        # 3. Generer MPEG-2 (.mpg) på NAS-mappen
        self.mpg_path = self.nas_dir / "Flaklypa.Grand.Prix.1975.mpg"
        subprocess.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc=duration=2.2:size=352x288:rate=25",
                "-f", "lavfi", "-i", "sine=frequency=520:duration=2.2",
                "-c:v", "mpeg2video", "-b:v", "600k",
                "-c:a", "mp2", "-b:a", "128k",
                str(self.mpg_path),
            ],
            check=True,
        )

        # 4. Generer nettleser-native H.264/AAC .mp4 som TV-serie (S01E01 & S01E02)
        for ep_n, ep_name in ((1, "Blodgiveren"), (2, "Radioten")):
            mp4_p = self.movies_dir / f"Fleksnes.S01E0{ep_n}.{ep_name}.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "color=c=navy:s=320x180:d=2.0:r=15",
                    "-f", "lavfi", "-i", "sine=frequency=400:duration=2.0",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "96k",
                    str(mp4_p),
                ],
                check=True,
            )

        # 5. Zero Trust sikkerhetstest: symlink som peker utenfor filmroten skal ignoreres og blokkeres!
        outside_secret = self.base / "outside_secret.mp4"
        outside_secret.write_bytes(b"not_allowed")
        os.symlink(outside_secret, self.movies_dir / "escape_link.mp4")

        self.engine = MovieEngine(
            run_dir=self.run_dir,
            state_dir=self.state_dir,
            local_root=self.movies_dir,
            nas_root=self.nas_dir,
            posters_dir=self.posters_dir,
            is_simulator=True,
            enable_stream_server=True,
            enable_dvd_poller=False,
        )

    def tearDown(self) -> None:
        self.engine.close()
        self.tmp.cleanup()

    def _read_stream_over_unix_sock(self, req: dict) -> tuple[dict, bytes]:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(20.0)
            s.connect(str(self.engine.stream_sock_path))
            s.sendall((json.dumps(req) + "\n").encode("utf-8"))
            buf = b""
            while b"\n" not in buf:
                chunk = s.recv(4096)
                if not chunk:
                    break
                buf += chunk
            hdr_line, rest = buf.split(b"\n", 1)
            chunks = [rest]
            while True:
                data = s.recv(32768)
                if not data:
                    break
                chunks.append(data)
        return json.loads(hdr_line.decode("utf-8")), b"".join(chunks)

    def test_multiformat_catalog_series_subtitles_and_security(self) -> None:
        movies = self.engine.scan_now(reason="unit_test")
        # 5 ekte videofiler (MKV, AVI, MPG, 2x MP4) – symlinken utenfor roten skal være avvist!
        self.assertEqual(len(movies), 5)
        self.assertFalse(self.engine.is_safe_media_path(self.movies_dir / "escape_link.mp4"))

        snap = self.engine.get_catalog_snapshot(profile_slug="felles")
        self.assertEqual(len(snap["series"]), 1)
        self.assertEqual(snap["series"][0]["title"], "Fleksnes")
        self.assertEqual(len(snap["series"][0]["episodes"]), 2)

        by_fmt = {m["format_badge"]: m for m in snap["movies"] if not m["is_series"]}
        self.assertIn("MKV", by_fmt)
        self.assertIn("AVI", by_fmt)
        self.assertIn("MPEG", by_fmt)

        mkv_mov = by_fmt["MKV"]
        self.assertEqual(mkv_mov["title"], "Kon-Tiki")
        self.assertEqual(mkv_mov["year"], 2012)
        self.assertEqual(len(mkv_mov["audio_tracks"]), 2)
        self.assertIn("Norsk", mkv_mov["audio_tracks"][0]["label"])
        self.assertIn("Engelsk", mkv_mov["audio_tracks"][1]["label"])

        # Test uthenting av innebygd MKV-undertekst som WebVTT
        emb_sub_key = mkv_mov["subtitle_tracks"][0]["key"]
        emb_vtt = self.engine.extract_subtitle_vtt(mkv_mov["uid"], emb_sub_key, start_sec=0.0)
        self.assertIsNotNone(emb_vtt)
        self.assertIn("Innebygd MKV-undertekst!", emb_vtt or "")

        # Test uthenting av ekstern CP1252 .srt på AVI-filen med norske tegn (ÆØÅ)
        avi_mov = by_fmt["AVI"]
        ext_sub_key = avi_mov["subtitle_tracks"][0]["key"]
        ext_vtt = self.engine.extract_subtitle_vtt(avi_mov["uid"], ext_sub_key, start_sec=0.0)
        self.assertIsNotNone(ext_vtt)
        self.assertIn("Kjøkkenet – ÆØÅ!", ext_vtt or "")

        # Test direkte MP4-flagg på H.264/AAC MP4
        mp4_ep = next(m for m in snap["movies"] if m["is_series"])
        self.assertTrue(mp4_ep["browser_direct_ok"])

    def test_live_ffmpeg_browser_streaming_remux_and_transcode(self) -> None:
        self.engine.scan_now(reason="stream_test")
        snap = self.engine.get_catalog_snapshot()
        by_fmt = {m["format_badge"]: m for m in snap["movies"] if not m["is_series"]}

        # 1. MKV (H.264 + AC3) -> skal bruke lynrask tapsfri video-remux (-c:v copy -c:a aac)
        hdr_mkv, bytes_mkv = self._read_stream_over_unix_sock(
            {"kind": "movie", "movie_uid": by_fmt["MKV"]["uid"], "start_sec": 0, "audio_idx": 1}
        )
        self.assertTrue(hdr_mkv["ok"])
        self.assertEqual(hdr_mkv["mode"], "remux")
        self.assertGreater(len(bytes_mkv), 2048)
        self.assertIn(b"ftyp", bytes_mkv[:64])
        self.assertIn(b"moof", bytes_mkv)

        # 2. AVI (MPEG-4/Xvid) -> skal automatisk transkodes til H.264/AAC fragmentert MP4
        hdr_avi, bytes_avi = self._read_stream_over_unix_sock(
            {"kind": "movie", "movie_uid": by_fmt["AVI"]["uid"], "start_sec": 0.5, "audio_idx": 0}
        )
        self.assertTrue(hdr_avi["ok"])
        self.assertEqual(hdr_avi["mode"], "transcode")
        self.assertGreater(len(bytes_avi), 2048)
        self.assertIn(b"ftyp", bytes_avi[:64])
        self.assertIn(b"moof", bytes_avi)

        # 3. MPEG-2 (.mpg) -> skal automatisk transkodes til H.264/AAC fragmentert MP4
        hdr_mpg, bytes_mpg = self._read_stream_over_unix_sock(
            {"kind": "movie", "movie_uid": by_fmt["MPEG"]["uid"], "start_sec": 0, "audio_idx": 0}
        )
        self.assertTrue(hdr_mpg["ok"])
        self.assertEqual(hdr_mpg["mode"], "transcode")
        self.assertGreater(len(bytes_mpg), 2048)
        self.assertIn(b"ftyp", bytes_mpg[:64])

    def test_profile_isolated_resume_progress_and_dvd_mkv_rip(self) -> None:
        self.engine.scan_now(reason="prog_test")
        snap = self.engine.get_catalog_snapshot(profile_slug="felles")
        mkv_uid = next(m["uid"] for m in snap["movies"] if m["format_badge"] == "MKV")

        self.engine.save_progress(
            profile_slug="andreas",
            movie_uid=mkv_uid,
            position_sec=42,
            duration_sec=120,
            audio_idx=1,
            sub_key="emb_0",
        )
        snap_andreas = self.engine.get_catalog_snapshot(profile_slug="andreas")
        snap_felles = self.engine.get_catalog_snapshot(profile_slug="felles")
        self.assertEqual(len(snap_andreas["continue_watching"]), 1)
        self.assertEqual(snap_andreas["continue_watching"][0]["progress"]["position_sec"], 42)
        self.assertEqual(len(snap_felles["continue_watching"]), 0)

        # Når >= 93 % er sett, markeres filmen som ferdig sett (completed=True) og tas ut av "Fortsett å se"
        self.engine.save_progress(profile_slug="andreas", movie_uid=mkv_uid, position_sec=116, duration_sec=120)
        snap_done = self.engine.get_catalog_snapshot(profile_slug="andreas")
        self.assertEqual(len(snap_done["continue_watching"]), 0)
        done_mov = next(m for m in snap_done["movies"] if m["uid"] == mkv_uid)
        self.assertTrue(done_mov["progress"]["completed"])

        # Test 1-klikks tapsfri DVD (MPEG-2) -> .mkv-ripping inn i filmbiblioteket
        rip_res = self.engine.start_dvd_rip(
            title_num=1,
            custom_title="Rippet DVD Klassiker (1985)",
            source_override=self.mpg_path,
            duration_override_sec=2,
        )
        self.assertTrue(rip_res["ok"])
        for _ in range(40):
            st = self.engine.get_dvd_rip_status()
            if not st["active"]:
                break
            time.sleep(0.15)
        final_rip = self.engine.get_dvd_rip_status()
        self.assertFalse(final_rip["active"])
        self.assertEqual(final_rip["error"], "")
        self.assertEqual(final_rip["percent"], 100)
        ripped_file = self.movies_dir / "Rippet DVD Klassiker (1985).mkv"
        self.assertTrue(ripped_file.is_file())
        self.assertGreater(ripped_file.stat().st_size, 2048)

    def test_daemon_tv_playback_and_cinema_lights_override(self) -> None:
        from hostd.daemon import MidioStateEngine

        os.environ["MIDIO_SIMULATOR"] = "1"
        daemon_engine = MidioStateEngine(run_dir=self.base / "d_run", state_dir=self.base / "d_state", env_mode="dev")
        try:
            shutil.copyfile(self.mkv_path, daemon_engine.movies.local_root / self.mkv_path.name)
            daemon_engine.movies.scan_now(reason="daemon_test")
            cat = daemon_engine.handle_rpc({"cmd": "movies_catalog", "profile_slug": "felles"})
            self.assertTrue(cat["ok"])
            uid = cat["movies"][0]["uid"]

            # Start film på HDMI-TV med Kinomodus aktivert
            play_res = daemon_engine.handle_rpc(
                {
                    "cmd": "movies_play_tv",
                    "kind": "movie",
                    "movie_uid": uid,
                    "profile_slug": "felles",
                    "start_sec": 30,
                    "cinema_lights": True,
                    "tv_audio_mode": "hdmi",
                    "admin_bypass": True,
                }
            )
            self.assertTrue(play_res["ok"])
            self.assertEqual(daemon_engine.source, "video")
            self.assertTrue(daemon_engine.atmosphere.status()["cinema_override_active"])
            self.assertEqual(daemon_engine.atmosphere._cinema_bri_pct, 18)

            # Pause skal løfte Kinomodus-lyset mykt til 38 %
            pause_res = daemon_engine.handle_rpc({"cmd": "movies_control_tv", "action": "toggle_pause"})
            self.assertTrue(pause_res["ok"])
            self.assertEqual(daemon_engine.atmosphere._cinema_bri_pct, 38)

            # Stopp skal avslutte Kinomodus og lagre fremdriften på profilen
            daemon_engine.handle_rpc({"cmd": "movies_control_tv", "action": "stop"})
            self.assertFalse(daemon_engine.atmosphere.status()["cinema_override_active"])
            saved_prog = daemon_engine.movies.get_profile_progress("felles").get(uid)
            self.assertIsNotNone(saved_prog)
            self.assertEqual(saved_prog["position_sec"], 30)

            # Status-endepunktet skal eksponere live DVD-tilstand direkte (slik at forsiden oppdateres uten manuell skann)
            st_now = daemon_engine.get_status()
            self.assertIn("dvd", st_now)
            self.assertIn("dvd_rip", st_now)

            # DVD-avspilling på HDMI-TV: lsdvd Tittel 1 skal sendes som 0-indeksert dvd://0 til mpv stream_dvdnav
            daemon_engine.movies._dvd_disc = {
                "raw_label": "TERMINATOR_3",
                "title": "Terminator 3",
                "main_title_num": 1,
                "main_duration_sec": 6280,
                "titles": [{"title_num": 1, "duration_sec": 6280, "chapters": 33, "label": "Tittel 1"}],
                "audio_tracks": [{"idx": 0, "mpv_aid": 1, "codec": "ac3", "lang": "eng", "label": "Engelsk"}],
                "subtitle_tracks": [{"key": "bmp_11", "mpv_sid": 12, "lang": "nor", "label": "Norsk (DVD)", "is_bitmap": True}],
            }
            self.assertTrue(daemon_engine.movies.is_optical_dvd_active())
            captured_targets: list[str] = []
            captured_kwargs: list[dict] = []
            orig_play_target = daemon_engine.video.play_movie_target

            def _spy_play_target(target: str, **kwargs):
                captured_targets.append(target)
                captured_kwargs.append(dict(kwargs))
                return orig_play_target(target, **kwargs)

            # 1) Standard (airplay_lipsync): Når eksterne AirPlay 2-rom og HDMI-TV er valgt,
            #    skal både AirPlay 2 Master-synk og mpv leppesynk (-2.20s) aktiveres automatisk!
            sync_bus_calls: list[bool] = []
            orig_set_sync = daemon_engine.backend.set_owntone_sync_bus_active
            daemon_engine.backend.set_owntone_sync_bus_active = lambda active: (sync_bus_calls.append(bool(active)) or True)  # type: ignore[method-assign]
            daemon_engine.backend.has_selected_hdmi_speaker = lambda: True  # type: ignore[method-assign]
            daemon_engine.backend._is_pipewire_bus_active = lambda: True  # type: ignore[attr-defined]
            daemon_engine.airplay_sender.is_available = lambda: True  # type: ignore[method-assign]
            daemon_engine.airplay_sender.has_selected_remote_speakers = lambda: True  # type: ignore[method-assign]
            daemon_engine.airplay_sender.has_local_sync_output = lambda: True  # type: ignore[method-assign]
            daemon_engine.airplay_sender.set_local_sync_output = lambda **kw: True  # type: ignore[method-assign]

            daemon_engine.movies.update_config({"tv_audio_mode": "airplay_lipsync"})
            daemon_engine.video.play_movie_target = _spy_play_target  # type: ignore[method-assign]
            dvd_play_res = daemon_engine.handle_rpc(
                {
                    "cmd": "movies_play_tv",
                    "kind": "dvd",
                    "dvd_title": 1,
                    "sub_key": "bmp_11",
                    "profile_slug": "felles",
                    "admin_bypass": False,
                }
            )
            self.assertTrue(dvd_play_res["ok"])
            self.assertEqual(captured_targets, ["dvd://0"])
            self.assertEqual(captured_kwargs[0]["volume"], 100)
            self.assertFalse(captured_kwargs[0]["muted"])
            self.assertAlmostEqual(captured_kwargs[0]["audio_delay_sec"], -2.20, places=2)
            self.assertEqual(daemon_engine._active_engine_targets(), (True, False))
            self.assertIn(True, sync_bus_calls)
            self.assertEqual(daemon_engine.get_status()["tv_movie"]["title"], "Terminator 3")
            self.assertTrue(daemon_engine.get_status()["tv_movie"]["airplay_active"])

            # 2) Bytte til ren TV-lyd ("hdmi") skal slå av owntone_sync_bus og nullstille forsinkelsen (0.0s)
            sync_bus_calls.clear()
            daemon_engine.backend.set_owntone_sync_bus_active = lambda active: (sync_bus_calls.append(bool(active)) or orig_set_sync(active))  # type: ignore[method-assign]
            sw_res = daemon_engine.handle_rpc({"cmd": "movies_control_tv", "action": "set_tv_audio_mode", "tv_audio_mode": "hdmi"})
            self.assertTrue(sw_res["ok"])
            self.assertEqual(daemon_engine._active_engine_targets(), (False, True))
            self.assertIn(False, sync_bus_calls)
            self.assertEqual(daemon_engine.get_status()["tv_movie"]["audio_delay_sec"], 0.0)

            # 3) Eksplosjonslys under film: slå av/på via movies_control_tv og test nettleser-eksplosjonspuls
            self.assertTrue(daemon_engine.atmosphere.status()["cinema_fx_enabled"])
            fx_off = daemon_engine.handle_rpc({"cmd": "movies_control_tv", "action": "set_cinema_fx", "enabled": False})
            self.assertTrue(fx_off["ok"])
            self.assertFalse(daemon_engine.atmosphere.status()["cinema_fx_enabled"])
            fx_on = daemon_engine.handle_rpc({"cmd": "movies_control_tv", "action": "set_cinema_fx", "enabled": True})
            self.assertTrue(fx_on["ok"])
            self.assertTrue(daemon_engine.atmosphere.status()["cinema_fx_enabled"])

            pulse_res = daemon_engine.handle_rpc({"cmd": "movies_fx_pulse", "fx_kind": "explosion", "strength": 0.92})
            self.assertTrue(pulse_res["ok"])
            self.assertTrue(pulse_res["fx"]["hit"])
            self.assertEqual(pulse_res["fx"]["fx_kind"], "explosion")
        finally:
            daemon_engine.movies.close()

    def test_mobile_hls_streaming_and_signed_media_token(self) -> None:
        import sys
        import types

        try:
            import psycopg as _psycopg_mod  # noqa: F401
            import psycopg_pool as _psycopg_pool_mod  # noqa: F401
        except ModuleNotFoundError:
            fake_pg = types.ModuleType("psycopg")
            fake_rows = types.ModuleType("psycopg.rows")
            fake_rows.dict_row = object()  # type: ignore[attr-defined]
            fake_pg.rows = fake_rows  # type: ignore[attr-defined]
            fake_pool = types.ModuleType("psycopg_pool")
            fake_pool.ConnectionPool = object  # type: ignore[attr-defined]
            sys.modules["psycopg"] = fake_pg
            sys.modules["psycopg.rows"] = fake_rows
            sys.modules["psycopg_pool"] = fake_pool

        from flask import Flask
        from app.auth import issue_media_stream_token, verify_media_stream_token
        from app.services.movies import rewrite_hls_playlist_urls

        self.engine.scan_now(reason="hls_test")
        snap = self.engine.get_catalog_snapshot()
        by_fmt = {m["format_badge"]: m for m in snap["movies"] if not m["is_series"]}

        # Test HLS på både MKV (H.264 remux) og AVI (transcode til H.264 Main@L4.1 MPEG-TS)
        for badge in ("MKV", "AVI"):
            sid = f"hls_test_{badge.lower()}_01"
            res = self.engine.ensure_hls_playlist(
                {
                    "kind": "movie",
                    "sid": sid,
                    "movie_uid": by_fmt[badge]["uid"],
                    "start_sec": 0,
                    "audio_idx": 0,
                }
            )
            self.assertTrue(res["ok"], msg=f"HLS feilet for {badge}: {res}")
            self.assertIn("#EXTM3U", res["m3u8"])
            self.assertIn("seg_00000.ts", res["m3u8"])
            seg_path = self.engine.hls_root / sid / "seg_00000.ts"
            self.assertTrue(seg_path.is_file())
            self.assertGreater(seg_path.stat().st_size, 1024)

            app = Flask(__name__)
            app.config["SECRET_KEY"] = "unit-test-secret-key-for-mobile-hls"
            with app.app_context():
                tok = issue_media_stream_token(ttl_sec=600)
                self.assertTrue(verify_media_stream_token(tok))
                self.assertFalse(verify_media_stream_token(tok + "tamper"))

            rewritten = rewrite_hls_playlist_urls(res["m3u8"], sid=sid, mt_token=tok)
            self.assertIn("#EXT-X-START:TIME-OFFSET=0,PRECISE=YES", rewritten)
            self.assertIn(f"/api/player/movies/hls/{sid}/seg_00000.ts?mt=", rewritten)
            self.assertTrue(self.engine.touch_hls_segment(sid, "seg_00000.ts"))
            self.engine.stop_hls_session(sid)
            self.assertFalse((self.engine.hls_root / sid).exists())

    def test_cinema_explosion_detector_and_light_actions(self) -> None:
        from hostd.backends.atmosphere import (
            AtmosphereEngine,
            CINEMA_CALM_PALETTE,
            CINEMA_EXPLOSION_PEAK_PALETTE,
            CinemaExplosionDetector,
            build_wled_cinema_fx_packet,
        )

        det = CinemaExplosionDetector()
        t = 100.0
        # 1. Rolig dialogscene (moderat mellomtone, lav sub-bass, -24 dB VU) -> ingen eksplosjon!
        for seq in range(1, 15):
            t += 0.05
            calm_snap = {
                "seq": seq,
                "spectrum": [0.10] * 4 + [0.35] * 10 + [0.18] * 10,
                "vu_l_db": -24.0,
                "vu_r_db": -24.0,
                "peak_l_db": -18.0,
                "peak_r_db": -18.0,
            }
            st_calm = det.update(calm_snap, t)
            self.assertFalse(st_calm["hit"])
            self.assertEqual(st_calm["fx_kind"], "calm")

        # 2. Brå eksplosjon (kraftig sub-bass LFE-hopp + dB-topp til -2.0 dB) -> skal trigge umiddelbart!
        t += 0.35
        blast_snap = {
            "seq": 20,
            "spectrum": [0.92, 0.90, 0.86, 0.80] + [0.72] * 10 + [0.45] * 10,
            "vu_l_db": -5.5,
            "vu_r_db": -5.5,
            "peak_l_db": -1.8,
            "peak_r_db": -2.0,
        }
        st_blast = det.update(blast_snap, t)
        self.assertTrue(st_blast["hit"])
        self.assertEqual(st_blast["fx_kind"], "explosion")
        self.assertEqual(st_blast["palette"], CINEMA_EXPLOSION_PEAK_PALETTE)
        self.assertGreater(st_blast["flash"], 0.6)

        # Verifiser 0 ms Hue/Home Assistant blaff etterfulgt av myk tilbakevending til 18 % kinolys
        r_state: dict = {}
        c_act, w_act = AtmosphereEngine._compute_cinema_fx_actions(
            fx=st_blast,
            now=t,
            base_bri_pct=18,
            intensity_pct=90,
            state=r_state,
        )
        self.assertIsNotNone(c_act)
        self.assertIsNotNone(w_act)
        assert c_act is not None
        self.assertEqual(c_act["transition_s"], 0.0)
        self.assertGreaterEqual(c_act["bri_pct"], 65)

        # Når eksplosjonen og romlingen har lagt seg, skal lyset tones mykt tilbake til 18 % CINEMA_CALM_PALETTE
        st_after = {"hit": False, "hit_count": st_blast["hit_count"], "fx_kind": "calm", "flash": 0.02, "rumble": 0.02, "palette": CINEMA_CALM_PALETTE}
        c_back, _w_back = AtmosphereEngine._compute_cinema_fx_actions(
            fx=st_after,
            now=t + 0.85,
            base_bri_pct=18,
            intensity_pct=90,
            state=r_state,
        )
        self.assertIsNotNone(c_back)
        assert c_back is not None
        self.assertEqual(c_back["bri_pct"], 18)
        self.assertEqual(c_back["palette"], CINEMA_CALM_PALETTE)

        # Verifiser WLED sjokkbølge-pakke
        pkt = build_wled_cinema_fx_packet((217, 119, 6), st_blast, led_count=30, base_bri_pct=18, intensity_pct=90)
        self.assertEqual(len(pkt), 2 + 30 * 3)

    def test_usb_cd_never_runs_vbus_recover_when_dvd_engine_owns_optical_drive(self) -> None:
        import threading
        from hostd.backends.usb_cd import UsbCdController

        shared_lock = threading.RLock()
        dvd_busy = {"active": True}
        cd_ctrl = UsbCdController(
            run_dir=self.run_dir,
            state_dir=self.state_dir,
            is_simulator=False,
            is_busy_cb=lambda: dvd_busy["active"],
            dev_io_lock=shared_lock,
        )
        try:
            self.assertTrue(cd_ctrl._is_external_busy())
            self.assertIsNone(cd_ctrl._read_disc_toc("/dev/sr0"))
            self.assertFalse(cd_ctrl._try_auto_vbus_recover(force=False))
        finally:
            cd_ctrl.shutdown()

    def test_dvd_ffmpeg_stream_and_hls_commands_use_progressive_16x9_and_nonblocking_overlay(self) -> None:
        from hostd.backends.dvd_nav_pipe import (
            make_dummy_dvdsub_pack,
            resolve_dvd_audio_stream_hex,
            resolve_dvd_sub_stream_int,
        )

        cmd_hls, mode_hls = self.engine.build_ffmpeg_hls_command(
            out_dir=self.run_dir / "movie_hls" / "hls_test_dvd123",
            kind="dvd",
            dvd_title=1,
            start_sec=0.0,
            audio_idx=0,
            burn_sub_key="bmp_11",
            use_dvd_pipe=False,
        )
        self.assertEqual(mode_hls, "transcode")
        joined_hls = " ".join(cmd_hls)
        self.assertIn("yadif=0:-1:0", joined_hls)
        self.assertIn("scale2ref", joined_hls)
        self.assertIn("overlay=eof_action=pass:repeatlast=0", joined_hls)
        self.assertIn("-hls_time 3", joined_hls)
        self.assertIn("aresample=async=1:min_hard_comp=0.100", joined_hls)
        self.assertNotIn("+igndts", joined_hls)

        # Verifiser tapsfri libdvdnav MPEG-PS rør-modus (omgår FFmpeg 7.1 dvdvideo VOBU-rammetap)
        self.engine._dvd_disc = {
            "title": "Terminator 3",
            "main_title_num": 1,
            "audio_tracks": [
                {"idx": 0, "stream_id": "0x80", "codec": "ac3", "lang": "eng"},
                {"idx": 1, "stream_id": "0x81", "codec": "ac3", "lang": "cze"},
            ],
            "subtitle_tracks": [
                {"key": "bmp_11", "stream_id": "0x2b", "codec": "dvd_subtitle", "lang": "nor", "is_bitmap": True},
            ],
        }
        self.assertEqual(resolve_dvd_audio_stream_hex(self.engine._dvd_disc, 0), "0x80")
        self.assertEqual(resolve_dvd_audio_stream_hex(self.engine._dvd_disc, 1), "0x81")
        self.assertEqual(resolve_dvd_sub_stream_int(self.engine._dvd_disc, "bmp_11"), 0x2B)

        cmd_pipe_hls, mode_pipe_hls = self.engine.build_ffmpeg_hls_command(
            out_dir=self.run_dir / "movie_hls" / "hls_test_pipe123",
            kind="dvd",
            dvd_title=1,
            start_sec=120.0,
            audio_idx=0,
            burn_sub_key="bmp_11",
            use_dvd_pipe=True,
        )
        self.assertEqual(mode_pipe_hls, "transcode")
        joined_pipe = " ".join(cmd_pipe_hls)
        self.assertIn("-f mpeg -probesize 6M -analyzeduration 6M -i pipe:0", joined_pipe)
        self.assertIn("[0:#0x2b][base]scale2ref", joined_pipe)
        self.assertIn("-map 0:#0x80?", joined_pipe)
        self.assertNotIn("-f dvdvideo", joined_pipe)

        dummy_spu = make_dummy_dvdsub_pack(0x2B)
        self.assertEqual(len(dummy_spu), 2048)

        cmd_fmp4, mode_fmp4 = self.engine.build_ffmpeg_stream_command(
            kind="dvd",
            dvd_title=1,
            start_sec=0.0,
            audio_idx=0,
            burn_sub_key="",
            use_dvd_pipe=True,
        )
        self.assertEqual(mode_fmp4, "transcode")
        joined_fmp4 = " ".join(cmd_fmp4)
        self.assertIn("yadif=0:-1:0,scale=trunc(iw*sar/2)*2:ih,setsar=1", joined_fmp4)
        self.assertIn("-f mpeg -probesize 6M -analyzeduration 6M -i pipe:0", joined_fmp4)
        self.assertIn("aresample=async=1:min_hard_comp=0.100", joined_fmp4)

    def test_dvd_browser_stream_handoff_and_fullscreen_controls_wiring(self) -> None:
        """Frigjør aktiv DVD-nettleserstrøm ved overgang til TV, og sikrer fullskjerm- og kontroll-kobling i UI."""
        repo_root = Path(__file__).resolve().parents[1]
        dummy_dir = self.engine.hls_root / "hls_dvd_old_01"
        dummy_dir.mkdir(parents=True, exist_ok=True)
        dummy_proc = subprocess.Popen(["sleep", "30"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            with self.engine._dvd_lock:
                self.engine._dvd_active_streams = 1
            with self.engine._lock:
                self.engine._hls_sessions["hls_dvd_old_01"] = {
                    "sid": "hls_dvd_old_01",
                    "spec_sig": "dvd::1:0.0:0::0",
                    "mode": "transcode",
                    "dir": dummy_dir,
                    "proc": dummy_proc,
                    "is_dvd": True,
                    "sigstopped": False,
                    "last_seg_idx": 0,
                    "highest_seg_idx": 0,
                    "last_access_mono": time.monotonic(),
                }
            self.engine.stop_all_dvd_browser_streams()
            self.assertNotIn("hls_dvd_old_01", self.engine._hls_sessions)
            self.assertEqual(self.engine._dvd_active_streams, 0)
            self.assertIsNotNone(dummy_proc.poll())
        finally:
            if dummy_proc.poll() is None:
                dummy_proc.kill()
                dummy_proc.wait(timeout=2)

        index_html = (repo_root / "app" / "templates" / "index.html").read_text(encoding="utf-8")
        app_js = (repo_root / "app" / "static" / "js" / "app.js").read_text(encoding="utf-8")
        main_css = (repo_root / "app" / "static" / "css" / "main.css").read_text(encoding="utf-8")

        self.assertIn('id="movie-cinema-card"', index_html)
        self.assertIn('id="movies-dvd-poster"', index_html)
        self.assertIn('id="movies-dvd-chapters-list"', index_html)
        self.assertIn('id="movie-browser-chapter-select"', index_html)
        self.assertIn('id="movie-modal-poster"', index_html)
        self.assertIn("cinema-immersive-fs", main_css)
        self.assertIn("function exitCinemaFullscreenIfActive(", app_js)
        self.assertIn("function attachBrowserWebVttTrack(", app_js)
        self.assertIn("function refreshOpenCinemaModalMetadata(", app_js)

    def test_dvd_poster_chapters_and_auto_radio_shutoff(self) -> None:
        """Verifiserer selveid DVD-cover, kapittelberikelse og automatisk avstenging av radio ved film/DVD-start."""
        from hostd.daemon import MidioStateEngine

        # 1. Kapitteluthenting og språknavn (inkl. tsjekkisk 'cze') på DVD
        fake_ffprobe = {
            "streams": [
                {"codec_type": "audio", "codec_name": "ac3", "channels": 6, "id": "0x80", "tags": {"language": "eng"}},
                {"codec_type": "audio", "codec_name": "ac3", "channels": 6, "id": "0x81", "tags": {"language": "cze"}},
                {"codec_type": "subtitle", "codec_name": "dvd_subtitle", "id": "0x2b", "tags": {"language": "nor"}},
            ],
            "chapters": [
                {"start_time": "0.0", "end_time": "215.4", "tags": {"title": "Chapter 01"}},
                {"start_time": "215.4", "end_time": "490.0", "tags": {"title": "T-X Ankommer"}},
            ],
        }
        dvd_info = {
            "raw_label": "TERMINATOR_3",
            "title": "Terminator 3",
            "main_title_num": 1,
            "main_duration_sec": 6280,
            "titles": [{"title_num": 1, "duration_sec": 6280, "chapters": 2, "label": "Tittel 1"}],
        }
        self.engine._enrich_dvd_main_tracks(Path("/dev/null"), dvd_info, preloaded_ffprobe=fake_ffprobe)
        self.assertEqual(len(dvd_info["chapters"]), 2)
        self.assertEqual(dvd_info["chapters"][0]["title"], "Kapittel 1")
        self.assertEqual(dvd_info["chapters"][1]["title"], "T-X Ankommer")
        self.assertIn("Tsjekkisk", dvd_info["audio_tracks"][1]["label"])
        self.assertIn("Norsk", dvd_info["subtitle_tracks"][0]["label"])

        # Lagre lokalt test-cover i dvd_meta_cache.json + posters_dir og verifiser get_dvd_poster_path()
        disc_key = "TERMINATOR_3::6280"
        (self.state_dir / "dvd_meta_cache.json").write_text(
            json.dumps({disc_key: {"title": "Terminator 3: Rise of the Machines", "year": 2003, "starring": "Arnold Schwarzenegger"}}),
            encoding="utf-8",
        )
        self.engine._enrich_dvd_metadata_and_poster(Path("/dev/null"), dvd_info)
        self.assertEqual(dvd_info["title"], "Terminator 3: Rise of the Machines")
        self.assertEqual(dvd_info["year"], 2003)
        poster_file = self.posters_dir / f"{dvd_info['poster_id']}.jpg"
        poster_file.write_bytes(b"\xff\xd8\xff\xe0" + b"JFIF_TEST_POSTER" * 80)
        self.engine._dvd_disc = dvd_info
        self.assertEqual(self.engine.get_dvd_poster_path(), poster_file.resolve())

        # 2. Automatisk avstenging av radio (inkludert AirPlay 2 OwnTone-sender) når film/DVD starter i nettleser eller på TV
        daemon = MidioStateEngine(
            run_dir=self.base / "d_run",
            state_dir=self.base / "d_state",
            env_mode="dev",
        )
        try:
            ap_stops = {"count": 0}
            orig_ap_stop = daemon.airplay_sender.stop

            def tracked_ap_stop() -> None:
                ap_stops["count"] += 1
                orig_ap_stop()

            daemon.airplay_sender.stop = tracked_ap_stop  # type: ignore[method-assign]

            # Simuler aktiv nettradio over både lokal backend og AirPlay 2
            with daemon._lock:
                daemon.source = "radio"
                daemon.playing = True
                daemon.using_airplay_sender = True
                daemon.current_station = {"id": 1, "name": "NRK P1", "slug": "nrk-p1"}

            prep_res = daemon.handle_rpc({"cmd": "movies_prepare_browser_stream"})
            self.assertTrue(prep_res["ok"])
            self.assertFalse(daemon.playing)
            self.assertEqual(daemon.source, "idle")
            self.assertGreaterEqual(ap_stops["count"], 1)

            # Simuler aktiv radio på AirPlay 2 igjen og bytt direkte til TV-video (_interrupt_previous_locked("video"))
            ap_stops["count"] = 0
            with daemon._lock:
                daemon.source = "radio"
                daemon.playing = True
                daemon.using_airplay_sender = True
                daemon._interrupt_previous_locked("video")
            self.assertEqual(ap_stops["count"], 1, "Bytte fra radio til video må også stoppe OwnTone AirPlay-senderen!")
        finally:
            daemon.shutdown()

    def test_dvd_rip_to_nas_with_chapters_and_move_delete_songs_and_videos(self) -> None:
        """Verifiserer:
        1) DVD-ripping til NAS med bevarte Matroska-kapitler og avvisning av avkortet opptak.
        2) CD-ripping til NAS.
        3) Flytting og sletting av videoer (lokal <-> NAS) inkl. bevaring av fremdrift, plakat og .srt.
        4) Flytting og sletting av sanger (lokal <-> NAS) inkl. cover.jpg og .lrc.
        """
        from hostd.daemon import MidioStateEngine

        # 1. Ripp DVD-fixture direkte til NAS med kapittel-metadata ('Kapittel 1', 'Kapittel 2')
        self.engine._sim_nas_mounted = True
        self.engine._dvd_disc = {
            "raw_label": "TEST_DVD",
            "title": "Flåklypa Test",
            "year": 1975,
            "main_title_num": 1,
            "main_duration_sec": 2,
            "titles": [{"title_num": 1, "duration_sec": 2, "chapters": 2, "label": "Hovedfilm"}],
            "chapters": [
                {"num": 1, "index": 0, "title": "Kapittel 1 – Verkstedet", "start_sec": 0, "end_sec": 1, "duration_sec": 1},
                {"num": 2, "index": 1, "title": "Kapittel 2 – Il Tempo Gigante", "start_sec": 1, "end_sec": 2, "duration_sec": 1},
            ],
            "audio_tracks": [{"idx": 0, "lang": "nor", "codec": "ac3"}],
            "subtitle_tracks": [{"key": "bmp_0", "lang": "nor", "codec": "dvd_subtitle"}],
        }
        rip_res = self.engine.start_dvd_rip(
            rip_mode="main",
            storage="nas",
            custom_title="Flåklypa På NAS",
            source_override=self.mpg_path,
            duration_override_sec=2,
        )
        self.assertTrue(rip_res["ok"], msg=f"Rip til NAS feilet: {rip_res}")
        for _ in range(60):
            st = self.engine.get_dvd_rip_status()
            if not st["active"]:
                break
            time.sleep(0.1)
        st_done = self.engine.get_dvd_rip_status()
        self.assertEqual(st_done["error"], "")
        self.assertEqual(st_done["percent"], 100)
        self.assertEqual(st_done["storage"], "nas")
        nas_mkv = self.nas_dir / "Flåklypa På NAS.mkv"
        self.assertTrue(nas_mkv.is_file())

        # Verifiser med ffprobe at begge kapitlene ligger lagret inne i .mkv-filen på NAS!
        pr = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_chapters", str(nas_mkv)],
            capture_output=True,
            text=True,
            check=True,
        )
        chaps_in_mkv = json.loads(pr.stdout).get("chapters") or []
        self.assertEqual(len(chaps_in_mkv), 2)
        self.assertIn("Il Tempo Gigante", (chaps_in_mkv[1].get("tags") or {}).get("title", ""))

        # 2. Flytt AVI-film (med ekstern .no.srt og seerfremdrift) fra lokal lagring -> NAS -> tilbake til lokal, og slett
        self.engine.scan_now(reason="before_move", blocking=True)
        snap1 = self.engine.get_catalog_snapshot(profile_slug="andreas")
        avi_local = next(m for m in snap1["movies"] if "Olsenbanden" in m["title"] and m["source_kind"] == "local")
        old_uid = avi_local["uid"]
        self.engine.save_progress(profile_slug="andreas", movie_uid=old_uid, position_sec=42, duration_sec=120)

        mv_to_nas = self.engine.move_movie(old_uid, "nas")
        self.assertTrue(mv_to_nas["ok"], msg=f"Flytt film til NAS feilet: {mv_to_nas}")
        self.assertFalse(self.avi_path.exists())
        self.assertTrue((self.nas_dir / self.avi_path.name).is_file())
        self.assertTrue((self.nas_dir / "Olsenbanden.1969.DVDRip.XviD.no.srt").is_file())

        snap2 = self.engine.get_catalog_snapshot(profile_slug="andreas")
        avi_on_nas = next(m for m in snap2["movies"] if "Olsenbanden" in m["title"])
        self.assertEqual(avi_on_nas["source_kind"], "nas")
        self.assertEqual((avi_on_nas["progress"] or {}).get("position_sec"), 42)

        del_mov = self.engine.delete_movie(avi_on_nas["uid"])
        self.assertTrue(del_mov["ok"])
        self.assertFalse((self.nas_dir / self.avi_path.name).exists())
        self.assertFalse((self.nas_dir / "Olsenbanden.1969.DVDRip.XviD.no.srt").exists())

        # Dobbeltklikk / sletting av allerede fjernet film skal returnere ok=True og rydde sanntidsbildet (aldri feile)
        del_again = self.engine.delete_movie(avi_on_nas["uid"])
        self.assertTrue(del_again["ok"])

        # Simuler at lokal film slettes mens NAS kaster [Errno 116] Stale file handle under etterskanning
        from unittest import mock

        snap_local = self.engine.get_catalog_snapshot(profile_slug="andreas")
        mkv_local = next(m for m in snap_local["movies"] if m["format_badge"] == "MKV" and m["source_kind"] == "local")
        orig_is_dir = Path.is_dir

        def flaky_nas_is_dir(p_self: Path) -> bool:
            if str(p_self).startswith(str(self.nas_dir)):
                raise OSError(116, "Stale file handle")
            return orig_is_dir(p_self)

        with mock.patch.object(Path, "is_dir", flaky_nas_is_dir):
            del_with_stale_nas = self.engine.delete_movie(mkv_local["uid"])
            self.assertTrue(del_with_stale_nas["ok"], msg=f"Sletting feilet ved stale NAS: {del_with_stale_nas}")
            snap_after_stale = self.engine.get_catalog_snapshot(profile_slug="andreas")
            self.assertNotIn(mkv_local["uid"], [m["uid"] for m in snap_after_stale["movies"]])

        # 3. Sanger og CD-ripping: flytt sang lokal -> NAS -> lokal, slett sang, og ripp CD til NAS
        daemon = MidioStateEngine(
            run_dir=self.base / "d_run2",
            state_dir=self.base / "d_state2",
            env_mode="dev",
        )
        try:
            daemon.mount_music_smb({"host": "192.168.16.20", "share": "Musikk"})
            local_album_dir = daemon.airplay_sender.media_dir / "Radka Toneff" / "Fairytales"
            local_album_dir.mkdir(parents=True, exist_ok=True)
            song_file = local_album_dir / "01 - The Moon.flac"
            lrc_file = local_album_dir / "01 - The Moon.lrc"
            cov_file = local_album_dir / "cover.jpg"
            song_file.write_bytes(b"fLaC" + b"\x00" * 4096)
            lrc_file.write_text("[00:01.00]The Moon\n", encoding="utf-8")
            cov_file.write_bytes(b"\xff\xd8\xff\xe0COVER")

            mv_song = daemon.handle_rpc({"cmd": "library_move", "path": str(song_file), "target_storage": "nas"})
            self.assertTrue(mv_song["ok"], msg=f"Flytt sang til NAS feilet: {mv_song}")
            self.assertFalse(song_file.exists())
            nas_song = daemon._music_smb_root / "Radka Toneff" / "Fairytales" / "01 - The Moon.flac"
            self.assertTrue(nas_song.is_file())
            self.assertTrue((nas_song.parent / "01 - The Moon.lrc").is_file())
            self.assertTrue((nas_song.parent / "cover.jpg").is_file())

            mv_back = daemon.handle_rpc({"cmd": "library_move", "path": str(nas_song), "target_storage": "local"})
            self.assertTrue(mv_back["ok"], msg=f"Flytt sang tilbake til lokal feilet: {mv_back}")
            self.assertTrue(song_file.is_file())
            self.assertFalse(nas_song.exists())

            del_song = daemon.handle_rpc({"cmd": "library_delete", "path": str(song_file)})
            self.assertTrue(del_song["ok"])
            self.assertFalse(song_file.exists())

            # Verifiser CD-ripp med valg av plassering = NAS
            daemon.usb_cd.simulate_insert_disc()
            cd_rip_nas = daemon.handle_rpc({"cmd": "cd_rip", "storage": "nas"})
            self.assertTrue(cd_rip_nas["ok"], msg=f"CD-ripp til NAS feilet: {cd_rip_nas}")
            self.assertEqual(cd_rip_nas["usb_cd"]["rip"]["storage"], "nas")
            for _ in range(40):
                if not daemon.usb_cd.status()["rip"]["active"]:
                    break
                time.sleep(0.05)
            self.assertIn("/SMB/CD/", daemon.usb_cd.status()["rip"]["dest_dir"])
        finally:
            daemon.shutdown()

    def test_tv_mkv_buffering_hwdec_and_status_cache(self) -> None:
        from unittest import mock
        from hostd.backends import usb_linein, video_player
        from hostd.daemon import MidioStateEngine

        # 1. Verifiser at RPi 4 (vc4, ikke-BCM2712) aktiverer v4l2m2m-copy H.264 + 160MiB/30s cache for MKV,
        #    men beholder --hwdec=no under lav-latens skjermdeling.
        vp = video_player.VideoController(
            run_dir=self.base / "vp_run",
            media_dir=self.base / "vp_media",
            state_dir=self.base / "vp_state",
            is_simulator=True,
        )
        vp.is_simulator = False
        vp._low_mem = False
        spawned_cmds: list[list[str]] = []

        class _FakeProc:
            def poll(self):
                return None

            def terminate(self):
                pass

            def wait(self, timeout=None):
                return 0

        def _fake_popen(cmd, **kwargs):
            spawned_cmds.append(list(cmd))
            vp.ipc_sock.parent.mkdir(parents=True, exist_ok=True)
            vp.ipc_sock.write_text("", encoding="utf-8")
            return _FakeProc()

        with (
            mock.patch.dict("os.environ", {"DISPLAY": "", "WAYLAND_DISPLAY": ""}, clear=False),
            mock.patch("shutil.which", return_value="/usr/bin/mpv"),
            mock.patch.object(video_player, "_is_bcm2712_board", return_value=False),
            mock.patch.object(
                video_player,
                "detect_hdmi_displays",
                return_value={
                    "drm_device": "/dev/dri/card1",
                    "drm_connector": "HDMI-A-1",
                    "safe_drm_mode": "1920x1080@60",
                },
            ),
            mock.patch.object(video_player.Path, "is_dir", return_value=True),
            mock.patch.object(vp, "_pause_uxplay_for_exclusive_drm"),
            mock.patch("subprocess.Popen", side_effect=_fake_popen),
        ):
            self.assertTrue(vp._ensure_mpv_video(low_latency=False))
            movie_cmd = spawned_cmds[-1]
            self.assertIn("--hwdec=v4l2m2m-copy", movie_cmd)
            self.assertIn("--hwdec-codecs=h264", movie_cmd)
            self.assertIn("--stream-buffer-size=1MiB", movie_cmd)
            self.assertIn("--cache-secs=30", movie_cmd)
            self.assertIn("--demuxer-readahead-secs=30", movie_cmd)
            self.assertIn("--demuxer-max-bytes=160MiB", movie_cmd)
            self.assertIn("--cache-pause-initial=yes", movie_cmd)
            self.assertIn("--audio-buffer=0.35", movie_cmd)
            self.assertNotIn("--autosync=30", movie_cmd)

            self.assertTrue(vp._ensure_mpv_video(low_latency=True))
            cast_cmd = spawned_cmds[-1]
            self.assertIn("--hwdec=no", cast_cmd)
        vp.is_simulator = True
        vp.shutdown()

        # 2. Verifiser at list_physical_capture_inputs cacher pw-dump så get_status() ikke spammer subprosesser
        usb_linein._capture_cache_items = None
        usb_linein._capture_cache_ts = 0.0
        with (
            mock.patch("shutil.which", side_effect=lambda b: "/usr/bin/pw-dump" if b == "pw-dump" else None),
            mock.patch("subprocess.run") as run_mock,
        ):
            run_mock.return_value = mock.Mock(returncode=0, stdout="[]")
            usb_linein.list_physical_capture_inputs(is_simulator=False)
            usb_linein.list_physical_capture_inputs(is_simulator=False)
            self.assertEqual(run_mock.call_count, 1)

        # 3. Verifiser at seek_media på aktiv TV-film oppdaterer tv_movie.position_sec og markerer _tv_movie_playing
        self.engine.local_root.mkdir(parents=True, exist_ok=True)
        mkv_p = self.engine.local_root / "300.Rise.of.an.Empire.2014.720p.mkv"
        mkv_p.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 4096)
        self.engine.scan_now(blocking=True)
        mov = next(m for m in self.engine.get_catalog_snapshot(profile_slug="felles")["movies"] if "300" in m["title"])

        daemon2 = MidioStateEngine(
            run_dir=self.base / "d_run3",
            state_dir=self.base / "d_state3",
            env_mode="dev",
        )
        try:
            daemon2.movies = self.engine
            res_play = daemon2.handle_rpc(
                {
                    "cmd": "movies_play_tv",
                    "kind": "movie",
                    "movie_uid": mov["uid"],
                    "start_sec": 100,
                    "admin_bypass": True,
                }
            )
            self.assertTrue(res_play["ok"])
            self.assertTrue(self.engine._tv_movie_playing)
            res_seek = daemon2.handle_rpc({"cmd": "seek_media", "delta_sec": 30})
            self.assertTrue(res_seek["ok"])
            self.assertEqual(res_seek["status"]["tv_movie"]["position_sec"], 130)
            daemon2.handle_rpc({"cmd": "movies_control_tv", "action": "stop"})
            self.assertFalse(self.engine._tv_movie_playing)
        finally:
            daemon2.shutdown()

    def test_movie_descriptions_nfo_and_batched_imdb_enrichment(self) -> None:
        from unittest import mock
        from hostd.backends.movie_engine import (
            _extract_wikipedia_synopsis,
            _normalize_movie_lookup_title,
        )

        # 1. Flerdelte filmer (CD1 / CD2 / Disc 1) skal normaliseres uten å ødelegge oppfølgertitler ("Bad Boys 2")
        self.assertEqual(_normalize_movie_lookup_title("Bad Boys CD1"), "Bad Boys")
        self.assertEqual(_normalize_movie_lookup_title("Bad Boys (CD2)"), "Bad Boys")
        self.assertEqual(_normalize_movie_lookup_title("Bad Boys 2"), "Bad Boys 2")

        # 2. Wikitext-handlingsuthenting skal rense maler, referanser og lenker pent
        sample_wt = (
            "'''300: Rise of an Empire''' er en film.<ref>Kilde</ref>\n\n"
            "== Handling ==\n"
            "Den greske generalen [[Themistokles]] av [[Athen]] leder an i kampen mot {{lang|en|Persia}} "
            "og [[Artemisia I av Karia|Artemisia]] i et stort sjøslag.<ref name=\"x\"/>\n\n"
            "== Rolleliste ==\n* Eva Green\n"
        )
        syn = _extract_wikipedia_synopsis(sample_wt, ("Handling", "Plott"))
        self.assertIn("Den greske generalen Themistokles av Athen", syn)
        self.assertIn("Artemisia", syn)
        self.assertNotIn("[[", syn)
        self.assertNotIn("<ref", syn)

        # 3. Lokal .nfo-fil skal leses offline (XXE-sikkert)
        nfo_movie = self.movies_dir / "Norsk Klassiker (2020).mp4"
        nfo_movie.write_bytes(self.mpg_path.read_bytes())
        (self.movies_dir / "Norsk Klassiker (2020).nfo").write_text(
            "<movie><title>Norsk Klassiker</title><year>2020</year>"
            "<plot>En spennende reise over fjellet midt på vinteren.</plot>"
            "<genre>Eventyr</genre><genre>Drama</genre>"
            "<director>Ola Nordmann</director>"
            "<actor><name>Kari Nordmann</name></actor>"
            "<uniqueid type=\"imdb\">tt1234567</uniqueid></movie>",
            encoding="utf-8",
        )

        # 4. Allerede indeksert film MED eksisterende plakat skal fortsatt berikes med beskrivelse fra IMDb/Wikipedia
        existing_mkv = self.movies_dir / "Bad Boys CD1.mkv"
        existing_mkv.write_bytes(self.mkv_path.read_bytes())
        scanned = self.engine.scan_now(reason="nfo_test", blocking=True)
        bb_entry = next(m for m in scanned if m["title"] == "Bad Boys CD1")
        nfo_entry = next(m for m in scanned if "Norsk Klassiker" in m["title"])

        self.assertEqual(nfo_entry["description"], "En spennende reise over fjellet midt på vinteren.")
        self.assertEqual(nfo_entry["genre"], "Eventyr, Drama")
        self.assertEqual(nfo_entry["starring"], "Kari Nordmann")
        self.assertEqual(nfo_entry["imdb_id"], "tt1234567")

        # Legg inn ferdig plakat på forhånd (som på midio.local NAS) og verifiser at bakgrunnsberikeren fyller inn omtale
        (self.posters_dir / f"{bb_entry['uid']}.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 2048)
        bb_entry["has_poster"] = True
        self.engine._cfg["online_posters_enabled"] = True

        with (
            mock.patch.object(
                self.engine,
                "_lookup_online_movie_metadata",
                return_value={
                    "imdb_id": "tt0112442",
                    "title": "Bad Boys",
                    "year": 1995,
                    "starring": "Will Smith, Martin Lawrence",
                    "image_bytes": b"",
                    "description": "",
                    "genre": "",
                    "director": "",
                },
            ) as imdb_mock,
            mock.patch.object(
                self.engine,
                "_batch_fetch_wikidata_wikipedia_metadata",
                return_value={
                    "tt0112442": {
                        "description": "To politietterforskere i Miami må finne tilbake stjålet bevismateriale før avdelingen stenges.",
                        "genre": "Action, Komedie",
                        "director": "Michael Bay",
                        "desc_lang": "no",
                    }
                },
            ),
        ):
            self.engine._enrich_metadata_and_posters_worker([bb_entry])
            imdb_mock.assert_any_call("Bad Boys CD1", year=None, need_image=False, need_description=False)

        updated_bb = self.engine.get_movie(bb_entry["uid"])
        self.assertIsNotNone(updated_bb)
        assert updated_bb is not None
        self.assertEqual(updated_bb["imdb_id"], "tt0112442")
        self.assertEqual(updated_bb["year"], 1995)
        self.assertEqual(updated_bb["starring"], "Will Smith, Martin Lawrence")
        self.assertEqual(updated_bb["genre"], "Action, Komedie")
        self.assertIn("Miami", updated_bb["description"])
        self.assertTrue(self.engine.meta_cache_path.is_file())

    def test_smb_scene_folders_dvd_img_vobsub_and_rar_unpack(self) -> None:
        root = self.nas_dir

        # 1. Scene-mappenavn skal trumfe kryptiske kortfilnavn (vcore-blindfury.iso, KraBBa-kickass.mkv, dogma-innsyn.img)
        p_blind = parse_movie_filename(
            root / "Video/Action/Blind.Fury.1989.MULTISUBS.iNTERNAL.PAL.DVDR-Vcore/vcore-blindfury.iso",
            root,
        )
        self.assertEqual(p_blind["title"], "Blind Fury")
        self.assertEqual(p_blind["year"], 1989)
        self.assertEqual(p_blind["format_badge"], "DVD-ISO")
        self.assertEqual(p_blind["quality_badge"], "DVD")

        p_kick = parse_movie_filename(
            root / "Video/Action/Kick-Ass.2.2013.NORDiC.720p.WebRip.x264-KraBBa/KraBBa-kickass.mkv",
            root,
        )
        self.assertEqual(p_kick["title"], "Kick-Ass 2")
        self.assertEqual(p_kick["year"], 2013)

        p_dogma = parse_movie_filename(
            root / "Video/Action/Dogma.1999.NORDIC.PAL.DVDR-iNNSYN/dogma-innsyn.img",
            root,
        )
        self.assertEqual(p_dogma["title"], "Dogma")
        self.assertEqual(p_dogma["year"], 1999)
        self.assertEqual(p_dogma["format_badge"], "DVD-IMG")

        # Sammenlimt årstall uten punktum/mellomrom ("Down2013") + MULTiSUB
        p_dead = parse_movie_filename(
            root / "Video/Action/Dead.Man.Down2013.MULTiSUB.DVDRip.x264.AAC-little_devil/Dead.Man.Down2013.MULTiSUB.DVDRip.x264.AAC-little_devil.mkv",
            root,
        )
        self.assertEqual(p_dead["title"], "Dead Man Down")
        self.assertEqual(p_dead["year"], 2013)

        # Undertittel-fil inne i fullt navngitt filmmappe (Indiana Jones) + stor forbokstav fra mappe
        p_indy = parse_movie_filename(
            root / "Video/Action/Indiana.Jones.COMPLETE.Quadrilogy/Indiana.Jones.And.The.Kingdom.Of.The.Crystal.Skull.2008.1080p.BluRay.x264/The.Kingdom.Of.The.Crystal.Skull.2008.1080p.BluRay.x264.mp4",
            root,
        )
        self.assertEqual(p_indy["title"], "Indiana Jones And The Kingdom Of The Crystal Skull")
        self.assertEqual(p_indy["year"], 2008)

        p_esc = parse_movie_filename(
            root / "Video/Action/Escape.Plan.2013.720p.BluRay.x264-SPARKS/escape.plan.2013.720p.bluray.x264-sparks.mkv",
            root,
        )
        self.assertEqual(p_esc["title"], "Escape Plan")

        # To-delt CD01/CD02 bak årstall skal beholde (CD1)/(CD2) i visningstittel, men ren clean_name for IMDb
        p_robo1 = parse_movie_filename(
            root / "Video/Action/Robocop.2.1990.SWESUB.DVDRip.XviD-Pride86/Robocop.2.1990.SWESUB.DVDRip.XviD-Pride86.CD01.avi",
            root,
        )
        self.assertEqual(p_robo1["title"], "Robocop 2 (CD1)")
        self.assertEqual(p_robo1["clean_name"], "Robocop 2")
        self.assertEqual(p_robo1["year"], 1990)

        # 2. Ekte ISO9660/UDF .img DVD-avbildning skal indekseres, mens rå OS/SD-kort .img skal ignoreres
        dvd_img_dir = root / "Video/Action/Dogma.1999.NORDIC.PAL.DVDR-iNNSYN"
        dvd_img_dir.mkdir(parents=True, exist_ok=True)
        dvd_img_file = dvd_img_dir / "dogma-innsyn.img"
        with dvd_img_file.open("wb") as fh:
            fh.seek(0x8000)
            fh.write(b"\x01CD001\x01\x00" + b"DOGMA".ljust(64, b" "))
        self.assertTrue(is_optical_disc_image(dvd_img_file))

        raw_sd_img = root / "Video/Action/raspios-bookworm-arm64.img"
        raw_sd_img.write_bytes(b"\x00" * 65536)
        self.assertFalse(is_optical_disc_image(raw_sd_img))

        # 3. Ekstern VobSub (.idx + .sub) skal oppdages som bitmap-undertekst for HDMI/mpv
        vobsub_mov = root / "Video/Action/Brazil.1985.mkv"
        shutil.copyfile(self.mkv_path, vobsub_mov)
        (root / "Video/Action/Brazil.1985.idx").write_text("# VobSub index file, v7\nid: no, index: 0\n", encoding="utf-8")
        (root / "Video/Action/Brazil.1985.sub").write_bytes(b"\x00\x00\x01\xba" * 64)

        scanned = self.engine.scan_now(reason="smb_edge_cases", blocking=True)
        titles = {m["title"]: m for m in scanned}
        self.assertIn("Dogma", titles)
        self.assertTrue(titles["Dogma"]["is_dvd_image"])
        self.assertNotIn("raspios-bookworm-arm64", titles)
        self.assertIn("Brazil", titles)
        idx_subs = [s for s in titles["Brazil"]["subtitle_tracks"] if s.get("codec") == "vobsub"]
        self.assertEqual(len(idx_subs), 1)
        self.assertTrue(idx_subs[0]["is_bitmap"])

        # FFmpeg-kommando for .img DVD-avbildning skal bruke -f dvdvideo (aldri rå GEM-raster)
        ff_cmd, ff_mode = self.engine.build_ffmpeg_stream_command(
            kind="movie",
            movie=self.engine.get_movie(titles["Dogma"]["uid"]),
            use_dvd_pipe=False,
        )
        self.assertEqual(ff_mode, "transcode")
        self.assertIn("dvdvideo", ff_cmd)

    def test_advanced_series_recognition_imdb_scoring_multipart_merge_and_collections(self) -> None:
        """Verifiserer limt SxxExx, norsk Sesong/Episode, 3/4-sifret scene-kode, nummererte seriemapper vs. filmsamlinger, CD1+CD2-sammenslåing og IMDb-rangering."""
        from hostd.backends.movie_engine import MovieEngine, parse_movie_filename
        _score_imdb_candidate = MovieEngine._score_imdb_candidate

        root = self.nas_dir

        # 1. Limt SxxExx + gjentatt mappenavn ("FAMILY GUY FAMILY GUY/FAMILY_GUYS3E5mkv.mkv")
        p_fg1 = parse_movie_filename(root / "Serier/Family Guy/Family Guy S01/Family GuyS01E01.mkv", root)
        p_fg2 = parse_movie_filename(root / "Serier/FAMILY GUY/FAMILY_GUYS3E5mkv.mkv", root)
        self.assertTrue(p_fg1["is_series"])
        self.assertTrue(p_fg2["is_series"])
        self.assertEqual(p_fg1["series_key"], p_fg2["series_key"])
        self.assertEqual(p_fg2["season_num"], 3)
        self.assertEqual(p_fg2["episode_num"], 5)

        # 2. Norsk "Sesong X Episode Y" + 3-sifret scene-kode ("tangerudbakken.301") skal samles i samme serie
        p_tb1 = parse_movie_filename(root / "Serier/Tangerudbakken/Tangerudbakken Borettslag Sesong 1 Episode 7.avi", root)
        p_tb2 = parse_movie_filename(root / "Serier/Tangerudbakken/Sesong 3/tangerudbakken.301-hjemmekino.avi", root)
        self.assertTrue(p_tb1["is_series"])
        self.assertTrue(p_tb2["is_series"])
        self.assertEqual((p_tb1["season_num"], p_tb1["episode_num"]), (1, 7))
        self.assertEqual((p_tb2["season_num"], p_tb2["episode_num"]), (3, 1))

        # 3. 3-sifret ("heroes.207") og 4-sifret ("true.blood.0201") + CIFS PUA-tegn (\uf026) i mappenavn
        p_h1 = parse_movie_filename(root / "Serier/Heroes/Heroes S02\uf026Heroes/heroes.207.hdtv-lol.avi", root)
        p_h2 = parse_movie_filename(root / "Serier/Heroes/Heroes.S01E01.avi", root)
        self.assertTrue(p_h1["is_series"])
        self.assertEqual((p_h1["season_num"], p_h1["episode_num"]), (2, 7))
        self.assertEqual(p_h1["series_key"], p_h2["series_key"])

        p_tb_4d = parse_movie_filename(root / "Serier/True Blood/True Blood S02/true.blood.0201.hdtv.xvid.avi", root)
        self.assertTrue(p_tb_4d["is_series"])
        self.assertEqual((p_tb_4d["season_num"], p_tb_4d["episode_num"]), (2, 1))

        # 4. IMDb-kandidatrangering: "A Knights Tale" -> "A Knight's Tale" (tt0183790) foran "Little Knights Tale",
        #    og avvis "Untitled ..." samt feil oppfølgernummer ("Big Mommas 3" != "Big Momma's House")
        s_right = _score_imdb_candidate(
            {"id": "tt0183790", "l": "A Knight's Tale", "y": 2001, "qid": "movie", "rank": 2200, "i": {"imageUrl": "https://m.media-amazon.com/x.jpg"}},
            query_title="A Knights Tale",
            year=None,
            want_series=False,
        )
        s_wrong = _score_imdb_candidate(
            {"id": "tt9999991", "l": "Little Knights Tale", "y": 2018, "qid": "movie", "rank": 180000},
            query_title="A Knights Tale",
            year=None,
            want_series=False,
        )
        self.assertGreater(s_right, s_wrong + 25.0)

        s_untitled = _score_imdb_candidate(
            {"id": "tt9999992", "l": "Untitled Alfa & Omega Project", "qid": "movie"},
            query_title="Alfa And Omega",
            year=None,
            want_series=False,
        )
        self.assertLess(s_untitled, 0.0)

        s_seq_mismatch = _score_imdb_candidate(
            {"id": "tt0208003", "l": "Big Momma's House", "y": 2000, "qid": "movie", "rank": 5000},
            query_title="Big Mommas 3",
            year=None,
            want_series=False,
        )
        s_seq_match = _score_imdb_candidate(
            {"id": "tt1464174", "l": "Big Mommas: Like Father, Like Son", "y": 2011, "qid": "movie", "rank": 12000},
            query_title="Big Mommas 3",
            year=2011,
            want_series=False,
        )
        self.assertGreater(s_seq_match, s_seq_mismatch)

        # 5. Katalog-gruppering:
        #    - Nummerert mappe uten kinoår ("Ben 10/1. Darkstar Rising.avi".."4. Kevin 11.avi") -> gjenkjent som TV-serie!
        #    - "Julekalender, The/The_Julekalender.1..4.avi" -> TV-serie "The Julekalender"!
        #    - Multi-CD film ("Robocop 2 CD01.avi" + "Robocop 2 CD02.avi") -> 1 samlet film med part_count=2!
        #    - Filmsamling ("Rocky/Rocky 1976.mp4", "Rocky II 1979.mp4", "Rocky III 1982.mp4") -> 3 filmer + 1 samling "Rocky"!
        ben_dir = root / "Tegneserier" / "Ben 10"
        ben_dir.mkdir(parents=True, exist_ok=True)
        for idx, ep_name in enumerate(["Darkstar Rising", "Alone Together", "Good Copy Bad Copy", "Grounded"], start=1):
            shutil.copyfile(self.mkv_path, ben_dir / f"{idx}. {ep_name}.mkv")

        jk_dir = root / "Serier" / "Julekalender, The"
        jk_dir.mkdir(parents=True, exist_ok=True)
        for idx in range(1, 5):
            shutil.copyfile(self.mkv_path, jk_dir / f"The_Julekalender.{idx}.mkv")

        robo_dir = root / "Action" / "Robocop.2.1990.DVDRip"
        robo_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.mkv_path, robo_dir / "Robocop.2.1990.DVDRip.CD01.mkv")
        shutil.copyfile(self.mkv_path, robo_dir / "Robocop.2.1990.DVDRip.CD02.mkv")

        rocky_dir = root / "Action" / "Rocky"
        rocky_dir.mkdir(parents=True, exist_ok=True)
        for fn in ("Rocky.1976.mkv", "Rocky.II.1979.mkv", "Rocky.III.1982.mkv"):
            shutil.copyfile(self.mkv_path, rocky_dir / fn)

        self.engine.scan_now(reason="grouping_verification", blocking=True)
        snap = self.engine.get_catalog_snapshot(profile_slug="felles")

        series_by_title = {s["title"]: s for s in snap["series"]}
        self.assertIn("Ben 10", series_by_title)
        self.assertEqual(len(series_by_title["Ben 10"]["episodes"]), 4)
        self.assertIn("The Julekalender", series_by_title)
        self.assertEqual(len(series_by_title["The Julekalender"]["episodes"]), 4)

        robo_hits = [m for m in snap["movies"] if "robocop" in m["title"].lower()]
        self.assertEqual(len(robo_hits), 1)
        self.assertEqual(robo_hits[0]["title"], "Robocop 2")
        self.assertEqual(robo_hits[0]["part_count"], 2)
        self.assertEqual(len(robo_hits[0]["parts"]), 2)
        self.assertNotIn("part_paths", robo_hits[0])  # Eksponerer aldri interne filstier i public API

        cols_by_title = {c["title"]: c for c in snap.get("collections", [])}
        self.assertIn("Rocky", cols_by_title)
        self.assertEqual(cols_by_title["Rocky"]["movie_count"], 3)
        self.assertEqual(cols_by_title["Rocky"]["year_min"], 1976)
        self.assertEqual(cols_by_title["Rocky"]["year_max"], 1982)


if __name__ == "__main__":
    unittest.main()
