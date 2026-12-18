"""Synkroniserte sangtekster (Live Lyrics via LRCLIB + lokale .lrc-filer) for HDMI TV og Web-UI."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.parse
import urllib.request
from collections import OrderedDict
from pathlib import Path
from typing import Any

logger = logging.getLogger("midio.lyrics")

_LRCLIB_BASE = "https://lrclib.net/api"
_USER_AGENT = "Midio-HiFi/2.1 (+https://github.com/4ndr34z/Midio)"
_LRC_TAG_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
_CLEAN_SUFFIX_RE = re.compile(
    r"\s*[\(\[](?:radio\s*edit|remaster(?:ed)?(?:\s*\d{4})?|single\s*version|album\s*version|official\s*(?:audio|video)|feat\.?[^\)\]]*)[\)\]]",
    re.IGNORECASE,
)


def parse_lrc_lines(raw_lrc: str) -> list[dict[str, Any]]:
    """Parser tidsstemplet .lrc-tekst til sortert liste med [{'t': float_sec, 'text': str}]."""
    if not raw_lrc or not isinstance(raw_lrc, str):
        return []
    entries: list[dict[str, Any]] = []
    for raw_line in raw_lrc.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        matches = list(_LRC_TAG_RE.finditer(line))
        if not matches:
            continue
        lyric_txt = _LRC_TAG_RE.sub("", line).strip()
        for m in matches:
            mins = int(m.group(1))
            secs = int(m.group(2))
            frac_raw = m.group(3) or "0"
            frac = int(frac_raw) / (1000.0 if len(frac_raw) == 3 else (100.0 if len(frac_raw) == 2 else 10.0))
            t_sec = round(mins * 60.0 + secs + frac, 2)
            entries.append({"t": t_sec, "text": lyric_txt})
    entries.sort(key=lambda item: float(item["t"]))
    # Fjern helt tomme startlinjer, men behold instrumentale pustepauser inne i sangen som "♪"
    cleaned: list[dict[str, Any]] = []
    for item in entries:
        txt = str(item["text"]).strip()
        if not txt:
            if not cleaned or cleaned[-1]["text"] == "♪":
                continue
            txt = "♪"
        cleaned.append({"t": item["t"], "text": txt[:180]})
    return cleaned


def normalize_artist_title(artist: str, title: str, source: str = "") -> tuple[str, str]:
    """Renser radio-ICY og metadata slik at LRCLIB treffer selv på 'Artist - Tittel (Remastered)'."""
    a = (artist or "").replace("’", "'").replace("‘", "'").strip()
    t = (title or "").replace("’", "'").replace("‘", "'").strip()
    if not t:
        return "", ""
    # Hvis radio ICY la "Artist - Tittel" i title eller satte stasjonsnavnet i artist
    if " - " in t and (not a or source == "radio" or a.lower().startswith(("nrk ", "p4", "radio "))):
        left, right = t.split(" - ", 1)
        if len(left.strip()) >= 2 and len(right.strip()) >= 2:
            a, t = left.strip(), right.strip()
    t_clean = _CLEAN_SUFFIX_RE.sub("", t).strip(" -–—")
    a_clean = re.sub(r"\s+(?:feat\.?|ft\.?|x)\s+.*$", "", a, flags=re.IGNORECASE).strip()
    return (a_clean or a)[:120], (t_clean or t)[:140]


def get_active_lyric_window(
    lines: list[dict[str, Any]],
    elapsed_sec: float,
    offset_sec: float = 0.0,
) -> dict[str, Any]:
    """Returnerer forrige, aktive og neste 2 tekstlinjer for rolig typografisk visning på TV."""
    if not lines:
        return {"index": -1, "prev": "", "current": "", "next1": "", "next2": ""}
    t_now = max(0.0, float(elapsed_sec) + float(offset_sec))
    active_idx = 0
    for idx, item in enumerate(lines):
        if float(item["t"]) <= t_now + 0.18:
            active_idx = idx
        else:
            break
    return {
        "index": active_idx,
        "prev": lines[active_idx - 1]["text"] if active_idx >= 1 else "",
        "current": lines[active_idx]["text"],
        "next1": lines[active_idx + 1]["text"] if active_idx + 1 < len(lines) else "",
        "next2": lines[active_idx + 2]["text"] if active_idx + 2 < len(lines) else "",
    }


class LiveLyricsCache:
    """Trådsikker LRU-mellomlagring av synkroniserte sangtekster fra lokale .lrc-filer og åpne LRCLIB."""

    def __init__(self, max_entries: int = 128) -> None:
        self.max_entries = max_entries
        self._lock = threading.Lock()
        self._cache: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._inflight: set[str] = set()

    @staticmethod
    def _make_key(artist: str, title: str, duration_sec: int = 0) -> str:
        dur_bucket = str(int(round(duration_sec / 5.0) * 5)) if duration_sec >= 25 else "0"
        return f"{artist.strip().lower()}::{title.strip().lower()}::{dur_bucket}"

    @staticmethod
    def _titles_match(wanted_title: str, candidate_title: str) -> bool:
        def _canon(s: str) -> str:
            _, clean_t = normalize_artist_title("", s)
            base = (clean_t or s).lower().replace("’", "'").replace("‘", "'")
            return re.sub(r"[^a-z0-9æøåäöüß]+", " ", base).strip()

        w = _canon(wanted_title)
        c = _canon(candidate_title)
        if not w or not c:
            return False
        return w == c

    @staticmethod
    def _artists_match(wanted_artist: str, candidate_artist: str) -> bool:
        def _canon_a(s: str) -> str:
            clean_a, _ = normalize_artist_title(s, "x")
            base = (clean_a or s).lower().replace("’", "'").replace("‘", "'")
            return re.sub(r"[^a-z0-9æøåäöüß]+", " ", base).strip()

        w = _canon_a(wanted_artist)
        c = _canon_a(candidate_artist)
        if not w or not c:
            return False
        return w == c or w in c or c in w
    @staticmethod
    def _clean_album_name(album: str) -> str:
        cleaned = re.sub(r"\s*\((?:spor|track)\s*\d+\s*/\s*\d+\)\s*$", "", (album or "").strip(), flags=re.IGNORECASE)
        return cleaned.strip()

    def _read_local_sidecar(self, library_path: str) -> dict[str, Any] | None:
        if not library_path or ".." in library_path:
            return None
        p = Path(library_path)
        if not str(p).startswith("/var/lib/midio/owntone-media/"):
            return None
        lrc_path = p.with_suffix(".lrc")
        if not lrc_path.is_file():
            return None
        try:
            raw = lrc_path.read_text(encoding="utf-8", errors="replace")[:80_000]
            lines = parse_lrc_lines(raw)
            if lines:
                return {
                    "found": True,
                    "synced": True,
                    "provider": "local_lrc",
                    "lines": lines,
                    "plain_lines": [x["text"] for x in lines],
                }
        except OSError:
            pass
        return None

    def lookup(
        self,
        *,
        artist: str,
        title: str,
        album: str = "",
        duration_sec: int = 0,
        source: str = "",
        library_path: str = "",
        non_blocking: bool = False,
    ) -> dict[str, Any]:
        norm_artist, norm_title = normalize_artist_title(artist, title, source=source)
        if not norm_title or len(norm_title) < 2 or source in {"idle", "calibration", "podcast", "alarm", "screencast", "webrtc", "miracast"}:
            return {"found": False, "synced": False, "lines": [], "plain_lines": []}
        # Unngå oppslag på generiske stasjons-/kildeplassholdere
        if norm_title.lower() in {"klar", "ingen aktiv kilde", "midio", "platespiller / line-in", "cd-spiller", "dab+ / fm"}:
            return {"found": False, "synced": False, "lines": [], "plain_lines": []}
        if not norm_artist:
            return {"found": False, "synced": False, "lines": [], "plain_lines": []}

        local_hit = self._read_local_sidecar(library_path)
        if local_hit is not None:
            return {**local_hit, "artist": norm_artist, "title": norm_title}

        clean_album = self._clean_album_name(album)
        key = self._make_key(norm_artist, norm_title, duration_sec)
        with self._lock:
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                return dict(cached)
            if non_blocking:
                if key not in self._inflight:
                    self._inflight.add(key)
                    threading.Thread(
                        target=self._bg_fetch,
                        args=(key, norm_artist, norm_title, clean_album, duration_sec),
                        daemon=True,
                    ).start()
                return {"found": False, "loading": True, "synced": False, "lines": [], "plain_lines": []}

        return self._fetch_and_store(key, norm_artist, norm_title, clean_album, duration_sec)

    def _bg_fetch(self, key: str, artist: str, title: str, album: str, duration_sec: int) -> None:
        try:
            self._fetch_and_store(key, artist, title, album, duration_sec)
        finally:
            with self._lock:
                self._inflight.discard(key)

    def _fetch_and_store(self, key: str, artist: str, title: str, album: str, duration_sec: int) -> dict[str, Any]:
        result = self._query_lrclib(artist, title, album, duration_sec)
        result["artist"] = artist
        result["title"] = title
        result["fetched_at"] = time.time()
        with self._lock:
            self._cache[key] = result
            self._cache.move_to_end(key)
            while len(self._cache) > self.max_entries:
                self._cache.popitem(last=False)
        return dict(result)

    def _query_lrclib(self, artist: str, title: str, album: str, duration_sec: int) -> dict[str, Any]:
        # 1. Direkte /api/get
        params: dict[str, str] = {"artist_name": artist, "track_name": title}
        if album and len(album.strip()) >= 2 and not album.lower().startswith(("radio", "live", "nrk")):
            params["album_name"] = album.strip()[:120]
        if duration_sec and 25 <= int(duration_sec) <= 3600:
            params["duration"] = str(int(duration_sec))

        hit = self._http_json(f"{_LRCLIB_BASE}/get?{urllib.parse.urlencode(params)}")
        parsed = self._extract_lrclib_record(hit)
        if parsed is not None and parsed.get("synced"):
            return parsed

        # 2. Fallback /api/search for radio/remaster-varianter eller når eksakt-treff manglet synkroniserte tidskoder
        search_qs = urllib.parse.urlencode({"artist_name": artist, "track_name": title})
        candidates = self._http_json(f"{_LRCLIB_BASE}/search?{search_qs}")
        if isinstance(candidates, list) and candidates:
            target_dur = int(duration_sec) if (duration_sec and 25 <= int(duration_sec) <= 3600) else 0
            clean_alb_low = self._clean_album_name(album).replace("’", "'").lower()
            best_synced: dict[str, Any] | None = None
            best_synced_score = 10**9
            best_plain: dict[str, Any] | None = parsed if (parsed and not parsed.get("synced")) else None
            for cand in candidates[:15]:
                if not isinstance(cand, dict) or cand.get("instrumental"):
                    continue
                cand_title = str(cand.get("trackName") or cand.get("name") or "")
                cand_artist = str(cand.get("artistName") or "")
                # Avvis fuzzy-feiltreff på andre låter (f.eks. «Min dag» når det spilles «Din dag»)
                if not self._titles_match(title, cand_title) or not self._artists_match(artist, cand_artist):
                    continue
                rec = self._extract_lrclib_record(cand)
                if not rec:
                    continue
                if rec.get("synced"):
                    c_dur = int(rec.get("duration_sec") or 0)
                    dur_diff = abs(c_dur - target_dur) if (target_dur > 0 and c_dur > 0) else 30
                    c_alb = str(cand.get("albumName") or "").strip().lower()
                    alb_bonus = -4 if (clean_alb_low and c_alb and (clean_alb_low in c_alb or c_alb in clean_alb_low)) else 0
                    score = dur_diff + alb_bonus
                    if score < best_synced_score:
                        best_synced_score = score
                        best_synced = rec
                elif best_plain is None:
                    best_plain = rec
            if best_synced:
                return best_synced
            if best_plain:
                return best_plain

        return {"found": False, "synced": False, "provider": "lrclib", "lines": [], "plain_lines": []}

    @staticmethod
    def _http_json(url: str) -> Any:
        req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=5.5) as resp:
                return json.loads(resp.read(2_000_000).decode("utf-8", errors="replace"))
        except Exception:
            return None

    @staticmethod
    def _extract_lrclib_record(rec: Any) -> dict[str, Any] | None:
        if not isinstance(rec, dict):
            return None
        synced_raw = str(rec.get("syncedLyrics") or "").strip()
        if synced_raw:
            lines = parse_lrc_lines(synced_raw)
            if lines:
                return {
                    "found": True,
                    "synced": True,
                    "provider": "lrclib",
                    "duration_sec": int(round(float(rec.get("duration") or 0))),
                    "lines": lines,
                    "plain_lines": [x["text"] for x in lines],
                }
        plain_raw = str(rec.get("plainLyrics") or "").strip()
        if plain_raw:
            plain_lines = [ln.strip()[:180] for ln in plain_raw.splitlines() if ln.strip()][:240]
            if plain_lines:
                return {
                    "found": True,
                    "synced": False,
                    "provider": "lrclib",
                    "duration_sec": int(round(float(rec.get("duration") or 0))),
                    "lines": [],
                    "plain_lines": plain_lines,
                }
        return None


SHARED_LYRICS_CACHE = LiveLyricsCache()
