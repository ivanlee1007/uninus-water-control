"""Per-tank cutoff commissioning through Core's native Options manager."""
from pathlib import Path
from unittest import IsolatedAsyncioTestCase

from homeassistant import loader
from homeassistant.config_entries import ConfigEntries
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er, frame

import test_native_topology_migration as migration
import test_native_water_control as native
from water_settings_ws import compare, settings_client


class NativeAutoCutoffTest(IsolatedAsyncioTestCase):
    asyncSetUp = native.NativeWaterControlTest.asyncSetUp
    set_depth = native.NativeWaterControlTest.set_depth
    setup_controller = native.NativeWaterControlTest.setup_controller
    option = native.NativeWaterControlTest.option
    submit = native.NativeWaterControlTest.submit
    saved = native.NativeWaterControlTest.saved
    register_depth = native.NativeWaterControlTest.register_depth
    _fresh = migration.TestNativeTopologyMigration._fresh

    def register_output(self, name):
        row = er.async_get(self.hass).async_get_or_create('switch', 'test_probe', name,
                                                        suggested_object_id=name)
        self.hass.states.async_set(row.entity_id, 'off')
        return row

    async def commission_form(self, entry, tank):
        select = await self.option(entry, 'auto_refill_cutoff')
        self.assertEqual(select['step_id'], 'select_target', select)
        form = await self.submit(select, tank_id=tank['id'])
        self.assertEqual(form['step_id'], 'confirm_auto_refill_cutoff', form)
        return form

    async def test_native_cutoff_commissions_two_tanks_without_native_manual_roles(self):
        main = self.register_depth('main', 'main_probe')
        second = self.register_depth('second', 'second_probe')
        first_output = self.register_output('first_output')
        second_output = self.register_output('second_output')
        entry = await self.setup_controller(level_sensor=main.entity_id, refill_switch=first_output.entity_id)
        zone, = entry.runtime_data.zones
        add = await self.submit(await self.option(entry, 'add_tank'), zone_id=zone['id'])
        await self.saved(add, tank_name='Backup', level_sensor=second.entity_id, refill_switch=second_output.entity_id)
        first, backup = entry.runtime_data.zones[0]['tanks']
        form = await self.commission_form(entry, first)
        self.assertEqual(form['description_placeholders']['output'], first_output.entity_id)
        rejected = await self.submit(form, confirm_device_cutoff=False)
        self.assertEqual(rejected['errors'], {'confirm_device_cutoff': 'cutoff_required'})
        self.assertTrue(entry.runtime_data.auto.snapshot(first['id'])['requires_cutoff'])
        await self.saved(rejected, confirm_device_cutoff=True)
        self.assertFalse(entry.runtime_data.auto.snapshot(first['id'])['requires_cutoff'])
        self.assertTrue(entry.runtime_data.auto.snapshot(backup['id'])['requires_cutoff'])
        await self.saved(await self.commission_form(entry, backup), confirm_device_cutoff=True)
        self.assertTrue(await self.hass.config_entries.async_reload(entry.entry_id))
        self.assertEqual(entry.runtime_data.roles, {})
        self.assertEqual([row['requires_cutoff'] for row in entry.runtime_data.auto.view()['tanks']], [False, False])

    async def test_native_rebinding_away_and_back_requires_recommissioning(self):
        probe = self.register_depth('probe', 'capable_probe')
        first = self.register_output('original')
        other = self.register_output('different')
        entry = await self.setup_controller(level_sensor=probe.entity_id, refill_switch=first.entity_id)
        tank, = entry.runtime_data.zones[0]['tanks']
        await self.saved(await self.commission_form(entry, tank), confirm_device_cutoff=True)
        for output, requires in [(first, False), (other, True), (first, True)]:
            edit = await self.submit(await self.option(entry, 'edit_tank'), tank_id=tank['id'])
            await self.saved(edit, tank_name='Renamed tank', level_sensor=probe.entity_id, refill_switch=output.entity_id)
            self.assertIs(entry.runtime_data.auto.snapshot(tank['id'])['requires_cutoff'], requires)

    async def test_registry_provenance_change_cannot_inherit_or_stale_confirm(self):
        probe = self.register_depth('probe', 'capable_probe')
        first = self.register_output('original')
        entry = await self.setup_controller(level_sensor=probe.entity_id, refill_switch=first.entity_id)
        tank, = entry.runtime_data.zones[0]['tanks']
        await self.saved(await self.commission_form(entry, tank), confirm_device_cutoff=True)
        registry = er.async_get(self.hass)
        renamed = registry.async_update_entity(first.entity_id, new_entity_id='switch.renamed')
        self.assertFalse(entry.runtime_data.auto.snapshot(tank['id'])['requires_cutoff'])
        opened = await self.commission_form(entry, tank)
        updated = registry.async_update_entity(renamed.entity_id, new_unique_id='new_origin')
        self.assertEqual(updated.id, first.id)
        self.assertTrue(entry.runtime_data.auto.snapshot(tank['id'])['requires_cutoff'])
        result = await self.submit(opened, confirm_device_cutoff=True)
        self.assertEqual((result['type'], result['reason']), (FlowResultType.ABORT, 'configuration_changed'))
        self.assertTrue(entry.runtime_data.auto.snapshot(tank['id'])['requires_cutoff'])

    async def test_one_acknowledgement_survives_real_auto_manual_auto_switches(self):
        probe = self.register_depth('probe', 'capable_probe')
        output = self.register_output('original')
        self.set_depth(probe.entity_id, '0.5', 'm')
        calls = []

        @callback
        def feedback(call):
            self.assertEqual(call.data['entity_id'], output.entity_id)
            calls.append(call.service)
            self.hass.states.async_set(output.entity_id, call.service.removeprefix('turn_'))

        for action in ('turn_on', 'turn_off'):
            self.hass.services.async_register('switch', action, feedback)
        entry = await self.setup_controller(level_sensor=probe.entity_id, refill_switch=output.entity_id)
        zone, = entry.runtime_data.zones
        tank, = zone['tanks']
        await self.saved(await self.commission_form(entry, tank), confirm_device_cutoff=True)
        scale = await self.submit(await self.option(entry, 'tank_parameters'), tank_id=tank['id'])
        await self.saved(scale, scale_enabled=True, scale_max_m=3)
        form = await self.submit(await self.option(entry, 'zone_parameters'), zone_id=zone['id'])
        await self.saved(form, refill_enabled=True, refill_lower_m=1, refill_upper_m=2)
        request, _ = await settings_client(self.hass, entry)
        for enabled, expected in [(True, 'turn_on'), (False, 'turn_off'), (True, 'turn_on'), (False, 'turn_off')]:
            response = await request('set', type=f'{native.DOMAIN}/auto/set', tank_id=tank['id'], enabled=enabled)
            self.assertTrue(response['success'], response)
            await self.hass.async_block_till_done()
            self.assertEqual(calls[-1], expected)
            self.assertFalse(entry.runtime_data.auto.snapshot(tank['id'])['requires_cutoff'])
        self.assertEqual(calls, ['turn_on', 'turn_off', 'turn_on', 'turn_off'])

    async def test_owned_native_cutoff_is_discarded_by_card_rebind(self):
        probe = self.register_depth('probe', 'capable_probe')
        output = self.register_output('original')
        replacement = self.register_output('replacement')
        entry = await self.setup_controller(level_sensor=probe.entity_id, refill_switch=output.entity_id)
        ready = await self.submit(await self.option(entry, 'enroll_topology'), confirm_device_cutoff=True)
        self.assertEqual(ready['type'], FlowResultType.CREATE_ENTRY, ready)
        root = Path(self.hass.config.config_dir)
        core = root / '.storage/core.config_entries'
        await migration.disk_row(core, entry.entry_id, lambda row: row['data'].get(migration.MARK, {}).get('phase') == 'requested')
        await self.hass.async_stop()
        await self._fresh(root, entry, 'prepare')  # Produce the owned image in a fresh Core process.

        self.hass = hass = HomeAssistant(str(root))
        self.addAsyncCleanup(hass.async_stop)
        frame.async_setup(hass)
        loader.async_setup(hass)
        hass.config_entries = bank = ConfigEntries(hass, {})
        await dr.async_load(hass)
        await er.async_load(hass)
        await bank.async_initialize()
        await hass.async_start()
        self.assertTrue(await bank.async_setup(entry.entry_id))
        entry = bank.async_get_entry(entry.entry_id)
        prior_options = entry.options
        tank, = entry.runtime_data.zones[0]['tanks']
        await self.saved(await self.commission_form(entry, tank), confirm_device_cutoff=True)
        self.assertIs(entry.options, prior_options)
        self.assertFalse(entry.runtime_data.auto.snapshot(tank['id'])['requires_cutoff'])
        request, _ = await settings_client(hass, entry)
        for row in (replacement, output):
            fresh = await request('get', type=f'{native.DOMAIN}/topology_get')
            self.assertTrue(fresh['success'], fresh)
            zones = fresh['result']['zones']
            zones[0]['tanks'][0].pop('protected')  # Response-only metadata.
            zones[0]['tanks'][0]['refill_switch'] = {'entity_id': row.entity_id, 'registry_id': row.id}
            result = await request('save', type=f'{native.DOMAIN}/topology_save', **compare(fresh['result']),
                                   zones=zones, remove={'zones': [], 'tanks': []}, changes={})
            self.assertTrue(result['success'], result)
            self.assertTrue(entry.runtime_data.auto.snapshot(tank['id'])['requires_cutoff'])
