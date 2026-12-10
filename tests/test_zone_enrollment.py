"""Phase 5: zone entries stay enrollment-free by construction and by guard.

Enrollment (MARK/witness) is the CAS ownership handoff for legacy farm
entries. A zone entry is natively owned by HA's entry system: its inventory
is subentries and its settings are Options, so there is no private store to
enroll. The enrollment steps must refuse a zone entry even if a future menu
change made them reachable — request_enrollment would stamp MARK into the
entry data, and the enrollment block would then fence the Options flow
behind the required restart.
"""

import unittest

from homeassistant.config_entries import ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType

import test_native_water_control as native
from custom_components.uninus_water_control.config_flow import WaterControlOptionsFlow
from custom_components.uninus_water_control.inventory import DOMAIN, ZONE_ENTRY_MODEL
from custom_components.uninus_water_control.topology_lifecycle import MARK


class ZoneEnrollmentTest(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = native.NativeWaterControlTest.asyncSetUp
    set_depth = native.NativeWaterControlTest.set_depth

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

    async def options_flow(self, entry):
        flow = WaterControlOptionsFlow()
        flow.hass = self.hass
        flow.handler = entry.entry_id
        flow.context = {"source": "options"}
        menu = await flow.async_step_init()
        self.assertEqual(menu["type"], FlowResultType.MENU, menu)
        self.assertEqual(menu["menu_options"], ["zone_parameters", "manage_alarm_groups"], menu)
        return flow

    async def test_enrollment_steps_refuse_zone_entries(self):
        entry = await self.setup_zone()
        flow = await self.options_flow(entry)
        armed = await flow.async_step_enroll_topology({"confirm_device_cutoff": True})
        self.assertEqual(armed["type"], FlowResultType.ABORT, armed)
        self.assertEqual(armed["reason"], "invalid_target")
        status = await flow.async_step_topology_status()
        self.assertEqual(status["type"], FlowResultType.ABORT, status)
        self.assertEqual(status["reason"], "invalid_target")
        # No witness stamp survives: the entry stays natively owned and its
        # Options flow is never fenced behind an enrollment restart.
        self.assertNotIn(MARK, entry.data)
        menu = await flow.async_step_init()
        self.assertEqual(menu["menu_options"], ["zone_parameters", "manage_alarm_groups"], menu)


if __name__ == "__main__":
    unittest.main()