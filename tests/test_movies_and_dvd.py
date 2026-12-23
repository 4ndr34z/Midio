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
Title: 01, Length: 00:01:30.000 Chapters: 02, Cells: 02, Audio streams: 01, Subpictures: 00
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
            orig_play_target = daemon_engine.video.play_movie_target

            def _spy_play_target(target: str, **kwargs):
                captured_targets.append(target)
                return orig_play_target(target, **kwargs)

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
            self.assertEqual(daemon_engine.get_status()["tv_movie"]["title"], "Terminator 3")
        finally:
            daemon_engine.movies.close()


if __name__ == "__main__":
    unittest.main()
