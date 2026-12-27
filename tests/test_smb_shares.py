"""Automatiserte enhetstester for SMB/CIFS-deling av både Musikk og Lydbøker (anonym + brukernavn/passord)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# Sikre at tester kan kjøres både i Docker-containeren og rett på Linux-verten
try:
    import flask as _flask_mod  # noqa: F401
except ModuleNotFoundError:
    _fake_flask = types.ModuleType("flask")
    _fake_flask.current_app = types.SimpleNamespace(config={"SECRET_KEY": "unit-test-secret-key"})
    sys.modules["flask"] = _fake_flask

try:
    import app as _midio_app_pkg  # noqa: F401
except ModuleNotFoundError:
    _pkg = types.ModuleType("app")
    _pkg.__path__ = [str(REPO_ROOT / "app")]
    sys.modules["app"] = _pkg
    _svc_pkg = types.ModuleType("app.services")
    _svc_pkg.__path__ = [str(REPO_ROOT / "app" / "services")]
    sys.modules["app.services"] = _svc_pkg
    _hc = types.ModuleType("app.hostd_client")
    _hc.hostd_rpc = lambda *a, **kw: {"ok": False}
    sys.modules["app.hostd_client"] = _hc

from app.services.audiobooks import (
    load_audiobook_nas_config,
    public_audiobook_nas_view,
    validate_and_save_audiobook_nas_config,
)
from app.services.nas_music import (
    build_normalized_smb_config,
    decrypt_nas_secret,
    load_music_smb_config,
    parse_unc_or_smb_fields,
    public_music_smb_view,
    validate_and_save_music_smb_config,
)
from app.validators import ValidationError
from hostd.backends.airplay_sender import OwnToneMultiroomController
from hostd.backends.audiobook_engine import AudiobookEngine
from hostd.hooks import manage_audiobook_nas as nas_hook


class _FakeDbConn:
    """Lettvekts in-memory app_settings-stub for testing av kryptert SMB-lagring."""

    def __init__(self) -> None:
        self.store: dict[str, dict] = {}
        self.committed = False

    def cursor(self) -> "_FakeCursor":
        return _FakeCursor(self)

    def commit(self) -> None:
        self.committed = True


class _FakeCursor:
    def __init__(self, conn: _FakeDbConn) -> None:
        self._conn = conn
        self._last_row: dict | None = None

    def __enter__(self) -> "_FakeCursor":
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def execute(self, sql: str, params: tuple = ()) -> None:
        key = "audiobook_nas_config"
        for k in ("music_smb_config", "audiobook_nas_config", "movie_nas_config", "nas_music_config"):
            if f"'{k}'" in sql:
                key = k
                break
        if "SELECT value_json" in sql:
            val = self._conn.store.get(key)
            self._last_row = {"value_json": val} if val is not None else None
        elif "INSERT INTO app_settings" in sql:
            self._conn.store[key] = json.loads(params[0])

    def fetchone(self) -> dict | None:
        return self._last_row


class SmbShareMusicAndAudiobooksTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="midio_smb_test_"))
        self._app_ctx = None
        try:
            import flask

            if hasattr(flask, "Flask"):
                app = flask.Flask("smb_test")
                app.config["SECRET_KEY"] = "test-smb-secret-key-2026"
                self._app_ctx = app.app_context()
                self._app_ctx.push()
        except Exception:
            pass

    def tearDown(self) -> None:
        if self._app_ctx is not None:
            self._app_ctx.pop()
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_unc_and_smb_url_parsing(self) -> None:
        self.assertEqual(
            parse_unc_or_smb_fields(r"\\192.168.16.10\Musikk\FLAC", "", ""),
            ("192.168.16.10", "Musikk", "FLAC"),
        )
        self.assertEqual(
            parse_unc_or_smb_fields("smb://synology.local/media/Audiobooks/Norsk", "", ""),
            ("synology.local", "media", "Audiobooks/Norsk"),
        )
        self.assertEqual(
            parse_unc_or_smb_fields("//192.168.1.50/Music", "", "Jazz/2026"),
            ("192.168.1.50", "Music", "Jazz/2026"),
        )
        self.assertEqual(
            nas_hook.parse_smb_location_fields(r"\\truenas.local\tank\Lydbøker", "", ""),
            ("truenas.local", "tank", "Lydbøker"),
        )

    def test_music_smb_anonymous_and_credentials_lifecycle(self) -> None:
        conn = _FakeDbConn()

        # 1. Lagre med brukernavn, passord og domene
        stored_cred, payload_cred = validate_and_save_music_smb_config(
            conn,
            {
                "enabled": True,
                "protocol": "smb",
                "auth_mode": "credentials",
                "host": r"\\192.168.16.25\Music\FLAC",
                "share": "",
                "username": "hifi_reader",
                "password": "TopSecretPassword!42",
                "domain": "WORKGROUP",
                "smb_version": "3.1.1",
            },
        )
        self.assertEqual(stored_cred["auth_mode"], "credentials")
        self.assertEqual(stored_cred["host"], "192.168.16.25")
        self.assertEqual(stored_cred["share"], "Music")
        self.assertEqual(stored_cred["subdir"], "FLAC")
        self.assertEqual(stored_cred["username"], "hifi_reader")
        self.assertEqual(stored_cred["domain"], "WORKGROUP")
        self.assertEqual(stored_cred["smb_version"], "3.1.1")
        self.assertNotEqual(stored_cred["password_enc"], "TopSecretPassword!42")
        self.assertEqual(decrypt_nas_secret(stored_cred["password_enc"]), "TopSecretPassword!42")
        self.assertEqual(payload_cred["password"], "TopSecretPassword!42")

        pub = public_music_smb_view(load_music_smb_config(conn))
        self.assertTrue(pub["has_password"])
        self.assertNotIn("password_enc", pub)

        # 2. Oppdater undermappe uten å skrive passord på nytt -> kryptert passord beholdes
        _stored_keep, payload_keep = validate_and_save_music_smb_config(
            conn,
            {
                "enabled": True,
                "auth_mode": "credentials",
                "subdir": "HiRes",
                "password": "",
            },
        )
        self.assertEqual(payload_keep["subdir"], "HiRes")
        self.assertEqual(payload_keep["password"], "TopSecretPassword!42")

        # 3. Bytt til Anonym / Gjest -> gammelt brukernavn og kryptert passord slettes rent!
        stored_anon, payload_anon = validate_and_save_music_smb_config(
            conn,
            {
                "enabled": True,
                "protocol": "smb",
                "auth_mode": "anonymous",
                "host": "192.168.16.25",
                "share": "PublicMusic",
                "subdir": "",
            },
        )
        self.assertEqual(stored_anon["auth_mode"], "anonymous")
        self.assertEqual(stored_anon["username"], "")
        self.assertEqual(stored_anon["password_enc"], "")
        self.assertEqual(payload_anon["auth_mode"], "anonymous")
        self.assertEqual(payload_anon["username"], "")
        self.assertEqual(payload_anon["password"], "")

    def test_audiobook_smb_anonymous_and_credentials_validation(self) -> None:
        conn = _FakeDbConn()

        # Credentials uten brukernavn skal avvises med tydelig feilmelding
        with self.assertRaises(ValidationError):
            validate_and_save_audiobook_nas_config(
                conn,
                {
                    "enabled": True,
                    "protocol": "smb",
                    "auth_mode": "credentials",
                    "host": "192.168.16.10",
                    "share": "Audiobooks",
                    "username": "",
                    "password": "secret",
                },
            )

        # Path traversal i share eller subdir skal blokkeres
        with self.assertRaises(ValidationError):
            build_normalized_smb_config(
                {},
                {
                    "enabled": True,
                    "protocol": "smb",
                    "auth_mode": "anonymous",
                    "host": "192.168.16.10",
                    "share": "../etc",
                },
            )

        # Loopback skal blokkeres
        with self.assertRaises(ValidationError):
            build_normalized_smb_config(
                {},
                {
                    "enabled": True,
                    "protocol": "smb",
                    "auth_mode": "anonymous",
                    "host": "127.0.0.1",
                    "share": "Audiobooks",
                },
            )

        # Anonym lydbok-share med undermappe lagres rent
        stored_ab, payload_ab = validate_and_save_audiobook_nas_config(
            conn,
            {
                "enabled": True,
                "protocol": "smb",
                "auth_mode": "anonymous",
                "host": "192.168.16.40",
                "share": "Media",
                "subdir": "Lydbøker/Barn",
                "smb_version": "auto",
            },
        )
        pub_ab = public_audiobook_nas_view(load_audiobook_nas_config(conn))
        self.assertEqual(pub_ab["auth_mode"], "anonymous")
        self.assertEqual(pub_ab["subdir"], "Lydbøker/Barn")
        self.assertEqual(payload_ab["subdir"], "Lydbøker/Barn")
        self.assertFalse(pub_ab["has_password"])

    def test_music_smb_tracks_discovered_with_clean_artist_album_metadata(self) -> None:
        media_dir = self.tmp_dir / "owntone-media"
        smb_album_dir = media_dir / "SMB" / "Pink Floyd" / "Dark Side of the Moon"
        local_album_dir = media_dir / "Daft Punk" / "Discovery"
        smb_album_dir.mkdir(parents=True, exist_ok=True)
        local_album_dir.mkdir(parents=True, exist_ok=True)

        (smb_album_dir / "01 - Speak to Me.flac").write_bytes(b"fLaC\x00\x00\x00\x22")
        (local_album_dir / "01 - One More Time.flac").write_bytes(b"fLaC\x00\x00\x00\x22")

        with mock.patch.dict(os.environ, {"MIDIO_OWNTONE_MEDIA_DIR": str(media_dir)}):
            ctrl = OwnToneMultiroomController(env_mode="dev")
            tracks = ctrl.list_local_library("")

        smb_tracks = [t for t in tracks if t.get("is_smb")]
        self.assertEqual(len(smb_tracks), 1)
        self.assertEqual(smb_tracks[0]["title"], "Speak to Me")
        self.assertEqual(smb_tracks[0]["artist"], "Pink Floyd")
        self.assertEqual(smb_tracks[0]["album"], "Dark Side of the Moon")
        self.assertEqual(smb_tracks[0]["folder"], "SMB/Pink Floyd/Dark Side of the Moon")

        non_smb = [t for t in tracks if t.get("folder") == "Daft Punk/Discovery"]
        self.assertEqual(len(non_smb), 1)
        self.assertFalse(non_smb[0]["is_smb"])
        self.assertEqual(non_smb[0]["artist"], "Daft Punk")

    def test_audiobook_engine_simulator_smb_mount_and_scan(self) -> None:
        run_dir = self.tmp_dir / "run"
        state_dir = self.tmp_dir / "state"
        local_ab = self.tmp_dir / "ab_local"
        nas_ab = self.tmp_dir / "ab_nas"
        for d in (run_dir, state_dir, local_ab, nas_ab):
            d.mkdir(parents=True, exist_ok=True)

        with mock.patch.dict(
            os.environ,
            {"MIDIO_AUDIOBOOKS_DIR": str(local_ab), "MIDIO_AUDIOBOOKS_NAS_DIR": str(nas_ab)},
        ):
            eng = AudiobookEngine(run_dir=run_dir, state_dir=state_dir, is_simulator=True)
            self.assertFalse(eng.get_nas_mount_status()["mounted"])

            m_res = eng.mount_nas_share(
                {
                    "protocol": "smb",
                    "auth_mode": "anonymous",
                    "host": "192.168.16.10",
                    "share": "media",
                    "subdir": "Audiobooks",
                }
            )
            self.assertTrue(m_res["ok"])
            self.assertEqual(m_res["source"], "//192.168.16.10/media/Audiobooks")
            self.assertEqual(m_res["auth_mode"], "anonymous")
            self.assertTrue(eng.get_nas_mount_status()["mounted"])

            u_res = eng.unmount_nas_share()
            self.assertTrue(u_res["ok"])
            self.assertFalse(eng.get_nas_mount_status()["mounted"])

    def test_hook_target_whitelist_and_error_translation(self) -> None:
        # Ukjent monteringsmål skal avvises umiddelbart med SystemExit(1)
        with mock.patch("sys.stdout"):
            with self.assertRaises(SystemExit) as ctx:
                nas_hook._resolve_target_point("/etc/shadow")
            self.assertEqual(ctx.exception.code, 1)

        k_music, mp_music = nas_hook._resolve_target_point("music")
        self.assertEqual(k_music, "music")
        self.assertEqual(mp_music, Path("/var/lib/midio/owntone-media/SMB"))

        k_ab, mp_ab = nas_hook._resolve_target_point("audiobooks")
        self.assertEqual(k_ab, "audiobooks")
        self.assertEqual(mp_ab, Path("/var/lib/midio/audiobooks-nas"))

        msg_anon = nas_hook._humanize_cifs_error("mount error(13): Permission denied", is_anonymous=True, share_path="Music")
        self.assertIn("anonym/gjestetilgang", msg_anon)
        msg_cred = nas_hook._humanize_cifs_error("mount error(13): Permission denied", is_anonymous=False, share_path="Music")
        self.assertIn("brukernavn, passord", msg_cred)
        self.assertEqual(nas_hook._ordered_smb_versions("2.1")[0], "2.1")
        self.assertEqual(nas_hook._ordered_smb_versions("auto"), ["3.1.1", "3.0", "2.1", "2.0"])

    def test_deep_subfolder_metadata_intelligence_never_displays_raw_filenames(self) -> None:
        """Tester rekursiv undermappeskanning, metadata-konsensus, disc/track-sortering og 0 % rå filnavn."""
        ffmpeg = shutil.which("ffmpeg")
        self.assertIsNotNone(ffmpeg, "ffmpeg kreves for metadata-testen")

        run_dir = self.tmp_dir / "run_meta"
        state_dir = self.tmp_dir / "state_meta"
        local_ab = self.tmp_dir / "ab_local_meta"
        nas_ab = self.tmp_dir / "ab_nas_meta"
        for d in (run_dir, state_dir, local_ab, nas_ab):
            d.mkdir(parents=True, exist_ok=True)

        # 1. Dyp mappestruktur med NAS-støy (@eaDir), kaotiske filnavn og del-undermapper i 2 nivåer
        book_folder = nas_ab / "Lydbøker" / "Krim" / "04_weird_folder"
        disc1_audio = book_folder / "Disc 1 (of 2)" / "MP3"
        disc2_audio = book_folder / "Disc 2 (of 2)" / "MP3"
        synology_junk = book_folder / "@eaDir"
        for d in (disc1_audio, disc2_audio, synology_junk):
            d.mkdir(parents=True, exist_ok=True)

        # Søppelfil i Synology @eaDir som må ignoreres fullstendig
        subprocess.run(
            [ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=200:duration=1", "-c:a", "libmp3lame", str(synology_junk / "junk.mp3")],
            check=True,
        )

        # Spor 2 på Disc 1 har alfabetisk tidligere filnavn ('aa_...') enn Spor 1 ('zz_...'), men metadata track=2 vs track=1!
        # Spor 1 på Disc 1 har dessuten elendig title-tag ("Track 01") og iTunes SoundCheck hex i comment.
        subprocess.run(
            [
                ffmpeg, "-y", "-loglevel", "error",
                "-f", "lavfi", "-i", "sine=frequency=320:duration=2",
                "-metadata", "album=Hodejegerne (CD 1) [Unabridged]",
                "-metadata", "artist=Nesbø, Jo",
                "-metadata", "track=1/2",
                "-metadata", "disc=1/2",
                "-metadata", "title=Track 01",
                "-metadata", "comment=000002A4 0000029E 00001420 00001500 00012345 00012345",
                "-c:a", "libmp3lame", "-b:a", "64k",
                str(disc1_audio / "zz_001_ibo_9788203364512_r1.mp3"),
            ],
            check=True,
        )
        subprocess.run(
            [
                ffmpeg, "-y", "-loglevel", "error",
                "-f", "lavfi", "-i", "sine=frequency=380:duration=2",
                "-metadata", "album=Hodejegerne - Disc 1 [Lydbok]",
                "-metadata", "album_artist=Jo Nesbø",
                "-metadata", "track=2/2",
                "-metadata", "disc=1/2",
                "-metadata", "title=Jo Nesbø - Hodejegerne - Kapittel 2: Galleriet",
                "-c:a", "libmp3lame", "-b:a", "64k",
                str(disc1_audio / "aa_002_ibo_9788203364512_r1.mp3"),
            ],
            check=True,
        )
        subprocess.run(
            [
                ffmpeg, "-y", "-loglevel", "error",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                "-metadata", "album=Hodejegerne (CD 2)",
                "-metadata", "album_artist=Jo Nesbø",
                "-metadata", "track=1/1",
                "-metadata", "disc=2/2",
                "-metadata", "title=003_ibo_9788203364512_64kbps.mp3",
                "-c:a", "libmp3lame", "-b:a", "64k",
                str(disc2_audio / "003_ibo_9788203364512_64kbps.mp3"),
            ],
            check=True,
        )
        (book_folder / "book.nfo").write_text(
            "====================================\n"
            "Title: Hodejegerne\n"
            "Author: Jo Nesbø\n"
            "Read by: Nils Nordberg\n"
            "Description: Roger Brown er Norges mest vellykkede hodejeger og lever et liv i luksus.\n",
            encoding="utf-8",
        )

        # 2. Samlemappe med TO forskjellige enkeltfils MP3-lydbøker som har kryptiske ASIN-filnavn, men ekte metadata
        author_mix = nas_ab / "Erlend_Loe_Collection"
        author_mix.mkdir(parents=True, exist_ok=True)
        for fn, real_title in (("b08aaaa111_64kbps.mp3", "Doppler"), ("b09bbbb222_64kbps.mp3", "Naiv.Super.")):
            subprocess.run(
                [
                    ffmpeg, "-y", "-loglevel", "error",
                    "-f", "lavfi", "-i", "sine=frequency=350:duration=2",
                    "-metadata", f"album={real_title} [Lydbok]",
                    "-metadata", "artist=Erlend Loe (lest av Erlend Loe)",
                    "-c:a", "libmp3lame", "-b:a", "64k",
                    str(author_mix / fn),
                ],
                check=True,
            )

        eng = AudiobookEngine(
            run_dir=run_dir,
            state_dir=state_dir,
            local_root=local_ab,
            nas_root=nas_ab,
            is_simulator=True,
        )
        books = eng.list_books(force_rescan=True)
        by_title = {b["title"]: b for b in books}

        # Skal finne nøyaktig 3 rene bøker: Hodejegerne, Doppler og Naiv.Super.
        self.assertEqual(set(by_title.keys()), {"Hodejegerne", "Doppler", "Naiv.Super."})

        hj = eng.get_book(by_title["Hodejegerne"]["book_uid"])
        assert hj is not None
        self.assertEqual(hj["author"], "Jo Nesbø")
        self.assertEqual(hj["narrator"], "Nils Nordberg")
        self.assertIn("Roger Brown", hj["description"])
        self.assertNotIn("000002A4", hj["description"])
        self.assertEqual(hj["file_count"], 3)
        self.assertEqual(hj["chapter_count"], 3)
        # Kapittelrekkefølgen må følge (disc, track): zz_001 (track 1) før aa_002 (track 2)!
        self.assertEqual(hj["chapters"][0]["title"], "Kapittel 1")
        self.assertEqual(hj["chapters"][1]["title"], "Kapittel 2: Galleriet")
        self.assertEqual(hj["chapters"][2]["title"], "Kapittel 3")

        dop = by_title["Doppler"]
        self.assertEqual(dop["author"], "Erlend Loe")
        self.assertEqual(dop["narrator"], "Erlend Loe")

    def test_non_blocking_background_scan_snapshot_ignore_and_boot_cache(self) -> None:
        """Verifiserer ikke-blokkerende bakgrunnsskanning, ignorering av @Recently-Snapshot og lynrask boot-cache."""
        import shutil
        import subprocess
        import time

        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("ffmpeg mangler")

        run_dir = self.tmp_dir / "bg_run"
        state_dir = self.tmp_dir / "bg_state"
        local_ab = self.tmp_dir / "bg_local"
        nas_ab = self.tmp_dir / "bg_nas"
        snap_dir = nas_ab / "@Recently-Snapshot" / "GMT+01"
        for d in (run_dir, state_dir, local_ab, nas_ab, snap_dir):
            d.mkdir(parents=True, exist_ok=True)

        real_m4b = nas_ab / "01 Snømannen.m4b"
        snap_m4b = snap_dir / "01 DuplikatFraSnapshot.m4b"
        for out_p, title_tag in ((real_m4b, "Snømannen"), (snap_m4b, "DuplikatFraSnapshot")):
            subprocess.run(
                [
                    ffmpeg,
                    "-y",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=440:duration=0.4",
                    "-metadata",
                    f"album={title_tag}",
                    "-metadata",
                    "artist=Jo Nesbø",
                    "-c:a",
                    "aac",
                    str(out_p),
                ],
                check=True,
            )

        eng = AudiobookEngine(
            run_dir=run_dir,
            state_dir=state_dir,
            local_root=local_ab,
            nas_root=nas_ab,
            is_simulator=False,
        )
        eng.covers_store_dir = state_dir / "ab-covers"
        eng.covers_store_dir.mkdir(parents=True, exist_ok=True)

        # list_books i produksjonsmodus må returnere umiddelbart uten å blokkere RPC-tråden
        t0 = time.monotonic()
        _initial = eng.list_books(force_rescan=True)
        self.assertLess(time.monotonic() - t0, 0.35)

        deadline = time.monotonic() + 8.0
        while eng.get_scan_status()["scanning"] and time.monotonic() < deadline:
            time.sleep(0.05)

        books = eng.list_books()
        self.assertEqual([b["title"] for b in books], ["Snømannen"])

        # En ny instans (ved omstart av midio-hostd) skal ha bøkene klare på < 20 ms fra audiobooks_index_v1.json
        eng_rebooted = AudiobookEngine(
            run_dir=run_dir,
            state_dir=state_dir,
            local_root=local_ab,
            nas_root=nas_ab,
            is_simulator=False,
        )
        self.assertEqual(eng_rebooted.get_scan_status()["books_count"], 1)
        self.assertEqual([b["title"] for b in eng_rebooted.list_books()], ["Snømannen"])

    def test_multiple_smb_and_nfs_connections_and_multiple_media_servers(self) -> None:
        """Verifiserer registrering, redigering, per-spor frakobling/sletting og skanning av flere SMB/NAS-tilkoblinger."""
        from app.services.movies import clear_movie_nas_enabled, load_movie_nas_config, public_movie_nas_config, save_movie_nas_config
        from app.services.nas_music import load_nas_config, mutate_nas_music_store, public_nas_config_view, resolve_nas_server_config
        from hostd.backends.movie_engine import MovieEngine, parse_movie_filename

        conn = _FakeDbConn()

        # 1. Legg til 2 separate Film-NAS shares (f.eks. //192.168.16.10/Filmer og 192.168.16.20:/mnt/tank/Serier)
        st1, mp1 = save_movie_nas_config(
            conn,
            {
                "action": "add",
                "label": "Synology Filmer",
                "protocol": "smb",
                "auth_mode": "credentials",
                "host": "192.168.16.10",
                "share": "Filmer",
                "username": "kino",
                "password": "Secret1!",
            },
        )
        self.assertEqual(mp1["slot_id"], "nas_1")
        self.assertEqual(len(st1["connections"]), 1)

        st2, mp2 = save_movie_nas_config(
            conn,
            {
                "action": "add",
                "label": "TrueNAS Serier",
                "protocol": "nfs",
                "host": "192.168.16.20",
                "share": "mnt/tank/Serier",
            },
        )
        self.assertEqual(mp2["slot_id"], "nas_2")
        self.assertEqual(len(st2["connections"]), 2)
        self.assertEqual(len(mp2["boot_connections"]), 2)

        # 2. Monter begge i MovieEngine (simulator) og sjekk at frakobling av nas_1 lar nas_2 forbli tilkoblet
        mv_eng = MovieEngine(
            run_dir=self.tmp_dir / "mv_run",
            state_dir=self.tmp_dir / "mv_state",
            local_root=self.tmp_dir / "mv_local",
            nas_root=self.tmp_dir / "mv_nas",
            posters_dir=self.tmp_dir / "mv_posters",
            is_simulator=True,
        )
        mv_eng.mount_nas_share(mp1)
        mv_eng.mount_nas_share(mp2)
        m_status = mv_eng.get_nas_mount_status()
        self.assertTrue(m_status["mounted"])
        self.assertEqual(m_status["mounted_count"], 2)

        pub_mv = public_movie_nas_config(load_movie_nas_config(conn), mount_status=m_status)
        self.assertEqual([c["mounted"] for c in pub_mv["connections"]], [True, True])

        # Sjekk at slot-mappenavn (nas_1) aldri lekker inn i filmtittel/mappe-parsing
        parsed_mov = parse_movie_filename(self.tmp_dir / "mv_nas" / "nas_1" / "Inception.2010.1080p.mkv", self.tmp_dir / "mv_nas")
        self.assertEqual(parsed_mov["title"], "Inception")
        self.assertNotIn("nas_1", parsed_mov["title"].lower())

        # Koble fra kun nas_1 -> nas_2 forblir aktiv og montert
        op_disc1 = clear_movie_nas_enabled(conn, slot_id="nas_1")
        self.assertEqual(op_disc1["op"], "unmount_slot")
        self.assertEqual(op_disc1["slot_id"], "nas_1")
        mv_eng.unmount_nas_share("nas_1")
        m_status_after = mv_eng.get_nas_mount_status()
        self.assertTrue(m_status_after["mounted"])
        self.assertEqual(m_status_after["mounted_count"], 1)
        self.assertIn("nas_2", m_status_after["mounts"])

        # Slett nas_1 permanent -> kun nas_2 gjenstår
        st_after_del, _ = save_movie_nas_config(conn, {"action": "delete", "id": "nas_1"})
        self.assertEqual([c["id"] for c in st_after_del["connections"]], ["nas_2"])

        # 3. Musikk SMB: sjekk at spor under SMB/nas_1/Artist/Album får ren Artist/Album uten "nas_1"
        media_dir2 = self.tmp_dir / "owntone-multi"
        (media_dir2 / "SMB" / "nas_1" / "Aurora" / "The Gods We Can Touch").mkdir(parents=True, exist_ok=True)
        (media_dir2 / "SMB" / "nas_2" / "Röyksopp" / "Melody A.M.").mkdir(parents=True, exist_ok=True)
        (media_dir2 / "SMB" / "nas_1" / "Aurora" / "The Gods We Can Touch" / "01 - Cure For Me.flac").write_bytes(b"fLaC\x00\x00\x00\x22")
        (media_dir2 / "SMB" / "nas_2" / "Röyksopp" / "Melody A.M." / "01 - So Easy.flac").write_bytes(b"fLaC\x00\x00\x00\x22")
        with mock.patch.dict(os.environ, {"MIDIO_OWNTONE_MEDIA_DIR": str(media_dir2)}):
            ctrl2 = OwnToneMultiroomController(env_mode="dev")
            m_tracks = [t for t in ctrl2.list_local_library("") if t.get("is_smb")]
        self.assertEqual(sorted(t["artist"] for t in m_tracks), ["Aurora", "Röyksopp"])
        self.assertEqual(len(m_tracks), 2)

        # 4. Flere Medieservere (Navidrome + Jellyfin samtidig)
        with mock.patch("app.services.nas_music.validate_nas_base_url", side_effect=lambda u: u.rstrip("/")):
            s_store1, _ = mutate_nas_music_store(
                {},
                {
                    "action": "add",
                    "enabled": True,
                    "provider": "subsonic",
                    "server_label": "Navidrome Stue",
                    "base_url": "http://192.168.16.10:4533",
                    "username": "andreas",
                    "password": "pw1",
                },
            )
            s_store2, _ = mutate_nas_music_store(
                s_store1,
                {
                    "action": "add",
                    "enabled": True,
                    "provider": "jellyfin",
                    "server_label": "Jellyfin Loft",
                    "base_url": "http://192.168.16.30:8096",
                    "username": "andreas",
                    "password": "pw2",
                },
            )
        pub_srvs = public_nas_config_view(s_store2)
        self.assertEqual(len(pub_srvs["servers"]), 2)
        self.assertEqual(resolve_nas_server_config(s_store2, "srv_1")["server_label"], "Navidrome Stue")
        self.assertEqual(resolve_nas_server_config(s_store2, "srv_2")["server_label"], "Jellyfin Loft")

        # 5. Hook slot_id sikkerhetsvalidering
        base_ab = Path("/var/lib/midio/audiobooks-nas")
        s_ok, p_ok = nas_hook._resolve_slot_mount_point(base_ab, "nas_2")
        self.assertEqual(s_ok, "nas_2")
        self.assertEqual(p_ok, Path("/var/lib/midio/audiobooks-nas/nas_2"))
        with mock.patch("sys.stdout"):
            with self.assertRaises(SystemExit):
                nas_hook._resolve_slot_mount_point(base_ab, "../etc")

    def test_nas_folder_browser_and_progressive_movie_scan(self) -> None:
        from hostd.backends.movie_engine import MovieEngine
        from hostd.daemon import MidioStateEngine

        run_dir = self.tmp_dir / "browse_run"
        state_dir = self.tmp_dir / "browse_state"
        run_dir.mkdir(parents=True, exist_ok=True)
        state_dir.mkdir(parents=True, exist_ok=True)

        # Simuler ekte NAS-struktur som på 192.168.6.23/Disk2 (med tomme sda..sdc + DEV3302_1/Filmer + Serier)
        sim_nas = state_dir / "sim-remote-nas" / "192.168.6.23"
        (sim_nas / "StarTech" / "Video").mkdir(parents=True, exist_ok=True)
        (sim_nas / "Disk2" / "sda").mkdir(parents=True, exist_ok=True)
        (sim_nas / "Disk2" / "sdb").mkdir(parents=True, exist_ok=True)
        (sim_nas / "Disk2" / "sdc").mkdir(parents=True, exist_ok=True)
        (sim_nas / "Disk2" / "DEV3302_1" / "Filmer" / "Action").mkdir(parents=True, exist_ok=True)
        (sim_nas / "Disk2" / "DEV3302_1" / "Filmer" / "Komedie").mkdir(parents=True, exist_ok=True)
        (sim_nas / "Disk2" / "DEV3302_1" / "Serier" / "Dexter").mkdir(parents=True, exist_ok=True)
        (sim_nas / "Disk2" / "DEV3302_1" / "Filmer" / "Interstellar.2014.1080p.mkv").write_bytes(b"\x00" * 64)

        mv_local = self.tmp_dir / "mv_browse_local"
        mv_nas = self.tmp_dir / "mv_browse_nas"
        mv_local.mkdir(parents=True, exist_ok=True)
        mv_nas.mkdir(parents=True, exist_ok=True)

        with mock.patch.dict(
            os.environ,
            {
                "MIDIO_MOVIES_DIR": str(mv_local),
                "MIDIO_MOVIES_NAS_DIR": str(mv_nas),
                "MIDIO_AUDIOBOOKS_DIR": str(self.tmp_dir / "ab_b_loc"),
                "MIDIO_AUDIOBOOKS_NAS_DIR": str(self.tmp_dir / "ab_b_nas"),
            },
        ):
            engine = MidioStateEngine(run_dir=run_dir, state_dir=state_dir, env_mode="dev")
            try:
                # 1. Bla på server-roten -> lister shares (Disk2 og StarTech)
                res_shares = engine.handle_rpc(
                    {
                        "cmd": "nas_browse",
                        "config": {"target": "movies", "protocol": "smb", "host": "192.168.6.23", "share": ""},
                    }
                )
                self.assertTrue(res_shares["ok"])
                self.assertEqual(res_shares["mode"], "shares")
                self.assertEqual([e["share"] for e in res_shares["entries"]], ["Disk2", "StarTech"])

                # 2. Bla i Disk2 -> DEV3302_1 (ikke-tom) skal sorteres FØR tomme sda, sdb, sdc!
                res_disk2 = engine.handle_rpc(
                    {
                        "cmd": "nas_browse",
                        "config": {"target": "movies", "protocol": "smb", "host": "192.168.6.23", "share": "Disk2"},
                    }
                )
                self.assertTrue(res_disk2["ok"])
                self.assertEqual(res_disk2["mode"], "folders")
                names_disk2 = [e["name"] for e in res_disk2["entries"]]
                self.assertEqual(names_disk2[0], "DEV3302_1")
                self.assertFalse(res_disk2["entries"][0]["is_empty"])
                self.assertTrue(all(e["is_empty"] for e in res_disk2["entries"][1:]))

                # 3. Bla ned i Disk2 / DEV3302_1 -> viser Filmer (2 undermapper + 1 mediefil) og Serier (1 undermappe)
                res_sub = engine.handle_rpc(
                    {
                        "cmd": "nas_browse",
                        "config": {
                            "target": "movies",
                            "protocol": "smb",
                            "host": "192.168.6.23",
                            "share": "Disk2",
                            "subdir": "DEV3302_1",
                        },
                    }
                )
                self.assertTrue(res_sub["ok"])
                self.assertEqual(res_sub["parent_subdir"], "")
                by_name = {e["name"]: e for e in res_sub["entries"]}
                self.assertIn("Filmer", by_name)
                self.assertIn("Serier", by_name)
                self.assertEqual(by_name["Filmer"]["subdir"], "DEV3302_1/Filmer")
                self.assertEqual(by_name["Filmer"]["subfolder_count"], 2)
                self.assertEqual(by_name["Filmer"]["media_count"], 1)

                # 4. Sikkerhet: Loopback og path-traversal blokkeres
                bad_loop = engine.handle_rpc(
                    {"cmd": "nas_browse", "config": {"target": "movies", "host": "127.0.0.1", "share": "Disk2"}}
                )
                self.assertFalse(bad_loop["ok"])
                bad_trav = engine.handle_rpc(
                    {
                        "cmd": "nas_browse",
                        "config": {"target": "movies", "host": "192.168.6.23", "share": "Disk2", "subdir": "../StarTech"},
                    }
                )
                self.assertFalse(bad_trav["ok"])

                # 5. Skannestatus for Filmer & Serier eksponeres både i media_scan_status og movies snapshot
                nas_root = engine.movies.nas_root
                (nas_root / "nas_1").mkdir(parents=True, exist_ok=True)
                (nas_root / "nas_2").mkdir(parents=True, exist_ok=True)
                (nas_root / "nas_1" / "Dune.2021.1080p.mkv").write_bytes(b"\x00" * 16384)
                (nas_root / "nas_2" / "Dexter.S01E01.720p.mkv").write_bytes(b"\x00" * 16384)
                engine.movies.mount_nas_share({"slot_id": "nas_1", "host": "192.168.6.23", "share": "StarTech"})
                engine.movies.mount_nas_share({"slot_id": "nas_2", "host": "192.168.6.23", "share": "Disk2", "subdir": "DEV3302_1/Serier"})
                engine.movies.scan_now(reason="unit_test", blocking=True)

                snap = engine.movies.get_catalog_snapshot()
                self.assertIn("scan", snap)
                self.assertFalse(snap["scan"]["scanning"])
                self.assertEqual(snap["scan"]["movies_count"], 1)
                self.assertEqual(snap["scan"]["series_count"], 1)

                ms_status = engine.get_media_scan_status()
                self.assertIn("movies", ms_status)
                self.assertEqual(ms_status["movies"]["movies_count"], 1)
                self.assertEqual(ms_status["movies"]["series_count"], 1)

                # 6. Verifiser at hostd.sock backlog >= 128 og at lydbokskanneren ignorerer Filmer/Serier-undermapper
                from hostd.daemon import ThreadedUnixStreamServer

                self.assertGreaterEqual(ThreadedUnixStreamServer.request_queue_size, 128)
                ab_nas = engine.audiobooks.nas_root
                (ab_nas / "nas_2" / "Filmer").mkdir(parents=True, exist_ok=True)
                (ab_nas / "nas_2" / "Serier").mkdir(parents=True, exist_ok=True)
                (ab_nas / "nas_2" / "Lydbøker" / "Snømannen").mkdir(parents=True, exist_ok=True)
                (ab_nas / "nas_2" / "Filmer" / "Avatar.mp4").write_bytes(b"fake-video-mp4")
                (ab_nas / "nas_2" / "Serier" / "Ep01.mp4").write_bytes(b"fake-series-mp4")
                (ab_nas / "nas_2" / "Lydbøker" / "Snømannen" / "01.mp3").write_bytes(b"ID3\x03\x00\x00\x00\x00\x00\x00")
                engine.audiobooks.mount_nas_share({"slot_id": "nas_2", "host": "192.168.6.23", "share": "Disk2", "subdir": "DEV3302_1"})
                ab_titles = [b["title"] for b in engine.audiobooks.list_books(force_rescan=True)]
                self.assertTrue(any("Snømannen" in t for t in ab_titles))
                self.assertFalse(any("Avatar" in t or "Filmer" in t or "Serier" in t for t in ab_titles))

                # 7. Verifiser selvheling av pre-migrerte NAS-bokstier (rot -> nas_1) før bakgrunnsskanning er ferdig
                from app.services.audiobooks import resolve_audiobook_download_path

                (ab_nas / "nas_1").mkdir(parents=True, exist_ok=True)
                migrated_m4b = ab_nas / "nas_1" / "01 3. Artemis Fowl - Evighetskoden.m4b"
                migrated_m4b.write_bytes(b"\x00\x00\x00\x20ftypM4A " + b"\x00" * 64)
                stale_book = {
                    "book_uid": "ab_nas_0b1e7390dbf51d75d223",
                    "title": "Artemis Fowl - Evighetskoden",
                    "source_kind": "nas",
                    "duration_sec": 31605,
                    "chapters": [{"index": 0, "title": "Kapittel 1", "start_sec": 0, "end_sec": 31605}],
                    "files": [
                        {
                            "file_index": 0,
                            "file_rel_path": "01 3. Artemis Fowl - Evighetskoden.m4b",
                            "abs_path": str(ab_nas / "01 3. Artemis Fowl - Evighetskoden.m4b"),
                            "start_sec": 0,
                            "end_sec": 31605,
                            "duration_sec": 31605,
                            "mime_type": "audio/mp4",
                        }
                    ],
                }
                with mock.patch("app.services.audiobooks.get_audiobooks_nas_root", return_value=ab_nas):
                    dl_path, dl_mime = resolve_audiobook_download_path(stale_book, 0)
                self.assertEqual(dl_path, migrated_m4b.resolve())
                self.assertEqual(dl_mime, "audio/mp4")

                with engine.audiobooks._lock:
                    engine.audiobooks._books_by_uid["ab_nas_0b1e7390dbf51d75d223"] = stale_book
                healed_pub = engine.audiobooks.get_book("ab_nas_0b1e7390dbf51d75d223")
                self.assertEqual(healed_pub["files"][0]["file_rel_path"], "nas_1/01 3. Artemis Fowl - Evighetskoden.m4b")
                pb_target = engine.audiobooks.resolve_playback_target("ab_nas_0b1e7390dbf51d75d223", 8686)
                self.assertEqual(Path(pb_target["abs_path"]).resolve(), migrated_m4b.resolve())
            finally:
                engine.shutdown()


if __name__ == "__main__":
    unittest.main()
