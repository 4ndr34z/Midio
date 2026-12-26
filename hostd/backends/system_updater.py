"""Innebygd OTA-oppgraderingstjeneste mot GitHub (4ndr34z/Midio) med Rollback og nattlig auto-sjekk."""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

logger = logging.getLogger("midio.updater")

GITHUB_COMMITS_API = "https://api.github.com/repos/4ndr34z/Midio/commits?sha=main&per_page=8"
GITHUB_REPO_HTML = "https://github.com/4ndr34z/Midio"


class SystemUpdateManager:
    """Håndterer versjonssjekk mot GitHub, utløsing av midio-self-update.service og fremdriftsstatus."""

    def __init__(self, state_dir: Path, midio_root: Path, is_simulator: bool = False) -> None:
        self.state_dir = state_dir
        self.midio_root = midio_root
        self.is_simulator = is_simulator

        self.config_file = self.state_dir / "updater_config.json"
        self.state_file = self.state_dir / "update_state.json"
        self.version_file = self.state_dir / "installed_version.json"
        self.log_file = self.state_dir / "update.log"

        self._lock = threading.Lock()
        self._remote_cache: dict[str, Any] = {}
        self._remote_cache_ts = 0.0
        self.auto_update_enabled = False
        self._load_config()

    def _load_config(self) -> None:
        if not self.config_file.is_file():
            return
        try:
            data = json.loads(self.config_file.read_text(encoding="utf-8"))
            self.auto_update_enabled = bool(data.get("auto_update_enabled", False))
        except (OSError, ValueError):
            pass

    def set_auto_update(self, enabled: bool) -> dict[str, Any]:
        with self._lock:
            self.auto_update_enabled = bool(enabled)
            try:
                self.state_dir.mkdir(parents=True, exist_ok=True)
                self.config_file.write_text(
                    json.dumps({"auto_update_enabled": self.auto_update_enabled}, indent=2),
                    encoding="utf-8",
                )
            except OSError as exc:
                logger.warning("Kunne ikke lagre updater_config.json: %s", exc)
        return self.get_status(force_check=False)

    def _get_installed_commit(self) -> tuple[str, str]:
        """Returnerer (full_sha, short_sha) for lokalt installert versjon."""
        git_dir = self.midio_root / ".git"
        if git_dir.exists() and shutil.which("git"):
            try:
                res = subprocess.run(
                    ["git", "-C", str(self.midio_root), "rev-parse", "HEAD"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    timeout=3,
                    text=True,
                    check=False,
                )
                full = (res.stdout or "").strip()
                if len(full) >= 7:
                    return full, full[:7]
            except (OSError, subprocess.SubprocessError):
                pass

        if self.version_file.is_file():
            try:
                data = json.loads(self.version_file.read_text(encoding="utf-8"))
                full = str(data.get("sha") or "").strip()
                if len(full) >= 7:
                    return full, full[:7]
            except (OSError, ValueError):
                pass

        return "", "lokal"

    def _fetch_github_commits(self, force: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            if not force and self._remote_cache and (now - self._remote_cache_ts) < 90.0:
                return dict(self._remote_cache)

        req = urllib.request.Request(
            GITHUB_COMMITS_API,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "Midio-Updater/1.0",
            },
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                items = json.loads(resp.read().decode("utf-8"))
                if not isinstance(items, list) or not items:
                    raise ValueError("Tomt svar fra GitHub API")
                commits = []
                for it in items[:8]:
                    if not isinstance(it, dict):
                        continue
                    sha = str(it.get("sha") or "")
                    c_obj = it.get("commit") if isinstance(it.get("commit"), dict) else {}
                    author_obj = c_obj.get("author") if isinstance(c_obj.get("author"), dict) else {}
                    msg_first = str(c_obj.get("message") or "").splitlines()[0].strip()[:140]
                    date_iso = str(author_obj.get("date") or "")[:16].replace("T", " ")
                    if sha:
                        commits.append({
                            "sha": sha[:7],
                            "full_sha": sha,
                            "message": msg_first or "Oppdatering",
                            "date": date_iso,
                        })
                result = {
                    "ok": True,
                    "latest_full_sha": commits[0]["full_sha"] if commits else "",
                    "latest_sha": commits[0]["sha"] if commits else "",
                    "latest_message": commits[0]["message"] if commits else "",
                    "latest_date": commits[0]["date"] if commits else "",
                    "commits": commits,
                    "error": "",
                }
                with self._lock:
                    self._remote_cache = result
                    self._remote_cache_ts = now
                return result
        except (urllib.error.URLError, ValueError, OSError) as exc:
            logger.debug("GitHub versjonssjekk utilgjengelig: %s", exc)
            return {
                "ok": False,
                "latest_full_sha": "",
                "latest_sha": "",
                "latest_message": "",
                "latest_date": "",
                "commits": [],
                "error": "Kunne ikke kontakte GitHub akkurat nå.",
            }

    def _is_systemd_updater_running(self) -> bool:
        if self.is_simulator or not shutil.which("systemctl"):
            return False
        try:
            res = subprocess.run(
                ["systemctl", "is-active", "midio-self-update.service"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=2,
                text=True,
                check=False,
            )
            state = (res.stdout or "").strip()
            return state in {"active", "activating"}
        except (OSError, subprocess.SubprocessError):
            return False

    def _read_progress_state(self) -> dict[str, Any]:
        default_state = {
            "running": False,
            "stage": "idle",
            "percent": 0,
            "message": "Klar",
            "old_sha": "",
            "new_sha": "",
            "updated_at": "",
        }
        if not self.state_file.is_file():
            return default_state
        try:
            st = json.loads(self.state_file.read_text(encoding="utf-8"))
            if not isinstance(st, dict):
                return default_state
            # Hvis tilstandsfilen sier running=True, men systemd-enheten er avsluttet for >10s siden, korriger
            if st.get("running") and not self.is_simulator and not self._is_systemd_updater_running():
                st["running"] = False
                if st.get("stage") not in {"completed", "failed"}:
                    st["stage"] = "completed"
                    st["percent"] = 100
                    st["message"] = "Oppgradering fullført."
            return {
                "running": bool(st.get("running", False)),
                "stage": str(st.get("stage") or "idle"),
                "percent": max(0, min(100, int(st.get("percent") or 0))),
                "message": str(st.get("message") or "Klar"),
                "old_sha": str(st.get("old_sha") or ""),
                "new_sha": str(st.get("new_sha") or ""),
                "updated_at": str(st.get("updated_at") or ""),
            }
        except (OSError, ValueError):
            return default_state

    def _read_recent_log(self, max_lines: int = 28) -> str:
        if not self.log_file.is_file():
            return ""
        try:
            lines = self.log_file.read_text(encoding="utf-8", errors="replace").splitlines()
            return "\n".join(lines[-max_lines:])
        except OSError:
            return ""

    def get_status(self, force_check: bool = False) -> dict[str, Any]:
        inst_full, inst_short = self._get_installed_commit()
        remote = self._fetch_github_commits(force=force_check)
        progress = self._read_progress_state()

        latest_full = remote.get("latest_full_sha", "")
        latest_short = remote.get("latest_sha", "")
        if not latest_full:
            update_available = False
        elif not inst_full:
            # Første gang etter tar-basert installasjon før git-synk
            update_available = True
        else:
            update_available = inst_full[:7] != latest_full[:7]

        return {
            "repo_url": GITHUB_REPO_HTML,
            "installed_sha": inst_short,
            "latest_sha": latest_short or inst_short,
            "latest_message": remote.get("latest_message", ""),
            "latest_date": remote.get("latest_date", ""),
            "update_available": update_available,
            "check_error": remote.get("error", ""),
            "commits": remote.get("commits", []),
            "auto_update_enabled": self.auto_update_enabled,
            "is_simulator": self.is_simulator,
            "progress": progress,
            "log_tail": self._read_recent_log(),
        }

    def start_upgrade(self) -> dict[str, Any]:
        progress = self._read_progress_state()
        if progress.get("running") or self._is_systemd_updater_running():
            return {
                "ok": True,
                "already_running": True,
                "updater": self.get_status(force_check=False),
            }

        if self.is_simulator:
            # I PC/Mac Docker-dev-modus simuleres oppgraderingssteget uten å røre utviklerens arbeidsmappe
            self.state_dir.mkdir(parents=True, exist_ok=True)
            sim_state = {
                "running": False,
                "stage": "completed",
                "percent": 100,
                "message": "Simulator: På Raspberry Pi starter dette midio-self-update.service med automatisk Rollback.",
                "old_sha": "dev",
                "new_sha": "dev",
                "updated_at": "",
            }
            try:
                self.state_file.write_text(json.dumps(sim_state, ensure_ascii=False), encoding="utf-8")
            except OSError:
                pass
            return {"ok": True, "updater": self.get_status(force_check=False)}

        # Skriv umiddelbar oppstartsstatus før systemd overtar
        _, inst_short = self._get_installed_commit()
        init_state = {
            "running": True,
            "stage": "backing_up",
            "percent": 5,
            "message": "Starter oppgraderingstjenesten (midio-self-update.service)...",
            "old_sha": inst_short,
            "new_sha": "",
            "updated_at": "",
        }
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            self.state_file.write_text(json.dumps(init_state, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass

        try:
            res = subprocess.run(
                ["sudo", "-n", "/usr/bin/systemctl", "start", "--no-block", "midio-self-update.service"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=4,
                text=True,
                check=False,
            )
            if res.returncode != 0:
                err_txt = (res.stderr or res.stdout or "Kunne ikke starte midio-self-update.service").strip()
                fail_state = {
                    "running": False,
                    "stage": "failed",
                    "percent": 0,
                    "message": f"Kunne ikke starte oppgraderingstjeneste: {err_txt[:120]}",
                    "old_sha": inst_short,
                    "new_sha": "",
                    "updated_at": "",
                }
                self.state_file.write_text(json.dumps(fail_state, ensure_ascii=False), encoding="utf-8")
                return {"ok": False, "error": fail_state["message"], "updater": self.get_status(force_check=False)}
        except (OSError, subprocess.SubprocessError) as exc:
            return {"ok": False, "error": str(exc), "updater": self.get_status(force_check=False)}

        # Invalider ekstern commit-cache slik at ny sjekk henter fersk status etterpå
        with self._lock:
            self._remote_cache_ts = 0.0
        return {"ok": True, "updater": self.get_status(force_check=False)}

    def prune_docker_build_cache(self) -> dict[str, Any]:
        """Rydder gammel Docker build-cache og ubrukte images trygt uten å berøre containere eller volumer."""
        if self.is_simulator or not shutil.which("docker"):
            return {"ok": True, "skipped": True}
        cmds: list[list[str]] = [
            ["docker", "builder", "prune", "-af"],
            ["docker", "image", "prune", "-af"],
        ]
        try:
            bx = subprocess.run(
                ["docker", "buildx", "version"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
            if bx.returncode == 0:
                cmds.insert(1, ["docker", "buildx", "prune", "-af"])
        except (OSError, subprocess.SubprocessError):
            pass

        outputs: list[str] = []
        for cmd in cmds:
            try:
                res = subprocess.run(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    timeout=120,
                    text=True,
                    check=False,
                )
                out = (res.stdout or "").strip()
                if out:
                    outputs.append(out.splitlines()[-1])
            except (OSError, subprocess.SubprocessError) as exc:
                logger.debug("Docker cache-opprydding (%s) feilet: %s", " ".join(cmd), exc)
        logger.info("Docker build-cache ryddet: %s", " | ".join(outputs) if outputs else "0B")
        return {"ok": True, "summary": outputs}
