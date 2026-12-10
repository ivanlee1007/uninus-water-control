"""Zone aggregate entities: live counts and the alarm summary on the zone device.

Batch 3 of the roadmap — tank/refilling/alarm/unavailable counts plus
``zone_alarm_active``. All derived event-driven (no polling); legacy entries
get none of them.
"""
import unittest

from homeassistant.config_entries import ConfigEntryState, ConfigSubentry
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

import legacy_entry
import test_native_water_control as native
from custom_components.uninus_water_control.inventory import DOMAIN, SUBENTRY_TYPE_TANK, ZONE_ENTRY_MODEL

ULID_A = "01M9FHCFDA3Y26NRXJHQDQCQ0P"  # Crockford base32, the shape of a real subentry id
ULID_B = "01M9FJ9R7Z3K8QW4XY2V6T5S4R"


class ZoneAggregateTest(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = native.NativeWaterControlTest.asyncSetUp
    set_depth = native.NativeWaterControlTest.set_depth
    register_depth = native.NativeWaterControlTest.register_depth

    async def setup_zone(self, name="Agg Zone"):
        manager = self.hass.config_entries.flow
        result = await manager.async_init(DOMAIN, context={"source": "user"})
        self.assertEqual(result["type"], FlowResultType.FORM, result)
        result = await manager.async_configure(result["flow_id"], {"zone_name": name})
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY, result)
        await self.hass.async_block_till_done()
        entry = result["result"]
        self.assertEqual(entry.state, ConfigEntryState.LOADED, entry.state)
        self.assertEqual(entry.data.get("model"), ZONE_ENTRY_MODEL)
        return entry

    def add_tank(self, entry, ulid, name, level_sensor, switch_entity, switch_row):
        registry = er.async_get(self.hass)
        source = registry.async_get(level_sensor)
        payload = {
            "name": name,
            "level_sensor": level_sensor,
            "level_sensor_registry_id": source.id if source else None,
            "refill_switch": switch_entity,
            "refill_switch_registry_id": switch_row.id,
            "scale_max_m": 2.5,
        }
        self.hass.config_entries.async_add_subentry(entry, ConfigSubentry(
            subentry_id=ulid, subentry_type=SUBENTRY_TYPE_TANK, title=name, data=payload,
            unique_id=ulid))
        return ulid

    def add_tank_with_output(self, entry, ulid, name, depth_id, object_id):
        registry = er.async_get(self.hass)
        output = registry.async_get_or_create(
            "switch", "p4_synthetic", object_id, suggested_object_id=object_id)
        self.hass.states.async_set(output.entity_id, "off")
        tank_id = self.add_tank(entry, ulid, name, depth_id, output.entity_id, output)
        return tank_id, output.entity_id

    async def settle(self):
        await self.hass.async_block_till_done()
        await self.hass.async_block_till_done()

    def agg_row(self, entry, suffix):
        registry = er.async_get(self.hass)
        return next((r for r in er.async_entries_for_config_entry(registry, entry.entry_id)
                     if (r.unique_id or "").endswith(suffix)), None)

    def agg_state(self, entry, suffix):
        row = self.agg_row(entry, suffix)
        self.assertIsNotNone(row, suffix)
        return self.hass.states.get(row.entity_id)

    async def test_aggregates_exist_on_zone_device_without_subentry(self):
        entry = await self.setup_zone()
        depth_a = self.register_depth("agg-a", object_id="agg_a")
        self.set_depth(depth_a.entity_id, "1.2", "m")
        self.add_tank_with_output(entry, ULID_A, "Tank A", depth_a.entity_id, "agg_out_a")
        await self.settle()

        zone_id = entry.runtime_data.settings.zones[0]["id"]
        rows = []
        for suffix, domain in (("_tank_count", "sensor"), ("_refilling_count", "sensor"),
                               ("_alarm_count", "sensor"), ("_unavailable_count", "sensor"),
                               ("_zone_alarm_active", "binary_sensor")):
            row = self.agg_row(entry, suffix)
            self.assertIsNotNone(row, f"missing aggregate {suffix}")
            self.assertEqual(row.unique_id, f"{zone_id}{suffix}")
            self.assertEqual(row.domain, domain)
            self.assertIsNone(row.config_subentry_id, "aggregates are entry-level, not per-tank")
            rows.append(row)

        devices = {row.device_id for row in rows}
        self.assertEqual(len(devices), 1, "all aggregates share the zone device")
        self.assertIsNotNone(rows[0].device_id)

        self.assertEqual(self.agg_state(entry, "_tank_count").state, "1")
        self.assertEqual(self.agg_state(entry, "_refilling_count").state, "0")
        self.assertEqual(self.agg_state(entry, "_alarm_count").state, "0")
        self.assertEqual(self.agg_state(entry, "_unavailable_count").state, "0")
        self.assertEqual(self.agg_state(entry, "_zone_alarm_active").state, "off")
        self.assertEqual(
            self.agg_state(entry, "_tank_count").attributes.get("state_class"), "measurement")
        self.assertEqual(
            self.agg_state(entry, "_zone_alarm_active").attributes.get("device_class"), "problem")

    async def test_counts_follow_source_and_output_states(self):
        entry = await self.setup_zone()
        depth_a = self.register_depth("agg-b", object_id="agg_b")
        self.set_depth(depth_a.entity_id, "1.2", "m")
        tank_a, out_a = self.add_tank_with_output(entry, ULID_A, "Tank A", depth_a.entity_id, "agg_b_out")
        await self.settle()

        # A dead source counts as unavailable — even with nothing armed.
        self.hass.states.async_set(depth_a.entity_id, STATE_UNAVAILABLE)
        await self.settle()
        self.assertEqual(self.agg_state(entry, "_unavailable_count").state, "1")
        self.assertEqual(self.agg_state(entry, "_tank_count").state, "1")
        self.set_depth(depth_a.entity_id, "1.2", "m")
        await self.settle()
        self.assertEqual(self.agg_state(entry, "_unavailable_count").state, "0")

        # Refilling follows the bound output entity, whichever mode turned it on.
        self.hass.states.async_set(out_a, "on")
        await self.settle()
        self.assertEqual(self.agg_state(entry, "_refilling_count").state, "1")
        self.hass.states.async_set(out_a, "off")
        await self.settle()
        self.assertEqual(self.agg_state(entry, "_refilling_count").state, "0")

    async def test_tank_count_follows_subentry_additions(self):
        entry = await self.setup_zone()
        depth_a = self.register_depth("agg-c", object_id="agg_c")
        self.set_depth(depth_a.entity_id, "1.2", "m")
        self.add_tank_with_output(entry, ULID_A, "Tank A", depth_a.entity_id, "agg_c_out")
        await self.settle()
        self.assertEqual(self.agg_state(entry, "_tank_count").state, "1")

        depth_b = self.register_depth("agg-d", object_id="agg_d")
        self.set_depth(depth_b.entity_id, "1.2", "m")
        self.add_tank_with_output(entry, ULID_B, "Tank B", depth_b.entity_id, "agg_d_out")
        await self.settle()
        self.assertEqual(self.agg_state(entry, "_tank_count").state, "2")

    async def test_alarm_count_and_summary_follow_level_alarms(self):
        entry = await self.setup_zone()
        depth_a = self.register_depth("agg-e", object_id="agg_e")
        self.set_depth(depth_a.entity_id, "1.2", "m")
        self.add_tank_with_output(entry, ULID_A, "Tank A", depth_a.entity_id, "agg_e_out")
        await self.settle()

        manager = self.hass.config_entries.options
        menu = await manager.async_init(entry.entry_id)
        form = await manager.async_configure(menu["flow_id"], {"next_step_id": "zone_parameters"})
        saved = await manager.async_configure(form["flow_id"], {
            "refill_enabled": True, "refill_lower_m": 0.5, "refill_upper_m": 1.5,
            "refill_delay_seconds": 0,
            "alarm_lower_m": 1.0, "low_alarm_enabled": True})
        self.assertEqual(saved["type"], FlowResultType.CREATE_ENTRY, saved)
        await self.settle()

        # The aggregates survive the Options commit (reconcile does not prune
        # zone-level rows).
        self.assertIsNotNone(self.agg_row(entry, "_alarm_count"))

        self.set_depth(depth_a.entity_id, "0.5", "m")
        await self.settle()
        alarm_row = self.agg_row(entry, "_alarm_count")
        low_alarm = er.async_get(self.hass).async_get_entity_id(
            "binary_sensor", DOMAIN, f"{ULID_A}_low_level_alarm")
        self.assertIsNotNone(low_alarm, "tank low alarm entity was never created")
        self.assertEqual(self.hass.states.get(low_alarm).state, "on", "tank low alarm must be on")
        self.assertEqual(self.agg_state(entry, "_alarm_count").state, "1")
        self.assertEqual(self.agg_state(entry, "_zone_alarm_active").state, "on")

        self.set_depth(depth_a.entity_id, "2.0", "m")
        await self.settle()
        self.assertEqual(self.agg_state(entry, "_alarm_count").state, "0")
        self.assertEqual(self.agg_state(entry, "_zone_alarm_active").state, "off")

    async def test_legacy_entry_gets_no_aggregates(self):
        entry = await legacy_entry.add_legacy_entry(
            self.hass, zone_name="Old zone", tank_name="Old tank", level_sensor="sensor.depth")
        registry = er.async_get(self.hass)
        rows = [r for r in er.async_entries_for_config_entry(registry, entry.entry_id)
                if (r.unique_id or "").endswith(("_tank_count", "_zone_alarm_active"))]
        self.assertEqual(rows, [])


if __name__ == "__main__":
    unittest.main()