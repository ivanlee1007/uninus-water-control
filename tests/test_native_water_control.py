"""Exercise the integration through the real Home Assistant managers."""

from pathlib import Path
import shutil
import tempfile
import unittest

from homeassistant import loader
from homeassistant.config_entries import ConfigEntries
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er, frame


DOMAIN = "uninus_water_control"
SOURCE = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN


class NativeWaterControlTest(unittest.IsolatedAsyncioTestCase):
    """Isolated-Core harness shared by the zone and farm suites.

    Batch 5 removed the legacy project model: the entry-builder, the legacy
    Options-flow helpers and their tests are gone. What remains is the Core
    harness (isolated config dir, registries, probe entities) that every
    new-model suite aliases, plus the zone-flow validation guard.
    """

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
        await dr.async_load(self.hass)
        await er.async_load(self.hass)
        await self.hass.config_entries.async_initialize()
        await self.hass.async_start()
        self.set_depth("sensor.depth", "125", "cm")
        self.set_depth("sensor.backup", "2400", "mm")
        self.hass.states.async_set("switch.refill", "off")
        self.hass.states.async_set("switch.alarm", "off")

    def set_depth(self, entity_id, value, unit):
        self.hass.states.async_set(entity_id, value, {ATTR_UNIT_OF_MEASUREMENT: unit})

    def owned_entities(self, entry):
        return er.async_entries_for_config_entry(er.async_get(self.hass), entry.entry_id)

    def assert_level(self, entity_id, expected):
        state = self.hass.states.get(entity_id)
        self.assertIsNotNone(state, entity_id)
        if expected == STATE_UNAVAILABLE:
            self.assertEqual(state.state, expected)
        else:
            self.assertEqual(float(state.state), expected)
            self.assertEqual(state.attributes[ATTR_UNIT_OF_MEASUREMENT], "m")

    async def submit(self, step, **fields):
        return await self.hass.config_entries.options.async_configure(step["flow_id"], fields)

    async def saved(self, step, **fields):
        result = await self.submit(step, **fields)
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY, result)
        await self.hass.async_block_till_done()
        return result

    def register_depth(self, unique_id, object_id="probe_depth"):
        row = er.async_get(self.hass).async_get_or_create(
            "sensor", "test_probe", unique_id, suggested_object_id=object_id
        )
        self.assertEqual(row.entity_id, f"sensor.{object_id}")
        return row

    def suggested_level(self, form):
        self.assertEqual(form["type"], FlowResultType.FORM, form)
        return next(key for key in form["data_schema"].schema if key == "level_sensor").description.get(
            "suggested_value"
        )

    async def test_echoed_level_identity_initial_setup(self):
        # The initial-setup variant drove the retired merged config flow, whose
        # tank form carried the suggested-value fence. The zone flow asks only
        # for the zone name; the equivalent fence now lives in the tank
        # subentry flow and is covered by the new-model tests (Phase 6).
        self.skipTest("merged config flow retired; subentry-flow fence covered by new-model tests")

    async def test_native_validation_prevents_invalid_inventory(self):
        manager = self.hass.config_entries.flow
        step = await manager.async_init(DOMAIN, context={"source": "user"})
        # The zone flow only validates its own name field; tank-binding
        # validation lives in the subentry flow (test_zone_subentry_fence).
        blank = await manager.async_configure(step["flow_id"], {"zone_name": "  "})
        self.assertEqual(blank["errors"], {"zone_name": "blank_name"})
        self.assertEqual(self.hass.config_entries.async_entries(DOMAIN), [])