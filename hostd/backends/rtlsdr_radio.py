"""DAB+ / FM Offline-beredskap via USB RTL-SDR-antenne (RTL2832U -> rtl_fm & welle-cli)."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

logger = logging.getLogger("midio.rtlsdr")

# Prioriterte norske og nordiske Band III DAB+-blokker (Riks, NRK Region 1–8 og Lokal-DAB)
PRIORITY_DAB_BLOCKS: tuple[str, ...] = (
    "12D", "13F", "13B", "13A", "12C", "12B", "12A",
    "11D", "11C", "11B", "11A", "10D", "10C", "10B", "10A",
    "9D", "9C", "9B", "9A", "8D", "8C", "8B", "8A",
    "7D", "7C", "7B", "7A", "6D", "6A", "5D", "5C", "5B", "5A",
)
_BLOCK_RE = re.compile(r"^(?:[5-9]|1[0-3])[A-F]$")
_RTL_USB_PRODUCTS = {("0bda", "2838"), ("0bda", "2832"), ("0bda", "2837")}


class RtlSdrRadioController:
    """Styrer luftbåren offline DAB+ (welle-cli) og FM (rtl_fm) + automatisk nød-fallback ved nettbortfall."""

    def __init__(
        self,
        *,
        run_dir: Path,
        state_dir: Path,
        is_simulator: bool = False,
        welle_port: int = 7979,
    ) -> None:
        self.run_dir = run_dir
        self.state_dir = state_dir
        self.is_simulator = is_simulator
        self.welle_port = welle_port

        self.config_path = self.state_dir / "rtlsdr_config.json"
        self._lock = threading.Lock()
        self._fm_proc: subprocess.Popen[bytes] | None = None
        self._fm_sink_proc: subprocess.Popen[bytes] | None = None
        self._welle_proc: subprocess.Popen[bytes] | None = None
        self._active_welle_block = ""
        self._active_mode = "idle"  # idle | fm | dab
        self._active_fm_mhz = 0.0
        self._active_dab_sid = ""
        self._active_label = ""
        self._scanning = False
        self._scan_progress = ""

        self._cfg: dict[str, Any] = {
            "auto_fallback_enabled": True,
            "fallback_mode": "dab",  # dab | fm
            "fallback_dab_block": "12D",
            "fallback_dab_sid": "",
            "fallback_dab_label": "NRK P1",
            "fallback_fm_mhz": 91.8,
            "gain_db": "auto",
            "fm_presets": [
                {"label": "FM Beredskap / Lokal 1", "mhz": 91.8},
                {"label": "FM Lokalradio 2", "mhz": 96.2},
                {"label": "FM Lokalradio 3", "mhz": 101.5},
            ],
            "dab_channels": [],
        }
        self._load_config()

    def _load_config(self) -> None:
        if not self.config_path.is_file():
            return
        try:
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._cfg["auto_fallback_enabled"] = bool(data.get("auto_fallback_enabled", True))
                fb_mode = str(data.get("fallback_mode") or "dab").strip().lower()
                if fb_mode in {"dab", "fm"}:
                    self._cfg["fallback_mode"] = fb_mode
                blk = str(data.get("fallback_dab_block") or "12D").strip().upper()
                if _BLOCK_RE.match(blk):
                    self._cfg["fallback_dab_block"] = blk
                self._cfg["fallback_dab_sid"] = str(data.get("fallback_dab_sid") or "").strip()[:24]
                self._cfg["fallback_dab_label"] = str(data.get("fallback_dab_label") or "NRK P1").strip()[:64]
                try:
                    self._cfg["fallback_fm_mhz"] = round(max(87.5, min(108.0, float(data.get("fallback_fm_mhz", 91.8)))), 1)
                except (TypeError, ValueError):
                    pass
                if isinstance(data.get("fm_presets"), list):
                    clean_p = []
                    for item in data["fm_presets"][:12]:
                        if isinstance(item, dict):
                            try:
                                m = round(max(87.5, min(108.0, float(item.get("mhz", 91.8)))), 1)
                                clean_p.append({"label": str(item.get("label") or f"FM {m}")[:48], "mhz": m})
                            except (TypeError, ValueError):
                                continue
                    if clean_p:
                        self._cfg["fm_presets"] = clean_p
                if isinstance(data.get("dab_channels"), list):
                    self._cfg["dab_channels"] = [c for c in data["dab_channels"][:80] if isinstance(c, dict)]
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
            logger.warning("Kunne ikke lagre rtlsdr_config.json: %s", exc)

    def detect_dongle(self) -> dict[str, Any]:
        """Oppdager tilkoblet RTL2832U USB SDR-antenne via sysfs uten å forstyrre aktiv mottaker."""
        if self.is_simulator:
            return {"present": True, "name": "Realtek RTL2832U DAB+/FM SDR (Simulator)"}
        sys_usb = Path("/sys/bus/usb/devices")
        if sys_usb.is_dir():
            for d in sys_usb.iterdir():
                vid_p = d / "idVendor"
                pid_p = d / "idProduct"
                if not vid_p.is_file() or not pid_p.is_file():
                    continue
                try:
                    vid = vid_p.read_text(encoding="utf-8").strip().lower()
                    pid = pid_p.read_text(encoding="utf-8").strip().lower()
                    if (vid, pid) in _RTL_USB_PRODUCTS:
                        prod_p = d / "product"
                        prod_name = prod_p.read_text(encoding="utf-8").strip() if prod_p.is_file() else "RTL2832U SDR"
                        return {"present": True, "name": prod_name[:80] or "RTL2832U DAB+/FM SDR"}
                except OSError:
                    continue
        return {"present": False, "name": ""}

    def configure(self, raw: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if "auto_fallback_enabled" in raw and raw["auto_fallback_enabled"] is not None:
                self._cfg["auto_fallback_enabled"] = bool(raw["auto_fallback_enabled"])
            if "fallback_mode" in raw:
                fb_mode = str(raw.get("fallback_mode") or "dab").strip().lower()
                if fb_mode in {"dab", "fm"}:
                    self._cfg["fallback_mode"] = fb_mode
            if "fallback_dab_block" in raw:
                blk = str(raw.get("fallback_dab_block") or "").strip().upper()
                if _BLOCK_RE.match(blk):
                    self._cfg["fallback_dab_block"] = blk
            if "fallback_dab_sid" in raw and raw["fallback_dab_sid"] is not None:
                self._cfg["fallback_dab_sid"] = re.sub(r"[^0-9a-fA-Fx]", "", str(raw["fallback_dab_sid"]))[:20]
            if "fallback_dab_label" in raw and raw["fallback_dab_label"] is not None:
                self._cfg["fallback_dab_label"] = str(raw["fallback_dab_label"]).strip()[:64] or "NRK P1"
            if "fallback_fm_mhz" in raw and raw["fallback_fm_mhz"] is not None:
                try:
                    self._cfg["fallback_fm_mhz"] = round(max(87.5, min(108.0, float(raw["fallback_fm_mhz"]))), 1)
                except (TypeError, ValueError):
                    pass
            if isinstance(raw.get("fm_presets"), list):
                clean_p = []
                for item in raw["fm_presets"][:12]:
                    if isinstance(item, dict):
                        try:
                            m = round(max(87.5, min(108.0, float(item.get("mhz", 91.8)))), 1)
                            clean_p.append({"label": str(item.get("label") or f"FM {m}")[:48], "mhz": m})
                        except (TypeError, ValueError):
                            continue
                if clean_p:
                    self._cfg["fm_presets"] = clean_p
            self._save_config_locked()
        return self.status()

    def status(self) -> dict[str, Any]:
        dongle = self.detect_dongle()
        with self._lock:
            return {
                "dongle_present": dongle["present"],
                "dongle_name": dongle["name"],
                "active_mode": self._active_mode,
                "active_fm_mhz": self._active_fm_mhz,
                "active_dab_block": self._active_welle_block,
                "active_dab_sid": self._active_dab_sid,
                "active_label": self._active_label,
                "scanning": self._scanning,
                "scan_progress": self._scan_progress,
                "config": json.loads(json.dumps(self._cfg)),
                "tools": {
                    "rtl_fm": bool(shutil.which("rtl_fm") or self.is_simulator),
                    "welle_cli": bool(shutil.which("welle-cli") or self.is_simulator),
                },
            }

    def is_emergency_ready(self) -> bool:
        dongle = self.detect_dongle()
        with self._lock:
            en = bool(self._cfg["auto_fallback_enabled"])
        return bool(en and dongle["present"])

    def stop(self) -> None:
        with self._lock:
            procs = [self._fm_proc, self._fm_sink_proc, self._welle_proc]
            self._fm_proc = None
            self._fm_sink_proc = None
            self._welle_proc = None
            self._active_welle_block = ""
            self._active_mode = "idle"
            self._active_fm_mhz = 0.0
            self._active_dab_sid = ""
            self._active_label = ""
        for p in procs:
            if p is not None and p.poll() is None:
                try:
                    p.terminate()
                    p.wait(timeout=1.0)
                except (OSError, subprocess.SubprocessError):
                    try:
                        p.kill()
                    except OSError:
                        pass

    def start_fm(self, mhz: float, label: str = "") -> tuple[bool, str]:
        """Starter bredbånds FM-mottak (50µs europeisk de-emphasis) direkte inn i midio_input_bus."""
        freq = round(max(87.5, min(108.0, float(mhz))), 1)
        self.stop()
        dongle = self.detect_dongle()
        if not dongle["present"]:
            return False, "Ingen USB RTL-SDR-antenne er koblet til Raspberry Pi-en."

        disp = (label or f"FM {freq:.1f} MHz").strip()[:64]
        if self.is_simulator:
            with self._lock:
                self._active_mode = "fm"
                self._active_fm_mhz = freq
                self._active_label = disp
            return True, disp

        rtl_fm = shutil.which("rtl_fm")
        pw_cat = shutil.which("pw-cat") or shutil.which("pw-play")
        ffmpeg = shutil.which("ffmpeg")
        if not rtl_fm or (not pw_cat and not ffmpeg):
            return False, "Mangler rtl_fm eller PipeWire pw-cat på verten."

        try:
            p_fm = subprocess.Popen(
                [rtl_fm, "-M", "wbfm", "-f", f"{freq}M", "-s", "200000", "-r", "48000", "-E", "deemp"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            if pw_cat and pw_cat.endswith("pw-cat"):
                sink_cmd = [
                    pw_cat,
                    "-p",
                    "--target",
                    "midio_input_bus",
                    "--rate",
                    "48000",
                    "--channels",
                    "1",
                    "--format",
                    "s16",
                    "-",
                ]
            else:
                sink_cmd = [
                    ffmpeg or "ffmpeg",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-f",
                    "s16le",
                    "-ar",
                    "48000",
                    "-ac",
                    "1",
                    "-i",
                    "pipe:0",
                    "-f",
                    "pulse",
                    "midio_input_bus",
                ]
            p_sink = subprocess.Popen(
                sink_cmd,
                stdin=p_fm.stdout,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if p_fm.stdout:
                p_fm.stdout.close()
            time.sleep(0.35)
            if p_fm.poll() is not None:
                p_sink.terminate()
                return False, "RTL-SDR FM-tuner kunne ikke åpnes (sjekk antenne og USB-tilkobling)."
            with self._lock:
                self._fm_proc = p_fm
                self._fm_sink_proc = p_sink
                self._active_mode = "fm"
                self._active_fm_mhz = freq
                self._active_label = disp
            return True, disp
        except OSError as exc:
            return False, f"Kunne ikke starte FM-mottaker: {exc}"

    def _fetch_welle_mux(self) -> dict[str, Any] | None:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.welle_port}/mux.json", timeout=2.0) as resp:
                return json.loads(resp.read(300_000).decode("utf-8", errors="replace"))
        except Exception:
            return None

    def start_dab_stream(self, block: str, sid: str = "", label: str = "") -> tuple[bool, str, str]:
        """Starter welle-cli på valgt DAB+-blokk og returnerer (ok, lokal_mp3_url, visningsnavn)."""
        blk = (block or "12D").strip().upper()
        if not _BLOCK_RE.match(blk):
            return False, "", "Ugyldig DAB+-blokk."
        dongle = self.detect_dongle()
        if not dongle["present"]:
            return False, "", "Ingen USB RTL-SDR-antenne er koblet til Raspberry Pi-en."

        if self.is_simulator:
            self.stop()
            chosen_label = (label or "NRK P1 (DAB+ Offline)").strip()[:64]
            with self._lock:
                self._active_mode = "dab"
                self._active_welle_block = blk
                self._active_dab_sid = sid or "0xf201"
                self._active_label = chosen_label
            return True, f"http://127.0.0.1:{self.welle_port}/mp3/{sid or '0xf201'}", chosen_label

        welle = shutil.which("welle-cli")
        if not welle:
            return False, "", "welle-cli (DAB+-dekoder) er ikke installert ennå."

        need_spawn = False
        with self._lock:
            if self._active_mode != "dab" or self._active_welle_block != blk or self._welle_proc is None or self._welle_proc.poll() is not None:
                need_spawn = True

        if need_spawn:
            self.stop()
            try:
                proc = subprocess.Popen(
                    [welle, "-c", blk, "-w", str(self.welle_port)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except OSError as exc:
                return False, "", f"Kunne ikke starte DAB+-mottaker: {exc}"
            with self._lock:
                self._welle_proc = proc
                self._active_welle_block = blk
                self._active_mode = "dab"

        # Vent opptil 6.5 sek på FIC/ensemble-lås i welle-cli
        mux: dict[str, Any] | None = None
        deadline = time.time() + 6.5
        while time.time() < deadline:
            mux = self._fetch_welle_mux()
            services = (mux or {}).get("services") if isinstance(mux, dict) else None
            if isinstance(services, list) and len(services) > 0:
                break
            time.sleep(0.45)

        services = (mux or {}).get("services") if isinstance(mux, dict) else []
        if not isinstance(services, list) or not services:
            return False, "", f"Fant ingen DAB+-sendinger på blokk {blk} (sjekk antenne eller skann kanaler)."

        target_srv: dict[str, Any] | None = None
        want_sid = (sid or "").strip().lower()
        want_lbl = (label or "").strip().lower()
        for srv in services:
            if not isinstance(srv, dict):
                continue
            s_sid = str(srv.get("sid") or "").strip().lower()
            s_lbl = str((srv.get("label") or {}).get("label") if isinstance(srv.get("label"), dict) else srv.get("label") or "").strip()
            if want_sid and s_sid == want_sid:
                target_srv = srv
                break
            if want_lbl and s_lbl.lower() == want_lbl:
                target_srv = srv
                break
        if target_srv is None and want_lbl:
            for srv in services:
                s_lbl = str((srv.get("label") or {}).get("label") if isinstance(srv.get("label"), dict) else srv.get("label") or "").strip()
                if want_lbl in s_lbl.lower():
                    target_srv = srv
                    break
        if target_srv is None:
            target_srv = services[0]

        resolved_sid = str(target_srv.get("sid") or "").strip()
        raw_lbl = target_srv.get("label")
        resolved_lbl = str(raw_lbl.get("label") if isinstance(raw_lbl, dict) else raw_lbl or label or f"DAB+ {blk}").strip()[:64]
        url_path = str(target_srv.get("url_mp3") or f"/mp3/{resolved_sid}").strip()
        if not url_path.startswith("/"):
            url_path = "/" + url_path
        stream_url = f"http://127.0.0.1:{self.welle_port}{url_path}"

        with self._lock:
            self._active_dab_sid = resolved_sid
            self._active_label = resolved_lbl
        return True, stream_url, resolved_lbl

    def get_live_dab_dls(self) -> str:
        """Leser sanntids DLS-programtekst (Dynamic Label Segment) fra aktiv DAB+-kanal."""
        with self._lock:
            if self._active_mode != "dab" or not self._active_dab_sid or self.is_simulator:
                return ""
            want_sid = self._active_dab_sid.lower()
        mux = self._fetch_welle_mux()
        for srv in (mux or {}).get("services") or []:
            if isinstance(srv, dict) and str(srv.get("sid") or "").strip().lower() == want_sid:
                dls = srv.get("dls")
                if isinstance(dls, dict):
                    return str(dls.get("label") or "").strip()[:160]
                if isinstance(dls, str):
                    return dls.strip()[:160]
        return ""

    def scan_dab_channels(self, blocks: list[str] | None = None) -> dict[str, Any]:
        """Skanner norske/nordiske Band III DAB+-blokker og lagrer alle funnede kanaler."""
        with self._lock:
            if self._scanning:
                return self.status()
            self._scanning = True
            self._scan_progress = "Starter DAB+-skanning..."

        if self.is_simulator:
            sim_channels = [
                {"block": "12D", "sid": "0xf201", "label": "NRK P1", "ensemble": "NRK Reg3"},
                {"block": "12D", "sid": "0xf202", "label": "NRK P2", "ensemble": "NRK Reg3"},
                {"block": "12D", "sid": "0xf203", "label": "NRK P3", "ensemble": "NRK Reg3"},
                {"block": "12D", "sid": "0xf208", "label": "NRK Alltid Nyheter", "ensemble": "NRK Reg3"},
                {"block": "13F", "sid": "0xf214", "label": "P4 Lyden av Norge", "ensemble": "Riks"},
            ]
            with self._lock:
                self._cfg["dab_channels"] = sim_channels
                self._scanning = False
                self._scan_progress = f"Fant {len(sim_channels)} DAB+-kanaler"
                self._save_config_locked()
            return self.status()

        scan_blocks = [b.strip().upper() for b in (blocks or list(PRIORITY_DAB_BLOCKS[:10])) if _BLOCK_RE.match(b.strip().upper())]
        threading.Thread(target=self._scan_worker, args=(scan_blocks,), name="midio-dab-scan", daemon=True).start()
        return self.status()

    def _scan_worker(self, blocks: list[str]) -> None:
        welle = shutil.which("welle-cli")
        found: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        try:
            self.stop()
            if not welle:
                with self._lock:
                    self._scan_progress = "welle-cli er ikke installert."
                return

            for idx, blk in enumerate(blocks, start=1):
                with self._lock:
                    self._scan_progress = f"Skanner blokk {blk} ({idx}/{len(blocks)})..."
                proc: subprocess.Popen[bytes] | None = None
                try:
                    proc = subprocess.Popen(
                        [welle, "-c", blk, "-w", str(self.welle_port)],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    time.sleep(3.8)
                    mux = self._fetch_welle_mux() or {}
                    ens_raw = (mux.get("ensemble") or {}).get("label")
                    ens_name = str(ens_raw.get("label") if isinstance(ens_raw, dict) else ens_raw or blk).strip()[:48]
                    for srv in mux.get("services") or []:
                        if not isinstance(srv, dict):
                            continue
                        sid = str(srv.get("sid") or "").strip()
                        lbl_raw = srv.get("label")
                        lbl = str(lbl_raw.get("label") if isinstance(lbl_raw, dict) else lbl_raw or "").strip()[:64]
                        if not sid or not lbl:
                            continue
                        k = f"{blk}:{sid}"
                        if k not in seen_keys:
                            seen_keys.add(k)
                            found.append({"block": blk, "sid": sid, "label": lbl, "ensemble": ens_name})
                finally:
                    if proc and proc.poll() is None:
                        proc.terminate()
                        try:
                            proc.wait(timeout=1.0)
                        except subprocess.TimeoutExpired:
                            proc.kill()

            with self._lock:
                if found:
                    self._cfg["dab_channels"] = found
                    self._save_config_locked()
                self._scan_progress = f"Skanning fullført – fant {len(found)} DAB+-kanaler."
        finally:
            with self._lock:
                self._scanning = False
