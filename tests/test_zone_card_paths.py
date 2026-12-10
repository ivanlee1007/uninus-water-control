"""Phase 4 backend: the card's settings transport on a zone entry.

config_save lands zone thresholds in the Options policy and tank scales in
the subentry data (no CAS Store write); topology_get projects the subentry
inventory read-only; topology_save stays closed to the native surface.
"""

import unittest
from uuid import uuid4

from homeassistant.config_entries import ConfigEntryState, ConfigSubentry
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

import test_native_water_control as native
from water_settings_ws import compare, settings_client
from custom_components.uninus_water_control.inventory import DOMAIN, SUBENTRY_TYPE_TANK, ZONE_ENTRY_MODEL
from custom_components.uninus_water_control.settings import ZONE_POLICY


class ZoneCardPathTest(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = native.NativeWaterControlTest.asyncSetUp
    set_depth = native.NativeWaterControlTest.set_depth
    register_depth = native.NativeWaterControlTest.register_depth

    # ---------------------------------------------------------------- helpers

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

    def add_tank_record(self, entry, name, level_sensor, **data):
        subentry_id = uuid4().hex
        registry = er.async_get(self.hass)
        payload = {"name": name, "level_sensor": level_sensor}
        if (row := registry.async_get(level_sensor)) is not None:
            payload["level_sensor_registry_id"] = row.id
        payload.update(data)
        self.hass.config_entries.async_add_subentry(entry, ConfigSubentry(
            subentry_id=subentry_id, subentry_type=SUBENTRY_TYPE_TANK, title=name, data=payload,
            unique_id=subentry_id))
        return subentry_id

    async def settle(self):
        await self.hass.async_block_till_done()
        await self.hass.async_block_till_done()

    async def rpc(self, entry, command, **fields):
        request, _ = await settings_client(self.hass, entry)
        return await request(command, **fields)

    async def save(self, entry, view, changes):
        return await self.rpc(entry, "save", **compare(view), changes=changes)

    # ----------------------------------------------------------------- tests

    async def test_card_zone_threshold_save_lands_in_options(self):
        entry = await self.setup_zone()
        source = self.register_depth("card-a", object_id="card_a")
        self.add_tank_record(entry, "Tank A", source.entity_id, scale_max_m=3.0)
        await self.settle()
        view = (await self.rpc(entry, "get"))["result"]
        saved = await self.save(entry, view, {"zones": [
            {"id": entry.entry_id, "alarm_lower_m": 1.0, "low_alarm_enabled": True}]})
        self.assertTrue(saved["success"], saved)
        result = saved["result"]
        self.assertEqual(entry.options[ZONE_POLICY]["alarm"], [1.0, 0])
        zone, = result["zones"]
        self.assertEqual(zone["id"], entry.entry_id)
        self.assertEqual(zone["alarm"], [1.0, 0])
        self.assertTrue(zone["low_alarm_enabled"])
        # The revision moves with the Options commit; bindings did not move.
        self.assertNotEqual(result["revision"], view["revision"])
        self.assertEqual(result["source_snapshot"], view["source_snapshot"])
        # No CAS Store image is written for a zone entry.
        self.assertIsNone(entry.runtime_data.settings.data)

    async def test_card_scale_save_lands_in_subentry_data_and_clears(self):
        entry = await self.setup_zone()
        source = self.register_depth("card-b", object_id="card_b")
        tank_id = self.add_tank_record(entry, "Tank A", source.entity_id, scale_max_m=3.0)
        await self.settle()
        view = (await self.rpc(entry, "get"))["result"]
        saved = await self.save(entry, view, {"tanks": [{"id": tank_id, "scale_max_m": 2.5}]})
        self.assertTrue(saved["success"], saved)
        self.assertEqual(entry.subentries[tank_id].data["scale_max_m"], 2.5)
        tank, = saved["result"]["zones"][0]["tanks"]
        self.assertEqual(tank["scale_max_m"], 2.5)
        # A null scale clears the subentry key.
        view = saved["result"]
        cleared = await self.save(entry, view, {"tanks": [{"id": tank_id, "scale_max_m": None}]})
        self.assertTrue(cleared["success"], cleared)
        self.assertNotIn("scale_max_m", entry.subentries[tank_id].data)
        tank, = cleared["result"]["zones"][0]["tanks"]
        self.assertIsNone(tank["scale_max_m"])
        self.assertIsNone(entry.runtime_data.settings.data)

    async def test_card_band_and_shrink_rules_hold(self):
        entry = await self.setup_zone()
        source = self.register_depth("card-c", object_id="card_c")
        tank_id = self.add_tank_record(entry, "Tank A", source.entity_id, scale_max_m=3.0)
        await self.settle()
        view = (await self.rpc(entry, "get"))["result"]
        # A band wider than the only tank's scale is refused.
        refused = await self.save(entry, view, {"zones": [{"id": entry.entry_id, "refill": [1.0, 4.0]}]})
        self.assertFalse(refused["success"], refused)
        self.assertEqual(refused["error"]["code"], "invalid_format")
        # A band that fits, then a shrink cutting through it, is refused.
        fitted = await self.save(entry, view, {"zones": [{"id": entry.entry_id, "refill": [1.0, 2.0]}]})
        self.assertTrue(fitted["success"], fitted)
        shrink = await self.save(entry, fitted["result"], {"tanks": [{"id": tank_id, "scale_max_m": 1.5}]})
        self.assertFalse(shrink["success"], shrink)
        self.assertEqual(shrink["error"]["code"], "invalid_format")
        # A shrink that stays above the band upper bound is fine.
        kept = await self.save(entry, fitted["result"], {"tanks": [{"id": tank_id, "scale_max_m": 2.5}]})
        self.assertTrue(kept["success"], kept)

    async def test_card_foreign_and_stale_edits_are_refused(self):
        entry = await self.setup_zone()
        source = self.register_depth("card-d", object_id="card_d")
        self.add_tank_record(entry, "Tank A", source.entity_id, scale_max_m=3.0)
        await self.settle()
        view = (await self.rpc(entry, "get"))["result"]
        foreign_zone = await self.save(entry, view, {"zones": [{"id": uuid4().hex, "alarm_lower_m": 1.0}]})
        self.assertFalse(foreign_zone["success"], foreign_zone)
        self.assertEqual(foreign_zone["error"]["code"], "invalid_format")
        foreign_tank = await self.save(entry, view, {"tanks": [{"id": uuid4().hex, "scale_max_m": 2.0}]})
        self.assertFalse(foreign_tank["success"], foreign_tank)
        self.assertEqual(foreign_tank["error"]["code"], "invalid_format")
        saved = await self.save(entry, view, {"zones": [{"id": entry.entry_id, "alarm_lower_m": 1.0}]})
        self.assertTrue(saved["success"], saved)
        stale = await self.save(entry, view, {"zones": [{"id": entry.entry_id, "alarm_lower_m": 2.0}]})
        self.assertFalse(stale["success"], stale)
        self.assertEqual(stale["error"]["code"], "stale_revision")

    async def test_topology_get_projects_subentries_and_save_stays_closed(self):
        entry = await self.setup_zone()
        source = self.register_depth("card-e", object_id="card_e")
        tank_id = self.add_tank_record(entry, "Tank A", source.entity_id, scale_max_m=3.0)
        await self.settle()
        view = (await self.rpc(entry, "topology_get", type="uninus_water_control/topology_get"))["result"]
        self.assertEqual(view["version"], 1)
        self.assertEqual(view["entry_id"], entry.entry_id)
        zone, = view["zones"]
        self.assertEqual(zone["id"], entry.entry_id)
        self.assertEqual(zone["name"], "West Zone")
        tank, = zone["tanks"]
        self.assertEqual(tank["id"], tank_id)
        self.assertEqual(tank["name"], "Tank A")
        self.assertEqual(tank["level_sensor"]["registry_id"], source.id)
        saved = await self.rpc(entry, "topology_save", type="uninus_water_control/topology_save",
                               **compare(view), zones=[], remove={}, changes={})
        self.assertFalse(saved["success"], saved)
        self.assertEqual(saved["error"]["code"], "topology_not_enrolled")


if __name__ == "__main__":
    unittest.main()