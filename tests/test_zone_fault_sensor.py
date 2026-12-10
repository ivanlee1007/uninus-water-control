"""Tank fault binary_sensor: existence, subentry binding, health surface.

The sensor is read-only and zone-entry only. ON means the engine reports an
unhealthy role status, or the bound level source is unavailable/unknown —
reported even while the tank is unarmed.
"""
import unittest

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

import legacy_entry
import test_native_water_control as native
import test_zone_auto_ulid as ulid

ULID = ulid.ULID


class ZoneFaultSensorTest(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = native.NativeWaterControlTest.asyncSetUp
    set_depth = native.NativeWaterControlTest.set_depth
    register_depth = native.NativeWaterControlTest.register_depth
    setup_zone = ulid.ZoneAutoUlidTest.setup_zone
    add_ulid_tank = ulid.ZoneAutoUlidTest.add_ulid_tank
    settle = ulid.ZoneAutoUlidTest.settle
    auto_request = ulid.ZoneAutoUlidTest.auto_request

    def fault_row(self, entry, tank_id):
        registry = er.async_get(self.hass)
        return next((r for r in er.async_entries_for_config_entry(registry, entry.entry_id)
                     if r.domain == "binary_sensor" and r.unique_id == f"{tank_id}_fault"), None)

    async def test_fault_entity_exists_bound_to_subentry(self):
        entry = await self.setup_zone()
        source = self.register_depth("fault-a", object_id="fault_a")
        self.set_depth(source.entity_id, "1.2", "m")
        registry = er.async_get(self.hass)
        output = registry.async_get_or_create(
            "switch", "p4_synthetic", "fault_out", suggested_object_id="fault_out")
        self.hass.states.async_set(output.entity_id, "off")
        tank_id = self.add_ulid_tank(entry, "Tank A", source.entity_id, output.entity_id, output)
        await self.settle()
        row = self.fault_row(entry, tank_id)
        self.assertIsNotNone(row, "tank lacks the fault binary_sensor")
        self.assertEqual(row.config_subentry_id, tank_id)
        self.assertEqual(self.hass.states.get(row.entity_id).attributes.get("device_class"), "problem")
        self.assertEqual(self.hass.states.get(row.entity_id).state, "off")

    async def test_source_unavailable_reports_fault_even_unarmed(self):
        entry = await self.setup_zone()
        source = self.register_depth("fault-b", object_id="fault_b")
        self.set_depth(source.entity_id, "1.2", "m")
        registry = er.async_get(self.hass)
        output = registry.async_get_or_create(
            "switch", "p4_synthetic", "fault_b_out", suggested_object_id="fault_b_out")
        self.hass.states.async_set(output.entity_id, "off")
        tank_id = self.add_ulid_tank(entry, "Tank B", source.entity_id, output.entity_id, output)
        await self.settle()
        row = self.fault_row(entry, tank_id)
        self.assertIsNotNone(row)
        self.assertEqual(self.hass.states.get(row.entity_id).state, "off")
        self.hass.states.async_set(source.entity_id, STATE_UNAVAILABLE)
        await self.settle()
        self.assertEqual(self.hass.states.get(row.entity_id).state, "on")
        self.set_depth(source.entity_id, "1.2", "m")
        await self.settle()
        self.assertEqual(self.hass.states.get(row.entity_id).state, "off")

    async def test_armed_healthy_stays_off_and_policy_commit_keeps_entity(self):
        entry = await self.setup_zone()
        source = self.register_depth("fault-c", object_id="fault_c")
        self.set_depth(source.entity_id, "2.0", "m")
        registry = er.async_get(self.hass)
        output = registry.async_get_or_create(
            "switch", "p4_synthetic", "fault_c_out", suggested_object_id="fault_c_out")
        self.hass.states.async_set(output.entity_id, "off")
        tank_id = self.add_ulid_tank(entry, "Tank C", source.entity_id, output.entity_id, output)
        await self.settle()

        manager = self.hass.config_entries.options
        menu = await manager.async_init(entry.entry_id)
        form = await manager.async_configure(menu["flow_id"], {"next_step_id": "zone_parameters"})
        saved = await manager.async_configure(form["flow_id"], {
            "refill_enabled": True, "refill_lower_m": 0.5, "refill_upper_m": 1.5,
            "refill_delay_seconds": 0})
        self.assertEqual(saved["type"], FlowResultType.CREATE_ENTRY, saved)

        # The fault row survives the Options commit (reconcile prune-safe).
        row = self.fault_row(entry, tank_id)
        self.assertIsNotNone(row)
        self.assertEqual(self.hass.states.get(row.entity_id).state, "off")

        # Arm at a healthy level: no demand, and no false fault.
        armed = await self.auto_request(entry, tank_id=ULID, enabled=True, cutoff_confirmed=True)
        self.assertTrue(armed["success"], armed)
        await self.settle()
        self.assertEqual(self.hass.states.get(output.entity_id).state, "off")
        self.assertEqual(self.hass.states.get(row.entity_id).state, "off")

    async def test_legacy_entry_gets_no_fault_entity(self):
        entry = await legacy_entry.add_legacy_entry(
            self.hass, zone_name="Old zone", tank_name="Old tank", level_sensor="sensor.depth")
        registry = er.async_get(self.hass)
        rows = [r for r in er.async_entries_for_config_entry(registry, entry.entry_id)
                if (r.unique_id or "").endswith("_fault")]
        self.assertEqual(rows, [])


if __name__ == "__main__":
    unittest.main()