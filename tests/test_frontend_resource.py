"""Automatic dashboard resource registration (Lovelace storage mode)."""

import json
from pathlib import Path
import shutil
import tempfile
import unittest

from homeassistant import loader
from homeassistant.components.lovelace.const import LOVELACE_DATA, MODE_STORAGE
from homeassistant.config_entries import ConfigEntries, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er, frame
from homeassistant.setup import async_setup_component

DOMAIN = "uninus_water_control"
SOURCE = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN
URL = f"/{DOMAIN}/dashboard.js"
INTERNAL = "http://192.168.1.223:8123"
VERSION = json.loads((SOURCE / "manifest.json").read_text(encoding="utf-8"))["version"]
VERSIONED = f"{URL}?v={VERSION}"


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

    def resources(self):
        return self.hass.data[LOVELACE_DATA].resources

    def urls(self):
        return [item["url"] for item in self.items()]

    async def ensure(self):
        from custom_components.uninus_water_control import _async_ensure_dashboard_resource

        await _async_ensure_dashboard_resource(self.hass)

    async def test_registers_missing_resource(self):
        await self.async_setup_stack()
        self.assertEqual(self.urls(), [VERSIONED])
        self.assertEqual(self.items()[0]["type"], "module")

    async def test_reinstall_restores_missing_resource_without_core_restart(self):
        await self.async_setup_stack()

        async def install():
            # Zone entry through the native config flow (batch 5 retired the
            # legacy entry builder; the flow creates zone projects).
            manager = self.hass.config_entries.flow
            result = await manager.async_init(DOMAIN, context={"source": "user"})
            self.assertEqual(result["type"], FlowResultType.FORM, result)
            result = await manager.async_configure(result["flow_id"], {"zone_name": "North"})
            self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY, result)
            await self.hass.async_block_till_done()
            entry = result["result"]
            self.assertEqual(entry.state, ConfigEntryState.LOADED, entry.state)
            return entry

        entry = await install()
        self.assertEqual(self.urls(), [VERSIONED])
        foreign = await self.resources().async_create_item({"res_type": "module", "url": f"https://cdn.example.com{URL}"})
        other = await self.resources().async_create_item({"res_type": "module", "url": "/other/card.js"})
        await self.hass.config_entries.async_remove(entry.entry_id)
        self.assertIsNone(self.hass.config_entries.async_get_entry(entry.entry_id))
        self.assertCountEqual(self.items(), [foreign, other])

        replacement = await install()
        self.assertNotEqual(replacement.entry_id, entry.entry_id)
        self.assertCountEqual(self.urls(), [VERSIONED, foreign["url"], other["url"]])
        card = next(item for item in self.items() if item["url"] == VERSIONED)
        self.assertEqual(card["type"], "module")
        item_id = card["id"]
        await self.resources().async_update_item(item_id, {"res_type": "css", "url": VERSIONED})
        self.assertTrue(await self.hass.config_entries.async_reload(replacement.entry_id))
        self.assertCountEqual(self.items(), [foreign, other, card])

    async def test_converges_duplicate_own_resources(self):
        # A stale unversioned copy of our own module collapses into the versioned
        # one; a resource from a foreign host is left untouched.
        await self.async_setup_stack()
        await self.resources().async_create_item({"res_type": "module", "url": URL})
        await self.resources().async_create_item({"res_type": "module", "url": f"https://cdn.example.com{URL}"})
        await self.ensure()
        self.assertEqual(self.urls(), [VERSIONED, f"https://cdn.example.com{URL}"])

    async def test_matches_absolute_url_on_internal_host(self):
        # The live box stored the resource as an absolute URL to its own address
        # (twice) while `server_host` was unset. That is ours: adopt + dedupe it,
        # never create a duplicate alongside.
        self.hass.config.internal_url = INTERNAL
        await self.async_setup_stack()
        await self.resources().async_create_item({"res_type": "module", "url": f"{INTERNAL}{URL}"})
        await self.resources().async_create_item({"res_type": "module", "url": f"{INTERNAL}{URL}"})
        await self.ensure()
        self.assertEqual(self.urls(), [VERSIONED])

    async def test_ignores_foreign_host_without_own_address(self):
        # With no server_host / internal / external URL configured, an absolute
        # URL on a foreign host is not ours: leave it alone and do not duplicate.
        await self.async_setup_stack()
        await self.resources().async_create_item({"res_type": "module", "url": f"https://cdn.example.com{URL}"})
        await self.ensure()
        self.assertEqual(self.urls(), [VERSIONED, f"https://cdn.example.com{URL}"])

    async def test_updates_unversioned_manual_resource(self):
        await self.async_setup_stack()
        item = self.items()[0]
        await self.resources().async_update_item(item["id"], {"res_type": "module", "url": URL})
        self.assertEqual(self.urls(), [URL])
        await self.ensure()
        self.assertEqual(self.urls(), [VERSIONED])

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
