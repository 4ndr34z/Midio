#!/usr/bin/env python3
"""Genererer en behagelig lokal vekketone (WAV) som fallback ved nettverksbrudd."""

from __future__ import annotations

import math
import struct
import wave
from pathlib import Path


def generate_fallback_alarm(target_path: Path) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    sample_rate = 44100
    duration_sec = 8.0
    total_samples = int(sample_rate * duration_sec)

    # Varm akkord-sekvens (Cmaj9 arpeggio med myk envelope)
    notes = [
        (0.0, 1.6, 523.25),   # C5
        (0.45, 1.8, 659.25),  # E5
        (0.90, 2.0, 783.99),  # G5
        (1.35, 2.4, 987.77),  # B5
        (1.80, 2.8, 1174.66), # D6
        (4.0, 1.6, 523.25),
        (4.45, 1.8, 659.25),
        (4.90, 2.0, 783.99),
        (5.35, 2.4, 987.77),
        (5.80, 2.1, 1046.50), # C6
    ]

    frames = bytearray()
    for i in range(total_samples):
        t = i / sample_rate
        sample = 0.0
        for start, length, freq in notes:
            if start <= t <= start + length:
                local_t = t - start
                attack = min(1.0, local_t / 0.04)
                decay = math.exp(-2.1 * local_t / length)
                tone = (
                    0.75 * math.sin(2.0 * math.pi * freq * local_t)
                    + 0.20 * math.sin(2.0 * math.pi * (freq * 2.0) * local_t)
                    + 0.05 * math.sin(2.0 * math.pi * (freq * 3.0) * local_t)
                )
                sample += 0.24 * attack * decay * tone

        clamped = max(-0.95, min(0.95, sample))
        pcm = int(clamped * 32767)
        frames.extend(struct.pack("<hh", pcm, pcm))

    with wave.open(str(target_path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))


if __name__ == "__main__":
    out = Path(__file__).resolve().parent / "fallback_alarm.wav"
    generate_fallback_alarm(out)
    print(f"Genererte lokal vekketone: {out}")
