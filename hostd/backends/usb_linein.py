"""Platespiller / USB Line-In med automatisk nål-ned signaldeteksjon og trådløs videresending til hele huset."""

from __future__ import annotations

import array
import json
import logging
import math
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger("midio.usb_linein")

_SAFE_DEV_ID_RE = re.compile(r"^[A-Za-z0-9_.:@-]{2,140}$")
_ARECORD_CARD_RE = re.compile(r"^card\s+(\d+):\s*([^\[]+)\[([^\]]+)\],\s*device\s+(\d+):\s*([^\[]+)\[([^\]]+)\]", re.IGNORECASE)
_CAPTURE_CACHE_TTL_SEC = 12.0
_capture_cache_lock = threading.Lock()
_capture_cache_ts = 0.0
_capture_cache_items: list[dict[str, Any]] | None = None


def list_physical_capture_inputs(is_simulator: bool = False, *, force_refresh: bool = False) -> list[dict[str, Any]]:
    """Oppdager fysiske USB-platespillere, USB-lydkort, optiske S/PDIF-innganger og ADC HAT-er."""
    global _capture_cache_ts, _capture_cache_items
    if is_simulator:
        return [
            {
                "id": "sim_usb_turntable",
                "name": "USB Platespiller (Burr-Brown PCM2902 Phono)",
                "driver": "pipewire",
                "is_usb": True,
            },
            {
                "id": "sim_spdif_in",
                "name": "Optisk Toslink / Line-In (USB Audio)",
                "driver": "pipewire",
                "is_usb": True,
            },
        ]

    now_m = time.monotonic()
    if not force_refresh and _capture_cache_items is not None and (now_m - _capture_cache_ts) < _CAPTURE_CACHE_TTL_SEC:
        return [dict(d) for d in _capture_cache_items]

    with _capture_cache_lock:
        now_m = time.monotonic()
        if not force_refresh and _capture_cache_items is not None and (now_m - _capture_cache_ts) < _CAPTURE_CACHE_TTL_SEC:
            return [dict(d) for d in _capture_cache_items]

        inputs: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        uid = os.getuid()
        env = dict(os.environ)
        env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid}")

        # 1. PipeWire Audio/Source-noder (ekskluder virtuelle .monitor- og loopback-kilder)
        pw_dump = shutil.which("pw-dump")
        if pw_dump:
            try:
                res = subprocess.run([pw_dump, "Node"], capture_output=True, text=True, timeout=2.5, env=env, check=False)
                if res.returncode == 0 and res.stdout:
                    objs = json.loads(res.stdout)
                    if isinstance(objs, list):
                        for obj in objs:
                            if not isinstance(obj, dict):
                                continue
                            props = (obj.get("info") or {}).get("props") or {}
                            if props.get("media.class") != "Audio/Source":
                                continue
                            node_name = str(props.get("node.name") or "").strip()
                            if not node_name or ".monitor" in node_name or node_name.startswith("midio_"):
                                continue
                            if not _SAFE_DEV_ID_RE.match(node_name):
                                continue
                            desc = str(
                                props.get("node.description")
                                or props.get("alsa.card_name")
                                or props.get("device.product.name")
                                or node_name
                            ).strip()
                            is_usb = "usb" in node_name.lower() or "usb" in str(props.get("device.bus") or "").lower()
                            inputs.append({
                                "id": node_name,
                                "name": desc[:80],
                                "driver": "pipewire",
                                "is_usb": is_usb,
                            })
                            seen_ids.add(node_name)
            except (OSError, subprocess.SubprocessError, ValueError):
                pass

        # 2. ALSA capture-fallback (`arecord -l`) dersom PipeWire ikke har profilert USB-kortet som Source ennå
        arec = shutil.which("arecord")
        if arec and not inputs:
            try:
                res = subprocess.run([arec, "-l"], capture_output=True, text=True, timeout=2.5, check=False)
                for ln in (res.stdout or "").splitlines():
                    m = _ARECORD_CARD_RE.match(ln.strip())
                    if not m:
                        continue
                    card_idx, _short, card_label, dev_idx, _dshort, dev_label = m.groups()
                    alsa_id = f"plughw:{card_idx},{dev_idx}"
                    if alsa_id in seen_ids:
                        continue
                    full_label = f"{card_label.strip()} ({dev_label.strip()})"
                    inputs.append({
                        "id": alsa_id,
                        "name": full_label[:80],
                        "driver": "alsa",
                        "is_usb": "usb" in full_label.lower(),
                    })
                    seen_ids.add(alsa_id)
            except (OSError, subprocess.SubprocessError):
                pass

        # Prioriter USB-lydkort / platespillere øverst
        inputs.sort(key=lambda d: (0 if d.get("is_usb") else 1, str(d.get("name") or "")))
        _capture_cache_items = inputs
        _capture_cache_ts = time.monotonic()
        return [dict(d) for d in inputs]


class UsbLineInController:
    """Overvåker USB-platespiller/Line-In for nål-ned-signal og ruter PCM gjennom 10-bånds EQ + AirPlay 2 Multi-rom."""

    def __init__(
        self,
        *,
        state_dir: Path,
        is_simulator: bool,
        on_auto_trigger: Callable[[dict[str, Any]], None],
        on_auto_silence_stop: Callable[[], None],
    ) -> None:
        self.state_dir = state_dir
        self.is_simulator = is_simulator
        self.on_auto_trigger = on_auto_trigger
        self.on_auto_silence_stop = on_auto_silence_stop
        self.config_path = self.state_dir / "linein_config.json"

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._cfg: dict[str, Any] = {
            "auto_sense_enabled": True,
            "selected_input": "auto",
            "threshold_dbfs": -42.0,
            "silence_stop_sec": 45,
            "auto_preset_id": 0,
            "input_gain_db": 0.0,
        }
        self._current_level_dbfs = -78.0
        self._streaming_active = False
        self._sim_signal_until = 0.0
        self._watch_proc: subprocess.Popen[bytes] | None = None
        self._loopback_proc: subprocess.Popen[bytes] | None = None
        self._bridge_proc: subprocess.Popen[bytes] | None = None
        self._bridge_thread: threading.Thread | None = None
        self._bridge_stop = threading.Event()

        self._load()
        self._watcher_thread = threading.Thread(target=self._auto_sense_loop, name="midio-linein-sense", daemon=True)
        self._watcher_thread.start()

    def _load(self) -> None:
        if not self.config_path.is_file():
            return
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._apply_cfg_locked(raw)
        except (OSError, ValueError):
            pass

    def _apply_cfg_locked(self, raw: dict[str, Any]) -> None:
        if "auto_sense_enabled" in raw:
            self._cfg["auto_sense_enabled"] = bool(raw["auto_sense_enabled"])
        if "selected_input" in raw:
            sel = str(raw.get("selected_input") or "auto").strip()
            if sel == "auto" or _SAFE_DEV_ID_RE.match(sel):
                self._cfg["selected_input"] = sel
        if "threshold_dbfs" in raw:
            try:
                self._cfg["threshold_dbfs"] = round(max(-60.0, min(-15.0, float(raw["threshold_dbfs"]))), 1)
            except (TypeError, ValueError):
                pass
        if "silence_stop_sec" in raw:
            try:
                self._cfg["silence_stop_sec"] = max(10, min(600, int(raw["silence_stop_sec"])))
            except (TypeError, ValueError):
                pass
        if "auto_preset_id" in raw:
            try:
                self._cfg["auto_preset_id"] = max(0, int(raw["auto_preset_id"]))
            except (TypeError, ValueError):
                pass
        if "input_gain_db" in raw:
            try:
                self._cfg["input_gain_db"] = round(max(-12.0, min(18.0, float(raw["input_gain_db"]))), 1)
            except (TypeError, ValueError):
                pass

    def configure(self, updates: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._apply_cfg_locked(updates)
            try:
                self.state_dir.mkdir(parents=True, exist_ok=True)
                tmp = self.config_path.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(self._cfg, ensure_ascii=False, indent=2), encoding="utf-8")
                os.chmod(tmp, 0o600)
                tmp.replace(self.config_path)
            except OSError:
                pass
        return self.status()

    def resolve_active_input(self, devices: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
        devs = devices if devices is not None else list_physical_capture_inputs(self.is_simulator)
        if not devs:
            return None
        with self._lock:
            sel = str(self._cfg["selected_input"])
        if sel != "auto":
            found = next((d for d in devs if d["id"] == sel), None)
            if found:
                return found
        return devs[0]

    def status(self) -> dict[str, Any]:
        devices = list_physical_capture_inputs(self.is_simulator)
        chosen = self.resolve_active_input(devices)
        with self._lock:
            return {
                "available": len(devices) > 0,
                "devices": devices,
                "active_device": chosen,
                "streaming": self._streaming_active,
                "level_dbfs": round(self._current_level_dbfs, 1),
                "config": dict(self._cfg),
            }

    def simulate_needle_drop(self, duration_sec: float = 18.0) -> dict[str, Any]:
        """Simulerer vinylsignal over støygulvet for testing av automatisk rom-vekk og ruting."""
        with self._lock:
            self._sim_signal_until = time.monotonic() + max(3.0, min(120.0, float(duration_sec)))
            self._current_level_dbfs = -22.5
        dev = self.resolve_active_input() or {"id": "sim_usb_turntable", "name": "USB Platespiller"}
        self.on_auto_trigger(dev)
        return self.status()

    def start_routing(
        self,
        *,
        local_target_sink: str | None,
        want_local: bool,
        bridge_fifo_path: Path | None,
        want_airplay_bridge: bool,
    ) -> bool:
        """Starter lav-latens ruting fra USB-inngang til lokal PipeWire 10-bånds EQ-sink og/eller OwnTone Multi-rom."""
        self.stop_routing()
        dev = self.resolve_active_input()
        if not dev:
            return False
        with self._lock:
            self._streaming_active = True
            # Frigi auto-sense-prosessen dersom ALSA-enheten krever eksklusiv tilgang
            wp = self._watch_proc
        if wp is not None and wp.poll() is None and dev.get("driver") == "alsa":
            try:
                wp.terminate()
            except OSError:
                pass

        if self.is_simulator:
            return True

        uid = os.getuid()
        env = dict(os.environ)
        env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid}")
        dev_id = str(dev["id"])

        # 1. Lokal sanntids-loopback rett inn i aktiv PipeWire 10-bånds EQ-sink (null merkbar vinyl-latens)
        if want_local and dev.get("driver") == "pipewire" and shutil.which("pw-loopback"):
            pb_props = f"media.role=Music node.target={local_target_sink}" if local_target_sink else "media.role=Music"
            cmd_lb = [
                "pw-loopback",
                "--capture-props",
                f"node.target={dev_id} node.passive=true",
                "--playback-props",
                pb_props,
            ]
            try:
                self._loopback_proc = subprocess.Popen(
                    cmd_lb,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=env,
                )
            except OSError as exc:
                logger.warning("Kunne ikke starte pw-loopback for Line-In: %s", exc)

        # 2. Videresending av 44.1 kHz 16-bit stereo PCM til OwnTone sin multi-rom FIFO (AirPlay 2 + Midio-flåte)
        if want_airplay_bridge and bridge_fifo_path is not None:
            self._bridge_stop.clear()
            t = threading.Thread(
                target=self._feed_owntone_fifo_worker,
                args=(dev, bridge_fifo_path, env),
                name="midio-linein-airplay-bridge",
                daemon=True,
            )
            self._bridge_thread = t
            t.start()
        return True

    def _feed_owntone_fifo_worker(self, dev: dict[str, Any], fifo_path: Path, env: dict[str, str]) -> None:
        dev_id = str(dev["id"])
        if dev.get("driver") == "pipewire" and shutil.which("pw-record"):
            cmd = [
                "pw-record",
                "--raw",
                "--rate=44100",
                "--channels=2",
                "--format=s16",
                f"--target={dev_id}",
                "-",
            ]
        elif shutil.which("arecord"):
            cmd = ["arecord", "-q", "-D", dev_id, "-f", "cd", "-t", "raw"]
        else:
            return

        fifo_fd: int | None = None
        proc: subprocess.Popen[bytes] | None = None
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
            with self._lock:
                self._bridge_proc = proc
            # Åpne FIFO når OwnTone leser; bruk O_WRONLY i blokkerende tråd med sjekk av _bridge_stop
            while not self._bridge_stop.is_set() and proc.poll() is None:
                try:
                    fifo_fd = os.open(str(fifo_path), os.O_WRONLY | os.O_NONBLOCK)
                    break
                except OSError:
                    self._bridge_stop.wait(0.25)
            if fifo_fd is None or proc.stdout is None:
                return
            while not self._bridge_stop.is_set():
                chunk = proc.stdout.read(4096)
                if not chunk:
                    break
                try:
                    os.write(fifo_fd, chunk)
                except BlockingIOError:
                    time.sleep(0.01)
                except OSError:
                    break
        except OSError as exc:
            logger.debug("Line-In OwnTone FIFO-bro avsluttet: %s", exc)
        finally:
            if fifo_fd is not None:
                try:
                    os.close(fifo_fd)
                except OSError:
                    pass
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=0.6)
                except (OSError, subprocess.SubprocessError):
                    try:
                        proc.kill()
                    except OSError:
                        pass

    def stop_routing(self) -> None:
        self._bridge_stop.set()
        with self._lock:
            self._streaming_active = False
            lb = self._loopback_proc
            self._loopback_proc = None
            bp = self._bridge_proc
            self._bridge_proc = None
        for p in (lb, bp):
            if p is not None and p.poll() is None:
                try:
                    p.terminate()
                    p.wait(timeout=0.6)
                except (OSError, subprocess.SubprocessError):
                    try:
                        p.kill()
                    except OSError:
                        pass

    def _auto_sense_loop(self) -> None:
        """Passiv dBFS-detektor (8 kHz mono = 16 KB/s) som fanger nål-ned på vinyl og stillhet ved plateslutt."""
        above_since = 0.0
        silent_since = 0.0
        uid = os.getuid()
        env = dict(os.environ)
        env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid}")

        while not self._stop_event.is_set():
            if self.is_simulator:
                now = time.monotonic()
                with self._lock:
                    if now < self._sim_signal_until:
                        self._current_level_dbfs = -23.0 + 1.5 * math.sin(now * 2.0)
                        silent_since = 0.0
                    else:
                        self._current_level_dbfs = -76.0
                        if self._streaming_active:
                            if silent_since == 0.0:
                                silent_since = now
                            elif (now - silent_since) >= float(self._cfg["silence_stop_sec"]):
                                silent_since = 0.0
                                threading.Thread(target=self.on_auto_silence_stop, daemon=True).start()
                self._stop_event.wait(0.8)
                continue

            with self._lock:
                auto_on = bool(self._cfg["auto_sense_enabled"])
                active_now = self._streaming_active
            if not auto_on and not active_now:
                self._stop_event.wait(3.0)
                continue

            dev = self.resolve_active_input()
            if not dev:
                with self._lock:
                    self._current_level_dbfs = -78.0
                self._stop_event.wait(6.0)
                continue

            # Hvis ALSA-kort (ikke PipeWire) strømmer eksklusivt, ikke åpne sekundær leser samtidig
            if active_now and dev.get("driver") == "alsa":
                self._stop_event.wait(2.0)
                continue

            pw_rec = shutil.which("pw-record")
            if dev.get("driver") == "pipewire" and pw_rec:
                cmd = [pw_rec, "--raw", "--rate=8000", "--channels=1", "--format=s16", f"--target={dev['id']}", "-"]
            elif shutil.which("arecord"):
                cmd = ["arecord", "-q", "-D", str(dev["id"]), "-r", "8000", "-c", "1", "-f", "S16_LE", "-t", "raw"]
            else:
                self._stop_event.wait(6.0)
                continue

            try:
                proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
                with self._lock:
                    self._watch_proc = proc
                if proc.stdout is not None:
                    # 2000 samples @ 8000 Hz = 250 ms blokker (4000 bytes)
                    while not self._stop_event.is_set():
                        buf = proc.stdout.read(4000)
                        if not buf or len(buf) < 400:
                            break
                        arr = array.array("h")
                        arr.frombytes(buf[: len(buf) - (len(buf) % 2)])
                        if os.sys.byteorder != "little":
                            arr.byteswap()
                        sq = sum((s / 32768.0) ** 2 for s in arr)
                        rms = math.sqrt(sq / max(1, len(arr)))
                        dbfs = max(-80.0, 20.0 * math.log10(rms + 1e-5))
                        now = time.monotonic()

                        trigger_dev: dict[str, Any] | None = None
                        trigger_stop = False
                        with self._lock:
                            self._current_level_dbfs = dbfs
                            thresh = float(self._cfg["threshold_dbfs"])
                            sil_limit = float(self._cfg["silence_stop_sec"])
                            is_on = self._streaming_active
                            sense_on = bool(self._cfg["auto_sense_enabled"])

                            if dbfs >= thresh:
                                silent_since = 0.0
                                if not is_on and sense_on:
                                    if above_since == 0.0:
                                        above_since = now
                                    elif (now - above_since) >= 1.0:
                                        above_since = 0.0
                                        trigger_dev = dict(dev)
                            else:
                                above_since = 0.0
                                if is_on and dbfs < (thresh - 4.0):
                                    if silent_since == 0.0:
                                        silent_since = now
                                    elif (now - silent_since) >= sil_limit:
                                        silent_since = 0.0
                                        trigger_stop = True

                        if trigger_dev is not None:
                            self.on_auto_trigger(trigger_dev)
                        elif trigger_stop:
                            self.on_auto_silence_stop()
            except OSError:
                pass
            finally:
                with self._lock:
                    wp = self._watch_proc
                    self._watch_proc = None
                if wp is not None and wp.poll() is None:
                    try:
                        wp.terminate()
                        wp.wait(timeout=0.5)
                    except (OSError, subprocess.SubprocessError):
                        try:
                            wp.kill()
                        except OSError:
                            pass
            self._stop_event.wait(2.5)

    def shutdown(self) -> None:
        self._stop_event.set()
        self.stop_routing()
        with self._lock:
            wp = self._watch_proc
            self._watch_proc = None
        if wp is not None and wp.poll() is None:
            try:
                wp.terminate()
                wp.wait(timeout=0.5)
            except (OSError, subprocess.SubprocessError):
                try:
                    wp.kill()
                except OSError:
                    pass
