"""Sanntids PipeWire PCM VU-meter & 24-bånds Spektrumanalysator for TV-HUD, Fullskjerm og Veggpanel."""

from __future__ import annotations

import array
from collections import deque
import logging
import math
import os
import shutil
import subprocess
import threading
import time
from typing import Any

logger = logging.getLogger("midio.audio_meter")

SAMPLE_RATE = 16000
FFT_SIZE = 512
NUM_BANDS = 24
HISTORY_FRAMES = 18

# 24 logaritmisk fordelte frekvensbånd fra ~35 Hz til ~7600 Hz (Nyquist ved 16 kHz = 8000 Hz, dekker 99 % av musikkenergi)
_HANN_WIN: tuple[float, ...] = tuple(
    0.5 * (1.0 - math.cos((2.0 * math.pi * i) / (FFT_SIZE - 1))) for i in range(FFT_SIZE)
)


def _build_bitrev(n: int) -> tuple[int, ...]:
    bits = int(round(math.log2(n)))
    out = [0] * n
    for i in range(n):
        rev = 0
        x = i
        for _ in range(bits):
            rev = (rev << 1) | (x & 1)
            x >>= 1
        out[i] = rev
    return tuple(out)


_BITREV_512 = _build_bitrev(FFT_SIZE)
_TWIDDLES: dict[int, tuple[tuple[float, float], ...]] = {}
for _length in (2, 4, 8, 16, 32, 64, 128, 256, 512):
    _half = _length >> 1
    _ang = (-2.0 * math.pi) / _length
    _TWIDDLES[_length] = tuple((math.cos(_ang * j), math.sin(_ang * j)) for j in range(_half))


def _build_band_bins() -> tuple[tuple[int, int], ...]:
    """Mapper 256 FFT-bins (31,25 Hz per bin ved 16 kHz/512) til 24 logaritmiske bånd uten tomme hull."""
    bins: list[tuple[int, int]] = []
    f_min = 34.0
    f_max = 7600.0
    ratio = math.pow(f_max / f_min, 1.0 / NUM_BANDS)
    bin_hz = SAMPLE_RATE / float(FFT_SIZE)
    prev_hi = 1
    for b in range(NUM_BANDS):
        lo_f = f_min * math.pow(ratio, b)
        hi_f = f_min * math.pow(ratio, b + 1)
        lo_bin = max(prev_hi if b < 8 else 1, int(math.floor(lo_f / bin_hz)))
        hi_bin = max(lo_bin, min((FFT_SIZE >> 1) - 1, int(math.ceil(hi_f / bin_hz))))
        prev_hi = min((FFT_SIZE >> 1) - 1, hi_bin + (1 if hi_bin == lo_bin and lo_bin < 18 else 0))
        bins.append((lo_bin, hi_bin))
    return tuple(bins)


_BAND_BINS = _build_band_bins()


def _fft512_magnitudes(mono_samples: list[float]) -> list[float]:
    """Rask 512-punkts Radix-2 FFT i ren Python (~0,35 ms per ramme på RPi 4/5)."""
    re = [0.0] * FFT_SIZE
    im = [0.0] * FFT_SIZE
    for i in range(FFT_SIZE):
        re[_BITREV_512[i]] = mono_samples[i] * _HANN_WIN[i]

    length = 2
    while length <= FFT_SIZE:
        half = length >> 1
        tw = _TWIDDLES[length]
        for base in range(0, FFT_SIZE, length):
            for j in range(half):
                wr, wi = tw[j]
                i1 = base + j
                i2 = i1 + half
                tr = re[i2] * wr - im[i2] * wi
                ti = re[i2] * wi + im[i2] * wr
                re[i2] = re[i1] - tr
                im[i2] = im[i1] - ti
                re[i1] += tr
                im[i1] += ti
        length <<= 1

    inv = 2.0 / FFT_SIZE
    return [math.hypot(re[k], im[k]) * inv for k in range(FFT_SIZE >> 1)]


class PipeWireAudioMeter:
    """Lytter passivt på PipeWire-utgangsbussen når lyd spiller og en klient/TV viser VU eller Spektrum."""

    def __init__(self, is_simulator: bool = False) -> None:
        self.is_simulator = is_simulator
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._proc: subprocess.Popen[bytes] | None = None
        self._playing_hint = False
        self._last_subscriber_ts = 0.0
        self._tv_viz_active = False
        self._capture_target = "midio_input_bus"

        # Ballistiske tilstander (-45 .. +3 VU dB)
        self._vu_l_db = -45.0
        self._vu_r_db = -45.0
        self._peak_l_db = -45.0
        self._peak_r_db = -45.0
        self._spectrum: list[float] = [0.0] * NUM_BANDS
        self._peak_spectrum: list[float] = [0.0] * NUM_BANDS
        self._spectrum_history: deque[list[float]] = deque(
            [[0.0] * NUM_BANDS for _ in range(HISTORY_FRAMES)],
            maxlen=HISTORY_FRAMES,
        )
        self._frame_seq = 0

        self._thread = threading.Thread(target=self._capture_loop, name="midio-pw-vu-meter", daemon=True)
        self._thread.start()

    def set_playback_state(self, playing: bool, tv_viz_active: bool = False, capture_target: str = "") -> None:
        restart_proc = False
        with self._lock:
            self._playing_hint = bool(playing)
            self._tv_viz_active = bool(tv_viz_active)
            clean_target = (capture_target or "").strip()
            if clean_target and clean_target != self._capture_target:
                self._capture_target = clean_target
                restart_proc = True
            should_run = self._is_wanted_locked()
            proc = self._proc
        if (not should_run or restart_proc) and proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    def _is_wanted_locked(self) -> bool:
        if not self._playing_hint:
            return False
        return self._tv_viz_active or ((time.monotonic() - self._last_subscriber_ts) < 25.0)

    def is_wanted(self, tv_viz_active: bool = False) -> bool:
        with self._lock:
            return bool(tv_viz_active) or ((time.monotonic() - self._last_subscriber_ts) < 25.0)

    def get_snapshot(self, mark_subscriber: bool = True) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            if mark_subscriber:
                self._last_subscriber_ts = now
            playing = self._playing_hint
            if self.is_simulator and playing:
                self._step_simulator_locked(now)
            elif not playing:
                # Myk tilbaketoning av nåler til hvile (-45 dB) når lyden stopper
                self._vu_l_db = max(-45.0, self._vu_l_db - 4.5)
                self._vu_r_db = max(-45.0, self._vu_r_db - 4.5)
                self._peak_l_db = max(-45.0, self._peak_l_db - 3.0)
                self._peak_r_db = max(-45.0, self._peak_r_db - 3.0)
                self._spectrum = [max(0.0, round(v * 0.68, 3)) for v in self._spectrum]
                self._peak_spectrum = [max(self._spectrum[i], round(self._peak_spectrum[i] * 0.82, 3)) for i in range(NUM_BANDS)]
                self._spectrum_history.appendleft(list(self._spectrum))
            return {
                "active": playing,
                "seq": self._frame_seq,
                "vu_l_db": round(self._vu_l_db, 2),
                "vu_r_db": round(self._vu_r_db, 2),
                "peak_l_db": round(self._peak_l_db, 2),
                "peak_r_db": round(self._peak_r_db, 2),
                "spectrum": [round(v, 3) for v in self._spectrum],
                "peak_spectrum": [round(v, 3) for v in self._peak_spectrum],
                "history": [list(row) for row in self._spectrum_history],
            }

    def _step_simulator_locked(self, t: float) -> None:
        """Musikalsk harmonisk simulering på utviklings-PC uten fysisk PipeWire-buss."""
        beat = 0.55 + 0.45 * abs(math.sin(t * 2.35)) * (0.7 + 0.3 * math.sin(t * 0.7))
        l_lvl = -14.0 + 13.5 * beat + 2.2 * math.sin(t * 5.1)
        r_lvl = -14.2 + 13.2 * beat + 2.2 * math.cos(t * 4.7)
        self._vu_l_db = max(-45.0, min(3.0, 0.55 * self._vu_l_db + 0.45 * l_lvl))
        self._vu_r_db = max(-45.0, min(3.0, 0.55 * self._vu_r_db + 0.45 * r_lvl))
        self._peak_l_db = max(self._vu_l_db, self._peak_l_db - 0.6)
        self._peak_r_db = max(self._vu_r_db, self._peak_r_db - 0.6)
        spec: list[float] = []
        for b in range(NUM_BANDS):
            pos = b / float(NUM_BANDS - 1)
            envelope = math.exp(-1.7 * pos) * (0.65 + 0.35 * abs(math.sin(t * (1.8 + b * 0.31) + b)))
            val = min(1.0, max(0.03, envelope * (0.5 + 0.5 * beat)))
            sm = 0.45 * self._spectrum[b] + 0.55 * val
            spec.append(sm)
            self._peak_spectrum[b] = max(sm, self._peak_spectrum[b] - 0.018)
        self._spectrum = spec
        self._spectrum_history.appendleft([round(v, 3) for v in spec])
        self._frame_seq += 1

    def _process_pcm_block(self, raw_bytes: bytes) -> None:
        samples = array.array("h")
        samples.frombytes(raw_bytes)
        if os.sys.byteorder != "little":
            samples.byteswap()
        n_frames = len(samples) // 2
        if n_frames < FFT_SIZE:
            return

        sum_sq_l = 0.0
        sum_sq_r = 0.0
        peak_l = 0.0
        peak_r = 0.0
        inv_s16 = 1.0 / 32768.0
        mono_tail: list[float] = [0.0] * FFT_SIZE
        tail_start = max(0, n_frames - FFT_SIZE)

        for i in range(n_frames):
            sl = samples[i * 2] * inv_s16
            sr = samples[i * 2 + 1] * inv_s16
            sum_sq_l += sl * sl
            sum_sq_r += sr * sr
            al = abs(sl)
            ar = abs(sr)
            if al > peak_l:
                peak_l = al
            if ar > peak_r:
                peak_r = ar
            if i >= tail_start:
                mono_tail[i - tail_start] = 0.5 * (sl + sr)

        rms_l = math.sqrt(sum_sq_l / n_frames)
        rms_r = math.sqrt(sum_sq_r / n_frames)
        # Kalibrer 0 VU = -14 dBFS RMS (standard moderne digitalt streaming-referansenivå så nålen danser rundt -10..+2 VU)
        raw_vu_l = max(-45.0, min(3.2, 20.0 * math.log10(rms_l + 1e-6) + 14.0))
        raw_vu_r = max(-45.0, min(3.2, 20.0 * math.log10(rms_r + 1e-6) + 14.0))
        raw_pk_l = max(-45.0, min(3.5, 20.0 * math.log10(peak_l + 1e-6) + 9.0))
        raw_pk_r = max(-45.0, min(3.5, 20.0 * math.log10(peak_r + 1e-6) + 9.0))

        mags = _fft512_magnitudes(mono_tail)
        band_vals: list[float] = [0.0] * NUM_BANDS
        for b, (lo_bin, hi_bin) in enumerate(_BAND_BINS):
            energy = 0.0
            cnt = max(1, hi_bin - lo_bin + 1)
            for k in range(lo_bin, hi_bin + 1):
                energy += mags[k] * mags[k]
            rms_b = math.sqrt(energy / cnt)
            # Pink-tilt (+3 dB/oktav) så diskant og bass vises visuelt balansert i spekteret
            tilt_db = b * 0.72
            db_b = 20.0 * math.log10(rms_b + 1e-6) + tilt_db
            # Map [-54 dB .. -6 dB] -> [0.0 .. 1.0]
            norm = max(0.0, min(1.0, (db_b + 54.0) / 48.0))
            band_vals[b] = norm

        with self._lock:
            # IEC VU-ballistikk: raskere opptrekk (attack 0.52), mykt analogt fall (release 0.24)
            a_l = 0.55 if raw_vu_l > self._vu_l_db else 0.24
            a_r = 0.55 if raw_vu_r > self._vu_r_db else 0.24
            self._vu_l_db = self._vu_l_db + a_l * (raw_vu_l - self._vu_l_db)
            self._vu_r_db = self._vu_r_db + a_r * (raw_vu_r - self._vu_r_db)
            self._peak_l_db = max(raw_pk_l, self._peak_l_db - 0.55)
            self._peak_r_db = max(raw_pk_r, self._peak_r_db - 0.55)
            for b in range(NUM_BANDS):
                nv = band_vals[b]
                cur = self._spectrum[b]
                alpha = 0.62 if nv > cur else 0.30
                sm = cur + alpha * (nv - cur)
                self._spectrum[b] = sm
                self._peak_spectrum[b] = max(sm, self._peak_spectrum[b] - 0.018)
            self._spectrum_history.appendleft([round(v, 3) for v in self._spectrum])
            self._frame_seq += 1

    def _capture_loop(self) -> None:
        if self.is_simulator:
            return
        # 800 frames ved 16000 Hz stereo s16le = 50 ms blokker = 3200 bytes (20 fps oppdatering)
        chunk_bytes = 800 * 4
        uid = os.getuid()
        env = dict(os.environ)
        env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid}")

        while not self._stop_event.is_set():
            with self._lock:
                want = self._is_wanted_locked()
                target_sink = self._capture_target
            pw_rec = shutil.which("pw-record")
            if not want or not pw_rec:
                self._stop_event.wait(0.25)
                continue

            cmd = [
                pw_rec,
                "--raw",
                f"--rate={SAMPLE_RATE}",
                "--channels=2",
                "--format=s16",
                "--latency=64ms",
                "-P",
                "stream.capture.sink=true",
            ]
            if target_sink:
                cmd.extend(["--target", target_sink])
            cmd.append("-")
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    env=env,
                )
                with self._lock:
                    self._proc = proc
                out = proc.stdout
                if out is not None:
                    while not self._stop_event.is_set():
                        with self._lock:
                            if not self._is_wanted_locked() or self._capture_target != target_sink:
                                break
                        buf = out.read(chunk_bytes)
                        if not buf or len(buf) < FFT_SIZE * 4:
                            break
                        self._process_pcm_block(buf)
            except OSError as exc:
                logger.debug("PipeWire VU-tap feilet: %s", exc)
            finally:
                with self._lock:
                    p = self._proc
                    self._proc = None
                if p is not None and p.poll() is None:
                    try:
                        p.terminate()
                        p.wait(timeout=0.6)
                    except (OSError, subprocess.SubprocessError):
                        try:
                            p.kill()
                        except OSError:
                            pass
            self._stop_event.wait(0.3)

    def shutdown(self) -> None:
        self._stop_event.set()
        with self._lock:
            p = self._proc
            self._proc = None
        if p is not None and p.poll() is None:
            try:
                p.terminate()
                p.wait(timeout=0.6)
            except (OSError, subprocess.SubprocessError):
                try:
                    p.kill()
                except OSError:
                    pass
