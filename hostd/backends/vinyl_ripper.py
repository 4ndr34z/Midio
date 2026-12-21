"""«Vinyl & Kassett-Studio» – Automatisk tapsfri LP-/kassett-digitalisering til FLAC.

Tapper rå PCM direkte fra USB Line-In (PipeWire Audio/Source eller ALSA) parallelt med lytting i huset,
splitter automatisk sporene ved 2–3 sekunders rillestillhet, tagger hvert spor i bakgrunnen med
Chromaprint Vinyl-ID (AcoustID + Cover Art Archive), lagrer ferdige FLAC-filer i Midios musikkbibliotek
og stopper automatisk når stiften løftes på slutten av LP-siden.
"""

from __future__ import annotations

import array
import datetime as dt
import json
import logging
import math
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from hostd.backends.vinyl_id import (
    _ACOUSTID_API_URL,
    _DEFAULT_ACOUSTID_CLIENT_KEY,
    _USER_AGENT,
    _resolve_album_artwork_bytes,
)

logger = logging.getLogger("midio.vinyl_ripper")

_SAFE_FS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_SAMPLE_RATE = 44100
_CHANNELS = 2
_CHUNK_FRAMES = 4410  # 100 ms blokker ved 44.1 kHz
_CHUNK_BYTES = _CHUNK_FRAMES * _CHANNELS * 2  # s16le stereo = 17 640 bytes


def _clean_fs_name(raw: str, fallback: str) -> str:
    cleaned = _SAFE_FS_RE.sub(" ", (raw or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")[:90]
    return cleaned or fallback


def _pcm_dbfs_s16le(chunk: bytes) -> float:
    if len(chunk) < 4:
        return -90.0
    usable = len(chunk) - (len(chunk) % 2)
    samples = array.array("h")
    samples.frombytes(chunk[:usable])
    if not samples:
        return -90.0
    # Sample hver 4. verdi for lynrask RMS på RPi (< 0.08 ms per 100 ms lyd)
    acc = 0.0
    count = 0
    for idx in range(0, len(samples), 4):
        v = float(samples[idx])
        acc += v * v
        count += 1
    if count <= 0 or acc <= 0.0:
        return -90.0
    rms = math.sqrt(acc / count) / 32768.0
    if rms <= 1e-5:
        return -90.0
    return round(max(-90.0, min(0.0, 20.0 * math.log10(rms))), 1)


class VinylStudioRipper:
    """Digitaliserer LP-sider og kassetter til tapsfri FLAC med automatisk sporsplitting og Vinyl-ID."""

    def __init__(
        self,
        *,
        run_dir: Path,
        state_dir: Path,
        library_root: Path | None = None,
        is_simulator: bool = False,
        resolve_input_cb: Callable[[], dict[str, Any] | None] | None = None,
        get_acoustid_key_cb: Callable[[], str] | None = None,
        on_state_change_cb: Callable[[], None] | None = None,
        on_library_updated_cb: Callable[[str], None] | None = None,
    ) -> None:
        self.run_dir = run_dir
        self.state_dir = state_dir
        self.library_root = library_root or Path("/var/lib/midio/owntone-media")
        self.is_simulator = is_simulator
        self._resolve_input_cb = resolve_input_cb
        self._get_acoustid_key_cb = get_acoustid_key_cb
        self._on_state_change_cb = on_state_change_cb
        self._on_library_updated_cb = on_library_updated_cb

        self._lock = threading.RLock()
        self._stop_session_event = threading.Event()
        self._shutdown_event = threading.Event()
        self._worker_thread: threading.Thread | None = None
        self._capture_proc: subprocess.Popen[bytes] | None = None

        self._active = False
        self._waiting_for_needle = False
        self._session_artist = ""
        self._session_album = ""
        self._side_label = "Side A"
        self._split_threshold_dbfs = -38.0
        self._split_silence_sec = 2.2
        self._side_end_silence_sec = 22.0
        self._auto_vinyl_id = True

        self._current_level_dbfs = -90.0
        self._current_track_num = 0
        self._current_track_sec = 0.0
        self._dest_dir = ""
        self._saved_tracks: list[dict[str, Any]] = []
        self._last_error = ""
        self._started_at = 0.0
        self._completed_at = 0.0

    def _notify_change(self) -> None:
        if self._on_state_change_cb is not None:
            try:
                self._on_state_change_cb()
            except Exception:
                pass

    def status(self) -> dict[str, Any]:
        inp = self._resolve_input_cb() if self._resolve_input_cb else None
        with self._lock:
            rel_folder = ""
            if self._dest_dir:
                try:
                    rel_folder = str(Path(self._dest_dir).relative_to(self.library_root))
                except ValueError:
                    rel_folder = ""
            return {
                "active": bool(self._active),
                "waiting_for_needle": bool(self._waiting_for_needle),
                "input_available": bool(inp is not None or self.is_simulator),
                "input_name": str((inp or {}).get("name") or ("Simulator Phono ADC" if self.is_simulator else "")),
                "artist_hint": self._session_artist,
                "album_hint": self._session_album,
                "side_label": self._side_label,
                "split_threshold_dbfs": self._split_threshold_dbfs,
                "split_silence_sec": self._split_silence_sec,
                "side_end_silence_sec": self._side_end_silence_sec,
                "auto_vinyl_id": self._auto_vinyl_id,
                "level_dbfs": self._current_level_dbfs,
                "current_track_num": self._current_track_num,
                "current_track_sec": round(self._current_track_sec, 1),
                "dest_dir": self._dest_dir,
                "rel_folder": rel_folder,
                "tracks": list(self._saved_tracks),
                "last_error": self._last_error,
                "started_at": self._started_at,
                "completed_at": self._completed_at,
            }

    def start_session(self, opts: dict[str, Any] | None = None) -> tuple[bool, str]:
        cfg = opts if isinstance(opts, dict) else {}
        with self._lock:
            if self._active:
                return False, "LP-/kassettopptak pågår allerede."

        inp = self._resolve_input_cb() if self._resolve_input_cb else None
        if inp is None and not self.is_simulator:
            return False, "Fant ingen tilkoblet USB-platespiller eller Line-In-lydkort."
        if not self.is_simulator and not shutil.which("ffmpeg"):
            return False, "Mangler ffmpeg for tapsfri FLAC-koding på verten."

        artist_hint = str(cfg.get("artist") or "").strip()[:120]
        album_hint = str(cfg.get("album") or "").strip()[:140]
        side_lbl = str(cfg.get("side_label") or "Side A").strip()[:24] or "Side A"
        try:
            thr = round(max(-58.0, min(-18.0, float(cfg.get("split_threshold_dbfs", -38.0)))), 1)
        except (TypeError, ValueError):
            thr = -38.0
        try:
            sil_sec = round(max(1.2, min(6.0, float(cfg.get("split_silence_sec", 2.2)))), 1)
        except (TypeError, ValueError):
            sil_sec = 2.2
        try:
            end_sec = round(max(10.0, min(90.0, float(cfg.get("side_end_silence_sec", 22.0)))), 1)
        except (TypeError, ValueError):
            end_sec = 22.0
        auto_vid = bool(cfg.get("auto_vinyl_id", True))

        stamp = dt.datetime.now().strftime("%Y-%m-%d %H%M")
        init_artist = _clean_fs_name(artist_hint, "Vinyl Studio")
        init_album = _clean_fs_name(album_hint, f"LP Opptak {stamp}")
        dest_folder = self.library_root / "Vinyl" / init_artist / init_album

        with self._lock:
            self._stop_session_event.clear()
            self._active = True
            self._waiting_for_needle = True
            self._session_artist = artist_hint
            self._session_album = album_hint
            self._side_label = side_lbl
            self._split_threshold_dbfs = thr
            self._split_silence_sec = sil_sec
            self._side_end_silence_sec = end_sec
            self._auto_vinyl_id = auto_vid
            self._current_level_dbfs = -90.0
            self._current_track_num = 0
            self._current_track_sec = 0.0
            self._dest_dir = str(dest_folder)
            self._saved_tracks = []
            self._last_error = ""
            self._started_at = time.time()
            self._completed_at = 0.0

        t = threading.Thread(
            target=self._record_worker,
            args=(inp, dest_folder),
            name="midio-vinyl-studio",
            daemon=True,
        )
        self._worker_thread = t
        t.start()
        self._notify_change()
        return True, "Klar til opptak – senk stiften på platen (eller start kassettspilleren)!"

    def stop_session(self) -> dict[str, Any]:
        self._stop_session_event.set()
        with self._lock:
            proc = self._capture_proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
        if self._worker_thread is not None and self._worker_thread.is_alive():
            self._worker_thread.join(timeout=2.5)
        return self.status()

    def shutdown(self) -> None:
        self._shutdown_event.set()
        self.stop_session()

    def _spawn_capture_process(self, inp: dict[str, Any] | None) -> subprocess.Popen[bytes] | None:
        if self.is_simulator or inp is None:
            return None
        uid = os.getuid()
        env = dict(os.environ)
        env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid}")
        dev_id = str(inp.get("id") or "")
        driver = str(inp.get("driver") or "pipewire")

        if driver == "pipewire" and shutil.which("pw-record"):
            cmd = [
                shutil.which("pw-record") or "pw-record",
                "--rate",
                str(_SAMPLE_RATE),
                "--channels",
                str(_CHANNELS),
                "--format",
                "s16",
                "--target",
                dev_id,
                "-",
            ]
        elif shutil.which("arecord"):
            cmd = [
                shutil.which("arecord") or "arecord",
                "-q",
                "-D",
                dev_id if driver == "alsa" else "default",
                "-f",
                "S16_LE",
                "-c",
                str(_CHANNELS),
                "-r",
                str(_SAMPLE_RATE),
                "-t",
                "raw",
                "-",
            ]
        else:
            return None

        return subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
        )

    def _open_flac_encoder(self, raw_tmp_flac: Path, track_no: int) -> subprocess.Popen[bytes]:
        ff = shutil.which("ffmpeg") or "ffmpeg"
        with self._lock:
            art = self._session_artist or "Vinyl Studio"
            alb = self._session_album or "LP-opptak"
            side = self._side_label
        cmd = [
            ff,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "s16le",
            "-ar",
            str(_SAMPLE_RATE),
            "-ac",
            str(_CHANNELS),
            "-i",
            "pipe:0",
            "-c:a",
            "flac",
            "-compression_level",
            "6",
            "-metadata",
            f"TITLE=Spor {track_no:02d}",
            "-metadata",
            f"ARTIST={art}",
            "-metadata",
            f"ALBUM={alb}",
            "-metadata",
            f"TRACK={track_no}",
            "-metadata",
            f"DISCSUBTITLE={side}",
            str(raw_tmp_flac),
        ]
        return subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def _record_worker(self, inp: dict[str, Any] | None, dest_folder: Path) -> None:
        enc_proc: subprocess.Popen[bytes] | None = None
        cur_tmp_path: Path | None = None
        track_no = 0
        track_chunks = 0
        loud_streak = 0
        silence_streak = 0
        pre_roll: list[bytes] = []

        try:
            dest_folder.mkdir(parents=True, exist_ok=True)
            if self.is_simulator:
                self._run_simulated_lp_rip(dest_folder)
                return

            cap = self._spawn_capture_process(inp)
            if cap is None or cap.stdout is None:
                raise RuntimeError("Kunne ikke åpne PCM-opptaksstrøm fra USB Line-In.")
            with self._lock:
                self._capture_proc = cap

            # pw-record til "-" skriver 44-byte WAV-header først; dropp evt. RIFF-header så s16le-rammer er 4-byte-justert
            first_hdr = cap.stdout.read(44)
            if first_hdr and not first_hdr.startswith(b"RIFF"):
                rem = _CHUNK_BYTES - len(first_hdr)
                rest = cap.stdout.read(rem) if rem > 0 else b""
                init_blocks = [first_hdr + rest]
            else:
                init_blocks = []

            with self._lock:
                thr_db = self._split_threshold_dbfs
                split_chunks = max(10, int(round(self._split_silence_sec * 10.0)))
                end_chunks = max(80, int(round(self._side_end_silence_sec * 10.0)))

            min_track_chunks = 180  # Minst 18 sekunder for å telle som et ekte LP-spor (ikke nåleklikk)

            def _finalize_open_track() -> None:
                nonlocal enc_proc, cur_tmp_path, track_chunks
                if enc_proc is None or cur_tmp_path is None:
                    return
                try:
                    if enc_proc.stdin:
                        enc_proc.stdin.close()
                    enc_proc.wait(timeout=5.0)
                except Exception:
                    try:
                        enc_proc.kill()
                    except OSError:
                        pass
                enc_proc = None
                dur_s = round(track_chunks * 0.1, 1)
                finished_tmp = cur_tmp_path
                cur_tmp_path = None
                t_num = track_no
                track_chunks = 0

                if dur_s < 8.0 or not finished_tmp.is_file():
                    finished_tmp.unlink(missing_ok=True)
                    return

                final_flac = dest_folder / f"{t_num:02d} - Spor {t_num:02d}.flac"
                finished_tmp.replace(final_flac)
                entry = {
                    "num": t_num,
                    "title": f"Spor {t_num:02d}",
                    "artist": self._session_artist or "Vinyl Studio",
                    "album": self._session_album or dest_folder.name,
                    "duration_sec": int(round(dur_s)),
                    "filename": final_flac.name,
                    "path": str(final_flac),
                    "identified": False,
                }
                with self._lock:
                    self._saved_tracks.append(entry)
                self._notify_change()

                if self._auto_vinyl_id:
                    threading.Thread(
                        target=self._identify_and_retag_track,
                        args=(final_flac, t_num),
                        name=f"midio-vinyl-tag-{t_num}",
                        daemon=True,
                    ).start()
                else:
                    self._refresh_owntone_library()

            while not self._stop_session_event.is_set() and not self._shutdown_event.is_set():
                if init_blocks:
                    chunk = init_blocks.pop(0)
                else:
                    chunk = cap.stdout.read(_CHUNK_BYTES)
                if not chunk or len(chunk) < 512:
                    break

                lvl = _pcm_dbfs_s16le(chunk)
                with self._lock:
                    self._current_level_dbfs = lvl

                is_sound = lvl >= thr_db
                if enc_proc is None:
                    # Venter på at stiften treffer første/neste spor (behold 400 ms pre-roll så anslaget aldri kuttes!)
                    pre_roll.append(chunk)
                    if len(pre_roll) > 4:
                        pre_roll.pop(0)

                    if is_sound:
                        loud_streak += 1
                        silence_streak = 0
                        if loud_streak >= 3:
                            track_no += 1
                            cur_tmp_path = dest_folder / f".track_{track_no:02d}.tmp.flac"
                            enc_proc = self._open_flac_encoder(cur_tmp_path, track_no)
                            track_chunks = 0
                            for pr in pre_roll:
                                if enc_proc.stdin:
                                    enc_proc.stdin.write(pr)
                                    track_chunks += 1
                            pre_roll.clear()
                            with self._lock:
                                self._waiting_for_needle = False
                                self._current_track_num = track_no
                                self._current_track_sec = round(track_chunks * 0.1, 1)
                            self._notify_change()
                    else:
                        loud_streak = 0
                        if track_no > 0:
                            silence_streak += 1
                            if silence_streak >= end_chunks:
                                logger.info("Vinyl-Studio: %0.1fs stillhet etter spor %d – avslutter LP-siden automatisk.", silence_streak * 0.1, track_no)
                                break
                else:
                    # Aktivt opptak av nåværende LP-spor
                    if enc_proc.stdin:
                        try:
                            enc_proc.stdin.write(chunk)
                        except BrokenPipeError:
                            break
                    track_chunks += 1
                    with self._lock:
                        self._current_track_sec = round(track_chunks * 0.1, 1)

                    if is_sound:
                        silence_streak = 0
                    else:
                        silence_streak += 1
                        if track_chunks >= min_track_chunks and silence_streak >= split_chunks:
                            _finalize_open_track()
                            loud_streak = 0
                        elif silence_streak >= end_chunks:
                            _finalize_open_track()
                            break

            _finalize_open_track()
            self._refresh_owntone_library()
        except Exception as exc:
            logger.warning("Vinyl-Studio opptaksfeil: %s", exc)
            with self._lock:
                self._last_error = str(exc)[:180]
        finally:
            if enc_proc is not None:
                try:
                    if enc_proc.stdin:
                        enc_proc.stdin.close()
                    enc_proc.kill()
                except OSError:
                    pass
            with self._lock:
                proc = self._capture_proc
                self._capture_proc = None
                self._active = False
                self._waiting_for_needle = False
                self._current_track_sec = 0.0
                self._completed_at = time.time()
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                except OSError:
                    pass
            self._notify_change()

    def _run_simulated_lp_rip(self, dest_folder: Path) -> None:
        """Genererer 2 ekte spillbare FLAC-spor i simulator-modus for automatisert E2E-verifikasjon."""
        demo_tracks = [
            (1, "So What", "Miles Davis", "Kind of Blue"),
            (2, "Freddie Freeloader", "Miles Davis", "Kind of Blue"),
        ]
        ff = shutil.which("ffmpeg")
        for t_num, title, artist, album in demo_tracks:
            if self._stop_session_event.is_set():
                break
            with self._lock:
                self._waiting_for_needle = False
                self._current_track_num = t_num
                self._current_level_dbfs = -16.4
                self._current_track_sec = 1.0
                use_art = self._session_artist or artist
                use_alb = self._session_album or album
            out_flac = dest_folder / f"{t_num:02d} - {_clean_fs_name(title, f'Spor {t_num:02d}')}.flac"
            if ff:
                subprocess.run(
                    [
                        ff,
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-y",
                        "-f",
                        "lavfi",
                        "-i",
                        f"sine=frequency={220 * t_num}:sample_rate=44100:duration=1.2",
                        "-c:a",
                        "flac",
                        "-metadata",
                        f"TITLE={title}",
                        "-metadata",
                        f"ARTIST={use_art}",
                        "-metadata",
                        f"ALBUM={use_alb}",
                        "-metadata",
                        f"TRACK={t_num}",
                        str(out_flac),
                    ],
                    check=False,
                    timeout=6.0,
                )
            else:
                out_flac.write_bytes(b"fLaC\x00\x00\x00\x22")
            with self._lock:
                self._saved_tracks.append(
                    {
                        "num": t_num,
                        "title": title,
                        "artist": use_art,
                        "album": use_alb,
                        "duration_sec": 1,
                        "filename": out_flac.name,
                        "path": str(out_flac),
                        "identified": True,
                    }
                )
            self._notify_change()
            time.sleep(0.08)

    def _identify_and_retag_track(self, flac_path: Path, track_num: int) -> None:
        """Kjører Chromaprint (fpcalc) på ferdig FLAC-spor, tagger metadata og lagrer LP-cover."""
        fpcalc = shutil.which("fpcalc")
        ff = shutil.which("ffmpeg")
        if not fpcalc or not ff or not flac_path.is_file():
            self._refresh_owntone_library()
            return

        try:
            res = subprocess.run(
                [fpcalc, "-json", "-length", "25", str(flac_path)],
                capture_output=True,
                text=True,
                timeout=8.0,
                check=False,
            )
            if res.returncode != 0 or not res.stdout.strip():
                self._refresh_owntone_library()
                return
            fp_data = json.loads(res.stdout)
            duration = max(10, int(round(float(fp_data.get("duration") or 20))))
            fingerprint = str(fp_data.get("fingerprint") or "").strip()
            if not fingerprint:
                self._refresh_owntone_library()
                return

            client_key = (self._get_acoustid_key_cb() if self._get_acoustid_key_cb else "") or _DEFAULT_ACOUSTID_CLIENT_KEY
            form = urllib.parse.urlencode(
                {
                    "client": client_key,
                    "meta": "recordings releasegroups compress",
                    "duration": str(duration),
                    "fingerprint": fingerprint,
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                _ACOUSTID_API_URL,
                data=form,
                headers={"User-Agent": _USER_AGENT, "Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                body = json.loads(resp.read(350_000).decode("utf-8", errors="replace"))

            best_title = ""
            best_artist = ""
            best_album = ""
            best_rg = ""
            best_score = 0.0
            for item in (body.get("results") or []) if isinstance(body, dict) else []:
                if not isinstance(item, dict):
                    continue
                sc = float(item.get("score") or 0.0)
                if sc < 0.50 or sc <= best_score:
                    continue
                for rec in item.get("recordings") or []:
                    if isinstance(rec, dict) and rec.get("title"):
                        best_score = sc
                        best_title = str(rec["title"]).strip()[:150]
                        arts = [str(a.get("name") or "").strip() for a in (rec.get("artists") or []) if isinstance(a, dict)]
                        best_artist = ", ".join([a for a in arts if a])[:130]
                        for rg in rec.get("releasegroups") or []:
                            if isinstance(rg, dict) and rg.get("title"):
                                best_album = str(rg["title"]).strip()[:140]
                                best_rg = str(rg.get("id") or "").strip()
                                break
                        break

            if not best_title:
                self._refresh_owntone_library()
                return

            with self._lock:
                final_artist = self._session_artist or best_artist or "Ukjent Artist"
                final_album = self._session_album or best_album or flac_path.parent.name

            new_name = f"{track_num:02d} - {_clean_fs_name(best_title, f'Spor {track_num:02d}')}.flac"
            retagged_tmp = flac_path.parent / f".retag_{track_num:02d}.tmp.flac"
            new_path = flac_path.parent / new_name

            tag_res = subprocess.run(
                [
                    ff,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-i",
                    str(flac_path),
                    "-c",
                    "copy",
                    "-metadata",
                    f"TITLE={best_title}",
                    "-metadata",
                    f"ARTIST={final_artist}",
                    "-metadata",
                    f"ALBUM={final_album}",
                    "-metadata",
                    f"TRACK={track_num}",
                    str(retagged_tmp),
                ],
                check=False,
                timeout=10.0,
            )
            if tag_res.returncode == 0 and retagged_tmp.is_file():
                retagged_tmp.replace(new_path)
                if new_path != flac_path:
                    flac_path.unlink(missing_ok=True)
            else:
                retagged_tmp.unlink(missing_ok=True)
                new_path = flac_path

            cover_jpg = new_path.parent / "cover.jpg"
            if not cover_jpg.is_file():
                img = _resolve_album_artwork_bytes(best_rg, final_artist, best_title, final_album)
                if img:
                    try:
                        cover_jpg.write_bytes(img)
                    except OSError:
                        pass

            with self._lock:
                for tr in self._saved_tracks:
                    if tr.get("num") == track_num:
                        tr["title"] = best_title
                        tr["artist"] = final_artist
                        tr["album"] = final_album
                        tr["filename"] = new_path.name
                        tr["path"] = str(new_path)
                        tr["identified"] = True
                        break
            self._notify_change()
        except Exception as exc:
            logger.debug("Vinyl-Studio sporgjenkjenning hoppet over for spor %d: %s", track_num, exc)
        finally:
            self._refresh_owntone_library()

    def _refresh_owntone_library(self) -> None:
        if not self.is_simulator:
            try:
                urllib.request.urlopen(
                    urllib.request.Request("http://127.0.0.1:3689/api/update", method="PUT"),
                    timeout=3.0,
                ).close()
            except Exception:
                pass
        if self._on_library_updated_cb is not None:
            try:
                self._on_library_updated_cb(self._dest_dir)
            except Exception:
                pass
