"""Zone-entry tank arming accepts the subentry ULID end to end.

Regression for the v0.17.3 fix: ``auto/set`` used to validate ``tank_id``
against the bare 32-hex ``IDENT`` pattern and rejected every zone-entry tank
(id = subentry ULID) with ``invalid_format``. This test arms a zone tank
through the real WS transport with a ULID-shaped subentry id, drives the
hysteresis through a non-virtual synthetic switch (template platforms are
deliberately rejected as auto outputs), and disarms again.
"""
import asyncio
import unittest

from homeassistant.config_entries import ConfigEntryState, ConfigSubentry
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

import test_native_water_control as native
from water_settings_ws import settings_client
from custom_components.uninus_water_control.inventory import DOMAIN, SUBENTRY_TYPE_TANK, ZONE_ENTRY_MODEL

ULID = "01M9FHCFDA3Y26NRXJHQDQCQ0P"  # Crockford base32, the shape of a real subentry id


class ZoneAutoUlidTest(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = native.NativeWaterControlTest.asyncSetUp
    set_depth = native.NativeWaterControlTest.set_depth
    register_depth = native.NativeWaterControlTest.register_depth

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

    def add_ulid_tank(self, entry, name, level_sensor, switch_entity, switch_row, **data):
        registry = er.async_get(self.hass)
        source = registry.async_get(level_sensor)
        payload = {
            "name": name,
            "level_sensor": level_sensor,
            "level_sensor_registry_id": source.id if source else None,
            "refill_switch": switch_entity,
            "refill_switch_registry_id": switch_row.id,
            "scale_max_m": 2.5,
        }
        payload.update(data)
        self.hass.config_entries.async_add_subentry(entry, ConfigSubentry(
            subentry_id=ULID, subentry_type=SUBENTRY_TYPE_TANK, title=name, data=payload,
            unique_id=ULID))
        return ULID

    async def settle(self):
        await self.hass.async_block_till_done()
        await self.hass.async_block_till_done()

    async def auto_request(self, entry, **fields):
        request, _ = await settings_client(self.hass, entry, prefix="")
        return await request("auto/set", **fields)

    async def wait_state(self, entity_id, want, timeout=10.0):
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            row = self.hass.states.get(entity_id)
            if row is not None and row.state == want:
                return True
            await self.settle()
            await asyncio.sleep(0.05)
        return False

    async def test_zone_tank_arms_by_ulid_drives_hysteresis_and_disarms(self):
        entry = await self.setup_zone()
        source = self.register_depth("ulid-a", object_id="ulid_a")
        registry = er.async_get(self.hass)
        switch_row = registry.async_get_or_create(
            "switch", "p4_synthetic", "ulid_refill", suggested_object_id="ulid_refill")
        self.hass.states.async_set(switch_row.entity_id, "off")

        @callback
        def confirm(call):
            self.hass.states.async_set(call.data["entity_id"], call.service.removeprefix("turn_"))

        for service in ("turn_on", "turn_off"):
            self.hass.services.async_register("switch", service, confirm)

        self.add_ulid_tank(entry, "Tank A", source.entity_id, switch_row.entity_id, switch_row)
        await self.settle()

        # Zone refill policy [0.5, 1.5]; the band rule needs the tank scale (2.5).
        manager = self.hass.config_entries.options
        menu = await manager.async_init(entry.entry_id)
        form = await manager.async_configure(menu["flow_id"], {"next_step_id": "zone_parameters"})
        self.assertEqual(form["type"], FlowResultType.FORM, form)
        saved = await manager.async_configure(form["flow_id"], {
            "refill_enabled": True, "refill_lower_m": 0.5, "refill_upper_m": 1.5,
            "refill_delay_seconds": 0})
        self.assertEqual(saved["type"], FlowResultType.CREATE_ENTRY, saved)

        # Below the lower bound before arming: the lease must demand a refill.
        self.set_depth(source.entity_id, "0.4", "m")
        await self.settle()

        armed = await self.auto_request(entry, tank_id=ULID, enabled=True, cutoff_confirmed=True)
        self.assertTrue(armed["success"], armed)
        row = next(t for t in armed["result"]["tanks"] if t["id"] == ULID)
        self.assertIs(row["enabled"], True)
        self.assertTrue(await self.wait_state(switch_row.entity_id, "on"),
                        "refill output never turned on after arming")

        # Above the upper bound: hysteresis releases the demand.
        self.set_depth(source.entity_id, "1.6", "m")
        self.assertTrue(await self.wait_state(switch_row.entity_id, "off"),
                        "refill output never turned off above the upper bound")

        disarmed = await self.auto_request(entry, tank_id=ULID, enabled=False)
        self.assertTrue(disarmed["success"], disarmed)
        row = next(t for t in disarmed["result"]["tanks"] if t["id"] == ULID)
        self.assertIs(row["enabled"], False)

    async def test_schema_still_rejects_non_identifier_tank_ids(self):
        entry = await self.setup_zone()
        rejected = await self.auto_request(entry, tank_id="nope", enabled=True)
        self.assertFalse(rejected["success"], rejected)
        self.assertEqual(rejected["error"]["code"], "invalid_format", rejected)


if __name__ == "__main__":
    unittest.main()