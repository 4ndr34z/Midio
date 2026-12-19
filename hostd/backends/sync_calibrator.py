"""Generering og lokal HTTP-strømming av kalibreringssignal (chirp) for akustisk mikrofonsynk."""

from __future__ import annotations

import http.server
import io
import math
import socketserver
import struct
import threading
import wave
from typing import Any

CHIRP_SAMPLE_RATE = 44100
CHIRP_F0_HZ = 900.0
CHIRP_F1_HZ = 3600.0
CHIRP_DURATION_MS = 50
CHIRP_PERIOD_MS = 1200
CHIRP_TOTAL_SEC = 48.0

TRUEROOM_SAMPLE_RATE = 44100
TRUEROOM_LEAD_SILENCE_SEC = 0.55
TRUEROOM_SWEEP_SEC = 10.8
TRUEROOM_TAIL_SILENCE_SEC = 0.65
TRUEROOM_F0_HZ = 28.0
TRUEROOM_F1_HZ = 17500.0


def build_trueroom_sweep_wav_bytes(
    *,
    sample_rate: int = TRUEROOM_SAMPLE_RATE,
    lead_sec: float = TRUEROOM_LEAD_SILENCE_SEC,
    sweep_sec: float = TRUEROOM_SWEEP_SEC,
    tail_sec: float = TRUEROOM_TAIL_SILENCE_SEC,
    f0_hz: float = TRUEROOM_F0_HZ,
    f1_hz: float = TRUEROOM_F1_HZ,
    amplitude: float = 0.52,
) -> bytes:
    """Genererer et 12-sekunders logaritmisk Farina-frekvenssveip (28 Hz -> 17,5 kHz) med rosastøy-lik energivekting.

    - 0,55 s innledende stillhet lar mobilnettleseren måle rommets bakgrunnsstøygulv per bånd.
    - Pink-kompensert (-1,5 dB/oktav) amplitude gir behagelig diskantnivå og sterk SNR i bass/mellomtone.
    """
    lead_frames = max(0, int(round(sample_rate * lead_sec)))
    sweep_frames = max(4096, int(round(sample_rate * sweep_sec)))
    tail_frames = max(0, int(round(sample_rate * tail_sec)))
    fade_frames = max(256, int(round(sample_rate * 0.08)))

    ln_ratio = math.log(f1_hz / f0_hz)
    k_const = (2.0 * math.pi * f0_hz * sweep_sec) / ln_ratio
    pcm = bytearray(sweep_frames * 4)

    for i in range(sweep_frames):
        t = i / float(sample_rate)
        prog = i / float(sweep_frames)
        # Myk cosinus-inn/ut-toning i start og slutt for null klikk i høyttalere
        env = 1.0
        if i < fade_frames:
            env = 0.5 * (1.0 - math.cos(math.pi * i / float(fade_frames)))
        elif i > sweep_frames - fade_frames:
            rem = sweep_frames - i
            env = 0.5 * (1.0 - math.cos(math.pi * rem / float(fade_frames)))
        # Mild høytone-demping (kompenserer for at log-sveip + diskanthøyttalere virker skarpe over 4 kHz)
        pink_tilt = math.pow(0.84, prog * 4.5)
        phase = k_const * (math.exp((t / sweep_sec) * ln_ratio) - 1.0)
        val = max(-0.92, min(0.92, amplitude * env * pink_tilt * math.sin(phase)))
        s16 = int(round(val * 32767.0))
        struct.pack_into("<hh", pcm, i * 4, s16, s16)

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        if lead_frames:
            wf.writeframes(bytes(lead_frames * 4))
        wf.writeframes(bytes(pcm))
        if tail_frames:
            wf.writeframes(bytes(tail_frames * 4))
    return buf.getvalue()


def get_trueroom_spec() -> dict[str, Any]:
    return {
        "sample_rate": TRUEROOM_SAMPLE_RATE,
        "lead_silence_sec": TRUEROOM_LEAD_SILENCE_SEC,
        "sweep_sec": TRUEROOM_SWEEP_SEC,
        "tail_silence_sec": TRUEROOM_TAIL_SILENCE_SEC,
        "total_sec": round(TRUEROOM_LEAD_SILENCE_SEC + TRUEROOM_SWEEP_SEC + TRUEROOM_TAIL_SILENCE_SEC, 2),
        "f0_hz": TRUEROOM_F0_HZ,
        "f1_hz": TRUEROOM_F1_HZ,
        "pink_tilt_base": 0.84,
        "pink_tilt_exp": 4.5,
    }


def build_chirp_wav_bytes(
    *,
    sample_rate: int = CHIRP_SAMPLE_RATE,
    f0_hz: float = CHIRP_F0_HZ,
    f1_hz: float = CHIRP_F1_HZ,
    chirp_ms: int = CHIRP_DURATION_MS,
    period_ms: int = CHIRP_PERIOD_MS,
    total_sec: float = CHIRP_TOTAL_SEC,
    amplitude: float = 0.62,
) -> bytes:
    """Genererer en deterministisk 16-bit stereo WAV med Hann-vinduerte lineære chirps.

    Samme parametere brukes i nettleserens matched filter for ±1 ms tidsoppløsning.
    """
    chirp_samples = max(64, int(round(sample_rate * chirp_ms / 1000.0)))
    period_samples = max(chirp_samples + 1000, int(round(sample_rate * period_ms / 1000.0)))
    num_pulses = max(4, int(math.ceil((total_sec * 1000.0) / period_ms)))

    # Bygg én 50 ms lineær chirp (900 -> 3600 Hz) med Hann-vindu og 20 ms innledende stillhet
    chirp_pcm = bytearray(chirp_samples * 4)
    dur_s = chirp_samples / float(sample_rate)
    sweep_rate = (f1_hz - f0_hz) / dur_s
    for i in range(chirp_samples):
        t = i / float(sample_rate)
        win = 0.5 * (1.0 - math.cos(2.0 * math.pi * i / float(chirp_samples - 1)))
        phase = 2.0 * math.pi * (f0_hz * t + 0.5 * sweep_rate * t * t)
        val = max(-0.95, min(0.95, amplitude * win * math.sin(phase)))
        s16 = int(round(val * 32767.0))
        struct.pack_into("<hh", chirp_pcm, i * 4, s16, s16)

    silence_after = bytes((period_samples - chirp_samples) * 4)
    lead_silence = bytes(int(round(sample_rate * 0.15)) * 4)
    one_period = bytes(chirp_pcm) + silence_after

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(lead_silence)
        for _ in range(num_pulses):
            wf.writeframes(one_period)
    return buf.getvalue()


def get_chirp_spec() -> dict[str, Any]:
    return {
        "sample_rate": CHIRP_SAMPLE_RATE,
        "f0_hz": CHIRP_F0_HZ,
        "f1_hz": CHIRP_F1_HZ,
        "duration_ms": CHIRP_DURATION_MS,
        "period_ms": CHIRP_PERIOD_MS,
    }


class _ThreadedLocalHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class CalibrationAudioServer:
    """Midlertidig 127.0.0.1 HTTP-tjener for kalibrerings-WAV (til OwnTone og mpv)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._wav_bytes: bytes | None = None
        self._trueroom_wav_bytes: bytes | None = None
        self._intercom_wav_bytes: bytes = b""
        self._intercom_seq: int = 0
        self._server: _ThreadedLocalHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._port: int = 0

    def _ensure_wav(self) -> bytes:
        if self._wav_bytes is None:
            self._wav_bytes = build_chirp_wav_bytes()
        return self._wav_bytes

    def _ensure_trueroom_wav(self) -> bytes:
        if self._trueroom_wav_bytes is None:
            self._trueroom_wav_bytes = build_trueroom_sweep_wav_bytes()
        return self._trueroom_wav_bytes

    def start_trueroom(self) -> str:
        base = self.start()
        return base.rsplit("/", 1)[0] + "/trueroom_sweep.wav"

    def start_intercom(self, pcm_s16le_stereo_44k: bytes) -> str:
        """Pakker rå 44.1 kHz 16-bit stereo PCM i en WAV-kontainer og strømmer den direkte til OwnTone over 127.0.0.1."""
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(44100)
            # Kort innledende/avsluttende stillhet så AirPlay 2-høyttalere våkner uten å klippe første stavelse
            wf.writeframes(b"\x00" * (int(44100 * 0.14) * 4))
            wf.writeframes(pcm_s16le_stereo_44k)
            wf.writeframes(b"\x00" * (int(44100 * 0.35) * 4))
        wav_payload = buf.getvalue()
        base = self.start()
        with self._lock:
            self._intercom_seq += 1
            seq = self._intercom_seq
            self._intercom_wav_bytes = wav_payload
        return f"{base.rsplit('/', 1)[0]}/intercom_{seq}.wav"

    def start(self) -> str:
        outer = self
        with self._lock:
            chirp_data = self._ensure_wav()
            trueroom_data = self._ensure_trueroom_wav()
            if self._server is not None and self._port > 0:
                return f"http://127.0.0.1:{self._port}/sync_chirp.wav"

            class _Handler(http.server.BaseHTTPRequestHandler):
                def log_message(self, format: str, *args: Any) -> None:
                    return

                def _serve(self, send_body: bool) -> None:
                    req_path = self.path.split("?", 1)[0]
                    if req_path == "/sync_chirp.wav":
                        wav_data = chirp_data
                    elif req_path == "/trueroom_sweep.wav":
                        wav_data = trueroom_data
                    elif req_path.startswith("/intercom_") and req_path.endswith(".wav"):
                        wav_data = outer._intercom_wav_bytes
                        if not wav_data:
                            self.send_response(404)
                            self.end_headers()
                            return
                    else:
                        self.send_response(404)
                        self.end_headers()
                        return
                    total_len = len(wav_data)
                    start_b = 0
                    end_b = total_len - 1
                    status = 200
                    rng = self.headers.get("Range")
                    if rng and rng.startswith("bytes="):
                        spec = rng[6:].split(",", 1)[0].strip()
                        parts = spec.split("-", 1)
                        try:
                            if parts[0]:
                                start_b = max(0, min(total_len - 1, int(parts[0])))
                            if len(parts) > 1 and parts[1]:
                                end_b = max(start_b, min(total_len - 1, int(parts[1])))
                            status = 206
                        except ValueError:
                            start_b = 0
                            end_b = total_len - 1
                    chunk = wav_data[start_b : end_b + 1]
                    self.send_response(status)
                    self.send_header("Content-Type", "audio/wav")
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(len(chunk)))
                    if status == 206:
                        self.send_header("Content-Range", f"bytes {start_b}-{end_b}/{total_len}")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    if send_body:
                        try:
                            self.wfile.write(chunk)
                        except (BrokenPipeError, ConnectionResetError, OSError):
                            pass

                def do_HEAD(self) -> None:
                    self._serve(send_body=False)

                def do_GET(self) -> None:
                    self._serve(send_body=True)

            srv = _ThreadedLocalHTTPServer(("127.0.0.1", 0), _Handler)
            self._server = srv
            self._port = int(srv.server_address[1])
            t = threading.Thread(target=srv.serve_forever, name="midio-sync-cal-http", daemon=True)
            self._thread = t
            t.start()
            return f"http://127.0.0.1:{self._port}/sync_chirp.wav"

    def stop(self) -> None:
        with self._lock:
            srv = self._server
            self._server = None
            self._port = 0
            t = self._thread
            self._thread = None
        if srv is not None:
            try:
                srv.shutdown()
                srv.server_close()
            except OSError:
                pass
        if t is not None and t.is_alive():
            t.join(timeout=1.0)
