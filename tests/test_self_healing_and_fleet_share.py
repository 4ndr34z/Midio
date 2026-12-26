"""Enhetstester for Selvhelbredende PWA og «Del i flåte»-synkronisering (NAS + USB over Ethernet)."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import types
from typing import Any
import unittest
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# Sikre at tester kan kjøres både i Docker-containeren og rett på Linux-verten uten psycopg
for _mod_name in ("psycopg", "psycopg.rows", "psycopg_pool"):
    try:
        __import__(_mod_name)
    except ModuleNotFoundError:
        _stub = types.ModuleType(_mod_name)
        _stub.dict_row = object()
        _stub.ConnectionPool = object
        sys.modules[_mod_name] = _stub

try:
    import flask as _flask_mod  # noqa: F401
except ModuleNotFoundError:
    _fake_flask = types.ModuleType("flask")
    _fake_flask.Flask = object
    _fake_flask.Blueprint = lambda *a, **kw: types.SimpleNamespace(
        get=lambda *x, **y: (lambda f: f),
        post=lambda *x, **y: (lambda f: f),
        put=lambda *x, **y: (lambda f: f),
        delete=lambda *x, **y: (lambda f: f),
    )
    _fake_flask.current_app = types.SimpleNamespace(config={"SECRET_KEY": "unit-test-secret-key"})
    _fake_flask.g = types.SimpleNamespace()
    for _fn in ("abort", "jsonify", "make_response", "render_template", "request", "send_file", "session", "Response", "stream_with_context"):
        setattr(_fake_flask, _fn, object())
    sys.modules["flask"] = _fake_flask

_pkg = types.ModuleType("app")
_pkg.__path__ = [str(REPO_ROOT / "app")]
sys.modules["app"] = _pkg
_svc_pkg = types.ModuleType("app.services")
_svc_pkg.__path__ = [str(REPO_ROOT / "app" / "services")]
sys.modules["app.services"] = _svc_pkg

from app.services import fleet_config_sync, fleet_discovery
from hostd.backends.usbip_manager import UsbIpManager
from hostd.daemon import MidioStateEngine


class _FakeCursor:
    def __init__(self, store: dict[str, Any]) -> None:
        self._store = store
        self._last_row: dict[str, Any] | None = None

    def __enter__(self) -> "_FakeCursor":
        return self

    def __exit__(self, *_args: Any) -> None:
        return None

    def execute(self, sql: str, params: tuple[Any, ...] | None = None) -> None:
        s = sql.strip().upper()
        if s.startswith("SELECT VALUE_JSON FROM APP_SETTINGS"):
            for key in ("fleet_share_prefs", "music_smb_config", "audiobook_nas_config", "movie_nas_config", "nas_music_config", "fleet_config"):
                if f"'{key.upper()}'" in s:
                    val = self._store.get(key)
                    self._last_row = {"value_json": val} if val is not None else None
                    return
            self._last_row = None
        elif s.startswith("INSERT INTO APP_SETTINGS"):
            for key in ("fleet_share_prefs", "music_smb_config", "audiobook_nas_config", "movie_nas_config", "nas_music_config", "fleet_config"):
                if f"'{key.upper()}'" in s and params:
                    import json
                    self._store[key] = json.loads(params[0]) if isinstance(params[0], str) else params[0]
                    return

    def fetchone(self) -> dict[str, Any] | None:
        return self._last_row


class _FakeConn:
    def __init__(self) -> None:
        self.store: dict[str, Any] = {}

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self.store)

    def commit(self) -> None:
        return None


class SelfHealingPwaAndFleetShareTests(unittest.TestCase):
    def test_self_healing_pwa_hooks_in_sw_app_panel_and_jukebox(self) -> None:
        web_py = (REPO_ROOT / "app" / "routes" / "web.py").read_text(encoding="utf-8")
        app_js = (REPO_ROOT / "app" / "static" / "js" / "app.js").read_text(encoding="utf-8")
        panel_js = (REPO_ROOT / "app" / "static" / "js" / "panel.js").read_text(encoding="utf-8")
        jukebox_js = (REPO_ROOT / "app" / "static" / "js" / "jukebox.js").read_text(encoding="utf-8")
        index_html = (REPO_ROOT / "app" / "templates" / "index.html").read_text(encoding="utf-8")

        # 1. Service Worker har 502/503/504 og offline selvhelbredende gjenopprettingsside
        self.assertIn("buildSelfHealingRecoveryResponse", web_py)
        self.assertIn("netResp.status >= 500", web_py)

        # 2. Hovedapp har full selvhelbredende tilstandsmaskin, CSRF-fornyelse og automatisk visningsoppdatering
        self.assertIn("onMidioConnectionHealed", app_js)
        self.assertIn("scheduleSelfHealTask", app_js)
        self.assertIn("isTransientConnectionError", app_js)
        self.assertIn("unhandledrejection", app_js)

        # 3. Veggpanel (/panel) og Jukebox (/jukebox) har også auto-retry og opprydding av feilbanner
        self.assertIn("hidePanelErrorToast", panel_js)
        self.assertIn("clearErrorBannerIfHealed", jukebox_js)

        # 4. «Del i flåte»-valg er til stede på alle lagrings- og USB/IP-seksjoner i UI
        for elem_id in (
            "music-smb-share-fleet-cb",
            "ab-nas-share-fleet-cb",
            "movie-nas-share-fleet-cb",
            "nas-music-share-fleet-cb",
            "usbip-share-fleet-cb",
        ):
            self.assertIn(f'id="{elem_id}"', index_html)

    def test_usbip_fleet_sync_imports_and_peer_release_handoff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = UsbIpManager(state_dir=Path(tmp), is_simulator=True)
            try:
                # 1. Motta flåtedelt USB/IP-bokmerke uten øyeblikkelig tilkobling (attach_now=False)
                ok1, err1, st1 = mgr.sync_fleet_imports([
                    {
                        "host": "192.168.16.74",
                        "port": 3240,
                        "busid": "1-1.2",
                        "vid_pid": "0e8d:1887",
                        "label": "Super Top USB CD/DVD",
                        "category": "cd_dvd",
                        "peer_name": "Stue",
                        "attach_now": False,
                        "auto_reconnect": False,
                    }
                ])
                self.assertTrue(ok1, err1)
                self.assertEqual(len(st1["desired_imports"]), 1)
                self.assertTrue(st1["desired_imports"][0]["fleet_shared"])
                self.assertFalse(st1["desired_imports"][0]["connected"])
                self.assertFalse(st1["desired_imports"][0]["auto_reconnect"])

                # 2. Motta flåtedelt USB/IP med attach_now=True -> kobler til direkte på mål-boksen!
                ok2, err2, st2 = mgr.sync_fleet_imports([
                    {
                        "host": "192.168.16.74",
                        "port": 3240,
                        "busid": "1-1.2",
                        "label": "Super Top USB CD/DVD",
                        "category": "cd_dvd",
                        "peer_name": "Stue",
                        "attach_now": True,
                        "auto_reconnect": True,
                    }
                ])
                self.assertTrue(ok2, err2)
                self.assertTrue(st2["desired_imports"][0]["connected"])
                self.assertEqual(len(st2["attached_devices"]), 1)

                # 3. Når en annen Midio-boks i flåten tar over enheten, frigjøres vhci-porten men bokmerket beholdes!
                ok3, err3, st3 = mgr.release_import_for_peer("192.168.16.74:3240/1-1.2")
                self.assertTrue(ok3, err3)
                self.assertEqual(st3["attached_devices"], [])
                self.assertEqual(len(st3["desired_imports"]), 1)
                self.assertFalse(st3["desired_imports"][0]["auto_reconnect"])
            finally:
                mgr.shutdown()

    def test_fleet_share_prefs_and_signed_https_scheme_priority(self) -> None:
        conn = _FakeConn()
        prefs0 = fleet_config_sync.load_fleet_share_prefs(conn)
        self.assertFalse(prefs0["movie_nas"])
        self.assertFalse(prefs0["usbip"])

        prefs1 = fleet_config_sync.save_fleet_share_prefs(conn, {"movie_nas": True, "usbip": True})
        self.assertTrue(prefs1["movie_nas"])
        self.assertTrue(prefs1["usbip"])
        self.assertTrue(fleet_config_sync.load_fleet_share_prefs(conn)["movie_nas"])

        # Tailscale / WireGuard CGNAT og RFC1918 er tillatt, mens offentlig IP og loopback blokkeres
        self.assertTrue(fleet_discovery._is_private_lan_ip("192.168.16.74"))
        self.assertTrue(fleet_discovery._is_private_lan_ip("100.88.12.5"))
        self.assertFalse(fleet_discovery._is_private_lan_ip("127.0.0.1"))
        self.assertFalse(fleet_discovery._is_private_lan_ip("8.8.8.8"))

    def test_daemon_rpc_usbip_fleet_commands_and_apply_incoming_sync(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            tpath = Path(tmp)
            daemon = MidioStateEngine(
                run_dir=tpath / "run",
                state_dir=tpath / "state",
                env_mode="dev",
            )
            try:
                res = daemon.handle_rpc({
                    "cmd": "usbip_sync_fleet_imports",
                    "items": [
                        {
                            "host": "192.168.16.74",
                            "port": 3240,
                            "busid": "1-1.3",
                            "label": "DAB+ Tuner",
                            "category": "sdr",
                            "attach_now": True,
                        }
                    ],
                })
                self.assertTrue(res["ok"])
                self.assertEqual(len(res["usbip"]["attached_devices"]), 1)

                rel = daemon.handle_rpc({
                    "cmd": "usbip_release_for_peer",
                    "import_id": "192.168.16.74:3240/1-1.3",
                })
                self.assertTrue(rel["ok"])
                self.assertEqual(rel["usbip"]["attached_devices"], [])
            finally:
                daemon.shutdown()
                daemon.video._stop_event.set()

        # Test apply_incoming_fleet_config_sync for NFS peer share + USB/IP med mocket hostd_rpc
        conn = _FakeConn()
        rpc_calls: list[dict[str, Any]] = []

        def fake_rpc(req: dict[str, Any], timeout: float = 5.0) -> dict[str, Any]:
            rpc_calls.append(req)
            if req.get("cmd") == "usbip_sync_fleet_imports":
                return {"ok": True, "usbip": {"applied_count": len(req.get("items") or [])}}
            return {"ok": True, "mounted": True}

        fake_app_ctx = types.SimpleNamespace(config={"SECRET_KEY": "unit-test-fleet-secret", "ENV_MODE": "dev"})
        with patch("app.services.nas_music.current_app", fake_app_ctx), patch.object(
            fleet_config_sync, "hostd_rpc", side_effect=fake_rpc
        ):
            out = fleet_config_sync.apply_incoming_fleet_config_sync(
                conn,
                {
                    "sections": ["nfs_peer_share", "usbip"],
                    "nfs_peer_share": {
                        "target": "movies",
                        "host": "192.168.16.74",
                        "export_path": "/nfs/filmer",
                        "enabled": True,
                    },
                    "usbip_items": [
                        {
                            "host": "192.168.16.74",
                            "port": 3240,
                            "busid": "1-1.1",
                            "label": "Super Top CD/DVD",
                            "category": "cd_dvd",
                            "attach_now": True,
                        }
                    ],
                },
                sender_peer={"last_ip": "192.168.16.74", "hostname_local": "stue.local"},
            )
            self.assertTrue(out["ok"])
            self.assertEqual(out["applied"].get("nfs_peer_share"), "movies")
            self.assertEqual(out["applied"].get("usbip"), 1)
            cmds = [c.get("cmd") for c in rpc_calls]
            self.assertIn("movie_nas_mount", cmds)
            self.assertIn("usbip_sync_fleet_imports", cmds)

    def test_manual_and_nightly_upgrade_prunes_docker_build_cache(self) -> None:
        from hostd.backends.system_updater import SystemUpdateManager

        for rel in ("deploy/pi/run_self_update.sh", "deploy/pi/deploy_update.sh", "deploy/pi/setup_pi.sh"):
            txt = (REPO_ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("docker builder prune -af", txt)
            self.assertIn("docker buildx prune -af", txt)
            self.assertIn("docker image prune -af", txt)
            self.assertNotIn("--volumes", txt)

        self_upd = (REPO_ROOT / "deploy/pi/run_self_update.sh").read_text(encoding="utf-8")
        self.assertIn("cleanup_docker_build_cache()", self_upd)
        self.assertIn('"cleaning_cache"', self_upd)

        with tempfile.TemporaryDirectory() as tmp:
            mgr = SystemUpdateManager(Path(tmp), REPO_ROOT, is_simulator=False)
            ran_cmds: list[list[str]] = []

            def fake_run(cmd: list[str], **kwargs: Any) -> Any:
                ran_cmds.append(list(cmd))
                return types.SimpleNamespace(returncode=0, stdout="Total reclaimed space: 142MB\n")

            with patch("shutil.which", return_value="/usr/bin/docker"), patch("subprocess.run", side_effect=fake_run):
                res = mgr.prune_docker_build_cache()
                self.assertTrue(res["ok"])
                self.assertIn(["docker", "builder", "prune", "-af"], ran_cmds)
                self.assertIn(["docker", "buildx", "prune", "-af"], ran_cmds)
                self.assertIn(["docker", "image", "prune", "-af"], ran_cmds)

    def test_auth_allows_signed_fleet_config_sync_and_usbip_release(self) -> None:
        auth_src = (REPO_ROOT / "app/auth.py").read_text(encoding="utf-8")
        self.assertGreaterEqual(auth_src.count('"/api/player/fleet/config-sync"'), 2)
        self.assertGreaterEqual(auth_src.count('"/api/player/fleet/usbip-release"'), 2)

    def test_zero_idle_sudo_churn_and_sse_unchanged_fastpath(self) -> None:
        from hostd.backends.nfs_server import NfsServerManager
        from hostd.backends.usbip_manager import UsbIpManager
        from hostd.daemon import MidioStateEngine

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            u_mgr = UsbIpManager(state_dir=tdir / "u", is_simulator=False)
            u_mgr.shutdown()
            u_calls = 0

            def fake_u_hook(action: str, payload: Any = None, timeout: float = 8.0) -> dict[str, Any]:
                nonlocal u_calls
                u_calls += 1
                return {"ok": True, "installed": True, "daemon_running": False, "local_devices": [], "attached_devices": []}

            with patch.object(u_mgr, "_call_hook", side_effect=fake_u_hook), patch.object(
                u_mgr, "_usb_sysfs_fingerprint", return_value=("1-1", "1-1.1")
            ):
                u_mgr._cached_sys_status = None
                u_mgr.status(refresh=False)
                for _ in range(15):
                    u_mgr.status(refresh=False)
                self.assertEqual(u_calls, 1)

            n_mgr = NfsServerManager(state_dir=tdir / "n", is_simulator=False)
            n_mgr.shutdown()
            n_calls = 0

            def fake_n_hook(action: str, payload: Any = None, timeout: float = 8.0) -> dict[str, Any]:
                nonlocal n_calls
                n_calls += 1
                return {"ok": True, "installed": True, "service_running": False, "usb_devices": []}

            with patch.object(n_mgr, "_call_hook", side_effect=fake_n_hook), patch.object(
                n_mgr, "_usb_storage_fingerprint", return_value="p:sda1:1000"
            ):
                n_mgr._last_hook_status = {"ok": True, "installed": True, "service_running": False, "usb_devices": []}
                n_mgr._last_block_fp = "p:sda1:1000"
                for _ in range(10):
                    n_mgr._reconcile_hotplug_once()
                    n_mgr.status(refresh=False)
                self.assertEqual(n_calls, 0)

            daemon = MidioStateEngine(run_dir=tdir / "run", state_dir=tdir / "state", env_mode="dev")
            try:
                # La eventuelle oppstarts-tråder sette seg først, og verifiser så både endret og uendret fast-path
                cur_rev = daemon.state_rev
                w_res = daemon.handle_rpc(
                    {"cmd": "wait_status", "since_rev": cur_rev, "timeout_sec": 0.5, "only_if_changed": True}
                )
                if not w_res.get("unchanged"):
                    cur_rev = daemon.state_rev
                    w_res = daemon.handle_rpc(
                        {"cmd": "wait_status", "since_rev": cur_rev, "timeout_sec": 0.5, "only_if_changed": True}
                    )
                self.assertTrue(w_res.get("ok"))
                self.assertTrue(w_res.get("unchanged"))
                self.assertEqual(w_res.get("state_rev"), cur_rev)
            finally:
                daemon.shutdown()
                daemon.video._stop_event.set()


if __name__ == "__main__":
    unittest.main()
