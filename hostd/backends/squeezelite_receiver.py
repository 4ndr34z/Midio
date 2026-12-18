"""Valgfritt Squeezelite-endepunkt (Lyrion Music Server / Qobuz / TIDAL / NAS -> Midio PipeWire-buss)."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger("midio.squeezelite")

_HOST_PORT_RE = re.compile(r"^[a-zA-Z0-9._-]+(?::\d{2,5})?$")


class SqueezeliteController:
    """Kjører valgfri headless Squeezelite-mottaker inn i midio_input_bus (10-bånds EQ + 2.1 Crossover + AirPlay 2)."""

    def __init__(self, *, state_dir: Path, device_name: str = "Midio", is_simulator: bool = False) -> None:
        self.state_dir = state_dir
        self.device_name = device_name
        self.is_simulator = is_simulator
        self.config_path = self.state_dir / "squeezelite_config.json"
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None

        self._cfg: dict[str, Any] = {
            "enabled": False,
            "server_host": "",  # Tom = automatisk LMS UDP-oppdagelse på LAN
        }
        self._load_config()
        if self._cfg["enabled"]:
            self.apply_runtime()

    def _load_config(self) -> None:
        if not self.config_path.is_file():
            return
        try:
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._cfg["enabled"] = bool(data.get("enabled", False))
                sh = str(data.get("server_host") or "").strip()[:120]
                if not sh or _HOST_PORT_RE.match(sh):
                    self._cfg["server_host"] = sh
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
            logger.warning("Kunne ikke lagre squeezelite_config.json: %s", exc)

    def set_device_name(self, new_name: str) -> None:
        clean = (new_name or "Midio").strip()[:48] or "Midio"
        if clean != self.device_name:
            self.device_name = clean
            if self._cfg.get("enabled"):
                self.apply_runtime(force_restart=True)

    def configure(self, raw: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if "enabled" in raw and raw["enabled"] is not None:
                self._cfg["enabled"] = bool(raw["enabled"])
            if "server_host" in raw and raw["server_host"] is not None:
                sh = str(raw["server_host"]).strip()[:120]
                if sh and not _HOST_PORT_RE.match(sh):
                    raise ValueError("Ugyldig Lyrion / LMS-serveradresse.")
                self._cfg["server_host"] = sh
            self._save_config_locked()
        self.apply_runtime(force_restart=True)
        return self.status()

    def apply_runtime(self, force_restart: bool = False) -> None:
        with self._lock:
            want_on = bool(self._cfg["enabled"])
            srv = str(self._cfg["server_host"])
            old_proc = self._proc
            if (not want_on or force_restart) and old_proc is not None:
                self._proc = None
            else:
                old_proc = None

        if old_proc is not None and old_proc.poll() is None:
            try:
                old_proc.terminate()
                old_proc.wait(timeout=1.2)
            except (OSError, subprocess.SubprocessError):
                try:
                    old_proc.kill()
                except OSError:
                    pass

        if not want_on or self.is_simulator:
            return

        sq_bin = shutil.which("squeezelite")
        if not sq_bin:
            return
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return
            cmd = [sq_bin, "-n", f"{self.device_name} (Midio)", "-C", "5"]
            if srv:
                cmd.extend(["-s", srv])
            env = os.environ.copy()
            env["PULSE_SINK"] = "midio_input_bus"
            try:
                self._proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=env,
                )
            except OSError as exc:
                logger.warning("Kunne ikke starte squeezelite: %s", exc)

    def status(self) -> dict[str, Any]:
        sq_bin = shutil.which("squeezelite")
        with self._lock:
            running = bool((self.is_simulator and self._cfg["enabled"]) or (self._proc is not None and self._proc.poll() is None))
            return {
                "installed": bool(sq_bin or self.is_simulator),
                "enabled": bool(self._cfg["enabled"]),
                "running": running,
                "server_host": str(self._cfg["server_host"]),
            }

    def shutdown(self) -> None:
        with self._lock:
            p = self._proc
            self._proc = None
        if p is not None and p.poll() is None:
            try:
                p.terminate()
                p.wait(timeout=1.0)
            except (OSError, subprocess.SubprocessError):
                try:
                    p.kill()
                except OSError:
                    pass
