"""Enhetstester for Midio USB over Ethernet (USB/IP Klient, Tjener, Auto-Attach, Flåtedeling & Zero Trust)."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from hostd.backends.usbip_manager import (
    UsbIpManager,
    normalize_allowed_cidrs,
    parse_host_and_port,
    validate_usbip_host,
)
from hostd.daemon import MidioStateEngine
from hostd.hooks import manage_usbip

REPO_ROOT = Path(__file__).resolve().parents[1]


class UsbIpOverEthernetTests(unittest.TestCase):
    def test_zero_trust_host_port_busid_and_allowlist_validation(self) -> None:
        self.assertEqual(validate_usbip_host("192.168.16.74"), "192.168.16.74")
        self.assertEqual(validate_usbip_host("stue.local"), "stue.local")
        self.assertEqual(parse_host_and_port("10.8.0.2:3240"), ("10.8.0.2", 3240))
        self.assertEqual(parse_host_and_port("[fd00::12]:3245"), ("fd00::12", 3245))

        for bad_host in ("127.0.0.1", "::1", "localhost", "-r 1.2.3.4", "bad host;rm", "0.0.0.0"):
            with self.assertRaises(ValueError):
                validate_usbip_host(bad_host)

        for bad_port in ("192.168.1.5:80", "192.168.1.5:70000", "192.168.1.5:abc"):
            with self.assertRaises(ValueError):
                parse_host_and_port(bad_port)

        self.assertEqual(manage_usbip._validate_busid("1-1.3.2"), "1-1.3.2")
        for bad_bus in ("", "usb1", "1-1:1.0", "../1-1", "1-1;id"):
            with self.assertRaises(ValueError):
                manage_usbip._validate_busid(bad_bus)

        cidrs = normalize_allowed_cidrs("192.168.16.74, 10.8.0.0/24; fd00:1234::/64")
        self.assertEqual(cidrs, ["192.168.16.74/32", "10.8.0.0/24", "fd00:1234::/64"])

        with self.assertRaises(ValueError):
            normalize_allowed_cidrs("0.0.0.0/0")
        with self.assertRaises(ValueError):
            normalize_allowed_cidrs("::/0")

    def test_server_export_blocks_protected_boot_disk_and_persists_port_shift(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = UsbIpManager(state_dir=Path(tmp), is_simulator=True)
            try:
                # 1. Beskyttet system-/oppstartsdisk (1-1.1) må ALDRI kunne eksporteres
                ok_prot, err_prot, st0 = mgr.set_device_exported("1-1.1", True)
                self.assertFalse(ok_prot)
                self.assertIn("System-/oppstartsdisk", err_prot)
                self.assertEqual(st0["exported_devices"], [])

                # 2. Eksport av fysisk USB CD/DVD-spiller (1-1.2) aktiverer tjener og deler enheten
                ok_cd, err_cd, st1 = mgr.set_device_exported("1-1.2", True)
                self.assertTrue(ok_cd, err_cd)
                self.assertTrue(st1["server_enabled"])
                self.assertTrue(st1["daemon_running"])
                self.assertEqual([e["busid"] for e in st1["exported_devices"]], ["1-1.2"])

                fleet_pub = mgr.public_fleet_summary()
                self.assertTrue(fleet_pub["server_enabled"])
                self.assertEqual(len(fleet_pub["exports"]), 1)
                self.assertEqual(fleet_pub["exports"][0]["category"], "cd_dvd")

                # 3. IP-hviteliste krever minst én gyldig IP/CIDR
                ok_bad_acl, _, _ = mgr.configure_server(access_mode="allowlist", allowed_cidrs=[])
                self.assertFalse(ok_bad_acl)
                ok_acl, err_acl, st_acl = mgr.configure_server(
                    access_mode="allowlist",
                    allowed_cidrs="192.168.16.74, 10.8.0.0/24",
                )
                self.assertTrue(ok_acl, err_acl)
                self.assertEqual(st_acl["access_mode"], "allowlist")
                self.assertEqual(st_acl["allowed_cidrs"], ["192.168.16.74/32", "10.8.0.0/24"])

                # 4. Portbytte-matching: dersom brukeren flytter CD-drevet (HLDS2026CD) fra 1-1.2 til 1-1.7,
                #    gjenkjennes enheten via vid_pid + serienummer!
                moved_devs = [
                    {
                        "busid": "1-1.7",
                        "vid_pid": "0e8d:1887",
                        "serial": "HLDS2026CD",
                        "protected": False,
                    }
                ]
                resolved = mgr._resolve_wanted_export_busids(moved_devs, mgr._cfg["auto_exports"])
                self.assertEqual(resolved, ["1-1.7"])
            finally:
                mgr.shutdown()

    def test_client_scan_attach_auto_reconnect_and_daemon_rpc(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            tpath = Path(tmp)
            daemon = MidioStateEngine(
                run_dir=tpath / "run",
                state_dir=tpath / "state",
                env_mode="dev",
            )
            try:
                # 1. Flåtesøk oppdager delte USB-enheter på andre Midio-bokser
                res_fleet = daemon.handle_rpc({"cmd": "usbip_scan_remote", "fleet": True})
                self.assertTrue(res_fleet["ok"])
                self.assertGreaterEqual(len(res_fleet["fleet_exports"]), 1)

                # 2. Manuelt søk mot ekstern IP:port
                res_scan = daemon.handle_rpc({"cmd": "usbip_scan_remote", "host": "192.168.16.55:3240"})
                self.assertTrue(res_scan["ok"])
                self.assertEqual(len(res_scan["exports"]), 2)

                # 3. Koble til ekstern DAB+/RTL-SDR over Ethernet med auto_reconnect=True
                res_att = daemon.handle_rpc({
                    "cmd": "usbip_attach",
                    "host": "192.168.16.55",
                    "port": 3240,
                    "busid": "1-1.3",
                    "label": "Realtek RTL2838 DAB+/FM",
                    "vid_pid": "0bda:2838",
                    "category": "sdr",
                    "peer_name": "Loft",
                    "auto_reconnect": True,
                })
                self.assertTrue(res_att["ok"])
                st_att = res_att["usbip"]
                self.assertEqual(len(st_att["attached_devices"]), 1)
                self.assertEqual(st_att["desired_imports"][0]["id"], "192.168.16.55:3240/1-1.3")
                self.assertTrue(st_att["desired_imports"][0]["connected"])
                self.assertTrue(st_att["desired_imports"][0]["auto_reconnect"])

                # 4. Veksle auto_reconnect av/på
                res_ac = daemon.handle_rpc({
                    "cmd": "usbip_import_autoconnect",
                    "import_id": "192.168.16.55:3240/1-1.3",
                    "auto_reconnect": False,
                })
                self.assertTrue(res_ac["ok"])
                self.assertFalse(res_ac["usbip"]["desired_imports"][0]["auto_reconnect"])

                # 5. Koble fra enhet og slett lagret auto-import
                vhci_port = st_att["attached_devices"][0]["port"]
                res_det = daemon.handle_rpc({
                    "cmd": "usbip_detach",
                    "port": vhci_port,
                    "forget_auto_reconnect": True,
                })
                self.assertTrue(res_det["ok"])
                self.assertEqual(res_det["usbip"]["attached_devices"], [])
                self.assertEqual(res_det["usbip"]["desired_imports"], [])
            finally:
                daemon.shutdown()
                daemon.video._stop_event.set()

    def test_hook_export_and_vhci_url_regex_parsers(self) -> None:
        m_parsable = manage_usbip._PARSABLE_EXPORT_RE.search("busid=1-1.3.2#usbid=0bda:2838#")
        self.assertIsNotNone(m_parsable)
        self.assertEqual(m_parsable.groups(), ("1-1.3.2", "0bda:2838"))

        m_human = manage_usbip._HUMAN_EXPORT_RE.match(
            "        1-1.2: Hitachi-LG Data Storage : External DVD Writer (0e8d:1887)"
        )
        self.assertIsNotNone(m_human)
        self.assertEqual(
            m_human.groups(),
            ("1-1.2", "Hitachi-LG Data Storage : External DVD Writer", "0e8d:1887"),
        )

        m_url = manage_usbip._PORT_REMOTE_URL_RE.search("       -> usbip://192.168.16.74:3240/1-1.3")
        self.assertIsNotNone(m_url)
        self.assertEqual(m_url.groups(), ("192.168.16.74", "3240", "1-1.3"))

    def test_ui_assets_contain_no_cdn_and_no_unsafe_dom(self) -> None:
        index_html = (REPO_ROOT / "app" / "templates" / "index.html").read_text(encoding="utf-8")
        readme_md = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        help_js = (REPO_ROOT / "app" / "static" / "js" / "help-guide.js").read_text(encoding="utf-8")

        self.assertIn('id="usbip-admin-section"', index_html)
        self.assertIn("USB over Ethernet", readme_md)
        self.assertIn("USB over Ethernet", help_js)
        self.assertNotIn(".innerHTML", help_js)
        for cdn in ("unpkg.com", "cdnjs.cloudflare.com", "jsdelivr.net", "fonts.googleapis.com"):
            self.assertNotIn(cdn, index_html.lower())
            self.assertNotIn(cdn, help_js.lower())


if __name__ == "__main__":
    unittest.main()
