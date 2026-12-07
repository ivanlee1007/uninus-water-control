"""Run the commissioned controls through isolated Home Assistant Core."""

import asyncio
import shutil
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import voluptuous as vol
from homeassistant import auth, loader
from homeassistant.config_entries import ConfigEntries, ConfigEntryState
from homeassistant.core import Context, HomeAssistant, ServiceCall
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import frame

import options_menu
from water_settings_ws import compare, settings_client

DOMAIN = "uninus_water_control"
SOURCE = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN


class NativeActuationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        shutil.copytree(SOURCE, Path(directory.name) / "custom_components" / DOMAIN)
        self.directory = directory.name
        await self.boot_core()
        depth = self.registry.async_get_or_create("sensor", "test_probe", "depth", suggested_object_id="depth")
        self.refill = self.make_output("refill")
        self.alarm = self.make_output("alarm")
        self.depth = depth.entity_id
        self.set_depth("1.25")

    async def boot_core(self):
        self.hass = hass = HomeAssistant(self.directory)
        self.addAsyncCleanup(hass.async_stop)
        frame.async_setup(hass)
        loader.async_setup(hass)
        hass.config_entries = ConfigEntries(hass, {})
        await dr.async_load(hass)
        await er.async_load(hass)
        hass.auth = await auth.auth_manager_from_config(hass, [], [])
        actor = await hass.auth.async_create_user("Test operator", group_ids=["system-admin"])
        self.actor = Context(user_id=actor.id)
        await hass.config_entries.async_initialize()
        await hass.async_start()
        self.registry = er.async_get(hass)
        self.calls = asyncio.Queue()
        self.effects = []
        self.on_ack = asyncio.Event()
        self.on_ack.set()
        self.held_off = None
        self.off_ack = asyncio.Event()
        self.off_ack.set()
        self.drop_feedback = set()
        self.addAsyncCleanup(self.release_ack)
        hass.services.async_register("switch", "turn_on", self.handle_switch)
        hass.services.async_register("switch", "turn_off", self.handle_switch)

    def make_output(self, unique, object_id=None):
        row = self.registry.async_get_or_create("switch", "test_probe", unique, suggested_object_id=object_id or unique)
        self.hass.states.async_set(row.entity_id, "off")
        return row.entity_id

    def set_depth(self, state):
        self.hass.states.async_set(self.depth, state, {"unit_of_measurement": "m"})

    async def release_ack(self):
        self.on_ack.set()
        self.off_ack.set()

    async def handle_switch(self, call: ServiceCall):
        entity = call.data["entity_id"]
        value = "on" if call.service == "turn_on" else "off"
        self.effects.append((entity, value))
        self.calls.put_nowait((entity, value))
        if value == "on":
            await self.on_ack.wait()
        elif entity == self.held_off:
            await self.off_ack.wait()
        if (entity, value) not in self.drop_feedback:
            self.hass.states.async_set(entity, value)

    async def configure(self, **options):
        manager = self.hass.config_entries.flow
        form = await manager.async_init(DOMAIN, context={"source": "user"})
        result = await manager.async_configure(
            form["flow_id"],
            {
                "zone_name": "Test zone",
                "tank_name": "Test tank",
                "level_sensor": self.depth,
                "refill_switch": self.refill,
                "alarm_switch": self.alarm,
            },
        )
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY, result)
        self.entry = result["result"]
        self.tank = self.entry.data["zones"][0]["tanks"][0]["id"]
        await self.hass.async_block_till_done()
        self.assertEqual(self.entry.state, ConfigEntryState.LOADED)
        if options:
            result = await self.submit_tank(**options)
            self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY, result)
            await self.hass.async_block_till_done()
            self.assertEqual(self.entry.state, ConfigEntryState.LOADED)

    async def test_verified_refill_is_available_for_every_tank_without_enable_toggle(self):
        await self.configure()
        first_id = self.tank
        first_output = self.refill
        manager = self.hass.config_entries.options
        form = await self.tank_form()
        self.assertNotIn("commission_refill", {str(field) for field in form["data_schema"].schema})
        result = await manager.async_configure(form["flow_id"], self.tank_fields(confirm_device_cutoff=True))
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY, result)
        await self.hass.async_block_till_done()
        self.assertTrue(self.status("refill")["can_start"])
        self.assertEqual(self.effects, [])

        second_depth = self.registry.async_get_or_create("sensor", "test_probe", "depth_b").entity_id
        self.hass.states.async_set(second_depth, "1.25", {"unit_of_measurement": "m"})
        second_output = self.make_output("refill_b")
        form = await manager.async_init(self.entry.entry_id)
        form = await options_menu.category(manager, form, "add_zone")
        form = await manager.async_configure(form["flow_id"], {"next_step_id": "add_zone"})
        result = await manager.async_configure(form["flow_id"], {
            "zone_name": "Second zone", "tank_name": "Second tank",
            "level_sensor": second_depth, "refill_switch": second_output,
        })
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY, result)
        await self.hass.async_block_till_done()
        second_id = self.entry.options["zones"][1]["tanks"][0]["id"]
        self.assertIsNone(self.registry.async_get_entity_id("button", DOMAIN, f"{second_id}_refill_start"))
        self.tank = second_id
        form = await self.tank_form()
        result = await manager.async_configure(form["flow_id"], {
            "tank_name": "Second tank", "level_sensor": second_depth, "refill_switch": second_output,
            "confirm_device_cutoff": True,
        })
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY, result)
        await self.hass.async_block_till_done()
        self.assertTrue(self.status("refill")["can_start"])
        self.assertEqual(self.effects, [])

        await self.press("refill", "start")
        await self.next_call(second_output, "on")
        await self.wait_status("refill", phase="running", actual="on")
        self.tank = first_id
        await self.press("refill", "start")
        await self.next_call(first_output, "on")
        await self.wait_status("refill", phase="running", actual="on")
        await self.press("refill", "stop")
        await self.next_call(first_output, "off")
        await self.wait_status("refill", phase="idle", actual="off")
        self.tank = second_id
        self.assertEqual(self.status("refill")["actual"], "on")
        await self.press("refill", "stop")
        await self.next_call(second_output, "off")
        await self.wait_status("refill", phase="idle", actual="off")

        entry_id = self.entry.entry_id
        await self.hass.async_stop()
        await self.boot_core()
        for depth in (self.depth, second_depth):
            self.hass.states.async_set(depth, "1.25", {"unit_of_measurement": "m"})
        for output in (first_output, second_output):
            self.hass.states.async_set(output, "off")
        self.entry = self.hass.config_entries.async_get_entry(entry_id)
        self.assertTrue(await self.hass.config_entries.async_setup(entry_id))
        await self.hass.async_block_till_done()
        for self.tank in (first_id, second_id):
            self.assertTrue(self.status("refill")["can_start"])
        self.assertEqual(self.effects, [])

    async def cutoff_form(self):
        manager = self.hass.config_entries.options
        menu = await manager.async_init(self.entry.entry_id)
        category = await options_menu.category(manager, menu, "auto_refill_cutoff")
        select = await manager.async_configure(category["flow_id"], {"next_step_id": "auto_refill_cutoff"})
        return await manager.async_configure(select["flow_id"], {"tank_id": self.tank})

    async def confirm_cutoff(self):
        form = await self.cutoff_form()
        result = await self.hass.config_entries.options.async_configure(form["flow_id"], {"confirm_device_cutoff": True})
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY, result)
        await self.hass.async_block_till_done()

    async def test_legacy_refill_cap_uses_complete_same_output_cutoff_identity(self):
        await self.configure(confirm_device_cutoff=True, refill_max_runtime_seconds=600)
        await self.confirm_cutoff()
        self.assertIn("auto_refill_cutoff", self.entry.options["zones"][0]["tanks"][0])
        entry_id = self.entry.entry_id
        original = self.registry.async_get(self.refill)
        bank = self.hass.config_entries
        self.assertTrue(await bank.async_unload(entry_id))
        options = dict(self.entry.options)
        manual = dict(options["manual"])
        manual["refill"] = {key: value for key, value in manual["refill"].items() if key != "output_identity"}
        bank.async_update_entry(self.entry, options=options | {"manual": manual})
        self.assertTrue(await bank.async_setup(entry_id))
        await self.hass.async_block_till_done()
        self.assertTrue(self.status("refill")["can_start"])
        self.assertEqual(self.status("refill")["max_runtime_seconds"], 600)
        self.assertTrue(await bank.async_unload(entry_id))
        changed = self.registry.async_update_entity(self.refill, new_unique_id="changed_provider_origin")
        self.assertEqual(changed.id, original.id)
        self.assertTrue(await bank.async_setup(entry_id))
        await self.hass.async_block_till_done()
        with self.assertRaises(HomeAssistantError):
            await self.press("refill", "start")
        self.assertFalse(self.status("refill")["can_start"])
        self.assertEqual(self.status("refill")["actual"], "unknown")
        self.assertEqual(self.status("refill")["max_runtime_seconds"], 600)
        self.assertEqual(self.effects, [])

    async def boot_with_stale_cutoff(self, *, remove=False, sibling=False, owned=False, automatic=False):
        await self.configure()
        await self.confirm_cutoff()
        if sibling:
            manager = self.hass.config_entries.options
            menu = await manager.async_init(self.entry.entry_id)
            category = await options_menu.category(manager, menu, "add_tank")
            select = await manager.async_configure(category["flow_id"], {"next_step_id": "add_tank"})
            form = await manager.async_configure(select["flow_id"], {"zone_id": self.entry.data["zones"][0]["id"]})
            row = self.registry.async_get_or_create("sensor", "test_probe", "second_depth")
            self.second_depth = row.entity_id
            result = await manager.async_configure(form["flow_id"], {"tank_name": "Other tank", "level_sensor": self.second_depth})
            self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY, result)
            await self.hass.async_block_till_done()
        entry_id = self.entry.entry_id
        if automatic:
            zone = self.entry.runtime_data.zones[0]["id"]
            request, _ = await settings_client(self.hass, self.entry)
            before = await request("get")
            self.assertTrue(before["success"], before)
            saved = await request("save", **compare(before["result"]), changes={
                "zones": [{"id": zone, "refill": [0.5, 1.9]}],
                "tanks": [{"id": self.tank, "scale_max_m": 2}],
            })
            self.assertTrue(saved["success"], saved)
            picked = await request("set", type=f"{DOMAIN}/auto/set", tank_id=self.tank, enabled=True,
                                   cutoff_confirmed=True)
            self.assertTrue(picked["success"], picked)
            self.assertEqual(self.effects, [])
        if owned:
            manager = self.hass.config_entries.options
            menu = await manager.async_init(entry_id)
            category = await options_menu.category(manager, menu, "enroll_topology")
            form = await manager.async_configure(category["flow_id"], {"next_step_id": "enroll_topology"})
            result = await manager.async_configure(form["flow_id"], {"confirm_device_cutoff": True})
            self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY, result)
            await self.hass.async_stop()
            await self.boot_core()
            self.entry = self.hass.config_entries.async_get_entry(entry_id)
            self.assertFalse(await self.hass.config_entries.async_setup(entry_id))
            self.assertEqual(self.entry.data["topology_enrollment"]["phase"], "owned")
        await self.hass.async_stop()
        await self.boot_core()
        self.entry = self.hass.config_entries.async_get_entry(entry_id)
        old = self.registry.async_get(self.refill)
        if remove:
            self.registry.async_remove(self.refill)
            self.assertEqual(self.make_output("replacement", "refill"), self.refill)
        else:
            changed = self.registry.async_update_entity(self.refill, new_unique_id="replacement")
            self.assertEqual(changed.id, old.id)
        self.set_depth("1.25")
        self.hass.states.async_set(self.refill, "off")
        self.hass.states.async_set(self.alarm, "off")
        self.assertTrue(await self.hass.config_entries.async_setup(entry_id))
        await self.hass.async_block_till_done()
        self.assertEqual(self.status("refill")["actual"], "unknown")
        self.assertFalse(self.status("refill")["can_start"])
        self.assertEqual(self.effects, [])

    async def test_cold_removed_output_can_rebind_only_after_independent_isolation(self):
        await self.boot_with_stale_cutoff(remove=True)
        options = self.entry.options
        manager = self.hass.config_entries.options
        form = await self.tank_form()
        payload = self.tank_fields(confirm_device_cutoff=True)
        refused = await manager.async_configure(form["flow_id"], payload)
        self.assertEqual(refused.get("errors"), {"confirm_old_refill_isolated": "old_output_isolation_required"}, refused)
        self.assertIs(self.entry.options, options)
        self.assertEqual(self.effects, [])
        self.assertEqual(self.status("refill")["actual"], "unknown")
        self.hass.states.async_set(self.refill, "on")
        refused = await manager.async_configure(form["flow_id"], payload | {"confirm_old_refill_isolated": True})
        self.assertEqual(refused.get("reason"), "manual_output_not_off", refused)
        self.assertIs(self.entry.options, options)
        self.assertEqual(self.status("refill")["actual"], "unknown")
        self.hass.states.async_set(self.refill, "off")
        saved = await self.submit_tank(confirm_device_cutoff=True, confirm_old_refill_isolated=True)
        self.assertEqual(saved["type"], FlowResultType.CREATE_ENTRY, saved)
        await self.hass.async_block_till_done()
        self.assertTrue(self.status("refill")["can_start"])
        self.assertEqual(self.effects, [])
        await self.press("refill", "start")
        await self.next_call(self.refill, "on")
        await self.press("refill", "stop")
        await self.next_call(self.refill, "off")

    async def test_cold_changed_output_cutoff_form_requires_separate_isolation(self):
        await self.boot_with_stale_cutoff()
        options = self.entry.options
        manager = self.hass.config_entries.options
        form = await self.cutoff_form()
        refused = await manager.async_configure(form["flow_id"], {"confirm_device_cutoff": True})
        self.assertEqual(refused.get("errors"), {"confirm_old_refill_isolated": "old_output_isolation_required"}, refused)
        self.assertIs(self.entry.options, options)
        self.assertEqual(self.effects, [])
        saved = await manager.async_configure(form["flow_id"], {"confirm_device_cutoff": True, "confirm_old_refill_isolated": True})
        self.assertEqual(saved["type"], FlowResultType.CREATE_ENTRY, saved)
        await self.hass.async_block_till_done()
        self.assertTrue(self.status("refill")["can_start"])
        self.assertEqual(self.effects, [])

    async def test_cold_stale_output_does_not_block_native_sibling_rename(self):
        await self.boot_with_stale_cutoff(remove=True, sibling=True)
        owner = self.entry.runtime_data
        stale = owner.roles[self.tank, "refill"]
        zones = owner.zones
        self.tank = zones[0]["tanks"][1]["id"]
        form = await self.tank_form()
        result = await self.hass.config_entries.options.async_configure(form["flow_id"], {
            "tank_name": "New sibling label", "level_sensor": self.second_depth,
        })
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY, result)
        await self.hass.async_block_till_done()
        self.assertIs(self.entry.runtime_data, owner)
        self.assertEqual(owner.zones[0]["tanks"][0], zones[0]["tanks"][0])
        self.assertEqual(owner.zones[0]["tanks"][1]["name"], "New sibling label")
        self.assertEqual(self.entry.options["zones"], owner.zones)
        self.tank = zones[0]["tanks"][0]["id"]
        self.assertIs(owner.roles[self.tank, "refill"], stale)
        self.assertFalse(stale.can_release)
        self.assertEqual(self.status("refill")["actual"], "unknown")
        self.assertEqual(self.effects, [])

    async def test_owned_cold_rename_and_rebind_preserve_disk_and_ownership_boundaries(self):
        await self.boot_with_stale_cutoff(remove=True, sibling=True, owned=True)
        owner = self.entry.runtime_data
        settings = owner.settings
        options = self.entry.options
        tank_id = self.tank
        stale = owner.roles[tank_id, "refill"]
        old_image = await settings._async_read_file()
        self.tank = settings.zones[0]["tanks"][1]["id"]
        manager = self.hass.config_entries.options
        form = await self.tank_form()
        result = await manager.async_configure(form["flow_id"], {
            "tank_name": "Owned sibling label", "level_sensor": self.second_depth,
        })
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY, result)
        self.assertIs(self.entry.runtime_data, owner)
        self.assertIs(owner.roles[tank_id, "refill"], stale)
        self.assertFalse(stale.can_release)
        self.assertIs(self.entry.options, options)
        renamed = await settings._async_read_file()
        self.assertEqual(renamed["topology"]["zones"][0]["tanks"][0], old_image["topology"]["zones"][0]["tanks"][0])
        self.assertEqual(renamed["topology"]["zones"][0]["tanks"][1]["name"], "Owned sibling label")
        self.assertEqual(renamed["tanks"], old_image["tanks"])
        self.assertEqual(renamed["zones"], old_image["zones"])
        self.tank = tank_id
        saved = await self.submit_tank(confirm_device_cutoff=True, confirm_old_refill_isolated=True)
        self.assertEqual(saved["type"], FlowResultType.CREATE_ENTRY, saved)
        self.assertIsNot(self.entry.runtime_data, owner)
        self.assertIs(self.entry.options, options)
        self.assertEqual(stale.actual, "unknown")
        self.assertTrue(self.status("refill")["can_start"])
        persisted = await self.entry.runtime_data.settings._async_read_file()
        self.assertEqual(persisted["topology"]["zones"][0]["tanks"][1]["name"], "Owned sibling label")
        self.assertEqual(persisted["topology"]["manual"]["refill"]["output"], self.registry.async_get(self.refill).id)
        self.assertEqual(self.effects, [])

    async def test_cold_missing_identity_cannot_release_retained_automatic_owner(self):
        await self.boot_with_stale_cutoff(automatic=True)
        owner = self.entry.runtime_data
        role = owner.roles[self.tank, "refill"]
        self.assertIsNotNone(role.auto_owner)
        options = self.entry.options
        form = await self.cutoff_form()
        self.assertNotIn("confirm_old_refill_isolated", {str(field) for field in form["data_schema"].schema})
        result = await self.hass.config_entries.options.async_configure(form["flow_id"], {"confirm_device_cutoff": True})
        self.assertEqual(result.get("reason"), "manual_outputs_unsettled", result)
        self.assertIs(self.entry.options, options)
        self.assertIs(self.entry.runtime_data, owner)
        self.assertIsNotNone(role.auto_owner)
        self.assertFalse(role.can_release)
        self.assertEqual(self.effects, [])

    async def test_confirmation_does_not_follow_an_open_form_across_unique_id_change(self):
        await self.configure()
        form = await self.tank_form()
        original = self.registry.async_get(self.refill)
        changed = self.registry.async_update_entity(self.refill, new_unique_id="changed_provider_origin")
        self.assertEqual(changed.id, original.id)
        self.assertEqual(changed.entity_id, original.entity_id)
        result = await self.hass.config_entries.options.async_configure(
            form["flow_id"], self.tank_fields(confirm_device_cutoff=True)
        )
        self.assertEqual(result.get("errors"), {"refill_switch": "output_source_changed"}, result)
        self.assertEqual(dict(self.entry.options), {})
        self.assertEqual(self.effects, [])

    async def test_fresh_confirmation_replaces_retired_previously_settled_identity_without_redirecting_off(self):
        await self.configure(confirm_device_cutoff=True, refill_max_runtime_seconds=600)
        self.assertTrue(self.status("refill")["can_start"])
        old = self.registry.async_get(self.refill)
        new = self.registry.async_update_entity(self.refill, new_unique_id="changed_provider_origin")
        self.assertEqual(old.id, new.id)
        await self.hass.async_block_till_done()
        self.assertFalse(self.status("refill")["can_start"])
        self.assertEqual(self.status("refill")["actual"], "unknown")
        with self.assertRaises(HomeAssistantError):
            await self.press("refill", "start")
        self.assertEqual(self.effects, [])
        saved = await self.submit_tank(confirm_device_cutoff=True)
        self.assertEqual(saved["type"], FlowResultType.CREATE_ENTRY, saved)
        await self.hass.async_block_till_done()
        self.assertTrue(self.status("refill")["can_start"])
        self.assertEqual(self.status("refill")["max_runtime_seconds"], 600)
        self.assertEqual(self.effects, [])

        self.registry.async_update_entity(self.refill, new_unique_id="changed_again")
        await self.hass.async_block_till_done()
        manager = self.hass.config_entries.options
        menu = await manager.async_init(self.entry.entry_id)
        category = await options_menu.category(manager, menu, "auto_refill_cutoff")
        select = await manager.async_configure(category["flow_id"], {"next_step_id": "auto_refill_cutoff"})
        form = await manager.async_configure(select["flow_id"], {"tank_id": self.tank})
        result = await manager.async_configure(form["flow_id"], {"confirm_device_cutoff": True})
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY, result)
        await self.hass.async_block_till_done()
        self.assertTrue(self.status("refill")["can_start"])
        self.assertEqual(self.status("refill")["max_runtime_seconds"], 600)
        self.assertEqual(self.effects, [])

    async def test_identity_drift_cannot_retire_a_pending_manual_command(self):
        await self.configure(confirm_device_cutoff=True)
        old = self.registry.async_get(self.refill)
        self.on_ack.clear()
        try:
            await self.press("refill", "start")
            await self.next_call(self.refill, "on")
            self.registry.async_update_entity(self.refill, new_unique_id="provider_changed_during_io")
            await self.wait_status("refill", actual="unknown", pending_on=True, can_start=False)
            blocked = await self.submit_tank(confirm_device_cutoff=True)
            self.assertEqual(blocked.get("reason"), "manual_outputs_unsettled", blocked)
            self.assertEqual(self.effects, [(self.refill, "on")])
        finally:
            self.registry.async_update_entity(self.refill, new_unique_id=old.unique_id)
            self.on_ack.set()
        await self.wait_status("refill", actual="off", pending_on=False, pending_off=False)

    async def test_cannot_commission_an_on_output_from_native_settings(self):
        await self.configure()
        options = self.entry.options
        self.hass.states.async_set(self.refill, "on")
        result = await self.submit_tank(confirm_device_cutoff=True)
        self.assertEqual(result.get("reason"), "manual_output_not_off", result)
        self.assertIs(self.entry.options, options)
        self.assertEqual(self.effects, [])
        self.assertEqual(self.hass.states.get(self.refill).state, "on")

    async def test_changing_only_level_source_keeps_explicit_refill_proof_and_cap(self):
        await self.configure(confirm_device_cutoff=True, refill_max_runtime_seconds=600)
        replacement = self.registry.async_get_or_create("sensor", "test_probe", "next_level")
        self.hass.states.async_set(replacement.entity_id, "1.25", {"unit_of_measurement": "m"})
        old = dict(self.entry.options["manual"]["refill"])
        saved = await self.submit_tank(level_sensor=replacement.entity_id, refill_max_runtime_seconds=600)
        self.assertEqual(saved["type"], FlowResultType.CREATE_ENTRY, saved)
        await self.hass.async_block_till_done()
        self.assertTrue(self.status("refill")["can_start"])
        self.assertEqual(self.entry.options["manual"]["refill"], old | {"source": replacement.id})
        self.assertEqual(self.effects, [])

    async def submit_tank(self, **options):
        form = await self.tank_form()
        return await self.hass.config_entries.options.async_configure(form["flow_id"], self.tank_fields(**options))

    async def tank_form(self):
        manager = self.hass.config_entries.options
        form = await manager.async_init(self.entry.entry_id)
        form = await options_menu.category(manager, form, "edit_tank")
        form = await manager.async_configure(form["flow_id"], {"next_step_id": "edit_tank"})
        return await manager.async_configure(form["flow_id"], {"tank_id": self.tank})

    def tank_fields(self, **options):
        return {
            "tank_name": "Test tank",
            "level_sensor": self.depth,
            "refill_switch": self.refill,
            "alarm_switch": self.alarm,
            **options,
        }

    async def press(self, role, action, context=None):
        entity = self.registry.async_get_entity_id("button", DOMAIN, f"{self.tank}_{role}_{action}")
        self.assertIsNotNone(entity, (role, action))
        await self.hass.services.async_call(
            "button", "press", {"entity_id": entity}, blocking=True, context=context or self.actor
        )

    async def next_call(self, entity, value):
        self.assertEqual(await asyncio.wait_for(self.calls.get(), 1), (entity, value))

    def status(self, role):
        entity = self.registry.async_get_entity_id("sensor", DOMAIN, f"{self.tank}_{role}_status")
        return self.hass.states.get(entity).attributes["uninus_water_manual"]

    async def wait_status(self, role, **expected):
        async with asyncio.timeout(4):
            while not all(self.status(role)[key] == value for key, value in expected.items()):
                await asyncio.sleep(0.005)

    async def test_manual_refill_start_then_stop(self):
        await self.configure(confirm_device_cutoff=True)
        self.assertEqual(self.effects, [])
        await self.press("refill", "start")
        await self.next_call(self.refill, "on")
        self.assertEqual(self.hass.states.get(self.refill).state, "on")
        await self.press("refill", "stop")
        await self.next_call(self.refill, "off")
        self.assertEqual(self.hass.states.get(self.refill).state, "off")
        self.assertEqual(self.hass.states.get(self.alarm).state, "off")

    async def test_independent_alarm_without_valid_level(self):
        await self.configure()
        form = await self.tank_form()
        fields = {str(field) for field in form["data_schema"].schema}
        # Run the same scenario against the old combined confirmation too.
        ack = "confirm_alarm_cutoff" if "confirm_alarm_cutoff" in fields else "confirm_device_cutoff"
        result = await self.hass.config_entries.options.async_configure(
            form["flow_id"], self.tank_fields(commission_alarm=True, **{ack: True})
        )
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY, result)
        await self.hass.async_block_till_done()
        self.assertIsNone(self.registry.async_get_entity_id("button", DOMAIN, f"{self.tank}_refill_start"))
        self.assertNotIn("refill", self.entry.options["manual"])
        self.set_depth("unavailable")
        self.assertEqual(self.effects, [])
        await self.press("alarm", "start")
        await self.next_call(self.alarm, "on")
        self.assertEqual(self.hass.states.get(self.refill).state, "off")
        await self.press("alarm", "stop")
        await self.next_call(self.alarm, "off")
        self.assertEqual(self.hass.states.get(self.alarm).state, "off")

    async def test_same_device_channels_can_be_bound_and_commissioned_independently(self):
        await self.configure()
        device = dr.async_get(self.hass).async_get_or_create(
            config_entry_id=self.entry.entry_id, identifiers={("test_probe", "dual_relay")},
        )
        self.registry.async_update_entity(self.refill, device_id=device.id)
        alarm = self.make_output("second_channel")
        self.registry.async_update_entity(alarm, device_id=device.id)
        result = await self.submit_tank(alarm_switch=alarm, commission_alarm=True,
                                        confirm_alarm_cutoff=True, confirm_device_cutoff=True)
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY, result)
        await self.hass.async_block_till_done()
        for role, switch, peer in (("refill", self.refill, alarm), ("alarm", alarm, self.refill)):
            await self.press(role, "start")
            await self.next_call(switch, "on")
            await self.wait_status(role, actual="on")
            self.assertEqual(self.hass.states.get(peer).state, "off")
            await self.press(role, "stop")
            await self.next_call(switch, "off")
            await self.wait_status(role, actual="off", phase="idle")

    async def test_stop_beats_pending_on_and_late_on_is_closed(self):
        await self.configure(confirm_device_cutoff=True)
        self.on_ack.clear()
        await self.press("refill", "start")
        await self.next_call(self.refill, "on")
        await self.wait_status("refill", phase="starting", pending_on=True, actual="off")
        with self.assertRaises(HomeAssistantError):
            await self.press("refill", "start")
        await self.press("refill", "stop")
        await self.next_call(self.refill, "off")
        await self.wait_status("refill", phase="stopping", pending_on=True, actual="off")
        self.assertFalse(self.on_ack.is_set())
        self.on_ack.set()
        await self.next_call(self.refill, "off")
        await self.wait_status("refill", phase="idle", pending_on=False, pending_off=False, actual="off")
        self.assertEqual(self.effects, [(self.refill, "on"), (self.refill, "off"), (self.refill, "off")])

    async def test_invalid_level_event_revokes_even_when_immediately_restored(self):
        await self.configure(confirm_device_cutoff=True)
        await self.press("refill", "start")
        await self.next_call(self.refill, "on")
        await self.wait_status("refill", phase="running", actual="on")
        self.set_depth("unavailable")
        self.set_depth("1.25")
        await self.next_call(self.refill, "off")
        await self.wait_status("refill", phase="fault", actual="off", fault="source_invalid")
        await self.press("refill", "reset")
        await self.wait_status("refill", phase="idle", can_start=True)
        self.assertEqual(self.effects, [(self.refill, "on"), (self.refill, "off")])

    async def test_idle_feedback_loss_recovers_without_commands(self):
        await self.configure(commission_alarm=True, confirm_alarm_cutoff=True, confirm_device_cutoff=True)
        pairs = (("refill", self.refill), ("alarm", self.alarm))
        for role, entity in pairs:
            await self.wait_status(role, phase="idle", actual="off")
            self.hass.states.async_set(entity, "unavailable")
        for role, _ in pairs:
            await self.wait_status(role, phase="unknown", actual="unknown", fault=None, can_start=False)
        with self.assertRaises(HomeAssistantError):
            await self.press("refill", "start")
        for role, entity in pairs:
            self.hass.states.async_set(entity, "off")
            await self.wait_status(role, phase="idle", actual="off", fault=None, can_start=True)
        self.assertEqual(self.effects, [])

    async def test_idle_feedback_recovery_to_on_requires_fault_reset(self):
        await self.configure(confirm_device_cutoff=True)
        await self.wait_status("refill", phase="idle", actual="off")
        self.hass.states.async_set(self.refill, "unavailable")
        await self.wait_status("refill", phase="unknown", actual="unknown", fault=None)
        self.hass.states.async_set(self.refill, "on")
        await self.next_call(self.refill, "off")
        await self.wait_status("refill", phase="fault", actual="off", fault="unexpected_on", can_start=False)
        self.assertEqual(self.effects, [(self.refill, "off")])
        self.drop_feedback.add((self.refill, "off"))
        self.hass.states.async_set(self.refill, "unavailable")
        await self.next_call(self.refill, "off")
        await self.wait_status("refill", phase="stopping", fault="unexpected_on")
        self.hass.states.async_set(self.refill, "off")
        await self.wait_status("refill", phase="fault", actual="off", fault="unexpected_on", can_start=False)
        self.assertEqual(self.effects, [(self.refill, "off"), (self.refill, "off")])

    async def test_unconfirmed_stop_never_projects_off(self):
        await self.configure(confirm_device_cutoff=True)
        await self.press("refill", "start")
        await self.next_call(self.refill, "on")
        self.drop_feedback.add((self.refill, "off"))
        self.hass.states.async_set(self.refill, "unavailable")
        await self.next_call(self.refill, "off")
        await self.wait_status("refill", phase="stopping", actual="unknown", can_start=False)
        with self.assertRaises(HomeAssistantError):
            await self.press("refill", "reset")
        self.assertEqual(await asyncio.wait_for(self.calls.get(), 3), (self.refill, "off"))
        self.hass.states.async_set(self.refill, "off")
        await self.wait_status("refill", phase="fault", actual="off", fault="output_unknown")

    async def test_reused_output_id_is_never_given_off_authority(self):
        await self.configure(confirm_device_cutoff=True)
        await self.press("refill", "start")
        await self.next_call(self.refill, "on")
        self.registry.async_remove(self.refill)
        self.hass.states.async_remove(self.refill)
        self.assertEqual(self.make_output("replacement", "refill"), self.refill)
        await self.wait_status("refill", phase="stopping", actual="unknown", fault="output_binding_changed")
        await self.press("refill", "stop")
        with self.assertRaises(HomeAssistantError):
            await self.press("refill", "start")
        self.assertEqual(self.effects, [(self.refill, "on")])

    async def test_core_read_only_user_and_system_call_cannot_start(self):
        await self.configure(confirm_device_cutoff=True)
        reader = await self.hass.auth.async_create_user("Read only", group_ids=["system-read-only"])
        for context in (Context(user_id=reader.id), Context()):
            with self.assertRaises(Unauthorized):
                await self.press("refill", "start", context)
        self.assertEqual(self.effects, [])

    async def test_start_is_opt_in_cutoff_required_and_shared_output_rejected(self):
        await self.configure()
        self.assertIsNone(self.registry.async_get_entity_id("button", DOMAIN, f"{self.tank}_refill_start"))
        for values, error in (
            ({"refill_max_runtime_seconds": 61}, {"confirm_device_cutoff": "cutoff_required"}),
            (
                {"confirm_device_cutoff": True, "alarm_switch": self.refill},
                {"alarm_switch": "shared_output"},
            ),
        ):
            result = await self.submit_tank(**values)
            self.assertEqual(result["type"], FlowResultType.FORM)
            self.assertEqual(result["errors"], error)
            self.assertEqual(dict(self.entry.options), {})
        self.assertEqual(self.effects, [])

    async def test_native_options_and_start_accept_refill_at_1800_seconds(self):
        await self.configure()
        values = {"commission_alarm": True, "confirm_alarm_cutoff": True, "confirm_device_cutoff": True}
        for field, seconds in (("refill_max_runtime_seconds", 1801), ("alarm_max_runtime_seconds", 301)):
            form = await self.tank_form()
            with self.assertRaises(vol.Invalid):
                await self.hass.config_entries.options.async_configure(
                    form["flow_id"], self.tank_fields(**values, **{field: seconds})
                )
            self.hass.config_entries.options.async_abort(form["flow_id"])
            self.assertEqual(dict(self.entry.options), {})
            self.assertEqual(self.effects, [])
        result = await self.submit_tank(**values, refill_max_runtime_seconds=1800, alarm_max_runtime_seconds=300)
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY, result)
        await self.hass.async_block_till_done()
        self.assertIsNotNone(self.registry.async_get_entity_id("button", DOMAIN, f"{self.tank}_refill_start"))
        await self.wait_status("refill", phase="idle", max_runtime_seconds=1800, can_start=True)
        await self.wait_status("alarm", phase="idle", max_runtime_seconds=300, can_start=True)
        await self.press("refill", "start")
        await self.next_call(self.refill, "on")
        await self.wait_status("refill", phase="running", actual="on")
        await self.press("refill", "stop")
        await self.next_call(self.refill, "off")
        await self.wait_status("refill", phase="idle", actual="off")
        self.assertEqual(self.effects, [(self.refill, "on"), (self.refill, "off")])

    async def test_native_options_reopens_the_saved_commissioning_for_this_tank_only(self):
        await self.configure(confirm_device_cutoff=True)
        await self.wait_status("refill", phase="idle", max_runtime_seconds=60)
        manager = self.hass.config_entries.options

        def assert_suggestions(form, *, alarm):
            markers = {key.schema: key for key in form["data_schema"].schema}
            self.assertNotIn("commission_refill", markers)
            self.assertIs(markers["commission_alarm"].description["suggested_value"], alarm)
            for key in ("confirm_device_cutoff", "confirm_alarm_cutoff"):
                cutoff = markers[key]
                self.assertIs(cutoff.default, vol.UNDEFINED)
                self.assertFalse((cutoff.description or {}).get("suggested_value", False))

        form = await self.tank_form()
        assert_suggestions(form, alarm=False)
        rejected = await manager.async_configure(
            form["flow_id"], self.tank_fields(commission_alarm=True)
        )
        self.assertEqual(rejected["errors"], {"confirm_alarm_cutoff": "cutoff_required"})
        assert_suggestions(rejected, alarm=True)
        manager.async_abort(rejected["flow_id"])

        spare = self.registry.async_get_or_create("sensor", "test_probe", "spare", suggested_object_id="spare")
        self.hass.states.async_set(spare.entity_id, "1.25", {"unit_of_measurement": "m"})
        menu = await manager.async_init(self.entry.entry_id)
        category = await options_menu.category(manager, menu, "add_tank")
        zone_form = await manager.async_configure(category["flow_id"], {"next_step_id": "add_tank"})
        zone_id = self.entry.data["zones"][0]["id"]
        add = await manager.async_configure(zone_form["flow_id"], {"zone_id": zone_id})
        saved = await manager.async_configure(add["flow_id"], {"tank_name": "Uncommissioned", "level_sensor": spare.entity_id})
        self.assertEqual(saved["type"], FlowResultType.CREATE_ENTRY, saved)
        await self.hass.async_block_till_done()
        original = self.tank
        self.tank, = (tank["id"] for tank in self.entry.options["zones"][0]["tanks"] if tank["id"] != original)
        other = await self.tank_form()
        assert_suggestions(other, alarm=False)
        manager.async_abort(other["flow_id"])
        self.assertEqual(self.entry.options["manual"]["tank_id"], original)
        self.assertEqual(self.effects, [])

    async def test_max_runtime_sends_native_off(self):
        await self.configure(confirm_device_cutoff=True, refill_max_runtime_seconds=1)
        await self.press("refill", "start")
        await self.next_call(self.refill, "on")
        await self.wait_status("refill", phase="running", max_runtime_seconds=1)
        self.assertEqual(await asyncio.wait_for(self.calls.get(), 3), (self.refill, "off"))
        await self.wait_status("refill", phase="fault", actual="off", fault="runtime_limit")

    async def test_lost_on_report_does_not_claim_running(self):
        await self.configure(confirm_device_cutoff=True)
        self.drop_feedback.add((self.refill, "on"))
        await self.press("refill", "start")
        await self.next_call(self.refill, "on")
        await self.wait_status("refill", phase="starting", pending_on=False, actual="off")
        self.assertEqual(await asyncio.wait_for(self.calls.get(), 3), (self.refill, "off"))
        await self.wait_status("refill", phase="fault", actual="off", fault="on_unconfirmed")

    async def test_pending_alarm_off_does_not_block_refill_stop(self):
        await self.configure(commission_alarm=True, confirm_alarm_cutoff=True, confirm_device_cutoff=True)
        await self.press("alarm", "start")
        await self.next_call(self.alarm, "on")
        self.on_ack.clear()
        await self.press("refill", "start")
        await self.next_call(self.refill, "on")
        self.held_off = self.alarm
        self.off_ack.clear()
        await self.press("alarm", "stop")
        await self.next_call(self.alarm, "off")
        await self.press("refill", "stop")
        await self.next_call(self.refill, "off")
        self.on_ack.set()
        await self.next_call(self.refill, "off")
        await self.wait_status("refill", phase="idle", pending_on=False, actual="off")
        await self.wait_status("alarm", phase="stopping", pending_off=True, actual="on")
        self.off_ack.set()
        await self.wait_status("alarm", phase="idle", pending_off=False, actual="off")

    async def test_old_off_is_not_proof_after_lost_on_and_off_reports(self):
        await self.configure(confirm_device_cutoff=True)
        self.drop_feedback.update({(self.refill, "on"), (self.refill, "off")})
        await self.press("refill", "start")
        await self.next_call(self.refill, "on")
        await self.press("refill", "stop")
        await self.next_call(self.refill, "off")
        await self.wait_status("refill", phase="stopping", pending_off=False, actual="unknown", can_start=False)
        self.hass.states.async_set(self.refill, "off")  # Same value, new HA feedback.
        await self.wait_status("refill", phase="idle", actual="off", can_start=True)

    async def test_commissioning_rejects_output_replaced_after_form_opens(self):
        await self.configure()
        form = await self.tank_form()
        moved = self.registry.async_update_entity(self.refill, new_entity_id="switch.refill_renamed")
        self.hass.states.async_remove(self.refill)
        self.make_output("replacement", "refill")
        fields = self.tank_fields(confirm_device_cutoff=True)
        manager = self.hass.config_entries.options
        for _ in range(2):
            result = await manager.async_configure(form["flow_id"], fields)
            self.assertEqual(result["errors"], {"refill_switch": "output_source_changed"})
            self.assertEqual(dict(self.entry.options), {})
        self.hass.states.async_set(moved.entity_id, "off")
        result = await manager.async_configure(form["flow_id"], fields | {"refill_switch": moved.entity_id})
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY)
        await self.hass.async_block_till_done()
        await self.press("refill", "start")
        await self.next_call(moved.entity_id, "on")
        await self.press("refill", "stop")
        await self.next_call(moved.entity_id, "off")
        self.assertEqual(self.effects, [(moved.entity_id, "on"), (moved.entity_id, "off")])

    async def assert_cutoff_echo_keeps_identity(self, field, role):
        # The native unittest event loop is already running; deny external I/O
        # while exercising the real Options manager, registry and button service.
        for method in ("connect", "connect_ex", "sendto"):
            self.enterContext(patch.object(socket.socket, method, side_effect=AssertionError("network forbidden")))
        await self.configure()
        manager = self.hass.config_entries.options
        form = await self.tank_form()
        flow_id = form["flow_id"]
        original_data, original_options = self.entry.data, self.entry.options
        is_level = field == "level_sensor"
        domain, unit = ("sensor", {"unit_of_measurement": "m"}) if is_level else ("switch", {})
        intended = self.registry.async_get_or_create(domain, "test_probe", "intended", suggested_object_id="candidate")
        old_id = intended.entity_id
        self.hass.states.async_set(old_id, "1.5" if is_level else "off", unit)
        fields = self.tank_fields(**{field: old_id}, **(
            {"commission_alarm": True} if role == "alarm" else {"refill_max_runtime_seconds": 61}
        ))

        def suggestion(result):
            marker = next(key for key in result["data_schema"].schema if key == field)
            return marker.description["suggested_value"]

        error = await manager.async_configure(flow_id, fields)
        self.assertEqual(error["type"], FlowResultType.FORM)
        ack = "confirm_alarm_cutoff" if role == "alarm" else "confirm_device_cutoff"
        self.assertEqual(error["errors"], {ack: "cutoff_required"})
        self.assertEqual(suggestion(error), old_id)

        moved = self.registry.async_update_entity(old_id, new_entity_id=f"{domain}.candidate_moved")
        self.assertEqual(moved.id, intended.id)
        self.hass.states.async_remove(old_id)
        self.hass.states.async_set(moved.entity_id, "1.5" if is_level else "off", unit)
        replacement = self.registry.async_get_or_create(
            domain, "test_probe", "replacement", suggested_object_id="candidate"
        )
        self.assertEqual(replacement.entity_id, old_id)
        self.assertNotEqual(replacement.id, intended.id)
        self.hass.states.async_set(old_id, "2.5" if is_level else "off", unit)

        confirmed = fields | {ack: True}
        binding_key = "source" if is_level else "output"
        error_key = "level_source_changed" if is_level else "output_source_changed"
        for _ in range(2):
            result = await manager.async_configure(flow_id, confirmed)
            await self.hass.async_block_till_done()
            if result["type"] == FlowResultType.CREATE_ENTRY:
                # Capture the actual unsafe admission on RED, then stop it.
                self.assertEqual(self.entry.options["manual"][role][binding_key], replacement.id)
                output = self.refill if is_level else old_id
                await self.press(role, "start")
                await self.next_call(output, "on")
                await self.press(role, "stop")
                await self.next_call(output, "off")
            self.assertEqual(result["type"], FlowResultType.FORM, self.effects)
            self.assertEqual(result["errors"], {field: error_key})
            self.assertNotEqual(suggestion(result), old_id)
            self.assertIs(self.entry.data, original_data)
            self.assertIs(self.entry.options, original_options)
            self.assertIsNone(self.registry.async_get_entity_id("button", DOMAIN, f"{self.tank}_{role}_start"))
            self.assertEqual(self.effects, [])

        # Same flow can explicitly select the intended row's new ID. The old
        # string can be chosen for the replacement only in a fresh flow.
        for selection, row, target_flow in ((moved.entity_id, moved, flow_id), (old_id, replacement, None)):
            if target_flow is None:
                target_flow = (await self.tank_form())["flow_id"]
            result = await manager.async_configure(target_flow, confirmed | {field: selection})
            self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY, result)
            await self.hass.async_block_till_done()
            self.assertEqual(self.entry.state, ConfigEntryState.LOADED)
            self.assertEqual(self.entry.options["manual"][role][binding_key], row.id)
            output = self.refill if is_level else selection
            await self.press(role, "start")
            await self.next_call(output, "on")
            await self.press(role, "stop")
            await self.next_call(output, "off")
            await self.wait_status(role, phase="idle", actual="off", pending_on=False, pending_off=False)

    async def test_cutoff_error_echo_does_not_rebind_refill_level(self):
        await self.assert_cutoff_echo_keeps_identity("level_sensor", "refill")

    async def test_cutoff_error_echo_does_not_rebind_refill_output(self):
        await self.assert_cutoff_echo_keeps_identity("refill_switch", "refill")

    async def test_cutoff_error_echo_does_not_rebind_alarm_output(self):
        await self.assert_cutoff_echo_keeps_identity("alarm_switch", "alarm")

    async def boot_before_output_feedback(self, *, legacy_timeout=None):
        await self.configure(commission_alarm=True, confirm_alarm_cutoff=True, confirm_device_cutoff=True)
        entry_id = self.entry.entry_id
        await self.hass.async_stop()
        await self.boot_core()
        self.entry = self.hass.config_entries.async_get_entry(entry_id)
        self.set_depth("1.25")
        for entity in (self.refill, self.alarm):
            self.hass.states.async_set(entity, "unavailable")
            self.drop_feedback.add((entity, "off"))
        if legacy_timeout is not None:
            # Accelerate the old v0.11.9 deadline if running against that code.
            self.enterContext(patch(f"custom_components.{DOMAIN}.manual.STARTUP_FEEDBACK_SECONDS",
                                    legacy_timeout, create=True))
        self.assertTrue(await self.hass.config_entries.async_setup(entry_id))

    async def test_startup_waits_for_first_off_without_latching(self):
        await self.boot_before_output_feedback()
        for role in ("refill", "alarm"):
            await self.wait_status(role, phase="unknown", actual="unknown", fault=None,
                                   pending_on=False, pending_off=False, can_start=False)
        with self.assertRaises(HomeAssistantError):
            await self.press("refill", "start")
        self.hass.states.async_set(self.refill, "off")
        await self.wait_status("refill", phase="idle", actual="off", fault=None, can_start=True)
        await self.wait_status("alarm", phase="unknown", actual="unknown", fault=None)
        self.hass.states.async_set(self.alarm, "off")
        await self.wait_status("alarm", phase="idle", actual="off", fault=None, can_start=True)
        self.assertEqual(self.effects, [])

    async def test_startup_first_on_stops_and_latches(self):
        await self.boot_before_output_feedback()
        await self.wait_status("refill", phase="unknown", fault=None)
        self.hass.states.async_set(self.alarm, "off")
        self.hass.states.async_set(self.refill, "on")
        await self.next_call(self.refill, "off")
        await self.wait_status("refill", phase="stopping", fault="unexpected_on")
        self.hass.states.async_set(self.refill, "off")
        await self.wait_status("refill", phase="fault", actual="off", fault="unexpected_on", can_start=False)
        self.assertEqual(self.effects, [(self.refill, "off")])

    async def test_startup_off_after_old_deadline_recovers_without_commands(self):
        await self.boot_before_output_feedback(legacy_timeout=0.05)
        await asyncio.sleep(0.20)
        self.assertTrue(self.calls.empty(), list(self.effects))
        for role, entity in (("refill", self.refill), ("alarm", self.alarm)):
            await self.wait_status(role, phase="unknown", fault=None, can_start=False)
            self.hass.states.async_set(entity, "off")
            await self.wait_status(role, phase="idle", actual="off", fault=None, can_start=True)
        self.assertEqual(self.effects, [])

    async def test_reload_and_actual_restart_do_not_run_previous_command(self):
        await self.configure(confirm_device_cutoff=True)
        await self.press("refill", "start")
        await self.next_call(self.refill, "on")
        self.assertTrue(await self.hass.config_entries.async_reload(self.entry.entry_id))
        await self.next_call(self.refill, "off")
        await self.wait_status("refill", phase="idle", actual="off")
        self.assertEqual(self.effects, [(self.refill, "on"), (self.refill, "off")])
        await self.press("refill", "start")
        await self.next_call(self.refill, "on")
        entry_id = self.entry.entry_id
        original_row_id = self.registry.async_get(self.refill).id
        await self.hass.async_stop()
        await self.next_call(self.refill, "off")
        await self.boot_core()
        self.entry = self.hass.config_entries.async_get_entry(entry_id)
        self.assertEqual(self.registry.async_get(self.refill).id, original_row_id)
        self.set_depth("1.25")
        self.hass.states.async_set(self.refill, "on")  # Synthetic residual startup feedback.
        self.hass.states.async_set(self.alarm, "off")
        self.assertTrue(await self.hass.config_entries.async_setup(entry_id))
        await self.next_call(self.refill, "off")
        await self.wait_status("refill", phase="fault", actual="off", fault="unexpected_on")
        self.assertEqual(self.effects, [(self.refill, "off")])
