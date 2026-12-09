"""Private card settings through the registered Core WS and real AuthManager."""

import asyncio
from copy import deepcopy
import json
import sys
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from homeassistant.const import EVENT_CALL_SERVICE

import options_menu
from water_settings_ws import compare, settings_client
from test_native_threshold_preview import NativeThresholdPreviewTest as PreviewFixture

# Use its real disposable integration setup without collecting its inherited tests here.
class SettingsFixture:
    asyncSetUp = PreviewFixture.asyncSetUp
    boot = PreviewFixture.boot
    register_probe = PreviewFixture.register_probe
    set_depth = PreviewFixture.set_depth
    entity = PreviewFixture.entity
    assert_state = PreviewFixture.assert_state
    wait_for_state = PreviewFixture.wait_for_state

    async def client(self, group="system-admin"):
        return await settings_client(self.hass, self.entry, group)

    compare = staticmethod(compare)


# Do not let pytest collect the aliased TestCase in addition to its own module.
del PreviewFixture


class TestNativeCardSettings(SettingsFixture, IsolatedAsyncioTestCase):
    async def test_refill_requires_all_effective_scales_and_uses_smallest_final_scale(self):
        manager = self.hass.config_entries.options
        peer_source = self.register_probe("peer", "peer_depth")
        self.set_depth("0.4", entity_id=peer_source)
        menu = await manager.async_init(self.entry.entry_id)
        category = await options_menu.category(manager, menu, "add_tank")
        flow = category["flow_id"]
        await manager.async_configure(flow, {"next_step_id": "add_tank"})
        await manager.async_configure(flow, {"zone_id": self.zone["id"]})
        await manager.async_configure(flow, {"tank_name": "Peer", "level_sensor": peer_source})
        await self.hass.async_block_till_done()
        peer = self.entry.options["zones"][0]["tanks"][1]["id"]

        request, _ = await self.client()
        zone_id = self.zone["id"]
        base = (await request("get"))["result"]
        self.assertEqual({t["id"]: t["scale_max_m"] for t in base["zones"][0]["tanks"]},
                         {self.tank: None, peer: None})
        seed = await request("save", **self.compare(base), changes={
            "tanks": [{"id": self.tank, "scale_max_m": 4}],
        })
        self.assertTrue(seed["success"], seed)
        base = seed["result"]
        path = self.root / ".storage" / self.entry.runtime_data.settings.store.key
        physical = path.read_bytes()
        for tank_changes in ([], [{"id": peer, "scale_max_m": 2}]):
            with self.subTest(tank_changes=tank_changes):
                denied = await request("save", **self.compare(base), changes={
                    "zones": [{"id": zone_id, "refill": [0.5, 3], "alarm_lower_m": 1}],
                    "tanks": tank_changes,
                })
                self.assertEqual(self.error(denied), "invalid_format")
                self.assertEqual(path.read_bytes(), physical)
                self.assertEqual((await request("get"))["result"], base)
                self.assertEqual(self.calls, [])

        accepted = await request("save", **self.compare(base), changes={
            "zones": [{"id": zone_id, "refill": [0.5, 3]}],
            "tanks": [{"id": peer, "scale_max_m": 3}],
        })
        self.assertTrue(accepted["success"], accepted)
        self.assertEqual((await request("get"))["result"], accepted["result"])
        self.assertEqual(accepted["result"]["zones"][0]["refill"], [0.5, 3])
        self.assertEqual(self.calls, [])

    async def test_native_options_rejects_changed_refill_without_scale(self):
        request, _ = await self.client()
        before = (await request("get"))["result"]
        self.assertIsNone(before["zones"][0]["tanks"][0]["scale_max_m"])
        path = self.root / ".storage" / self.entry.runtime_data.settings.store.key
        self.assertFalse(path.exists())
        options = self.hass.config_entries.options
        menu = await options.async_init(self.entry.entry_id)
        category = await options_menu.category(options, menu, "zone_parameters")
        flow = category["flow_id"]
        await options.async_configure(flow, {"next_step_id": "zone_parameters"})
        await options.async_configure(flow, {"zone_id": self.zone["id"]})
        form = await options.async_configure(flow, {
            "refill_enabled": True, "refill_lower_m": 0.5, "refill_upper_m": 2,
        })
        self.assertEqual(form["type"].value, "form", form)
        self.assertEqual(form["errors"], {"base": "invalid_parameters"})
        self.assertFalse(path.exists())
        self.assertEqual((await request("get"))["result"], before)
        self.assertEqual(self.calls, [])
        options.async_abort(flow)

    async def test_scale_shrink_below_fitting_refill_band_does_not_save(self):
        request, _ = await self.client()
        zone_id = self.zone["id"]
        base = (await request("get"))["result"]
        seed = await request("save", **self.compare(base), changes={
            "zones": [{"id": zone_id, "refill": [0.5, 3]}],
            "tanks": [{"id": self.tank, "scale_max_m": 4}],
        })
        self.assertTrue(seed["success"], seed)
        base = seed["result"]
        path = self.root / ".storage" / self.entry.runtime_data.settings.store.key
        physical = path.read_bytes()
        denied = await request("save", **self.compare(base), changes={
            "zones": [{"id": zone_id, "refill": [0.5, 3], "alarm_lower_m": 1}],
            "tanks": [{"id": self.tank, "scale_max_m": 2}],
        })
        self.assertEqual(self.error(denied), "invalid_format")
        self.assertEqual(path.read_bytes(), physical)
        self.assertEqual((await request("get"))["result"], base)
        self.assertEqual(self.calls, [])

        accepted = await request("save", **self.compare(base), changes={
            "zones": [{"id": zone_id, "refill": [0.5, 2]}],
            "tanks": [{"id": self.tank, "scale_max_m": 2}],
        })
        self.assertTrue(accepted["success"], accepted)
        base = accepted["result"]
        cleared = await request("save", **self.compare(base), changes={
            "tanks": [{"id": self.tank, "scale_max_m": None}],
        })
        self.assertTrue(cleared["success"], cleared)
        self.assertEqual(cleared["result"]["zones"][0]["refill"], [0.5, 2])
        self.assertIsNone(cleared["result"]["zones"][0]["tanks"][0]["scale_max_m"])
        self.assertEqual((await request("get"))["result"], cleared["result"])
        self.assertEqual(self.calls, [])

    async def test_legacy_refill_is_preserved_on_alarm_and_display_edits(self):
        data = deepcopy(dict(self.entry.data))
        data["zones"][0]["tanks"][0]["thresholds"] = {"refill_lower_m": 0.5, "refill_upper_m": 3}
        self.hass.config_entries.async_update_entry(self.entry, data=data)
        self.assertTrue(await self.hass.config_entries.async_reload(self.entry.entry_id))
        await self.hass.async_block_till_done()
        request, _ = await self.client()
        base = (await request("get"))["result"]
        zone_id = self.zone["id"]
        self.assertEqual(base["zones"][0]["refill"], [0.5, 3])
        self.assertIsNone(base["zones"][0]["tanks"][0]["scale_max_m"])
        for scale in (2, 1.5):
            saved = await request("save", **self.compare(base), changes={
                "zones": [{"id": zone_id, "refill": [0.5, 3], "alarm_lower_m": 1}],
                "tanks": [{"id": self.tank, "scale_max_m": scale}],
            })
            self.assertTrue(saved["success"], saved)
            base = saved["result"]
            zone, = base["zones"]
            self.assertEqual(zone["refill"], [0.5, 3])
            self.assertEqual(zone["alarm"], [1, 0])
            self.assertEqual(zone["tanks"][0]["scale_max_m"], scale)
        cleared = await request("save", **self.compare(base), changes={
            "zones": [{"id": zone_id, "refill": None}],
            "tanks": [{"id": self.tank, "scale_max_m": None}],
        })
        self.assertTrue(cleared["success"], cleared)
        self.assertIsNone(cleared["result"]["zones"][0]["refill"])
        self.assertEqual((await request("get"))["result"], cleared["result"])
        self.assertEqual(self.calls, [])

    async def test_divergent_legacy_pairs_are_preserved_and_qualified_per_slot(self):
        request, _ = await self.client()
        zone_id = self.zone["id"]
        for delay in (60, sys.float_info.max):
            with self.subTest(delay=delay):

                settings = self.entry.runtime_data.settings
                path = self.root / ".storage" / settings.store.key
                base = (await request("get"))["result"]
                seeded = await request("save", **self.compare(base), changes={
                    "zones": [{"id": zone_id, "refill": [0.5, 2], "alarm": [1.5, 60]}],
                    "tanks": [{"id": self.tank, "scale_max_m": 3}],
                })
                self.assertTrue(seeded["success"], seeded)
                data = json.loads(path.read_bytes())["data"]
                del data["zones"][0]["low_alarm_enabled"], data["zones"][0]["high_alarm_enabled"]
                data["zones"][0].update(alarm=[1.5, delay], high_alarm=[1, 120])
                await settings.store.async_save(data)
                divergent = path.read_bytes()
                self.assertTrue(await self.hass.config_entries.async_reload(self.entry.entry_id))
                self.assertEqual(path.read_bytes(), divergent)

                fresh = await request("get")
                self.assertTrue(fresh["success"], fresh)
                zone, = fresh["result"]["zones"]
                tank, = zone["tanks"]
                for row in (zone, tank):
                    self.assertEqual(row["alarm"], [1.5, delay])
                    self.assertEqual(row["high_alarm"], [1, 120])
                    self.assertTrue(row["low_alarm_enabled"])
                    self.assertTrue(row["high_alarm_enabled"])
                    self.assertEqual(row["refill"], [0.5, 2])
                self.assertEqual(path.read_bytes(), divergent, "reading must not rewrite old Store bytes")
                level = self.registry.async_get_entity_id("sensor", "uninus_water_control", self.tank)
                attrs = self.hass.states.get(level).attributes
                self.assertEqual(attrs["uninus_water_display"]["alarm"], (1.5, delay))
                self.assertEqual(attrs["uninus_water_high_alarm"], {"version": 1, "high_alarm": (1, 120)})
                # Enforcement is live: in-range slots (60 s / 120 s) still
                # qualify, while an out-of-range legacy float normalises to
                # immediate. The high side (120 s) therefore stays off here.
                self.assert_state(self.entity("binary_sensor", "low_level_alarm"),
                                  "on" if delay == sys.float_info.max else "off")
                self.assert_state(self.entity("binary_sensor", "high_level_alarm"), "off")

                saved = await request("save", **self.compare(fresh["result"]), changes={
                    "tanks": [{"id": self.tank, "scale_max_m": 4}],
                })
                self.assertTrue(saved["success"], saved)
                row, = json.loads(path.read_bytes())["data"]["zones"]
                self.assertEqual(row, {"id": zone_id, "refill": [0.5, 2],
                                       "alarm": [1.5, delay], "high_alarm": [1, 120],
                                       "low_alarm_enabled": True, "high_alarm_enabled": True})
                self.assertTrue(await self.hass.config_entries.async_reload(self.entry.entry_id))
                self.assertEqual((await request("get"))["result"], saved["result"])
        self.assertEqual(self.calls, [])

    async def assert_invalid_alarm_changes_do_not_save(self, edit):
        request, _ = await self.client()
        zone_id = self.zone["id"]
        initial = (await request("get"))["result"]
        seeded = await request("save", **self.compare(initial), changes={
            "zones": [{"id": zone_id, "alarm": [1, 9], "high_alarm": [2, 9]}],
        })
        self.assertTrue(seeded["success"], seeded)
        base = seeded["result"]
        path = self.root / ".storage" / self.entry.runtime_data.settings.store.key
        physical = path.read_bytes()

        denied = await request("save", **self.compare(base), changes={
            "zones": [{"id": zone_id, **edit}], "tanks": [{"id": self.tank, "scale_max_m": 4}],
        })
        self.assertEqual(path.read_bytes(), physical, denied)
        self.assertEqual(self.error(denied), "invalid_format")
        fresh = await request("get")
        self.assertTrue(fresh["success"], fresh)
        self.assertEqual(fresh["result"], base)  # Includes unchanged revision and source token.
        self.assertEqual(self.calls, [])

    async def test_enable_with_clear_is_rejected_before_persistence(self):
        await self.assert_invalid_alarm_changes_do_not_save({"high_alarm": None, "high_alarm_enabled": True})

    async def test_non_boolean_enable_is_rejected_before_persistence(self):
        await self.assert_invalid_alarm_changes_do_not_save({"low_alarm_enabled": 1})

    async def test_compatible_legacy_alarm_pair_writes_preserve_explicit_pairs(self):
        request, _ = await self.client()
        zone_id = self.zone["id"]
        path = self.root / ".storage" / self.entry.runtime_data.settings.store.key
        base = (await request("get"))["result"]
        for edit, low, high in (
            ({"high_alarm": [2, 14]}, None, [2, 14]),
            ({"alarm": [1, 20]}, [1, 20], [2, 14]),
            ({"high_alarm": [3, 20]}, [1, 20], [3, 20]),
            ({"alarm": [1, 20], "high_alarm": [3, 20]}, [1, 20], [3, 20]),
            ({"alarm": None}, None, [3, 20]),
            ({"high_alarm": [3, 18]}, None, [3, 18]),
        ):
            with self.subTest(edit=edit):
                reply = await request("save", **self.compare(base), changes={"zones": [{"id": zone_id, **edit}]})
                self.assertTrue(reply["success"], reply)
                base = reply["result"]
                row, = json.loads(path.read_bytes())["data"]["zones"]
                self.assertEqual(row, {"id": zone_id, "refill": None, "alarm": low, "high_alarm": high,
                                       "low_alarm_enabled": low is not None, "high_alarm_enabled": True})
                self.assertEqual(base["zones"][0]["alarm"], low)
                self.assertEqual(base["zones"][0]["high_alarm"], high)
        self.assertEqual(self.calls, [])

    async def test_flat_alarm_edit_only_changes_selected_native_preview(self):
        request, _ = await self.client()
        zone_id = self.zone["id"]
        effects = []
        self.hass.bus.async_listen(EVENT_CALL_SERVICE, effects.append)

        async def save(base, **patch):
            reply = await request("save", **self.compare(base), changes={"zones": [{"id": zone_id, **patch}]})
            self.assertTrue(reply["success"], reply)
            return reply["result"]

        base = (await request("get"))["result"]
        original = await save(base, alarm=[1.5, 0], high_alarm=[1, 0])
        ids = [self.entity("binary_sensor", f"{kind}_level_alarm") for kind in ("low", "high")]
        settings = self.entry.runtime_data.settings
        platform = settings.platforms["binary_sensor"]
        low, high = (platform.entities[entity_id] for entity_id in ids)
        self.assert_state(ids[0], "on")
        self.assert_state(ids[1], "on")
        updated = await save(original, alarm_lower_m=1.2)
        self.assertEqual((await request("get"))["result"], updated)
        zone, = updated["zones"]
        tank, = zone["tanks"]
        for row in (zone, tank):
            self.assertEqual(row["alarm"], [1.2, 0])
            self.assertEqual(row["high_alarm"], [1, 0])
            self.assertTrue({"alarm_lower_m", "high_alarm_upper_m", "alarm_delay_seconds"}.isdisjoint(row))
        path = self.root / ".storage" / settings.store.key
        self.assertEqual(json.loads(path.read_bytes())["data"]["zones"], [
            {"id": zone_id, "refill": None, "alarm": [1.2, 0], "high_alarm": [1, 0],
             "low_alarm_enabled": True, "high_alarm_enabled": True},
        ])
        level = self.registry.async_get_entity_id("sensor", "uninus_water_control", self.tank)
        attrs = self.hass.states.get(level).attributes
        self.assertEqual(attrs["uninus_water_display"]["alarm"], (1.2, 0))
        self.assertEqual(attrs["uninus_water_high_alarm"], {"version": 1, "high_alarm": (1, 0)})
        self.assertIs(platform.entities[ids[0]], low)
        self.assertIs(platform.entities[ids[1]], high)
        self.assert_state(ids[0], "off")
        self.assert_state(ids[1], "on")
        self.assertEqual(effects, [])
        self.assertEqual(self.calls, [])

    async def test_flat_alarm_thresholds_preserve_or_clear_only_the_selected_rule(self):
        request, _ = await self.client()
        zone_id = self.zone["id"]
        settings = self.entry.runtime_data.settings
        path = self.root / ".storage" / settings.store.key
        base = (await request("get"))["result"]
        for edit, low, high in (
            ({"high_alarm_upper_m": 2}, None, [2, 0]),
            ({"alarm_lower_m": 1}, [1, 0], [2, 0]),
            ({"alarm_lower_m": None}, None, [2, 0]),
            ({"high_alarm_upper_m": None}, None, None),
            ({"alarm_lower_m": 0, "high_alarm_upper_m": 3}, [0, 0], [3, 0]),
            ({"high_alarm_upper_m": None}, [0, 0], None),
        ):
            with self.subTest(edit=edit):
                previous = base
                reply = await request("save", **self.compare(base), changes={"zones": [{"id": zone_id, **edit}]})
                self.assertTrue(reply["success"], reply)
                base = reply["result"]
                self.assertEqual(base["source_snapshot"], previous["source_snapshot"])
                row, = json.loads(path.read_bytes())["data"]["zones"]
                expected = {"refill": None, "alarm": low, "low_alarm_enabled": low is not None,
                            "high_alarm_enabled": high is not None}
                if high is not None:
                    expected["high_alarm"] = high
                self.assertEqual(row, {"id": zone_id, **expected})
                zone, = base["zones"]
                tank, = zone["tanks"]
                for projected in (zone, tank):
                    self.assertEqual({k: projected[k] for k in expected}, expected)
                if previous["revision"] != base["revision"]:
                    stale = await request("save", **self.compare(previous), changes={
                        "zones": [{"id": zone_id, "low_alarm_enabled": False}],
                    })
                    self.assertEqual(self.error(stale), "stale_revision")
                self.assertEqual((await request("get"))["result"], base)
        self.assertEqual(self.calls, [])

    async def test_flat_alarm_changes_reject_ambiguous_or_invalid_values(self):
        request, _ = await self.client()
        zone_id = self.zone["id"]
        base = (await request("get"))["result"]
        saved = await request("save", **self.compare(base), changes={
            "zones": [{"id": zone_id, "refill": [0.5, 2], "alarm_lower_m": 1}],
            "tanks": [{"id": self.tank, "scale_max_m": 3}],
        })
        self.assertTrue(saved["success"], saved)
        base = saved["result"]
        path = self.root / ".storage" / self.entry.runtime_data.settings.store.key
        physical = path.read_bytes()
        for edit in (
            {"high_alarm": [2, 7], "high_alarm_upper_m": 2},
            {"alarm": [1, 7], "alarm_lower_m": None},
            {"alarm_lower_m": False},
            {"alarm_lower_m": 2**53},
            {"high_alarm_upper_m": "2"},
            {"high_alarm_upper_m": 2**53},
            *({"alarm_delay_seconds": invalid} for invalid in (True, -1, 1.5, "5", 2**31)),
        ):
            with self.subTest(edit=edit):
                old = self.compare(base)
                reply = await request("save", **old, changes={"zones": [{"id": zone_id, **edit}]})
                self.assertEqual(self.error(reply), "invalid_format")
                self.assertEqual(path.read_bytes(), physical)
                self.assertEqual((await request("get"))["result"], base)
        self.assertEqual(self.calls, [])

    async def test_saved_settings_are_read_back_and_reopened(self):
        request, _ = await self.client()
        initial = await request("get")
        self.assertTrue(initial["success"], initial)
        baseline = initial["result"]
        saved = await request("save", **self.compare(baseline), changes={
            "zones": [{"id": self.zone["id"], "refill": [1.25, 2.4]}],
            "tanks": [{"id": self.tank, "scale_max_m": 3}],
        })
        self.assertTrue(saved["success"], saved)
        path = self.root / ".storage" / f"uninus_water_control.settings.{self.entry.entry_id}"
        self.assertTrue(path.is_file(), "admitted config_save did not persist the draft")
        reopened, _ = await self.client()
        fresh = (await reopened("get"))["result"]
        self.assertEqual(fresh, saved["result"])
        self.assertNotEqual(fresh["revision"], baseline["revision"])
        tank = fresh["zones"][0]["tanks"][0]
        self.assertEqual(fresh["zones"][0]["refill"], [1.25, 2.4])
        self.assertEqual(tank["scale_max_m"], 3)
        self.assertEqual(tank["refill"], [1.25, 2.4])
        self.assertIsNone(tank["alarm"])
        await self.wait_for_state(self.entity("sensor", "refill_preview"), "refill_threshold")
        self.assertEqual(self.calls, [])

    async def test_settings_reject_lossy_wire_numbers_before_persistence(self):
        from homeassistant.util.json import json_loads

        request, _ = await self.client()
        base = (await request("get"))["result"]
        saved = await request("save", **self.compare(base), changes={
            "zones": [{"id": self.zone["id"], "refill": [0.1, 1.125], "alarm": [-0.05, 7]}],
            "tanks": [{"id": self.tank, "scale_max_m": 2.75}],
        })
        self.assertTrue(saved["success"], saved)
        expected = saved["result"]
        self.assertEqual(expected["zones"][0]["refill"], [0.1, 1.125])
        self.assertEqual(expected["zones"][0]["alarm"], [-0.05, 7])
        self.assertEqual(expected["zones"][0]["tanks"][0]["scale_max_m"], 2.75)
        path = self.root / ".storage" / self.entry.runtime_data.settings.store.key
        physical = path.read_bytes()
        fresh, _ = await self.client()
        for raw in (
            '{"zones":[{"id":"TANK","refill":[9007199254740992,9007199254740993]}]}',
            '{"zones":[{"id":"TANK","refill":[0,9007199254740993.0]}]}',
            '{"zones":[{"id":"TANK","alarm":[9007199254740993,7]}]}',
            '{"tanks":[{"id":"TANK","scale_max_m":18446744073709551617}]}',
        ):
            with self.subTest(raw=raw):
                # Decode requests just as Core's WS HTTP transport does; orjson already
                # rounds decimal tokens and integers outside its machine-integer range.
                reply = await request("save", **self.compare(expected), changes=json_loads(raw.replace("TANK", self.tank)))
                self.assertEqual(self.error(reply), "invalid_format")
                self.assertEqual(path.read_bytes(), physical)
                self.assertEqual((await fresh("get"))["result"], expected)
        self.assertEqual(self.calls, [])

    @staticmethod
    def error(reply):
        assert reply["success"] is False and "result" not in reply, reply
        return reply["error"]["code"]

    async def test_two_clients_and_native_options_cannot_overwrite_inflight_save(self):
        one, _ = await self.client()
        two, _ = await self.client()
        base = (await one("get"))["result"]
        settings = self.entry.runtime_data.settings
        manager = self.hass.config_entries.options
        menu = await manager.async_init(self.entry.entry_id)
        self.assertNotIn("edit_thresholds", menu["menu_options"])
        self.assertNotIn("edit_display_scale", menu["menu_options"])
        # C navigation: native forms share the same Settings owner; the old
        # dashboard-editor redirect is no longer the operational entry point.
        self.assertIn("parameters", menu["menu_options"])
        category = await manager.async_configure(menu["flow_id"], {"next_step_id": "parameters"})
        self.assertIn("tank_parameters", category["menu_options"])
        self.assertIn("zone_parameters", category["menu_options"])
        hint = await manager.async_configure(category["flow_id"], {"next_step_id": "zone_parameters"})
        self.assertEqual(hint["type"].value, "form")
        self.assertEqual(hint["step_id"], "select_target")
        manager.async_abort(hint["flow_id"])
        menu = await manager.async_init(self.entry.entry_id)
        category = await options_menu.category(manager, menu, "edit_zone")
        target = await manager.async_configure(category["flow_id"], {"next_step_id": "edit_zone"})
        rename = await manager.async_configure(target["flow_id"], {"zone_id": self.zone["id"]})
        entered, release = asyncio.Event(), asyncio.Event()
        save = settings.store.async_save

        async def held(data):
            entered.set()
            await release.wait()
            await save(data)

        with patch.object(settings.store, "async_save", held):
            a = asyncio.create_task(one("save", **self.compare(base), changes={
                "tanks": [{"id": self.tank, "scale_max_m": 2.5}],
            }))
            b = None
            try:
                await asyncio.wait_for(entered.wait(), 2)
                self.assertTrue(settings.lock.locked())
                b = asyncio.create_task(two("save", **self.compare(base), changes={
                    "tanks": [{"id": self.tank, "scale_max_m": 5}],
                }))
                refused = await manager.async_configure(rename["flow_id"], {"zone_name": "Stray edit"})
                self.assertEqual(refused["reason"], "configuration_changed")
            finally:
                release.set()
                first = await a
                if b:
                    second = await b
            self.assertTrue(first["success"], first)
            self.assertEqual(self.error(second), "stale_revision")
        self.assertEqual((await two("get"))["result"], first["result"])
        self.assertEqual(self.calls, [])

    async def test_source_row_rename_is_safe_but_removal_and_reuse_is_stale(self):
        request, _ = await self.client()
        base = (await request("get"))["result"]
        moved = "sensor.moved_depth"
        self.registry.async_update_entity(self.probe, new_entity_id=moved)
        self.register_probe("reuses_vacated_name", "depth")
        self.set_depth("1", entity_id=moved)
        fresh = (await request("get"))["result"]
        self.assertEqual(self.compare(fresh), self.compare(base))
        saved = await request("save", **self.compare(base), changes={"zones": [{"id": self.zone["id"], "alarm": [1, 1]}]})
        self.assertTrue(saved["success"], saved)
        path = self.root / ".storage" / self.entry.runtime_data.settings.store.key
        before = path.read_bytes()
        self.registry.async_remove(moved)
        self.register_probe("reuses_moved_name", "moved_depth")
        rejected = await request("save", **self.compare(saved["result"]), changes={"zones": [{"id": self.zone["id"], "alarm": [3, 1]}]})
        self.assertEqual(self.error(rejected), "stale_source")
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.calls, [])

    async def test_admin_checked_again_after_gate_and_non_admin_cannot_read(self):
        admin, user = await self.client()
        self.assertFalse(user.is_owner)
        reader, _ = await self.client("system-read-only")
        self.assertEqual(self.error(await reader("get")), "unauthorized")
        base = (await admin("get"))["result"]
        self.assertEqual(self.error(await reader("save", **self.compare(base), changes={})), "unauthorized")
        settings = self.entry.runtime_data.settings
        async with settings.lock:
            queued = asyncio.create_task(admin("save", **self.compare(base), changes={"zones": [{"id": self.zone["id"], "alarm": [1, 1]}]}))
            async with asyncio.timeout(2):
                while not settings.lock._waiters or not any(not waiter.done() for waiter in settings.lock._waiters):
                    await asyncio.sleep(0)
            await self.hass.auth.async_update_user(user, group_ids=["system-read-only"])
            self.assertFalse(user.is_admin)
        self.assertEqual(self.error(await queued), "unauthorized")
        self.assertFalse((self.root / ".storage" / settings.store.key).exists())
        self.assertEqual(self.calls, [])

    async def test_swallowed_store_failure_has_no_ack_and_fresh_read_recovers(self):
        from homeassistant.util.file import WriteError

        request, _ = await self.client()
        base = (await request("get"))["result"]
        settings = self.entry.runtime_data.settings
        original = settings.store._async_write_data
        written = []

        async def fail(data):
            written.append(data["data"]["generation"])
            raise WriteError("intentional settings test fault")

        with patch.object(settings.store, "_async_write_data", fail):
            reply = await request("save", **self.compare(base), changes={"zones": [{"id": self.zone["id"], "alarm": [1, 1]}]})
        self.assertEqual(self.error(reply), "readback_required")
        self.assertEqual(len(written), 1)
        self.assertEqual((await request("get"))["result"], base)
        self.assertFalse((self.root / ".storage" / settings.store.key).exists())
        self.assertEqual(settings.store._async_write_data, original)
        self.assertEqual(self.calls, [])

    async def test_missing_overlay_preserves_legacy_and_reupgrade_does_not_shadow_native_drift(self):
        request, _ = await self.client()
        tank = self.zone["tanks"][0]
        data = deepcopy(dict(self.entry.data))
        data["zones"][0]["tanks"][0]["thresholds"] = {
            "refill_lower_m": 0.2, "refill_upper_m": 1.8, "alarm_lower_m": 0.3, "alarm_delay_seconds": 17,
        }
        data["display_scales_m"] = {tank["id"]: 2}
        self.hass.config_entries.async_update_entry(self.entry, data=data)
        await self.hass.config_entries.async_reload(self.entry.entry_id)
        await self.hass.async_block_till_done()
        base = (await request("get"))["result"]
        legacy = base["zones"][0]["tanks"][0]
        self.assertEqual(base["zones"][0]["refill"], [0.2, 1.8])
        self.assertEqual(base["zones"][0]["alarm"], [0.3, 17])
        self.assertEqual(legacy["scale_max_m"], 2)
        applied = await request("save", **self.compare(base), changes={"tanks": [{"id": tank["id"], "scale_max_m": 3}]})
        self.assertTrue(applied["success"], applied)
        self.assertEqual(self.entry.data["display_scales_m"], {tank["id"]: 2})
        # Emulate a committed change made by a downgraded integration, which did
        # not see or overwrite the versioned private overlay.
        newer_legacy = deepcopy(dict(self.entry.data))
        newer_legacy["display_scales_m"][tank["id"]] = 4
        self.hass.config_entries.async_update_entry(self.entry, data=newer_legacy)
        await self.hass.config_entries.async_reload(self.entry.entry_id)
        await self.hass.async_block_till_done()
        final = (await request("get"))["result"]
        recovered = final["zones"][0]["tanks"][0]
        self.assertEqual(recovered["scale_max_m"], 4)
        self.assertEqual(final["zones"][0]["refill"], [0.2, 1.8])
        self.assertEqual(final["zones"][0]["alarm"], [0.3, 17])
        self.assertEqual(self.calls, [])

    async def test_scale_only_preserves_legacy_alarm_above_write_cap(self):
        await self.assert_legacy_alarm_survives_scale_save(2_147_483_648.0)

    async def test_scale_only_preserves_legacy_alarm_above_int64(self):
        await self.assert_legacy_alarm_survives_scale_save(float(2**64))

    async def test_scale_only_preserves_maximum_finite_legacy_alarm(self):
        await self.assert_legacy_alarm_survives_scale_save(sys.float_info.max)

    async def assert_legacy_alarm_survives_scale_save(self, delay):
        # v0.2.0's NumberSelector coerced to float before the finite/whole check.
        self.assertTrue(delay >= 1 and delay.is_integer() and float(int(delay)) == delay)
        policy = {"alarm_lower_m": 0.3, "alarm_delay_seconds": delay}
        data = deepcopy(dict(self.entry.data))
        data["zones"][0]["tanks"][0]["thresholds"] = policy
        data["display_scales_m"] = {self.tank: 2.0}
        self.hass.config_entries.async_update_entry(self.entry, data=data)
        self.assertTrue(await self.hass.config_entries.async_reload(self.entry.entry_id))
        await self.hass.async_block_till_done()
        self.set_depth("0.2")
        alarm_id = self.entity("binary_sensor", "low_level_alarm")
        await self.wait_for_state(alarm_id, "on")
        owner = self.entry.runtime_data
        alarm = owner.settings.platforms["binary_sensor"].entities[alarm_id]
        source_data, source_options = self.entry.data, self.entry.options
        level = self.registry.async_get_entity_id("sensor", "uninus_water_control", self.tank)
        effects = []
        self.hass.bus.async_listen(EVENT_CALL_SERVICE, effects.append)
        request, _ = await self.client()
        before = await request("get")
        self.assertTrue(before["success"], before)
        base = before["result"]
        legacy = base["zones"][0]["tanks"][0]
        pair = [0.3, delay]
        self.assertEqual(base["zones"][0]["alarm"], pair)
        path = self.root / ".storage" / owner.settings.store.key
        self.assertFalse(path.exists())
        saved = await request("save", **self.compare(base), changes={
            "tanks": [{"id": self.tank, "scale_max_m": 3.0}],
        })
        self.assertTrue(saved["success"], saved)
        snapshot = saved["result"]
        self.assertNotEqual(snapshot["revision"], base["revision"])
        self.assertEqual(snapshot["source_snapshot"], base["source_snapshot"])
        self.assertEqual(snapshot["zones"][0]["tanks"][0], {**legacy, "scale_max_m": 3.0})
        self.assertEqual(snapshot["zones"][0]["alarm"], pair)
        self.assertEqual((await request("get"))["result"], snapshot)
        physical = path.read_bytes()
        stored = json.loads(physical)["data"]["tanks"][0]
        self.assertNotIn("alarm", stored)
        self.assertEqual(stored["scale_max_m"], 3.0)
        self.assertIs(self.entry.runtime_data, owner)
        self.assertIs(self.entry.data, source_data)
        self.assertIs(self.entry.options, source_options)
        self.assertEqual(dict(self.entry.data), data)
        self.assertEqual(self.hass.states.get(level).attributes["uninus_water_display"], {
            "version": 1, "scale_max_m": 3.0, "alarm": tuple(pair),
        })
        self.assertIs(owner.settings.platforms["binary_sensor"].entities[alarm_id], alarm)
        self.assert_state(alarm_id, "on")

        # Explicit writes remain bounded, even echoing the exact same legacy value.
        for changes in (
            {"zones": [{"id": self.zone["id"], "alarm": pair}]},
        ):
            self.assertEqual(self.error(await request("save", **self.compare(snapshot), changes=changes)),
                             "invalid_format")
            self.assertEqual(path.read_bytes(), physical)
        await self.hass.async_block_till_done()
        self.assertEqual(effects, [])
        self.assertEqual(self.calls, [])

        entry_id = self.entry.entry_id
        await self.hass.async_stop()
        await self.boot()
        self.entry = self.hass.config_entries.async_get_entry(entry_id)
        self.set_depth("0.2")
        self.assertTrue(await self.hass.config_entries.async_setup(entry_id))
        await self.hass.async_block_till_done()
        restarted, _ = await self.client()
        received = await restarted("get")
        self.assertTrue(received["success"], received)
        self.assertEqual(received["result"], snapshot)
        self.assertEqual(dict(self.entry.data), data)
        self.assertEqual(self.hass.states.get(level).attributes["uninus_water_display"]["alarm"], tuple(pair))
        self.assertEqual(self.hass.states.get(level).attributes["uninus_water_display"]["scale_max_m"], 3.0)
        self.assert_state(alarm_id, "on")
        self.assertEqual(path.read_bytes(), physical)
        self.assertEqual(self.calls, [])

    async def test_updated_zone_threshold_is_immediately_applied_to_each_peer(self):
        manager = self.hass.config_entries.options
        self.set_depth("0.3")
        peer_source = self.register_probe("peer", "peer_depth")
        self.set_depth("0.5", entity_id=peer_source)
        menu = await manager.async_init(self.entry.entry_id)
        category = await options_menu.category(manager, menu, "add_tank")
        flow = category["flow_id"]
        await manager.async_configure(flow, {"next_step_id": "add_tank"})
        await manager.async_configure(flow, {"zone_id": self.zone["id"]})
        await manager.async_configure(flow, {"tank_name": "Peer", "level_sensor": peer_source})
        await self.hass.async_block_till_done()
        peer = self.entry.options["zones"][0]["tanks"][1]["id"]
        request, _ = await self.client()
        base = (await request("get"))["result"]
        saved = await request("save", **self.compare(base), changes={"zones": [
            {"id": self.zone["id"], "alarm": [1, 0]},
        ]})
        self.assertTrue(saved["success"], saved)
        owner = self.entry.runtime_data
        platform = owner.settings.platforms["binary_sensor"]
        first = platform.entities[self.entity("binary_sensor", "low_level_alarm")]
        other = platform.entities[self.entity("binary_sensor", "low_level_alarm", tank=peer)]
        self.assert_state(first.entity_id, "on")
        self.assert_state(other.entity_id, "on")
        saved = await request("save", **self.compare(saved["result"]), changes={"zones": [
            {"id": self.zone["id"], "alarm_lower_m": 0.4},
        ]})
        self.assertTrue(saved["success"], saved)
        zone = saved["result"]["zones"][0]
        self.assertEqual(zone["alarm"], [0.4, 0])
        await self.hass.async_block_till_done()
        self.assert_state(first.entity_id, "on")
        self.assert_state(other.entity_id, "off")
        self.assertIs(self.entry.runtime_data, owner)
        self.assertEqual(self.calls, [])

    async def test_revocation_after_atomic_write_withholds_the_private_reply(self):
        request, user = await self.client()
        verifier, _ = await self.client()
        base = (await request("get"))["result"]
        settings = self.entry.runtime_data.settings
        entered, release = asyncio.Event(), asyncio.Event()
        save = settings.store.async_save

        async def held(data):
            await save(data)
            entered.set()
            await release.wait()

        with patch.object(settings.store, "async_save", held):
            pending = asyncio.create_task(request("save", **self.compare(base), changes={"zones": [{"id": self.zone["id"], "alarm": [1, 1]}]}))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                self.assertTrue((self.root / ".storage" / settings.store.key).is_file())
                await self.hass.auth.async_update_user(user, group_ids=["system-read-only"])
            finally:
                release.set()
                reply = await pending
        self.assertEqual(self.error(reply), "unauthorized")
        fresh = (await verifier("get"))["result"]
        self.assertEqual(fresh["zones"][0]["alarm"], [1, 1])
        self.assertNotEqual(fresh["revision"], base["revision"])
        self.assertEqual(self.calls, [])
