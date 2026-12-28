"""Automatiserte enhetstester for Midios dedikerte lydbokmotor, sikkerhet og formatstøtte."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

try:
    import app as _midio_app_pkg  # noqa: F401
except ModuleNotFoundError:
    # Når tester kjøres direkte på vertsmaskinen utenfor Docker-containeren (uten psycopg/flask)
    _pkg = types.ModuleType("app")
    _pkg.__path__ = [str(REPO_ROOT / "app")]
    sys.modules["app"] = _pkg
    _svc_pkg = types.ModuleType("app.services")
    _svc_pkg.__path__ = [str(REPO_ROOT / "app" / "services")]
    sys.modules["app.services"] = _svc_pkg

from app.services.audiobooks import (
    compute_smart_rewind_sec,
    match_progress_for_book,
    merge_offline_client_sync,
    resolve_audiobook_download_path,
    sanitize_audiobook_upload_path,
    sanitize_public_book_files,
)
from app.validators import ValidationError
from hostd.backends.audiobook_engine import AudiobookEngine


class _FakeUsbCd:
    """Lettvekts CD-stub for testing av flerplate Lydbok-CD -> kapitteldelt .m4b i simulatormodus."""

    device_path = "/dev/sr0"

    def __init__(self, track_count: int = 2) -> None:
        self._track_count = track_count

    def get_current_disc(self) -> dict:
        return {
            "album": "Testplate",
            "artist": "Jo Nesbø",
            "track_count": self._track_count,
            "tracks": [
                {"number": i + 1, "num": i + 1, "title": f"Spor {i + 1}", "duration_sec": 2}
                for i in range(self._track_count)
            ],
        }


class AudiobookEngineAndSecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="midio_ab_test_"))
        self.run_dir = self.tmp_dir / "run"
        self.state_dir = self.tmp_dir / "state"
        self.local_ab_dir = self.tmp_dir / "audiobooks"
        self.nas_ab_dir = self.tmp_dir / "audiobooks_nas"
        self.flac_music_dir = self.tmp_dir / "owntone_media"
        for d in (self.run_dir, self.state_dir, self.local_ab_dir, self.nas_ab_dir, self.flac_music_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.assertEqual( self.nas_ab_dir.exists(), True )
        self._orig_ab_env = os.environ.get("MIDIO_AUDIOBOOKS_DIR")
        self._orig_ab_nas_env = os.environ.get("MIDIO_AUDIOBOOKS_NAS_DIR")
        os.environ["MIDIO_AUDIOBOOKS_DIR"] = str(self.local_ab_dir)
        os.environ["MIDIO_AUDIOBOOKS_NAS_DIR"] = str(self.nas_ab_dir)

    def tearDown(self) -> None:
        if self._orig_ab_env is None:
            os.environ.pop("MIDIO_AUDIOBOOKS_DIR", None)
        else:
            os.environ["MIDIO_AUDIOBOOKS_DIR"] = self._orig_ab_env
        if self._orig_ab_nas_env is None:
            os.environ.pop("MIDIO_AUDIOBOOKS_NAS_DIR", None)
        else:
            os.environ["MIDIO_AUDIOBOOKS_NAS_DIR"] = self._orig_ab_nas_env
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_m4b_with_embedded_chapters_cover_and_description(self) -> None:
        """Ekte .m4b generert med FFMETADATA1-kapitler, beskrivelse, innleser og innebygd cover."""
        ffmpeg = shutil.which("ffmpeg")
        self.assertIsNotNone(ffmpeg, "ffmpeg må være installert for .m4b-kapitteltest")

        raw_m4a = self.tmp_dir / "raw.m4a"
        cover_jpg = self.tmp_dir / "cover.jpg"
        ffmeta = self.tmp_dir / "chapters.ffmeta"
        out_m4b = self.local_ab_dir / "Snømannen.m4b"

        # 1. Generer 9 sekunders lyd og et 128x128 omslagsbilde
        subprocess.run(
            [
                ffmpeg, "-y", "-loglevel", "error",
                "-f", "lavfi", "-i", "sine=frequency=330:duration=9",
                "-c:a", "aac", "-b:a", "64k", str(raw_m4a),
            ],
            check=True,
        )
        subprocess.run(
            [
                ffmpeg, "-y", "-loglevel", "error",
                "-f", "lavfi", "-i", "color=c=orange:s=128x128:d=1",
                "-frames:v", "1", str(cover_jpg),
            ],
            check=True,
        )

        # 2. Skriv 3 kapitler + tittel, forfatter, innleser (composer) og beskrivelse
        ffmeta.write_text(
            ";FFMETADATA1\n"
            "title=Snømannen\n"
            "artist=Jo Nesbø\n"
            "composer=Dennis Storhøi\n"
            "description=Første snøen har falt i Oslo, og Harry Hole etterforsker en ny sak.\n\n"
            "[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=3000\ntitle=Prolog – November 1980\n\n"
            "[CHAPTER]\nTIMEBASE=1/1000\nSTART=3000\nEND=6000\ntitle=Kapittel 1 – Politihuset\n\n"
            "[CHAPTER]\nTIMEBASE=1/1000\nSTART=6000\nEND=9000\ntitle=Kapittel 2 – Snømannen i hagen\n",
            encoding="utf-8",
        )

        subprocess.run(
            [
                ffmpeg, "-y", "-loglevel", "error",
                "-i", str(raw_m4a),
                "-i", str(ffmeta),
                "-i", str(cover_jpg),
                "-map", "0:a",
                "-map", "2:v",
                "-map_metadata", "1",
                "-map_chapters", "1",
                "-c:a", "copy",
                "-c:v", "copy",
                "-disposition:v:0", "attached_pic",
                "-f", "ipod",
                str(out_m4b),
            ],
            check=True,
        )

        engine = AudiobookEngine(
            run_dir=self.run_dir,
            state_dir=self.state_dir,
            local_root=self.local_ab_dir,
            nas_root=self.nas_ab_dir,
            is_simulator=True,
        )
        books = engine.list_books(force_rescan=True)
        self.assertEqual(len(books), 1)
        book = books[0]

        self.assertEqual(book["title"], "Snømannen")
        self.assertEqual(book["author"], "Jo Nesbø")
        self.assertEqual(book["narrator"], "Dennis Storhøi")
        self.assertIn("Harry Hole", book["description"])
        self.assertEqual(book["chapter_count"], 3)
        detail = engine.get_book(book["book_uid"])
        self.assertIsNotNone(detail)
        assert detail is not None
        self.assertEqual(detail["chapters"][0]["title"], "Prolog – November 1980")
        self.assertEqual(detail["chapters"][1]["title"], "Kapittel 1 – Politihuset")
        self.assertEqual(detail["chapters"][2]["title"], "Kapittel 2 – Snømannen i hagen")
        self.assertTrue(book["cover_id"].startswith("ab_"))
        self.assertTrue((self.run_dir / "ab_covers" / f"{book['cover_id']}.jpg").is_file())

        # Verifiser posisjonsoppslag midt i Kapittel 2 (posisjon 4 sek -> kapittelindeks 1, offset 4 sek)
        target = engine.resolve_playback_target(book["book_uid"], 4)
        self.assertIsNotNone(target)
        assert target is not None
        self.assertEqual(target["chapter"]["index"], 1)
        self.assertEqual(target["file_offset_sec"], 4)

        # Verifiser 100 % isolasjon: FLAC-musikkarkivet er helt uberørt (0 filer)
        self.assertEqual(list(self.flac_music_dir.iterdir()), [])

    def test_multifile_folder_book_with_opf_desc_and_nas_source(self) -> None:
        """Flerfils lydbokmappe på NAS (CD1/01.mp3, CD2/01.mp3 + metadata.opf) slås sammen med kumulativ tidslinje."""
        ffmpeg = shutil.which("ffmpeg")
        self.assertIsNotNone(ffmpeg)

        book_dir = self.nas_ab_dir / "Knausgård" / "Morgenstjernen"
        (book_dir / "CD 1").mkdir(parents=True)
        (book_dir / "CD 2").mkdir(parents=True)

        for sub, freq in (("CD 1/01 - Del 1.mp3", 300), ("CD 2/01 - Del 2.mp3", 420)):
            subprocess.run(
                [
                    ffmpeg, "-y", "-loglevel", "error",
                    "-f", "lavfi", "-i", f"sine=frequency={freq}:duration=3",
                    "-c:a", "libmp3lame", "-b:a", "64k", str(book_dir / sub),
                ],
                check=True,
            )

        (book_dir / "metadata.opf").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<package xmlns="http://www.idpf.org/2007/opf">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            "<dc:title>Morgenstjernen</dc:title>"
            "<dc:creator>Karl Ove Knausgård</dc:creator>"
            "<dc:description>En varm augustkveld stiger en enorm stjerne opp på himmelen.</dc:description>"
            "</metadata></package>",
            encoding="utf-8",
        )
        (book_dir / "reader.txt").write_text("Anders Ribu\n", encoding="utf-8")

        engine = AudiobookEngine(
            run_dir=self.run_dir,
            state_dir=self.state_dir,
            local_root=self.local_ab_dir,
            nas_root=self.nas_ab_dir,
            is_simulator=True,
        )
        books = engine.list_books(force_rescan=True)
        self.assertEqual(len(books), 1)
        b = books[0]
        self.assertEqual(b["source_kind"], "nas")
        self.assertEqual(b["title"], "Morgenstjernen")
        self.assertEqual(b["author"], "Karl Ove Knausgård")
        self.assertEqual(b["narrator"], "Anders Ribu")
        self.assertIn("enorm stjerne", b["description"])
        self.assertEqual(b["file_count"], 2)
        self.assertEqual(b["chapter_count"], 2)
        self.assertGreaterEqual(b["duration_sec"], 5)

        # Hopp til 4 sekunder skal lande i fil nr. 2 (CD 2/01 - Del 2.mp3) med lokal offset ~1 sek
        t2 = engine.resolve_playback_target(b["book_uid"], 4)
        self.assertIsNotNone(t2)
        assert t2 is not None
        self.assertEqual(t2["file_index"], 1)
        self.assertEqual(t2["chapter"]["index"], 1)

    def test_smart_rewind_and_upload_path_security(self) -> None:
        """Smart Auto-Rewind skalere med pauselengde, og opplastingsvask må blokkere traversal, symlinker og uautoriserte filtyper."""
        self.assertEqual(compute_smart_rewind_sec(15), 0)
        self.assertEqual(compute_smart_rewind_sec(600), 5)      # 10 min pause -> 5s
        self.assertEqual(compute_smart_rewind_sec(7200), 15)    # 2 timer pause -> 15s
        self.assertEqual(compute_smart_rewind_sec(100000), 30)  # >24 timer pause -> 30s

        # Gyldig lydboksti
        root, target, rel = sanitize_audiobook_upload_path("Jo Nesbø/Kniv.m4b", "")
        self.assertTrue(target.is_relative_to(root))
        self.assertTrue(rel.endswith("Kniv.m4b"))

        # Blokkér ikke-lydbok-filendelser (.exe / .py / .sh)
        with self.assertRaises(ValidationError):
            sanitize_audiobook_upload_path("exploit.py", "")
        with self.assertRaises(ValidationError):
            sanitize_audiobook_upload_path("payload.sh", "../../etc")

        # Blokkér opplasting gjennom eksisterende symlink i arkivet
        outside = self.tmp_dir / "outside_secret"
        outside.mkdir()
        sym_dir = self.local_ab_dir / "sym_escape"
        sym_dir.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValidationError):
            sanitize_audiobook_upload_path("sym_escape/Bok.m4b", "")

        # Verifiser fallback-matching på content_sig (tittel + forfatter) på tvers av LOKAL <-> NAS
        nas_book = {"book_uid": "ab_nas_999", "title": "Kniv", "author": "Jo Nesbø"}
        saved_rows = [
            {
                "book_uid": "ab_local_111",
                "book_title": "Kniv",
                "author": "Jo Nesbø",
                "book_position_sec": 1840,
                "updated_epoch": 1700000000.0,
            }
        ]
        matched = match_progress_for_book(nas_book, saved_rows)
        self.assertIsNotNone(matched)
        assert matched is not None
        self.assertEqual(matched["book_position_sec"], 1840)

    def test_multidisc_cd_to_single_m4b_ripper(self) -> None:
        """2 fysiske lydbok-CD-plater rippes og settes sammen til én sømløs kapitteldelt .m4b i lydbokarkivet."""
        engine = AudiobookEngine(
            run_dir=self.run_dir,
            state_dir=self.state_dir,
            local_root=self.local_ab_dir,
            nas_root=self.nas_ab_dir,
            is_simulator=True,
        )
        fake_cd = _FakeUsbCd(track_count=2)

        # Plate 1
        r1 = engine.start_cd_disc_rip(
            usb_cd=fake_cd,
            meta={"title": "Kongeriket", "author": "Jo Nesbø", "narrator": "Mads Ousdal", "description": "To brødre på fjellet."},
        )
        self.assertTrue(r1["ok"])
        for _ in range(50):
            if engine.get_cd_rip_status()["stage"] == "awaiting_next_disc":
                break
            time.sleep(0.1)
        self.assertEqual(engine.get_cd_rip_status()["discs_completed"], 1)

        # Plate 2
        r2 = engine.start_cd_disc_rip(usb_cd=fake_cd, meta={"title": "Kongeriket"})
        self.assertTrue(r2["ok"])
        for _ in range(50):
            if engine.get_cd_rip_status()["stage"] == "awaiting_next_disc":
                break
            time.sleep(0.1)
        self.assertEqual(engine.get_cd_rip_status()["discs_completed"], 2)

        # Fullfør til én .m4b
        fin = engine.finalize_cd_m4b({"title": "Kongeriket", "author": "Jo Nesbø", "narrator": "Mads Ousdal"})
        self.assertTrue(fin["ok"], fin)
        for _ in range(80):
            st = engine.get_cd_rip_status()
            if st["stage"] in {"done", "error"}:
                break
            time.sleep(0.1)

        final_state = engine.get_cd_rip_status()
        self.assertEqual(final_state["stage"], "done", final_state)

        books = engine.list_books(force_rescan=True)
        self.assertEqual(len(books), 1)
        self.assertEqual(books[0]["title"], "Kongeriket")
        self.assertEqual(books[0]["chapter_count"], 4)  # 2 plater x 2 spor = 4 innebygde kapitler

    def test_offline_download_metadata_path_containment_and_ios_aac_transcode(self) -> None:
        """Offline-nedlasting: eksponerer aldri abs_path, stopper path traversal/symlink, og transkoder .opus -> AAC .m4a."""
        ffmpeg = shutil.which("ffmpeg")
        self.assertIsNotNone(ffmpeg)

        opus_file = self.nas_ab_dir / "Hamsun" / "Sult.opus"
        opus_file.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                ffmpeg, "-y", "-loglevel", "error",
                "-f", "lavfi", "-i", "sine=frequency=360:duration=4",
                "-c:a", "libopus", "-b:a", "48k", str(opus_file),
            ],
            check=True,
        )

        engine = AudiobookEngine(
            run_dir=self.run_dir,
            state_dir=self.state_dir,
            local_root=self.local_ab_dir,
            nas_root=self.nas_ab_dir,
            is_simulator=True,
        )
        books = engine.list_books(force_rescan=True)
        self.assertEqual(len(books), 1)
        detail = engine.get_book(books[0]["book_uid"])
        assert detail is not None
        self.assertGreater(detail["total_size_bytes"], 500)

        pub_files = sanitize_public_book_files(detail)
        self.assertEqual(len(pub_files), 1)
        self.assertNotIn("abs_path", pub_files[0])
        self.assertNotIn("file_rel_path", pub_files[0])
        self.assertTrue(pub_files[0]["needs_ios_aac"])
        self.assertGreater(pub_files[0]["size_bytes"], 500)

        # Gyldig nedlastingssti fra NAS-arkivet
        dl_path, dl_mime = resolve_audiobook_download_path(detail, 0)
        self.assertEqual(dl_path, opus_file.resolve())
        self.assertIn("ogg", dl_mime)

        # Blokkér forsøk på path traversal eller ugyldig indeks
        with self.assertRaises(ValidationError):
            resolve_audiobook_download_path(detail, 5)
        tampered = {
            **detail,
            "files": [{**detail["files"][0], "file_rel_path": "../../etc/passwd"}],
        }
        with self.assertRaises(ValidationError):
            resolve_audiobook_download_path(tampered, 0)

        # Blokkér symlink som peker ut av arkivet
        outside_audio = self.tmp_dir / "secret.m4b"
        outside_audio.write_bytes(b"fake")
        sym_escape = self.nas_ab_dir / "Hamsun" / "escape.m4b"
        sym_escape.symlink_to(outside_audio)
        tampered_sym = {
            **detail,
            "files": [{**detail["files"][0], "file_rel_path": "Hamsun/escape.m4b"}],
        }
        with self.assertRaises(ValidationError):
            resolve_audiobook_download_path(tampered_sym, 0)

        # iOS AAC-kompatibilitetstranskodering (.opus -> +faststart .m4a med bevarte metadata)
        from app.validators import resolve_contained_path

        aac_res = engine.ensure_aac_compat_file(detail["book_uid"], 0)
        self.assertTrue(aac_res["ok"], aac_res)
        aac_path = resolve_contained_path(self.run_dir / "ab_aac_cache", str(aac_res["cache_filename"]))
        self.assertTrue(aac_path.is_file())
        self.assertGreater(aac_path.stat().st_size, 500)

    def test_offline_client_sync_newest_timestamp_wins_and_bookmark_dedup(self) -> None:
        """Offline -> Hjem-synk: nyeste tidsstempel vinner (aldri overskriv nyere hjemmelytting), klokkeskjevhet begrenses, bokmerker dedupliseres."""

        class _FakeSyncCursor:
            def __init__(self, state: dict) -> None:
                self._st = state
                self._next_one = None
                self._next_all = []

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def execute(self, sql: str, params: tuple = ()) -> None:
                q = " ".join(sql.split())
                if "FROM audiobook_profiles" in q:
                    prof_row = {"id": 1, "slug": "felles", "display_name": "Felles", "avatar_color": "#f59e0b", "is_default": True, "sort_order": 1}
                    self._next_one = prof_row
                    self._next_all = [prof_row]
                elif "SELECT EXTRACT(EPOCH FROM updated_at) AS cur_epoch FROM audiobook_progress" in q:
                    _, buid = params
                    rec = self._st["progress"].get(buid)
                    self._next_one = {"cur_epoch": rec["updated_epoch"]} if rec else None
                elif "INSERT INTO audiobook_progress" in q:
                    (
                        prof_id, buid, btitle, author, narrator, _cov,
                        sk, rel_p, ch_idx, ch_title, f_rel, f_pos, b_pos, b_dur,
                        spd, comp, _paused_dt, upd_dt,
                    ) = params
                    rec = {
                        "profile_id": prof_id,
                        "book_uid": buid,
                        "book_title": btitle,
                        "author": author,
                        "narrator": narrator,
                        "source_kind": sk,
                        "rel_path": rel_p,
                        "chapter_index": ch_idx,
                        "chapter_title": ch_title,
                        "file_rel_path": f_rel,
                        "file_position_sec": f_pos,
                        "book_position_sec": b_pos,
                        "book_duration_sec": b_dur,
                        "playback_speed": float(spd),
                        "completed": bool(comp),
                        "updated_epoch": upd_dt.timestamp(),
                        "last_paused_epoch": upd_dt.timestamp(),
                    }
                    self._st["progress"][buid] = rec
                    self._next_one = rec
                elif "SELECT 1 FROM audiobook_bookmarks" in q:
                    _, buid, bpos, bnote = params
                    exists = any(
                        b["book_uid"] == buid and b["book_position_sec"] == bpos and b["note"] == bnote
                        for b in self._st["bookmarks"]
                    )
                    self._next_one = {"one": 1} if exists else None
                elif "INSERT INTO audiobook_bookmarks" in q:
                    prof_id, buid, bpos, ch_idx, ch_title, bnote, bkind = params
                    bm = {
                        "id": len(self._st["bookmarks"]) + 1,
                        "profile_id": prof_id,
                        "book_uid": buid,
                        "book_position_sec": bpos,
                        "chapter_index": ch_idx,
                        "chapter_title": ch_title,
                        "note": bnote,
                        "kind": bkind,
                    }
                    self._st["bookmarks"].append(bm)
                    self._next_one = bm
                elif "FROM audiobook_progress WHERE profile_id =" in q:
                    self._next_all = list(self._st["progress"].values())

            def fetchone(self):
                return self._next_one

            def fetchall(self):
                return self._next_all

        class _FakeSyncConn:
            def __init__(self) -> None:
                self.state = {"progress": {}, "bookmarks": []}
                self.commits = 0

            def cursor(self):
                return _FakeSyncCursor(self.state)

            def commit(self) -> None:
                self.commits += 1

        conn = _FakeSyncConn()

        # 1. Mobil kommer hjem fra flytur med ny posisjon 2450s @ 1.25x og ett bokmerke
        res1 = merge_offline_client_sync(
            conn,
            profile_slug="felles",
            progress_items=[
                {
                    "book_uid": "ab_snomannen_1234",
                    "book_title": "Snømannen",
                    "author": "Jo Nesbø",
                    "book_position_sec": 2450,
                    "book_duration_sec": 10000,
                    "chapter_index": 3,
                    "chapter_title": "Kapittel 4",
                    "playback_speed": 1.25,
                    "updated_epoch": 1_700_005_000.0,
                }
            ],
            bookmark_items=[
                {
                    "book_uid": "ab_snomannen_1234",
                    "book_position_sec": 2400,
                    "chapter_index": 3,
                    "note": "Viktig spor",
                }
            ],
        )
        self.assertTrue(res1["ok"])
        self.assertEqual(res1["updated_books"], ["ab_snomannen_1234"])
        self.assertEqual(res1["added_bookmarks"], 1)
        self.assertEqual(conn.state["progress"]["ab_snomannen_1234"]["book_position_sec"], 2450)
        self.assertEqual(conn.state["progress"]["ab_snomannen_1234"]["playback_speed"], 1.25)

        # 2. En eldre frakoblet iPad (updated_epoch 1_700_001_000 < 1_700_005_000) prøver å synke gammel posisjon (300s) + samme bokmerke:
        #    Nyere posisjon på server skal IKKE overskrives, og bokmerket skal IKKE dupliseres!
        res2 = merge_offline_client_sync(
            conn,
            profile_slug="felles",
            progress_items=[
                {
                    "book_uid": "ab_snomannen_1234",
                    "book_title": "Snømannen",
                    "book_position_sec": 300,
                    "book_duration_sec": 10000,
                    "updated_epoch": 1_700_001_000.0,
                }
            ],
            bookmark_items=[
                {
                    "book_uid": "ab_snomannen_1234",
                    "book_position_sec": 2400,
                    "chapter_index": 3,
                    "note": "Viktig spor",
                }
            ],
        )
        self.assertEqual(res2["updated_books"], [])
        self.assertEqual(res2["added_bookmarks"], 0)
        self.assertEqual(conn.state["progress"]["ab_snomannen_1234"]["book_position_sec"], 2450)

        # 3. Fremtidig klokkeskjevhet (+1 år frem i tid) begrenses til <= time.time() + 60s
        now_before = time.time()
        merge_offline_client_sync(
            conn,
            profile_slug="felles",
            progress_items=[
                {
                    "book_uid": "ab_snomannen_1234",
                    "book_title": "Snømannen",
                    "book_position_sec": 3100,
                    "book_duration_sec": 10000,
                    "updated_epoch": now_before + 31_536_000.0,
                }
            ],
        )
        self.assertLessEqual(conn.state["progress"]["ab_snomannen_1234"]["updated_epoch"], time.time() + 65.0)
        self.assertEqual(conn.state["progress"]["ab_snomannen_1234"]["book_position_sec"], 3100)

    def test_service_worker_http_206_chunk_boundary_range_streaming(self) -> None:
        """Verifiserer i Node.js at /sw.js sin serveOfflineAudiobookRange leverer eksakte bytes (HTTP 206) på tvers av 3 IndexedDB-blokker."""
        node = shutil.which("node")
        self.assertIsNotNone(node, "node må være installert for Service Worker HTTP 206-test")

        web_py_src = (REPO_ROOT / "app" / "routes" / "web.py").read_text(encoding="utf-8")
        start_idx = web_py_src.index("async function serveOfflineAudiobookRange(")
        end_idx = web_py_src.index("async function handleNavigationRequest(")
        fn_js = (
            web_py_src[start_idx:end_idx]
            .replace("{{", "{")
            .replace("}}", "}")
            .replace("\\\\d", "\\d")
        )

        node_harness = f"""
const DEFAULT_CHUNK_BYTES = 4 * 1024 * 1024;
const MAX_RANGE_WINDOW = 8 * 1024 * 1024;
const CHUNK_SZ = 65536;
const TOTAL_SZ = 150000; // Strekker seg over 3 blokker (65536 + 65536 + 18928)

const fullData = new Uint8Array(TOTAL_SZ);
for (let i = 0; i < TOTAL_SZ; i++) fullData[i] = (i * 31 + 7) & 0xff;

const fakeStores = {{
  books: new Map([
    ['ab_offline_test', {{
      book_uid: 'ab_offline_test',
      files: [{{ file_index: 0, actual_size_bytes: TOTAL_SZ, chunk_size: CHUNK_SZ, mime_type: 'audio/mp4' }}]
    }}]
  ]),
  audio_chunks: new Map([
    ['ab_offline_test::0::0', fullData.slice(0, CHUNK_SZ).buffer],
    ['ab_offline_test::0::1', fullData.slice(CHUNK_SZ, CHUNK_SZ * 2).buffer],
    ['ab_offline_test::0::2', fullData.slice(CHUNK_SZ * 2, TOTAL_SZ).buffer],
  ])
}};

async function openOfflineDb() {{ return {{ close() {{}} }}; }}
async function idbGet(_db, store, key) {{ return fakeStores[store].get(key); }}

{fn_js}

(async () => {{
  // 1. Spør etter Range som krysser både blokk 0 -> 1 og blokk 1 -> 2 (bytes=65500-131100)
  const req = new Request('https://midio.local/offline-media/audiobooks/ab_offline_test/0', {{
    headers: {{ Range: 'bytes=65500-131100' }}
  }});
  const resp = await serveOfflineAudiobookRange(req, 'ab_offline_test', 0);
  if (resp.status !== 206) throw new Error('Expected 206, got ' + resp.status);
  const cr = resp.headers.get('Content-Range');
  if (cr !== 'bytes 65500-131100/150000') throw new Error('Bad Content-Range: ' + cr);
  const out = new Uint8Array(await resp.arrayBuffer());
  const expectedLen = 131100 - 65500 + 1;
  if (out.byteLength !== expectedLen) throw new Error('Bad length: ' + out.byteLength);
  for (let i = 0; i < expectedLen; i++) {{
    if (out[i] !== fullData[65500 + i]) {{
      throw new Error('Byte mismatch at offset ' + i);
    }}
  }}

  // 2. Spør utenfor filslutt -> skal gi HTTP 416
  const badReq = new Request('https://midio.local/offline-media/audiobooks/ab_offline_test/0', {{
    headers: {{ Range: 'bytes=200000-200100' }}
  }});
  const badResp = await serveOfflineAudiobookRange(badReq, 'ab_offline_test', 0);
  if (badResp.status !== 416) throw new Error('Expected 416, got ' + badResp.status);
  console.log('SW_206_RANGE_OK');
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
        proc = subprocess.run([node, "-e", node_harness], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, f"Node SW HTTP 206-test feilet:\n{proc.stderr}\n{proc.stdout}")
        self.assertIn("SW_206_RANGE_OK", proc.stdout)

    def test_flat_nas_root_grouping_ordering_and_probe_self_healing(self) -> None:
        """Flat NAS-rotmappe: samler flerfilsbøker, holder enkeltstående serie-.m4b adskilt, sorterer CD1/CD2 riktig og selvheler tomme prober."""
        ffmpeg = shutil.which("ffmpeg")
        self.assertIsNotNone(ffmpeg)

        def make_audio(dest: Path, *, dur: int = 2, meta: list[str] | None = None, fmt: str | None = None) -> None:
            cmd = [
                ffmpeg, "-y", "-loglevel", "error",
                "-f", "lavfi", "-i", f"sine=frequency=350:duration={dur}",
            ]
            if dest.suffix.lower() == ".mp3":
                cmd.extend(["-c:a", "libmp3lame", "-b:a", "64k"])
            else:
                cmd.extend(["-c:a", "aac", "-b:a", "64k"])
            for m in (meta or []):
                cmd.extend(["-metadata", m])
            if fmt:
                cmd.extend(["-f", fmt])
            cmd.append(str(dest))
            subprocess.run(cmd, check=True)

        # 1. Flerplate MP3-bok i rotmappen UTEN disc-tag der track starter på 1 per CD ("1-01 ..", "2-01 ..")
        for fn, trk in (
            ("1-01 Det tapte symbol.mp3", "1/2"),
            ("1-02 Det tapte symbol.mp3", "2/2"),
            ("2-01 Det tapte symbol.mp3", "1/2"),
            ("2-02 Det tapte symbol.mp3", "2/2"),
        ):
            make_audio(
                self.nas_ab_dir / fn,
                meta=[
                    "album=Det tapte symbol",
                    f"track={trk}",
                    "artist=Dan Brown/Lest av Anders Ribu",
                ],
            )

        # 2. Flerdelt .m4b-bok ("Part 1" + "Part 2") + utilsiktet Finder-duplikatkopi ("Part 1 1.m4b")
        p1 = self.nas_ab_dir / "01 Gone - Pesten (4), Part 1.m4b"
        p1_dup = self.nas_ab_dir / "01 Gone - Pesten (4), Part 1 1.m4b"
        p2 = self.nas_ab_dir / "02 Gone - Pesten (4), Part 2.m4b"
        make_audio(
            p1,
            dur=6,
            meta=[
                "title=Gone - Pesten (4), Part 1",
                "album=Gone - Pesten (4)",
                "artist=Michael Grant",
                "track=1/2",
                "lyrics=En farlig smitte sprer seg i sonen.",
            ],
            fmt="ipod",
        )
        shutil.copyfile(p1, p1_dup)
        make_audio(
            p2,
            dur=5,
            meta=[
                "title=Gone - Pesten (4), Part 2",
                "album=Gone - Pesten (4)",
                "artist=Michael Grant",
                "track=2/2",
            ],
            fmt="ipod",
        )

        # 3. To FRITTSTÅENDE .m4b-bøker i samme serie (trk=1/1) der album-tag etter nummerrensing ellers ville kollidert
        make_audio(
            self.nas_ab_dir / "01 1. Artemis Fowl.m4b",
            meta=["title=1. Artemis Fowl", "album=1. Artemis Fowl", "artist=Eoin Colfer", "track=1/1"],
            fmt="ipod",
        )
        make_audio(
            self.nas_ab_dir / "01 3. Artemis Fowl - Evighetskoden.m4b",
            meta=["title=3. Artemis Fowl - Evighetskoden", "album=3. Artemis Fowl", "artist=Eoin Colfer", "track=1/1"],
            fmt="ipod",
        )

        # 4. Umerket flerfilsbok i rotmappen (null ID3-tags, kun sekvensielle filnavn)
        for fn in ("Avgrunnen 01001.mp3", "Avgrunnen 01002.mp3", "Avgrunnen 01003.mp3"):
            make_audio(self.nas_ab_dir / fn)

        engine = AudiobookEngine(
            run_dir=self.run_dir,
            state_dir=self.state_dir,
            local_root=self.local_ab_dir,
            nas_root=self.nas_ab_dir,
            is_simulator=True,
        )
        # Simuler en tidligere avbrutt/tom SMB-probe på Part 1 for å verifisere selvheling
        st_p1 = p1.stat()
        engine._file_probe_cache[str(p1)] = {
            "sig": f"{int(st_p1.st_mtime)}:{st_p1.st_size}",
            "duration_sec": 0.0,
            "tags": {},
            "chapters": [],
            "has_embedded_art": False,
            "codec": "M4B",
        }

        books = engine.list_books(force_rescan=True)
        by_title = {b["title"]: b for b in books}
        self.assertEqual(
            sorted(by_title.keys()),
            sorted(["Det tapte symbol", "Gone - Pesten (4)", "Artemis Fowl", "Artemis Fowl - Evighetskoden", "Avgrunnen"]),
        )

        # Verifiser forfatter/innleser-splitting og eksakt CD1 -> CD2 rekkefølge på "Det tapte symbol"
        dts = engine.get_book(by_title["Det tapte symbol"]["book_uid"])
        assert dts is not None
        self.assertEqual(dts["author"], "Dan Brown")
        self.assertEqual(dts["narrator"], "Anders Ribu")
        self.assertEqual(
            [f["file_rel_path"] for f in dts["files"]],
            [
                "1-01 Det tapte symbol.mp3",
                "1-02 Det tapte symbol.mp3",
                "2-01 Det tapte symbol.mp3",
                "2-02 Det tapte symbol.mp3",
            ],
        )

        # Verifiser selvheling av Part 1, deduplikasjon av "Part 1 1.m4b", og beskrivelse fra lyrics-tag
        gone = engine.get_book(by_title["Gone - Pesten (4)"]["book_uid"])
        assert gone is not None
        self.assertEqual(gone["file_count"], 2)
        self.assertIn("farlig smitte", gone["description"])
        self.assertEqual(
            [f["file_rel_path"] for f in gone["files"]],
            ["01 Gone - Pesten (4), Part 1.m4b", "02 Gone - Pesten (4), Part 2.m4b"],
        )

        # Verifiser at umerket flerfilsbok ble samlet i stigende rekkefølge
        avg = engine.get_book(by_title["Avgrunnen"]["book_uid"])
        assert avg is not None
        self.assertEqual(avg["file_count"], 3)
        self.assertEqual(
            [f["file_rel_path"] for f in avg["files"]],
            ["Avgrunnen 01001.mp3", "Avgrunnen 01002.mp3", "Avgrunnen 01003.mp3"],
        )

    def test_audiobook_cover_conditional_caching_and_no_flicker_shelf_reconcile(self) -> None:
        """Bokomslag bruker conditional send_file (ETag/304) og bokhyllen beholder eksisterende <img>-noder uten blinking."""
        web_py = (REPO_ROOT / "app" / "routes" / "web.py").read_text(encoding="utf-8")
        self.assertIn("send_file(art_path, mimetype=mime, max_age=86400, conditional=True)", web_py)
        self.assertIn("'Cache-Control': 'private, max-age=3600'", web_py)

        app_js_path = REPO_ROOT / "app" / "static" / "js" / "app.js"
        app_js = app_js_path.read_text(encoding="utf-8")
        self.assertIn("function reconcileAudiobookGrid(", app_js)
        self.assertIn("function computeAudiobookCardSignature(", app_js)

        node_bin = shutil.which("node")
        if node_bin:
            chk = subprocess.run([node_bin, "--check", str(app_js_path)], capture_output=True, text=True, check=False)
            self.assertEqual(chk.returncode, 0, chk.stderr)

    def test_sibling_cd_subfolder_merge_mojibake_repair_and_cross_slot_deduplication(self) -> None:
        """Verifiserer at 'Tittel CD 01..03'-undermapper slås sammen til 1 bok, mojibake/plassholder-tags renses og duplikater på nas_1/nas_2 dedupliseres."""

        def make_mp3(path: Path, meta: list[str] | None = None) -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            cmd = [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "anullsrc=r=22050:cl=mono",
                "-t", "0.25",
            ]
            for m in meta or []:
                cmd.extend(["-metadata", m])
            cmd.extend(["-c:a", "libmp3lame", "-q:a", "9", str(path)])
            subprocess.run(cmd, check=True, timeout=15)

        # 1. Søskenmapper "JAN GUILLOU - Riket ved veiens ende CD 01..03" -> skal bli ÉN samlet lydbok!
        jg_root = self.nas_ab_dir / "nas_1" / "JAN GUILLOU - Riket ved veiens ende"
        for cd_num in (1, 2, 3):
            cd_dir = jg_root / f"JAN GUILLOU - Riket ved veiens ende CD {cd_num:02d}"
            make_mp3(cd_dir / "01 Spor 1.mp3", meta=["artist=JAN GUILLOU", f"album=Riket ved veiens ende CD {cd_num:02d}"])
            make_mp3(cd_dir / "02 Spor 2.mp3", meta=["artist=JAN GUILLOU", f"album=Riket ved veiens ende CD {cd_num:02d}"])

        # 2. Mojibake i tag ("Emil fra LÃ¸nneberget") + "#3" i forfatternavn -> reparert UTF-8 og ren forfatter
        make_mp3(
            self.nas_ab_dir / "nas_1" / "Astrid Lindgren" / "Emil" / "01 Emil.mp3",
            meta=["title=Emil fra LÃ¸nneberget", "album=Emil fra LÃ¸nneberget", "artist=Astrid Lindgren #3"],
        )

        # 3. Plassholder-tags ("title" / "artist") skal forkastes til fordel for mappenavnet
        make_mp3(
            self.nas_ab_dir / "nas_1" / "Arthur Conan Doyle - Sherlock Holmes" / "01 Track01.mp3",
            meta=["title=title", "album=title", "artist=artist"],
        )

        # 4. Identisk duplikatbok på både nas_1 og nas_2 -> skal dedupliseres til 1 bok med alternate_uids
        for slot in ("nas_1", "nas_2"):
            make_mp3(
                self.nas_ab_dir / slot / "Alex Rider - Stormbreaker (1)" / "01 Stormbreaker.mp3",
                meta=["album=Alex Rider - Stormbreaker (1)", "artist=Anthony Horowitz"],
            )

        # 5. Søsken-CD-mapper med kortere stamme enn foreldremappen + søsken-CD-mapper rett i felles "Lydbøker"-mappe (uten ValueError på relative_to)
        kn_parent = self.nas_ab_dir / "nas_2" / "Lydbøker" / "Anne-Cath. Vestly - Lillebror og Knerten - Knerten gifter seg #3 - Norsk lydbok"
        make_mp3(kn_parent / "Knerten gifter seg CD1" / "01 Kap 1.mp3", meta=["artist=Anne-Cath. Vestly", "album=Knerten gifter seg CD1"])
        make_mp3(kn_parent / "Knerten gifter seg CD2" / "01 Kap 4.mp3", meta=["artist=Anne-Cath. Vestly", "album=Knerten gifter seg CD2"])

        make_mp3(self.nas_ab_dir / "nas_2" / "Lydbøker" / "Mysteriet CD1" / "01 Del 1.mp3", meta=["artist=Knut Faldbakken", "album=Mysteriet CD1"])
        make_mp3(self.nas_ab_dir / "nas_2" / "Lydbøker" / "Mysteriet CD2" / "01 Del 2.mp3", meta=["artist=Knut Faldbakken", "album=Mysteriet CD2"])

        engine = AudiobookEngine(
            run_dir=self.run_dir,
            state_dir=self.state_dir,
            local_root=self.local_ab_dir,
            nas_root=self.nas_ab_dir,
            is_simulator=True,
        )
        books = engine.list_books(force_rescan=True)
        by_title = {b["title"]: b for b in books}

        self.assertIn("Riket ved veiens ende", by_title)
        riket = engine.get_book(by_title["Riket ved veiens ende"]["book_uid"])
        assert riket is not None
        self.assertEqual(riket["author"], "Jan Guillou")
        self.assertEqual(riket["file_count"], 6)

        self.assertIn("Emil fra Lønneberget", by_title)
        self.assertEqual(by_title["Emil fra Lønneberget"]["author"], "Astrid Lindgren")

        self.assertIn("Sherlock Holmes", by_title)
        self.assertEqual(by_title["Sherlock Holmes"]["author"], "Arthur Conan Doyle")

        storm_hits = [b for b in books if "stormbreaker" in b["title"].lower()]
        self.assertEqual(len(storm_hits), 1)
        self.assertEqual(storm_hits[0]["series"], "Alex Rider")
        self.assertEqual(storm_hits[0]["series_part"], "1")

        # Diakritikk-tolerant backend-søk ("lonneberget" treffer "Lønneberget")
        q_hits = engine.list_books(query="lonneberget")
        self.assertEqual(len(q_hits), 1)
        self.assertEqual(q_hits[0]["title"], "Emil fra Lønneberget")

        kn_hits = [b for b in books if "knerten" in b["title"].lower()]
        self.assertEqual(len(kn_hits), 1)
        myst_hits = [b for b in books if "mysteriet" in b["title"].lower()]
        self.assertEqual(len(myst_hits), 1)


if __name__ == "__main__":
    unittest.main()
