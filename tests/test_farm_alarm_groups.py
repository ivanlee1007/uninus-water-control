"""Farm-level cross-zone alarm groups — Batch 1: entry, storage and validation.

A farm entry (``model=farm``) owns cross-zone shared alarm groups: its members
are tank subentries of *other* zone entries, and its Options-backed groups
persist exactly like a zone's but layer the cross-zone rules on top — a tank
joins no other entry's group (D3) and the output stays exclusive against every
peer (D4). The Batch-2 farm engine attaches these groups and aggregates member
demand, so this suite covers creation, the Options surface, validation and the
runtime: demand aggregation, projection and owner routing.
"""

import unittest

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

import test_native_water_control as native
from water_settings_ws import settings_client
from custom_components.uninus_water_control.alarm_group import SharedAlarmDemand
from custom_components.uninus_water_control.config_flow import TankSubentryFlowHandler
from custom_components.uninus_water_control.inventory import (
    DOMAIN, FARM_ENTRY_MODEL, SUBENTRY_TYPE_TANK, ZONE_ENTRY_MODEL, registry_identity,
)
from custom_components.uninus_water_control.settings import SettingsError, ALARM_GROUPS


async def _authorize():
    return None


class FarmAlarmGroupTest(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = native.NativeWaterControlTest.asyncSetUp
    set_depth = native.NativeWaterControlTest.set_depth
    register_depth = native.NativeWaterControlTest.register_depth

    # ---------------------------------------------------------------- helpers

    async def setup_zone(self, name):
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

    async def setup_farm(self, name="Farm Alarms"):
        """Create one farm entry through the native config flow."""
        manager = self.hass.config_entries.flow
        result = await manager.async_init(DOMAIN, context={"source": "user"})
        self.assertEqual(result["type"], FlowResultType.FORM, result)
        result = await manager.async_configure(
            result["flow_id"], {"entry_type": FARM_ENTRY_MODEL, "zone_name": name})
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY, result)
        await self.hass.async_block_till_done()
        entry = result["result"]
        self.assertEqual(entry.state, ConfigEntryState.LOADED, entry.state)
        self.assertEqual(entry.data.get("model"), FARM_ENTRY_MODEL)
        return entry

    async def add_tank(self, entry, name, level_sensor):
        """Add one tank subentry through the native flow; return its ID."""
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

    def make_switch(self, unique, object_id):
        """Register one idle relay entity and pin it OFF (no driver needed)."""
        switch = er.async_get(self.hass).async_get_or_create(
            "switch", "test_probe", unique, suggested_object_id=object_id)
        self.hass.states.async_set(switch.entity_id, "off")
        return switch

    async def settle(self):
        await self.hass.async_block_till_done()
        await self.hass.async_block_till_done()

    async def open_form(self, entry, operation, group_id=None):
        """Navigate an entry's Options flow to one alarm-group step."""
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
        return {"group_name": "Farm siren", "members": members, "output": switch.id,
                "max_runtime_seconds": 45, **values}

    async def create_group(self, entry, members, switch, **values):
        form = await self.open_form(entry, "add_alarm_group")
        result = await self.submit(form, **self.draft(members, switch, **values))
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY, result)
        await self.settle()
        return entry.runtime_data.settings.alarm_groups[-1]

    # ----------------------------------------------------------------- tests

    async def test_farm_entry_created_and_loaded(self):
        """A farm entry loads with no tanks, no devices and no entities."""
        farm = await self.setup_farm()
        self.assertEqual(farm.data.get("model"), FARM_ENTRY_MODEL)
        self.assertEqual(farm.subentries, {}, "a farm entry owns no tank subentries")
        registry = er.async_get(self.hass)
        self.assertEqual(
            er.async_entries_for_config_entry(registry, farm.entry_id), [],
            "a farm entry forwards no platforms and creates no entities")
        self.assertEqual(farm.runtime_data.settings.zones, [])
        self.assertEqual(farm.runtime_data.settings.alarm_groups, [])

    async def test_farm_options_menu_is_group_management_only(self):
        """The farm Options root offers cross-zone group management and nothing else."""
        farm = await self.setup_farm()
        options = self.hass.config_entries.options
        result = await options.async_init(farm.entry_id)
        self.assertEqual(result["menu_options"], ["manage_alarm_groups"])
        result = await options.async_configure(result["flow_id"], {"next_step_id": "manage_alarm_groups"})
        # No groups yet: only add + back. The way back is the farm Options root.
        self.assertEqual(result["menu_options"], ["add_alarm_group", "back_to_main"])
        result = await options.async_configure(result["flow_id"], {"next_step_id": "back_to_main"})
        self.assertEqual(result["menu_options"], ["manage_alarm_groups"])

    async def test_farm_group_cross_zone_members_persist(self):
        """One farm group may hold members drawn from two different zone entries."""
        zone_east = await self.setup_zone("East Zone")
        zone_west = await self.setup_zone("West Zone")
        e1 = await self.add_tank(zone_east, "East 1", self.register_depth("e1", object_id="e1").entity_id)
        e2 = await self.add_tank(zone_east, "East 2", self.register_depth("e2", object_id="e2").entity_id)
        w1 = await self.add_tank(zone_west, "West 1", self.register_depth("w1", object_id="w1").entity_id)
        farm = await self.setup_farm()
        switch = self.make_switch("farm_siren", "farm_siren")
        group = await self.create_group(farm, [e1, e2, w1], switch)
        self.assertEqual(group["members"], [e1, e2, w1])
        self.assertEqual(group["output"], switch.entity_id)
        self.assertEqual(farm.options[ALARM_GROUPS], [group])
        # The Options commit must not reload the farm entry.
        self.assertIs(farm.state, ConfigEntryState.LOADED)

    async def test_farm_rejects_member_claimed_by_zone_group(self):
        """D3: a tank already in another entry's group cannot join a farm group."""
        zone_a = await self.setup_zone("Zone A")
        a1 = await self.add_tank(zone_a, "Tank A1", self.register_depth("a1", object_id="a1").entity_id)
        relay = self.make_switch("zone_siren", "zone_siren")
        await self.create_group(zone_a, [a1], relay)
        farm = await self.setup_farm()
        free = self.make_switch("farm_siren", "farm_siren")
        identity = registry_identity(er.async_get(self.hass).async_get(free.id))
        with self.assertRaises(SettingsError) as caught:
            await farm.runtime_data.settings.async_edit_farm_alarm_group(
                None, {"name": "F", "members": [a1], "output_registry_id": free.id,
                       "max_runtime_seconds": 45}, identity, _authorize)
        self.assertEqual(str(caught.exception), "binding_conflict")

    async def test_farm_rejects_output_collision_with_zone_group(self):
        """D4: a farm group cannot commission a relay a zone group already owns."""
        zone_a = await self.setup_zone("Zone A")
        zone_b = await self.setup_zone("Zone B")
        a1 = await self.add_tank(zone_a, "Tank A1", self.register_depth("a1", object_id="a1").entity_id)
        b1 = await self.add_tank(zone_b, "Tank B1", self.register_depth("b1", object_id="b1").entity_id)
        relay = self.make_switch("shared_siren", "shared_siren")
        # Zone A commissions the relay over its own (unclaimed-by-farm) tank.
        await self.create_group(zone_a, [a1], relay)
        farm = await self.setup_farm()
        identity = registry_identity(er.async_get(self.hass).async_get(relay.id))
        self.hass.states.async_set(relay.entity_id, "off")
        # b1 is unclaimed, so D3 passes; the collision is on the output (D4).
        with self.assertRaises(SettingsError) as caught:
            await farm.runtime_data.settings.async_edit_farm_alarm_group(
                None, {"name": "F", "members": [b1], "output_registry_id": relay.id,
                       "max_runtime_seconds": 45}, identity, _authorize)
        self.assertEqual(str(caught.exception), "binding_conflict")

    async def test_farm_corrupted_options_fail_closed(self):
        """A hand-edited malformed farm Options row disables groups, not the entry."""
        zone_a = await self.setup_zone("Zone A")
        a1 = await self.add_tank(zone_a, "Tank A1", self.register_depth("a1", object_id="a1").entity_id)
        farm = await self.setup_farm()
        switch = self.make_switch("farm_siren", "farm_siren")
        await self.create_group(farm, [a1], switch)
        self.assertEqual(len(farm.runtime_data.settings.alarm_groups), 1)
        self.hass.config_entries.async_update_entry(farm, options=dict(farm.options) | {
            ALARM_GROUPS: [{"garbage": True}]})
        await self.settle()
        self.assertEqual(farm.runtime_data.settings.alarm_groups, [])
        self.assertIs(farm.state, ConfigEntryState.LOADED)

    def install_driver(self, switch):
        """Register turn_on/turn_off that record calls and pin the relay state."""
        self.calls = []

        @callback
        def output(call):
            desired = call.service.removeprefix("turn_")
            self.calls.append(desired)
            self.hass.states.async_set(switch.entity_id, desired)

        for service in ("turn_on", "turn_off"):
            self.hass.services.async_register("switch", service, output)

    def set_level(self, source, value):
        self.hass.states.async_set(source.entity_id, value, {"unit_of_measurement": "m"})

    async def test_farm_group_attached_and_drives_output(self):
        """Batch 2: the engine attaches the group and drives the relay from member demand."""
        zone_a = await self.setup_zone("Zone A")
        src = self.register_depth("a1", object_id="a1")
        a1 = await self.add_tank(zone_a, "Tank A1", src.entity_id)
        await zone_a.runtime_data.settings.async_edit_zone_policy(
            {"alarm_lower_m": 1.0, "low_alarm_enabled": True}, _authorize)
        farm = await self.setup_farm()
        switch = self.make_switch("farm_siren", "farm_siren")
        self.install_driver(switch)
        group = await self.create_group(farm, [a1], switch)
        gid = group["id"]
        # The engine now attaches the farm group; Batch 1 left it inert.
        self.assertIn(gid, farm.runtime_data.auto._alarm_groups)
        await farm.runtime_data.auto.async_alarm_group(gid, "arm")
        await self.settle()
        # Normal level: no demand, the relay stays off.
        self.set_level(src, "1.4")
        await self.settle()
        self.assertEqual(self.calls, [])
        # A member below its owning zone threshold demands the shared relay.
        self.set_level(src, "0.8")
        await self.settle()
        self.assertEqual(self.calls, ["on"])
        # Level recovers: demand releases and the relay turns off.
        self.set_level(src, "1.4")
        await self.settle()
        self.assertEqual(self.calls, ["on", "off"])

    async def test_farm_group_aggregates_demand_across_zones(self):
        """Batch 2 (D5): any member from any zone demands the one shared relay."""
        zone_a = await self.setup_zone("Zone A")
        zone_b = await self.setup_zone("Zone B")
        src_a = self.register_depth("a1", object_id="a1")
        src_b = self.register_depth("b1", object_id="b1")
        a1 = await self.add_tank(zone_a, "Tank A1", src_a.entity_id)
        b1 = await self.add_tank(zone_b, "Tank B1", src_b.entity_id)
        policy = {"alarm_lower_m": 1.0, "low_alarm_enabled": True}
        await zone_a.runtime_data.settings.async_edit_zone_policy(policy, _authorize)
        await zone_b.runtime_data.settings.async_edit_zone_policy(policy, _authorize)
        farm = await self.setup_farm()
        switch = self.make_switch("farm_siren", "farm_siren")
        self.install_driver(switch)
        group = await self.create_group(farm, [a1, b1], switch)
        await farm.runtime_data.auto.async_alarm_group(group["id"], "arm")
        await self.settle()
        # Both zones start normal: no demand.
        self.set_level(src_a, "1.4")
        self.set_level(src_b, "1.4")
        await self.settle()
        self.assertEqual(self.calls, [])
        # Zone A's member demands; the single shared relay turns on.
        self.set_level(src_a, "0.8")
        await self.settle()
        self.assertEqual(self.calls, ["on"])
        # Zone B joins in; still one relay, still on.
        self.set_level(src_b, "0.8")
        await self.settle()
        self.assertEqual(self.calls, ["on"])
        # Zone A recovers but B still demands: the relay stays on.
        self.set_level(src_a, "1.4")
        await self.settle()
        self.assertEqual(self.calls, ["on"])
        # Only when every member clears does the relay turn off.
        self.set_level(src_b, "1.4")
        await self.settle()
        self.assertEqual(self.calls, ["on", "off"])

    async def test_zone_tank_projects_farm_group_membership(self):
        """Batch 2 item 2: a zone tank's snapshot and policy reflect a peer farm group."""
        zone_a = await self.setup_zone("Zone A")
        a1 = await self.add_tank(zone_a, "Tank A1", self.register_depth("a1", object_id="a1").entity_id)
        auto = zone_a.runtime_data.auto
        # Before any farm group exists: no projection, alarm role inactive.
        self.assertNotIn("alarm_group", auto.snapshot(a1))
        self.assertFalse(auto.policy(a1)["alarm"])
        farm = await self.setup_farm()
        switch = self.make_switch("farm_siren", "farm_siren")
        group = await self.create_group(farm, [a1], switch)
        # The zone tank now projects the farm group's live view cross-entry.
        projected = auto.snapshot(a1).get("alarm_group") or {}
        self.assertEqual(projected.get("id"), group["id"])
        self.assertIn(a1, projected.get("members", {}))
        # The alarm role flag includes farm membership.
        self.assertTrue(auto.policy(a1)["alarm"])

    async def test_farm_commit_republishes_member_zone_tanks(self):
        """Batch-2 notification: committing a farm group re-publishes its
        members' zone tanks even though no zone Options changed, so the card's
        cross-entry projection updates live instead of at the next zone change."""
        zone_a = await self.setup_zone("Zone A")
        a1 = await self.add_tank(zone_a, "Tank A1", self.register_depth("a1", object_id="a1").entity_id)
        farm = await self.setup_farm()
        switch = self.make_switch("farm_siren", "farm_siren")
        notified = []
        zone_a.runtime_data.auto.subscribe(a1, lambda: notified.append(a1))
        await self.create_group(farm, [a1], switch)
        self.assertIn(a1, notified)

    async def test_farm_group_runtime_change_republishes_zone_projection(self):
        """The stale-projection fix: a farm group's LIVE state must reach each
        member's zone engine even though no zone Options changed — otherwise
        the zone sensors' alarm_group attributes stay stale (source_unavailable /
        off_unconfirmed) while the owner entry's DTO is already fresh."""
        zone_a = await self.setup_zone("Zone A")
        src = self.register_depth("push_src", object_id="push_src")
        a1 = await self.add_tank(zone_a, "Tank A1", src.entity_id)
        await zone_a.runtime_data.settings.async_edit_zone_policy(
            {"alarm_lower_m": 1.0, "low_alarm_enabled": True}, _authorize)
        farm = await self.setup_farm()
        switch = self.make_switch("push_siren", "push_siren")
        self.install_driver(switch)
        group = await self.create_group(farm, [a1], switch)
        gid = group["id"]
        self.set_level(src, "1.4")
        await self.settle()
        entity = er.async_get(self.hass).async_get_entity_id(
            "sensor", "uninus_water_control", a1)
        self.assertIsNotNone(entity, "the zone entry must project a tank level entity")

        def projected():
            return self.hass.states.get(entity).attributes["uninus_water_auto"]["alarm_group"]

        # Baseline: the commit path already projected the group, unarmed.
        self.assertEqual(projected()["id"], gid)
        self.assertFalse(projected()["armed"])
        # A farm-side transition with no zone-side event must still re-publish
        # the member's zone engine: arm, then let the member demand the relay.
        await farm.runtime_data.auto.async_alarm_group(gid, "arm")
        await self.settle()
        self.assertTrue(projected()["armed"])
        self.set_level(src, "0.8")
        await self.settle()
        self.assertEqual(self.calls, ["on"])
        self.assertEqual(projected()["demanding"], [a1])
        self.assertEqual(projected()["actual"], "on")

    async def test_farm_member_drops_when_owning_zone_unloaded(self):
        """D7: unloading a member's zone entry drops that member while the
        group keeps its remaining members eligible — no whole-group fault."""
        zone_a = await self.setup_zone("Zone A")
        a1 = await self.add_tank(zone_a, "Tank A1", self.register_depth("a1", object_id="a1").entity_id)
        zone_b = await self.setup_zone("Zone B")
        b1 = await self.add_tank(zone_b, "Tank B1", self.register_depth("b1", object_id="b1").entity_id)
        farm = await self.setup_farm()
        switch = self.make_switch("farm_siren", "farm_siren")
        await self.create_group(farm, [a1, b1], switch)
        auto = farm.runtime_data.auto
        self.assertTrue(auto._alarm_member_eligible(a1))
        self.assertTrue(auto._alarm_member_eligible(b1))
        await self.hass.config_entries.async_unload(zone_a.entry_id)
        await self.settle()
        self.assertFalse(auto._alarm_member_eligible(a1))
        self.assertTrue(auto._alarm_member_eligible(b1))

    async def test_group_views_carry_owner_entry_id(self):
        """Batch 3: every group view names its OWNER entry — the card routes
        group actions there (a farm entry for cross-zone groups), and the
        zone tank's cross-entry projection carries the farm owner too."""
        zone_a = await self.setup_zone("Zone A")
        a1 = await self.add_tank(zone_a, "Tank A1", self.register_depth("a1", object_id="a1").entity_id)
        a2 = await self.add_tank(zone_a, "Tank A2", self.register_depth("a2", object_id="a2").entity_id)
        farm = await self.setup_farm()
        farm_switch = self.make_switch("farm_siren", "farm_siren")
        farm_group = await self.create_group(farm, [a1], farm_switch)
        zone_switch = self.make_switch("zone_siren", "zone_siren")
        zone_group = await self.create_group(zone_a, [a2], zone_switch)
        farm_views = {view["id"]: view for view in farm.runtime_data.auto.alarm_groups_view()}
        self.assertEqual(farm_views[farm_group["id"]]["owner_entry_id"], farm.entry_id)
        zone_views = {view["id"]: view for view in zone_a.runtime_data.auto.alarm_groups_view()}
        self.assertEqual(zone_views[zone_group["id"]]["owner_entry_id"], zone_a.entry_id)
        # The zone tank projects the FARM group: its view names the farm owner.
        projected = zone_a.runtime_data.auto.snapshot(a1).get("alarm_group") or {}
        self.assertEqual(projected.get("id"), farm_group["id"])
        self.assertEqual(projected.get("owner_entry_id"), farm.entry_id)

    async def test_farm_group_ws_transport_reads_and_acts_on_owner(self):
        """Batch 3: the card transport serves a farm entry's groups (auto/get)
        and admits group actions addressed to the farm owner; the same group
        addressed to a member's zone entry fails closed (stale_source)."""
        zone_a = await self.setup_zone("Zone A")
        src = self.register_depth("a1", object_id="a1")
        a1 = await self.add_tank(zone_a, "Tank A1", src.entity_id)
        await zone_a.runtime_data.settings.async_edit_zone_policy(
            {"alarm_lower_m": 1.0, "low_alarm_enabled": True}, _authorize)
        farm = await self.setup_farm()
        switch = self.make_switch("farm_siren", "farm_siren")
        self.install_driver(switch)
        group = await self.create_group(farm, [a1], switch)
        gid = group["id"]
        farm_request, _ = await settings_client(self.hass, farm)
        zone_request, _ = await settings_client(self.hass, zone_a)
        get = await farm_request("auto/get", type="uninus_water_control/auto/get")
        self.assertTrue(get["success"], get)
        self.assertEqual(get["result"]["tanks"], [])
        view, = get["result"]["alarm_groups"]
        self.assertEqual(view["id"], gid)
        self.assertEqual(view["owner_entry_id"], farm.entry_id)
        binding = view["binding_version"]
        arm = await farm_request("set", type="uninus_water_control/alarm_group/set",
                                 group_id=gid, action="arm", binding_version=binding)
        self.assertTrue(arm["success"], arm)
        self.assertIs(arm["result"]["alarm_groups"][0]["armed"], True)
        off = await farm_request("set", type="uninus_water_control/alarm_group/set",
                                 group_id=gid, action="disarm", binding_version=binding)
        self.assertTrue(off["success"], off)
        self.assertIs(off["result"]["alarm_groups"][0]["armed"], False)
        # The member's zone entry does not own the group: closed, not rerouted.
        wrong = await zone_request("set", type="uninus_water_control/alarm_group/set",
                                   group_id=gid, action="arm", binding_version=binding)
        self.assertFalse(wrong["success"], wrong)
        self.assertEqual(wrong["error"]["code"], "stale_source")
        # The zone tank's projection carries the farm owner through auto/get.
        zone_get = await zone_request("auto/get", type="uninus_water_control/auto/get")
        self.assertTrue(zone_get["success"], zone_get)
        projected = zone_get["result"]["tanks"][0].get("alarm_group") or {}
        self.assertEqual(projected.get("owner_entry_id"), farm.entry_id)

    # ------------------------------------------------- startup-race regressions

    async def test_farm_group_first_source_proof_establishes_when_zone_peers_load_late(self):
        """Startup race: a farm demand constructed before its zone peers load
        starts with empty source proofs, so every member reads
        source_unavailable. The first reconcile after the peers resolve must
        capture a first-time proof and restore the member — the fix for the
        production site whose farm entry attached before its zones."""
        src = self.register_depth("race_src", object_id="race_src")
        self.set_level(src, "1.4")  # healthy level, above the low threshold
        policy = {"alarm": (1.0,), "high_alarm": (2.0,),
                  "low_alarm_enabled": True, "high_alarm_enabled": True}
        holder = {"zones": []}  # zone peers not loaded yet at construction
        demand = SharedAlarmDemand(
            self.hass, ("race_tank",), zones=lambda: holder["zones"],
            eligible=lambda ident: True, policy=lambda ident: policy,
            changed=lambda: None)
        self.addCleanup(demand.detach)
        # No peer loaded: nothing can be proven, so the member is dark.
        self.assertEqual(demand.member_status(), {"race_tank": "source_unavailable"})
        self.assertEqual(demand._source_proofs, {})
        # The zone peers finish loading; the tank record now resolves.
        holder["zones"] = [{"id": "race_zone", "name": "Race Zone", "tanks": [{
            "id": "race_tank", "name": "Race Tank",
            "level_sensor": src.entity_id, "level_sensor_registry_id": src.id}]}]
        demand.reconcile()
        # First resolution with the peer present is that member's verification.
        self.assertEqual(demand.member_status(), {"race_tank": "normal"})
        row = er.async_get(self.hass).async_get(src.entity_id)
        self.assertEqual(demand._source_proofs["race_tank"], tuple(registry_identity(row)))

    async def test_farm_group_revoked_source_does_not_self_restore_after_identity_drift(self):
        """Revocation semantics survive the first-time-proof fix: once a
        member's registry identity drifts, its source is revoked and stays
        unavailable across later reconciles. Rolling the identity metadata
        back does not restore it — only a newly verified binding can."""
        src = self.register_depth("revoke_src", object_id="revoke_src")
        self.set_level(src, "1.4")
        policy = {"alarm": (1.0,), "high_alarm": (2.0,),
                  "low_alarm_enabled": True, "high_alarm_enabled": True}
        holder = {"zones": [{"id": "revoke_zone", "name": "Revoke Zone", "tanks": [{
            "id": "revoke_tank", "name": "Revoke Tank",
            "level_sensor": src.entity_id, "level_sensor_registry_id": src.id}]}]}
        demand = SharedAlarmDemand(
            self.hass, ("revoke_tank",), zones=lambda: holder["zones"],
            eligible=lambda ident: True, policy=lambda ident: policy,
            changed=lambda: None)
        self.addCleanup(demand.detach)
        registry = er.async_get(self.hass)
        original_unique = src.unique_id
        # Baseline: peers present at construction, so the proof is captured
        # and the member is healthy.
        demand.reconcile()
        self.assertEqual(demand.member_status(), {"revoke_tank": "normal"})
        self.assertIn("revoke_tank", demand._source_proofs)
        # Identity drift: the sensor re-registers under a new unique_id.
        registry.async_update_entity(src.entity_id, new_unique_id="revoke_drifted")
        demand.reconcile()
        self.assertEqual(demand.member_status(), {"revoke_tank": "source_unavailable"})
        self.assertIn("revoke_tank", demand._revoked_sources)
        # Rolling the identity back must not self-restore the revoked source.
        registry.async_update_entity(src.entity_id, new_unique_id=original_unique)
        demand.reconcile()
        demand.reconcile()
        self.assertEqual(demand.member_status(), {"revoke_tank": "source_unavailable"})

    async def test_farm_group_started_refresh_reclaims_source_proof_after_race(self):
        """Engine-level startup-race fix: EVENT_HOMEASSISTANT_STARTED is the
        deterministic refresh at which every attached farm group reconciles.
        Simulating the race precondition — a demand that attached before its
        zone peers were ready and so carries no source proof — the started
        refresh must reconcile the group and re-claim the proof through the
        first-time verification in _sources(), instead of leaving the member
        source_unavailable for the whole run (auto.py::_started together with
        alarm_group.py::_sources)."""
        zone_a = await self.setup_zone("Zone A")
        src = self.register_depth("started_src", object_id="started_src")
        a1 = await self.add_tank(zone_a, "Tank A1", src.entity_id)
        await zone_a.runtime_data.settings.async_edit_zone_policy(
            {"alarm_lower_m": 1.0, "low_alarm_enabled": True}, _authorize)
        self.set_level(src, "1.4")  # healthy level, above the low threshold
        farm = await self.setup_farm()
        switch = self.make_switch("started_siren", "started_siren")
        group = await self.create_group(farm, [a1], switch)
        gid = group["id"]
        demand = farm.runtime_data.auto._alarm_groups[gid][1]
        # Healthy baseline: the member is proven against the live registry.
        self.assertEqual(demand.member_status(), {a1: "normal"})
        identity = tuple(registry_identity(er.async_get(self.hass).async_get(src.entity_id)))
        self.assertEqual(demand._source_proofs[a1], identity)
        # Race precondition: a demand attached before its peers carried no
        # proof. Drop it; only a reconcile may re-claim it, not a bare read.
        demand._source_proofs.clear()
        self.assertEqual(demand._source_proofs, {})
        # The deterministic started-refresh reconciles every attached group.
        self.hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await self.settle()
        # The refresh re-claimed the proof through first-time verification.
        self.assertEqual(demand._source_proofs.get(a1), identity)
        self.assertEqual(demand.member_status(), {a1: "normal"})


if __name__ == "__main__":
    unittest.main()