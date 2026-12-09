"""Device registry, entity icons, diagnostics and the read-only status service."""

import json
from importlib import import_module
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from uuid import uuid4

from homeassistant.core import SupportsResponse
from homeassistant.helpers import device_registry as dr, entity_registry as er

import test_native_water_control as legacy
from custom_components.uninus_water_control.inventory import DOMAIN, integration_version
from custom_components.uninus_water_control.topology_lifecycle import MARK


class TestNativePlatformSurface(IsolatedAsyncioTestCase):
    # Reuse the isolated-Core harness and entry setup, not its test methods.
    asyncSetUp = legacy.NativeWaterControlTest.asyncSetUp
    setup_controller = legacy.NativeWaterControlTest.setup_controller
    set_depth = legacy.NativeWaterControlTest.set_depth

    async def test_zone_devices_group_their_projected_entities(self):
        entry = await self.setup_controller(refill_switch="switch.refill", alarm_switch="switch.alarm")
        device_registry = dr.async_get(self.hass)
        # The legacy controller (Hub) device is no longer created; the per-zone
        # devices own every entity, so the entry keeps no anchor device.
        self.assertIsNone(next((d for d in device_registry.devices.values()
                                if (DOMAIN, entry.entry_id) in d.identifiers), None),
                          "legacy controller device should not exist")
        # One device per water zone; every projected entity hangs off its own zone.
        registry = er.async_get(self.hass)
        zone_device_ids = set()
        for zone in entry.runtime_data.settings.zones:
            dev = next((d for d in device_registry.devices.values()
                        if (DOMAIN, f"{entry.entry_id}:{zone['id']}") in d.identifiers), None)
            self.assertIsNotNone(dev, f"zone device missing for {zone['name']}")
            self.assertEqual(dev.name, zone["name"])
            zone_device_ids.add(dev.id)
        ours = [row for row in er.async_entries_for_config_entry(registry, entry.entry_id)
                if row.platform == DOMAIN]
        self.assertGreater(len(ours), 0, "no projected entities were registered")
        for row in ours:
            self.assertIn(row.device_id, zone_device_ids, row.entity_id)

    async def test_device_is_removed_with_the_config_entry(self):
        entry = await self.setup_controller(refill_switch="switch.refill", alarm_switch="switch.alarm")
        device_registry = dr.async_get(self.hass)
        zone_id = entry.runtime_data.settings.zones[0]["id"]
        device = next(d for d in device_registry.devices.values()
                      if (DOMAIN, f"{entry.entry_id}:{zone_id}") in d.identifiers)
        device_id = device.id
        await self.hass.config_entries.async_remove(entry.entry_id)
        await self.hass.async_block_till_done()
        self.assertIsNone(device_registry.async_get(device_id), "device outlived its config entry")

    async def test_empty_legacy_controller_device_is_pruned_on_reload(self):
        from custom_components.uninus_water_control.inventory import controller_device_info
        entry = await self.setup_controller(refill_switch="switch.refill", alarm_switch="switch.alarm")
        device_registry = dr.async_get(self.hass)
        # Current code creates no controller device; simulate the v0.16.0 anchor.
        self.assertIsNone(next((d for d in device_registry.devices.values()
                                if (DOMAIN, entry.entry_id) in d.identifiers), None))
        legacy = device_registry.async_get_or_create(
            config_entry_id=entry.entry_id, **controller_device_info(entry),
            sw_version=integration_version())
        # A reload re-runs setup, which prunes the now-empty legacy controller device.
        await self.hass.config_entries.async_reload(entry.entry_id)
        await self.hass.async_block_till_done()
        self.assertIsNone(device_registry.async_get(legacy.id),
                          "empty legacy controller device was not pruned")

    async def test_projected_entities_carry_icons(self):
        from custom_components.uninus_water_control.binary_sensor import HighLevelAlarm, LowLevelAlarm
        from custom_components.uninus_water_control.button import ManualButton
        from custom_components.uninus_water_control.sensor import ManualStatus, RefillPreview, TankLevel
        entry = await self.setup_controller()
        # End to end: the projected level sensor carries its icon.
        sensor_platform = entry.runtime_data.settings.platforms["sensor"]
        level = next(e for e in sensor_platform.entities.values() if isinstance(e, TankLevel))
        self.assertEqual(level.icon, "mdi:waves")
        # Threshold projections carry their icon on a projected instance.
        zone = {"id": "z", "name": "Z", "tanks": []}
        preview = RefillPreview(entry, zone, {"id": "p", "name": "P", "level_sensor": "sensor.x",
                                              "thresholds": {"refill_lower_m": 0.5, "refill_upper_m": 1.5}})
        self.assertEqual(preview.icon, "mdi:eye")
        low = LowLevelAlarm(entry, zone, {"id": "l", "name": "L", "level_sensor": "sensor.x",
                                          "thresholds": {"alarm_lower_m": 0.3, "alarm_delay_seconds": 0}})
        self.assertEqual(low.icon, "mdi:arrow-down-bold")
        high = HighLevelAlarm(entry, zone, {"id": "h", "name": "H", "level_sensor": "sensor.x",
                                            "thresholds": {"high_alarm_upper_m": 1.8,
                                                          "high_alarm_delay_seconds": 0}})
        self.assertEqual(high.icon, "mdi:arrow-up-bold")
        # Role and action icons are assigned in __init__; mock the commissioned owner.
        owner = SimpleNamespace(entry=entry, labels_for=lambda tank_id: {"zone": "Z", "tank": "T"},
                                zone_for=lambda tank_id: None)

        def role(name):
            return SimpleNamespace(owner=owner, name=name, tank_id="tid", identity=lambda action: {})

        self.assertEqual(ManualStatus(role("refill")).icon, "mdi:water-pump")
        self.assertEqual(ManualStatus(role("alarm")).icon, "mdi:alarm-light")
        for action, icon in (("start", "mdi:play"), ("stop", "mdi:stop"), ("reset", "mdi:refresh")):
            self.assertEqual(ManualButton(role("refill"), action).icon, icon)

    async def test_diagnostics_are_json_safe_and_redact_the_enrollment_token(self):
        entry = await self.setup_controller()
        diagnostics = import_module("custom_components.uninus_water_control.diagnostics")
        result = await diagnostics.async_get_config_entry_diagnostics(self.hass, entry)
        json.dumps(result)  # must be serializable for the diagnostics download
        self.assertIn("automatic", result)
        self.assertIn("manual", result)
        self.assertNotIn(MARK, result["entry"]["settings"])
        # An enrolled entry carries a witness token; diagnostics must never expose it.
        token = uuid4().hex
        self.hass.config_entries.async_update_entry(
            entry, data=entry.data | {MARK: {"phase": "owned", "token": token}})
        enriched = await diagnostics.async_get_config_entry_diagnostics(self.hass, entry)
        dumped = json.dumps(enriched)
        self.assertNotIn(token, dumped)
        self.assertNotIn(MARK, enriched["entry"]["settings"])
        self.assertEqual(enriched["entry"]["enrollment_phase"], "owned")

    async def test_status_service_is_wired_and_returns_a_readonly_snapshot(self):
        entry = await self.setup_controller()
        component = import_module("custom_components.uninus_water_control")
        await component.async_setup(self.hass, {})
        # Component setup wires the read-only service with a mandatory response.
        self.assertIs(self.hass.services.supports_response(DOMAIN, "get_status"), SupportsResponse.ONLY)
        response = await self.hass.services.async_call(
            DOMAIN, "get_status", {}, blocking=True, return_response=True)
        self.assertEqual(response["version"], integration_version())
        self.assertEqual(response["entry_title"], entry.title)
        self.assertEqual(len(response["zones"]), 1)
        zone = response["zones"][0]
        source_zone = entry.data["zones"][0]
        self.assertEqual(zone["name"], source_zone["name"])
        self.assertEqual(zone["tanks"][0]["name"], source_zone["tanks"][0]["name"])
        self.assertIn("level_sensor", zone["tanks"][0])
        # Every tank appears in the automatic section; manual is a mapping (empty here).
        tank_ids = [tank["id"] for tank in response["automatic"]["tanks"]]
        self.assertIn(source_zone["tanks"][0]["id"], tank_ids)
        self.assertIsInstance(response["manual"], dict)
        # The snapshot is data only: it must not actuate the bound outputs.
        self.assertEqual(self.hass.states.get("switch.refill").state, "off")
        self.assertEqual(self.hass.states.get("switch.alarm").state, "off")
