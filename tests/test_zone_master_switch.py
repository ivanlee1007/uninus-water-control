"""Zone master switch: projection plumbing, entity surface, engine gate.

The flag lives in the Options zone policy (``auto_master``, default ON), is
exposed as a switch entity on the zone device (zone entries only), and the
engine zeroes every demand in ``_desired`` while it is off. Turning it back
on resumes ordinary hysteresis semantics — the same as the existing
disarm/re-arm behaviour. Card edits never carry the flag (stored-mode only).
"""
import unittest

from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

import legacy_entry
import test_native_water_control as native
import test_zone_auto_ulid as ulid
from custom_components.uninus_water_control.settings import (
    ZONE_POLICY, SettingsError, _merge_zone_pairs, _zone_pairs, _zone_rows,
)

ULID = ulid.ULID


class MasterProjectionTest(unittest.TestCase):
    """The Options projection carries auto_master end to end."""

    IDENT = "0" * 32

    def _row(self, **extra):
        row = {"id": self.IDENT, "refill": None, "alarm": None}
        row.update(extra)
        return row

    def test_rows_validate_and_project_master(self):
        rows = _zone_rows([self._row(auto_master=False)], stored=True)
        self.assertIs(rows[self.IDENT]["auto_master"], False)
        self.assertIs(_zone_pairs(rows[self.IDENT])["auto_master"], False)

    def test_master_defaults_on(self):
        rows = _zone_rows([self._row()], stored=True)
        pairs = _zone_pairs(rows[self.IDENT])
        # Absence means ON: readers gate with ``.get("auto_master", True)``,
        # and rows that never committed a master keep the v0.17.3 schema.
        self.assertNotIn("auto_master", pairs)
        self.assertIs(pairs.get("auto_master", True), True)

    def test_rows_reject_non_bool_master(self):
        with self.assertRaises(SettingsError):
            _zone_rows([self._row(auto_master="yes")], stored=True)

    def test_card_edits_cannot_carry_the_master(self):
        with self.assertRaises(SettingsError):
            _zone_rows([self._row(auto_master=False)], stored=False)

    def test_merge_validates_and_carries_master(self):
        current = _zone_pairs({})
        merged = _merge_zone_pairs(current, {"auto_master": False})
        self.assertIs(merged["auto_master"], False)
        # An edit that does not mention the master keeps the current value.
        merged = _merge_zone_pairs(merged, {"refill": [0.5, 1.5]})
        self.assertIs(merged["auto_master"], False)
        with self.assertRaises(SettingsError):
            _merge_zone_pairs(current, {"auto_master": "yes"})


class ZoneMasterSwitchTest(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = native.NativeWaterControlTest.asyncSetUp
    set_depth = native.NativeWaterControlTest.set_depth
    register_depth = native.NativeWaterControlTest.register_depth
    setup_zone = ulid.ZoneAutoUlidTest.setup_zone
    add_ulid_tank = ulid.ZoneAutoUlidTest.add_ulid_tank
    settle = ulid.ZoneAutoUlidTest.settle
    auto_request = ulid.ZoneAutoUlidTest.auto_request
    wait_state = ulid.ZoneAutoUlidTest.wait_state

    async def master_entity_id(self, entry):
        registry = er.async_get(self.hass)
        row = next((r for r in er.async_entries_for_config_entry(registry, entry.entry_id)
                    if r.domain == "switch" and r.unique_id == f"{entry.entry_id}_auto_master"), None)
        self.assertIsNotNone(row, "zone device lacks the master switch")
        return row.entity_id

    async def test_switch_exists_defaults_on_and_writes_options(self):
        entry = await self.setup_zone()
        entity_id = await self.master_entity_id(entry)
        self.assertEqual(self.hass.states.get(entity_id).state, "on")
        await self.hass.services.async_call(
            "switch", "turn_off", {"entity_id": entity_id}, blocking=True)
        await self.settle()
        self.assertIs(entry.options[ZONE_POLICY]["auto_master"], False)
        self.assertEqual(self.hass.states.get(entity_id).state, "off")
        await self.hass.services.async_call(
            "switch", "turn_on", {"entity_id": entity_id}, blocking=True)
        await self.settle()
        self.assertIs(entry.options[ZONE_POLICY]["auto_master"], True)
        self.assertEqual(self.hass.states.get(entity_id).state, "on")

    async def test_legacy_entries_get_no_master_switch(self):
        entry = await legacy_entry.add_legacy_entry(
            self.hass, zone_name="Old zone", tank_name="Old tank", level_sensor="sensor.depth")
        registry = er.async_get(self.hass)
        rows = [r for r in er.async_entries_for_config_entry(registry, entry.entry_id)
                if r.domain == "switch"]
        self.assertEqual(rows, [])

    async def test_master_off_zeroes_demand_and_on_resumes(self):
        entry = await self.setup_zone()
        source = self.register_depth("master-gate", object_id="master_gate")
        registry = er.async_get(self.hass)
        output = registry.async_get_or_create(
            "switch", "p4_synthetic", "master_gate_refill",
            suggested_object_id="master_gate_refill")
        self.hass.states.async_set(output.entity_id, "off")

        @callback
        def confirm(call):
            self.hass.states.async_set(
                call.data["entity_id"], call.service.removeprefix("turn_"))

        for service in ("turn_on", "turn_off"):
            self.hass.services.async_register("switch", service, confirm)

        self.add_ulid_tank(entry, "Tank A", source.entity_id, output.entity_id, output)
        await self.settle()

        manager = self.hass.config_entries.options
        menu = await manager.async_init(entry.entry_id)
        form = await manager.async_configure(menu["flow_id"], {"next_step_id": "zone_parameters"})
        saved = await manager.async_configure(form["flow_id"], {
            "refill_enabled": True, "refill_lower_m": 0.5, "refill_upper_m": 1.5,
            "refill_delay_seconds": 0})
        self.assertEqual(saved["type"], FlowResultType.CREATE_ENTRY, saved)

        # Below the lower bound before arming: the lease demands a refill.
        self.set_depth(source.entity_id, "0.4", "m")
        await self.settle()
        armed = await self.auto_request(entry, tank_id=ULID, enabled=True, cutoff_confirmed=True)
        self.assertTrue(armed["success"], armed)
        self.assertTrue(await self.wait_state(output.entity_id, "on"),
                        "arming did not start the refill")

        # Master OFF pauses the zone: the running refill stops at once.
        # (The synthetic output's confirm callback replaces the global switch
        # services, so drive the master entity directly here; the entity
        # surface over real services is covered by the test above.)
        master = await self.master_entity_id(entry)
        platform = entry.runtime_data.settings.platforms["switch"]
        await platform.entities[master].async_turn_off()
        self.assertTrue(await self.wait_state(output.entity_id, "off"),
                        "master OFF did not stop the running refill")
        self.assertEqual(self.hass.states.get(source.entity_id).state, "0.4")

        # Master ON resumes ordinary semantics: the level is still below the
        # lower bound, so the demand returns.
        await platform.entities[master].async_turn_on()
        self.assertTrue(await self.wait_state(output.entity_id, "on"),
                        "master ON did not resume the refill demand")


if __name__ == "__main__":
    unittest.main()