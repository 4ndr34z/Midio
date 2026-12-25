"""Tapsfri DVD-VOB-utleser via libdvdnav (omgår FFmpeg 7.1 dvdvideo VOBU-lydtap).

FFmpeg 7.1 sin innebygde `-f dvdvideo`-demukser (`dvdvideodec.c`) kaster første AC-3-lydramme
(32 ms) ved hver eneste VOBU-grense (~0,67 s) fordi lydpakkers PTS ligger litt bak `vobu_s_ptm`.
Denne modulen leser dekrypterte 2048-byte MPEG-2 PS-sektorer direkte via `libdvdnav.so.4` i en
4096-byte sidejustert `mmap`-buffer (`phys_seg=1`, trygt for USB/PATA-broer som Super Top 14cd:6600)
og mater rå MPEG-PS rett til FFmpeg (`-f mpeg -i pipe:0`) uten å miste en eneste lydprøve.
"""

from __future__ import annotations

import argparse
import ctypes
import mmap
import os
import re
import struct
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from hostd.backends.video_player import _lock_optical_dvd_speed

# libdvdnav status- og hendelseskonstanter (dvdnav/dvdnav.h & dvdnav_events.h)
_DVDNAV_STATUS_OK = 1
_DVDNAV_BLOCK_OK = 0
_DVDNAV_STILL_FRAME = 2
_DVDNAV_VTS_CHANGE = 5
_DVDNAV_CELL_CHANGE = 6
_DVDNAV_NAV_PACKET = 7
_DVDNAV_STOP = 8
_DVDNAV_HIGHLIGHT = 9
_DVDNAV_WAIT = 13

_HEX_STREAM_ID_RE = re.compile(r"^0x[0-9a-fA-F]{2,4}$")
_LIBDVDNAV_CHECKED: bool | None = None


def has_libdvdnav() -> bool:
    """Returnerer True dersom `libdvdnav.so.4` er tilgjengelig på verten."""
    global _LIBDVDNAV_CHECKED
    if _LIBDVDNAV_CHECKED is not None:
        return _LIBDVDNAV_CHECKED
    try:
        lib = ctypes.CDLL("libdvdnav.so.4")
        _LIBDVDNAV_CHECKED = bool(hasattr(lib, "dvdnav_open") and hasattr(lib, "dvdnav_get_next_block"))
    except OSError:
        _LIBDVDNAV_CHECKED = False
    return _LIBDVDNAV_CHECKED


def resolve_dvd_audio_stream_hex(disc: dict[str, Any] | None, audio_idx: int) -> str:
    """Returnerer MPEG-PS stream-ID (f.eks. '0x80') for valgt DVD-lydspor i logisk rekkefølge."""
    a_idx = max(0, int(audio_idx or 0))
    tracks = (disc or {}).get("audio_tracks")
    if isinstance(tracks, list) and a_idx < len(tracks):
        tr = tracks[a_idx]
        if isinstance(tr, dict):
            raw_id = str(tr.get("stream_id") or "").strip().lower()
            if _HEX_STREAM_ID_RE.match(raw_id):
                return raw_id
            codec = str(tr.get("codec") or "").strip().lower()
            if codec == "dts":
                return f"0x{0x88 + min(7, a_idx):02x}"
            if codec in {"pcm_dvd", "lpcm"}:
                return f"0x{0xA0 + min(7, a_idx):02x}"
            if codec in {"mp2", "mp3"}:
                return f"0x{0xC0 + min(31, a_idx):02x}"
    return f"0x{0x80 + min(7, a_idx):02x}"


def resolve_dvd_sub_stream_int(disc: dict[str, Any] | None, burn_sub_key: str) -> int | None:
    """Returnerer MPEG-PS privat understrøm-ID (0x20..0x3F) for valgt DVD bitmap-undertekst."""
    key = (burn_sub_key or "").strip()
    if not key.startswith("bmp_"):
        return None
    try:
        sub_pos = int(key.split("_", 1)[1])
    except ValueError:
        return None
    if sub_pos < 0 or sub_pos > 31:
        return None

    subs = (disc or {}).get("subtitle_tracks")
    if isinstance(subs, list):
        for s in subs:
            if isinstance(s, dict) and str(s.get("key") or "") == key:
                raw_id = str(s.get("stream_id") or "").strip().lower()
                if _HEX_STREAM_ID_RE.match(raw_id):
                    val = int(raw_id, 16)
                    if 0x20 <= val <= 0x3F:
                        return val
                break
    return 0x20 + sub_pos


def make_dummy_dvdsub_pack(sub_id: int = 0x20) -> bytes:
    """Bygger en gyldig 2048-byte MPEG-2 PS-sektor med en gjennomsiktig 2x2 dvd_subtitle SPU ved PTS=0.

    Sikrer at FFmpeg `-f mpeg` registrerer `0:#0x2b` umiddelbart under oppstart selv når filmen
    begynner med dialogløse studiologoer.
    """
    clamped_id = max(0x20, min(0x3F, int(sub_id)))
    spu = bytes(
        [
            0x00,
            0x1A,
            0x00,
            0x06,
            0x08,
            0x08,
            0x00,
            0x00,
            0x00,
            0x06,
            0x03,
            0x00,
            0x00,
            0x04,
            0x00,
            0x00,  # 100 % transparent kontrast
            0x05,
            0x00,
            0x00,
            0x01,
            0x00,
            0x00,
            0x01,
            0x06,
            0x00,
            0x04,
            0x00,
            0x05,
            0x01,
            0xFF,
        ]
    )
    pack_hdr = bytes([0x00, 0x00, 0x01, 0xBA, 0x44, 0x00, 0x04, 0x00, 0x04, 0x01, 0x01, 0x89, 0xC3, 0xF8])
    pes_payload = bytes([0x80, 0x80, 0x05, 0x21, 0x00, 0x01, 0x00, 0x01, clamped_id]) + spu
    pes_hdr = bytes([0x00, 0x00, 0x01, 0xBD]) + struct.pack(">H", len(pes_payload)) + pes_payload
    pad_len = 2048 - len(pack_hdr) - len(pes_hdr) - 6
    pad_pes = bytes([0x00, 0x00, 0x01, 0xBE]) + struct.pack(">H", pad_len) + (b"\xFF" * pad_len)
    return pack_hdr + pes_hdr + pad_pes


def spawn_dvd_nav_pipe_process(
    *,
    source_path: str,
    title_num: int = 1,
    start_sec: float = 0.0,
    dummy_sub_id: int | None = None,
    max_rate_kb: int = 2100,
) -> tuple[subprocess.Popen[bytes], int]:
    """Starter isolert `libdvdnav`-leseprosess og returnerer `(nav_proc, read_fd)` for FFmpeg `stdin`."""
    r_fd, w_fd = os.pipe()
    # Øk Linux rør-buffer til 256 KB der tillatt for myk avkobling mot optisk drev
    try:
        import fcntl as _fcntl

        _fcntl.fcntl(w_fd, 1031, 262144)  # F_SETPIPE_SZ
    except OSError:
        pass

    repo_root = str(Path(__file__).resolve().parents[2])
    env = dict(os.environ)
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{repo_root}:{existing_pp}" if existing_pp else repo_root

    cmd = [
        sys.executable or "/usr/bin/python3",
        "-m",
        "hostd.backends.dvd_nav_pipe",
        "--source",
        str(source_path),
        "--title",
        str(max(1, int(title_num or 1))),
        "--start",
        f"{max(0.0, float(start_sec or 0.0)):.2f}",
        "--max-rate-kb",
        str(max(0, int(max_rate_kb))),
    ]
    if dummy_sub_id is not None and 0x20 <= int(dummy_sub_id) <= 0x3F:
        cmd.extend(["--dummy-sub", f"0x{int(dummy_sub_id):02x}"])

    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=w_fd,
            stderr=subprocess.DEVNULL,
            env=env,
            close_fds=True,
        )
    except Exception:
        try:
            os.close(r_fd)
        except OSError:
            pass
        try:
            os.close(w_fd)
        except OSError:
            pass
        raise

    os.close(w_fd)
    return proc, r_fd


def _bind_libdvdnav() -> ctypes.CDLL:
    lib = ctypes.CDLL("libdvdnav.so.4")
    lib.dvdnav_open.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_char_p]
    lib.dvdnav_open.restype = ctypes.c_int32
    lib.dvdnav_close.argtypes = [ctypes.c_void_p]
    lib.dvdnav_close.restype = ctypes.c_int32
    lib.dvdnav_set_readahead_flag.argtypes = [ctypes.c_void_p, ctypes.c_int32]
    lib.dvdnav_set_readahead_flag.restype = ctypes.c_int32
    lib.dvdnav_set_PGC_positioning_flag.argtypes = [ctypes.c_void_p, ctypes.c_int32]
    lib.dvdnav_set_PGC_positioning_flag.restype = ctypes.c_int32
    lib.dvdnav_title_play.argtypes = [ctypes.c_void_p, ctypes.c_int32]
    lib.dvdnav_title_play.restype = ctypes.c_int32
    lib.dvdnav_time_search.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
    lib.dvdnav_time_search.restype = ctypes.c_int32
    lib.dvdnav_get_next_block.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_int32),
        ctypes.POINTER(ctypes.c_int32),
    ]
    lib.dvdnav_get_next_block.restype = ctypes.c_int32
    lib.dvdnav_still_skip.argtypes = [ctypes.c_void_p]
    lib.dvdnav_still_skip.restype = ctypes.c_int32
    lib.dvdnav_wait_skip.argtypes = [ctypes.c_void_p]
    lib.dvdnav_wait_skip.restype = ctypes.c_int32
    lib.dvdnav_current_title_info.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_int32),
        ctypes.POINTER(ctypes.c_int32),
    ]
    lib.dvdnav_current_title_info.restype = ctypes.c_int32
    return lib


def stream_dvd_title_to_fd(
    *,
    source_path: str,
    title_num: int = 1,
    start_sec: float = 0.0,
    dummy_sub_id: int | None = None,
    max_rate_kb: int = 2100,
    out_fd: int = 1,
) -> int:
    """Strømmer valgt DVD-tittel (MPEG-2 PS) til `out_fd` med 4096-byte sidejustert lesebuffer."""
    is_optical_dev = source_path.startswith("/dev/")
    if is_optical_dev:
        _lock_optical_dvd_speed(source_path, rate_kb=2077)

    lib = _bind_libdvdnav()
    nav = ctypes.c_void_p()
    rc = lib.dvdnav_open(ctypes.byref(nav), os.fsencode(source_path))
    if rc != _DVDNAV_STATUS_OK or not nav.value:
        return 2

    mm_buf: mmap.mmap | None = None
    c_buf: Any = None
    try:
        lib.dvdnav_set_readahead_flag(nav, 0)
        lib.dvdnav_set_PGC_positioning_flag(nav, 1)
        want_title = max(1, int(title_num or 1))
        if lib.dvdnav_title_play(nav, want_title) != _DVDNAV_STATUS_OK:
            return 3

        mm_buf = mmap.mmap(-1, 4096)
        c_buf = (ctypes.c_ubyte * 2048).from_buffer(mm_buf)
        c_buf_ptr = ctypes.c_void_p(ctypes.addressof(c_buf))
        ev = ctypes.c_int32()
        length = ctypes.c_int32()
        cur_t = ctypes.c_int32()
        cur_p = ctypes.c_int32()

        chunk = bytearray()
        if dummy_sub_id is not None and 0x20 <= int(dummy_sub_id) <= 0x3F:
            chunk.extend(make_dummy_dvdsub_pack(int(dummy_sub_id)))

        seek_s = max(0.0, float(start_sec or 0.0))
        if seek_s > 0.5:
            # Steg VM frem til første VOB-blokk før `dvdnav_time_search` kalles
            for _ in range(96):
                st = lib.dvdnav_get_next_block(nav, c_buf_ptr, ctypes.byref(ev), ctypes.byref(length))
                if st != _DVDNAV_STATUS_OK:
                    break
                if ev.value in (_DVDNAV_BLOCK_OK, _DVDNAV_NAV_PACKET):
                    break
                if ev.value == _DVDNAV_STILL_FRAME:
                    lib.dvdnav_still_skip(nav)
                elif ev.value == _DVDNAV_WAIT:
                    lib.dvdnav_wait_skip(nav)
            lib.dvdnav_time_search(nav, int(round(seek_s * 90000.0)))

        started_title = False
        pace_bps = max(512_000, int(max_rate_kb) * 1024) if (is_optical_dev and int(max_rate_kb) > 0) else 0
        pace_t0 = time.monotonic()
        total_paced_bytes = 0
        consec_read_errs = 0

        def _flush_chunk() -> None:
            nonlocal total_paced_bytes
            if not chunk:
                return
            view = memoryview(chunk)
            off = 0
            total = len(chunk)
            while off < total:
                written = os.write(out_fd, view[off:])
                if written <= 0:
                    raise BrokenPipeError("Pipe closed")
                off += written
            view.release()
            total_paced_bytes += total
            chunk.clear()
            if pace_bps > 0:
                expected_t = total_paced_bytes / pace_bps
                dt = expected_t - (time.monotonic() - pace_t0)
                if dt > 0.002:
                    time.sleep(min(0.25, dt))

        while True:
            st = lib.dvdnav_get_next_block(nav, c_buf_ptr, ctypes.byref(ev), ctypes.byref(length))
            if st != _DVDNAV_STATUS_OK:
                consec_read_errs += 1
                if consec_read_errs <= 4:
                    time.sleep(0.25 * consec_read_errs)
                    if is_optical_dev:
                        _lock_optical_dvd_speed(source_path, rate_kb=2077)
                    continue
                _flush_chunk()
                return 5
            consec_read_errs = 0
            e = ev.value
            if e in (_DVDNAV_BLOCK_OK, _DVDNAV_NAV_PACKET) and length.value == 2048:
                chunk.extend(mm_buf[:2048])
                if len(chunk) >= 32768:
                    _flush_chunk()
            elif e == _DVDNAV_STILL_FRAME:
                lib.dvdnav_still_skip(nav)
            elif e == _DVDNAV_WAIT:
                lib.dvdnav_wait_skip(nav)
            elif e in (_DVDNAV_VTS_CHANGE, _DVDNAV_CELL_CHANGE, _DVDNAV_HIGHLIGHT):
                if lib.dvdnav_current_title_info(nav, ctypes.byref(cur_t), ctypes.byref(cur_p)) == _DVDNAV_STATUS_OK:
                    if cur_t.value == want_title:
                        started_title = True
                    elif started_title and cur_t.value != want_title:
                        break
            elif e == _DVDNAV_STOP:
                break

        _flush_chunk()
        return 0
    except BrokenPipeError:
        return 0
    except OSError:
        return 6
    finally:
        del c_buf
        if mm_buf is not None:
            try:
                mm_buf.close()
            except (OSError, BufferError):
                pass
        try:
            lib.dvdnav_close(nav)
        except OSError:
            pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Midio lossless libdvdnav MPEG-PS pipe reader")
    parser.add_argument("--source", required=True, help="DVD device (/dev/sr0), ISO or VIDEO_TS folder")
    parser.add_argument("--title", type=int, default=1, help="1-based DVD title number")
    parser.add_argument("--start", type=float, default=0.0, help="Start offset in seconds")
    parser.add_argument("--dummy-sub", default="", help="Optional hex subpicture stream id (e.g. 0x2b)")
    parser.add_argument("--max-rate-kb", type=int, default=2100, help="Max optical read rate in kB/s (0 = unlimited)")
    args = parser.parse_args(argv)

    dummy_sub: int | None = None
    if args.dummy_sub:
        try:
            dummy_sub = int(str(args.dummy_sub).strip(), 16)
        except ValueError:
            dummy_sub = None

    return stream_dvd_title_to_fd(
        source_path=str(args.source),
        title_num=args.title,
        start_sec=args.start,
        dummy_sub_id=dummy_sub,
        max_rate_kb=args.max_rate_kb,
        out_fd=1,
    )


if __name__ == "__main__":
    raise SystemExit(main())
