"""Phase 2 of the zone＝entry, tank＝subentry refactor.

Covers the four Phase 2 surfaces on a real isolated Core:
- the threshold source moved from the CAS Store to entry Options (zone) and
  subentry data (tank scale);
- setup recognizes the zone-entry model (entry-level zone device, one tank
  device per subentry, entities bound with ``config_subentry_id``);
- subentry add/reconfigure/delete reconciles through the entry update
  listener (reload) plus the orphan-device sweep;
- the Options flow for a zone entry exposes only the zone policy and commits
  it to native Options without a reload.
"""

import unittest
from uuid import uuid4

from homeassistant.config_entries import ConfigEntryState, ConfigSubentry
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er

import test_native_water_control as native
from custom_components.uninus_water_control.config_flow import TankSubentryFlowHandler
from custom_components.uninus_water_control.inventory import (
    DOMAIN, SUBENTRY_TYPE_TANK, ZONE_ENTRY_MODEL, inventory, tank_from_subentry, tank_subentry_snapshot,
)
from custom_components.uninus_water_control.settings import ZONE_POLICY, _options_zone_policy, _zone_pairs


async def _authorize():
    return None


class ZoneEntryPhase2Test(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = native.NativeWaterControlTest.asyncSetUp
    set_depth = native.NativeWaterControlTest.set_depth

    async def setup_zone(self, name="West Zone"):
        """Create one zone entry through the native config flow."""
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

    async def add_tank(self, entry, name, level_sensor):
        """Add one tank through the native subentry flow; return its ID."""
        before = set(entry.subentries)
        flow = TankSubentryFlowHandler()
        flow.hass = self.hass
        flow.handler = (entry.entry_id, SUBENTRY_TYPE_TANK)
        flow.context = {"source": "user"}
        result = await flow.async_step_user({"tank_name": name, "level_sensor": level_sensor})
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY, result)
        await self.hass.config_entries.subentries.async_finish_flow(flow, result)
        await self.hass.async_block_till_done()
        added = set(entry.subentries) - before
        self.assertEqual(len(added), 1)
        return added.pop()

    def add_tank_record(self, entry, name, level_sensor, **data):
        """Persist one tank subentry directly with extra fields (e.g. scale)."""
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

    # ---------------------------------------------------------------- setup

    async def test_zone_entry_setup_builds_the_entry_level_zone_device(self):
        entry = await self.setup_zone()
        device = dr.async_get(self.hass).async_get_device(identifiers={(DOMAIN, entry.entry_id)})
        self.assertIsNotNone(device)
        self.assertEqual(device.name, "West Zone")
        self.assertEqual(device.config_entries_subentries, {entry.entry_id: {None}})
        self.assertFalse(entry.subentries)
        self.assertEqual(entry.runtime_data.roles, {})

    async def test_tank_subentry_binds_its_device_and_entities(self):
        entry = await self.setup_zone()
        tank_id = await self.add_tank(entry, "Tank A", "sensor.depth")
        devices = dr.async_get(self.hass)
        tank_device = devices.async_get_device(identifiers={(DOMAIN, f"{entry.entry_id}:{tank_id}")})
        self.assertIsNotNone(tank_device)
        self.assertEqual(tank_device.name, "Tank A")
        self.assertEqual(tank_device.config_entries_subentries, {entry.entry_id: {tank_id}})
        registry = er.async_get(self.hass)
        entity_id = registry.async_get_entity_id("sensor", DOMAIN, tank_id)
        self.assertIsNotNone(entity_id)
        row = registry.async_get(entity_id)
        self.assertEqual(row.config_subentry_id, tank_id)
        self.assertEqual(row.device_id, tank_device.id)
        # The zone device stays separate and holds no tank entity.
        zone_device = devices.async_get_device(identifiers={(DOMAIN, entry.entry_id)})
        self.assertEqual(row.device_id, tank_device.id)
        self.assertNotEqual(zone_device.id, tank_device.id)
        self.assertEqual(float(self.hass.states.get(entity_id).state), 1.25)

    # ------------------------------------------------------- threshold source

    async def test_tank_scale_comes_from_subentry_data(self):
        entry = await self.setup_zone()
        tank_id = self.add_tank_record(entry, "Tank A", "sensor.depth", scale_max_m=2.5)
        await self.settle()
        tank, = inventory(entry)[0]["tanks"]
        self.assertEqual(tank["scale_max_m"], 2.5)
        view = entry.runtime_data.settings.tank_view(tank)
        self.assertEqual(view["scale_max_m"], 2.5)
        entity_id = er.async_get(self.hass).async_get_entity_id("sensor", DOMAIN, tank_id)
        display = self.hass.states.get(entity_id).attributes["uninus_water_display"]
        self.assertEqual(display["scale_max_m"], 2.5)

    async def test_zone_policy_edits_commit_to_options_and_reconcile_in_place(self):
        entry = await self.setup_zone()
        tank_id = self.add_tank_record(entry, "Tank A", "sensor.depth", scale_max_m=2.5)
        await self.settle()
        runtime = entry.runtime_data
        await runtime.settings.async_edit_zone_policy(
            {"refill": [0.5, 2.0], "alarm_lower_m": 1.0, "low_alarm_enabled": True}, _authorize)
        # The policy writer reconciles projections without reloading the entry.
        self.assertIs(entry.runtime_data, runtime)
        self.assertEqual(entry.state, ConfigEntryState.LOADED)
        policy = entry.options[ZONE_POLICY]
        self.assertEqual(policy["refill"], [0.5, 2.0])
        self.assertEqual(policy["alarm"], [1.0, 0])
        registry = er.async_get(self.hass)
        preview = registry.async_get_entity_id("sensor", DOMAIN, f"{tank_id}_refill_preview")
        alarm = registry.async_get_entity_id("binary_sensor", DOMAIN, f"{tank_id}_low_level_alarm")
        self.assertIsNotNone(preview)
        self.assertIsNotNone(alarm)
        self.assertEqual(registry.async_get(alarm).config_subentry_id, tank_id)
        # Zone numbers mirror the policy on the entry-level zone device.
        lower = registry.async_get_entity_id("number", DOMAIN, f"{entry.entry_id}_refill_lower_m")
        self.assertIsNotNone(lower)
        zone_device = dr.async_get(self.hass).async_get_device(identifiers={(DOMAIN, entry.entry_id)})
        self.assertEqual(registry.async_get(lower).device_id, zone_device.id)
        self.assertIsNone(registry.async_get(lower).config_subentry_id)
        # The level sensor's public display carries the effective band.
        level = self.hass.states.get(registry.async_get_entity_id("sensor", DOMAIN, tank_id))
        self.assertEqual(list(level.attributes["uninus_water_display"]["refill"]), [0.5, 2.0])

    async def test_zone_policy_rejects_a_band_above_the_tank_scale(self):
        entry = await self.setup_zone()
        self.add_tank_record(entry, "Tank A", "sensor.depth", scale_max_m=1.5)
        await self.settle()
        from custom_components.uninus_water_control.settings import SettingsError

        with self.assertRaises(SettingsError):
            await entry.runtime_data.settings.async_edit_zone_policy({"refill": [0.5, 2.0]}, _authorize)
        self.assertNotIn(ZONE_POLICY, entry.options)

    # ------------------------------------------------------------- reconcile

    async def test_subentry_delete_clears_entities_and_orphan_device(self):
        entry = await self.setup_zone()
        tank_a = self.add_tank_record(entry, "Tank A", "sensor.depth")
        tank_b = self.add_tank_record(entry, "Tank B", "sensor.backup")
        await self.settle()
        devices = dr.async_get(self.hass)
        self.hass.config_entries.async_remove_subentry(entry, tank_a)
        await self.settle()
        registry = er.async_get(self.hass)
        self.assertIsNone(registry.async_get_entity_id("sensor", DOMAIN, tank_a))
        # The reconcile reload swept the device Core only unlinked.
        self.assertIsNone(devices.async_get_device(identifiers={(DOMAIN, f"{entry.entry_id}:{tank_a}")}))
        # The sibling tank, its entities and the zone device survive untouched.
        self.assertEqual(entry.state, ConfigEntryState.LOADED)
        self.assertIsNotNone(devices.async_get_device(identifiers={(DOMAIN, f"{entry.entry_id}:{tank_b}")}))
        sibling = registry.async_get_entity_id("sensor", DOMAIN, tank_b)
        self.assertIsNotNone(sibling)
        self.assertEqual(registry.async_get(sibling).config_subentry_id, tank_b)
        self.assertEqual(float(self.hass.states.get(sibling).state), 2.4)

    async def test_subentry_reconfigure_reloads_and_rebinds_the_source(self):
        entry = await self.setup_zone()
        tank_id = self.add_tank_record(entry, "Tank A", "sensor.depth")
        await self.settle()
        entity_id = er.async_get(self.hass).async_get_entity_id("sensor", DOMAIN, tank_id)
        subentry = entry.subentries[tank_id]
        self.hass.config_entries.async_update_subentry(
            entry, subentry, data=dict(subentry.data, level_sensor="sensor.backup"))
        await self.settle()
        self.assertEqual(entry.state, ConfigEntryState.LOADED)
        # The registry identity is stable across the reconcile reload.
        self.assertEqual(er.async_get(self.hass).async_get_entity_id("sensor", DOMAIN, tank_id), entity_id)
        self.assertEqual(float(self.hass.states.get(entity_id).state), 2.4)

    async def test_options_only_change_does_not_reload(self):
        entry = await self.setup_zone()
        self.add_tank_record(entry, "Tank A", "sensor.depth")
        await self.settle()
        runtime = entry.runtime_data
        self.hass.config_entries.async_update_entry(entry, options=dict(entry.options, manual={}))
        await self.settle()
        self.assertIs(entry.runtime_data, runtime)
        self.assertEqual(entry.state, ConfigEntryState.LOADED)

    # ---------------------------------------------------------- Options flow

    async def test_options_flow_zone_entry_menu_and_policy_form(self):
        entry = await self.setup_zone()
        tank_id = self.add_tank_record(entry, "Tank A", "sensor.depth", scale_max_m=2.5)
        await self.settle()
        runtime = entry.runtime_data
        manager = self.hass.config_entries.options
        menu = await manager.async_init(entry.entry_id)
        self.assertEqual(menu["type"], FlowResultType.MENU, menu)
        self.assertEqual(menu["menu_options"], ["zone_parameters", "manage_alarm_groups"])
        form = await manager.async_configure(menu["flow_id"], {"next_step_id": "zone_parameters"})
        self.assertEqual(form["type"], FlowResultType.FORM, form)
        self.assertEqual(form["step_id"], "zone_parameters")
        # Decimal-capable refill meters: the form must serialize a fractional
        # step (the integer default rejects values like 0.8 in the browser).
        refill_selectors = {str(key): selector for key, selector in form["data_schema"].schema.items()}
        for name in ("refill_lower_m", "refill_upper_m"):
            self.assertEqual(refill_selectors[name].serialize()["selector"]["number"],
                             {"mode": "box", "step": 0.05}, name)
        result = await manager.async_configure(form["flow_id"], {
            "refill_enabled": True, "refill_lower_m": 0.5, "refill_upper_m": 2.0})
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY, result)
        await self.settle()
        self.assertEqual(entry.options[ZONE_POLICY]["refill"], [0.5, 2.0])
        self.assertIs(entry.runtime_data, runtime)
        registry = er.async_get(self.hass)
        self.assertIsNotNone(registry.async_get_entity_id("sensor", DOMAIN, f"{tank_id}_refill_preview"))

    async def test_options_flow_rejects_alarm_enable_without_threshold(self):
        entry = await self.setup_zone()
        self.add_tank_record(entry, "Tank A", "sensor.depth")
        await self.settle()
        manager = self.hass.config_entries.options
        menu = await manager.async_init(entry.entry_id)
        form = await manager.async_configure(menu["flow_id"], {"next_step_id": "zone_parameters"})
        rejected = await manager.async_configure(form["flow_id"], {"low_alarm_enabled": True})
        self.assertEqual(rejected["type"], FlowResultType.FORM, rejected)
        self.assertEqual(rejected["errors"],
                         {"low_alarm_enabled": "low_alarm_enabled_requires_threshold"})
        self.assertNotIn(ZONE_POLICY, entry.options)

    async def test_subentry_flow_form_validates_bindings(self):
        entry = await self.setup_zone()
        flow = TankSubentryFlowHandler()
        flow.hass = self.hass
        flow.handler = (entry.entry_id, SUBENTRY_TYPE_TANK)
        flow.context = {"source": "user"}
        blank = await flow.async_step_user({"tank_name": "  ", "level_sensor": "sensor.depth"})
        self.assertEqual(blank["errors"], {"tank_name": "blank_name"})
        wrong_domain = await flow.async_step_user({"tank_name": "A", "level_sensor": "switch.refill"})
        self.assertEqual(wrong_domain["errors"], {"level_sensor": "invalid_sensor"})
        created = await flow.async_step_user({"tank_name": "Tank A", "level_sensor": "sensor.depth"})
        self.assertEqual(created["type"], FlowResultType.CREATE_ENTRY, created)
        self.assertEqual(created["title"], "Tank A")
        self.assertEqual(created["data"]["level_sensor"], "sensor.depth")


class TestOptionsZonePolicyRows(unittest.TestCase):
    """Pure validation coverage for the native Options policy row."""

    def test_projection_round_trips(self):
        row = _zone_pairs({"refill": [0.5, 2.0], "alarm": [1.0, 30]})
        self.assertEqual(_options_zone_policy(row), row)

    def test_unset_is_none(self):
        self.assertIsNone(_options_zone_policy(None))
        self.assertIsNone(_options_zone_policy("not a row"))

    def test_malformed_row_falls_back(self):
        for bad in ({"refill": [2.0, 0.5], "alarm": None},
                    {"refill": "wide", "alarm": None},
                    {"refill": [0.5, 2.0], "alarm": None, "low_alarm_enabled": True}):
            self.assertIsNone(_options_zone_policy(bad), bad)


class TestTankRecordCarries(unittest.TestCase):
    def test_scale_survives_subentry_data(self):
        class _Sub:
            subentry_id = "sub-1"
            title = "Tank"
            data = {"name": "Tank", "level_sensor": "sensor.l", "scale_max_m": 3,
                    "auto_refill_cutoff": ["id", "switch", None, None, None, None]}

        tank = tank_from_subentry(_Sub())
        self.assertEqual(tank["scale_max_m"], 3.0)
        # The retired cutoff key in legacy subentry data is ignored, not carried.
        self.assertNotIn("auto_refill_cutoff", tank)

    def test_invalid_scale_is_dropped(self):
        class _Sub:
            subentry_id = "sub-2"
            title = "Tank"
            data = {"name": "Tank", "level_sensor": "sensor.l", "scale_max_m": "tall"}

        self.assertNotIn("scale_max_m", tank_from_subentry(_Sub()))

    def test_snapshot_tracks_title_and_subentries(self):
        class _Sub:
            def __init__(self, ident, title, data):
                self.subentry_id = ident
                self.subentry_type = SUBENTRY_TYPE_TANK
                self.title = title
                self.data = data

        class _Entry:
            entry_id = "e1"
            title = "Zone"
            subentries = {"s1": _Sub("s1", "Tank", {"name": "Tank"})}

        entry = _Entry()
        before = tank_subentry_snapshot(entry)
        entry.title = "Renamed"
        self.assertNotEqual(before, tank_subentry_snapshot(entry))


if __name__ == "__main__":
    unittest.main()