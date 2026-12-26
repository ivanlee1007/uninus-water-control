"""Phase 3 of the zone＝entry, tank＝subentry refactor: shared alarm groups.

Zone entries keep their shared alarm groups in native Options (no CAS Store):
- the Options flow grows a manage_alarm_groups surface for zone entries and
  saves through the options-backed writer;
- members stay inside the zone (subentry tanks without a dedicated alarm
  switch); the writer re-checks every physical safety property;
- the runtime attaches groups without automatic leases: a member qualifies
  through its subentry binding while the output keeps its commissioned role;
- a peer zone can never commission the same relay;
- corrupted Options rows fail closed to no groups, and a deleted tank
  subentry must not fail the whole row closed.
"""

import unittest
from uuid import uuid4

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

import test_native_water_control as native
from water_settings_ws import settings_client
from custom_components.uninus_water_control.config_flow import TankSubentryFlowHandler
from custom_components.uninus_water_control.inventory import (
    DOMAIN, SUBENTRY_TYPE_TANK, ZONE_ENTRY_MODEL, registry_identity,
)
from custom_components.uninus_water_control.settings import (
    SettingsError, _validate_zone_alarm_groups, ALARM_GROUPS,
)


async def _authorize():
    return None


class ZoneAlarmGroupTest(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = native.NativeWaterControlTest.asyncSetUp
    set_depth = native.NativeWaterControlTest.set_depth
    register_depth = native.NativeWaterControlTest.register_depth

    # ---------------------------------------------------------------- helpers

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

    async def setup_zone_with_two_tanks(self):
        """One zone entry, two bound tanks, one idle relay and its mock driver."""
        entry = await self.setup_zone()
        source_a = self.register_depth("zone-a", object_id="zone_a")
        source_b = self.register_depth("zone-b", object_id="zone_b")
        tank_a = await self.add_tank(entry, "Tank A", source_a.entity_id)
        tank_b = await self.add_tank(entry, "Tank B", source_b.entity_id)
        registry = er.async_get(self.hass)
        switch = registry.async_get_or_create("switch", "test_probe", "siren", suggested_object_id="siren")
        self.hass.states.async_set(switch.entity_id, "off")
        self.calls = []

        @callback
        def output(call):
            desired = call.service.removeprefix("turn_")
            self.calls.append(desired)
            self.hass.states.async_set(switch.entity_id, desired)

        for service in ("turn_on", "turn_off"):
            self.hass.services.async_register("switch", service, output)
        return entry, [tank_a, tank_b], [source_a, source_b], switch

    async def settle(self):
        await self.hass.async_block_till_done()
        await self.hass.async_block_till_done()

    async def open_form(self, entry, operation, group_id=None):
        """Navigate the zone Options flow to one alarm-group step."""
        options = self.hass.config_entries.options
        result = await options.async_init(entry.entry_id)
        for step in ("manage_alarm_groups", operation):
            self.assertIn(step, result["menu_options"], result)
            result = await options.async_configure(result["flow_id"], {"next_step_id": step})
        if group_id is not None:
            result = await options.async_configure(result["flow_id"], {"group_id": group_id})
        return result

    async def submit(self, form, **values):
        return await self.hass.config_entries.options.async_configure(form["flow_id"], values)

    def draft(self, members, switch, **values):
        return {"group_name": "Shared siren", "members": members, "output": switch.id,
                "max_runtime_seconds": 45, **values}

    async def create_group(self, entry, members, switch, **values):
        form = await self.open_form(entry, "add_alarm_group")
        result = await self.submit(form, **self.draft(members, switch, **values))
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY, result)
        await self.settle()
        return entry.runtime_data.settings.alarm_groups[-1]

    async def arm(self, entry, group_id):
        return await entry.runtime_data.auto.async_alarm_group(group_id, "arm")

    def group_view(self, entry, group_id):
        return next(group for group in entry.runtime_data.auto.alarm_groups_view() if group["id"] == group_id)

    def level(self, source, value):
        self.hass.states.async_set(source.entity_id, value, {"unit_of_measurement": "m"})

    # ----------------------------------------------------------------- tests

    async def test_zone_group_create_persists_options_and_attaches(self):
        entry, tanks, sources, switch = await self.setup_zone_with_two_tanks()
        group = await self.create_group(entry, tanks, switch)
        identity = registry_identity(er.async_get(self.hass).async_get(switch.id))
        self.assertEqual(group, {"id": group["id"], "name": "Shared siren", "members": tanks,
                                 "output": switch.entity_id, "output_registry_id": switch.id,
                                 "output_identity": identity, "max_runtime_seconds": 45})
        self.assertEqual(entry.options[ALARM_GROUPS], [group])
        self.assertIn(group["id"], entry.runtime_data.auto._alarm_groups)
        self.assertIn("alarm_groups", entry.runtime_data.auto.view())
        # The Options commit must not reload the entry (update listener).
        self.assertIs(entry.state, ConfigEntryState.LOADED)

    async def test_zone_group_end_to_end_arm_demand_and_recovery(self):
        entry, tanks, sources, switch = await self.setup_zone_with_two_tanks()
        settings = entry.runtime_data.settings
        await settings.async_edit_zone_policy({"alarm_lower_m": 1.0, "low_alarm_enabled": True}, _authorize)
        group = await self.create_group(entry, tanks, switch)
        gid = group["id"]
        # Saving stamps the output identity; the group arms from its binding.
        self.assertIsNotNone(group["output_identity"])
        await self.arm(entry, gid)
        self.assertTrue(self.group_view(entry, gid)["armed"])
        self.assertEqual(self.calls, [])

        def level(source, value):
            self.hass.states.async_set(source.entity_id, value, {"unit_of_measurement": "m"})

        level(sources[0], "0.8")
        await self.settle()
        self.assertEqual(self.calls, ["on"])
        self.assertEqual(self.group_view(entry, gid)["demanding"], [tanks[0]])
        level(sources[1], "0.7")
        await self.settle()
        self.assertEqual(set(self.group_view(entry, gid)["demanding"]), set(tanks))
        level(sources[0], "1.4")
        level(sources[1], "1.2")
        await self.settle()
        self.assertEqual(self.calls, ["on", "off"])
        self.assertEqual(self.group_view(entry, gid)["demanding"], [])
        # Disarm drops the retained ON-authorization intent.
        await entry.runtime_data.auto.async_alarm_group(gid, "disarm")
        await self.settle()
        self.assertNotIn(gid, entry.runtime_data.auto._alarm_intents)

    async def test_zone_group_arm_requires_a_stamped_output_identity(self):
        entry, tanks, sources, switch = await self.setup_zone_with_two_tanks()
        group = await self.create_group(entry, tanks, switch)
        self.assertIsNotNone(group["output_identity"])
        # A hand-edited legacy row without the stamp stays inert until the
        # group is re-saved: arm fails closed instead of guessing. The runtime
        # options image moves with the entry image, exactly like the writer.
        runtime = entry.runtime_data
        self.hass.config_entries.async_update_entry(entry, options=dict(entry.options) | {
            ALARM_GROUPS: [{**group, "output_identity": None}]})
        runtime.options = runtime.auto.options = entry.options
        await self.settle()
        self.assertFalse(self.group_view(entry, group["id"])["commissioned"])
        with self.assertRaises(SettingsError) as caught:
            await self.arm(entry, group["id"])
        self.assertEqual(str(caught.exception), "auto_binding_invalid")
        self.assertEqual(self.calls, [])

    async def test_zone_group_edit_requires_off_and_is_blocked_while_armed(self):
        entry, tanks, sources, switch = await self.setup_zone_with_two_tanks()
        group = await self.create_group(entry, tanks, switch)
        gid = group["id"]
        # A changed binding requires the relay to be confirmed OFF.
        other = er.async_get(self.hass).async_get_or_create(
            "switch", "test_probe", "second_siren", suggested_object_id="second_siren")
        self.hass.states.async_set(other.entity_id, "on")
        form = await self.open_form(entry, "edit_alarm_group", gid)
        result = await self.submit(form, **self.draft(tanks, other))
        self.assertEqual(result["type"], FlowResultType.FORM, result)
        self.assertIn("output", result["errors"], result)
        # While armed, neither a signature-changing edit nor a removal passes.
        await self.arm(entry, gid)
        form = await self.open_form(entry, "edit_alarm_group", gid)
        result = await self.submit(form, group_name="Shared siren", members=tanks, output=switch.id,
                                   max_runtime_seconds=60)
        self.assertEqual(result["type"], FlowResultType.ABORT, result)
        self.assertEqual(result["reason"], "alarm_group_edit_blocked")
        form = await self.open_form(entry, "remove_alarm_group", gid)
        result = await self.submit(form, confirm_remove=True)
        self.assertEqual(result["type"], FlowResultType.ABORT, result)
        self.assertEqual(result["reason"], "alarm_group_edit_blocked")
        # Disarm releases the group; the removal then lands in Options.
        await entry.runtime_data.auto.async_alarm_group(gid, "disarm")
        await self.settle()
        form = await self.open_form(entry, "remove_alarm_group", gid)
        result = await self.submit(form, confirm_remove=True)
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY, result)
        await self.settle()
        self.assertNotIn(ALARM_GROUPS, entry.options)
        self.assertNotIn(gid, entry.runtime_data.auto._alarm_groups)

    async def test_zone_group_writer_rejects_foreign_members_and_relay_reuse(self):
        entry, tanks, sources, switch = await self.setup_zone_with_two_tanks()
        settings = entry.runtime_data.settings
        registry = er.async_get(self.hass)
        identity = registry_identity(registry.async_get(switch.id))
        foreign = uuid4().hex
        with self.assertRaises(SettingsError):
            await settings.async_edit_zone_alarm_group(None, {"name": "X", "members": [foreign],
                "output_registry_id": switch.id, "max_runtime_seconds": 45}, identity, _authorize)
        first = await self.create_group(entry, [tanks[0]], switch)
        # One relay serves exactly one group inside the zone.
        with self.assertRaises(SettingsError) as caught:
            await settings.async_edit_zone_alarm_group(None, {"name": "Y", "members": [tanks[1]],
                "output_registry_id": switch.id, "max_runtime_seconds": 45}, identity, _authorize)
        self.assertIn(str(caught.exception), ("invalid_format", "binding_conflict"))
        # A tank with its own dedicated alarm switch cannot join a group.
        alarm_switch = registry.async_get_or_create("switch", "test_probe", "tank_alarm",
                                                    suggested_object_id="tank_alarm")
        tanks_map = {tank["id"]: tank for zone in settings.zones for tank in zone["tanks"]}
        tanks_map[tanks[1]]["alarm_switch"] = alarm_switch.entity_id
        row = {"id": uuid4().hex, "name": "Z", "members": [tanks[1]], "output": alarm_switch.entity_id,
               "output_registry_id": alarm_switch.id, "output_identity": None, "max_runtime_seconds": 45}
        with self.assertRaises(SettingsError):
            _validate_zone_alarm_groups([row], tanks_map)
        self.assertEqual(first["members"], [tanks[0]])

    async def test_peer_zone_cannot_commission_the_same_relay(self):
        entry, tanks, sources, switch = await self.setup_zone_with_two_tanks()
        registry = er.async_get(self.hass)
        identity = registry_identity(registry.async_get(switch.id))
        await self.create_group(entry, tanks, switch)
        peer = await self.setup_zone("East Zone")
        peer_tank = await self.add_tank(peer, "Tank E", sources[0].entity_id)
        with self.assertRaises(SettingsError) as caught:
            await peer.runtime_data.settings.async_edit_zone_alarm_group(None, {"name": "P",
                "members": [peer_tank], "output_registry_id": switch.id, "max_runtime_seconds": 45},
                identity, _authorize)
        self.assertEqual(str(caught.exception), "binding_conflict")
        # A distinct relay is fine for the peer zone.
        other = registry.async_get_or_create("switch", "test_probe", "east_siren",
                                             suggested_object_id="east_siren")
        self.hass.states.async_set(other.entity_id, "off")
        await peer.runtime_data.settings.async_edit_zone_alarm_group(None, {"name": "P",
            "members": [peer_tank], "output_registry_id": other.id, "max_runtime_seconds": 45},
            registry_identity(other), _authorize)
        self.assertIn(ALARM_GROUPS, peer.options)
        self.assertIn(ALARM_GROUPS, entry.options)

    async def test_zone_group_reload_restores_unarmed_after_confirmed_off(self):
        entry, tanks, sources, switch = await self.setup_zone_with_two_tanks()
        settings = entry.runtime_data.settings
        await settings.async_edit_zone_policy({"alarm_lower_m": 1.0, "low_alarm_enabled": True}, _authorize)
        group = await self.create_group(entry, tanks, switch)
        gid = group["id"]
        await self.arm(entry, gid)
        self.level(sources[0], "0.8")
        await self.settle()
        self.assertEqual(self.calls, ["on"])
        # A clean reload fences the relay OFF first, drops the retained
        # intent, and restores the configured group unarmed.
        self.assertTrue(await self.hass.config_entries.async_reload(entry.entry_id))
        await self.settle()
        runtime = entry.runtime_data.auto
        self.assertIn(gid, runtime._alarm_groups)
        self.assertFalse(self.group_view(entry, gid)["armed"])
        self.assertEqual(self.calls, ["on", "off"])
        self.assertNotIn(gid, runtime._alarm_intents)
        # The restored group arms and demands again from its Options image.
        await self.arm(entry, gid)
        self.assertTrue(self.group_view(entry, gid)["armed"])
        # The still-violating level demands immediately after re-arming.
        await self.settle()
        self.assertEqual(self.calls, ["on", "off", "on"])

    async def test_corrupted_options_groups_fail_closed(self):
        entry, tanks, sources, switch = await self.setup_zone_with_two_tanks()
        await self.create_group(entry, tanks, switch)
        self.hass.config_entries.async_update_entry(entry, options=dict(entry.options) | {
            ALARM_GROUPS: [{"garbage": True}],
        })
        await self.settle()
        self.assertEqual(entry.runtime_data.settings.alarm_groups, [])
        self.assertEqual(entry.runtime_data.auto.alarm_groups_view(), [])
        self.assertIs(entry.state, ConfigEntryState.LOADED)
        # A member whose subentry was deleted must not fail the whole row.
        valid = dict(entry.options)
        valid[ALARM_GROUPS] = [{"id": uuid4().hex, "name": "G", "members": [uuid4().hex],
                                "output": switch.entity_id, "output_registry_id": switch.id,
                                "output_identity": None, "max_runtime_seconds": 45}]
        self.hass.config_entries.async_update_entry(entry, options=valid)
        await self.settle()
        self.assertEqual(len(entry.runtime_data.settings.alarm_groups), 1)

    async def test_zone_group_ws_arm_roundtrip_uses_production_handler(self):
        entry, tanks, sources, switch = await self.setup_zone_with_two_tanks()
        settings = entry.runtime_data.settings
        await settings.async_edit_zone_policy({"alarm_lower_m": 1.0, "low_alarm_enabled": True}, _authorize)
        group = await self.create_group(entry, tanks, switch)
        gid = group["id"]
        # The card's production WS path: the CAS adoption block degenerates to
        # a no-op for a zone entry (no CAS image), and the group's own
        # authority checks inside async_alarm_group gate the command.
        request, _ = await settings_client(self.hass, entry)

        async def rpc(command, **fields):
            response = await request(command, type=f"uninus_water_control/{command}", **fields)
            self.assertTrue(response["success"], response)
            return response["result"]

        view = await rpc("auto/get")
        binding = next(item for item in view["alarm_groups"] if item["id"] == gid)["binding_version"]
        await rpc("alarm_group/set", group_id=gid, action="arm", binding_version=binding)
        self.level(sources[0], "0.8")
        await self.settle()
        self.assertEqual(self.calls, ["on"])
        await rpc("alarm_group/set", group_id=gid, action="disarm", binding_version=binding)
        await self.settle()
        self.assertEqual(self.calls, ["on", "off"])
        self.assertNotIn(gid, entry.runtime_data.auto._alarm_intents)

    async def test_zone_options_menu_keeps_legacy_inventory_writer_out(self):
        entry, tanks, sources, switch = await self.setup_zone_with_two_tanks()
        options = self.hass.config_entries.options
        result = await options.async_init(entry.entry_id)
        self.assertEqual(result["menu_options"], ["zone_parameters", "manage_alarm_groups"])
        result = await options.async_configure(result["flow_id"], {"next_step_id": "manage_alarm_groups"})
        # The zone Options root never offers the legacy inventory writer, and
        # the group menu's only way back is the zone root.
        self.assertEqual(result["menu_options"], ["add_alarm_group", "back_to_main"])
        result = await options.async_configure(result["flow_id"], {"next_step_id": "back_to_main"})
        self.assertEqual(result["menu_options"], ["zone_parameters", "manage_alarm_groups"])


if __name__ == "__main__":
    unittest.main()