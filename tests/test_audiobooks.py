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
    sanitize_audiobook_upload_path,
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
        self._orig_ab_env = os.environ.get("MIDIO_AUDIOBOOKS_DIR")
        os.environ["MIDIO_AUDIOBOOKS_DIR"] = str(self.local_ab_dir)

    def tearDown(self) -> None:
        if self._orig_ab_env is None:
            os.environ.pop("MIDIO_AUDIOBOOKS_DIR", None)
        else:
            os.environ["MIDIO_AUDIOBOOKS_DIR"] = self._orig_ab_env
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


if __name__ == "__main__":
    unittest.main()
