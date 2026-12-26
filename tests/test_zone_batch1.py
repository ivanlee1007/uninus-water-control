"""Batch 1 of the v0.18 roadmap: zone rename, native tank scale, band error.

- The zone entry reconfigure renames the entry title and its device; an
  unchanged name completes without a reload.
- The tank subentry flow carries an optional display scale natively, so a zone
  can store a refill band without ever touching the card.
- The zone Options writer's band rule surfaces an explicit per-field error
  (``refill_band_exceeds_tank_scale``) instead of the opaque ``invalid_parameters``.
"""

import unittest

from homeassistant.config_entries import ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr

import test_native_water_control as native
import test_zone_entry_phase2 as phase2
from custom_components.uninus_water_control.config_flow import (
    TankSubentryFlowHandler, WaterControlConfigFlow,
)
from custom_components.uninus_water_control.inventory import DOMAIN, SUBENTRY_TYPE_TANK, ZONE_ENTRY_MODEL


class ZoneBatch1Test(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = native.NativeWaterControlTest.asyncSetUp
    set_depth = native.NativeWaterControlTest.set_depth
    setup_zone = phase2.ZoneEntryPhase2Test.setup_zone
    add_tank = phase2.ZoneEntryPhase2Test.add_tank
    add_tank_record = phase2.ZoneEntryPhase2Test.add_tank_record
    settle = phase2.ZoneEntryPhase2Test.settle

    def zone_flow(self, entry):
        flow = WaterControlConfigFlow()
        flow.hass = self.hass
        flow.handler = DOMAIN
        flow.context = {"source": "reconfigure", "entry_id": entry.entry_id}
        return flow

    def tank_flow(self, entry, context):
        flow = TankSubentryFlowHandler()
        flow.hass = self.hass
        flow.handler = (entry.entry_id, SUBENTRY_TYPE_TANK)
        flow.context = context
        return flow

    async def wait_loaded(self, entry_id, timeout=15):
        entry = self.hass.config_entries.async_get_entry(entry_id)
        for _ in range(timeout):
            if entry is not None and entry.state is ConfigEntryState.LOADED:
                return entry
            await self.settle()
        self.fail("entry never reached LOADED")

    # ------------------------------------------------------------- reconfigure

    async def test_reconfigure_renames_entry_and_device(self):
        entry = await self.setup_zone("West Zone")
        flow = self.zone_flow(entry)
        shown = await flow.async_step_reconfigure()
        self.assertEqual(shown["type"], FlowResultType.FORM, shown)
        self.assertEqual(shown["step_id"], "reconfigure")
        done = await flow.async_step_reconfigure({"zone_name": "West District"})
        self.assertEqual(done["type"], FlowResultType.ABORT, done)
        self.assertEqual(done["reason"], "reconfigure_successful")
        entry = await self.wait_loaded(entry.entry_id)
        self.assertEqual(entry.title, "West District")
        # The model marker and every other data key survive a rename untouched.
        self.assertEqual(entry.data.get("model"), ZONE_ENTRY_MODEL)
        device = dr.async_get(self.hass).async_get_device(identifiers={(DOMAIN, entry.entry_id)})
        self.assertIsNotNone(device)
        self.assertEqual(device.name, "West District")

    async def test_reconfigure_blank_name_returns_form_error(self):
        entry = await self.setup_zone("West Zone")
        flow = self.zone_flow(entry)
        rejected = await flow.async_step_reconfigure({"zone_name": "   "})
        self.assertEqual(rejected["type"], FlowResultType.FORM, rejected)
        self.assertEqual(rejected["errors"], {"zone_name": "blank_name"})

    async def test_reconfigure_unchanged_name_completes_without_writes(self):
        entry = await self.setup_zone("West Zone")
        flow = self.zone_flow(entry)
        done = await flow.async_step_reconfigure({"zone_name": "West Zone"})
        self.assertEqual(done["type"], FlowResultType.ABORT, done)
        self.assertEqual(done["reason"], "reconfigure_successful")
        entry = await self.wait_loaded(entry.entry_id)
        self.assertEqual(entry.title, "West Zone")

    # ------------------------------------------------------- native tank scale

    async def test_subentry_forms_carry_the_scale_field(self):
        entry = await self.setup_zone("West Zone")
        created = await self.tank_flow(entry, {"source": "user"}).async_step_user()
        self.assertEqual(created["type"], FlowResultType.FORM, created)
        names = [str(key) for key in created["data_schema"].schema]
        self.assertIn("scale_max_m", names)
        tank_id = self.add_tank_record(entry, "Tank A", "sensor.depth", scale_max_m=2.5)
        await self.settle()
        shown = await self.tank_flow(entry, {"source": "reconfigure", "subentry_id": tank_id}).async_step_reconfigure()
        self.assertEqual(shown["type"], FlowResultType.FORM, shown)
        names = [str(key) for key in shown["data_schema"].schema]
        self.assertIn("scale_max_m", names)

    async def test_subentry_form_rejects_non_positive_scale(self):
        entry = await self.setup_zone("West Zone")
        rejected = await self.tank_flow(entry, {"source": "user"}).async_step_user(
            {"tank_name": "Tank A", "level_sensor": "sensor.depth", "scale_max_m": 0})
        self.assertEqual(rejected["type"], FlowResultType.FORM, rejected)
        self.assertEqual(rejected["errors"], {"scale_max_m": "invalid_scale"})

    async def test_subentry_forms_carry_the_refill_runtime_field(self):
        entry = await self.setup_zone("West Zone")
        created = await self.tank_flow(entry, {"source": "user"}).async_step_user()
        self.assertEqual(created["type"], FlowResultType.FORM, created)
        names = [str(key) for key in created["data_schema"].schema]
        self.assertIn("refill_runtime_seconds", names)

    async def test_subentry_form_rejects_out_of_range_refill_runtime(self):
        entry = await self.setup_zone("West Zone")
        rejected = await self.tank_flow(entry, {"source": "user"}).async_step_user(
            {"tank_name": "Tank A", "level_sensor": "sensor.depth", "refill_runtime_seconds": 99999})
        self.assertEqual(rejected["type"], FlowResultType.FORM, rejected)
        self.assertEqual(rejected["errors"], {"refill_runtime_seconds": "invalid_refill_runtime"})

    async def test_subentry_reconfigure_persists_refill_runtime(self):
        entry = await self.setup_zone("West Zone")
        tank_id = self.add_tank_record(entry, "Tank A", "sensor.depth")
        await self.settle()
        done = await self.tank_flow(
            entry, {"source": "reconfigure", "subentry_id": tank_id}).async_step_reconfigure(
            {"tank_name": "Tank A", "level_sensor": "sensor.depth", "refill_runtime_seconds": 7200})
        self.assertEqual(done["type"], FlowResultType.ABORT, done)
        entry = await self.wait_loaded(entry.entry_id)
        self.assertEqual(entry.subentries[tank_id].data.get("refill_runtime_seconds"), 7200)

    # -------------------------------------------------- band rule, explicitly

    async def test_band_error_is_explicit_then_scale_unblocks_the_save(self):
        entry = await self.setup_zone("West Zone")
        tank_id = await self.add_tank(entry, "Tank A", "sensor.depth")
        await self.settle()

        async def submit_policy():
            manager = self.hass.config_entries.options
            menu = await manager.async_init(entry.entry_id)
            form = await manager.async_configure(menu["flow_id"], {"next_step_id": "zone_parameters"})
            self.assertEqual(form["type"], FlowResultType.FORM, form)
            return form["flow_id"], await manager.async_configure(form["flow_id"], {
                "refill_enabled": True, "refill_lower_m": 0.5, "refill_upper_m": 1.5,
                "refill_delay_seconds": 0})

        flow_id, rejected = await submit_policy()
        self.assertEqual(rejected["type"], FlowResultType.FORM, rejected)
        # The opaque base error is gone: the field and the reason name the fix.
        self.assertEqual(rejected["errors"], {"refill_upper_m": "refill_band_exceeds_tank_scale"})
        self.hass.config_entries.options.async_abort(flow_id)

        # Set the scale natively through the tank subentry reconfigure…
        done = await self.tank_flow(
            entry, {"source": "reconfigure", "subentry_id": tank_id}).async_step_reconfigure(
            {"tank_name": "Tank A", "level_sensor": "sensor.depth", "scale_max_m": 2.5})
        self.assertEqual(done["type"], FlowResultType.ABORT, done)
        self.assertEqual(done["reason"], "reconfigure_successful")
        entry = await self.wait_loaded(entry.entry_id)
        self.assertEqual(entry.subentries[tank_id].data.get("scale_max_m"), 2.5)

        # …then the very same policy save commits without the card.
        _, saved = await submit_policy()
        self.assertEqual(saved["type"], FlowResultType.CREATE_ENTRY, saved)
        entry = await self.wait_loaded(entry.entry_id)
        self.assertEqual(entry.options["zone_policy"]["refill"], [0.5, 1.5])


if __name__ == "__main__":
    unittest.main()