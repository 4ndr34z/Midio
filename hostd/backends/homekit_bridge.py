"""Apple HomeKit-bro for Midio (via HAP-python når installert på Raspberry Pi, med simulator-fallback)."""

from __future__ import annotations

import json
import logging
import os
import secrets
import threading
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger("midio.homekit")


def _generate_pincode() -> str:
    """Genererer en gyldig 8-sifret HomeKit-paringskode på formatet XXX-XX-XXX."""
    # Unngå trivielle koder som Apple Home avviser
    while True:
        d = [secrets.randbelow(10) for _ in range(8)]
        raw = "".join(str(x) for x in d)
        if len(set(raw)) > 2 and raw not in {"12345678", "87654321"}:
            return f"{raw[:3]}-{raw[3:5]}-{raw[5:]}"


class HomeKitBridgeManager:
    """Administrerer HAP-python HomeKit-tilbehør for Av/På og valg av favoritt-radiokanaler."""

    def __init__(
        self,
        state_dir: Path,
        device_name: str,
        on_play_favorite: Callable[[str], None],
        on_stop: Callable[[], None],
    ) -> None:
        self.state_dir = state_dir
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.meta_file = self.state_dir / "homekit_meta.json"
        self.persist_file = self.state_dir / "homekit_accessory.state"
        self.device_name = device_name
        self.on_play_favorite = on_play_favorite
        self.on_stop = on_stop
        self.port = int(os.environ.get("MIDIO_HOMEKIT_PORT", "51827"))
        self.pincode = self._load_or_create_pincode()
        self.favorites: list[dict[str, Any]] = []
        self._driver: Any = None
        self._thread: threading.Thread | None = None
        self._hap_available = False
        self._running = False

    def _load_or_create_pincode(self) -> str:
        env_pin = os.environ.get("MIDIO_HOMEKIT_PIN", "").strip()
        if env_pin and len(env_pin) == 10 and env_pin[3] == "-" and env_pin[6] == "-":
            return env_pin
        if self.meta_file.exists():
            try:
                data = json.loads(self.meta_file.read_text(encoding="utf-8"))
                pin = str(data.get("pincode", "")).strip()
                if len(pin) == 10:
                    return pin
            except (OSError, ValueError):
                pass
        pin = _generate_pincode()
        try:
            self.meta_file.write_text(json.dumps({"pincode": pin}, indent=2), encoding="utf-8")
        except OSError:
            pass
        return pin

    def start(self, favorites: list[dict[str, Any]]) -> None:
        self.favorites = favorites[:8]
        if os.environ.get("MIDIO_ENV", "prod") == "dev" and os.environ.get("MIDIO_ENABLE_HAP_IN_DEV") != "1":
            logger.info("HomeKit kjører i simulert modus (paringskode %s).", self.pincode)
            self._running = True
            return

        try:
            from pyhap.accessory import Accessory, Bridge
            from pyhap.accessory_driver import AccessoryDriver
            from pyhap.const import CATEGORY_SWITCH
        except ImportError:
            logger.info("HAP-python (pyhap) er ikke installert ennå – viser klargjort paringskode %s.", self.pincode)
            return

        self._hap_available = True
        manager = self

        class MidioPowerSwitch(Accessory):
            category = CATEGORY_SWITCH

            def __init__(self, driver: Any, display_name: str) -> None:
                super().__init__(driver, display_name)
                serv = self.add_preload_service("Switch")
                self.char_on = serv.configure_char("On", setter_callback=self._set_on)

            def _set_on(self, value: bool) -> None:
                if value:
                    if manager.favorites:
                        manager.on_play_favorite(str(manager.favorites[0]["slug"]))
                else:
                    manager.on_stop()

        class MidioStationSwitch(Accessory):
            category = CATEGORY_SWITCH

            def __init__(self, driver: Any, display_name: str, slug: str) -> None:
                super().__init__(driver, display_name)
                self.slug = slug
                serv = self.add_preload_service("Switch")
                self.char_on = serv.configure_char("On", setter_callback=self._set_on)

            def _set_on(self, value: bool) -> None:
                if value:
                    manager.on_play_favorite(self.slug)
                else:
                    manager.on_stop()

        try:
            driver = AccessoryDriver(
                port=self.port,
                persist_file=str(self.persist_file),
                pincode=self.pincode.encode("ascii"),
            )
            bridge = Bridge(driver, f"{self.device_name} Bro")
            bridge.add_accessory(MidioPowerSwitch(driver, f"{self.device_name} Radio"))
            for fav in self.favorites:
                st_name = f"{self.device_name}: {fav['name'][:28]}"
                bridge.add_accessory(MidioStationSwitch(driver, st_name, str(fav["slug"])))
            driver.add_accessory(accessory=bridge)
            self._driver = driver
            self._thread = threading.Thread(target=driver.start, name="homekit-hap", daemon=True)
            self._thread.start()
            self._running = True
            logger.info("Apple HomeKit-bro startet på port %s (kode %s).", self.port, self.pincode)
        except Exception as exc:
            logger.warning("Kunne ikke starte HAP-python HomeKit-bro: %s", exc)

    def stop(self) -> None:
        self._running = False
        if self._driver is not None:
            try:
                self._driver.stop()
            except Exception:
                pass

    def status(self) -> dict[str, Any]:
        paired = False
        if self.persist_file.exists():
            try:
                raw = json.loads(self.persist_file.read_text(encoding="utf-8"))
                paired = bool(raw.get("paired_clients"))
            except (OSError, ValueError):
                paired = False
        return {
            "enabled": True,
            "running": self._running,
            "hap_native": self._hap_available,
            "airplay2_homekit": True,
            "bridge_name": f"{self.device_name} Bro",
            "pincode": self.pincode,
            "port": self.port,
            "paired": paired,
            "exposed_favorites": [f.get("name", "") for f in self.favorites],
        }
