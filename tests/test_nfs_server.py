"""Enhetstester for Midio Innebygd NFS NAS-tjener (Lokal lagring + Tilkoblet USB-lagring over NFS)."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from hostd.backends.nfs_server import NfsServerManager
from hostd.daemon import MidioStateEngine
from hostd.hooks import manage_audiobook_nas, manage_nfs_server

REPO_ROOT = Path(__file__).resolve().parents[1]


class NfsServerAndUsbNasTests(unittest.TestCase):
    def test_slug_fsid_allowlist_and_export_spec_security(self) -> None:
        self.assertEqual(manage_nfs_server.sanitize_export_slug("Samsung T7 2TB!"), "samsung-t7-2tb")
        self.assertEqual(manage_nfs_server.sanitize_export_slug("Blåbær & Lydbøker"), "blabaer-lydboker")
        self.assertEqual(manage_nfs_server.sanitize_export_slug("../../../etc"), "etc")
        self.assertEqual(manage_nfs_server.sanitize_export_slug("   ", fallback="usb"), "usb")

        fsid1 = manage_nfs_server.deterministic_fsid("/nfs/filmer")
        fsid2 = manage_nfs_server.deterministic_fsid("/nfs/filmer")
        fsid_usb = manage_nfs_server.deterministic_fsid("/nfs/usb/samsung-t7")
        self.assertEqual(fsid1, fsid2)
        self.assertNotEqual(fsid1, fsid_usb)

        cidrs = manage_nfs_server.normalize_allowed_cidrs("192.168.16.74, 10.8.0.0/24; fd00:abcd::/64")
        self.assertEqual(cidrs, ["192.168.16.74/32", "10.8.0.0/24", "fd00:abcd::/64"])

        for bad in ("0.0.0.0/0", "::/0", "127.0.0.1", "224.0.0.1", "ugyldig"):
            with self.assertRaises(ValueError):
                manage_nfs_server.normalize_allowed_cidrs(bad)

        spec = manage_nfs_server._build_export_client_specs(
            mode="rw",
            access_mode="allowlist",
            allowed_cidrs=["192.168.16.0/24"],
            uid=1000,
            gid=1000,
            export_path="/nfs/filmer",
        )
        self.assertIn("192.168.16.0/24(rw,sync,no_subtree_check,all_squash,anonuid=1000,anongid=1000,insecure,fsid=", spec)

    def test_client_nas_parser_accepts_nfs_colon_and_url_syntax(self) -> None:
        h1, s1, sub1 = manage_audiobook_nas.parse_smb_location_fields("stue.local:/nfs/filmer", "", "")
        self.assertEqual((h1, s1, sub1), ("stue.local", "nfs/filmer", ""))

        h2, s2, sub2 = manage_audiobook_nas.parse_smb_location_fields("192.168.16.74:/nfs/usb/samsung-t7/", "", "")
        self.assertEqual((h2, s2, sub2), ("192.168.16.74", "nfs/usb/samsung-t7", ""))

        h3, s3, sub3 = manage_audiobook_nas.parse_smb_location_fields("nfs://192.168.16.74/nfs/musikk", "", "")
        self.assertEqual((h3, s3, sub3), ("192.168.16.74", "nfs/musikk", ""))

    def test_manager_local_and_usb_shares_eject_and_fleet_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = NfsServerManager(state_dir=Path(tmp), is_simulator=True)
            try:
                st0 = mgr.status(refresh=True)
                self.assertFalse(st0["server_enabled"])
                self.assertEqual(mgr.public_fleet_summary()["shares"], [])

                # 1. Aktiver deling av lokale Filmer (slår også på NFS-tjener automatisk)
                ok_mv, err_mv, st1 = mgr.set_share_state(kind="local", share_id="movies", enabled=True, mode="ro")
                self.assertTrue(ok_mv, err_mv)
                self.assertTrue(st1["server_enabled"])
                self.assertTrue(st1["service_running"])
                exp_paths = {s["export_path"]: s["mode"] for s in st1["active_shares"]}
                self.assertEqual(exp_paths.get("/nfs/filmer"), "ro")
                # Auto-share USB er på som standard -> simulert USB-disk Samsung T7 deles også
                self.assertEqual(exp_paths.get("/nfs/usb/samsung-t7"), "rw")

                # 2. Trygg utløsning av USB-disken stopper NFS-eksport og avmonterer volumet
                ok_ej, err_ej, st2 = mgr.unmount_usb("uuid:SIM-USB-T7-001")
                self.assertTrue(ok_ej, err_ej)
                usb_dev = st2["usb_devices"][0]
                self.assertFalse(usb_dev["mounted"])
                self.assertFalse(usb_dev["exported"])

                # 3. Monter USB-disken inn igjen og del som Kun lesing (ro)
                ok_m, err_m, _ = mgr.mount_usb("uuid:SIM-USB-T7-001")
                self.assertTrue(ok_m, err_m)
                ok_u_sh, err_u_sh, st3 = mgr.set_share_state(
                    kind="usb",
                    share_id="uuid:SIM-USB-T7-001",
                    enabled=True,
                    mode="ro",
                )
                self.assertTrue(ok_u_sh, err_u_sh)
                self.assertTrue(st3["usb_devices"][0]["exported"])
                self.assertEqual(st3["usb_devices"][0]["mode"], "ro")

                # 4. Hviteliste krever gyldig CIDR
                ok_bad, _, _ = mgr.configure_server(access_mode="allowlist", allowed_cidrs=[])
                self.assertFalse(ok_bad)
                ok_acl, err_acl, st4 = mgr.configure_server(
                    access_mode="allowlist",
                    allowed_cidrs="192.168.16.0/24, 10.8.0.5",
                )
                self.assertTrue(ok_acl, err_acl)
                self.assertEqual(st4["allowed_cidrs"], ["192.168.16.0/24", "10.8.0.5/32"])
            finally:
                mgr.shutdown()

    def test_daemon_rpc_nfs_server_and_ui_assets(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            tpath = Path(tmp)
            daemon = MidioStateEngine(
                run_dir=tpath / "run",
                state_dir=tpath / "state",
                env_mode="dev",
            )
            try:
                res_st = daemon.handle_rpc({"cmd": "nfs_server_status", "refresh": True, "discover_fleet": True})
                self.assertTrue(res_st["ok"])
                self.assertGreaterEqual(len(res_st["fleet_shares"]), 1)

                res_sh = daemon.handle_rpc({
                    "cmd": "nfs_share_toggle",
                    "kind": "local",
                    "id": "music",
                    "enabled": True,
                    "mode": "ro",
                })
                self.assertTrue(res_sh["ok"])
                self.assertTrue(res_sh["nfs_server"]["server_enabled"])

                res_off = daemon.handle_rpc({
                    "cmd": "nfs_server_config",
                    "server_enabled": False,
                })
                self.assertTrue(res_off["ok"])
                self.assertFalse(res_off["nfs_server"]["server_enabled"])
            finally:
                daemon.shutdown()
                daemon.video._stop_event.set()

        index_html = (REPO_ROOT / "app" / "templates" / "index.html").read_text(encoding="utf-8")
        readme_md = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        help_js = (REPO_ROOT / "app" / "static" / "js" / "help-guide.js").read_text(encoding="utf-8")
        self.assertIn('id="nfs-server-admin-section"', index_html)
        self.assertIn("NFS NAS", readme_md)
        self.assertIn("NFS NAS", help_js)
        self.assertNotIn(".innerHTML", help_js)


if __name__ == "__main__":
    unittest.main()
