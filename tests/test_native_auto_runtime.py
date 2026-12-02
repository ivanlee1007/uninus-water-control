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
        self.level('1')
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
                                        topology_busy=False, tank_view=lambda _: self.policy, manual={})

    async def initialize(self, activate=True):
        self.manual = ManualController(self.hass, self.entry, self.settings)
        self.auto = AutoController(self.hass, self.entry, self.settings, self.manual)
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

    async def test_refill_strict_hysteresis(self):
        await self.initialize()
        await self.enable()
        await self.status(enabled=True, refill_status='off')
        self.assertEqual(self.effects, [])
        self.level('0.9')
        await self.next_call(self.refill, 'on')
        await self.status(refill_status='on')
        for value in ('1', '1.5', '2'):
            self.level(value)
            await self.hass.async_block_till_done()
            self.assertEqual(self.auto.snapshot(self.ident)['refill_status'], 'on')
        self.level('2.1')
        await self.next_call(self.refill, 'off')
        await self.status(refill_status='off')

    async def test_alarm_ignores_delay_and_combines_enabled_sides(self):
        self.policy.update(refill=None, alarm=[1, 500], high_alarm=[2, 500], low_alarm_enabled=False)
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
        self.level('1')
        await self.next_call(self.alarm, 'off')
        await self.status(alarm_status='off')

    async def test_decimal_samples_just_outside_threshold_are_not_rounded_to_equality(self):
        self.policy.update(alarm=[1, 60], high_alarm=[2, 60])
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
        manual_role = self.manual.roles['refill']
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
        manual_role = self.manual.roles['refill']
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
        self.policy['alarm'] = [1, 500]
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
        await self.auto.async_set(other['id'], True, self.authorize, cutoff_confirmed=True)
        self.assertEqual(self.auto.snapshot(other['id'])['alarm_status'], 'not_configured')
        self.level('0.5')
        await self.next_call(self.refill, 'on')
        self.hass.states.async_set(probe.entity_id, '0.5', {'unit_of_measurement': 'm'})
        await self.next_call(refill, 'on')
        self.level('3')
        await self.next_call(self.refill, 'off')
        self.assertEqual(self.hass.states.get(refill.entity_id).state, 'on')
