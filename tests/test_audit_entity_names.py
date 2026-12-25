"""Zone device and projection naming on real isolated Core entities."""

from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

import test_zone_aggregates as aggregates
from custom_components.uninus_water_control.inventory import DOMAIN


class TestAuditZoneDeviceNames(aggregates.ZoneAggregateTest):
    # Reuse only the zone harness; the aggregate assertions live in their file.
    test_aggregates_exist_on_zone_device_without_subentry = None
    test_counts_follow_source_and_output_states = None
    test_tank_count_follows_subentry_additions = None
    test_alarm_count_and_summary_follow_level_alarms = None

    async def test_zone_device_names_drop_the_tank_prefix(self):
        entry = await self.setup_zone()
        depth = self.register_depth("zone-names", object_id="zone_names")
        self.set_depth(depth.entity_id, "1.2", "m")
        tank_id, _out = self.add_tank_with_output(
            entry, aggregates.ULID_A, "Tank A", depth.entity_id, "zone_names_out")
        await self.settle()
        registry = er.async_get(self.hass)
        # The tank level and the manual status live on the tank device — the
        # device name already carries the tank, so generated names must not
        # repeat it.
        level_id = registry.async_get_entity_id("sensor", DOMAIN, tank_id)
        self.assertIsNotNone(level_id)
        state = self.hass.states.get(level_id)
        self.assertEqual(state.attributes["friendly_name"], "Tank A water level")
        self.assertEqual(registry.async_get(level_id).original_name, "water level")
        # ManualStatus naming follows the same selection; its roles only exist
        # once saved manual bindings enroll them, which this harness does not.

    async def test_zone_projection_names_drop_the_tank_prefix(self):
        entry = await self.setup_zone()
        depth = self.register_depth("zone-names2", object_id="zone_names2")
        self.set_depth(depth.entity_id, "1.2", "m")
        tank_id, _out = self.add_tank_with_output(
            entry, aggregates.ULID_A, "Tank A", depth.entity_id, "zone_names2_out")
        await self.settle()
        manager = self.hass.config_entries.options
        menu = await manager.async_init(entry.entry_id)
        form = await manager.async_configure(menu["flow_id"], {"next_step_id": "zone_parameters"})
        saved = await manager.async_configure(form["flow_id"], {
            "refill_enabled": True, "refill_lower_m": 0.5, "refill_upper_m": 1.5,
            "refill_delay_seconds": 0, "alarm_lower_m": 1.0, "low_alarm_enabled": True})
        self.assertEqual(saved["type"], FlowResultType.CREATE_ENTRY, saved)
        await self.settle()
        registry = er.async_get(self.hass)
        for domain, unique, want in (
                ("sensor", f"{tank_id}_refill_preview", "Tank A refill threshold preview"),
                ("binary_sensor", f"{tank_id}_low_level_alarm", "Tank A low-level alarm preview")):
            entity_id = registry.async_get_entity_id(domain, DOMAIN, unique)
            self.assertIsNotNone(entity_id, unique)
            self.assertEqual(
                self.hass.states.get(entity_id).attributes["friendly_name"], want)