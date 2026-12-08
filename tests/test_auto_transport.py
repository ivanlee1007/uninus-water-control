"""Automatic mode's real Core websocket and level-state projection."""
import json
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResultType

from custom_components.uninus_water_control.settings import SettingsError

import options_menu
from test_native_card_settings import SettingsFixture


class TestAutoTransport(SettingsFixture, IsolatedAsyncioTestCase):
    async def boot(self):
        await super().boot()
        for name in ("synthetic_refill", "synthetic_alarm"):
            row = self.registry.async_get_or_create("switch", "p4_synthetic", name, suggested_object_id=name)
            self.hass.states.async_set(row.entity_id, "off")

    async def client(self, group="system-admin"):
        request, user = await super().client(group)

        async def auto_request(command, **fields):
            return await request(command, type=f"uninus_water_control/{command}", **fields)

        return auto_request, user

    async def test_legacy_tank_defaults_to_manual_in_ws_and_level_projection(self):
        request, _ = await self.client()
        response = await request("auto/get")
        self.assertTrue(response["success"], response)
        tank, = response["result"]["tanks"]
        self.assertEqual(tank["id"], self.tank)
        self.assertIs(tank["enabled"], False)
        self.assertIs(tank["mode_confirmed"], True)
        self.assertIs(tank["requires_cutoff"], True)
        level = self.registry.async_get_entity_id("sensor", "uninus_water_control", self.tank)
        snapshot = self.hass.states.get(level).attributes["uninus_water_auto"]
        self.assertEqual(snapshot, {k: v for k, v in tank.items() if k != "id"})
        self.assertEqual(self.calls, [])

    async def test_non_admin_cannot_read_private_auto_transport_or_change_mode(self):
        request, _ = await self.client("system-users")
        for command, fields in (("auto/get", {}), ("auto/set", {"tank_id": self.tank, "enabled": True})):
            reply = await request(command, **fields)
            self.assertFalse(reply["success"], reply)
            self.assertEqual(reply["error"]["code"], "unauthorized")
        self.assertEqual(self.calls, [])

    async def test_group_websocket_rejects_non_admin_and_ambiguous_target(self):
        group_id = 'a' * 32
        request, _ = await self.client('system-users')
        binding = 'b' * 32
        denied = await request('alarm_group/set', group_id=group_id, action='arm', binding_version=binding)
        self.assertEqual(denied['error']['code'], 'unauthorized')
        request, _ = await self.client()
        for fields in ({'action': 'arm', 'tank_id': self.tank}, {'action': 'rearm_member'},
                       {'action': 'arm', 'entity_id': 'switch.synthetic_refill'}):
            reply = await request('alarm_group/set', group_id=group_id, binding_version=binding, **fields)
            self.assertEqual(reply['error']['code'], 'invalid_format', reply)
        self.assertEqual(self.calls, [])

    async def test_group_arm_checks_stores_but_disarm_reaches_retained_owner(self):
        request, _ = await self.client()
        runtime = self.entry.runtime_data
        group_id = 'a' * 32
        binding = 'b' * 32
        operations = []

        async def group_operation(ident, action, *, tank_id=None, authorize, expected):
            await authorize()
            self.assertTrue(runtime.settings.lock.locked())
            self.assertEqual(expected, (binding, 0))
            operations.append((ident, action, tank_id))

        with (patch.object(runtime.auto, 'async_alarm_group', new=group_operation, create=True),
              patch.object(runtime.auto, 'prepare_alarm_group', return_value=(binding, 0)),
              patch.object(runtime.settings, 'async_read', side_effect=SettingsError('settings_unavailable'))):
            arm = await request('alarm_group/set', group_id=group_id, action='arm', binding_version=binding)
            self.assertEqual(arm['error']['code'], 'settings_unavailable', arm)
            self.assertEqual(operations, [])
            off = await request('alarm_group/set', group_id=group_id, action='disarm', binding_version=binding)
            self.assertTrue(off['success'], off)
            self.assertEqual(off['result'], runtime.auto.view())
            self.assertEqual(operations, [(group_id, 'disarm', None)])

    async def configure_refill(self):
        @callback
        def confirm(call):
            self.calls.append(call)
            self.hass.states.async_set(call.data["entity_id"], call.service.removeprefix("turn_"))

        for service in ("turn_on", "turn_off"):
            self.hass.services.async_register("switch", service, confirm)
        settings, _ = await super().client()
        result = (await settings("get"))["result"]
        reply = await settings("save", **self.compare(result), changes={
            "zones": [{"id": self.zone["id"], "refill": [1.5, 2]}],
            "tanks": [{"id": self.tank, "scale_max_m": 3}],
        })
        self.assertTrue(reply["success"], reply)
        self.assertEqual(self.calls, [])

        auto, _ = await self.client()
        return auto

    async def test_new_refill_requires_affirmative_cutoff_before_actuation(self):
        auto = await self.configure_refill()
        for confirmation in ({}, {"cutoff_confirmed": False}, {"cutoff_confirmed": 1}):
            reply = await auto("auto/set", tank_id=self.tank, enabled=True, **confirmation)
            self.assertFalse(reply["success"], reply)
            self.assertEqual(self.calls, [])
        self.assertEqual((await auto("auto/set", tank_id=self.tank, enabled=True))["error"]["code"],
                         "auto_cutoff_required")

    async def test_mode_write_drives_bound_switch_then_confirms_off_before_manual(self):
        auto = await self.configure_refill()
        reply = await auto("auto/set", tank_id=self.tank, enabled=True, cutoff_confirmed=True)
        self.assertTrue(reply["success"], reply)
        self.assertIs(reply["result"]["tanks"][0]["requires_cutoff"], False)
        await self.wait_for_state("switch.synthetic_refill", "on")
        self.assertEqual((await auto("auto/get"))["result"]["tanks"][0]["refill_status"], "on")

        reply = await auto("auto/set", tank_id=self.tank, enabled=False)
        self.assertTrue(reply["success"], reply)
        self.assertIs(reply["result"]["tanks"][0]["enabled"], False)
        self.assert_state("switch.synthetic_refill", "off")
        self.assertEqual([(call.service, call.data["entity_id"]) for call in self.calls], [
            ("turn_on", "switch.synthetic_refill"), ("turn_off", "switch.synthetic_refill"),
        ])

    async def test_policy_disable_publishes_verified_manual_after_reentrant_closure(self):
        settings, _ = await super().client()
        base = (await settings("get"))["result"]
        saved = await settings("save", **self.compare(base), changes={
            "zones": [{"id": self.zone["id"], "alarm_lower_m": 1, "low_alarm_enabled": True}],
        })
        self.assertTrue(saved["success"], saved)
        options = self.hass.config_entries.options
        menu = await options.async_init(self.entry.entry_id)
        category = await options_menu.category(options, menu, "tank_auto_policy")
        flow = category["flow_id"]
        await options.async_configure(flow, {"next_step_id": "tank_auto_policy"})
        await options.async_configure(flow, {"tank_id": self.tank})
        policy = await options.async_configure(flow, {"auto_refill_enabled": False, "auto_alarm_enabled": True})
        self.assertEqual(policy["type"], FlowResultType.CREATE_ENTRY, policy)
        await self.hass.async_block_till_done()

        request, _ = await self.client()
        level = self.registry.async_get_entity_id("sensor", "uninus_water_control", self.tank)
        store = Path(self.entry.runtime_data.auto.store.path)
        on = await request("auto/set", tank_id=self.tank, enabled=True)
        self.assertTrue(on["success"], on)
        self.assertEqual(self.hass.states.get(level).attributes["uninus_water_auto"]["alarm_status"], "off")
        _, _, alarm = json.loads(store.read_bytes())["data"]["tanks"][self.tank]["rows"]

        off = await request("auto/set", tank_id=self.tank, enabled=False)
        self.assertTrue(off["success"], off)
        tank, = off["result"]["tanks"]
        self.assertIs(tank["enabled"], False)
        self.assertIs(tank["mode_confirmed"], True)
        persisted = json.loads(store.read_bytes())["data"]
        self.assertNotIn(self.tank, persisted["tanks"])
        self.assertEqual(persisted["closures"], {alarm[0]: {"tank": self.tank, "role": "alarm", "row": alarm}})
        self.assert_state("switch.synthetic_alarm", "off")
        self.assertEqual(self.calls, [])

        # Read the StateMachine before any GET or further event can mask a stale frame.
        published = self.hass.states.get(level).attributes["uninus_water_auto"]
        self.assertEqual(published, {k: v for k, v in tank.items() if k != "id"})
        self.assertEqual((await request("auto/get"))["result"], off["result"])

    async def test_explicit_disable_stops_retained_output_without_live_settings(self):
        auto = await self.configure_refill()
        enabled = await auto("auto/set", tank_id=self.tank, enabled=True, cutoff_confirmed=True)
        self.assertTrue(enabled["success"], enabled)
        await self.wait_for_state("switch.synthetic_refill", "on")
        settings = self.entry.runtime_data.settings
        with (patch.object(settings, "topology_busy", True),
              patch.object(settings, "async_read", side_effect=SettingsError("settings_unavailable")) as read,
              patch.object(settings, "require_live", side_effect=SettingsError("settings_unavailable")) as live):
            denied, _ = await self.client("system-users")
            reply = await denied("auto/set", tank_id=self.tank, enabled=False)
            self.assertEqual(reply["error"]["code"], "unauthorized")
            self.assert_state("switch.synthetic_refill", "on")
            reply = await auto("auto/set", tank_id=self.tank, enabled=False)
            self.assertTrue(reply["success"], reply)
            self.assertEqual(read.call_count, 0)
            self.assertEqual(live.call_count, 0)
        tank, = reply["result"]["tanks"]
        self.assertIs(tank["enabled"], False)
        self.assertIs(tank["mode_confirmed"], True)
        self.assert_state("switch.synthetic_refill", "off")

    async def test_enable_readback_failure_is_unknown_in_get_and_level_projection(self):
        auto = await self.configure_refill()
        runtime = self.entry.runtime_data.auto
        read = runtime._read

        async def fail_after_write():
            if await read() is not None:
                raise OSError("unreadable automatic Store")
            return None

        with patch.object(runtime, "_read", side_effect=fail_after_write):
            enabled = await auto("auto/set", tank_id=self.tank, enabled=True, cutoff_confirmed=True)
            self.assertEqual(enabled["error"]["code"], "readback_required")
            get = await auto("auto/get")
            self.assertTrue(get["success"], get)
            self.assertIs(get["result"]["tanks"][0]["mode_confirmed"], False)
            level = self.registry.async_get_entity_id("sensor", "uninus_water_control", self.tank)
            projection = self.hass.states.get(level).attributes["uninus_water_auto"]
            self.assertIs(projection["mode_confirmed"], False)
            self.assertEqual(self.calls, [])

        disabled = await auto("auto/set", tank_id=self.tank, enabled=False)
        self.assertTrue(disabled["success"], disabled)
        tank, = disabled["result"]["tanks"]
        self.assertIs(tank["enabled"], False)
        self.assertIs(tank["mode_confirmed"], True)

    async def test_unreadable_automatic_store_does_not_prevent_off_or_claim_manual(self):
        auto = await self.configure_refill()
        enabled = await auto("auto/set", tank_id=self.tank, enabled=True, cutoff_confirmed=True)
        self.assertTrue(enabled["success"], enabled)
        await self.wait_for_state("switch.synthetic_refill", "on")
        runtime = self.entry.runtime_data.auto
        with (patch.object(runtime, "_read", side_effect=OSError("unreadable automatic Store")),
              patch.object(runtime.store, "async_save", wraps=runtime.store.async_save) as save):
            disabled = await auto("auto/set", tank_id=self.tank, enabled=False)
            self.assertEqual(disabled["error"]["code"], "readback_required")
            self.assert_state("switch.synthetic_refill", "off")
            self.assertEqual(save.call_count, 0)
            get = await auto("auto/get")
            self.assertIs(get["result"]["tanks"][0]["mode_confirmed"], False)
            self.assertIs(get["result"]["tanks"][0]["enabled"], True)

    async def test_get_checks_durable_mode_instead_of_cached_selection(self):
        auto = await self.configure_refill()
        runtime = self.entry.runtime_data.auto
        with patch.object(runtime, "_read", side_effect=OSError("unreadable automatic Store")):
            get = await auto("auto/get")
            self.assertIs(get["result"]["tanks"][0]["mode_confirmed"], False)

    async def test_disable_write_failure_keeps_mode_unknown_until_durable_retry(self):
        auto = await self.configure_refill()
        enabled = await auto("auto/set", tank_id=self.tank, enabled=True, cutoff_confirmed=True)
        self.assertTrue(enabled["success"], enabled)
        await self.wait_for_state("switch.synthetic_refill", "on")
        runtime = self.entry.runtime_data.auto
        with patch.object(runtime.store, "async_save", side_effect=OSError("write failed")):
            disabled = await auto("auto/set", tank_id=self.tank, enabled=False)
            self.assertEqual(disabled["error"]["code"], "readback_required")
            self.assert_state("switch.synthetic_refill", "off")
            get = await auto("auto/get")
            tank, = get["result"]["tanks"]
            self.assertIs(tank["enabled"], True)
            self.assertIs(tank["mode_confirmed"], False)

        disabled = await auto("auto/set", tank_id=self.tank, enabled=False)
        self.assertTrue(disabled["success"], disabled)
        tank, = disabled["result"]["tanks"]
        self.assertIs(tank["enabled"], False)
        self.assertIs(tank["mode_confirmed"], True)
