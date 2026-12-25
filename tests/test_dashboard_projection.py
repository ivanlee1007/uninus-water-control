"""Verify the dashboard HTTP contract on isolated Home Assistant Core.

Batch 5 removed the legacy project model together with the Options-flow
inventory tests that projected it; the isolated-Core harness and the
dashboard.js distribution contract (current functionality) remain.
"""

from importlib import import_module
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from aiohttp import ClientSession, ClientTimeout
from homeassistant import auth, loader
from homeassistant.config_entries import HANDLERS, ConfigEntries
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er, frame
from homeassistant.setup import async_setup_component


DOMAIN = "uninus_water_control"
SOURCE = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN


class DashboardProjectionTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.integration = self.root / "custom_components" / DOMAIN
        shutil.copytree(SOURCE, self.integration, ignore=shutil.ignore_patterns("__pycache__"))

        # Core's namespace import can otherwise reuse the checkout or prior fixture.
        namespace = import_module("custom_components")
        prefix = f"custom_components.{DOMAIN}"
        def integration_modules():
            return {name: module for name, module in sys.modules.copy().items()
                    if name == prefix or name.startswith(f"{prefix}.")}

        original = integration_modules()
        original_handler = HANDLERS.get(DOMAIN)
        original_binding = getattr(namespace, DOMAIN, None)
        for name in original:
            del sys.modules[name]
        if original_binding is not None:
            delattr(namespace, DOMAIN)

        def restore_integration_imports():
            for name in integration_modules():
                del sys.modules[name]
            sys.modules.update(original)
            # Flow handlers are global too: retaining the temporary class pairs
            # its old SettingsError with a different restored module instance.
            if original_handler is None:
                HANDLERS.pop(DOMAIN, None)
            else:
                HANDLERS[DOMAIN] = original_handler
            if original_binding is not None:
                setattr(namespace, DOMAIN, original_binding)
            elif hasattr(namespace, DOMAIN):
                delattr(namespace, DOMAIN)

        self.addCleanup(restore_integration_imports)
        self.enterContext(patch.object(namespace, "__path__", [str(self.integration.parent)]))

    async def start_core(self, *, http=False):
        hass = HomeAssistant(str(self.root))
        self.addAsyncCleanup(hass.async_stop)
        frame.async_setup(hass)
        loader.async_setup(hass)
        hass.config_entries = ConfigEntries(hass, {})
        await dr.async_load(hass)
        await er.async_load(hass)
        await hass.config_entries.async_initialize()
        if http:
            hass.auth = await auth.auth_manager_from_config(hass, [], [])
            self.assertTrue(await async_setup_component(hass, "http", {
                "http": {"server_host": "127.0.0.1"},
            }))
            # The YAML schema rejects zero; the native listener accepts it and avoids port races.
            hass.http.server_port = 0
            self.assertTrue(await async_setup_component(hass, DOMAIN, {}))
            loaded = sys.modules[f"custom_components.{DOMAIN}"]
            self.assertEqual(Path(loaded.__file__).resolve(), self.integration / "__init__.py")
        await hass.async_start()
        if http:
            await hass.async_block_till_done()
        return hass

    async def test_native_http_serves_only_the_dashboard_module_without_caching(self):
        module = self.integration / "dashboard.js"
        shipped = module.read_bytes()
        self.assertTrue(shipped)
        hass = await self.start_core(http=True)
        [(host, port)] = hass.http.runner.addresses
        self.assertEqual(host, "127.0.0.1")
        prefix = f"http://{host}:{port}/{DOMAIN}"
        url = f"{prefix}/dashboard.js"
        async with ClientSession(timeout=ClientTimeout(total=5)) as client:
            async with client.get(url) as response:
                self.assertEqual(response.status, 200)
                self.assertIn(response.content_type, {"text/javascript", "application/javascript"})
                self.assertEqual(response.headers.get("Cache-Control"), "no-store")
                self.assertEqual(await response.read(), shipped)

            # A new build must work at the same URL without changing Lovelace resources.
            replacement = shipped + b"\n// isolated replacement build\n"
            module.write_bytes(replacement)
            for target in (url, f"{url}?v=2"):
                async with client.get(target) as response:
                    self.assertEqual(response.status, 200)
                    self.assertEqual(await response.read(), replacement)

            for suffix in ("", "/", "/manifest.json", "/sensor.py", "/dashboard.js/manifest.json"):
                async with client.get(f"{prefix}{suffix}") as response:
                    self.assertEqual(response.status, 404, suffix)
            async with client.post(url) as response:
                self.assertEqual(response.status, 405)
            self.assertFalse((self.root / ".storage" / "lovelace_resources").exists())