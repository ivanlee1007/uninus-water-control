"""Phase 6: the echoed-identity fence on the native tank subentry flow.

Port of the retired merged-flow fence contract (assert_echoed_level_identity
in test_native_water_control) to the new model: the subentry form must
re-echo the selected level sensor identity, refuse a stale or recycled
entity_id with level_source_changed instead of binding whatever registry
row now holds that name, and commit the exact validated identity. The
legacy options-flow variants stay covered by the base suite.
"""

import unittest

from homeassistant.config_entries import ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

import test_native_water_control as native
from custom_components.uninus_water_control.config_flow import TankSubentryFlowHandler
from custom_components.uninus_water_control.inventory import DOMAIN, SUBENTRY_TYPE_TANK, ZONE_ENTRY_MODEL


class ZoneSubentryFenceTest(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = native.NativeWaterControlTest.asyncSetUp
    register_depth = native.NativeWaterControlTest.register_depth
    set_depth = native.NativeWaterControlTest.set_depth
    suggested_level = native.NativeWaterControlTest.suggested_level
    assert_level = native.NativeWaterControlTest.assert_level
    owned_entities = native.NativeWaterControlTest.owned_entities

    async def setup_zone(self, name="West Zone"):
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

    def tank_flow(self, entry, context):
        flow = TankSubentryFlowHandler()
        flow.hass = self.hass
        flow.handler = (entry.entry_id, SUBENTRY_TYPE_TANK)
        flow.context = context
        return flow

    async def settle(self):
        await self.hass.async_block_till_done()
        await self.hass.async_block_till_done()

    def swap_under_the_form(self, source):
        """Rename the source away and plant a replacement under its name."""
        registry = er.async_get(self.hass)
        moved = registry.async_update_entity(source.entity_id, new_entity_id="sensor.original_depth")
        self.assertEqual(moved.id, source.id)
        self.hass.states.async_remove(source.entity_id)
        replacement = self.register_depth("replacement")
        self.assertNotEqual(replacement.id, source.id)
        self.set_depth(moved.entity_id, "1.5", "m")
        self.set_depth(replacement.entity_id, "9", "m")
        return moved, replacement

    async def test_add_tank_fence_refuses_recycled_identity(self):
        entry = await self.setup_zone()
        source = self.register_depth("original")
        self.set_depth(source.entity_id, "1.5", "m")
        flow = self.tank_flow(entry, {"source": "user"})
        fields = {"tank_name": "Corrected tank", "level_sensor": source.entity_id}
        invalid = await flow.async_step_user(fields | {"tank_name": " "})
        self.assertEqual(invalid["type"], FlowResultType.FORM, invalid)
        self.assertEqual(invalid["errors"], {"tank_name": "blank_name"})
        self.assertEqual(self.suggested_level(invalid), source.entity_id)
        original_subentries = set(entry.subentries)
        original_projections = {row.unique_id for row in self.owned_entities(entry)}
        moved, _replacement = self.swap_under_the_form(source)

        # Correcting only the name must never bind the recycled name, and the
        # forged stale selector value stays refused with the first identity.
        for _ in range(2):
            rejected = await flow.async_step_user(fields)
            await self.settle()
            self.assertNotEqual(rejected["type"], FlowResultType.CREATE_ENTRY, rejected)
            self.assertEqual(rejected["errors"], {"level_sensor": "level_source_changed"})
            self.assertEqual(self.suggested_level(rejected), None)
            self.assertEqual(set(entry.subentries), original_subentries)
            self.assertEqual({row.unique_id for row in self.owned_entities(entry)}, original_projections)

        corrected = await flow.async_step_user(fields | {"level_sensor": moved.entity_id})
        self.assertEqual(corrected["type"], FlowResultType.CREATE_ENTRY, corrected)
        await self.hass.config_entries.subentries.async_finish_flow(flow, corrected)
        await self.settle()
        self.assertEqual(len(entry.subentries), len(original_subentries) + 1)
        tank_id, = set(entry.subentries) - original_subentries
        self.assertEqual(entry.subentries[tank_id].data["level_sensor_registry_id"], source.id)
        projection, = (row for row in self.owned_entities(entry) if row.unique_id == tank_id)
        self.assert_level(projection.entity_id, 1.5)

    async def test_reconfigure_fence_refuses_recycled_identity(self):
        entry = await self.setup_zone()
        source = self.register_depth("original")
        self.set_depth(source.entity_id, "1.5", "m")
        flow = self.tank_flow(entry, {"source": "user"})
        created = await flow.async_step_user(
            {"tank_name": "Tank A", "level_sensor": source.entity_id})
        self.assertEqual(created["type"], FlowResultType.CREATE_ENTRY, created)
        await self.hass.config_entries.subentries.async_finish_flow(flow, created)
        await self.settle()
        tank_id, = entry.subentries
        # The zone entry also owns the master switch, zone aggregates, and
        # per-tank fault/alarm rows; the tank's level projection is the
        # subentry-bound sensor row (no roles or thresholds here, so it is
        # the only one).
        projection, = (row for row in self.owned_entities(entry)
                       if row.domain == "sensor" and row.config_subentry_id is not None)
        self.assert_level(projection.entity_id, 1.5)

        reconfigure = self.tank_flow(
            entry, {"source": "reconfigure", "subentry_id": tank_id})
        shown = await reconfigure.async_step_reconfigure()
        self.assertEqual(shown["type"], FlowResultType.FORM, shown)
        self.assertEqual(self.suggested_level(shown), source.entity_id)
        moved, _replacement = self.swap_under_the_form(source)

        fields = {"tank_name": "Renamed tank", "level_sensor": source.entity_id}
        for _ in range(2):
            rejected = await reconfigure.async_step_reconfigure(fields)
            await self.settle()
            self.assertNotEqual(rejected["type"], FlowResultType.ABORT, rejected)
            self.assertEqual(rejected["type"], FlowResultType.FORM, rejected)
            self.assertEqual(rejected["errors"], {"level_sensor": "level_source_changed"})
            # The drifted name is never re-suggested: capture() nulls any
            # echo whose registry identity moved, so the user must pick the
            # source again explicitly while the stored identity is retained.
            self.assertEqual(self.suggested_level(rejected), None)
            self.assertEqual(entry.subentries[tank_id].data["level_sensor_registry_id"], source.id)

        corrected = await reconfigure.async_step_reconfigure(fields | {"level_sensor": moved.entity_id})
        self.assertEqual(corrected["type"], FlowResultType.ABORT, corrected)
        self.assertEqual(corrected["reason"], "reconfigure_successful")
        await self.settle()
        self.assertEqual(entry.subentries[tank_id].data["level_sensor_registry_id"], source.id)
        self.assertEqual(entry.subentries[tank_id].data["level_sensor"], moved.entity_id)
        self.assertEqual(entry.state, ConfigEntryState.LOADED, entry.state)
        projection, = (row for row in self.owned_entities(entry) if row.unique_id == tank_id)
        self.assert_level(projection.entity_id, 1.5)


if __name__ == "__main__":
    unittest.main()