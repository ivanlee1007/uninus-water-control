"""Exercise shared alarm integration against an isolated Core and switch provider."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er, frame

from custom_components.uninus_water_control.auto import AutoController
from custom_components.uninus_water_control import auto as auto_module
from custom_components.uninus_water_control.inventory import registry_identity
from custom_components.uninus_water_control.manual import ManualController
from custom_components.uninus_water_control.settings import SettingsError


@pytest_asyncio.fixture
async def runtime(tmp_path):
    hass = HomeAssistant(str(tmp_path))
    frame.async_setup(hass)
    await dr.async_load(hass)
    await er.async_load(hass)
    await hass.async_start()
    registry = er.async_get(hass)
    sources = {k: registry.async_get_or_create('sensor', 'test_probe', k) for k in ('a', 'b')}
    siren = registry.async_get_or_create('switch', 'test_probe', 'siren')
    tanks = [{'id': k, 'name': k, 'level_sensor': row.entity_id, 'level_sensor_registry_id': row.id,
              'refill_switch': None, 'alarm_switch': None} for k, row in sources.items()]
    group = {'id': 'g', 'name': 'Siren', 'members': list(sources), 'output': siren.entity_id,
             'output_registry_id': siren.id, 'output_identity': registry_identity(siren), 'max_runtime_seconds': 60}
    zones = [{'id': 'z', 'name': 'Zone', 'tanks': tanks}]

    class _Settings(SimpleNamespace):
        """Mirror the real Settings read path: legacy groups live on the topology image."""

        @property
        def alarm_groups(self):
            return (self.topology or {}).get('alarm_groups', [])

    settings = _Settings(zones=zones, enrollment=None, topology_busy=False, manual={},
                         topology={'zones': zones, 'manual': {}, 'alarm_groups': [group]},
                         tank_view=lambda _: {'alarm': [1, 0], 'high_alarm': [3, 0]},
                         require_live=lambda: None)
    entry = SimpleNamespace(entry_id='group-runtime', options={}, data={},
                            async_create_task=lambda hass, *a, **kw: hass.async_create_task(*a, **kw),
                            async_create_background_task=lambda hass, *a, **kw: hass.async_create_background_task(*a, **kw))
    calls = []
    reports = {'on', 'off'}

    def level(ident, value):
        hass.states.async_set(sources[ident].entity_id, value, {'unit_of_measurement': 'm'})

    async def provider(call):
        state = call.service.removeprefix('turn_')
        calls.append((call.data['entity_id'], state))
        if state in reports:
            hass.states.async_set(call.data['entity_id'], state)

    for ident in sources:
        level(ident, '2')
    hass.states.async_set(siren.entity_id, 'off')
    for action in ('turn_on', 'turn_off'):
        hass.services.async_register('switch', action, provider)
    active = []

    async def start():
        manual = ManualController(hass, entry, settings)
        auto = manual.auto = AutoController(hass, entry, settings, manual)
        entry.runtime_data = manual
        await auto.async_initialize()
        manual.activate()
        auto.activate()
        active.append(auto)
        return auto

    auto = await start()
    try:
        yield SimpleNamespace(auto=auto, hass=hass, siren=siren, sources=sources, group=group, settings=settings,
                              level=level, calls=calls, reports=reports, start=start, registry=registry)
    finally:
        reports.add('off')
        hass.states.async_set(siren.entity_id, 'off')
        for auto in reversed(active):
            if not auto.retiring:
                await auto.async_close()
            auto.detach()
            auto.manual.detach()
        if hass.is_running:
            await hass.async_stop()


async def select(auto, ident, enabled=True):
    return await auto.async_set(ident, enabled, lambda: None)


async def settle(runtime):
    await runtime.hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.asyncio
async def test_shared_only_auto_keeps_one_physical_owner(runtime):
    r = runtime
    for ident in ('a', 'b'):
        await select(r.auto, ident)
        assert r.auto.snapshot(ident)['enabled']
        assert (await r.auto._read())['tanks'][ident]['rows'][1:] == [None, None]
    r.level('a', '0.5')
    await settle(r)
    assert r.calls == []
    await r.auto.async_alarm_group('g', 'arm')
    await settle(r)
    r.level('b', '3.1')
    await select(r.auto, 'a', False)
    await settle(r)
    assert r.calls == [(r.siren.entity_id, 'on')]
    assert r.auto.snapshot('b')['alarm_group'] == r.auto.view()['alarm_groups'][0]
    assert r.auto.alarm_groups_view()[0]['demanding'] == ['b']
    r.level('b', '2.9')  # Inclusive bound: recovery must be strictly below the high threshold.
    await settle(r)
    assert r.calls == [(r.siren.entity_id, 'on'), (r.siren.entity_id, 'off')]


@pytest.mark.asyncio
async def test_unclean_reload_recovers_exact_output_without_auto_arm(runtime):
    r = runtime
    await select(r.auto, 'a')
    r.level('a', '0.5')
    await r.auto.async_alarm_group('g', 'arm')
    await settle(r)
    # Simulate abrupt termination: no close and no Store update; the new
    # controller must not treat a restored cached OFF as recovery proof.
    r.auto.detach()
    r.auto.manual.detach()
    r.hass.states.async_set(r.siren.entity_id, 'off')
    r.reports.discard('off')
    new = await r.start()
    await settle(r)
    assert r.calls == [(r.siren.entity_id, 'on'), (r.siren.entity_id, 'off')]
    group = new.alarm_groups_view()[0]
    assert not group['armed'] and group['off_unconfirmed'] and group['actual'] == 'unknown'
    assert new.snapshot('a')['enabled']
    with pytest.raises(SettingsError, match='auto_off_unconfirmed'):
        await new.async_alarm_group('g', 'reset')
    r.hass.states.async_set(r.siren.entity_id, 'off', force_update=True)
    await settle(r)
    await new.async_alarm_group('g', 'reset')
    assert not new.alarm_groups_view()[0]['armed']


@pytest.mark.asyncio
async def test_topology_guard_preserves_armed_groups_and_blocks_mutation(runtime):
    r = runtime
    await r.auto.async_alarm_group('g', 'arm')
    r.auto.protect_alarm_groups(deepcopy(r.settings.topology))
    proposed = deepcopy(r.settings.topology)
    proposed['alarm_groups'][0]['members'].remove('b')
    with pytest.raises(SettingsError, match='auto_enabled'):
        r.auto.protect_alarm_groups(proposed)
    await r.auto.async_alarm_group('g', 'disarm')
    r.auto.protect_alarm_groups(proposed)
    r.settings.topology = proposed
    r.auto.reconcile()
    assert 'alarm_group' not in r.auto.snapshot('b')
    assert not r.auto.alarm_groups_view()[0]['armed']


@pytest.mark.asyncio
async def test_idle_rename_waits_for_new_feedback_without_unnecessary_dispatch(runtime):
    r = runtime
    renamed = r.registry.async_update_entity(r.siren.entity_id, new_entity_id='switch.same_siren')
    await settle(r)
    r.hass.states.async_set(renamed.entity_id, 'unavailable')
    await settle(r)
    assert r.auto.alarm_groups_view()[0]['actual'] == 'unknown'
    assert r.calls == []
    r.hass.states.async_set(renamed.entity_id, 'off')
    await settle(r)
    assert r.auto.alarm_groups_view()[0]['actual'] == 'off'
    assert r.auto.alarm_groups_view()[0]['commissioned']
    assert r.auto.alarm_groups_view()[0]['fault'] is None


@pytest.mark.asyncio
async def test_armed_idle_feedback_loss_stays_disarmed_after_fast_recovery(runtime):
    r = runtime
    await select(r.auto, 'a')
    await r.auto.async_alarm_group('g', 'arm')
    r.hass.states.async_set(r.siren.entity_id, 'unavailable')
    r.hass.states.async_set(r.siren.entity_id, 'off')
    r.level('a', '0.1')
    await settle(r)
    assert r.calls == [(r.siren.entity_id, 'off')]
    assert r.auto.alarm_groups_view()[0]['fault'] == 'output_unknown'
    assert not r.auto.alarm_groups_view()[0]['armed']


@pytest.mark.asyncio
async def test_member_loss_and_rearm_do_not_interrupt_healthy_peer(runtime):
    r = runtime
    for ident in ('a', 'b'):
        await select(r.auto, ident)
        r.level(ident, '0.3')
    await r.auto.async_alarm_group('g', 'arm')
    await settle(r)
    r.level('a', 'unavailable')
    assert r.auto.snapshot('a')['alarm_group']['members']['a'] == 'source_unavailable'
    r.level('a', '0.3')
    await settle(r)
    assert r.calls == [(r.siren.entity_id, 'on')]
    assert r.auto.alarm_groups_view()[0]['members'] == {'a': 'rearm_required', 'b': 'demanding'}
    r.level('b', '2')
    await settle(r)
    assert r.calls[-1] == (r.siren.entity_id, 'off')
    await r.auto.async_alarm_group('g', 'rearm_member', tank_id='a')
    await settle(r)
    assert r.calls == [(r.siren.entity_id, 'on'), (r.siren.entity_id, 'off'), (r.siren.entity_id, 'on')]


@pytest.mark.asyncio
async def test_store_write_failure_never_arms_or_sends_on(runtime, monkeypatch):
    r = runtime
    await select(r.auto, 'a')
    r.level('a', '0.5')
    monkeypatch.setattr(r.auto.store, 'async_save', AsyncMock())
    with pytest.raises(SettingsError, match='readback_required'):
        await r.auto.async_alarm_group('g', 'arm')
    await settle(r)
    assert r.calls == []
    assert not r.auto.alarm_groups_view()[0]['armed']


@pytest.mark.asyncio
async def test_failed_close_stays_off_only_and_accepts_late_report(runtime, monkeypatch):
    r = runtime
    await select(r.auto, 'a')
    r.level('a', '0.5')
    await r.auto.async_alarm_group('g', 'arm')
    await settle(r)
    r.reports.discard('off')
    monkeypatch.setattr(auto_module, 'CLOSE_SECONDS', 0.05)
    assert not await r.auto.async_close()
    assert (await r.auto._read())['alarm_outputs']['g']['row'] == registry_identity(r.siren)
    assert r.auto.alarm_groups_view()[0]['off_unconfirmed']
    r.hass.states.async_set(r.siren.entity_id, 'off')
    await settle(r)
    assert r.auto.alarm_groups_view()[0]['actual'] == 'off'
    assert not r.auto.alarm_groups_view()[0]['off_unconfirmed']
    with pytest.raises(SettingsError, match='entry_not_loaded'):
        await r.auto.async_alarm_group('g', 'arm')
    await r.auto.async_alarm_group('g', 'disarm')
    assert 'alarm_outputs' not in await r.auto._read()


@pytest.mark.asyncio
async def test_shared_alarm_fault_does_not_stop_healthy_refill(runtime):
    r = runtime
    await r.auto.async_close()
    r.auto.detach()
    r.auto.manual.detach()
    refill = r.registry.async_get_or_create('switch', 'test_probe', 'refill')
    r.hass.states.async_set(refill.entity_id, 'off')
    r.settings.zones[0]['tanks'][1].update(refill_switch=refill.entity_id, refill_switch_registry_id=refill.id)
    r.settings.tank_view = lambda _: {'alarm': [1, 0], 'high_alarm': [3, 0], 'refill': [1, 2]}
    auto = await r.start()
    await auto.async_set('b', True, lambda: None, cutoff_confirmed=True)
    await auto.async_alarm_group('g', 'arm')
    r.level('b', '0.4')
    await settle(r)
    assert sorted(r.calls) == sorted([(refill.entity_id, 'on'), (r.siren.entity_id, 'on')])
    r.hass.states.async_set(r.siren.entity_id, 'unavailable')
    await settle(r)
    assert r.calls[-1] == (r.siren.entity_id, 'off')
    assert r.hass.states.get(refill.entity_id).state == 'on'
    assert auto.alarm_groups_view()[0]['fault'] == 'output_unknown'


@pytest.mark.asyncio
async def test_core_stop_closes_the_group_and_clears_its_recovery_intent(runtime):
    r = runtime
    await select(r.auto, 'a')
    r.level('a', '0.5')
    await r.auto.async_alarm_group('g', 'arm')
    await settle(r)
    await r.hass.async_stop()
    assert r.calls == [(r.siren.entity_id, 'on'), (r.siren.entity_id, 'off')]
    saved = json.loads(Path(r.auto.store.path).read_text(encoding='utf8'))['data']
    assert 'alarm_outputs' not in saved
    assert saved['tanks']['a']['dirty'] is False
    assert not r.auto.alarm_groups_view()[0]['armed']


@pytest.mark.asyncio
async def test_clean_reload_restores_selection_without_group_arm(runtime):
    r = runtime
    await select(r.auto, 'a')
    r.level('a', '0.5')
    await r.auto.async_alarm_group('g', 'arm')
    await settle(r)
    assert await r.auto.async_close()
    r.auto.detach()
    r.auto.manual.detach()
    new = await r.start()
    await settle(r)
    assert new.snapshot('a')['enabled']
    assert new.alarm_groups_view()[0]['demanding'] == ['a']
    assert not new.alarm_groups_view()[0]['armed']
    assert r.calls == [(r.siren.entity_id, 'on'), (r.siren.entity_id, 'off')]
