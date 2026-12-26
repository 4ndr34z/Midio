"""10-bånds Grafisk/Parametrisk EQ per lydutgang + Automatisk Kvelds-Loudness (PipeWire Biquad + mpv-fallback)."""

from __future__ import annotations

import json
import logging
import math
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger("midio.eq")

EQ_BANDS_HZ: tuple[int, ...] = (31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)
EQ_BAND_LABELS: tuple[str, ...] = ("31", "62", "125", "250", "500", "1k", "2k", "4k", "8k", "16k")

# Forhåndsdefinerte 10-bånds kurver (dB) som også er 100 % kompatible med eksisterende set_dsp RPC-kall
PRESET_CURVES_DB: dict[str, tuple[float, ...]] = {
    "flat": (0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
    "warm": (3.0, 3.5, 2.2, 0.8, -0.4, -0.5, 0.2, 1.2, 2.0, 1.6),
    "voice": (-3.5, -2.5, -1.0, 0.5, 1.8, 3.4, 4.5, 3.2, 1.2, 0.0),
    "action": (5.2, 4.8, 2.6, -1.0, -0.8, 1.6, 2.8, 2.6, 1.8, 1.6),
    "night": (-2.0, 1.5, 2.2, 0.8, 0.5, 1.6, 2.4, 1.5, 1.0, 0.5),
    "bass": (5.0, 5.2, 3.4, 1.2, 0.0, -0.4, 0.0, 0.8, 1.4, 1.2),
}

PRESET_LABELS: dict[str, str] = {
    "flat": "Direkte (Pure Hi-Fi)",
    "warm": "Varm Stue",
    "voice": "Tale & Podkast",
    "action": "Actionlyd (Kino)",
    "night": "Nattmodus (Loudness)",
    "bass": "Ekstra Fylde",
    "custom": "Tilpasset 10-bånds EQ",
}

# ISO-226 inspirert relativ vekt per bånd når volumet skrus lavt ned om kvelden (< 46 %)
_LOUDNESS_WEIGHTS: tuple[float, ...] = (1.00, 0.86, 0.56, 0.22, 0.00, 0.00, 0.10, 0.26, 0.42, 0.48)
_SAFE_KEY_RE = re.compile(r"^[a-zA-Z0-9_:.-]{1,80}$")


def clamp_band_db(val: Any) -> float:
    try:
        f = float(val)
    except (TypeError, ValueError):
        return 0.0
    return round(max(-12.0, min(12.0, f)), 1)


def normalize_bands(raw: Any) -> list[float]:
    if not isinstance(raw, (list, tuple)):
        return [0.0] * 10
    out = [clamp_band_db(raw[i]) if i < len(raw) else 0.0 for i in range(10)]
    return out


def compute_loudness_offsets_db(volume_pct: int, enabled: bool) -> list[float]:
    """Beregner dynamisk lavvolum-kompensasjon (Fletcher-Munson) under 46 % volum."""
    if not enabled:
        return [0.0] * 10
    v = max(0, min(100, int(volume_pct)))
    if v >= 46:
        return [0.0] * 10
    # Myk kurve fra 0.0 ved 46 % opptil maks +5.5 dB dypbass / +2.6 dB diskant ved <= 10 %
    strength = min(1.0, max(0.0, (46.0 - float(v)) / 36.0))
    max_boost_db = 5.5 * (strength ** 1.15)
    return [round(w * max_boost_db, 2) for w in _LOUDNESS_WEIGHTS]


def compute_effective_bands_and_preamp(
    base_bands: list[float],
    volume_pct: int,
    loudness_enabled: bool,
) -> tuple[list[float], float]:
    """Returnerer (effektive 10 bånd i dB, anti-klipp preamp i dB <= 0.0).

    Tar hensyn til at nedstrøms sink-volum (< 100 %) allerede gir naturlig digitalt headroom,
    slik at vi ikke halverer TV/HDMI-lydnivået med unødvendig dobbel preamp-demping ved normalt lyttevolum.
    """
    loud = compute_loudness_offsets_db(volume_pct, loudness_enabled)
    eff = [round(max(-12.0, min(14.0, base_bands[i] + loud[i])), 2) for i in range(10)]
    peak_pos = max(0.0, max(eff))
    if peak_pos <= 0.4:
        return eff, 0.0
    v_clamped = max(1, min(100, int(volume_pct)))
    # Konservativt anslag på utgangens eksisterende volumdemping i dB (selv med (v/100)^1.5 HDMI-kurve)
    sink_atten_db = -30.0 * math.log10(v_clamped / 100.0) if v_clamped < 100 else 0.0
    needed_db = max(0.0, (peak_pos * 0.55) - sink_atten_db)
    preamp_db = -round(min(6.0, needed_db), 2) if needed_db > 0.15 else 0.0
    return eff, preamp_db


def build_mpv_lavfi_filter(
    base_bands: list[float],
    volume_pct: int = 55,
    loudness_enabled: bool = False,
    night_compressor: bool = False,
) -> str:
    """Bygger FFmpeg/mpv lavfi-streng for 10-bånds EQ + preamp + valgfri nattkompressor."""
    eff, preamp_db = compute_effective_bands_and_preamp(base_bands, volume_pct, loudness_enabled)
    parts: list[str] = []
    if abs(preamp_db) >= 0.15:
        parts.append(f"volume={preamp_db:.2f}dB")
    for freq, gain in zip(EQ_BANDS_HZ, eff):
        if abs(gain) >= 0.1:
            parts.append(f"equalizer=f={freq}:t=q:w=1.41:g={gain:.2f}")
    if night_compressor:
        parts.append("acompressor=threshold=-18dB:ratio=3.2:attack=15:release=250:makeup=2.5dB")
    if not parts:
        return ""
    return f"lavfi=[{','.join(parts)}]"


def build_pipewire_filter_chain_conf(
    node_name: str,
    node_desc: str,
    target_sink_name: str,
    eff_bands: list[float],
    preamp_db: float,
    *,
    crossover_role: str = "full",
    crossover_hz: int = 80,
    sub_level_db: float = 0.0,
    sub_phase_invert: bool = False,
) -> str:
    """Genererer PipeWire filter-chain konfig med innebygde C-biquads + valgfritt 24 dB/okt Linkwitz-Riley 2.1 delefilter."""
    safe_node = re.sub(r"[^a-zA-Z0-9_.-]", "_", node_name)
    safe_desc = node_desc.replace('"', "").replace("\n", " ").strip()[:64] or "Midio EQ"
    safe_target = target_sink_name.replace('"', "").replace("\n", "").strip()
    xo_freq = float(max(40, min(120, int(crossover_hz))))

    nodes_txt: list[str] = []
    links_txt: list[str] = []
    first_input = "eq_pre:In"

    if crossover_role == "main_hp":
        # Ekte 24 dB/okt Linkwitz-Riley (LR4) høypass = 2 kaskadekoblede 2.-ordens Butterworth (Q=0.7071)
        nodes_txt.append(
            f'{{ type = builtin name = xover_1 label = bq_highpass control = {{ "Freq" = {xo_freq:.1f} "Q" = 0.7071 }} }}'
        )
        nodes_txt.append(
            f'{{ type = builtin name = xover_2 label = bq_highpass control = {{ "Freq" = {xo_freq:.1f} "Q" = 0.7071 }} }}'
        )
        links_txt.append('{ output = "xover_1:Out" input = "xover_2:In" }')
        links_txt.append('{ output = "xover_2:Out" input = "eq_pre:In" }')
        first_input = "xover_1:In"
    elif crossover_role == "sub_lp":
        # Ekte 24 dB/okt Linkwitz-Riley (LR4) lavpass + 0°/180° fasevender + separat sub-nivå
        pol_sign = -1.0 if sub_phase_invert else 1.0
        lin_mult = pol_sign * (10.0 ** (max(-15.0, min(12.0, float(sub_level_db))) / 20.0))
        nodes_txt.append(
            f'{{ type = builtin name = sub_pol label = linear control = {{ "Mult" = {lin_mult:.5f} "Add" = 0.0 }} }}'
        )
        nodes_txt.append(
            f'{{ type = builtin name = xover_1 label = bq_lowpass control = {{ "Freq" = {xo_freq:.1f} "Q" = 0.7071 }} }}'
        )
        nodes_txt.append(
            f'{{ type = builtin name = xover_2 label = bq_lowpass control = {{ "Freq" = {xo_freq:.1f} "Q" = 0.7071 }} }}'
        )
        links_txt.append('{ output = "sub_pol:Out" input = "xover_1:In" }')
        links_txt.append('{ output = "xover_1:Out" input = "xover_2:In" }')
        links_txt.append('{ output = "xover_2:Out" input = "eq_pre:In" }')
        first_input = "sub_pol:In"

    nodes_txt.append(
        f'{{ type = builtin name = eq_pre label = bq_highshelf control = {{ "Freq" = 10.0 "Q" = 0.707 "Gain" = {preamp_db:.2f} }} }}'
    )
    prev_name = "eq_pre"

    for idx, (freq, gain) in enumerate(zip(EQ_BANDS_HZ, eff_bands)):
        b_name = f"eq_b{idx}"
        if idx == 0:
            label = "bq_lowshelf"
            q_val = 0.707
        elif idx == 9:
            label = "bq_highshelf"
            q_val = 0.707
        else:
            label = "bq_peaking"
            q_val = 1.414
        nodes_txt.append(
            f'{{ type = builtin name = {b_name} label = {label} control = {{ "Freq" = {float(freq):.1f} "Q" = {q_val:.3f} "Gain" = {gain:.2f} }} }}'
        )
        links_txt.append(f'{{ output = "{prev_name}:Out" input = "{b_name}:In" }}')
        prev_name = b_name

    nodes_joined = "\n                    ".join(nodes_txt)
    links_joined = "\n                    ".join(links_txt)
    return f"""context.properties = {{
    log.level = 0
}}
context.spa-libs = {{
    audio.convert.* = audioconvert/libspa-audioconvert
    support.*       = support/libspa-support
}}
context.modules = [
    {{ name = libpipewire-module-rt
        args = {{
            nice.level = -11
            rt.prio    = 88
        }}
        flags = [ ifexists nofail ]
    }}
    {{ name = libpipewire-module-protocol-native }}
    {{ name = libpipewire-module-client-node }}
    {{ name = libpipewire-module-adapter }}
    {{ name = libpipewire-module-filter-chain
        args = {{
            node.description = "{safe_desc}"
            media.name       = "{safe_desc}"
            filter.graph = {{
                nodes = [
                    {nodes_joined}
                ]
                links = [
                    {links_joined}
                ]
                inputs  = [ "{first_input}" ]
                outputs = [ "{prev_name}:Out" ]
            }}
            capture.props = {{
                node.name    = "{safe_node}"
                media.class  = Audio/Sink
                audio.channels = 2
                audio.position = [ FL FR ]
            }}
            playback.props = {{
                node.name    = "{safe_node}_out"
                node.passive = true
                audio.channels = 2
                audio.position = [ FL FR ]
                target.object = "{safe_target}"
            }}
        }}
    }}
]
"""


class EqualizerManager:
    """Administrerer 10-bånds EQ-kurver per lydutgang, auto-Loudness og sanntids PipeWire biquad-oppdatering."""

    def __init__(self, state_dir: Path, run_dir: Path, is_simulator: bool = False) -> None:
        self.state_dir = state_dir
        self.run_dir = run_dir
        self.is_simulator = is_simulator
        self.config_path = self.state_dir / "eq_profiles.json"
        self._lock = threading.RLock()

        self._loudness_enabled = False
        self._active_output_key = "default"
        self._profiles_by_output: dict[str, dict[str, Any]] = {
            "default": {
                "preset": "flat",
                "bands": [0.0] * 10,
                "custom_bands": [0.0] * 10,
            }
        }
        # Aktivt 2.1 Linkwitz-Riley 24 dB/okt Subwoofer-delefilter (PipeWire LR4)
        self._crossover: dict[str, Any] = {
            "enabled": False,
            "freq_hz": 80,
            "slope_db_oct": 24,
            "sub_sink_name": "",
            "sub_level_db": 0.0,
            "sub_phase_invert": False,
            "sub_delay_ms": 0,
            "highpass_mains": True,
        }
        # Kjørende PipeWire filter-chain prosesser per fysisk sink: slot_key -> (Popen, virt_sink_name, target_sink_name, crossover_role)
        self._pw_procs: dict[str, tuple[subprocess.Popen[bytes], str, str, str]] = {}
        self._pw_module_available = self._detect_pw_filter_module()
        self._load()

    @staticmethod
    def _detect_pw_filter_module() -> bool:
        if not shutil.which("pipewire") or not shutil.which("pw-cli"):
            return False
        for base in (
            Path("/usr/lib/aarch64-linux-gnu/pipewire-0.3"),
            Path("/usr/lib/x86_64-linux-gnu/pipewire-0.3"),
            Path("/usr/lib/arm-linux-gnueabihf/pipewire-0.3"),
            Path("/usr/lib64/pipewire-0.3"),
        ):
            if (base / "libpipewire-module-filter-chain.so").is_file():
                return True
        return False

    @property
    def pipewire_eq_available(self) -> bool:
        return bool(self._pw_module_available and not self.is_simulator)

    @staticmethod
    def sanitize_output_key(raw_key: str | None) -> str:
        cleaned = (raw_key or "default").strip()[:80]
        if not cleaned or not _SAFE_KEY_RE.match(cleaned):
            return "default"
        return cleaned

    def _load(self) -> None:
        if not self.config_path.is_file():
            return
        try:
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return
            with self._lock:
                self._loudness_enabled = bool(data.get("loudness_enabled", False))
                raw_map = data.get("outputs")
                if isinstance(raw_map, dict):
                    for k, entry in raw_map.items():
                        sk = self.sanitize_output_key(k)
                        if not isinstance(entry, dict):
                            continue
                        preset = str(entry.get("preset") or "flat").strip().lower()
                        if preset not in PRESET_LABELS:
                            preset = "flat"
                        custom_b = normalize_bands(entry.get("custom_bands") or entry.get("bands"))
                        bands = list(PRESET_CURVES_DB[preset]) if preset in PRESET_CURVES_DB else list(custom_b)
                        self._profiles_by_output[sk] = {
                            "preset": preset,
                            "bands": bands,
                            "custom_bands": custom_b,
                        }
                raw_xo = data.get("crossover")
                if isinstance(raw_xo, dict):
                    self._apply_crossover_dict_locked(raw_xo)
        except (OSError, ValueError) as exc:
            logger.warning("Kunne ikke lese eq_profiles.json: %s", exc)

    def _apply_crossover_dict_locked(self, raw: dict[str, Any]) -> None:
        if "enabled" in raw and raw["enabled"] is not None:
            self._crossover["enabled"] = bool(raw["enabled"])
        if "freq_hz" in raw and raw["freq_hz"] is not None:
            try:
                self._crossover["freq_hz"] = max(40, min(120, int(round(float(raw["freq_hz"])))))
            except (TypeError, ValueError):
                pass
        if "sub_sink_name" in raw and raw["sub_sink_name"] is not None:
            s_name = re.sub(r'["\r\n]', "", str(raw["sub_sink_name"]).strip())[:120]
            self._crossover["sub_sink_name"] = s_name
        if "sub_level_db" in raw and raw["sub_level_db"] is not None:
            try:
                self._crossover["sub_level_db"] = round(max(-15.0, min(12.0, float(raw["sub_level_db"]))), 1)
            except (TypeError, ValueError):
                pass
        if "sub_phase_invert" in raw and raw["sub_phase_invert"] is not None:
            self._crossover["sub_phase_invert"] = bool(raw["sub_phase_invert"])
        if "sub_delay_ms" in raw and raw["sub_delay_ms"] is not None:
            try:
                self._crossover["sub_delay_ms"] = max(0, min(50, int(round(float(raw["sub_delay_ms"])))))
            except (TypeError, ValueError):
                pass
        if "highpass_mains" in raw and raw["highpass_mains"] is not None:
            self._crossover["highpass_mains"] = bool(raw["highpass_mains"])

    def get_crossover_config(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._crossover)

    def set_crossover_config(self, raw: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._apply_crossover_dict_locked(raw)
            self._ensure_entry_locked("subwoofer")
            self._save_locked()
            return dict(self._crossover)

    def _save_locked(self) -> None:
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            payload = {
                "loudness_enabled": self._loudness_enabled,
                "outputs": self._profiles_by_output,
                "crossover": self._crossover,
            }
            tmp = self.config_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.chmod(tmp, 0o600)
            tmp.replace(self.config_path)
        except OSError as exc:
            logger.warning("Kunne ikke lagre eq_profiles.json: %s", exc)

    def _ensure_entry_locked(self, output_key: str) -> dict[str, Any]:
        sk = self.sanitize_output_key(output_key)
        if sk not in self._profiles_by_output:
            base = self._profiles_by_output.get("default") or {
                "preset": "flat",
                "bands": [0.0] * 10,
                "custom_bands": [0.0] * 10,
            }
            self._profiles_by_output[sk] = {
                "preset": str(base["preset"]),
                "bands": list(base["bands"]),
                "custom_bands": list(base["custom_bands"]),
            }
        return self._profiles_by_output[sk]

    def set_active_output_key(self, output_key: str) -> None:
        with self._lock:
            self._active_output_key = self.sanitize_output_key(output_key)
            self._ensure_entry_locked(self._active_output_key)

    def set_preset(self, preset: str, output_key: str | None = None) -> bool:
        p = (preset or "").strip().lower()
        if p not in PRESET_LABELS:
            return False
        with self._lock:
            sk = self.sanitize_output_key(output_key or self._active_output_key)
            entry = self._ensure_entry_locked(sk)
            entry["preset"] = p
            if p in PRESET_CURVES_DB:
                entry["bands"] = list(PRESET_CURVES_DB[p])
            else:
                entry["bands"] = list(entry["custom_bands"])
            if sk != "default" and output_key is None:
                # Hold også default synkronisert ved globalt set_dsp-kall (f.eks. fra hurtigknapper / MDM)
                def_entry = self._ensure_entry_locked("default")
                def_entry["preset"] = p
                def_entry["bands"] = list(entry["bands"])
            self._save_locked()
        return True

    def set_eq_config(
        self,
        *,
        output_key: str | None = None,
        bands: list[Any] | None = None,
        preset: str | None = None,
        loudness_enabled: bool | None = None,
        reset: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            sk = self.sanitize_output_key(output_key or self._active_output_key)
            entry = self._ensure_entry_locked(sk)

            if loudness_enabled is not None:
                self._loudness_enabled = bool(loudness_enabled)

            if reset:
                entry["preset"] = "flat"
                entry["bands"] = [0.0] * 10
                entry["custom_bands"] = [0.0] * 10
            elif bands is not None:
                norm = normalize_bands(bands)
                entry["bands"] = norm
                entry["custom_bands"] = list(norm)
                # Sjekk om kurven er helt flat
                entry["preset"] = "flat" if all(abs(x) < 0.05 for x in norm) else "custom"
            elif preset is not None and str(preset).strip().lower() in PRESET_LABELS:
                p = str(preset).strip().lower()
                entry["preset"] = p
                if p in PRESET_CURVES_DB:
                    entry["bands"] = list(PRESET_CURVES_DB[p])
                else:
                    entry["bands"] = list(entry["custom_bands"])

            self._save_locked()
            return self.get_status(output_key=sk)

    def get_curve_for_output(self, output_key: str | None = None) -> tuple[str, list[float], bool]:
        with self._lock:
            sk = self.sanitize_output_key(output_key or self._active_output_key)
            entry = self._profiles_by_output.get(sk) or self._ensure_entry_locked("default")
            return str(entry["preset"]), list(entry["bands"]), bool(self._loudness_enabled)

    def build_mpv_filter_for_output(self, output_key: str | None, volume_pct: int) -> str:
        preset, bands, loud_en = self.get_curve_for_output(output_key)
        return build_mpv_lavfi_filter(
            bands,
            volume_pct=volume_pct,
            loudness_enabled=loud_en,
            night_compressor=(preset == "night"),
        )

    def is_output_processing_active(self, output_key: str, volume_pct: int) -> bool:
        preset, bands, loud_en = self.get_curve_for_output(output_key)
        if preset != "flat" or any(abs(b) >= 0.1 for b in bands):
            return True
        if loud_en and int(volume_pct) < 46:
            return True
        return False

    def stop_all_pipewire_filters(self) -> None:
        with self._lock:
            procs = list(self._pw_procs.values())
            self._pw_procs.clear()
        for proc, _virt, _dst, _role in procs:
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=0.5)
                except (OSError, subprocess.SubprocessError):
                    try:
                        proc.kill()
                    except OSError:
                        pass

    def has_active_pipewire_filters(self) -> bool:
        with self._lock:
            return any(proc.poll() is None for proc, _v, _t, _r in self._pw_procs.values())

    def prune_unused_pipewire_slots(self, active_slots: set[str]) -> None:
        safe_keep = {re.sub(r"[^a-z0-9_]", "_", s.lower())[:24] or "main" for s in active_slots}
        to_stop: list[subprocess.Popen[bytes]] = []
        with self._lock:
            for slot_key in list(self._pw_procs.keys()):
                if slot_key not in safe_keep:
                    proc, _v, _t, _r = self._pw_procs.pop(slot_key)
                    to_stop.append(proc)
        for proc in to_stop:
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=0.4)
                except (OSError, subprocess.SubprocessError):
                    try:
                        proc.kill()
                    except OSError:
                        pass

    def ensure_pipewire_eq_sink(
        self,
        slot_id: str,
        output_key: str,
        target_sink_name: str,
        volume_pct: int,
        available_sink_names: set[str] | None = None,
        crossover_role: str = "full",
    ) -> str:
        """Oppretter (eller oppdaterer sømløst) en PipeWire biquad-sink (+ 2.1 LR4 delefilter) foran target_sink_name."""
        if not self.pipewire_eq_available:
            return target_sink_name

        role = crossover_role if crossover_role in {"full", "main_hp", "sub_lp"} else "full"
        safe_slot = re.sub(r"[^a-z0-9_]", "_", slot_id.lower())[:24] or "main"
        virt_sink = f"midio_eq_{safe_slot}"
        _preset, base_bands, loud_en = self.get_curve_for_output(output_key)
        eff_bands, preamp_db = compute_effective_bands_and_preamp(base_bands, volume_pct, loud_en)

        with self._lock:
            xo_cfg = dict(self._crossover)
            existing = self._pw_procs.get(safe_slot)
            if existing is not None:
                proc, prev_virt, prev_target, prev_role = existing
                if proc.poll() is None and prev_target == target_sink_name and prev_role == role:
                    self._apply_live_pw_params(prev_virt, eff_bands, preamp_db, role=role, xo_cfg=xo_cfg)
                    return prev_virt
                # Mål-sink, delefilter-rolle endret eller prosess døde -> avslutt gammel
                if proc.poll() is None:
                    try:
                        proc.terminate()
                        proc.wait(timeout=0.4)
                    except (OSError, subprocess.SubprocessError):
                        try:
                            proc.kill()
                        except OSError:
                            pass
                self._pw_procs.pop(safe_slot, None)

            try:
                self.run_dir.mkdir(parents=True, exist_ok=True)
                conf_path = self.run_dir / f"pw-eq-{safe_slot}.conf"
                conf_text = build_pipewire_filter_chain_conf(
                    node_name=virt_sink,
                    node_desc=f"Midio 10-Band EQ ({safe_slot})",
                    target_sink_name=target_sink_name,
                    eff_bands=eff_bands,
                    preamp_db=preamp_db,
                    crossover_role=role,
                    crossover_hz=int(xo_cfg["freq_hz"]),
                    sub_level_db=float(xo_cfg["sub_level_db"]),
                    sub_phase_invert=bool(xo_cfg["sub_phase_invert"]),
                )
                conf_path.write_text(conf_text, encoding="utf-8")
                proc = subprocess.Popen(
                    ["pipewire", "-c", str(conf_path)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                self._pw_procs[safe_slot] = (proc, virt_sink, target_sink_name, role)
            except OSError as exc:
                logger.warning("Kunne ikke starte PipeWire filter-chain for %s: %s", target_sink_name, exc)
                return target_sink_name

        # Vent kort (opptil ~350 ms) på at PipeWire registrerer den nye virtuelle EQ-sinken
        if available_sink_names is None or virt_sink not in available_sink_names:
            import time

            for _ in range(7):
                time.sleep(0.05)
                if proc.poll() is not None:
                    return target_sink_name
                if self._pw_node_exists(virt_sink):
                    return virt_sink
        return virt_sink if proc.poll() is None else target_sink_name

    def is_loudness_enabled(self) -> bool:
        with self._lock:
            return bool(self._loudness_enabled)

    @staticmethod
    def _pw_node_exists(node_name: str) -> bool:
        try:
            res = subprocess.run(
                ["pw-cli", "info", node_name],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=0.8,
                check=False,
            )
            return res.returncode == 0 and "id:" in (res.stdout or "")
        except (OSError, subprocess.SubprocessError):
            return False

    def _apply_live_pw_params(
        self,
        virt_sink_name: str,
        eff_bands: list[float],
        preamp_db: float,
        *,
        role: str = "full",
        xo_cfg: dict[str, Any] | None = None,
    ) -> bool:
        """Oppdaterer biquad-forsterkning og 2.1 LR4 delefilter-parametere klikkfritt i sanntid via pw-cli."""
        if not shutil.which("pw-cli"):
            return False
        param_pairs: list[str] = []
        if xo_cfg and role in {"main_hp", "sub_lp"}:
            xo_freq = float(max(40, min(120, int(xo_cfg.get("freq_hz", 80)))))
            param_pairs.append(f'"xover_1:Freq" {xo_freq:.1f}')
            param_pairs.append(f'"xover_2:Freq" {xo_freq:.1f}')
            if role == "sub_lp":
                pol_sign = -1.0 if xo_cfg.get("sub_phase_invert") else 1.0
                lin_mult = pol_sign * (10.0 ** (max(-15.0, min(12.0, float(xo_cfg.get("sub_level_db", 0.0)))) / 20.0))
                param_pairs.append(f'"sub_pol:Mult" {lin_mult:.5f}')
        param_pairs.append(f'"eq_pre:Gain" {preamp_db:.2f}')
        for idx, gain in enumerate(eff_bands):
            param_pairs.append(f'"eq_b{idx}:Gain" {gain:.2f}')
        props_arg = "{ params = [ " + " ".join(param_pairs) + " ] }"
        try:
            res = subprocess.run(
                ["pw-cli", "set-param", virt_sink_name, "Props", props_arg],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=0.6,
                check=False,
            )
            return res.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def refresh_live_filters(self, volume_pct: int, slot_to_output_key: dict[str, str] | None = None) -> None:
        """Kalles når EQ-slidere, 2.1 delefilter eller mastervolum (Loudness) endres under aktiv avspilling."""
        with self._lock:
            active_slots = list(self._pw_procs.items())
            xo_cfg = dict(self._crossover)
        for slot_id, (proc, virt_sink, _target, role) in active_slots:
            if proc.poll() is not None:
                continue
            out_key = (slot_to_output_key or {}).get(slot_id) or ("subwoofer" if role == "sub_lp" else self._active_output_key)
            _preset, base_bands, loud_en = self.get_curve_for_output(out_key)
            eff_bands, preamp_db = compute_effective_bands_and_preamp(base_bands, volume_pct, loud_en)
            self._apply_live_pw_params(virt_sink, eff_bands, preamp_db, role=role, xo_cfg=xo_cfg)

    def export_all(self) -> dict[str, Any]:
        with self._lock:
            return {
                "loudness_enabled": self._loudness_enabled,
                "outputs": json.loads(json.dumps(self._profiles_by_output)),
                "crossover": dict(self._crossover),
            }

    def import_all(self, data: dict[str, Any]) -> None:
        if not isinstance(data, dict):
            return
        with self._lock:
            if "loudness_enabled" in data:
                self._loudness_enabled = bool(data.get("loudness_enabled"))
            raw_out = data.get("outputs")
            if isinstance(raw_out, dict):
                for k, entry in raw_out.items():
                    sk = self.sanitize_output_key(k)
                    if not isinstance(entry, dict):
                        continue
                    preset = str(entry.get("preset") or "flat").strip().lower()
                    if preset not in PRESET_LABELS:
                        preset = "flat"
                    custom_b = normalize_bands(entry.get("custom_bands") or entry.get("bands"))
                    bands = list(PRESET_CURVES_DB[preset]) if preset in PRESET_CURVES_DB else list(custom_b)
                    self._profiles_by_output[sk] = {
                        "preset": preset,
                        "bands": bands,
                        "custom_bands": custom_b,
                    }
            if isinstance(data.get("crossover"), dict):
                self._apply_crossover_dict_locked(data["crossover"])
            self._save_locked()

    def get_status(
        self,
        output_key: str | None = None,
        volume_pct: int = 55,
        known_outputs: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            sk = self.sanitize_output_key(output_key or self._active_output_key)
            entry = self._ensure_entry_locked(sk)
            preset = str(entry["preset"])
            base_bands = list(entry["bands"])
            loud_en = bool(self._loudness_enabled)
            eff_bands, preamp_db = compute_effective_bands_and_preamp(base_bands, volume_pct, loud_en)
            loud_offsets = compute_loudness_offsets_db(volume_pct, loud_en)
            saved_keys = sorted(self._profiles_by_output.keys())
            xo_cfg = dict(self._crossover)

        out_list = list(known_outputs or [])
        if xo_cfg.get("enabled") and not any(o.get("key") == "subwoofer" for o in out_list):
            out_list.append({"key": "subwoofer", "label": "Subwoofer (2.1 Lavpass + TrueRoom)", "active": sk == "subwoofer"})

        return {
            "profile": preset,
            "active": preset,
            "output_key": sk,
            "bands_hz": list(EQ_BANDS_HZ),
            "band_labels": list(EQ_BAND_LABELS),
            "bands_db": base_bands,
            "effective_bands_db": eff_bands,
            "loudness_enabled": loud_en,
            "loudness_active_now": bool(loud_en and int(volume_pct) < 46),
            "loudness_offsets_db": loud_offsets,
            "preamp_db": preamp_db,
            "crossover": xo_cfg,
            "engine": "pipewire_biquad" if self.pipewire_eq_available else "mpv_lavfi",
            "saved_output_keys": saved_keys,
            "known_outputs": out_list,
            "profiles": [
                {"id": k, "label": v}
                for k, v in PRESET_LABELS.items()
                if k != "custom" or preset == "custom"
            ],
        }
