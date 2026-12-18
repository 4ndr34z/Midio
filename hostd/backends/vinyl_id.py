"""Automatisk låt- og albumcover-gjenkjenning på vinyl («Vinyl-ID» på Line-In via Chromaprint / AcoustID)."""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

logger = logging.getLogger("midio.vinyl_id")

# Offentlig åpen AcoustID applikasjonsnøkkel for åpen kildekode-lydspillere (kan overstyres i Admin)
_DEFAULT_ACOUSTID_CLIENT_KEY = "8XaBELgH"
_ACOUSTID_API_URL = "https://api.acoustid.org/v2/lookup"
_USER_AGENT = "Midio-HiFi/2.1 (+https://github.com/4ndr34z/Midio)"


def _is_safe_public_https_url(url: str) -> bool:
    """SSRF-vern: tillat kun offentlige HTTPS-endepunkter for cover-nedlasting."""
    try:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != "https" or not parsed.hostname:
            return False
        host = parsed.hostname.strip().lower()
        if host in {"localhost", "metadata.google.internal"} or host.endswith(".local"):
            return False
        for info in socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM):
            ip_obj = ipaddress.ip_address(info[4][0])
            if (
                ip_obj.is_private
                or ip_obj.is_loopback
                or ip_obj.is_link_local
                or ip_obj.is_multicast
                or ip_obj.is_reserved
            ):
                return False
        return True
    except (OSError, ValueError):
        return False


def _download_cover_bytes(url: str, max_bytes: int = 3_500_000) -> bytes | None:
    if not _is_safe_public_https_url(url):
        return None
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT, "Accept": "image/*"})
    try:
        with urllib.request.urlopen(req, timeout=7.0) as resp:
            ctype = str(resp.headers.get("Content-Type") or "").lower()
            if not ctype.startswith("image/"):
                return None
            data = resp.read(max_bytes + 1)
            if not data or len(data) > max_bytes:
                return None
            return data
    except Exception:
        return None


def _resolve_album_artwork_bytes(
    release_group_mbid: str,
    artist: str,
    title: str,
    album: str,
) -> bytes | None:
    """Prøver først MusicBrainz Cover Art Archive, deretter iTunes Artwork-oppslag som reserve."""
    if release_group_mbid and re.fullmatch(r"[0-9a-fA-F-]{36}", release_group_mbid):
        caa_url = f"https://coverartarchive.org/release-group/{release_group_mbid}/front-500"
        img = _download_cover_bytes(caa_url)
        if img:
            return img

    q_parts = [p.strip() for p in (artist, album or title) if p and p.strip()]
    if not q_parts:
        return None
    qs = urllib.parse.urlencode({"term": " ".join(q_parts)[:120], "entity": "song", "limit": "3"})
    itunes_url = f"https://itunes.apple.com/search?{qs}"
    if not _is_safe_public_https_url(itunes_url):
        return None
    try:
        req = urllib.request.Request(itunes_url, headers={"User-Agent": _USER_AGENT})
        with urllib.request.urlopen(req, timeout=6.0) as resp:
            payload = json.loads(resp.read(250_000).decode("utf-8", errors="replace"))
        results = payload.get("results") if isinstance(payload, dict) else None
        if isinstance(results, list) and results:
            art100 = str(results[0].get("artworkUrl100") or "").strip()
            if art100:
                hi_url = art100.replace("100x100bb", "600x600bb")
                return _download_cover_bytes(hi_url)
    except Exception:
        return None
    return None


class VinylIdRecognizer:
    """Lytter passivt til aktiv vinyl/Line-In-strøm, kjører Chromaprint (fpcalc) og henter LP-metadata + cover."""

    def __init__(
        self,
        *,
        run_dir: Path,
        state_dir: Path,
        is_simulator: bool = False,
        is_linein_playing_cb: Callable[[], bool] | None = None,
        on_match_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.run_dir = run_dir
        self.state_dir = state_dir
        self.is_simulator = is_simulator
        self._is_linein_playing_cb = is_linein_playing_cb
        self._on_match_cb = on_match_cb

        self.config_path = self.state_dir / "vinyl_id_config.json"
        self.cover_path = self.run_dir / "vinyl_cover.jpg"
        self._lock = threading.Lock()
        self._wake_event = threading.Event()
        self._stop_event = threading.Event()

        self._cfg: dict[str, Any] = {
            "enabled": True,
            "acoustid_client_key": "",
            "recheck_interval_sec": 75,
        }
        self._load_config()

        self._recognizing = False
        self._force_check = False
        self._last_check_ts = 0.0
        self._last_match: dict[str, Any] | None = None
        self._last_error = ""

        self._thread = threading.Thread(target=self._worker_loop, name="midio-vinyl-id", daemon=True)
        self._thread.start()

    def _load_config(self) -> None:
        if not self.config_path.is_file():
            return
        try:
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._cfg["enabled"] = bool(data.get("enabled", True))
                self._cfg["acoustid_client_key"] = str(data.get("acoustid_client_key") or "").strip()[:64]
                self._cfg["recheck_interval_sec"] = max(35, min(300, int(data.get("recheck_interval_sec", 75))))
        except (OSError, ValueError):
            pass

    def _save_config_locked(self) -> None:
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.config_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self._cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            os.chmod(tmp, 0o600)
            tmp.replace(self.config_path)
        except OSError as exc:
            logger.warning("Kunne ikke lagre vinyl_id_config.json: %s", exc)

    def configure(self, raw: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if "enabled" in raw and raw["enabled"] is not None:
                self._cfg["enabled"] = bool(raw["enabled"])
            if "acoustid_client_key" in raw and raw["acoustid_client_key"] is not None:
                self._cfg["acoustid_client_key"] = re.sub(r"[^a-zA-Z0-9_-]", "", str(raw["acoustid_client_key"]))[:64]
            if "recheck_interval_sec" in raw and raw["recheck_interval_sec"] is not None:
                try:
                    self._cfg["recheck_interval_sec"] = max(35, min(300, int(raw["recheck_interval_sec"])))
                except (TypeError, ValueError):
                    pass
            self._save_config_locked()
        self._wake_event.set()
        return self.status()

    def notify_needle_drop(self) -> None:
        """Kalles når Line-In / vinyl starter slik at første 8-sekunders lytting skjer raskt etter nålen treffer rillen."""
        with self._lock:
            self._last_match = None
            self._last_error = ""
            self._last_check_ts = time.time() - max(0, int(self._cfg["recheck_interval_sec"]) - 4)
        self._wake_event.set()

    def trigger_manual_identify(self) -> dict[str, Any]:
        """Starter umiddelbar akustisk gjenkjenning av pågående vinylspor."""
        if self.is_simulator:
            return self.simulate_match()
        with self._lock:
            self._force_check = True
        self._wake_event.set()
        return self.status()

    def simulate_match(
        self,
        *,
        artist: str = "Miles Davis",
        title: str = "So What",
        album: str = "Kind of Blue",
    ) -> dict[str, Any]:
        match = {
            "artist": artist[:140],
            "title": title[:160],
            "album": album[:160],
            "score": 0.97,
            "artwork_file": "",
            "matched_at": time.time(),
        }
        with self._lock:
            self._last_match = match
            self._last_error = ""
            self._last_check_ts = time.time()
        if self._on_match_cb is not None:
            self._on_match_cb(dict(match))
        return self.status()

    def status(self) -> dict[str, Any]:
        fpcalc_bin = shutil.which("fpcalc")
        with self._lock:
            return {
                "enabled": bool(self._cfg["enabled"]),
                "fpcalc_available": bool(fpcalc_bin or self.is_simulator),
                "has_custom_key": bool(self._cfg["acoustid_client_key"]),
                "recheck_interval_sec": int(self._cfg["recheck_interval_sec"]),
                "recognizing": bool(self._recognizing),
                "last_match": dict(self._last_match) if isinstance(self._last_match, dict) else None,
                "last_error": self._last_error,
            }

    def shutdown(self) -> None:
        self._stop_event.set()
        self._wake_event.set()

    def _capture_bus_wav(self, wav_path: Path, duration_sec: float = 8.5) -> bool:
        pw_rec = shutil.which("pw-record")
        if not pw_rec:
            return False
        cmd = [
            pw_rec,
            "--rate",
            "16000",
            "--channels",
            "1",
            "--format",
            "s16",
            "-P",
            "stream.capture.sink=true",
            "--target",
            "midio_input_bus",
            str(wav_path),
        ]
        proc: subprocess.Popen[bytes] | None = None
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            deadline = time.time() + duration_sec
            while time.time() < deadline:
                if self._stop_event.is_set():
                    break
                if self._is_linein_playing_cb and not self._is_linein_playing_cb():
                    break
                time.sleep(0.25)
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=1.2)
                except subprocess.TimeoutExpired:
                    proc.kill()
            return wav_path.is_file() and wav_path.stat().st_size > 48_000
        except OSError:
            if proc and proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass
            return False

    def _fingerprint_and_lookup(self, wav_path: Path, client_key: str) -> tuple[dict[str, Any] | None, str]:
        fpcalc = shutil.which("fpcalc")
        if not fpcalc:
            return None, "Chromaprint (fpcalc) er ikke installert ennå."
        try:
            res = subprocess.run(
                [fpcalc, "-json", "-length", "12", str(wav_path)],
                capture_output=True,
                text=True,
                timeout=6.0,
                check=False,
            )
            if res.returncode != 0 or not res.stdout.strip():
                return None, "Kunne ikke generere akustisk fingeravtrykk fra lydsignalet."
            fp_data = json.loads(res.stdout)
            duration = int(round(float(fp_data.get("duration") or 8)))
            fingerprint = str(fp_data.get("fingerprint") or "").strip()
            if not fingerprint or duration < 3:
                return None, "For kort lydklipp for Vinyl-ID."
        except Exception as exc:
            return None, f"Fingeravtrykksfeil: {exc}"

        form = urllib.parse.urlencode(
            {
                "client": client_key or _DEFAULT_ACOUSTID_CLIENT_KEY,
                "meta": "recordings releasegroups compress",
                "duration": str(max(6, duration)),
                "fingerprint": fingerprint,
            }
        ).encode("utf-8")

        try:
            req = urllib.request.Request(
                _ACOUSTID_API_URL,
                data=form,
                headers={
                    "User-Agent": _USER_AGENT,
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                body = json.loads(resp.read(350_000).decode("utf-8", errors="replace"))
        except Exception as exc:
            return None, f"AcoustID-oppslag feilet: {exc}"

        if not isinstance(body, dict) or body.get("status") != "ok":
            err_msg = ((body.get("error") or {}).get("message") if isinstance(body, dict) else None) or "AcoustID avviste oppslaget."
            return None, str(err_msg)[:140]

        results = body.get("results") or []
        best_rec: dict[str, Any] | None = None
        best_score = 0.0
        for item in results:
            if not isinstance(item, dict):
                continue
            score = float(item.get("score") or 0.0)
            if score < 0.48:
                continue
            for rec in item.get("recordings") or []:
                if not isinstance(rec, dict) or not rec.get("title"):
                    continue
                artists = rec.get("artists") or []
                artist_name = ", ".join(
                    str(a.get("name") or "").strip()
                    for a in artists
                    if isinstance(a, dict) and str(a.get("name") or "").strip()
                )
                rgs = rec.get("releasegroups") or []
                album_title = ""
                rg_mbid = ""
                for rg in rgs:
                    if isinstance(rg, dict) and rg.get("title"):
                        album_title = str(rg.get("title") or "").strip()
                        rg_mbid = str(rg.get("id") or "").strip()
                        if str(rg.get("type") or "").lower() == "album":
                            break
                if score > best_score or (best_rec is None):
                    best_score = score
                    best_rec = {
                        "title": str(rec.get("title") or "").strip()[:160],
                        "artist": (artist_name or "Ukjent artist")[:140],
                        "album": album_title[:160],
                        "recording_mbid": str(rec.get("id") or "")[:40],
                        "release_group_mbid": rg_mbid[:40],
                        "score": round(score, 3),
                    }
        if not best_rec:
            return None, ""
        return best_rec, ""

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            self._wake_event.wait(timeout=3.0)
            self._wake_event.clear()
            if self._stop_event.is_set() or self.is_simulator:
                continue

            is_playing = bool(self._is_linein_playing_cb and self._is_linein_playing_cb())
            with self._lock:
                enabled = bool(self._cfg["enabled"])
                force = bool(self._force_check)
                interval = int(self._cfg["recheck_interval_sec"])
                elapsed = time.time() - self._last_check_ts
                client_key = str(self._cfg["acoustid_client_key"] or _DEFAULT_ACOUSTID_CLIENT_KEY)
                if force:
                    self._force_check = False

            if not is_playing:
                continue
            if not force and (not enabled or elapsed < interval):
                continue

            with self._lock:
                self._recognizing = True
                self._last_check_ts = time.time()

            try:
                with tempfile.TemporaryDirectory(prefix="midio_vinyl_") as td:
                    wav_file = Path(td) / "snippet.wav"
                    if not self._capture_bus_wav(wav_file, duration_sec=8.5):
                        with self._lock:
                            self._recognizing = False
                        continue
                    if self._is_linein_playing_cb and not self._is_linein_playing_cb():
                        with self._lock:
                            self._recognizing = False
                        continue
                    match, err = self._fingerprint_and_lookup(wav_file, client_key)

                if match:
                    prev_sig = ""
                    with self._lock:
                        if isinstance(self._last_match, dict):
                            prev_sig = f"{self._last_match.get('artist','')}::{self._last_match.get('title','')}".lower()
                    new_sig = f"{match['artist']}::{match['title']}".lower()
                    art_file_str = ""
                    if new_sig != prev_sig or not self.cover_path.is_file():
                        img_bytes = _resolve_album_artwork_bytes(
                            match.get("release_group_mbid", ""),
                            match["artist"],
                            match["title"],
                            match.get("album", ""),
                        )
                        if img_bytes:
                            try:
                                self.run_dir.mkdir(parents=True, exist_ok=True)
                                tmp_art = self.cover_path.with_suffix(".jpg.tmp")
                                tmp_art.write_bytes(img_bytes)
                                tmp_art.replace(self.cover_path)
                                art_file_str = str(self.cover_path)
                            except OSError:
                                art_file_str = ""
                    elif self.cover_path.is_file():
                        art_file_str = str(self.cover_path)

                    match["artwork_file"] = art_file_str
                    match["matched_at"] = time.time()
                    with self._lock:
                        self._last_match = match
                        self._last_error = ""
                    if new_sig != prev_sig and self._on_match_cb is not None:
                        logger.info("Vinyl-ID gjenkjente LP-spor: %s – %s (%s)", match["artist"], match["title"], match.get("album", ""))
                        self._on_match_cb(dict(match))
                elif err:
                    with self._lock:
                        self._last_error = err
            finally:
                with self._lock:
                    self._recognizing = False
