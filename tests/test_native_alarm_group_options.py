"""Native shared-alarm authoring through the real HA Options manager and Store."""
from copy import deepcopy
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
import pytest_asyncio
from homeassistant.components.http.const import KEY_HASS_REFRESH_TOKEN_ID, KEY_HASS_USER
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.http import current_request

from custom_components.uninus_water_control.inventory import DOMAIN, registry_identity
from custom_components.uninus_water_control.settings import _digest
from custom_components.uninus_water_control.topology_lifecycle import ALARM_GROUPS, MARK, legacy_topology
import test_native_water_control as legacy
from water_settings_ws import compare, settings_client


@pytest_asyncio.fixture
async def native():
    # Reuse the isolated integration loader, but directly seed the verified owned
    # image so this suite exercises authoring independently of cold migration.
    case = legacy.NativeWaterControlTest()
    await case.asyncSetUp()
    try:
        hass = case.hass
        registry = er.async_get(hass)
        source = case.register_depth('native-a')
        source_b = case.register_depth('native-b', object_id='depth_b')
        switch = registry.async_get_or_create('switch', 'test_probe', 'siren', suggested_object_id='siren')
        hass.states.async_set(switch.entity_id, 'off')
        entry = await case.setup_controller(level_sensor=source.entity_id)
        settings = entry.runtime_data.settings
        topology = legacy_topology(entry)
        tank_a, = topology['zones'][0]['tanks']
        tank_b = dict(tank_a, id=uuid4().hex, name='Tank B', level_sensor=source_b.entity_id,
                      level_sensor_registry_id=source_b.id)
        topology['zones'][0]['tanks'].append(tank_b)
        mark = {'phase': 'owned', 'token': uuid4().hex}
        image = {'entry_id': entry.entry_id, 'generation': uuid4().hex, 'zones': [], 'tanks': [],
                 'topology': topology, 'enrollment': mark['token']}
        image['integrity'] = _digest(image)
        await settings.store.async_save(image)
        hass.config_entries.async_update_entry(entry, data=entry.data | {MARK: mark})
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.runtime_data.settings.topology == topology
        yield hass, entry, switch, [tank_a['id'], tank_b['id']]
    finally:
        await case.hass.async_stop()
        case.doCleanups()


async def open_form(hass, entry, operation, group_id=None):
    options = hass.config_entries.options
    result = await options.async_init(entry.entry_id)
    for step in ('manage_inventory', 'manage_alarm_groups', operation):
        assert step in result['menu_options'], result
        result = await options.async_configure(result['flow_id'], {'next_step_id': step})
    if group_id is not None:
        result = await options.async_configure(result['flow_id'], {'group_id': group_id})
    return result


async def submit(hass, form, **values):
    return await hass.config_entries.options.async_configure(form['flow_id'], values)


def draft(members, switch, **values):
    return {'group_name': 'Shared siren', 'members': members, 'output': switch.id,
            'max_runtime_seconds': 45, **values}


@pytest.mark.asyncio
async def test_native_group_create_commission_and_remove_are_durable_without_reload(native):
    hass, entry, switch, members = native
    owner = entry.runtime_data
    settings = owner.settings
    core_before = entry.options
    calls = []

    @callback
    def output(call):
        calls.append((call.service, call.data))

    hass.services.async_register('switch', 'turn_on', output)
    hass.services.async_register('switch', 'turn_off', output)
    added = await submit(hass, await open_form(hass, entry, 'add_alarm_group'), **draft(members, switch))
    assert added['type'] == 'create_entry' and added['data'] is None, added
    group, = (await settings.async_read())['topology'][ALARM_GROUPS]
    assert group == {'id': group['id'], 'name': 'Shared siren', 'members': members,
                     'output': switch.entity_id, 'output_registry_id': switch.id,
                     'output_identity': None, 'max_runtime_seconds': 45}
    form = await open_form(hass, entry, 'edit_alarm_group', group['id'])
    commissioned = await submit(hass, form, **draft(members, switch, confirm_alarm_cutoff=True))
    assert commissioned['type'] == 'create_entry', commissioned
    actual, = (await settings.async_read())['topology'][ALARM_GROUPS]
    assert actual == group | {'output_identity': registry_identity(switch)}
    form = await open_form(hass, entry, 'remove_alarm_group', group['id'])
    removed = await submit(hass, form, confirm_remove=True)
    assert removed['type'] == 'create_entry', removed
    assert ALARM_GROUPS not in (await settings.async_read())['topology']
    assert entry.options is core_before and entry.runtime_data is owner
    assert calls == []


@pytest.mark.asyncio
async def test_native_group_commission_refuses_on_and_stale_registry_provenance(native):
    hass, entry, switch, members = native
    settings = entry.runtime_data.settings
    store = Path(settings.store.path)
    before = store.read_bytes()
    form = await open_form(hass, entry, 'add_alarm_group')
    hass.states.async_set(switch.entity_id, 'on')
    result = await submit(hass, form, **draft(members, switch, confirm_alarm_cutoff=True))
    assert result['errors'] == {'output': 'manual_output_not_off'}, result
    assert store.read_bytes() == before
    hass.states.async_set(switch.entity_id, 'off')
    er.async_get(hass).async_update_entity(switch.entity_id, new_unique_id='other-provenance')
    result = await submit(hass, result, **draft(members, switch, confirm_alarm_cutoff=True))
    assert result['reason'] == 'configuration_changed', result
    assert store.read_bytes() == before


@pytest.mark.asyncio
async def test_group_cutoff_survives_registry_rename_but_not_rebind(native):
    hass, entry, switch, members = native
    settings = entry.runtime_data.settings
    assert (await submit(hass, await open_form(hass, entry, 'add_alarm_group'),
                         **draft(members, switch, confirm_alarm_cutoff=True)))['type'] == 'create_entry'
    group, = settings.alarm_groups
    registry = er.async_get(hass)
    renamed = registry.async_update_entity(switch.entity_id, new_entity_id='switch.renamed_siren')
    hass.states.async_remove(switch.entity_id)
    await hass.async_block_till_done()
    hass.states.async_set(renamed.entity_id, 'off')
    await hass.async_block_till_done()
    edited = await submit(hass, await open_form(hass, entry, 'edit_alarm_group', group['id']),
                          **draft(members, renamed, group_name='New name'))
    assert edited['type'] == 'create_entry', edited
    actual, = (await settings.async_read())['topology'][ALARM_GROUPS]
    assert actual['output_identity'] == registry_identity(switch)
    assert actual['output'] == renamed.entity_id
    replacement = registry.async_get_or_create('switch', 'test_probe', 'another_siren')
    hass.states.async_set(replacement.entity_id, 'off')
    for target in (replacement, renamed):
        result = await submit(hass, await open_form(hass, entry, 'edit_alarm_group', group['id']),
                              **draft(members, target))
        assert result['type'] == 'create_entry', result
        actual, = (await settings.async_read())['topology'][ALARM_GROUPS]
        assert actual['output_registry_id'] == target.id and actual['output_identity'] is None


@pytest.mark.asyncio
async def test_card_generation_and_native_store_readback_are_required(native):
    hass, entry, switch, members = native
    settings = entry.runtime_data.settings
    request, _ = await settings_client(hass, entry)
    form = await open_form(hass, entry, 'add_alarm_group')
    base = (await request('get'))['result']
    saved = await request('save', **compare(base), changes={'tanks': [{'id': members[0], 'scale_max_m': 10}]})
    assert saved['success'], saved
    result = await submit(hass, form, **draft(members, switch, confirm_alarm_cutoff=True))
    assert result['reason'] == 'configuration_changed', result
    assert not settings.alarm_groups
    before = Path(settings.store.path).read_bytes()
    with patch.object(settings.store, 'async_save', AsyncMock()):
        result = await submit(hass, await open_form(hass, entry, 'add_alarm_group'), **draft(members, switch))
    assert result['reason'] == 'readback_required' and not settings.alarm_groups, result
    assert Path(settings.store.path).read_bytes() == before


@pytest.mark.asyncio
async def test_native_group_submission_rechecks_administrator(native):
    hass, entry, switch, members = native
    _, admin = await settings_client(hass, entry)
    credential = await hass.auth.async_create_refresh_token(admin, 'https://localhost/')
    request = current_request.set({KEY_HASS_USER: admin, KEY_HASS_REFRESH_TOKEN_ID: credential.id})
    try:
        form = await open_form(hass, entry, 'add_alarm_group')
        hass.auth.async_remove_refresh_token(credential)
        result = await submit(hass, form, **draft(members, switch, confirm_alarm_cutoff=True))
        assert result['reason'] == 'topology_admin_required', result
        assert not entry.runtime_data.settings.alarm_groups
    finally:
        current_request.reset(request)


@pytest.mark.asyncio
async def test_card_topology_keeps_groups_and_rejects_reserved_output_and_member_removal(native):
    hass, entry, switch, members = native
    settings = entry.runtime_data.settings
    result = await submit(hass, await open_form(hass, entry, 'add_alarm_group'), **draft(members, switch))
    assert result['type'] == 'create_entry', result
    groups = deepcopy(settings.alarm_groups)
    request, _ = await settings_client(hass, entry)
    base = (await request('get', type=f'{DOMAIN}/topology_get'))['result']
    zones = deepcopy(base['zones'])
    for tank in zones[0]['tanks']:
        tank.pop('protected')
    zones[0]['tanks'][0]['refill_switch'] = {'entity_id': switch.entity_id, 'registry_id': switch.id}
    result = await request('save', type=f'{DOMAIN}/topology_save', **compare(base), zones=zones,
                           remove={'zones': [], 'tanks': []}, changes={})
    assert result['error']['code'] == 'binding_conflict', result
    zones[0]['tanks'][0]['refill_switch'] = None
    spare = er.async_get(hass).async_get_or_create('switch', 'test_probe', 'dedicated_siren')
    zones[0]['tanks'][0]['alarm_switch'] = {'entity_id': spare.entity_id, 'registry_id': spare.id}
    result = await request('save', type=f'{DOMAIN}/topology_save', **compare(base), zones=zones,
                           remove={'zones': [], 'tanks': []}, changes={})
    assert result['error']['code'] == 'protected_topology', result
    zones[0]['tanks'][0]['alarm_switch'] = None
    registry = er.async_get(hass)
    registry.async_remove(switch.entity_id)
    hass.states.async_remove(switch.entity_id)
    replacement = registry.async_get_or_create('switch', 'test_probe', 'replacement_same_name',
                                                suggested_object_id='siren')
    assert replacement.entity_id == switch.entity_id and replacement.id != switch.id
    zones[0]['tanks'][0]['refill_switch'] = {'entity_id': replacement.entity_id, 'registry_id': replacement.id}
    result = await request('save', type=f'{DOMAIN}/topology_save', **compare(base), zones=zones,
                           remove={'zones': [], 'tanks': []}, changes={})
    assert result['error']['code'] == 'binding_conflict', result
    zones[0]['tanks'][0]['refill_switch'] = None
    tank = zones[0]['tanks'].pop()
    result = await request('save', type=f'{DOMAIN}/topology_save', **compare(base), zones=zones,
                           remove={'zones': [], 'tanks': [tank['id']]}, changes={})
    assert result['error']['code'] == 'protected_topology', result
    zones[0]['tanks'].append(tank)
    zones[0]['name'] = 'New zone name'
    result = await request('save', type=f'{DOMAIN}/topology_save', **compare(base), zones=zones,
                           remove={'zones': [], 'tanks': []}, changes={})
    assert result['success'], result
    assert (await settings.async_read())['topology'][ALARM_GROUPS] == groups


@pytest.mark.asyncio
async def test_native_group_rejects_relay_reuse_across_groups(native):
    hass, entry, switch, members = native
    settings = entry.runtime_data.settings
    result = await submit(hass, await open_form(hass, entry, 'add_alarm_group'), **draft(members[:1], switch))
    assert result['type'] == 'create_entry', result
    result = await submit(hass, await open_form(hass, entry, 'add_alarm_group'), **draft(members[1:], switch))
    assert result['errors'] == {'output': 'binding_conflict'}, result
    assert len((await settings.async_read())['topology'][ALARM_GROUPS]) == 1


@pytest.mark.asyncio
async def test_native_group_cannot_be_removed_while_armed(native):
    hass, entry, switch, members = native
    runtime = entry.runtime_data
    settings = runtime.settings
    result = await submit(hass, await open_form(hass, entry, 'add_alarm_group'),
                          **draft(members, switch, confirm_alarm_cutoff=True))
    assert result['type'] == 'create_entry', result
    group, = settings.alarm_groups
    await runtime.auto.async_alarm_group(group['id'], 'arm')
    before = Path(settings.store.path).read_bytes()
    result = await submit(hass, await open_form(hass, entry, 'remove_alarm_group', group['id']), confirm_remove=True)
    assert result['type'] == 'abort', result
    assert Path(settings.store.path).read_bytes() == before
    await runtime.auto.async_alarm_group(group['id'], 'disarm')
    result = await submit(hass, await open_form(hass, entry, 'remove_alarm_group', group['id']), confirm_remove=True)
    assert result['type'] == 'create_entry', result


@pytest.mark.asyncio
async def test_native_inventory_reload_does_not_interrupt_armed_group(native):
    hass, entry, switch, members = native
    runtime = entry.runtime_data
    settings = runtime.settings
    result = await submit(hass, await open_form(hass, entry, 'add_alarm_group'),
                          **draft(members, switch, confirm_alarm_cutoff=True))
    assert result['type'] == 'create_entry', result
    group, = settings.alarm_groups
    await runtime.auto.async_alarm_group(group['id'], 'arm')
    options = hass.config_entries.options
    menu = await options.async_init(entry.entry_id)
    menu = await submit(hass, menu, next_step_id='manage_inventory')
    form = await submit(hass, menu, next_step_id='edit_zone')
    zone, = settings.zones
    rename = await submit(hass, form, zone_id=zone['id'])
    before = Path(settings.store.path).read_bytes()
    rejected = await submit(hass, rename, zone_name='Different zone label')
    assert rejected['reason'] == 'auto_enabled', rejected
    assert entry.runtime_data is runtime and Path(settings.store.path).read_bytes() == before
    await runtime.auto.async_alarm_group(group['id'], 'disarm')
