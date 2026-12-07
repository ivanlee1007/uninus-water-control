"""Per-tank cutoff commissioning through Core's native Options manager."""
import asyncio
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from homeassistant import loader
from homeassistant.config_entries import ConfigEntries, ConfigEntryState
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

    async def _cutoff_settings_fixture(self):
        refill = self.register_output('cutoff_shared_refill')
        alarm = self.register_output('cutoff_shared_alarm')
        entry = await self.setup_controller(refill_switch=refill.entity_id, alarm_switch=alarm.entity_id)
        zone, = entry.runtime_data.zones
        tank, = zone['tanks']
        request, _ = await settings_client(self.hass, entry)
        initial = await request('get')
        self.assertTrue(initial['success'], initial)
        settings = await request('save', **compare(initial['result']), changes={
            'zones': [{'id': zone['id'], 'refill': [0.5, 1.9], 'alarm': [0.4, 1]}],
            'tanks': [{'id': tank['id'], 'scale_max_m': 2}],
        })
        self.assertTrue(settings['success'], settings)
        for enabled in (False, True):
            policy = await self.submit(await self.option(entry, 'tank_auto_policy'), tank_id=tank['id'])
            await self.saved(policy, auto_refill_enabled=enabled, auto_alarm_enabled=enabled)
        self.assertTrue(entry.runtime_data.auto.snapshot(tank['id'])['requires_cutoff'])
        calls = []

        @callback
        def record(call):
            calls.append((call.service, call.data['entity_id']))

        for service in ('turn_on', 'turn_off'):
            self.hass.services.async_register('switch', service, record)
        return entry, tank, refill, alarm, request, settings['result'], calls

    async def _confirm_with_settings_request_in_flight(self, entry, tank, request, owner, method):
        entered, release, submitted = asyncio.Event(), asyncio.Event(), asyncio.Event()
        original = getattr(owner, method)

        async def held(*args):
            entered.set()
            await asyncio.wait_for(release.wait(), 4)
            return await original(*args)

        async def confirm(form):
            submitted.set()
            return await self.submit(form, confirm_device_cutoff=True)

        settings = entry.runtime_data.settings
        options = entry.options
        with patch.object(owner, method, held):
            contender = asyncio.create_task(request)
            pending = None
            try:
                await asyncio.wait_for(entered.wait(), 4)
                self.assertTrue(settings.lock.locked())
                form = await self.commission_form(entry, tank)
                pending = asyncio.create_task(confirm(form))
                await asyncio.wait_for(submitted.wait(), 4)
                deferred = not pending.done()
                self.assertIs(entry.options, options)
            finally:
                release.set()
                results = await asyncio.wait_for(asyncio.gather(
                    contender, *([pending] if pending is not None else []), return_exceptions=True,
                ), 5)
            reply, result = results
            self.assertTrue(reply['success'], reply)
        await self.hass.async_block_till_done()
        return result, deferred

    async def test_cutoff_confirmation_waits_for_native_automatic_readback(self):
        entry, tank, refill, alarm, request, before, calls = await self._cutoff_settings_fixture()
        owner = entry.runtime_data
        settings_path = Path(owner.settings.store.path)
        original = settings_path.read_bytes()
        result, deferred = await self._confirm_with_settings_request_in_flight(
            entry, tank, request('get', type=f'{native.DOMAIN}/auto/get'), owner.auto, '_read',
        )
        self.assertEqual(result['type'], FlowResultType.CREATE_ENTRY, result)
        self.assertTrue(deferred)
        self.assertIsNot(entry.runtime_data, owner)  # Native Options applied and reloaded the entry.
        self.assertEqual(entry.options['zones'][0]['tanks'][0]['auto_refill_cutoff'],
                         [refill.id, 'switch', refill.platform, refill.config_entry_id, refill.device_id, refill.unique_id])
        self.assertFalse(entry.runtime_data.auto.snapshot(tank['id'])['requires_cutoff'])
        after = await request('get')
        self.assertTrue(after['success'], after)
        self.assertEqual(after['result']['zones'], before['zones'])
        self.assertEqual(settings_path.read_bytes(), original)
        self.assertEqual(calls, [])
        self.assertTrue(all(self.hass.states.get(row.entity_id).state == 'off' for row in (refill, alarm)))

    async def test_cutoff_confirmation_rejects_settings_generation_changed_while_queued(self):
        entry, tank, _, _, request, before, calls = await self._cutoff_settings_fixture()
        settings = entry.runtime_data.settings
        options, generation = entry.options, settings.generation
        result, deferred = await self._confirm_with_settings_request_in_flight(
            entry, tank, request('save', **compare(before), changes={'tanks': [{'id': tank['id'], 'scale_max_m': 3}]}),
            settings.store, 'async_save',
        )
        self.assertEqual((result['type'], result['reason']), (FlowResultType.ABORT, 'configuration_changed'))
        self.assertTrue(deferred)
        self.assertNotEqual(settings.generation, generation)
        self.assertIs(entry.options, options)
        self.assertNotIn('auto_refill_cutoff', settings.zones[0]['tanks'][0])
        after = await request('get')
        self.assertTrue(after['success'], after)
        self.assertEqual(after['result']['zones'][0]['tanks'][0]['scale_max_m'], 3)
        self.assertTrue(entry.runtime_data.auto.snapshot(tank['id'])['requires_cutoff'])
        self.assertEqual(calls, [])

    async def test_native_cutoff_grants_default_manual_refill_to_two_tanks(self):
        main = self.register_depth('main', 'main_probe')
        second = self.register_depth('second', 'second_probe')
        for probe in (main, second):
            self.set_depth(probe.entity_id, '1.2', 'm')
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
        self.assertEqual(set(entry.runtime_data.roles), {(first['id'], 'refill'), (backup['id'], 'refill')})
        self.assertTrue(all(role.can_start() for role in entry.runtime_data.roles.values()))
        self.assertEqual([row['requires_cutoff'] for row in entry.runtime_data.auto.view()['tanks']], [False, False])

    async def test_cutoff_save_cannot_reload_a_peer_with_selected_automatic_output(self):
        first = self.register_depth('selected_depth', 'selected_depth')
        peer = self.register_depth('manual_peer_depth', 'manual_peer_depth')
        automatic = self.register_output('selected_alarm')
        manual = self.register_output('manual_peer_refill')
        self.set_depth(first.entity_id, '1.2', 'm')
        self.set_depth(peer.entity_id, '1.2', 'm')
        entry = await self.setup_controller(level_sensor=first.entity_id, alarm_switch=automatic.entity_id)
        zone, = entry.runtime_data.zones
        selected, = zone['tanks']
        add = await self.submit(await self.option(entry, 'add_tank'), zone_id=zone['id'])
        await self.saved(add, tank_name='Manual peer', level_sensor=peer.entity_id, refill_switch=manual.entity_id)
        _, target = entry.runtime_data.zones[0]['tanks']
        await self.saved(await self.submit(await self.option(entry, 'zone_parameters'), zone_id=zone['id']),
                         alarm_lower_m=1, low_alarm_enabled=True)
        request, _ = await settings_client(self.hass, entry)
        calls = []

        @callback
        def feedback(call):
            calls.append((call.service, call.data['entity_id']))
            self.hass.states.async_set(call.data['entity_id'], call.service.removeprefix('turn_'))

        for action in ('turn_on', 'turn_off'):
            self.hass.services.async_register('switch', action, feedback)
        auto = f'{native.DOMAIN}/auto/set'
        reply = await request('set', type=auto, tank_id=selected['id'], enabled=True)
        self.assertTrue(reply['success'], reply)
        await self.hass.async_block_till_done()
        self.assertEqual(calls, [])  # A selected but idle output can still resume after reload.
        owner, before = entry.runtime_data, entry.options
        result = await self.submit(await self.commission_form(entry, target), confirm_device_cutoff=True)
        self.assertEqual((result['type'], result.get('reason')), (FlowResultType.ABORT, 'auto_enabled'), result)
        self.assertIs(entry.runtime_data, owner)
        self.assertIs(entry.options, before)
        self.assertEqual(calls, [])

        rename = await self.submit(await self.option(entry, 'edit_zone'), zone_id=zone['id'])
        result = await self.submit(rename, zone_name='Renamed while Auto selected')
        self.assertEqual((result['type'], result.get('reason')), (FlowResultType.ABORT, 'auto_enabled'), result)
        self.assertIs(entry.options, before)
        self.assertIs(entry.runtime_data, owner)
        self.assertEqual(calls, [])

        reply = await request('set', type=auto, tank_id=selected['id'], enabled=False)
        self.assertTrue(reply['success'], reply)
        await self.saved(await self.commission_form(entry, target), confirm_device_cutoff=True)
        role = entry.runtime_data.roles[(target['id'], 'refill')]
        self.assertTrue(role.can_start())
        self.assertNotIn(('turn_on', automatic.entity_id), calls)
        self.assertNotIn(('turn_on', manual.entity_id), calls)

    async def test_tank_output_policy_saved_reopened_and_projected(self):
        probe = self.register_depth('policy', 'policy_depth')
        refill = self.register_output('policy_refill')
        alarm = self.register_output('policy_alarm')
        entry = await self.setup_controller(level_sensor=probe.entity_id, refill_switch=refill.entity_id,
                                            alarm_switch=alarm.entity_id)
        tank, = entry.runtime_data.zones[0]['tanks']
        sensor = er.async_get(self.hass).async_get_entity_id('sensor', native.DOMAIN, tank['id'])
        for refill_enabled, alarm_enabled in [(True, True), (False, True), (True, False), (False, False)]:
            menu = await self.hass.config_entries.options.async_init(entry.entry_id)
            self.assertIn('automation', menu['menu_options'])
            category = await self.submit(menu, next_step_id='automation')
            self.assertIn('tank_auto_policy', category['menu_options'])
            select = await self.submit(category, next_step_id='tank_auto_policy')
            form = await self.submit(select, tank_id=tank['id'])
            wanted = dict(auto_refill_enabled=refill_enabled, auto_alarm_enabled=alarm_enabled)
            await self.saved(form, **wanted)
            self.assertTrue(await self.hass.config_entries.async_reload(entry.entry_id))
            reopened = await self.submit(await self.option(entry, 'tank_auto_policy'), tank_id=tank['id'])
            for key, value in wanted.items():
                field = next(k for k in reopened['data_schema'].schema if k == key)
                self.assertIs(field.default(), value)
                self.assertIs(self.hass.states.get(sensor).attributes['uninus_water_' + key], value)
            self.hass.config_entries.options.async_abort(reopened['flow_id'])
            self.assertEqual(entry.runtime_data.roles, {})

    async def test_policy_form_cannot_return_from_retired_owner_after_readback(self):
        probe = self.register_depth('retirement', 'retirement_depth')
        entry = await self.setup_controller(level_sensor=probe.entity_id)
        tank, = entry.runtime_data.zones[0]['tanks']
        auto = entry.runtime_data.auto
        select = await self.option(entry, 'tank_auto_policy')
        entered, release = asyncio.Event(), asyncio.Event()
        original = auto.async_verify_mode

        async def held_readback():
            valid = await original()
            entered.set()
            await release.wait()
            return valid

        with patch.object(auto, 'async_verify_mode', side_effect=held_readback):
            pending = asyncio.create_task(self.submit(select, tank_id=tank['id']))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                self.assertTrue(await self.hass.config_entries.async_unload(entry.entry_id))
                self.assertFalse(hasattr(entry, 'runtime_data'))
            finally:
                release.set()
                result = await pending
        self.assertEqual(result['type'], FlowResultType.ABORT, result)
        self.assertEqual(result['reason'], 'entry_not_loaded')
        self.assertIsNone(await auto._read())

    async def test_stale_native_policy_form_cannot_overwrite_same_tank(self):
        probe = self.register_depth('compare', 'compare_depth')
        refill = self.register_output('compare_refill')
        alarm = self.register_output('compare_alarm')
        entry = await self.setup_controller(level_sensor=probe.entity_id, refill_switch=refill.entity_id,
                                            alarm_switch=alarm.entity_id)
        tank, = entry.runtime_data.zones[0]['tanks']
        auto = entry.runtime_data.auto
        first = await self.submit(await self.option(entry, 'tank_auto_policy'), tank_id=tank['id'])
        stale = await self.submit(await self.option(entry, 'tank_auto_policy'), tank_id=tank['id'])
        await self.saved(first, auto_refill_enabled=False, auto_alarm_enabled=True)
        persisted = Path(auto.store.path).read_bytes()
        result = await self.submit(stale, auto_refill_enabled=True, auto_alarm_enabled=False)
        self.assertEqual(result['type'], FlowResultType.ABORT, result)
        self.assertEqual(result['reason'], 'configuration_changed')
        self.assertEqual(Path(auto.store.path).read_bytes(), persisted)
        self.assertEqual(auto.policy(tank['id']), {'refill': False, 'alarm': True})

    async def test_native_reload_joins_admitted_policy_write_without_rearming_revoked_alarm(self):
        probe = self.register_depth('reload_join', 'reload_join_depth')
        alarm = self.register_output('reload_join_alarm')
        self.set_depth(probe.entity_id, '0.4', 'm')
        calls = []

        @callback
        def feedback(call):
            calls.append((call.data['entity_id'], call.service))
            self.hass.states.async_set(call.data['entity_id'], call.service.removeprefix('turn_'))

        for action in ('turn_on', 'turn_off'):
            self.hass.services.async_register('switch', action, feedback)
        entry = await self.setup_controller(level_sensor=probe.entity_id, alarm_switch=alarm.entity_id)
        zone, = entry.runtime_data.zones
        tank, = zone['tanks']
        await self.saved(await self.submit(await self.option(entry, 'zone_parameters'), zone_id=zone['id']),
                         alarm_lower_m=1, low_alarm_enabled=True)
        request, _ = await settings_client(self.hass, entry)
        reply = await request('set', type=f'{native.DOMAIN}/auto/set', tank_id=tank['id'], enabled=True)
        self.assertTrue(reply['success'], reply)
        await self.hass.async_block_till_done()
        self.assertEqual(calls, [(alarm.entity_id, 'turn_on')])

        auto = entry.runtime_data.auto
        form = await self.submit(await self.option(entry, 'tank_auto_policy'), tank_id=tank['id'])
        previous = Path(auto.store.path).read_bytes()
        entered, release = asyncio.Event(), asyncio.Event()
        original = auto.store.async_save

        async def held_save(data):
            entered.set()
            await release.wait()
            await original(data)

        reload_task = None
        with patch.object(auto.store, 'async_save', side_effect=held_save):
            pending = asyncio.create_task(self.submit(form, auto_refill_enabled=False, auto_alarm_enabled=False))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                self.assertEqual(calls, [(alarm.entity_id, 'turn_on'), (alarm.entity_id, 'turn_off')])
                self.assertEqual(Path(auto.store.path).read_bytes(), previous)
                reload_task = asyncio.create_task(self.hass.config_entries.async_reload(entry.entry_id))
                async with asyncio.timeout(2):
                    while entry.state is not ConfigEntryState.UNLOAD_IN_PROGRESS:
                        await asyncio.sleep(.005)
                self.assertFalse(reload_task.done())
            finally:
                release.set()
                result = await asyncio.wait_for(pending, 10)
                if reload_task is not None:
                    self.assertTrue(await asyncio.wait_for(reload_task, 10))
        self.assertEqual(result['type'], FlowResultType.ABORT, result)
        self.assertEqual(result['reason'], 'entry_not_loaded')
        loaded = entry.runtime_data.auto
        self.assertIsNot(loaded, auto)
        # LOADED precedes this integration's tracked startup dirty-marker write.
        # Inspect durable bytes only after that native worker has drained.
        await self.hass.async_block_till_done()
        self.assertEqual((await loaded._read())['policies'][tank['id']], {'refill': False, 'alarm': False})
        self.assertTrue(loaded.snapshot(tank['id'])['enabled'])
        self.assertEqual(calls, [(alarm.entity_id, 'turn_on'), (alarm.entity_id, 'turn_off')])

    async def test_native_alarm_only_without_refill_hardware_and_no_hot_widening(self):
        probe = self.register_depth('alarm_only', 'alarm_only_depth')
        self.set_depth(probe.entity_id, '0.4', 'm')
        alarm = self.register_output('alarm_only')
        calls = []

        @callback
        def feedback(call):
            calls.append((call.data['entity_id'], call.service))
            self.hass.states.async_set(call.data['entity_id'], call.service.removeprefix('turn_'))

        for action in ('turn_on', 'turn_off'):
            self.hass.services.async_register('switch', action, feedback)
        entry = await self.setup_controller(level_sensor=probe.entity_id, alarm_switch=alarm.entity_id)
        zone, = entry.runtime_data.zones
        tank, = zone['tanks']
        await self.saved(await self.submit(await self.option(entry, 'zone_parameters'), zone_id=zone['id']),
                         alarm_lower_m=1, low_alarm_enabled=True)
        async def policy_form():
            return await self.submit(await self.option(entry, 'tank_auto_policy'), tank_id=tank['id'])

        await self.saved(await policy_form(), auto_refill_enabled=False, auto_alarm_enabled=True)
        request, _ = await settings_client(self.hass, entry)
        reply = await request('set', type=f'{native.DOMAIN}/auto/set', tank_id=tank['id'], enabled=True)
        self.assertTrue(reply['success'], reply)
        await self.hass.async_block_till_done()
        self.assertEqual(calls, [(alarm.entity_id, 'turn_on')])
        auto = entry.runtime_data.auto
        persisted = Path(auto.store.path).read_bytes()
        result = await self.submit(await policy_form(), auto_refill_enabled=True, auto_alarm_enabled=True)
        self.assertEqual(result['type'], FlowResultType.ABORT, result)
        self.assertEqual(result['reason'], 'auto_policy_manual_required')
        self.assertEqual(Path(auto.store.path).read_bytes(), persisted)
        self.assertEqual(calls, [(alarm.entity_id, 'turn_on')])
        await self.saved(await policy_form(), auto_refill_enabled=False, auto_alarm_enabled=False)
        self.assertEqual(calls, [(alarm.entity_id, 'turn_on'), (alarm.entity_id, 'turn_off')])
        self.assertTrue(await self.hass.config_entries.async_reload(entry.entry_id))
        await self.hass.async_block_till_done()
        self.assertEqual(calls, [(alarm.entity_id, 'turn_on'), (alarm.entity_id, 'turn_off')])
        self.assertTrue(entry.runtime_data.auto.snapshot(tank['id'])['enabled'])
        self.assertEqual(entry.runtime_data.auto.policy(tank['id']), {'refill': False, 'alarm': False})

    async def test_native_policy_and_master_off_join_exact_retired_output(self):
        probe = self.register_depth('closure_main', 'closure_main_depth')
        sibling_probe = self.register_depth('closure_peer', 'closure_peer_depth')
        refill = self.register_output('closure_refill')
        alarm = self.register_output('closure_alarm')
        sibling = self.register_output('closure_sibling')
        self.set_depth(probe.entity_id, '0.4', 'm')
        self.set_depth(sibling_probe.entity_id, '0.4', 'm')
        calls = []
        hold_refill = False
        off_entered, off_release = asyncio.Event(), asyncio.Event()

        async def feedback(call):
            entity = call.data['entity_id']
            value = call.service.removeprefix('turn_')
            calls.append((entity, value))
            if entity == refill.entity_id and value == 'off' and hold_refill:
                off_entered.set()
                await off_release.wait()
            self.hass.states.async_set(entity, value)

        for action in ('turn_on', 'turn_off'):
            self.hass.services.async_register('switch', action, feedback)
        entry = await self.setup_controller(level_sensor=probe.entity_id, refill_switch=refill.entity_id,
                                            alarm_switch=alarm.entity_id)
        zone, = entry.runtime_data.zones
        add = await self.submit(await self.option(entry, 'add_tank'), zone_id=zone['id'])
        await self.saved(add, tank_name='Sibling', level_sensor=sibling_probe.entity_id, alarm_switch=sibling.entity_id)
        tank, peer = entry.runtime_data.zones[0]['tanks']
        for target in (tank, peer):
            await self.saved(await self.submit(await self.option(entry, 'tank_parameters'), tank_id=target['id']),
                             scale_enabled=True, scale_max_m=3)
        await self.saved(await self.submit(await self.option(entry, 'zone_parameters'), zone_id=zone['id']),
                         refill_enabled=True, refill_lower_m=1, refill_upper_m=2,
                         alarm_lower_m=1, low_alarm_enabled=True)
        request, _ = await settings_client(self.hass, entry)

        async def mode(target, enabled, **extras):
            return await request('set', type=f'{native.DOMAIN}/auto/set', tank_id=target['id'], enabled=enabled, **extras)

        for target, proof in ((tank, True), (peer, False)):
            reply = await mode(target, True, cutoff_confirmed=proof)
            self.assertTrue(reply['success'], reply)
        await self.hass.async_block_till_done()
        self.assertCountEqual(calls, [(row.entity_id, 'on') for row in (refill, alarm, sibling)])
        begin = len(calls)
        auto = entry.runtime_data.auto
        original = auto.store.async_save
        replaced, return_save = asyncio.Event(), asyncio.Event()

        async def post_replace(data):
            await original(data)
            replaced.set()
            await return_save.wait()
            raise OSError('synthetic post-replace provider failure')

        async def policy_form():
            return await self.submit(await self.option(entry, 'tank_auto_policy'), tank_id=tank['id'])

        form = await policy_form()
        try:
            with patch.object(auto.store, 'async_save', side_effect=post_replace) as write:
                pending = asyncio.create_task(self.submit(form, auto_refill_enabled=False, auto_alarm_enabled=True))
                try:
                    await asyncio.wait_for(replaced.wait(), 2)
                    self.assertEqual(calls[begin:], [(refill.entity_id, 'off')])
                    hold_refill = True
                    self.hass.states.async_set(refill.entity_id, 'unavailable')
                    await asyncio.wait_for(off_entered.wait(), 2)
                finally:
                    return_save.set()
                    result = await asyncio.wait_for(pending, 5)
                self.assertEqual(result['reason'], 'auto_off_unconfirmed', result)
                self.assertEqual(write.call_count, 1)
            persisted = Path(auto.store.path).read_bytes()
            after = len(calls)
            self.assertEqual(auto.policy(tank['id']), {'refill': False, 'alarm': True})
            self.assertEqual(auto.snapshot(tank['id'])['refill_status'], 'off_unconfirmed')
            with patch('custom_components.uninus_water_control.auto.CLOSE_SECONDS', .05):
                duplicate = await self.submit(await policy_form(), auto_refill_enabled=False, auto_alarm_enabled=True)
                self.assertEqual(duplicate['reason'], 'auto_off_unconfirmed', duplicate)
                duplicate_on = await mode(tank, True, cutoff_confirmed=True)
                self.assertEqual(duplicate_on['error']['code'], 'auto_off_unconfirmed')
                self.assertEqual(calls[after:], [])
                self.assertEqual(self.hass.states.get(alarm.entity_id).state, 'on')
                for _ in range(2):
                    off = await mode(tank, False)
                    self.assertEqual(off['error']['code'], 'auto_off_unconfirmed')
            self.assertEqual(calls[after:], [(alarm.entity_id, 'off')])
            self.assertEqual(Path(auto.store.path).read_bytes(), persisted)
            self.assertEqual(self.hass.states.get(sibling.entity_id).state, 'on')
        finally:
            hold_refill = False
            off_release.set()

        await self.hass.async_block_till_done()
        off = await mode(tank, False)
        self.assertTrue(off['success'], off)
        final = await auto._read()
        self.assertNotIn(tank['id'], final['tanks'])
        self.assertEqual(final['closures'][refill.id]['tank'], tank['id'])
        self.assertEqual(final['closures'][alarm.id]['row'][0], alarm.id)
        self.assertTrue((await mode(tank, False))['success'])
        self.assertEqual(await auto._read(), final)
        self.assertEqual(self.hass.states.get(sibling.entity_id).state, 'on')

        # A normal Core reload must rebuild OFF-only ownership from the very
        # same disk, even when the original equipment no longer reports OFF.
        self.hass.states.async_set(refill.entity_id, 'on')
        before_reload = len(calls)
        self.assertTrue(await self.hass.config_entries.async_reload(entry.entry_id))
        await self.hass.async_block_till_done()
        self.assertEqual([item for item in calls[before_reload:] if item[0] in (refill.entity_id, alarm.entity_id)],
                         [(refill.entity_id, 'off')])
        self.assertEqual(entry.runtime_data.auto.policy(tank['id']), {'refill': False, 'alarm': True})
        self.assertFalse(entry.runtime_data.auto.snapshot(tank['id'])['enabled'])
        self.assertEqual(self.hass.states.get(sibling.entity_id).state, 'on')

    async def test_native_policy_widening_waits_for_confirmed_manual_after_master_off(self):
        probe = self.register_depth('manual_first', 'manual_first_depth')
        refill = self.register_output('manual_first_refill')
        alarm = self.register_output('manual_first_alarm')
        self.set_depth(probe.entity_id, '0.4', 'm')
        calls = []
        off_entered, off_release = asyncio.Event(), asyncio.Event()
        lose_feedback = False

        async def feedback(call):
            entity = call.data['entity_id']
            value = call.service.removeprefix('turn_')
            calls.append((entity, value))
            if lose_feedback and entity == alarm.entity_id and value == 'off':
                off_entered.set()
                await off_release.wait()
            self.hass.states.async_set(entity, value)

        for action in ('turn_on', 'turn_off'):
            self.hass.services.async_register('switch', action, feedback)
        entry = await self.setup_controller(level_sensor=probe.entity_id, refill_switch=refill.entity_id,
                                            alarm_switch=alarm.entity_id)
        zone, = entry.runtime_data.zones
        tank, = zone['tanks']
        ident = tank['id']
        auto = entry.runtime_data.auto
        await self.saved(await self.submit(await self.option(entry, 'zone_parameters'), zone_id=zone['id']),
                         alarm_lower_m=1, low_alarm_enabled=True)

        async def policy_form():
            form = await self.submit(await self.option(entry, 'tank_auto_policy'), tank_id=ident)
            self.assertEqual(form['step_id'], 'save_auto_policy', form)
            return form

        await self.saved(await policy_form(), auto_refill_enabled=False, auto_alarm_enabled=True)
        request, _ = await settings_client(self.hass, entry)

        async def mode(enabled):
            return await request('set', type=f'{native.DOMAIN}/auto/set', tank_id=ident, enabled=enabled)

        on = await mode(True)
        self.assertTrue(on['success'], on)
        await self.hass.async_block_till_done()
        self.assertEqual(calls, [(alarm.entity_id, 'on')])
        _, _, alarm_row = (await auto._read())['tanks'][ident]['rows']
        original = auto.store.async_save

        async def lose_off_after_replace(data):
            nonlocal lose_feedback
            await original(data)
            self.assertNotIn(ident, data['tanks'])
            lose_feedback = True
            self.hass.states.async_set(alarm.entity_id, 'unavailable')

        try:
            with patch.object(auto.store, 'async_save', side_effect=lose_off_after_replace):
                off = await mode(False)
            self.assertEqual(off['error']['code'], 'auto_off_unconfirmed', off)
            await asyncio.wait_for(off_entered.wait(), 2)
            before = await auto._read()
            before_bytes = Path(auto.store.path).read_bytes()
            closure = {'tank': ident, 'role': 'alarm', 'row': alarm_row}
            self.assertNotIn(ident, before['tanks'])
            self.assertEqual(before['closures'], {alarm.id: closure})
            self.assertFalse(auto.snapshot(ident)['enabled'])
            self.assertFalse(auto.snapshot(ident)['mode_confirmed'])
            self.assertEqual(auto.snapshot(ident)['alarm_status'], 'off_unconfirmed')
            expected_calls = [(alarm.entity_id, 'on'), (alarm.entity_id, 'off'), (alarm.entity_id, 'off')]
            self.assertEqual(calls, expected_calls)

            result = await self.submit(await policy_form(), auto_refill_enabled=True, auto_alarm_enabled=True)
            self.assertEqual(result['type'], FlowResultType.ABORT, result)
            self.assertEqual(result['reason'], 'auto_policy_manual_required')
            self.assertEqual(Path(auto.store.path).read_bytes(), before_bytes)
            self.assertEqual(auto.policy(ident), {'refill': False, 'alarm': True})
            self.assertEqual(calls, expected_calls)

            narrowed = await self.submit(await policy_form(), auto_refill_enabled=False, auto_alarm_enabled=False)
            self.assertEqual(narrowed['type'], FlowResultType.CREATE_ENTRY, narrowed)
            self.assertEqual((await auto._read())['closures'], before['closures'])
            self.assertFalse(auto.snapshot(ident)['mode_confirmed'])
            self.assertEqual(calls, expected_calls)
        finally:
            off_release.set()
            await self.hass.async_block_till_done()

        self.assertEqual(self.hass.states.get(alarm.entity_id).state, 'off')
        self.assertFalse(auto.snapshot(ident)['enabled'])
        self.assertTrue(auto.snapshot(ident)['mode_confirmed'])
        await self.saved(await policy_form(), auto_refill_enabled=True, auto_alarm_enabled=False)
        persisted = await auto._read()
        self.assertNotIn(ident, persisted['tanks'])
        self.assertEqual(persisted['policies'][ident], {'refill': True, 'alarm': False})
        self.assertEqual(persisted['closures'], before['closures'])
        self.assertEqual(calls, expected_calls)

    async def test_policy_outputs_follow_native_options_without_masking_low_indicator(self):
        probe = self.register_depth('matrix', 'matrix_depth')
        self.set_depth(probe.entity_id, '0.4', 'm')
        refill = self.register_output('matrix_refill')
        alarm = self.register_output('matrix_alarm')
        calls = []

        @callback
        def feedback(call):
            calls.append((call.data['entity_id'], call.service))
            self.hass.states.async_set(call.data['entity_id'], call.service.removeprefix('turn_'))

        for action in ('turn_on', 'turn_off'):
            self.hass.services.async_register('switch', action, feedback)
        entry = await self.setup_controller(level_sensor=probe.entity_id, refill_switch=refill.entity_id,
                                            alarm_switch=alarm.entity_id)
        zone, = entry.runtime_data.zones
        tank, = zone['tanks']
        select = lambda action: self.option(entry, action)
        await self.saved(await self.submit(await select('tank_parameters'), tank_id=tank['id']),
                         scale_enabled=True, scale_max_m=3)
        await self.saved(await self.submit(await select('zone_parameters'), zone_id=zone['id']), refill_enabled=True,
                         refill_lower_m=1, refill_upper_m=2, alarm_lower_m=1, low_alarm_enabled=True)
        request, _ = await settings_client(self.hass, entry)
        indicator = er.async_get(self.hass).async_get_entity_id('binary_sensor', native.DOMAIN,
                                                                tank['id'] + '_low_level_alarm')
        for include_refill, include_alarm in [(False, True), (True, True), (True, False), (False, False)]:
            form = await self.submit(await select('tank_auto_policy'), tank_id=tank['id'])
            await self.saved(form, auto_refill_enabled=include_refill, auto_alarm_enabled=include_alarm)
            self.assertEqual(self.hass.states.get(indicator).state, 'on')
            begin = len(calls)
            reply = await request('set', type=f'{native.DOMAIN}/auto/set', tank_id=tank['id'],
                                  enabled=True, cutoff_confirmed=include_refill)
            self.assertTrue(reply['success'], reply)
            await self.hass.async_block_till_done()
            expected = [(row.entity_id, 'turn_on') for flag, row in [(include_refill, refill), (include_alarm, alarm)] if flag]
            self.assertCountEqual(calls[begin:], expected)
            owner = entry.runtime_data
            off_form = await self.submit(await select('tank_auto_policy'), tank_id=tank['id'])
            await self.saved(off_form, auto_refill_enabled=False, auto_alarm_enabled=include_alarm)
            self.assertIs(entry.runtime_data, owner)
            self.assertEqual(calls[begin + len(expected):], [(refill.entity_id, 'turn_off')] if include_refill else [])
            self.assertEqual(self.hass.states.get(alarm.entity_id).state, 'on' if include_alarm else 'off')
            self.assertEqual(self.hass.states.get(indicator).state, 'on')
            reply = await request('set', type=f'{native.DOMAIN}/auto/set', tank_id=tank['id'], enabled=False)
            self.assertTrue(reply['success'], reply)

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

    async def test_can_rename_a_monitoring_tank_with_cutoff_but_unregistered_sensor(self):
        output = self.register_output('legacy_cutoff_output')
        entry = await self.setup_controller(level_sensor='sensor.depth', refill_switch=output.entity_id)
        tank, = entry.runtime_data.zones[0]['tanks']
        self.assertNotIn('level_sensor_registry_id', tank)
        calls = []

        @callback
        def record(call):
            calls.append(call.service)

        for action in ('turn_on', 'turn_off'):
            self.hass.services.async_register('switch', action, record)
        await self.saved(await self.commission_form(entry, tank), confirm_device_cutoff=True)
        cutoff = entry.runtime_data.zones[0]['tanks'][0]['auto_refill_cutoff']
        self.assertNotIn((tank['id'], 'refill'), entry.runtime_data.roles)
        edit = await self.submit(await self.option(entry, 'edit_tank'), tank_id=tank['id'])
        await self.saved(edit, tank_name='Legacy monitoring renamed', level_sensor='sensor.depth',
                         refill_switch=output.entity_id, refill_max_runtime_seconds=60)
        saved = entry.runtime_data.zones[0]['tanks'][0]
        self.assertEqual(saved['name'], 'Legacy monitoring renamed')
        self.assertEqual(saved['auto_refill_cutoff'], cutoff)
        self.assertNotIn((tank['id'], 'refill'), entry.runtime_data.roles)
        self.assertEqual(calls, [])

    async def test_output_cutoff_proof_survives_a_sensor_only_edit(self):
        original = self.register_depth('new_scope_original', 'old_depth')
        next_sensor = self.register_depth('new_scope_next', 'next_depth')
        for source in (original, next_sensor):
            self.set_depth(source.entity_id, '1.2', 'm')
        output = self.register_output('cutoff_only_output')
        entry = await self.setup_controller(level_sensor=original.entity_id, refill_switch=output.entity_id)
        tank, = entry.runtime_data.zones[0]['tanks']
        await self.saved(await self.commission_form(entry, tank), confirm_device_cutoff=True)
        form = await self.submit(await self.option(entry, 'edit_tank'), tank_id=tank['id'])
        await self.saved(form, tank_name=tank['name'], level_sensor=next_sensor.entity_id, refill_switch=output.entity_id)
        self.assertFalse(entry.runtime_data.auto.snapshot(tank['id'])['requires_cutoff'])
        role = entry.runtime_data.roles[(tank['id'], 'refill')]
        self.assertEqual(role.binding.source, next_sensor.id)
        self.assertTrue(role.can_start())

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
            status = er.async_get(self.hass).async_get_entity_id('sensor', native.DOMAIN, f"{tank['id']}_refill_status")
            self.assertIs(self.hass.states.get(status).attributes['uninus_water_manual']['can_start'], not enabled)
        self.assertEqual(calls, ['turn_on', 'turn_off', 'turn_on', 'turn_off'])

    async def test_owned_cutoff_blocks_card_rebind_and_requires_fresh_native_confirmation(self):
        probe = self.register_depth('probe', 'capable_probe')
        output = self.register_output('original')
        replacement = self.register_output('replacement')
        entry = await self.setup_controller(level_sensor=probe.entity_id, refill_switch=output.entity_id)
        peer_probe = self.register_depth('peer_probe', 'peer_probe')
        peer_output = self.register_output('peer_output')
        zone, = entry.runtime_data.zones
        add = await self.submit(await self.option(entry, 'add_tank'), zone_id=zone['id'])
        await self.saved(add, tank_name='Peer', level_sensor=peer_probe.entity_id, refill_switch=peer_output.entity_id)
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
        tank, peer = entry.runtime_data.zones[0]['tanks']
        for source in (probe, peer_probe):
            self.set_depth(source.entity_id, '1.2', 'm')
        for row in (output, peer_output, replacement):
            hass.states.async_set(row.entity_id, 'off')
        for target in (tank, peer):
            await self.saved(await self.commission_form(entry, target), confirm_device_cutoff=True)
            self.assertFalse(entry.runtime_data.auto.snapshot(target['id'])['requires_cutoff'])
            self.assertTrue(entry.runtime_data.roles[(target['id'], 'refill')].can_start())
        self.assertIs(entry.options, prior_options)
        request, _ = await settings_client(hass, entry)
        image = Path(entry.runtime_data.settings.store.path)
        before = image.read_bytes()
        for selected in range(2):
            fresh = await request('get', type=f'{native.DOMAIN}/topology_get')
            self.assertTrue(fresh['success'], fresh)
            zones = fresh['result']['zones']
            for row in zones[0]['tanks']:
                self.assertTrue(row.pop('protected'))
            zones[0]['tanks'][selected]['refill_switch'] = {
                'entity_id': replacement.entity_id, 'registry_id': replacement.id,
            }
            result = await request('save', type=f'{native.DOMAIN}/topology_save', **compare(fresh['result']),
                                   zones=zones, remove={'zones': [], 'tanks': []}, changes={})
            self.assertEqual(result['error']['code'], 'protected_topology', result)
            self.assertEqual(image.read_bytes(), before)
        for chosen in (replacement, output):
            edit = await self.submit(await self.option(entry, 'edit_tank'), tank_id=tank['id'])
            await self.saved(edit, tank_name=tank['name'], level_sensor=probe.entity_id, refill_switch=chosen.entity_id)
            self.assertTrue(entry.runtime_data.auto.snapshot(tank['id'])['requires_cutoff'])
            self.assertNotIn((tank['id'], 'refill'), entry.runtime_data.roles)
            self.assertTrue(entry.runtime_data.roles[(peer['id'], 'refill')].can_start())
