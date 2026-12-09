"""Native commissioning, production WebSocket contracts and relay feedback in one Core."""
import asyncio
from unittest.mock import patch

import pytest
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er

from test_native_alarm_group_options import draft, native, open_form, submit  # noqa: F401
from water_settings_ws import compare, settings_client


@pytest.mark.asyncio
async def test_options_to_card_shared_alarm_end_to_end(native):
    hass, entry, switch, members = native
    a, b = members
    calls = []

    @callback
    def provider(call):
        desired = call.service.removeprefix('turn_')
        assert call.data['entity_id'] == switch.entity_id
        calls.append(desired)
        hass.states.async_set(switch.entity_id, desired)

    for service in ('turn_on', 'turn_off'):
        hass.services.async_register('switch', service, provider)

    form = await open_form(hass, entry, 'add_alarm_group')
    created = await submit(hass, form, **draft(members, switch, confirm_alarm_cutoff=True))
    assert created['type'] == 'create_entry', created
    settings = entry.runtime_data.settings
    group, = (await settings.async_read())['topology']['alarm_groups']
    request, _ = await settings_client(hass, entry)

    async def rpc(command, **fields):
        response = await request(command, type=f'uninus_water_control/{command}', **fields)
        assert response['success'], response
        return response['result']

    view = (await request('get'))['result']
    saved = await request('save', **compare(view), changes={
        'zones': [{'id': settings.zones[0]['id'], 'alarm_lower_m': 1, 'low_alarm_enabled': True}],
    })
    assert saved['success'], saved
    tank_rows = {tank['id']: tank for tank in settings.zones[0]['tanks']}
    registry = er.async_get(hass)

    def level(ident, value):
        hass.states.async_set(tank_rows[ident]['level_sensor'], value, {'unit_of_measurement': 'm'})

    async def settle():
        await hass.async_block_till_done(wait_background_tasks=True)

    def projected(ident):
        entity_id = registry.async_get_entity_id('sensor', 'uninus_water_control', ident)
        return hass.states.get(entity_id).attributes['uninus_water_auto']['alarm_group']

    level(a, '0.8')
    level(b, '1.2')
    for member in members:
        view = await rpc('auto/set', tank_id=member, enabled=True)
        assert next(t for t in view['tanks'] if t['id'] == member)['enabled']
    await settle()
    assert calls == []
    assert not projected(a)['armed']

    binding = projected(a)['binding_version']
    await rpc('alarm_group/set', group_id=group['id'], action='arm', binding_version=binding)
    await settle()
    assert projected(a)['actual'] == 'on'
    assert projected(b)['demanding'] == [a]
    assert calls == ['on']

    level(b, '0.9')
    await settle()
    assert set(projected(a)['demanding']) == {a, b}
    await rpc('auto/set', tank_id=a, enabled=False)
    await settle()
    assert calls == ['on']
    assert projected(a)['members'][a] == 'inactive'
    assert projected(a)['demanding'] == [b]

    level(b, '1.1')  # Inclusive bound: recovery must exceed the threshold.
    await settle()
    assert calls == ['on', 'off']
    assert projected(b)['actual'] == 'off'
    assert projected(b)['demanding'] == []
    await rpc('alarm_group/set', group_id=group['id'], action='disarm', binding_version=binding)
    level(b, '0.8')
    await settle()
    assert calls == ['on', 'off']
    assert not projected(b)['armed']

    assert await hass.config_entries.async_reload(entry.entry_id)
    await settle()
    assert calls == ['on', 'off']
    final = await rpc('auto/get')
    assert final['alarm_groups'][0] == projected(b)
    assert not final['alarm_groups'][0]['armed']

    # A same-group, same-member rebind invalidates the old card command.
    old_version = final['alarm_groups'][0]['binding_version']
    await rpc('auto/set', tank_id=b, enabled=False)
    replacement = registry.async_get_or_create('switch', 'test_probe', 'new_siren')
    hass.states.async_set(replacement.entity_id, 'off')
    edited = await submit(hass, await open_form(hass, entry, 'edit_alarm_group', group['id']),
                          **draft(members, replacement, confirm_alarm_cutoff=True))
    assert edited['type'] == 'create_entry', edited
    stale = await request('alarm_group/set', type='uninus_water_control/alarm_group/set',
                          group_id=group['id'], action='arm', binding_version=old_version)
    assert stale['error']['code'] == 'stale_source', stale
    assert calls == ['on', 'off']


@pytest.mark.asyncio
async def test_group_arm_revalidates_admin_after_recovery_intent_write(native):
    hass, entry, switch, members = native
    calls = []

    @callback
    def provider(call):
        desired = call.service.removeprefix('turn_')
        calls.append(desired)
        hass.states.async_set(switch.entity_id, desired)

    for service in ('turn_on', 'turn_off'):
        hass.services.async_register('switch', service, provider)
    form = await open_form(hass, entry, 'add_alarm_group')
    assert (await submit(hass, form, **draft(members, switch, confirm_alarm_cutoff=True)))['type'] == 'create_entry'
    runtime = entry.runtime_data
    group, = runtime.settings.alarm_groups
    request, actor = await settings_client(hass, entry)
    status = (await request('get'))['result']
    assert (await request('save', **compare(status), changes={
        'zones': [{'id': runtime.settings.zones[0]['id'], 'alarm_lower_m': 1, 'low_alarm_enabled': True}],
    }))['success']
    tank = runtime.settings.zones[0]['tanks'][0]
    hass.states.async_set(tank['level_sensor'], '0.7', {'unit_of_measurement': 'm'})
    selected = await request('auto/set', type='uninus_water_control/auto/set', tank_id=tank['id'], enabled=True)
    assert selected['success'], selected
    original = runtime.auto.store.async_save

    async def demote_during_write(data):
        await original(data)
        await hass.auth.async_update_user(actor, group_ids=['system-users'])

    with patch.object(runtime.auto.store, 'async_save', demote_during_write):
        response = await request('alarm_group/set', type='uninus_water_control/alarm_group/set',
                                 group_id=group['id'], action='arm',
                                 binding_version=runtime.auto.alarm_groups_view()[0]['binding_version'])
    await hass.async_block_till_done(wait_background_tasks=True)
    assert response['error']['code'] == 'unauthorized', response
    assert not runtime.auto.alarm_groups_view()[0]['armed']
    assert calls == []


@pytest.mark.asyncio
async def test_group_disarm_reaches_existing_relay_while_both_store_gates_are_held(native):
    hass, entry, switch, members = native
    form = await open_form(hass, entry, 'add_alarm_group')
    assert (await submit(hass, form, **draft(members, switch, confirm_alarm_cutoff=True)))['type'] == 'create_entry'
    runtime = entry.runtime_data
    group, = runtime.settings.alarm_groups
    owner = runtime.auto._alarm_groups[group['id']][2]
    off_seen = asyncio.Event()

    @callback
    def off(call):
        assert call.data['entity_id'] == switch.entity_id
        hass.states.async_set(switch.entity_id, 'off')
        off_seen.set()

    @callback
    def on(call):
        assert call.data['entity_id'] == switch.entity_id
        hass.states.async_set(switch.entity_id, 'on')

    hass.services.async_register('switch', 'turn_on', on)
    hass.services.async_register('switch', 'turn_off', off)
    request, _ = await settings_client(hass, entry)
    status = (await request('get'))['result']
    zone = runtime.settings.zones[0]
    assert (await request('save', **compare(status), changes={
        'zones': [{'id': zone['id'], 'alarm_lower_m': 1, 'low_alarm_enabled': True}],
    }))['success']
    tank = zone['tanks'][0]
    hass.states.async_set(tank['level_sensor'], '0.7', {'unit_of_measurement': 'm'})
    assert (await request('auto/set', type='uninus_water_control/auto/set', tank_id=tank['id'],
                          enabled=True))['success']
    fields = {'binding_version': owner.binding_version}
    assert (await request('alarm_group/set', type='uninus_water_control/alarm_group/set', group_id=group['id'],
                          action='arm', **fields))['success']
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(switch.entity_id).state == 'on'
    async with runtime.settings.lock, runtime.auto._lock:
        task = asyncio.create_task(request('alarm_group/set', type='uninus_water_control/alarm_group/set',
                                           group_id=group['id'], action='disarm', **fields))
        await asyncio.wait_for(off_seen.wait(), 2)
        assert not task.done()  # The OFF reached the provider before persistence could proceed.
    assert (await task)['success']

    # A newer stop must also win over an arm already saving its recovery intent.
    other_request, _ = await settings_client(hass, entry)
    saving, resume, stop_admitted = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original_save = runtime.auto.store.async_save
    original_prepare = runtime.auto.prepare_alarm_group

    async def gated_save(data):
        if data.get('alarm_outputs'):
            saving.set()
            await resume.wait()
        await original_save(data)

    def observe_prepare(*args, **kwargs):
        result = original_prepare(*args, **kwargs)
        if kwargs['stopping']:
            stop_admitted.set()
        return result

    with (patch.object(runtime.auto.store, 'async_save', gated_save),
          patch.object(runtime.auto, 'prepare_alarm_group', observe_prepare)):
        arming = asyncio.create_task(request('alarm_group/set', type='uninus_water_control/alarm_group/set',
                                             group_id=group['id'], action='arm', **fields))
        try:
            await asyncio.wait_for(saving.wait(), 2)
            stopping = asyncio.create_task(other_request('alarm_group/set', type='uninus_water_control/alarm_group/set',
                                                           group_id=group['id'], action='disarm', **fields))
            await asyncio.wait_for(stop_admitted.wait(), 2)
        finally:
            resume.set()
        assert (await arming)['error']['code'] == 'stale_source'
        assert (await stopping)['success']
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(switch.entity_id).state == 'off'
    assert not owner.armed
