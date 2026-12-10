"""Automatic runtime through an isolated Core and registry-bound provider."""

import asyncio
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er, frame

from custom_components.uninus_water_control.auto import AutoController
from custom_components.uninus_water_control.manual import ManualController
from custom_components.uninus_water_control.settings import SettingsError


class AutoRuntimeTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.hass = hass = HomeAssistant(directory.name)
        frame.async_setup(hass)
        await dr.async_load(hass)
        await er.async_load(hass)
        await hass.async_start()
        self.addAsyncCleanup(hass.async_stop)
        self.registry = er.async_get(hass)
        self.probe = self.registry.async_get_or_create('sensor', 'test_probe', 'level')
        self.refill = self.registry.async_get_or_create('switch', 'test_probe', 'refill')
        self.alarm = self.registry.async_get_or_create('switch', 'test_probe', 'alarm')
        self.calls = asyncio.Queue()
        self.effects = []
        self.drop = set()
        for row in (self.refill, self.alarm):
            hass.states.async_set(row.entity_id, 'off')
        self.level('1.5')  # Mid-band: the inclusive lower bound would actuate at 1.
        hass.services.async_register('switch', 'turn_on', self.switch)
        hass.services.async_register('switch', 'turn_off', self.switch)
        self.tank = {'id': 'a' * 32, 'name': 'Tank'}
        self.ident = self.tank['id']
        for field, row in [('level_sensor', self.probe), ('refill_switch', self.refill), ('alarm_switch', self.alarm)]:
            self.tank[field] = row.entity_id
            self.tank[f'{field}_registry_id'] = row.id
        self.entry = SimpleNamespace(
            entry_id='isolated-auto', options={}, data={},
            async_create_task=lambda hass, *args, **kwargs: hass.async_create_task(*args, **kwargs),
            async_create_background_task=lambda hass, *args, **kwargs: hass.async_create_background_task(*args, **kwargs),
        )
        self.policy = {'refill': [1, 2], 'alarm': None, 'high_alarm': None}
        self.settings = SimpleNamespace(zones=[{'id': 'z', 'name': 'Zone', 'tanks': [self.tank]}], enrollment=None,
                                        topology_busy=False, tank_view=lambda _: self.policy, manual={},
                                        alarm_groups=[])

    async def initialize(self, activate=True):
        self.manual = ManualController(self.hass, self.entry, self.settings)
        self.auto = AutoController(self.hass, self.entry, self.settings, self.manual)
        self.manual.auto = self.auto
        await self.auto.async_initialize()
        auto, manual = self.auto, self.manual
        async def close():
            await auto.async_close()
            auto.detach()
            manual.detach()
        self.addAsyncCleanup(close)
        if activate:
            self.manual.activate()
            self.auto.activate()

    async def test_cold_inconsistent_saved_source_leases_exact_output_for_off_once(self):
        from custom_components.uninus_water_control.inventory import registry_identity

        await self.initialize(activate=False)
        old_source = self.registry.async_get_or_create('sensor', 'test_probe', 'retired_source')
        peer_source = self.registry.async_get_or_create('sensor', 'test_probe', 'peer_source')
        peer_output = self.registry.async_get_or_create('switch', 'test_probe', 'peer_output')
        peer = {'id': 'c' * 32, 'name': 'Peer', 'level_sensor': peer_source.entity_id,
                'level_sensor_registry_id': peer_source.id, 'refill_switch': peer_output.entity_id,
                'refill_switch_registry_id': peer_output.id, 'alarm_switch': None}
        self.settings.zones[0]['tanks'].append(peer)
        self.hass.states.async_set(peer_source.entity_id, '1.2', {'unit_of_measurement': 'm'})
        self.hass.states.async_set(peer_output.entity_id, 'off')
        self.hass.states.async_set(self.refill.entity_id, 'on')
        self.settings.manual = {'by_tank': {
            ident: {'refill': {'source': source.id, 'output': output.id, 'cutoff_confirmed': True,
                              'output_identity': registry_identity(output), 'max_runtime_seconds': 60}}
            for ident, source, output in ((self.ident, self.probe, self.refill), (peer['id'], peer_source, peer_output))
        }}
        await self.auto.store.async_save({'entry_id': self.entry.entry_id, 'enrollment': None, 'tanks': {
            self.ident: {'rows': [registry_identity(old_source), registry_identity(self.refill), None],
                         'dirty': True, 'cutoff_confirmed': True},
        }})
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []

        async def held_off(call):
            entity_id = call.data['entity_id']
            calls.append(entity_id)
            if entity_id == self.refill.entity_id:
                entered.set()
                await release.wait()
            self.hass.states.async_set(entity_id, 'off')

        self.hass.services.async_register('switch', 'turn_off', held_off)
        try:
            await self.initialize()
            await asyncio.wait_for(entered.wait(), 2)
            exact = self.manual.roles[(self.ident, 'refill')]
            self.assertIs(self.auto._leases[self.ident].roles['refill'], exact)
            self.assertFalse(exact.can_start())
            self.assertFalse(exact.can_start(auto=self.auto._leases[self.ident]))
            independent = self.manual.roles[(peer['id'], 'refill')]
            independent.start(Context())
            await self.next_call(peer_output, 'on')
            self.assertEqual(calls, [self.refill.entity_id])
            self.assertEqual(self.hass.states.get(peer_output.entity_id).state, 'on')
            independent.stop(context=Context())
        finally:
            release.set()
        await asyncio.wait_for(exact.settled.wait(), 2)
        await asyncio.wait_for(independent.settled.wait(), 2)
        self.assertCountEqual(calls, [self.refill.entity_id, peer_output.entity_id])

    def level(self, value):
        self.hass.states.async_set(self.probe.entity_id, value, {'unit_of_measurement': 'm'})

    async def switch(self, call):
        entity, value = call.data['entity_id'], call.service.removeprefix('turn_')
        self.effects.append((entity, value))
        self.calls.put_nowait((entity, value))
        if (entity, value) not in self.drop:
            self.hass.states.async_set(entity, value)

    async def next_call(self, row, value):
        self.assertEqual(await asyncio.wait_for(self.calls.get(), 1), (row.entity_id, value))

    async def status(self, **expected):
        async with asyncio.timeout(2):
            while not all(self.auto.snapshot(self.ident)[k] == v for k, v in expected.items()):
                await asyncio.sleep(0.005)

    @staticmethod
    async def authorize():
        pass

    async def enable(self, enabled=True):
        return await self.auto.async_set(self.ident, enabled, self.authorize, cutoff_confirmed=enabled)

    async def set_roles(self, refill, alarm):
        await self.auto.async_policy(self.ident, self.auto.policy(self.ident),
                                     dict(refill=refill, alarm=alarm), self.authorize)

    async def test_disabled_refill_is_not_owned_and_needs_no_cutoff(self):
        self.policy['alarm'] = [1, 0]
        await self.initialize()
        await self.set_roles(False, True)
        self.assertFalse(self.auto.snapshot(self.ident)['requires_cutoff'])
        self.level('0.2')
        await self.auto.async_set(self.ident, True, self.authorize)
        await self.status(alarm_status='on')
        self.assertEqual(self.effects, [(self.alarm.entity_id, 'on')])
        self.assertNotIn('refill', self.auto._leases[self.ident].roles)

    async def test_active_role_policy_waits_for_feedback_without_restarting_or_stopping_peer(self):
        self.level('0.4')
        self.policy['alarm'] = [1, 0]
        await self.initialize()
        await self.enable()
        await self.status(refill_status='on', alarm_status='on')
        self.drop.add((self.refill.entity_id, 'off'))
        baseline = len(self.effects)
        with patch('custom_components.uninus_water_control.auto.CLOSE_SECONDS', 0.1):
            with self.assertRaisesRegex(SettingsError, 'auto_off_unconfirmed'):
                await self.set_roles(False, True)
        self.assertTrue(self.auto.policy(self.ident)['refill'])
        self.assertEqual(self.effects[baseline:], [(self.refill.entity_id, 'off')])
        self.hass.states.async_set(self.refill.entity_id, 'off')
        self.level('0.3')
        await self.hass.async_block_till_done()
        await self.set_roles(False, True)
        self.assertEqual(self.effects[baseline:], [(self.refill.entity_id, 'off')])
        await self.status(alarm_status='on')
        await self.set_roles(False, False)
        self.assertEqual(self.effects[-1], (self.alarm.entity_id, 'off'))
        self.assertEqual(self.auto._leases[self.ident].roles, {})
        await self.enable(False)
        await self.enable()
        self.assertEqual(self.auto._leases[self.ident].roles, {})

    async def test_policy_off_timeout_keeps_peer_and_shared_manual_fault(self):
        self.settings.manual = {'tank_id': self.ident, 'refill': {'output': self.refill.id,
                                'source': self.probe.id, 'max_runtime_seconds': 15, 'cutoff_confirmed': True}}
        self.policy['alarm'] = [1, 0]
        self.level('0.4')
        await self.initialize()
        await self.enable()
        await self.status(refill_status='on', alarm_status='on')
        self.drop.add((self.refill.entity_id, 'off'))
        with patch('custom_components.uninus_water_control.manual.RETRY_SECONDS', .04), \
                patch('custom_components.uninus_water_control.auto.CLOSE_SECONDS', .18):
            with self.assertRaisesRegex(SettingsError, 'auto_off_unconfirmed'):
                await self.set_roles(False, True)
        shared = self.manual.roles[(self.ident, 'refill')]
        self.assertEqual(shared.fault, 'off_unconfirmed')
        self.assertEqual(self.hass.states.get(self.alarm.entity_id).state, 'on')
        self.drop.clear()
        self.hass.states.async_set(self.refill.entity_id, 'off')
        await self.set_roles(False, True)
        self.assertEqual(shared.fault, 'off_unconfirmed')
        self.assertFalse(shared.can_start())
        self.assertIsNone(shared.auto_owner)
        self.assertEqual(self.hass.states.get(self.alarm.entity_id).state, 'on')
        await self.set_roles(False, True)
        self.assertEqual(shared.fault, 'off_unconfirmed')
        await self.enable(False)
        await self.enable(False)
        self.assertEqual(shared.fault, 'off_unconfirmed')
        self.assertFalse(shared.can_start())

    async def test_contradictory_policy_store_never_resumes_disabled_output(self):
        await self.initialize(activate=False)
        await self.auto.store.async_save({'entry_id': self.entry.entry_id, 'enrollment': None, 'tanks': {
            self.ident: {'rows': self.auto._capture(self.ident, self.tank), 'dirty': False, 'cutoff_confirmed': True}},
            'policies': {self.ident: {'refill': False, 'alarm': True}}})
        self.level('0.4')
        await self.initialize()
        await self.hass.async_block_till_done()
        self.assertFalse(self.auto.snapshot(self.ident)['mode_confirmed'])
        self.assertEqual(self.effects, [])

    async def test_policy_store_refusal_keeps_both_healthy_peers_and_previous_image(self):
        probe = self.registry.async_get_or_create('sensor', 'test_probe', 'sibling_level')
        alarm = self.registry.async_get_or_create('switch', 'test_probe', 'sibling_alarm')
        sibling = {'id': 'b' * 32, 'name': 'Sibling', 'level_sensor': probe.entity_id,
                   'level_sensor_registry_id': probe.id, 'alarm_switch': alarm.entity_id,
                   'alarm_switch_registry_id': alarm.id}
        self.settings.zones[0]['tanks'].append(sibling)
        self.hass.states.async_set(probe.entity_id, '0.4', {'unit_of_measurement': 'm'})
        self.hass.states.async_set(alarm.entity_id, 'off')
        self.policy['alarm'] = [1, 0]
        self.level('0.4')
        await self.initialize()
        await self.enable()
        await self.status(refill_status='on', alarm_status='on')
        await self.auto.async_set(sibling['id'], True, self.authorize)
        async with asyncio.timeout(2):
            while self.auto.snapshot(sibling['id'])['alarm_status'] != 'on':
                await asyncio.sleep(.005)
        previous = await self.auto._read()
        baseline = len(self.effects)

        def refuse(_):
            raise OSError('synthetic policy Store refusal before replacement')

        with patch.object(self.auto.store, '_write_prepared_data', side_effect=refuse):
            with self.assertRaisesRegex(SettingsError, 'readback_required'):
                await self.set_roles(False, True)
        await self.hass.async_block_till_done()
        self.assertEqual(await self.auto._read(), previous)
        self.assertTrue(self.auto.snapshot(self.ident)['mode_confirmed'])
        self.assertTrue(self.auto.policy(self.ident)['refill'])
        self.assertEqual(self.effects[baseline:], [(self.refill.entity_id, 'off')])
        await self.status(alarm_status='on', refill_status='off')
        self.assertEqual(self.auto.snapshot(sibling['id'])['alarm_status'], 'on')
        await self.set_roles(False, True)
        self.assertEqual(self.effects[baseline:], [(self.refill.entity_id, 'off')])

    async def test_policy_feedback_drift_during_write_retains_exact_role_without_peer_trip(self):
        self.policy['alarm'] = [1, 0]
        self.level('0.4')
        await self.initialize()
        await self.enable()
        await self.status(refill_status='on', alarm_status='on')
        entered, release = asyncio.Event(), asyncio.Event()
        original = self.auto.store.async_save

        async def held_save(data):
            if not entered.is_set():
                entered.set()
                await release.wait()
            await original(data)

        old = self.refill
        with patch.object(self.auto.store, 'async_save', side_effect=held_save):
            task = asyncio.create_task(self.set_roles(False, True))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                self.registry.async_remove(old.entity_id)
                self.hass.states.async_remove(old.entity_id)
                replacement = self.registry.async_get_or_create('switch', 'test_probe', 'foreign_refill',
                                                                suggested_object_id=old.entity_id.split('.')[1])
                self.assertEqual(replacement.entity_id, old.entity_id)
                self.hass.states.async_set(replacement.entity_id, 'on')
                await asyncio.sleep(0)
            finally:
                release.set()
                with self.assertRaisesRegex(SettingsError, 'auto_off_unconfirmed'):
                    await task
        self.assertFalse(self.auto.policy(self.ident)['refill'])
        image = await self.auto._read()
        self.assertTrue(image['tanks'][self.ident]['dirty'])
        self.assertEqual(image['closures'][old.id]['row'][0], old.id)
        self.assertEqual(self.hass.states.get(replacement.entity_id).state, 'on')
        self.assertEqual(self.effects.count((old.entity_id, 'off')), 1)
        self.assertEqual(self.hass.states.get(self.alarm.entity_id).state, 'on')

    async def test_policy_closure_survives_post_replace_error_and_rollback_refusal(self):
        self.policy['alarm'] = [1, 0]
        self.level('0.4')
        await self.initialize()
        await self.enable()
        await self.status(refill_status='on', alarm_status='on')
        live = self.auto
        before, replaced, release_write, release_return = (asyncio.Event() for _ in range(4))
        original_save = live.store.async_save
        writes = []

        async def staged_save(data):
            writes.append(data)
            if len(writes) != 1:
                raise OSError('synthetic rollback refusal before replacement')
            before.set()
            await release_write.wait()
            await original_save(data)
            replaced.set()
            await release_return.wait()
            raise OSError('synthetic error after physical replacement')

        async def assert_cold_owner(*, narrowed):
            controller = AutoController(self.hass, self.entry, self.settings, self.manual)
            await controller.async_initialize()
            try:
                self.assertEqual(controller.policy(self.ident)['refill'], not narrowed)
                owner = getattr(controller, '_closing', {}).get(self.refill.id) or controller._leases[self.ident]
                self.assertEqual(owner.roles['refill'].binding.output, self.refill.id)
                if narrowed:
                    self.assertIn('refill', owner.blocked)
                    self.assertFalse(owner.start_authorized(owner.roles['refill']))
            finally:
                controller.detach()

        baseline = len(self.effects)
        with patch.object(live.store, 'async_save', side_effect=staged_save):
            pending = asyncio.create_task(self.set_roles(False, True))
            try:
                await asyncio.wait_for(before.wait(), 2)
                self.assertEqual(self.hass.states.get(self.refill.entity_id).state, 'off')
                await assert_cold_owner(narrowed=False)
                release_write.set()
                await asyncio.wait_for(replaced.wait(), 2)
                self.drop.add((self.refill.entity_id, 'off'))
                self.hass.states.async_set(self.refill.entity_id, 'unavailable')
                self.assertFalse(live._leases[self.ident].roles['refill'].closed)
                await assert_cold_owner(narrowed=True)
            finally:
                release_write.set()
                release_return.set()
                with self.assertRaisesRegex(SettingsError, 'auto_off_unconfirmed|readback_required'):
                    await asyncio.wait_for(pending, 2)
        self.assertEqual(len(writes), 1, 'never erase or roll back durable closure intent')
        self.assertTrue(live.snapshot(self.ident)['mode_confirmed'])
        self.assertFalse(live.policy(self.ident)['refill'])
        self.assertEqual(self.hass.states.get(self.alarm.entity_id).state, 'on')
        self.assertTrue(all(entity == self.refill.entity_id and value == 'off'
                            for entity, value in self.effects[baseline:]))
        await assert_cold_owner(narrowed=True)
        self.drop.clear()
        self.hass.states.async_set(self.refill.entity_id, 'off')

    async def test_policy_late_store_error_uses_exact_durable_candidate(self):
        self.policy['alarm'] = [1, 0]
        self.level('0.4')
        await self.initialize()
        await self.enable()
        await self.status(refill_status='on', alarm_status='on')
        original = self.auto.store.async_save
        baseline = len(self.effects)

        async def late_failure(data):
            await original(data)
            raise OSError('synthetic error after physical replacement')

        with patch.object(self.auto.store, 'async_save', side_effect=late_failure):
            await self.set_roles(False, True)
        observed = await self.auto._read()
        self.assertEqual(observed['policies'][self.ident], {'refill': False, 'alarm': True})
        self.assertIsNone(observed['tanks'][self.ident]['rows'][1])
        self.assertNotIn('refill', self.auto._leases[self.ident].roles)
        self.assertTrue(self.auto.snapshot(self.ident)['mode_confirmed'])
        self.assertEqual(self.effects[baseline:], [(self.refill.entity_id, 'off')])
        await self.status(alarm_status='on')

    async def test_policy_cutover_readback_loss_can_reconcile_through_off(self):
        self.policy['alarm'] = [1, 0]
        self.level('0.4')
        await self.initialize()
        await self.enable()
        await self.status(refill_status='on', alarm_status='on')
        read = self.auto._read
        write = self.auto.store.async_save
        candidate_written = False
        baseline = len(self.effects)

        async def real_write(data):
            nonlocal candidate_written
            await write(data)
            candidate_written = True

        async def read_failure():
            if candidate_written:
                raise OSError('synthetic readback failure after replacement')
            return await read()

        with (patch.object(self.auto.store, 'async_save', side_effect=real_write),
              patch.object(self.auto, '_read', side_effect=read_failure)):
            with self.assertRaisesRegex(SettingsError, 'readback_required'):
                await self.set_roles(False, True)
        self.assertFalse(self.auto.snapshot(self.ident)['mode_confirmed'])
        candidate = await read()
        self.assertEqual(candidate['closures'][self.refill.id]['row'][0], self.refill.id)
        with self.assertRaisesRegex(SettingsError, 'settings_unavailable'):
            await self.enable()
        await self.enable(False)
        recovered = await read()
        self.assertEqual(recovered['policies'][self.ident], {'refill': False, 'alarm': True})
        self.assertEqual(set(recovered['closures']), {self.refill.id, self.alarm.id})
        self.assertFalse(self.auto.snapshot(self.ident)['enabled'])
        self.assertTrue(self.auto.snapshot(self.ident)['mode_confirmed'])
        self.assertCountEqual(self.effects[baseline:], [(self.refill.entity_id, 'off'), (self.alarm.entity_id, 'off')])

    async def test_master_off_replacement_retains_closure_and_exact_rearm_consumes_it(self):
        self.policy['alarm'] = [1, 0]
        self.level('0.4')
        await self.initialize()
        await self.set_roles(False, True)
        await self.enable()
        await self.status(alarm_status='on')
        old = await self.auto._read()
        old_row = old['tanks'][self.ident]['rows'][2]
        entered, replace, replaced, finish = (asyncio.Event() for _ in range(4))
        original = self.auto.store.async_save

        async def held_write(data):
            entered.set()
            await replace.wait()
            await original(data)
            replaced.set()
            await finish.wait()
            raise OSError('master OFF provider reported an error after replacement')

        with patch.object(self.auto.store, 'async_save', side_effect=held_write) as write:
            off = asyncio.create_task(self.enable(False))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                self.assertEqual(await self.auto._read(), old)
                self.assertTrue(old['tanks'][self.ident]['dirty'])
                replace.set()
                await asyncio.wait_for(replaced.wait(), 2)
                self.drop.add((self.alarm.entity_id, 'off'))
                self.hass.states.async_set(self.alarm.entity_id, 'unavailable')
                cold = AutoController(self.hass, self.entry, self.settings, self.manual)
                await cold.async_initialize()
                try:
                    self.assertFalse(cold.snapshot(self.ident)['enabled'])
                    self.assertFalse(cold.snapshot(self.ident)['mode_confirmed'])
                    self.assertEqual(cold._closures[self.alarm.id]['row'], old_row)
                    self.assertIn(self.alarm.id, cold._closing)
                finally:
                    cold.detach()
            finally:
                replace.set()
                finish.set()
                with self.assertRaisesRegex(SettingsError, 'auto_off_unconfirmed'):
                    await asyncio.wait_for(off, 2)
            self.assertEqual(write.call_count, 1)
        with self.assertRaisesRegex(SettingsError, 'auto_off_unconfirmed'):
            await self.enable()
        self.drop.clear()
        self.hass.states.async_set(self.alarm.entity_id, 'off')
        await self.hass.async_block_till_done()
        recovered = await self.auto._read()
        await self.enable(False)
        self.assertEqual(await self.auto._read(), recovered)
        self.assertEqual(self.effects.count((self.alarm.entity_id, 'on')), 1)
        await self.enable()
        await self.status(alarm_status='on')
        promoted = await self.auto._read()
        self.assertNotIn(self.alarm.id, promoted.get('closures', {}))
        self.assertEqual(promoted['tanks'][self.ident]['rows'][2], old_row)
        self.assertTrue(promoted['tanks'][self.ident]['dirty'])

    async def test_unknown_exact_rearm_then_master_off_reacquires_historical_closure(self):
        self.policy['alarm'] = [1, 0]
        self.level('0.4')
        await self.initialize()
        await self.set_roles(False, True)
        await self.enable()
        await self.status(alarm_status='on')
        await self.enable(False)
        prior = await self.auto._read()
        self.assertIn(self.alarm.id, prior['closures'])

        read = self.auto._read
        write = self.auto.store.async_save
        written = False

        async def real_write(data):
            nonlocal written
            await write(data)
            written = True

        async def lost_readback():
            if written:
                raise OSError('rearm write completed without independent readback')
            return await read()

        baseline = len(self.effects)
        with (patch.object(self.auto.store, 'async_save', side_effect=real_write),
              patch.object(self.auto, '_read', side_effect=lost_readback)):
            with self.assertRaisesRegex(SettingsError, 'readback_required'):
                await self.enable()
        active = await read()
        self.assertNotIn(self.alarm.id, active.get('closures', {}))
        leased_role = self.auto._leases[self.ident].roles['alarm']
        self.assertFalse(leased_role.requested)

        async def lose_final_feedback(data):
            await write(data)
            self.drop.add((self.alarm.entity_id, 'off'))
            self.hass.states.async_set(self.alarm.entity_id, 'unavailable')

        with patch.object(self.auto.store, 'async_save', side_effect=lose_final_feedback):
            with self.assertRaisesRegex(SettingsError, 'auto_off_unconfirmed'):
                await self.enable(False)
        self.assertIs(self.auto._closing[self.alarm.id].roles['alarm'], leased_role)
        self.assertEqual((await read())['closures'][self.alarm.id], prior['closures'][self.alarm.id])
        self.assertFalse(self.auto.snapshot(self.ident)['mode_confirmed'])
        self.assertTrue(all(value == 'off' for _, value in self.effects[baseline:]))
        self.drop.clear()
        self.hass.states.async_set(self.alarm.entity_id, 'off')

    async def test_explicit_monitor_only_needs_no_actuator_or_registered_source(self):
        for name in ('refill_switch', 'alarm_switch', 'refill_switch_registry_id', 'alarm_switch_registry_id',
                     'level_sensor_registry_id'):
            self.tank.pop(name)
        await self.initialize()
        await self.set_roles(False, False)
        await self.auto.async_set(self.ident, True, self.authorize)
        self.assertTrue(await self.auto.async_close())
        self.auto.detach()
        self.manual.detach()
        await self.initialize()
        await self.hass.async_block_till_done()
        self.assertTrue(self.auto.snapshot(self.ident)['mode_confirmed'])
        self.assertTrue(self.auto.snapshot(self.ident)['enabled'])
        self.assertEqual(self.effects, [])

    async def test_policy_disable_waits_for_late_provider_on_and_confirming_off(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def held_on(call):
            if call.data['entity_id'] == self.alarm.entity_id:
                entered.set()
                await release.wait()
            await self.switch(call)
        self.hass.services.async_register('switch', 'turn_on', held_on)
        self.policy['alarm'] = [1, 0]
        self.level('0.4')
        await self.initialize()
        await self.enable()
        await asyncio.wait_for(entered.wait(), 1)
        await self.next_call(self.refill, 'on')
        task = asyncio.create_task(self.set_roles(True, False))
        try:
            await self.next_call(self.alarm, 'off')
            self.assertFalse(task.done())
            self.assertTrue(self.auto.policy(self.ident)['alarm'])
        finally:
            release.set()
            await task
        await self.next_call(self.alarm, 'on')  # admitted before disable
        await self.next_call(self.alarm, 'off')
        self.assertFalse(self.auto.policy(self.ident)['alarm'])
        self.assertEqual(self.hass.states.get(self.alarm.entity_id).state, 'off')
        self.assertEqual(self.hass.states.get(self.refill.entity_id).state, 'on')
        self.level('0.3')
        await self.hass.async_block_till_done()
        self.assertTrue(self.calls.empty())

    async def test_alarm_policy_does_not_take_a_running_manual_refill(self):
        self.settings.manual = {'tank_id': self.ident, 'refill': {'output': self.refill.id,
                                'source': self.probe.id, 'max_runtime_seconds': 15, 'cutoff_confirmed': True}}
        self.policy['alarm'] = [1, 0]
        self.level('0.4')
        await self.initialize()
        self.manual.roles[(self.ident, 'refill')].start(Context())
        await self.next_call(self.refill, 'on')
        await self.set_roles(False, True)
        await self.auto.async_set(self.ident, True, self.authorize)
        await self.next_call(self.alarm, 'on')
        await self.set_roles(False, False)
        await self.next_call(self.alarm, 'off')
        await self.enable(False)
        self.assertIsNone(self.manual.roles[(self.ident, 'refill')].auto_owner)
        self.assertTrue(self.manual.roles[(self.ident, 'refill')].requested)
        self.assertEqual(self.hass.states.get(self.refill.entity_id).state, 'on')
        self.assertTrue(self.calls.empty())
        self.manual.roles[(self.ident, 'refill')].stop(context=Context())
        await self.next_call(self.refill, 'off')

    async def test_refill_inclusive_hysteresis(self):
        await self.initialize()
        await self.enable()
        await self.status(enabled=True, refill_status='off')
        self.assertEqual(self.effects, [])
        self.level('0.9')
        await self.next_call(self.refill, 'on')
        await self.status(refill_status='on')
        for value in ('1', '1.5'):
            self.level(value)
            await self.hass.async_block_till_done()
            self.assertEqual(self.auto.snapshot(self.ident)['refill_status'], 'on')
        # Inclusive upper bound: exactly at upper already stops.
        self.level('2')
        await self.next_call(self.refill, 'off')
        await self.status(refill_status='off')

    async def test_refill_start_qualifies_for_the_configured_delay(self):
        self.policy['refill_delay_seconds'] = 0.5
        await self.initialize()
        await self.enable()
        await self.status(enabled=True, refill_status='off')
        self.assertEqual(self.effects, [])
        self.level('0.5')
        await self.hass.async_block_till_done()
        # The dip must persist for the whole delay before any actuation.
        self.assertEqual(self.effects, [])
        await self.next_call(self.refill, 'on')
        await self.status(refill_status='on')
        # The inclusive upper bound stops immediately, without qualification.
        self.level('2')
        await self.next_call(self.refill, 'off')
        await self.status(refill_status='off')
        # A dip that recovers before the delay never actuates.
        self.level('0.5')
        await self.hass.async_block_till_done()
        self.level('1.5')
        await self.hass.async_block_till_done()
        self.assertTrue(self.calls.empty())

    async def test_alarm_qualifies_per_delay_and_combines_enabled_sides(self):
        self.policy.update(refill=None, alarm=[1, 0], high_alarm=[2, 0], low_alarm_enabled=False)
        self.level('0.5')
        await self.initialize()
        await self.enable()
        self.assertEqual(self.effects, [])
        self.level('2.5')
        await self.next_call(self.alarm, 'on')
        await self.status(alarm_status='on')
        self.policy['low_alarm_enabled'] = True
        self.level('0.5')
        await self.hass.async_block_till_done()
        self.assertEqual(self.auto.snapshot(self.ident)['alarm_status'], 'on')
        # Inclusive bounds: recovery must be strictly above the low threshold.
        self.level('1.5')
        await self.next_call(self.alarm, 'off')
        await self.status(alarm_status='off')

    async def test_decimal_samples_just_outside_threshold_are_not_rounded_to_equality(self):
        self.policy.update(alarm=[1, 0], high_alarm=[2, 0])
        await self.initialize()
        await self.enable()
        self.level('0.9999999999999999999')
        for _ in range(2):
            self.assertIn(await asyncio.wait_for(self.calls.get(), 1), {
                (self.refill.entity_id, 'on'), (self.alarm.entity_id, 'on')})
        await self.status(refill_status='on', alarm_status='on')

    async def test_no_role_with_a_policy_cannot_be_enabled(self):
        self.policy.update(refill=None, alarm=[1, 500], low_alarm_enabled=False)
        await self.initialize()
        with self.assertRaisesRegex(SettingsError, 'auto_not_configured'):
            await self.enable()

    async def test_manual_stop_parks_auto_until_disable_enable(self):
        self.settings.manual = {'tank_id': self.ident, 'refill': {'output': self.refill.id,
                                'source': self.probe.id, 'max_runtime_seconds': 15, 'cutoff_confirmed': True}}
        await self.initialize()
        self.level('0.3')
        self.assertIs(self.auto.snapshot(self.ident)['requires_cutoff'], False)
        await self.auto.async_set(self.ident, True, self.authorize)
        await self.next_call(self.refill, 'on')
        manual_role = self.manual.roles[(self.ident, 'refill')]
        with self.assertRaises(HomeAssistantError):
            manual_role.start(Context())
        manual_role.stop(context=Context())
        await self.next_call(self.refill, 'off')
        await self.status(refill_status='manual_stop')
        await self.enable()
        self.assertTrue(self.calls.empty())
        await self.enable(False)
        await self.enable()
        await self.next_call(self.refill, 'on')

    async def test_running_manual_request_is_not_transferred(self):
        self.settings.manual = {'tank_id': self.ident, 'refill': {'output': self.refill.id,
                                'source': self.probe.id, 'max_runtime_seconds': 15, 'cutoff_confirmed': True}}
        await self.initialize()
        manual_role = self.manual.roles[(self.ident, 'refill')]
        manual_role.start(Context())
        await self.next_call(self.refill, 'on')
        with self.assertRaisesRegex(SettingsError, 'auto_manual_active'):
            await self.enable()
        self.assertFalse(self.auto.snapshot(self.ident)['enabled'])
        manual_role.stop(context=Context())
        await self.next_call(self.refill, 'off')

    async def test_manual_cutoff_does_not_transfer_to_another_source(self):
        self.settings.manual = {'tank_id': self.ident, 'refill': {'output': self.refill.id,
                                'source': self.probe.id, 'max_runtime_seconds': 15, 'cutoff_confirmed': True}}
        replacement = self.registry.async_get_or_create('sensor', 'test_probe', 'new_source')
        self.tank['level_sensor_registry_id'] = replacement.id
        self.tank['level_sensor'] = replacement.entity_id
        await self.initialize()
        self.assertIs(self.auto.snapshot(self.ident)['requires_cutoff'], True)
        with self.assertRaisesRegex(SettingsError, 'auto_cutoff_required'):
            await self.auto.async_set(self.ident, True, self.authorize)
        self.assertEqual(self.effects, [])

    async def test_alarm_only_tank_needs_no_refill_cutoff(self):
        self.tank.pop('refill_switch')
        self.tank.pop('refill_switch_registry_id')
        self.policy['alarm'] = [1, 0]
        await self.initialize()
        self.assertIs(self.auto.snapshot(self.ident)['requires_cutoff'], False)
        await self.auto.async_set(self.ident, True, self.authorize)
        self.level('0.5')
        await self.next_call(self.alarm, 'on')

    async def test_legacy_refill_record_without_cutoff_does_not_rearm(self):
        await self.initialize(activate=False)
        await self.auto.store.async_save({'entry_id': self.entry.entry_id, 'enrollment': None, 'tanks': {
            self.ident: {'rows': self.auto._capture(self.ident, self.tank), 'dirty': False},
        }})
        self.level('0.25')
        await self.initialize()
        await self.status(enabled=True, requires_cutoff=True, refill_status='rearm_required')
        await self.hass.async_block_till_done()
        self.assertEqual(self.effects, [])

    async def test_new_enable_cannot_rebind_another_tanks_old_enrollment(self):
        await self.initialize(activate=False)
        retired = 'b' * 32
        rows = self.auto._capture(self.ident, self.tank)
        old_alarm = self.registry.async_get_or_create('switch', 'test_probe', 'retired_alarm')
        self.hass.states.async_set(old_alarm.entity_id, 'off')
        rows[1] = None
        rows[2] = [old_alarm.id, 'switch', old_alarm.platform, old_alarm.config_entry_id,
                   old_alarm.device_id, old_alarm.unique_id]
        previous = {'entry_id': self.entry.entry_id, 'enrollment': 'old', 'tanks': {
            retired: {'rows': rows, 'dirty': False, 'cutoff_confirmed': False},
        }}
        await self.auto.store.async_save(previous)
        await self.initialize()
        with self.assertRaisesRegex(SettingsError, 'readback_required'):
            await self.enable()
        self.assertEqual(await self.auto._read(), previous)
        await self.auto.async_set(retired, False, self.authorize)
        await self.enable()

    async def test_persisted_mode_initialization_never_actuates(self):
        await self.initialize()
        await self.enable()
        self.assertTrue(await self.auto.async_close())
        self.auto.detach()
        self.manual.detach()
        self.level('0.25')
        await self.initialize(activate=False)
        self.assertTrue(self.auto.snapshot(self.ident)['enabled'])
        self.assertEqual(self.effects, [])
        self.manual.activate()
        self.auto.activate()
        await self.next_call(self.refill, 'on')

    async def test_transient_sensor_loss_requires_explicit_rearm(self):
        self.level('0.5')
        await self.initialize()
        await self.enable()
        await self.next_call(self.refill, 'on')
        self.level('unavailable')
        self.level('0.5')
        await self.next_call(self.refill, 'off')
        await self.status(refill_status='source_invalid')
        self.auto.reconcile()
        self.assertTrue(self.calls.empty())

    async def test_topology_guard_retains_enabled_lease(self):
        await self.initialize()
        await self.enable()
        self.auto.protect_topology([dict(self.settings.zones[0], name='Renamed')], {})
        with self.assertRaisesRegex(SettingsError, 'auto_enabled'):
            self.auto.protect_topology([], {})
        await self.enable(False)
        self.auto.protect_topology([], {})

    async def test_runtime_limit_stays_parked_after_clean_restart(self):
        self.level('0.25')
        await self.initialize()
        with patch('custom_components.uninus_water_control.auto.DEFAULT_SECONDS', 0.05):
            await self.enable()
        await self.next_call(self.refill, 'on')
        await self.next_call(self.refill, 'off')
        await self.status(refill_status='runtime_limit')
        self.assertTrue(await self.auto.async_close())
        self.auto.detach()
        self.manual.detach()
        await self.initialize()
        await self.status(enabled=True, refill_status='rearm_required')
        await self.hass.async_block_till_done()
        self.assertTrue(self.calls.empty())

    async def test_close_rejects_cached_off_after_inflight_on(self):
        self.level('0.5')
        await self.initialize()
        self.drop.update({(self.refill.entity_id, 'on'), (self.refill.entity_id, 'off')})
        await self.enable()
        await self.next_call(self.refill, 'on')
        with patch('custom_components.uninus_water_control.auto.CLOSE_SECONDS', 0.05):
            with self.assertRaisesRegex(SettingsError, 'auto_off_unconfirmed'):
                await self.enable(False)
        await self.next_call(self.refill, 'off')
        self.assertTrue(self.auto.snapshot(self.ident)['enabled'])
        self.assertIn(self.auto.snapshot(self.ident)['refill_status'], {'stopping', 'off_unconfirmed'})
        self.hass.states.async_set(self.refill.entity_id, 'off')  # a new, unchanged provider report
        await self.status(refill_status='off')
        await self.enable(False)
        await self.status(enabled=False)

    async def test_replaced_equipment_never_inherits_old_automatic_authority(self):
        await self.initialize()
        await self.enable()
        self.assertTrue(await self.auto.async_close())
        self.auto.detach()
        self.manual.detach()
        self.registry.async_remove(self.refill.entity_id)
        self.hass.states.async_remove(self.refill.entity_id)
        same_name = self.refill.entity_id.split('.', 1)[1]
        replacement = self.registry.async_get_or_create('switch', 'test_probe', 'new', suggested_object_id=same_name)
        self.assertEqual(replacement.entity_id, self.refill.entity_id)
        self.tank['refill_switch_registry_id'] = replacement.id
        self.hass.states.async_set(replacement.entity_id, 'off')
        self.level('0.25')
        await self.initialize()
        await self.status(enabled=True, refill_status='off_unconfirmed')
        await self.hass.async_block_till_done()
        self.assertTrue(self.calls.empty())
        with patch('custom_components.uninus_water_control.auto.CLOSE_SECONDS', 0.05):
            self.assertFalse(await self.auto.async_close())

    async def test_core_stop_closes_automatic_output(self):
        self.level('0.5')
        await self.initialize()
        await self.enable()
        await self.next_call(self.refill, 'on')
        await self.hass.async_stop()
        await self.next_call(self.refill, 'off')
        self.assertEqual(self.hass.states.get(self.refill.entity_id).state, 'off')

    async def test_detach_after_start_event_does_not_remove_listener_twice(self):
        await self.initialize()
        self.hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await self.hass.async_block_till_done()
        with self.assertNoLogs('homeassistant.core', level='WARNING'):
            self.auto.detach()

    async def test_distinct_tanks_follow_only_their_own_sources(self):
        probe = self.registry.async_get_or_create('sensor', 'test_probe', 'other_level')
        refill = self.registry.async_get_or_create('switch', 'test_probe', 'other_refill')
        # Two channels on one relay board must hold independent auto leases.
        from homeassistant.config_entries import ConfigEntries, ConfigEntry

        manager = self.hass.config_entries = ConfigEntries(self.hass, {})
        device_entry = ConfigEntry(domain='test_probe', title='Test relay board', source='ignore',
                                   version=1, minor_version=1, discovery_keys={}, subentries_data=[],
                                   unique_id=None, data={}, options={})
        manager._entries[device_entry.entry_id] = device_entry
        device = dr.async_get(self.hass).async_get_or_create(
            config_entry_id=device_entry.entry_id, identifiers={('test_probe', 'dual_relay')})
        for row in (self.refill, refill):
            self.registry.async_update_entity(row.entity_id, device_id=device.id)
        self.hass.states.async_set(probe.entity_id, '1', {'unit_of_measurement': 'm'})
        self.hass.states.async_set(refill.entity_id, 'off')
        other = {'id': 'b' * 32, 'name': 'Tank B', 'level_sensor': probe.entity_id,
                 'level_sensor_registry_id': probe.id, 'refill_switch': refill.entity_id,
                 'refill_switch_registry_id': refill.id, 'alarm_switch': None}
        self.settings.zones[0]['tanks'].append(other)
        await self.initialize()
        await self.enable()
        # Actuate the main tank first: at the inclusive lower bound the peer
        # would otherwise queue its ON call ahead of it.
        self.level('0.5')
        await self.next_call(self.refill, 'on')
        await self.auto.async_set(other['id'], True, self.authorize, cutoff_confirmed=True)
        self.assertEqual(self.auto.snapshot(other['id'])['alarm_status'], 'not_configured')
        self.hass.states.async_set(probe.entity_id, '0.5', {'unit_of_measurement': 'm'})
        await self.next_call(refill, 'on')
        self.level('3')
        await self.next_call(self.refill, 'off')
        self.assertEqual(self.hass.states.get(refill.entity_id).state, 'on')
