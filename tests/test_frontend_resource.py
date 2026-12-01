"""Automatic dashboard resource registration (Lovelace storage mode)."""

from pathlib import Path
import shutil
import tempfile
import unittest

from homeassistant import loader
from homeassistant.components.lovelace.const import LOVELACE_DATA, MODE_STORAGE
from homeassistant.config_entries import ConfigEntries
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, frame
from homeassistant.setup import async_setup_component

DOMAIN = "uninus_water_control"
SOURCE = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN
URL = f"/{DOMAIN}/dashboard.js"


class DashboardResourceRegistrationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        if SOURCE.exists():
            shutil.copytree(SOURCE, root / "custom_components" / DOMAIN)
        self.hass = HomeAssistant(str(root))
        self.addAsyncCleanup(self.hass.async_stop)
        frame.async_setup(self.hass)
        loader.async_setup(self.hass)
        self.hass.config_entries = ConfigEntries(self.hass, {})
        from homeassistant.helpers import device_registry as dr

        await dr.async_load(self.hass)
        await er.async_load(self.hass)
        # After the registries: the auth manager's store reuses them.
        from homeassistant.auth import auth_manager_from_config

        self.hass.auth = await auth_manager_from_config(self.hass, [], [])
        await self.hass.config_entries.async_initialize()
        await self.hass.async_start()

    async def async_setup_stack(self):
        self.assertTrue(await async_setup_component(self.hass, "http", {"http": {}}))
        self.assertTrue(await async_setup_component(self.hass, "frontend", {"frontend": {}}))
        self.assertTrue(await async_setup_component(self.hass, "lovelace", {"lovelace": {}}))
        self.assertEqual(self.hass.data[LOVELACE_DATA].mode, MODE_STORAGE)
        self.assertTrue(await async_setup_component(self.hass, DOMAIN, {}))
        await self.hass.async_block_till_done()

    def items(self):
        return self.hass.data[LOVELACE_DATA].resources.async_items()

    async def test_registers_missing_resource(self):
        await self.async_setup_stack()
        items = self.items()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["url"], f"{URL}?v=0.9.8")
        self.assertEqual(items[0]["type"], "module")

    async def test_is_idempotent_and_ignores_foreign_hosts(self):
        await self.async_setup_stack()
        self.assertEqual(len(self.items()), 1)
        # A manually added duplicate at the same path must not be duplicated.
        await self.hass.data[LOVELACE_DATA].resources.async_create_item({"res_type": "module", "url": URL})
        await self.hass.data[LOVELACE_DATA].resources.async_create_item(
            {"res_type": "module", "url": f"https://cdn.example.com{URL}"})
        # Re-running the ensure step directly: duplicates of our own path are not
        # auto-removed (user data), but the foreign host must stay untouched.
        from custom_components.uninus_water_control import _async_ensure_dashboard_resource

        await _async_ensure_dashboard_resource(self.hass)
        items = self.items()
        self.assertEqual(len(items), 3)
        self.assertEqual([item["url"] for item in items if item["url"].startswith("https://cdn.example.com")],
                         [f"https://cdn.example.com{URL}"])
        versioned = [item["url"] for item in items if item["url"] == f"{URL}?v=0.9.8"]
        self.assertEqual(len(versioned), 1)

    async def test_updates_unversioned_manual_resource(self):
        await self.async_setup_stack()
        self.assertEqual(len(self.items()), 1)
        self.assertEqual(self.items()[0]["url"], f"{URL}?v=0.9.8")
        # Downgrade the stored copy to the manual (unversioned) form, as a user would have.
        item = self.items()[0]
        await self.hass.data[LOVELACE_DATA].resources.async_update_item(item["id"], {"res_type": "module", "url": URL})
        self.assertEqual(self.items()[0]["url"], URL)
        from custom_components.uninus_water_control import _async_ensure_dashboard_resource

        await _async_ensure_dashboard_resource(self.hass)
        self.assertEqual(len(self.items()), 1)
        self.assertEqual(self.items()[0]["url"], f"{URL}?v=0.9.8")

    async def test_skips_yaml_mode_without_error(self):
        # Lovelace must be set up before the frontend (which depends on it and
        # would otherwise initialize it with the default storage mode).
        self.assertTrue(await async_setup_component(self.hass, "http", {"http": {}}))
        self.assertTrue(await async_setup_component(self.hass, "lovelace", {"lovelace": {"mode": "yaml"}}))
        self.assertTrue(await async_setup_component(self.hass, "frontend", {"frontend": {}}))
        self.assertTrue(await async_setup_component(self.hass, DOMAIN, {}))
        await self.hass.async_block_till_done()
        self.assertFalse(self.hass.data[LOVELACE_DATA].resources.async_items())

    async def test_skips_cleanly_when_lovelace_absent(self):
        # A minimal Core without the Lovelace component must still set up the
        # integration and surface the manual-instruction warning path.
        self.assertTrue(await async_setup_component(self.hass, DOMAIN, {}))
        await self.hass.async_block_till_done()
        self.assertIn(DOMAIN, self.hass.config.components)
