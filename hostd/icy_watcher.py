"""Lettvekts bakgrunnsleser for sanntids ICY-metadata (StreamTitle / StreamUrl).

Brukes når radio spilles via AirPlay 2 (OwnTone) eller nettleser-strømming der
lokal mpv ikke kjører, og holder forbindelsen oppe forbi eventuelle preroll-annonser
uten å dekode lyd (kun skip av metaint-blokker, ~0 % CPU).
"""

from __future__ import annotations

import ipaddress
import logging
import re
import socket
import threading
import urllib.parse
import urllib.request
from collections.abc import Callable

logger = logging.getLogger("midio.hostd.icy")

_STREAM_TITLE_RE = re.compile(r"StreamTitle='(.*?)';", re.DOTALL)
_STREAM_URL_RE = re.compile(r"StreamUrl='(.*?)';", re.DOTALL)


def _is_public_stream_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    host = parsed.hostname.strip().lower()
    if host in {"localhost", "metadata.google.internal"} or host.endswith(".local"):
        return False
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
    except OSError:
        return False
    if not infos:
        return False
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            return False
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            return False
    return True


class _SafeIcyRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        if not _is_public_stream_url(resolved):
            raise urllib.error.URLError("Blokkert omdirigering til privat adresse")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _decode_icy_bytes(raw: bytes) -> str:
    trimmed = raw.rstrip(b"\x00")
    try:
        return trimmed.decode("utf-8").strip()
    except UnicodeDecodeError:
        return trimmed.decode("latin-1", errors="replace").strip()


def _parse_icy_block(meta_text: str) -> tuple[str, str, bool]:
    """Returnerer (stream_title, stream_url, is_ad)."""
    lower = meta_text.lower()
    is_ad = (
        "adw_ad='true'" in lower
        or 'adw_ad="true"' in lower
        or "insertiontype='preroll'" in lower
        or "insertiontype='midroll'" in lower
    )
    m_title = _STREAM_TITLE_RE.search(meta_text)
    m_url = _STREAM_URL_RE.search(meta_text)
    title = (m_title.group(1).strip() if m_title else "")
    art_url = (m_url.group(1).strip() if m_url else "")
    return title, art_url, is_ad


class IcyStreamWatcher:
    """Overvåker aktiv radiostrøm for ICY StreamTitle-endringer i bakgrunnen."""

    def __init__(self, on_metadata: Callable[[str, str, str], None]) -> None:
        self._on_metadata = on_metadata
        self._cond = threading.Condition()
        self._target_url: str = ""
        self._gen: int = 0
        self._stop: bool = False
        self._thread = threading.Thread(target=self._run_loop, name="icy-watcher", daemon=True)
        self._thread.start()

    def set_target(self, stream_url: str) -> None:
        clean = (stream_url or "").strip()
        with self._cond:
            if clean == self._target_url:
                return
            self._target_url = clean
            self._gen += 1
            self._cond.notify_all()

    def close(self) -> None:
        with self._cond:
            self._stop = True
            self._target_url = ""
            self._gen += 1
            self._cond.notify_all()

    def _wait_gen_change(self, gen: int, timeout: float | None = None) -> None:
        with self._cond:
            if not self._stop and self._gen == gen:
                self._cond.wait(timeout=timeout)

    def _is_current(self, gen: int) -> bool:
        with self._cond:
            return not self._stop and self._gen == gen

    def _run_loop(self) -> None:
        opener = urllib.request.build_opener(_SafeIcyRedirectHandler())
        while True:
            with self._cond:
                while not self._stop and not self._target_url:
                    self._cond.wait()
                if self._stop:
                    return
                url = self._target_url
                gen = self._gen

            path_lower = urllib.parse.urlsplit(url).path.lower()
            if path_lower.endswith((".m3u8", ".mpd", ".pls")):
                self._wait_gen_change(gen)
                continue

            if not _is_public_stream_url(url):
                self._wait_gen_change(gen)
                continue

            last_title = ""
            try:
                req = urllib.request.Request(
                    url,
                    headers={
                        "Icy-MetaData": "1",
                        "User-Agent": "Midio-HiFi/1.0",
                        "Accept": "*/*",
                    },
                )
                with opener.open(req, timeout=7.0) as resp:
                    metaint_raw = resp.headers.get("icy-metaint")
                    if not metaint_raw:
                        # Strømmen støtter ikke ICY-metadata – vent til stasjon byttes
                        self._wait_gen_change(gen)
                        continue
                    try:
                        metaint = int(metaint_raw)
                    except ValueError:
                        self._wait_gen_change(gen)
                        continue
                    if metaint <= 0 or metaint > 262_144:
                        self._wait_gen_change(gen)
                        continue

                    while self._is_current(gen):
                        remaining = metaint
                        eof = False
                        while remaining > 0 and self._is_current(gen):
                            chunk = resp.read(min(8192, remaining))
                            if not chunk:
                                eof = True
                                break
                            remaining -= len(chunk)
                        if eof or not self._is_current(gen):
                            break

                        len_byte = resp.read(1)
                        if not len_byte:
                            break
                        meta_len = len_byte[0] * 16
                        if meta_len <= 0:
                            continue

                        meta_buf = bytearray()
                        while len(meta_buf) < meta_len and self._is_current(gen):
                            part = resp.read(meta_len - len(meta_buf))
                            if not part:
                                eof = True
                                break
                            meta_buf.extend(part)
                        if eof or not self._is_current(gen):
                            break

                        meta_str = _decode_icy_bytes(bytes(meta_buf))
                        if not meta_str:
                            continue
                        title, art_url, is_ad = _parse_icy_block(meta_str)
                        if is_ad or not title:
                            continue
                        if title != last_title:
                            last_title = title
                            try:
                                self._on_metadata(url, title, art_url)
                            except Exception as cb_exc:
                                logger.debug("ICY-callback feilet: %s", cb_exc)
            except Exception as exc:
                logger.debug("ICY-leser avbrutt for %s: %s", url, exc)

            # Ved nettverksbrudd: vent litt før evt. ny tilkobling på samme kanal
            self._wait_gen_change(gen, timeout=6.0)
