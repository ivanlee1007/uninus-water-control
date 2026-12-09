"""Thresholds through registered Settings WS, native Options, and live samples."""

import asyncio
from hashlib import sha256
import json
import os
import shutil
import socket
import subprocess
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from homeassistant import loader
from homeassistant.config_entries import ConfigEntries, ConfigEntryState
from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import frame
import options_menu


from water_settings_ws import compare, settings_client

DOMAIN = "uninus_water_control"
SOURCE = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN
REFILL = {"refill_lower_m": 1.25, "refill_upper_m": 2.4}
ALARM = {"alarm_lower_m": 1.25, "alarm_delay_seconds": 1}
OLD_RELEASE = "7924650b48f281c7c68728467a5aed8a30ea7214"
OLD_ARTIFACTS = {
    "dashboard.js": "8f9e481d5fac4fe0bee4a3e397e8bc4cc196c29bba706ad7663be1c2c84651f6",
    "settings.py": "6a70bba972cb0dbfe6b5ac69c61166970829e64d07a49cb34764d2ea974a2f33",
}
HIGH_DELAY_CAP = 2_147_483_647
LEGACY_DELAY = HIGH_DELAY_CAP + 257.0


def _old_release_unavailable(reason):
    if os.environ.get("GITHUB_ACTIONS") == "true":
        raise AssertionError(reason)
    raise unittest.SkipTest(reason)


def _old_release_file(name):
    """Load exact historical code, also usable in frozen trees without .git."""
    missing = f"7924650 {name} unavailable; supply WATER_7924650_BASELINE"
    if directory := os.environ.get("WATER_7924650_BASELINE"):
        try:
            content = (Path(directory) / name).read_bytes()
        except FileNotFoundError:
            _old_release_unavailable(missing)
    else:
        git = shutil.which("git")
        if git is None:
            _old_release_unavailable(missing)
        result = subprocess.run([git, "show", f"{OLD_RELEASE}:custom_components/{DOMAIN}/{name}"],
                                cwd=SOURCE.parents[1], capture_output=True, check=False)
        if result.returncode:
            _old_release_unavailable(missing)
        content = result.stdout
    assert sha256(content).hexdigest() == OLD_ARTIFACTS[name], name
    return content


class NativeThresholdPreviewTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        shutil.copytree(SOURCE, self.root / "custom_components" / DOMAIN)
        for name in ("connect", "connect_ex", "sendto"):
            self.enterContext(patch.object(socket.socket, name, side_effect=AssertionError("network forbidden")))
        await self.boot()
        self.probe = self.register_probe("primary", "depth")
        self.set_depth("125", "cm")
        flow = self.hass.config_entries.flow
        result = await flow.async_init(DOMAIN, context={"source": "user"})
        result = await flow.async_configure(result["flow_id"], {
            "zone_name": "North", "tank_name": "Storage", "level_sensor": self.probe,
            "refill_switch": "switch.synthetic_refill", "alarm_switch": "switch.synthetic_alarm",
        })
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY)
        await self.hass.async_block_till_done()
        self.entry = result["result"]
        self.zone, = self.entry.data["zones"]
        self.tank = self.zone["tanks"][0]["id"]

    async def boot(self):
        self.hass = hass = HomeAssistant(str(self.root))
        self.addAsyncCleanup(hass.async_stop)
        frame.async_setup(hass)
        loader.async_setup(hass)
        hass.config_entries = ConfigEntries(hass, {})
        await dr.async_load(hass)
        await er.async_load(hass)
        await hass.config_entries.async_initialize()
        await hass.async_start()
        self.registry = er.async_get(hass)
        self.calls = []

        @callback
        def record(call):
            self.calls.append(call)

        for domain in ("switch", "homeassistant"):
            for service in ("turn_on", "turn_off", "toggle"):
                hass.services.async_register(domain, service, record)
        hass.services.async_register("notify", "send_message", record)

    def register_probe(self, unique, object_id):
        return self.registry.async_get_or_create("sensor", "p4_synthetic", unique, suggested_object_id=object_id).entity_id

    def set_depth(self, value, unit="m", entity_id=None):
        self.hass.states.async_set(entity_id or self.probe, value, {"unit_of_measurement": unit})

    async def submit(self, step, **fields):
        return await self.hass.config_entries.options.async_configure(step["flow_id"], fields)

    async def select(self, operation, **target):
        manager = self.hass.config_entries.options
        menu = await manager.async_init(self.entry.entry_id)
        category = await options_menu.category(manager, menu, operation)
        return await self.submit(await self.submit(category, next_step_id=operation), **target)

    async def settings(self):
        request, _ = await settings_client(self.hass, self.entry)
        reply = await request("get")
        self.assertTrue(reply["success"], reply)
        return request, reply["result"]

    async def setting_target(self, kind, tank=None):
        request, base = await self.settings()
        ident = base["zones"][0]["id"] if kind == "thresholds" else (tank or self.tank)
        return request, base, kind, ident

    async def thresholds(self, tank=None):
        return await self.setting_target("thresholds", tank)

    async def scale(self, tank=None):
        return await self.setting_target("scale", tank)

    async def submit_setting(self, target, **fields):
        request, base, kind, ident = target
        if kind == "scale":
            patch = {"scale_max_m": fields.get("scale_max_m")}
            return await request("save", **compare(base), changes={"tanks": [{"id": ident, **patch}]})
        zone_changes = {}
        if "refill_lower_m" in fields or "refill_upper_m" in fields:
            lower, upper = fields.get("refill_lower_m"), fields.get("refill_upper_m")
            if lower is None or upper is None:
                zone_changes["refill"] = None if (lower is None and upper is None) else [lower, upper]
            else:
                zone_changes["refill"] = [lower, upper]
        if "alarm_lower_m" in fields or "alarm_delay_seconds" in fields:
            lower, delay = fields.get("alarm_lower_m"), fields.get("alarm_delay_seconds")
            if lower is None or delay is None:
                zone_changes["alarm"] = None if (lower is None and delay is None) else [lower, delay]
            else:
                zone_changes["alarm"] = [lower, delay]
        changes = {"zones": [{"id": ident, **zone_changes}]} if zone_changes else {"zones": []}
        return await request("save", **compare(base), changes=changes)

    async def save(self, form, **fields):
        if isinstance(form, tuple):
            result = await self.submit_setting(form, **fields)
            self.assertTrue(result["success"], result)
        else:
            result = await self.submit(form, **fields)
            self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY, result)
        await self.hass.async_block_till_done()
        self.assertEqual(self.entry.state, ConfigEntryState.LOADED)

    def settings_path(self):
        return self.root / ".storage" / f"{DOMAIN}.settings.{self.entry.entry_id}"

    def effective_policy(self):
        tank, *_ = self.entry.runtime_data.zones[0]["tanks"]
        return self.entry.runtime_data.settings.with_thresholds(tank)["thresholds"]

    def entity(self, domain, suffix, tank=None):
        return self.registry.async_get_entity_id(domain, DOMAIN, f"{tank or self.tank}_{suffix}")

    async def test_number_entities_mirror_zone_policy(self):
        """On-demand number entities: created per policy, write via CAS, pruned on clear."""
        request, base = await self.settings()
        zone_id = base["zones"][0]["id"]
        registry = self.registry
        number_platform = self.entry.runtime_data.settings.platforms["number"]
        fields = ("refill_lower_m", "refill_upper_m", "refill_delay_seconds",
                  "alarm_lower_m", "high_alarm_upper_m", "alarm_delay_seconds")

        def number_entity(field):
            entity_id = registry.async_get_entity_id("number", DOMAIN, f"{zone_id}_{field}")
            return number_platform.entities.get(entity_id) if entity_id else None

        # No policy yet -> none of the zone's number entities exist.
        for field in fields:
            self.assertIsNone(number_entity(field), field)

        # Refill needs a calibrated scale before its policy is accepted.
        await self.save(await self.scale(), scale_max_m=3)
        # Configuring refill creates exactly the refill number entities, on the zone device.
        await self.save(await self.thresholds(), refill_lower_m=1.0, refill_upper_m=2.0)
        await self.hass.async_block_till_done()
        refill_fields = ("refill_lower_m", "refill_upper_m", "refill_delay_seconds")
        for field in refill_fields:
            self.assertIsNotNone(number_entity(field), field)
        for field in ("alarm_lower_m", "high_alarm_upper_m", "alarm_delay_seconds"):
            self.assertIsNone(number_entity(field), field)
        zone_device = dr.async_get(self.hass).async_get_device(
            identifiers={(DOMAIN, f"{self.entry.entry_id}:{zone_id}")})
        self.assertIsNotNone(zone_device, "zone device was not created")
        for field in refill_fields:
            entity_id = registry.async_get_entity_id("number", DOMAIN, f"{zone_id}_{field}")
            self.assertEqual(registry.async_get(entity_id).device_id, zone_device.id, field)

        # set_value writes through the CAS path into the zone policy.
        entity = number_entity("refill_lower_m")
        self.assertEqual(entity.native_value, 1.0)
        await entity.async_set_native_value(1.5)
        await self.hass.async_block_till_done()
        _, base = await self.settings()
        self.assertEqual(base["zones"][0]["refill"], [1.5, 2.0])

        # Clearing the policy prunes the refill number entities again.
        await self.save(await self.thresholds(), refill_lower_m=None, refill_upper_m=None)
        await self.hass.async_block_till_done()
        for field in refill_fields:
            self.assertIsNone(number_entity(field), field)

    def assert_state(self, entity_id, expected):
        self.assertIsNotNone(entity_id)
        state = self.hass.states.get(entity_id)
        self.assertIsNotNone(state, entity_id)
        self.assertEqual(state.state, expected)
        return state

    async def wait_for_state(self, entity_id, expected):
        async with asyncio.timeout(3):
            while not (state := self.hass.states.get(entity_id)) or state.state != expected:
                await asyncio.sleep(0.01)

    async def test_alarm_enable_flags_preserve_thresholds_across_reload(self):
        request, base = await self.settings()
        zone = base["zones"][0]
        for policy in (zone, zone["tanks"][0]):
            self.assertIs(policy.get("low_alarm_enabled"), False)
            self.assertIs(policy.get("high_alarm_enabled"), False)
        saved = await request("save", **compare(base), changes={"zones": [{
            "id": zone["id"], "alarm_lower_m": 1.5, "high_alarm_upper_m": 2.0,
            "low_alarm_enabled": False, "high_alarm_enabled": True,
        }]})
        self.assertTrue(saved["success"], saved)
        self.assertTrue(await self.hass.config_entries.async_reload(self.entry.entry_id))
        await self.hass.async_block_till_done()
        request, reopened = await self.settings()
        zone = reopened["zones"][0]
        for policy in (zone, zone["tanks"][0]):
            self.assertEqual(policy["alarm"][0], 1.5)
            self.assertEqual(policy["high_alarm"][0], 2.0)
            self.assertIs(policy["low_alarm_enabled"], False)
            self.assertIs(policy["high_alarm_enabled"], True)
        self.assertEqual(self.effective_policy(), {"high_alarm_upper_m": 2.0, "high_alarm_delay_seconds": 0})
        level_id = self.registry.async_get_entity_id("sensor", DOMAIN, self.tank)
        self.assertEqual(self.hass.states.get(level_id).attributes["uninus_water_alarm_enabled"], {
            "low_alarm_enabled": False, "high_alarm_enabled": True,
        })
        saved = await request("save", **compare(reopened), changes={"zones": [{
            "id": zone["id"], "low_alarm_enabled": True, "high_alarm_enabled": False,
        }]})
        self.assertTrue(saved["success"], saved)
        self.assertEqual(self.effective_policy(), {"alarm_lower_m": 1.5, "alarm_delay_seconds": 0})
        self.assertEqual(self.hass.states.get(level_id).attributes["uninus_water_alarm_enabled"], {
            "low_alarm_enabled": True, "high_alarm_enabled": False,
        })

    async def test_alarm_previews_compare_inclusively_and_immediately(self):
        request, base = await self.settings()
        saved = await request("save", **compare(base), changes={"zones": [{
            "id": base["zones"][0]["id"], "alarm": [1.25, 0], "high_alarm": [1.25, 0],
        }]})
        self.assertTrue(saved["success"], saved)
        await self.hass.async_block_till_done()
        low = self.entity("binary_sensor", "low_level_alarm")
        high = self.entity("binary_sensor", "high_level_alarm")
        # Inclusive bounds: a sample exactly at a threshold violates that side.
        for sample, expected in (("125", ("on", "on")), ("124.999", ("on", "off")),
                                 ("125.001", ("off", "on")), ("125", ("on", "on")),
                                 ("unavailable", ("unavailable", "unavailable"))):
            self.set_depth(sample, "cm")
            await self.hass.async_block_till_done()
            self.assert_state(low, expected[0])
            self.assert_state(high, expected[1])
        self.assertEqual(self.calls, [])

    async def test_native_alarm_toggles_do_not_clear_saved_values(self):
        async def form():
            return await self.select("zone_parameters", zone_id=self.zone["id"])

        initial = await form()
        fields = {str(key) for key in initial["data_schema"].schema}
        self.assertIn("alarm_delay_seconds", fields)
        self.assertIn("refill_delay_seconds", fields)
        self.assertTrue({"low_alarm_enabled", "high_alarm_enabled"} <= fields)
        await self.save(initial, alarm_lower_m=1.5, high_alarm_upper_m=1.0,
                        low_alarm_enabled=True, high_alarm_enabled=True)
        await self.save(await form(), low_alarm_enabled=False)
        view = (await self.settings())[1]["zones"][0]
        self.assertEqual(view["alarm"][0], 1.5)
        self.assertFalse(view["low_alarm_enabled"])
        self.assertTrue(view["high_alarm_enabled"])
        self.assertIsNone(self.entity("binary_sensor", "low_level_alarm"))
        self.assert_state(self.entity("binary_sensor", "high_level_alarm"), "on")
        await self.save(await form(), low_alarm_enabled=True, clear_alarm_thresholds=["high"])
        view = (await self.settings())[1]["zones"][0]
        self.assertEqual(view["alarm"][0], 1.5)
        self.assertTrue(view["low_alarm_enabled"])
        self.assertFalse(view["high_alarm_enabled"])
        self.assertIsNone(view.get("high_alarm"))
        self.assert_state(self.entity("binary_sensor", "low_level_alarm"), "on")

    async def seed_old_alarm_pairs(self, low_delay):
        request, base = await self.settings()
        saved = await request("save", **compare(base), changes={"zones": [
            {"id": self.zone["id"], "refill": [0.5, 2], "alarm": [1.25, 30], "high_alarm": [1.25, 30]},
        ], "tanks": [{"id": self.tank, "scale_max_m": 3}]})
        self.assertTrue(saved["success"], saved)
        # Keep the historical image uncalibrated for the later scale-only save.
        await self.save(await self.scale())
        path = self.settings_path()
        envelope = json.loads(path.read_bytes())
        zone, = envelope["data"]["zones"]
        # An old image has no flags and each pair carries its own legacy slot.
        del zone["low_alarm_enabled"], zone["high_alarm_enabled"]
        zone["alarm"][1] = low_delay
        zone["high_alarm"][1] = 35
        path.write_text(json.dumps(envelope), encoding="utf-8")
        return request

    def old_release_store_reader(self):
        name = f"custom_components.{DOMAIN}.settings_7924650"
        old = types.ModuleType(name)
        exec(compile(_old_release_file("settings.py"), "7924650:settings.py", "exec"), old.__dict__)
        return old._read_disk

    async def test_v1_exact_old_dashboard_reads_compatible_pairs_and_scale_save_reply(self):
        node = shutil.which(os.environ.get("NODE", "node"))
        if node is None:
            _old_release_unavailable("Node required to execute the unchanged 7924650 dashboard")
        shipped = self.root / "dashboard-7924650.js"
        shipped.write_bytes(_old_release_file("dashboard.js"))
        parser = """
            const fs = require('node:fs'), vm = require('node:vm');
            const input = JSON.parse(fs.readFileSync(0, 'utf8'));
            const context = vm.createContext({input, HTMLElement: class {}, window: {},
                customElements: {get: () => undefined, define: () => {}}});
            vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), context);
            console.log(JSON.stringify(vm.runInContext(
                'readSettingsDto(input, input.entry_id).zones[0]', context)));
        """
        async def read_zone(result):
            parsed = await asyncio.to_thread(
                subprocess.run, [node, "-e", parser, str(shipped)],
                input=json.dumps(result), text=True, capture_output=True, timeout=15,
            )
            self.assertEqual(parsed.returncode, 0, parsed.stderr)
            return json.loads(parsed.stdout)

        for delay in (45, LEGACY_DELAY):
            with self.subTest(delay=delay):
                request = await self.seed_old_alarm_pairs(delay)
                reply = await request("get")
                self.assertTrue(reply["success"], reply)
                saved = await request("save", **compare(reply["result"]), changes={"tanks": [
                    {"id": self.tank, "scale_max_m": 4},
                ]})
                self.assertTrue(saved["success"], saved)
                for result in (reply, saved):
                    zone = await read_zone(result["result"])
                    self.assertEqual(zone["alarm"], [1.25, delay])
                    self.assertEqual(zone["high_alarm"], [1.25, 35])
                self.assertEqual(zone["tanks"][0]["scale_max_m"], 4)

                base = saved["result"]
                high = {"high_alarm": [2.25, min(delay, HIGH_DELAY_CAP)]}
                low = {"alarm": [1.5, 16]}
                for patch, expected_low, expected_high in (
                    (high, [1.25, delay], high["high_alarm"]),
                    (low, low["alarm"], high["high_alarm"]),
                    ({"high_alarm": None}, low["alarm"], None),
                ):
                    saved = await request("save", **compare(base), changes={"zones": [{"id": zone["id"], **patch}]})
                    self.assertTrue(saved["success"], saved)
                    fresh = await request("get")
                    self.assertTrue(fresh["success"], fresh)
                    self.assertEqual(saved["result"], fresh["result"])
                    base = fresh["result"]
                    zone = await read_zone(base)
                    self.assertEqual({key: zone[key] for key in patch}, patch)
                    self.assertEqual(zone["alarm"], expected_low)
                    self.assertEqual(zone["high_alarm"], expected_high)

    async def test_new_store_reads_legacy_alarm_pairs_without_enable_flags(self):
        read_old = self.old_release_store_reader()
        for delay in (45, LEGACY_DELAY):
            with self.subTest(delay=delay):
                request = await self.seed_old_alarm_pairs(delay)
                path = self.settings_path()
                key = self.entry.runtime_data.settings.store.key
                self.assertEqual(read_old(path, key, self.entry.entry_id)["zones"][0]["high_alarm"], [1.25, 35])
                base = (await request("get"))["result"]
                saved = await request("save", **compare(base), changes={"tanks": [
                    {"id": self.tank, "scale_max_m": 4.5},
                ]})
                self.assertTrue(saved["success"], saved)
                zone, = saved["result"]["zones"]
                self.assertEqual(zone["alarm"], [1.25, delay])
                self.assertEqual(zone["high_alarm"], [1.25, 35])
                self.assertTrue(zone["low_alarm_enabled"])
                self.assertTrue(zone["high_alarm_enabled"])
                self.assertEqual(zone["tanks"][0]["scale_max_m"], 4.5)
                self.assertEqual((await request("get"))["result"], saved["result"])

    async def test_clearing_legacy_low_preserves_high_threshold(self):
        request = await self.seed_old_alarm_pairs(LEGACY_DELAY)
        zone_id = self.zone["id"]
        form = await self.select("zone_parameters", zone_id=zone_id)
        await self.save(form, clear_alarm_thresholds=["low"])
        high_only, = (await request("get"))["result"]["zones"]
        self.assertIsNone(high_only["alarm"])
        self.assertFalse(high_only["low_alarm_enabled"])
        self.assertTrue(high_only["high_alarm_enabled"])
        self.assertEqual(high_only["high_alarm"], [1.25, 35])
        self.assertEqual(self.effective_policy(), {"refill_lower_m": 0.5, "refill_upper_m": 2,
                                                    "high_alarm_upper_m": 1.25, "high_alarm_delay_seconds": 35})
        self.assertFalse(self.calls)

    async def test_flat_delay_edits_qualify_alarm_slots_and_refill_delay(self):
        request, empty = await self.settings()
        zone_id = self.zone["id"]
        path = self.settings_path()
        # A delay edit without an alarm pair is a valid, effective no-op.
        no_alarm = await request("save", **compare(empty), changes={"zones": [
            {"id": zone_id, "alarm_delay_seconds": 9},
        ]})
        self.assertTrue(no_alarm["success"], no_alarm)
        self.assertIsNone(no_alarm["result"]["zones"][0]["alarm"])
        configured = await request("save", **compare(no_alarm["result"]), changes={"zones": [
            {"id": zone_id, "alarm_lower_m": 1, "high_alarm_upper_m": 2},
        ]})
        self.assertTrue(configured["success"], configured)
        base = configured["result"]
        zone, = base["zones"]
        self.assertEqual(zone["alarm"], [1, 0])
        self.assertEqual(zone["high_alarm"], [2, 0])
        # One flat delay rewrites the qualification slot of both sides.
        delayed = await request("save", **compare(base), changes={"zones": [
            {"id": zone_id, "alarm_delay_seconds": 9, "refill_delay_seconds": 4},
        ]})
        self.assertTrue(delayed["success"], delayed)
        zone, = delayed["result"]["zones"]
        self.assertEqual(zone["alarm"], [1, 9])
        self.assertEqual(zone["high_alarm"], [2, 9])
        self.assertEqual(zone["refill_delay_seconds"], 4)
        persisted = json.loads(path.read_bytes())["data"]["zones"][0]
        self.assertEqual(persisted["refill_delay_seconds"], 4)
        physical = path.read_bytes()
        for bad in (-1, 1.5, True, 2**31):
            rejected = await request("save", **compare(delayed["result"]), changes={"zones": [
                {"id": zone_id, "alarm_delay_seconds": bad},
            ]})
            self.assertEqual(rejected["error"]["code"], "invalid_format", (bad, rejected))
            self.assertEqual(path.read_bytes(), physical)
        for bad in (-1, 1.5, "9"):
            rejected = await request("save", **compare(delayed["result"]), changes={"zones": [
                {"id": zone_id, "refill_delay_seconds": bad},
            ]})
            self.assertEqual(rejected["error"]["code"], "invalid_format", (bad, rejected))
            self.assertEqual(path.read_bytes(), physical)
        self.assertEqual((await request("get"))["result"], delayed["result"])

    async def test_native_options_explains_missing_threshold_when_enabling(self):
        request, empty = await self.settings()
        zone_id = self.zone["id"]
        path = self.settings_path()
        form = await self.select("zone_parameters", zone_id=zone_id)
        denied = await self.submit(form, high_alarm_enabled=True)
        self.assertEqual(denied["type"], FlowResultType.FORM, denied)
        self.assertEqual(denied["errors"], {"high_alarm_enabled": "high_alarm_enabled_requires_threshold"})
        self.assertFalse(path.exists())
        self.assertEqual((await request("get"))["result"], empty)
        await self.save(denied, alarm_lower_m=1, high_alarm_upper_m=2,
                        low_alarm_enabled=True, high_alarm_enabled=True)
        form = await self.select("zone_parameters", zone_id=zone_id)
        await self.save(form, clear_alarm_thresholds=["low", "high"], low_alarm_enabled=True, high_alarm_enabled=True)
        zone, = (await request("get"))["result"]["zones"]
        self.assertIsNone(zone["alarm"])
        self.assertNotIn("high_alarm", zone)
        self.assertFalse(self.calls)

    async def test_high_alarm_ws_persists_and_clears_optional_zone_pair(self):
        await self.save(await self.scale(), scale_max_m=3)
        await self.save(await self.thresholds(), **REFILL, **ALARM)
        await self.save(await self.scale())
        request, original = await self.settings()
        old_zone, = original["zones"]
        self.assertIsNone(old_zone["tanks"][0]["scale_max_m"])
        self.assertNotIn("high_alarm", old_zone)
        self.assertNotIn("high_alarm", old_zone["tanks"][0])
        zone_id = old_zone["id"]
        old_bytes = self.settings_path().read_bytes()
        for bad in ([2], [None, 1], [True, 1], [2, -1], [2, 1.5], [2, 2**31], [2**53, 1]):
            rejected = await request("save", **compare(original), changes={"zones": [{"id": zone_id, "high_alarm": bad}]})
            self.assertEqual(rejected["error"]["code"], "invalid_format", (bad, rejected))
            self.assertEqual(self.settings_path().read_bytes(), old_bytes)
        # An old writer can add a high pair using the existing shared delay.
        pair = [2.345, ALARM["alarm_delay_seconds"]]
        saved = await request("save", **compare(original), changes={"zones": [{"id": zone_id, "high_alarm": pair}]})
        self.assertTrue(saved["success"], saved)
        stored = json.loads(self.settings_path().read_bytes())["data"]["zones"]
        self.assertEqual(stored, [{"id": zone_id, "refill": [1.25, 2.4], "alarm": [1.25, 1], "high_alarm": pair,
                                   "low_alarm_enabled": True, "high_alarm_enabled": True}])
        enabled_high = {"high_alarm": pair, "high_alarm_enabled": True}
        self.assertEqual(saved["result"]["zones"], [old_zone | enabled_high | {
            "tanks": [old_zone["tanks"][0] | enabled_high],
        }])
        self.assertEqual(saved["result"]["source_snapshot"], original["source_snapshot"])
        self.assertNotEqual(saved["result"]["revision"], original["revision"])
        stale = await request("save", **compare(original), changes={"zones": [{"id": zone_id, "high_alarm": None}]})
        self.assertEqual(stale["error"]["code"], "stale_revision")
        await self.save(await self.scale(), scale_max_m=4)
        self.assertTrue(await self.hass.config_entries.async_reload(self.entry.entry_id))
        request, reopened = await self.settings()
        self.assertEqual(reopened["zones"][0]["high_alarm"], pair)
        self.assertEqual(reopened["zones"][0]["tanks"][0]["scale_max_m"], 4)
        cleared = await request("save", **compare(reopened), changes={"zones": [{"id": zone_id, "high_alarm": None}]})
        self.assertTrue(cleared["success"], cleared)
        self.assertNotIn("high_alarm", cleared["result"]["zones"][0])
        self.assertNotIn("high_alarm", cleared["result"]["zones"][0]["tanks"][0])
        self.assertEqual(cleared["result"]["zones"][0]["alarm"], [1.25, 1])
        self.assertFalse(self.calls)

    async def test_native_options_clear_either_alarm_independently(self):
        zone_id = self.zone["id"]

        async def open_form():
            return await self.select("zone_parameters", zone_id=zone_id)

        async def zone_settings():
            return (await self.settings())[1]["zones"][0]

        await self.save(await open_form(), alarm_lower_m=1.25, low_alarm_enabled=True)
        form = await open_form()
        fields = {str(key): (key.description or {}).get("suggested_value") for key in form["data_schema"].schema}
        self.assertEqual({name: fields[name] for name in ("alarm_lower_m", "high_alarm_upper_m", "low_alarm_enabled", "high_alarm_enabled")},
                         {"alarm_lower_m": 1.25, "high_alarm_upper_m": None, "low_alarm_enabled": True, "high_alarm_enabled": False})
        before = self.settings_path().read_bytes()
        invalid = await self.submit(form, high_alarm_enabled=True)
        self.assertEqual(invalid["errors"], {"high_alarm_enabled": "high_alarm_enabled_requires_threshold"})
        self.assertEqual(self.settings_path().read_bytes(), before)
        await self.save(invalid, high_alarm_upper_m=2.1, high_alarm_enabled=True)
        zone = await zone_settings()
        self.assertEqual(zone["alarm"], [1.25, 0])
        self.assertEqual(zone["high_alarm"], [2.1, 0])
        await self.save(await open_form(), clear_alarm_thresholds=["low"], **{
            "alarm_lower_m": 1.25, "high_alarm_upper_m": 2.1, "low_alarm_enabled": True,
        })
        zone = await zone_settings()
        self.assertIsNone(zone["alarm"])
        self.assertEqual(zone["high_alarm"], [2.1, 0])
        await self.save(await open_form(), alarm_lower_m=0)
        zone = await zone_settings()
        self.assertEqual(zone["alarm"], [0, 0])
        self.assertFalse(zone["low_alarm_enabled"])
        self.assertEqual(zone["high_alarm"], [2.1, 0])
        await self.save(await open_form(), clear_alarm_thresholds=["high"])
        zone = await zone_settings()
        self.assertNotIn("high_alarm", zone)
        self.assertEqual(zone["alarm"], [0, 0])
        self.assertFalse(self.calls)

    async def test_native_options_keep_grandfathered_values_in_full_form_posts(self):
        await self.save(await self.select("tank_parameters", tank_id=self.tank), scale_enabled=True, scale_max_m=3)
        request, base = await self.settings()
        zone_id = self.zone["id"]
        # These pairs were valid Settings writes before the new sliders.
        saved = await request("save", **compare(base), changes={"zones": [
            {"id": zone_id, "alarm": [6.123, 120], "high_alarm": [2.345, 120]},
        ]})
        self.assertTrue(saved["success"], saved)
        form = await self.select("zone_parameters", zone_id=zone_id)
        fields = {str(key): (key.description or {}).get("suggested_value") for key in form["data_schema"].schema}
        original = {"alarm_lower_m": 6.123, "high_alarm_upper_m": 2.345,
                    "low_alarm_enabled": True, "high_alarm_enabled": True}
        self.assertEqual({key: fields[key] for key in original}, original)
        # The stock frontend echoes all suggested values even in a refill-only edit.
        await self.save(form, refill_enabled=True, **REFILL, **original)
        zone, = (await self.settings())[1]["zones"]
        self.assertEqual(zone["refill"], [1.25, 2.4])
        self.assertEqual(zone["alarm"], [6.123, 120])
        self.assertEqual(zone["high_alarm"], [2.345, 120])
        for field, new_value in (("alarm_lower_m", 6.124), ("high_alarm_upper_m", 5.01)):
            before = self.settings_path().read_bytes()
            form = await self.select("zone_parameters", zone_id=zone_id)
            with self.subTest(field=field):
                with self.assertRaises(InvalidData):
                    await self.submit(form, **{field: new_value})
                self.assertEqual(self.settings_path().read_bytes(), before)
            self.hass.config_entries.options.async_abort(form["flow_id"])
        self.assertFalse(self.calls)

    async def test_high_alarm_exact_boundary_and_invalid_source(self):
        self.set_depth("115.1999999999999999999", "cm")
        request, base = await self.settings()
        reply = await request("save", **compare(base), changes={"zones": [
            {"id": self.zone["id"], "refill": [1.25, 2.4], "alarm": [1.25, 1], "high_alarm": [1.152, 0]},
        ], "tanks": [{"id": self.tank, "scale_max_m": 4}]})
        self.assertTrue(reply["success"], reply)
        high = self.entity("binary_sensor", "high_level_alarm")
        self.assert_state(high, "off")
        self.set_depth("115.2", "cm")
        await self.hass.async_block_till_done()
        # Inclusive bound: the exact high threshold already violates.
        self.assert_state(high, "on")
        self.set_depth("115.2000000000000000001", "cm")
        await self.hass.async_block_till_done()
        self.assert_state(high, "on")
        self.assertEqual(self.hass.states.get(high).attributes["uninus_water_thresholds"], {
            "version": 1, "zone_id": self.zone["id"], "tank_id": self.tank, "kind": "high_level_alarm",
        })
        level = self.registry.async_get_entity_id("sensor", DOMAIN, self.tank)
        attributes = self.hass.states.get(level).attributes
        self.assertEqual(attributes["uninus_water_display"], {
            "version": 1, "refill": (1.25, 2.4), "alarm": (1.25, 1), "scale_max_m": 4,
        })
        self.assertEqual(attributes["uninus_water_high_alarm"], {"version": 1, "high_alarm": (1.152, 0)})
        self.set_depth("1151.999999999999999999", "mm")
        await self.wait_for_state(high, "off")
        self.set_depth("unavailable")
        self.set_depth("1152.001", "mm")
        await self.hass.async_block_till_done()
        self.assert_state(high, "on")
        self.set_depth("1152", "ft")
        await self.wait_for_state(high, "unavailable")
        cleared = await request("save", **compare(reply["result"]), changes={"zones": [
            {"id": self.zone["id"], "high_alarm": None},
        ]})
        self.assertTrue(cleared["success"], cleared)
        after = self.hass.states.get(level).attributes
        self.assertNotIn("uninus_water_high_alarm", after)
        self.assertEqual(after["uninus_water_display"], attributes["uninus_water_display"])
        self.assertFalse(self.calls)

    async def test_high_alarm_lifecycle_does_not_replace_low_and_vice_versa(self):
        self.set_depth("1.24")
        await self.save(await self.thresholds(), alarm_lower_m=1.25, alarm_delay_seconds=0)
        low = self.entity("binary_sensor", "low_level_alarm")
        platform = self.entry.runtime_data.settings.platforms["binary_sensor"]
        low_alarm = platform.entities[low]
        request, base = await self.settings()
        saved = await request("save", **compare(base), changes={"zones": [
            {"id": self.zone["id"], "high_alarm": [1.25, 0]},
        ]})
        self.assertTrue(saved["success"], saved)
        high = self.entity("binary_sensor", "high_level_alarm")
        self.assert_state(high, "off")
        self.assertIs(platform.entities[low], low_alarm)
        high_alarm = platform.entities[high]
        await self.save(await self.thresholds(), alarm_lower_m=1.26, alarm_delay_seconds=0)
        self.assertIs(platform.entities[high], high_alarm)
        self.assert_state(low, "on")
        request, base = await self.settings()
        cleared = await request("save", **compare(base), changes={"zones": [
            {"id": self.zone["id"], "high_alarm": None},
        ]})
        self.assertTrue(cleared["success"], cleared)
        self.assertIsNone(self.entity("binary_sensor", "high_level_alarm"))
        self.assertIsNone(self.hass.states.get(high))
        self.assertIs(platform.entities[low], low_alarm)
        self.assertFalse(self.calls)

    async def test_high_alarm_zone_peers_rebind_reload_and_prune(self):
        peer_source, peer = await self.add_peer()
        self.set_depth("1.26")
        self.set_depth("1.2", entity_id=peer_source)
        form = await self.select("zone_parameters", zone_id=self.zone["id"])
        await self.save(form, high_alarm_upper_m=1.25, high_alarm_enabled=True)
        high = self.entity("binary_sensor", "high_level_alarm")
        peer_high = self.entity("binary_sensor", "high_level_alarm", peer)
        self.assert_state(high, "on")
        self.assert_state(peer_high, "off")
        self.assertEqual((await self.settings())[1]["zones"][0]["tanks"][1]["high_alarm"], [1.25, 0])
        row_id = self.registry.async_get(high).id
        replacement = self.register_probe("replacement", "replacement_depth")
        self.set_depth("1.24", entity_id=replacement)
        await self.save(await self.select("edit_tank", tank_id=self.tank), tank_name="Rebound", level_sensor=replacement)
        self.assertEqual(self.registry.async_get(high).id, row_id)
        self.assertEqual(self.registry.async_get(high).translation_key, "high_level_alarm")
        self.assertEqual(self.hass.states.get(high).attributes["friendly_name"], "North Rebound high-level alarm preview")
        self.assert_state(high, "off")
        self.assertTrue(await self.hass.config_entries.async_reload(self.entry.entry_id))
        await self.hass.async_block_till_done()
        self.assertEqual(self.registry.async_get(high).id, row_id)
        self.assert_state(high, "off")
        await self.save(await self.select("remove_tank", tank_id=self.tank), confirm=True)
        self.assertIsNone(self.registry.async_get(high))
        self.assertIsNone(self.hass.states.get(high))
        self.assert_state(peer_high, "off")
        self.assertFalse(self.calls)

    async def test_scale_save_preserves_manual_fault_and_current_alarm(self):
        from homeassistant.helpers.entity_platform import async_get_platforms

        output = self.registry.async_get_or_create("switch", "p4_synthetic", "scale_guard").entity_id
        self.hass.states.async_set(output, "off")

        @callback
        def confirmed_off(call):
            self.calls.append(call)
            self.assertEqual(call.data["entity_id"], output)
            self.hass.states.async_set(output, "off")

        self.hass.services.async_register("switch", "turn_off", confirmed_off)
        await self.save(await self.select("edit_tank", tank_id=self.tank),
                        tank_name="Storage", level_sensor=self.probe, refill_switch=output,
                        confirm_device_cutoff=True)
        await self.save(await self.scale(), scale_max_m=3)
        await self.save(await self.thresholds(), **REFILL, alarm_lower_m=1, alarm_delay_seconds=0)
        await self.save(await self.scale())
        owner = self.entry.runtime_data
        options = self.entry.options
        level = self.registry.async_get_entity_id("sensor", DOMAIN, self.tank)
        status_id = self.entity("sensor", "refill_status")
        alarm_id = self.entity("binary_sensor", "low_level_alarm")
        alarm_platform = next(platform for platform in async_get_platforms(self.hass, DOMAIN)
                              if alarm_id in platform.entities)
        alarm = alarm_platform.entities[alarm_id]
        status = lambda: self.hass.states.get(status_id).attributes["uninus_water_manual"]
        self.assertTrue(status()["can_start"])
        self.hass.states.async_set(output, "on")
        await self.wait_for_state(output, "off")
        await self.hass.async_block_till_done()
        self.assertEqual(status()["fault"], "unexpected_on")
        self.assertFalse(status()["can_start"])
        self.assertEqual(self.hass.states.get(output).state, "off")
        calls = self.calls.copy()
        self.assertEqual(len(calls), 1)

        form = await self.scale()
        self.set_depth("0.5")
        await self.hass.async_block_till_done()
        self.assert_state(alarm_id, "on")
        await self.save(form, scale_max_m=2.5)
        self.assertEqual(status()["fault"], "unexpected_on", status())
        self.assertFalse(status()["can_start"])
        self.assertIs(self.entry.runtime_data, owner)
        self.assertIs(self.entry.options, options)
        self.assertIs(alarm_platform.entities[alarm_id], alarm)
        self.assertEqual(self.hass.states.get(level).attributes["uninus_water_display"]["scale_max_m"], 2.5)
        self.assert_state(alarm_id, "on")
        self.assertEqual(self.calls, calls)

        entry_id = self.entry.entry_id
        await self.hass.async_stop()
        await self.boot()
        self.entry = self.hass.config_entries.async_get_entry(entry_id)
        self.assertTrue(await self.hass.config_entries.async_setup(entry_id))
        await self.hass.async_block_till_done()
        self.assertEqual(self.registry.async_get_entity_id("sensor", DOMAIN, self.tank), level)
        self.assertEqual(self.hass.states.get(level).attributes["uninus_water_display"]["scale_max_m"], 2.5)

    async def test_display_scale_is_independent_of_thresholds_and_projects_on_level_only(self):
        await self.save(await self.scale(), scale_max_m=3)
        await self.save(await self.thresholds(), **REFILL, **ALARM)
        await self.save(await self.scale())
        level = self.registry.async_get_entity_id("sensor", DOMAIN, self.tank)
        form = await self.scale()
        rejected = await self.submit_setting(form, scale_max_m=0)
        self.assertEqual(rejected["error"]["code"], "invalid_format")
        await self.save(form, scale_max_m=2.5)
        request, current = await self.settings()
        self.assertEqual(current["zones"][0]["tanks"][0]["scale_max_m"], 2.5)
        self.assertNotIn("display_scales_m", self.entry.data)
        self.assertEqual(self.effective_policy(), REFILL | {"alarm_lower_m": 1.25, "alarm_delay_seconds": 1})
        self.assertEqual(self.hass.states.get(level).attributes["uninus_water_display"], {
            "version": 1, "scale_max_m": 2.5,
            "refill": (REFILL["refill_lower_m"], REFILL["refill_upper_m"]),
            "alarm": (ALARM["alarm_lower_m"], ALARM["alarm_delay_seconds"]),
        })
        self.set_depth("unavailable")
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get(level).attributes["uninus_water_display"]["scale_max_m"], 2.5)
        await self.save(await self.scale())
        self.assertIsNone((await self.settings())[1]["zones"][0]["tanks"][0]["scale_max_m"])
        self.assertNotIn("display_scales_m", self.entry.data)
        self.assertEqual(self.effective_policy(), REFILL | {"alarm_lower_m": 1.25, "alarm_delay_seconds": 1})
        self.assertFalse(self.calls)

    async def test_display_scale_and_unrelated_options_keep_native_stale_cas_and_reload(self):
        owner = self.entry.runtime_data
        options = self.entry.options
        stale_rename = await self.select("edit_zone", zone_id=self.zone["id"])
        first_scale = await self.scale()
        stale_scale = await self.scale()
        await self.save(first_scale, scale_max_m=2.5)
        self.assertIs(self.entry.runtime_data, owner)
        self.assertIs(self.entry.options, options)
        result = await self.submit(stale_rename, zone_name="Stale")
        self.assertEqual((result["type"], result["reason"]), (FlowResultType.ABORT, "configuration_changed"))
        self.assertEqual((await self.submit_setting(stale_scale, scale_max_m=8))["error"]["code"], "stale_revision")
        stale_scale = await self.scale()
        await self.save(await self.select("edit_zone", zone_id=self.zone["id"]), zone_name="Renamed")
        self.assertIsNot(self.entry.runtime_data, owner)
        self.assertEqual((await self.submit_setting(stale_scale, scale_max_m=8))["error"]["code"], "stale_revision")
        self.assertEqual(self.entry.options["zones"][0]["name"], "Renamed")
        _, current = await self.settings()
        self.assertEqual(current["zones"][0]["tanks"][0]["scale_max_m"], 2.5)
        self.assertFalse(self.calls)

    async def test_native_refill_preview_persists_and_compares_both_inclusive_bounds(self):
        self.assertIsNone(self.entity("sensor", "refill_preview"))
        self.assertIsNone(self.entity("binary_sensor", "low_level_alarm"))
        await self.save(await self.scale(), scale_max_m=3)
        await self.save(await self.thresholds(), **REFILL)
        entity = self.entity("sensor", "refill_preview")
        self.assertIsNone(self.entity("binary_sensor", "low_level_alarm"))
        self.assertEqual(self.effective_policy(), REFILL)
        for value, unit, expected in (
            ("125", "cm", "refill_threshold"), ("1.2499", "m", "refill_threshold"),
            ("1251", "mm", "between_thresholds"), ("239.99", "cm", "between_thresholds"),
            ("2400", "mm", "stop_threshold"), ("2.4001", "m", "stop_threshold"),
            ("240", "%", "unavailable"),
        ):
            self.set_depth(value, unit)
            await self.hass.async_block_till_done()
            state = self.assert_state(entity, expected)
            self.assertEqual(state.attributes["uninus_water_thresholds"], {
                "version": 1, "zone_id": self.zone["id"], "tank_id": self.tank, "kind": "refill_preview",
            })
        self.assertEqual(self.calls, [])
        entry_id = self.entry.entry_id
        await self.hass.async_stop()
        store = json.loads((self.root / ".storage" / "core.config_entries").read_text(encoding="utf-8"))
        saved, = store["data"]["entries"]
        self.assertEqual(saved["options"], {})
        overlay = json.loads(self.settings_path().read_text(encoding="utf-8"))["data"]
        self.assertEqual(overlay["zones"][0]["refill"], list(REFILL.values()))
        self.assertNotIn("refill", overlay["tanks"][0])
        await self.boot()
        self.entry = self.hass.config_entries.async_get_entry(entry_id)
        self.assertTrue(await self.hass.config_entries.async_setup(entry_id))
        await self.hass.async_block_till_done()
        self.assertEqual(self.entity("sensor", "refill_preview"), entity)
        self.assert_state(entity, "unavailable")
        self.set_depth("2400", "mm")
        await self.hass.async_block_till_done()
        self.assert_state(entity, "stop_threshold")
        self.assertEqual(self.calls, [])

    async def test_low_alarm_recovers_immediately_from_invalid_sample(self):
        await self.save(await self.thresholds(), **{**ALARM, "alarm_delay_seconds": 0})
        self.assertEqual(self.effective_policy(), {"alarm_lower_m": 1.25, "alarm_delay_seconds": 0})
        self.assertIsNone(self.entity("sensor", "refill_preview"))
        entity = self.entity("binary_sensor", "low_level_alarm")
        # Start strictly above the inclusive low threshold.
        self.set_depth("1.3")
        await self.hass.async_block_till_done()
        self.assert_state(entity, "off")
        self.set_depth("125", "%")
        self.set_depth("1249", "mm")  # No yield between invalid and restored samples.
        await self.hass.async_block_till_done()
        self.assert_state(entity, "on")
        self.set_depth("1.25001")
        await self.hass.async_block_till_done()
        self.assert_state(entity, "off")
        self.set_depth("nan", "m")
        await self.hass.async_block_till_done()
        state = self.assert_state(entity, "unavailable")
        self.assertEqual(state.attributes["uninus_water_thresholds"], {
            "version": 1, "zone_id": self.zone["id"], "tank_id": self.tank, "kind": "low_level_alarm",
        })
        self.assertEqual(self.calls, [])

    async def test_native_validation_rejects_partial_unordered_or_invalid_groups_without_saving(self):
        before = self.entry.options
        cases = (
            ({"refill_lower_m": 0}, "refill_upper_m", "threshold_pair_required"),
            ({"refill_lower_m": 1, "refill_upper_m": 1}, "refill_upper_m", "threshold_order"),
            ({"refill_lower_m": 2, "refill_upper_m": 1}, "refill_upper_m", "threshold_order"),
            ({"refill_lower_m": float("nan"), "refill_upper_m": 1}, "refill_lower_m", "finite_threshold_required"),
            ({"alarm_lower_m": 1}, "alarm_delay_seconds", "threshold_pair_required"),
            ({"alarm_delay_seconds": 1}, "alarm_lower_m", "threshold_pair_required"),
            (ALARM | {"alarm_lower_m": float("inf")}, "alarm_lower_m", "finite_threshold_required"),
            (ALARM | {"alarm_delay_seconds": -1}, "alarm_delay_seconds", "negative_whole_delay"),
            (ALARM | {"alarm_delay_seconds": 1.5}, "alarm_delay_seconds", "positive_whole_delay"),
        )
        for values in [case[0] for case in cases] + [ALARM | {"alarm_delay_seconds": True},
                                                       REFILL | {"refill_upper_m": 10**500}]:
            with self.subTest(values=values):
                rejected = await self.submit_setting(await self.thresholds(), **values)
                self.assertEqual(rejected["error"]["code"], "invalid_format")
                self.assertIs(self.entry.options, before)
                self.assertFalse(self.settings_path().exists())
        self.assertEqual(self.calls, [])

    async def test_fractional_source_units_preserve_exact_boundary_and_nearby_values(self):
        await self.save(await self.scale(), scale_max_m=0.5)
        self.set_depth("0.07", "cm")
        await self.save(await self.thresholds(), **{
            **ALARM, "alarm_delay_seconds": 0, "alarm_lower_m": 0.0007,
            "refill_lower_m": 0.0007, "refill_upper_m": 0.0009,
        })
        preview = self.entity("sensor", "refill_preview")
        alarm = self.entity("binary_sensor", "low_level_alarm")
        self.assert_state(preview, "refill_threshold")
        # Inclusive bound: the exact low threshold already violates.
        self.assert_state(alarm, "on")
        self.set_depth("0.06999999999999999", "cm")
        await self.hass.async_block_till_done()
        self.assert_state(alarm, "on")
        self.set_depth("0.07000000000000001", "cm")
        await self.hass.async_block_till_done()
        self.assert_state(preview, "between_thresholds")
        self.assert_state(alarm, "off")
        self.set_depth("0.9", "mm")
        await self.hass.async_block_till_done()
        self.assert_state(preview, "stop_threshold")

    async def test_alarm_entities_qualify_after_their_delay_and_release_immediately(self):
        await self.save(await self.thresholds(), **ALARM)
        alarm = self.entity("binary_sensor", "low_level_alarm")
        self.set_depth("1.2")
        await self.hass.async_block_till_done()
        # A fresh violation must persist for the configured delay first.
        self.assert_state(alarm, "off")
        await self.wait_for_state(alarm, "on")
        # Recovery releases immediately, without waiting again.
        self.set_depth("1.3")
        await self.hass.async_block_till_done()
        self.assert_state(alarm, "off")
        # A short dip that recovers before the delay never turns the alarm on.
        self.set_depth("1.2")
        await self.hass.async_block_till_done()
        self.set_depth("1.3")
        await self.hass.async_block_till_done()
        self.assert_state(alarm, "off")

    async def add_peer(self):
        peer_source = self.register_probe("peer", "peer_depth")
        self.set_depth("2400", "mm", peer_source)
        await self.save(await self.select("add_tank", zone_id=self.zone["id"]),
                        tank_name="Peer", level_sensor=peer_source)
        return peer_source, self.entry.options["zones"][0]["tanks"][1]["id"]

    async def test_peers_rename_rebind_and_remove_without_transferring_registry_identity(self):
        peer_source, peer = await self.add_peer()
        await self.save(await self.scale(), scale_max_m=3)
        await self.save(await self.scale(peer), scale_max_m=2.5)
        await self.save(await self.thresholds(), **(REFILL | ALARM))
        await self.save(await self.thresholds(peer), **(REFILL | ALARM))
        preview = self.entity("sensor", "refill_preview")
        peer_preview = self.entity("sensor", "refill_preview", peer)
        alarm = self.entity("binary_sensor", "low_level_alarm")
        peer_alarm = self.entity("binary_sensor", "low_level_alarm", peer)
        original_registry_ids = {ident: self.registry.async_get(ident).id for ident in (preview, alarm)}
        self.assert_state(alarm, "off")
        self.assert_state(peer_preview, "stop_threshold")
        self.assert_state(peer_alarm, "off")
        self.registry.async_update_entity(self.probe, new_entity_id="sensor.renamed_depth")
        self.hass.states.async_remove(self.probe)  # Synthetic source has no platform to move its state.
        self.assertEqual(self.register_probe("impostor", "depth"), self.probe)
        self.set_depth("0")  # Old ID, now a different registry row.
        self.set_depth("2.4", entity_id="sensor.renamed_depth")
        await self.hass.async_block_till_done()
        self.assert_state(preview, "stop_threshold")
        self.assert_state(alarm, "off")
        self.registry.async_remove("sensor.renamed_depth")
        await self.hass.async_block_till_done()
        self.assert_state(preview, "unavailable")
        self.assert_state(alarm, "unavailable")
        self.assert_state(peer_alarm, "off")
        await self.save(await self.select("edit_tank", tank_id=self.tank), tank_name="Renamed", level_sensor=self.probe)
        # C preserves numeric parameters only after this explicit native
        # rebind. The passive alias takeover above still remained unavailable.
        self.assertEqual(self.entity("sensor", "refill_preview"), preview)
        self.assertEqual(self.entity("binary_sensor", "low_level_alarm"), alarm)
        self.assertEqual(self.effective_policy(), REFILL | {"alarm_lower_m": 1.25, "alarm_delay_seconds": 1})
        self.assertEqual({ident: self.registry.async_get(ident).id for ident in (preview, alarm)},
                         original_registry_ids)
        await self.save(await self.thresholds(), **(REFILL | ALARM))
        preview = self.entity("sensor", "refill_preview")
        alarm = self.entity("binary_sensor", "low_level_alarm")
        self.assertEqual(self.effective_policy(), REFILL | {"alarm_lower_m": 1.25, "alarm_delay_seconds": 1})
        self.assert_state(preview, "refill_threshold")
        await self.wait_for_state(alarm, "on")
        self.set_depth("1", entity_id=peer_source)
        await self.hass.async_block_till_done()
        self.assert_state(peer_preview, "refill_threshold")
        await self.wait_for_state(peer_alarm, "on")
        await self.save(await self.select("remove_tank", tank_id=peer), confirm=True)
        self.assertIsNone(self.registry.async_get(peer_preview))
        self.assertIsNone(self.registry.async_get(peer_alarm))
        self.assertIsNone(self.hass.states.get(peer_alarm))
        # Saving only refill keeps the zone alarm policy (shared, not per-tank).
        await self.save(await self.thresholds(), **REFILL)
        self.assertIsNotNone(self.registry.async_get(alarm))
        self.assert_state(preview, "refill_threshold")
        # Explicitly clear the zone alarm to remove the entity.
        await self.save(await self.thresholds(), alarm_lower_m=None, alarm_delay_seconds=None)
        self.assertIsNone(self.registry.async_get(alarm))
        self.assertEqual(self.calls, [])

    async def test_retired_alarm_cannot_publish_after_native_reload_or_removal(self):
        await self.add_peer()
        await self.save(await self.thresholds(), **ALARM)
        alarm = self.entity("binary_sensor", "low_level_alarm")
        old = self.entry.runtime_data.settings.platforms["binary_sensor"].entities[alarm]
        self.assertTrue(await self.hass.config_entries.async_reload(self.entry.entry_id))
        await self.hass.async_block_till_done()
        current = self.entry.runtime_data.settings.platforms["binary_sensor"].entities[alarm]
        self.assertIsNot(current, old)
        self.set_depth("1")
        await self.hass.async_block_till_done()
        await self.wait_for_state(alarm, "on")
        await self.save(await self.select("remove_tank", tank_id=self.tank), confirm=True)
        self.set_depth("2")
        await self.hass.async_block_till_done()
        self.assertIsNone(self.registry.async_get(alarm))
        self.assertIsNone(self.hass.states.get(alarm))
        self.assertEqual(self.calls, [])

    async def test_nested_restore_cannot_replay_an_older_invalid_frame_after_the_new_sample(self):
        await self.save(await self.scale(), scale_max_m=3)
        await self.save(await self.thresholds(), **(REFILL | ALARM))
        preview = self.entity("sensor", "refill_preview")
        alarm = self.entity("binary_sensor", "low_level_alarm")
        restored = False

        @callback
        def restore(event):
            nonlocal restored
            if not restored and event.data["new_state"].state == "unavailable":
                restored = True
                self.set_depth("1.24")

        @callback
        def is_preview(data):
            return data["entity_id"] in (preview, alarm) and data["new_state"] is not None

        # A native downstream callback reacting immediately to either preview.
        remove = self.hass.bus.async_listen(EVENT_STATE_CHANGED, restore, event_filter=is_preview)
        try:
            self.set_depth("unknown")
            await self.hass.async_block_till_done()
            # The restore listener may queue a second publication next turn.
            await asyncio.sleep(0)
            self.assertTrue(restored)
            self.assert_state(preview, "refill_threshold")
            await self.wait_for_state(alarm, "on")
        finally:
            remove()

    def listen_depth(self, receive):
        @callback
        def is_depth(data):
            return data["entity_id"] == self.probe and data["new_state"] is not None

        @callback
        def observe(event):
            receive(event.data["new_state"].state)

        self.addCleanup(self.hass.bus.async_listen(EVENT_STATE_CHANGED, observe, event_filter=is_depth))

    async def test_upstream_inline_restore_keeps_the_latest_projection(self):
        def restore(state):
            if state == "unknown":
                self.set_depth("1.24")

        # Register before P4: its synchronous callbacks see the nested sample first.
        self.listen_depth(restore)
        await self.save(await self.scale(), scale_max_m=3)
        await self.save(await self.thresholds(), **(REFILL | ALARM))
        preview = self.entity("sensor", "refill_preview")
        alarm = self.entity("binary_sensor", "low_level_alarm")
        self.assert_state(alarm, "off")
        seen = []
        self.listen_depth(seen.append)

        self.set_depth("unknown")
        await self.hass.async_block_till_done()
        self.assertEqual(seen, ["1.24", "unknown"])
        self.assert_state(self.probe, "1.24")
        self.assert_state(preview, "refill_threshold")
        await self.wait_for_state(alarm, "on")
        self.assertEqual(seen, ["1.24", "unknown"])  # No later source event repaired it.
        self.assertEqual(self.calls, [])

    async def test_upstream_inline_low_high_low_preserves_the_current_alarm(self):
        def restore(state):
            if state == "2.5":
                self.set_depth("1.24")

        self.set_depth("3")
        self.listen_depth(restore)
        await self.save(await self.scale(), scale_max_m=3)
        await self.save(await self.thresholds(), **(REFILL | ALARM))
        preview = self.entity("sensor", "refill_preview")
        alarm = self.entity("binary_sensor", "low_level_alarm")
        self.set_depth("1")
        await self.hass.async_block_till_done()
        await self.wait_for_state(alarm, "on")
        seen = []
        self.listen_depth(seen.append)

        self.set_depth("2.5")
        await self.hass.async_block_till_done()
        self.assertEqual(seen, ["1.24", "2.5"])
        self.assert_state(self.probe, "1.24")
        self.assert_state(preview, "refill_threshold")
        await self.wait_for_state(alarm, "on")
        self.assertEqual(self.calls, [])

    async def test_upstream_inline_latest_high_cannot_be_overwritten_by_an_older_low(self):
        def restore(state):
            if state == "1":
                self.set_depth("2.5")

        self.listen_depth(restore)
        await self.save(await self.scale(), scale_max_m=3)
        await self.save(await self.thresholds(), **(REFILL | ALARM))
        preview = self.entity("sensor", "refill_preview")
        alarm = self.entity("binary_sensor", "low_level_alarm")
        self.assert_state(alarm, "off")
        seen = []
        self.listen_depth(seen.append)

        self.set_depth("1")
        await self.hass.async_block_till_done()
        self.assertEqual(seen, ["2.5", "1"])
        self.assert_state(self.probe, "2.5")
        self.assert_state(preview, "stop_threshold")
        self.assert_state(alarm, "off")
        self.assertEqual(seen, ["2.5", "1"])
        self.assertEqual(self.calls, [])

    async def test_preview_does_not_commission_or_change_existing_manual_settings(self):
        switches = {}
        for role in ("refill", "alarm"):
            row = self.registry.async_get_or_create(
                "switch", "p4_synthetic", role, suggested_object_id=f"native_{role}",
            )
            switches[f"{role}_switch"] = row.entity_id
            self.hass.states.async_set(row.entity_id, "off")
        await self.save(
            await self.select("edit_tank", tank_id=self.tank), tank_name="Storage", level_sensor=self.probe,
            commission_alarm=True, confirm_alarm_cutoff=True, confirm_device_cutoff=True, **switches,
        )
        manual = self.entry.options["manual"]
        buttons = [self.entity("button", f"{role}_start") for role in ("refill", "alarm")]
        self.assertTrue(all(buttons))
        self.assertIsNone(self.entity("sensor", "refill_preview"))
        self.assertIsNone(self.entity("binary_sensor", "low_level_alarm"))
        await self.save(await self.scale(), scale_max_m=3)
        await self.save(await self.thresholds(), **(REFILL | ALARM))
        self.set_depth("1.24")
        await self.hass.async_block_till_done()
        await self.wait_for_state(self.entity("binary_sensor", "low_level_alarm"), "on")
        self.assertEqual(self.entry.options["manual"], manual)
        self.assertEqual([self.entity("button", f"{role}_start") for role in ("refill", "alarm")], buttons)
        for entity_id in switches.values():
            self.assert_state(entity_id, "off")
        self.assertEqual(self.calls, [])
