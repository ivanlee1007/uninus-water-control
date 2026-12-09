"""One shared alarm output exercised against a real isolated Home Assistant Core."""
import asyncio
from unittest.mock import patch

import pytest
import pytest_asyncio
from homeassistant.config_entries import ConfigEntries, ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er, frame

from custom_components.uninus_water_control import alarm_group, manual
from custom_components.uninus_water_control.inventory import DOMAIN, registry_identity


@pytest_asyncio.fixture
async def alarm(tmp_path):
    hass = HomeAssistant(str(tmp_path))
    frame.async_setup(hass)
    hass.config_entries = ConfigEntries(hass, {})
    await dr.async_load(hass)
    await er.async_load(hass)
    await hass.config_entries.async_initialize()
    entry = ConfigEntry(domain=DOMAIN, title='Shared alarm', source='user', version=1, minor_version=1,
                        discovery_keys={}, subentries_data=[], unique_id=None, data={}, options={})
    registry = er.async_get(hass)
    row = registry.async_get_or_create('switch', 'test_probe', 'siren', suggested_object_id='siren')
    hass.states.async_set(row.entity_id, 'off')
    calls, demands = [], set()
    started, release, feedback = asyncio.Event(), asyncio.Event(), {'off', 'on'}
    release.set()

    async def output(call):
        state = 'on' if call.service == 'turn_on' else 'off'
        calls.append((call.data['entity_id'], state))
        if state == 'on':
            started.set()
            await release.wait()
        if state in feedback:
            hass.states.async_set(call.data['entity_id'], state)

    hass.services.async_register('switch', 'turn_on', output)
    hass.services.async_register('switch', 'turn_off', output)
    await hass.async_start()
    raw = {'id': 'group', 'members': ['a', 'b'], 'output_registry_id': row.id,
           'output_identity': registry_identity(row), 'max_runtime_seconds': 60}
    owner = alarm_group.SharedAlarmOutput(hass, entry, raw, zones=lambda: [], demands=lambda: demands,
                                          authorized=lambda: True)
    owner.activate()
    try:
        yield owner, hass, row, calls, demands, started, release, feedback
    finally:
        release.set()
        feedback.add('off')
        await owner.async_close(hass.loop.time() + 3)
        await hass.async_stop()


@pytest.mark.asyncio
async def test_last_member_alone_controls_off(alarm):
    owner, hass, row, calls, demands, *_ = alarm
    demands.add('a')
    owner.reconcile()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert calls == []  # Persisted demand cannot arm a newly created owner.
    owner.arm()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert calls == [(row.entity_id, 'on')]
    demands.add('b')
    owner.reconcile()
    demands.remove('a')
    owner.reconcile()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert calls == [(row.entity_id, 'on')]
    assert owner.snapshot()['demanding'] == ['b']
    demands.clear()
    owner.reconcile()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert calls == [(row.entity_id, 'on'), (row.entity_id, 'off')]
    assert owner.snapshot()['actual'] == 'off'


@pytest.mark.asyncio
async def test_feedback_loss_latches_and_reset_does_not_rearm(alarm):
    owner, hass, row, calls, demands, *_ = alarm
    demands.add('a')
    owner.arm()
    await hass.async_block_till_done(wait_background_tasks=True)
    hass.states.async_set(row.entity_id, 'unavailable')
    await hass.async_block_till_done(wait_background_tasks=True)
    assert calls[-1] == (row.entity_id, 'off')
    assert owner.snapshot()['fault'] == 'output_unknown'
    assert owner.snapshot()['armed'] is False
    owner.reset()
    owner.reconcile()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert calls == [(row.entity_id, 'on'), (row.entity_id, 'off')]


@pytest.mark.asyncio
async def test_member_handoff_does_not_extend_runtime(alarm):
    owner, hass, row, calls, demands, *_ = alarm
    elapsed = []
    original = manual.async_call_later

    def timer(hass, seconds, callback_fn):
        if seconds == 60:
            elapsed.append(callback_fn)
        return original(hass, seconds, callback_fn)

    with patch.object(manual, 'async_call_later', timer):
        demands.add('a')
        owner.arm()
        await hass.async_block_till_done(wait_background_tasks=True)
        demands.clear()
        demands.add('b')
        owner.reconcile()
        assert len(elapsed) == 1
        elapsed[0](None)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert calls == [(row.entity_id, 'on'), (row.entity_id, 'off')]
        assert owner.snapshot()['fault'] == 'runtime_limit'


@pytest.mark.asyncio
async def test_inflight_on_gets_second_off_and_waits_for_feedback(alarm):
    owner, hass, row, calls, demands, started, release, feedback = alarm
    release.clear()
    demands.add('a')
    owner.arm()
    await asyncio.wait_for(started.wait(), timeout=3)
    demands.clear()
    owner.reconcile()
    await hass.async_block_till_done()
    assert calls[:2] == [(row.entity_id, 'on'), (row.entity_id, 'off')]
    feedback.discard('off')
    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert calls[:3] == [(row.entity_id, 'on'), (row.entity_id, 'off'), (row.entity_id, 'off')]
    assert owner.snapshot()['actual'] == 'on'
    with pytest.raises(HomeAssistantError):
        owner.reset()
    hass.states.async_set(row.entity_id, 'off')
    await hass.async_block_till_done()
    assert owner.snapshot()['actual'] == 'off'


@pytest.mark.asyncio
async def test_final_on_guard_reads_current_demand(alarm):
    owner, hass, row, calls, demands, *_ = alarm
    demands.add('a')
    owner.arm()
    demands.clear()  # Revoke before queued command dispatch, without a reconcile callback.
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (row.entity_id, 'on') not in calls


@pytest.mark.asyncio
async def test_failed_close_retains_owner_until_fresh_off(alarm):
    owner, hass, row, calls, demands, _, _, feedback = alarm
    demands.add('a')
    owner.arm()
    await hass.async_block_till_done(wait_background_tasks=True)
    feedback.discard('off')
    assert not await owner.async_close(hass.loop.time() + 0.1)
    assert owner.snapshot()['actual'] == 'on'
    assert owner.snapshot()['fault'] == 'restart_required'
    assert owner.snapshot()['armed'] is False
    with pytest.raises(HomeAssistantError):
        owner.arm()
    hass.states.async_set(row.entity_id, 'off')
    await hass.async_block_till_done()
    assert await owner.async_close(hass.loop.time() + 0.1)
    assert calls == [(row.entity_id, 'on'), (row.entity_id, 'off')]


@pytest.mark.asyncio
async def test_same_name_replacement_never_receives_old_owners_commands(alarm):
    owner, hass, row, calls, demands, *_ = alarm
    demands.add('a')
    owner.arm()
    await hass.async_block_till_done(wait_background_tasks=True)
    registry = er.async_get(hass)
    registry.async_remove(row.entity_id)
    hass.states.async_remove(row.entity_id)
    replacement = registry.async_get_or_create('switch', 'test_probe', 'replacement', suggested_object_id='siren')
    assert replacement.entity_id == row.entity_id and replacement.id != row.id
    hass.states.async_set(replacement.entity_id, 'on')
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not await owner.async_close(hass.loop.time() + 0.1)
    assert owner.snapshot()['actual'] == 'unknown'
    assert calls == [(row.entity_id, 'on')]


@pytest.mark.asyncio
async def test_late_on_after_close_deadline_invalidates_the_first_off_report(alarm):
    owner, hass, row, calls, demands, started, release, feedback = alarm
    release.clear()
    demands.add('a')
    owner.arm()
    await asyncio.wait_for(started.wait(), timeout=3)
    feedback.discard('on')  # The provider can execute the delayed ON without reporting it.
    assert not await owner.async_close(hass.loop.time() + 0.1)
    assert calls == [(row.entity_id, 'on'), (row.entity_id, 'off')]
    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert owner.snapshot()['actual'] == 'unknown'
    assert not await owner.async_close(hass.loop.time() + 0.1)
    assert calls == [(row.entity_id, 'on'), (row.entity_id, 'off')]
    # An unchanged OFF report is new evidence only after the pending ON completes.
    hass.states.async_set(row.entity_id, 'off')
    await hass.async_block_till_done()
    assert await owner.async_close(hass.loop.time() + 0.1)


@pytest.mark.asyncio
async def test_running_alarm_stops_when_topology_claims_the_same_relay(alarm):
    owner, hass, row, calls, demands, *_ = alarm
    demands.add('a')
    owner.arm()
    await hass.async_block_till_done(wait_background_tasks=True)
    with patch.object(owner, '_zones', return_value=[{'tanks': [{
        'id': 'conflict', 'refill_switch': row.entity_id, 'refill_switch_registry_id': row.id,
    }]}]):
        owner.reconcile()
        await hass.async_block_till_done(wait_background_tasks=True)
        assert calls == [(row.entity_id, 'on'), (row.entity_id, 'off')]
        assert owner.snapshot()['fault'] == 'output_binding_changed'
        assert owner.snapshot()['armed'] is False


@pytest.mark.asyncio
async def test_off_queued_before_deadline_can_recover_after_dispatch_expires(alarm):
    owner, hass, row, calls, demands, *_ = alarm
    demands.add('a')
    owner.arm()
    await hass.async_block_till_done(wait_background_tasks=True)
    gate = asyncio.Event()
    dispatch = manual.ManualRole._dispatch

    async def delayed(role, desired):
        if desired == 'off':
            await gate.wait()
        await dispatch(role, desired)

    with patch.object(manual.ManualRole, '_dispatch', delayed):
        try:
            assert not await owner.async_close(hass.loop.time() + 0.1)
        finally:
            gate.set()
        await hass.async_block_till_done(wait_background_tasks=True)
        assert calls == [(row.entity_id, 'on')]
        assert not await owner.async_close(hass.loop.time() + 0.1)
        hass.states.async_set(row.entity_id, 'off')
        await hass.async_block_till_done()
        assert await owner.async_close(hass.loop.time() + 0.1)


@pytest.mark.asyncio
async def test_real_member_levels_respect_eligibility_and_inclusive_thresholds(alarm):
    owner, hass, row, calls, *_ = alarm
    registry = er.async_get(hass)
    probe = registry.async_get_or_create('sensor', 'test_probe', 'probe_a')
    zones = [{'tanks': [{'id': 'a', 'level_sensor': probe.entity_id, 'level_sensor_registry_id': probe.id}]}]
    enabled = set()
    policy = {'alarm': (1,), 'high_alarm': (2,), 'low_alarm_enabled': True, 'high_alarm_enabled': True}
    tracker = alarm_group.SharedAlarmDemand(hass, ('a', 'b'), zones=lambda: zones,
                                            eligible=enabled.__contains__, policy=lambda _: policy,
                                            changed=owner.reconcile)
    try:
        with patch.object(owner, '_demands', tracker.demanding):
            tracker.reconcile()
            owner.arm()
            hass.states.async_set(probe.entity_id, '99', {'unit_of_measurement': 'cm'})
            await hass.async_block_till_done(wait_background_tasks=True)
            assert calls == []
            enabled.add('a')
            tracker.reconcile()
            await hass.async_block_till_done(wait_background_tasks=True)
            assert calls == [(row.entity_id, 'on')]
            # Inclusive bounds: recovery must be strictly between the thresholds.
            hass.states.async_set(probe.entity_id, '150', {'unit_of_measurement': 'cm'})
            await hass.async_block_till_done(wait_background_tasks=True)
            assert calls[-1] == (row.entity_id, 'off')
            hass.states.async_set(probe.entity_id, '199', {'unit_of_measurement': 'cm'})
            await hass.async_block_till_done(wait_background_tasks=True)
            assert len(calls) == 2
            hass.states.async_set(probe.entity_id, '201', {'unit_of_measurement': 'cm'})
            await hass.async_block_till_done(wait_background_tasks=True)
            assert calls[-1] == (row.entity_id, 'on')
            policy['high_alarm_enabled'] = False
            policy['low_alarm_enabled'] = False
            tracker.reconcile()
            await hass.async_block_till_done(wait_background_tasks=True)
            assert tracker.member_status()['a'] == 'inactive'
            assert calls == [(row.entity_id, state) for state in ('on', 'off', 'on', 'off')]
    finally:
        tracker.detach()


@pytest.mark.asyncio
async def test_member_source_loss_requires_rearm_without_silencing_healthy_peer(alarm):
    owner, hass, row, calls, *_ = alarm
    registry = er.async_get(hass)
    probes = {ident: registry.async_get_or_create('sensor', 'test_probe', f'probe_{ident}') for ident in ('a', 'b')}
    zones = [{'tanks': [{'id': ident, 'level_sensor': probe.entity_id, 'level_sensor_registry_id': probe.id}
                        for ident, probe in probes.items()]}]
    tracker = alarm_group.SharedAlarmDemand(hass, probes, zones=lambda: zones, eligible=lambda _: True,
                                            policy=lambda _: {'alarm': (1,)}, changed=owner.reconcile)

    def level(ident, value):
        hass.states.async_set(probes[ident].entity_id, value, {'unit_of_measurement': 'm'})

    try:
        with patch.object(owner, '_demands', tracker.demanding):
            tracker.reconcile()
            level('a', '0.8')
            level('b', '0.9')
            owner.arm()
            await hass.async_block_till_done(wait_background_tasks=True)
            assert owner.snapshot()['demanding'] == ['a', 'b']
            level('a', 'unavailable')
            level('a', '0.8')  # Recovery before callbacks finish must not erase the loss.
            await hass.async_block_till_done(wait_background_tasks=True)
            assert owner.snapshot()['demanding'] == ['b']
            assert tracker.member_status() == {'a': 'rearm_required', 'b': 'demanding'}
            assert calls == [(row.entity_id, 'on')]
            level('b', '1.5')  # Inclusive bound: recovery must exceed the threshold.
            await hass.async_block_till_done(wait_background_tasks=True)
            assert calls[-1] == (row.entity_id, 'off')
            tracker.rearm('a')
            await hass.async_block_till_done(wait_background_tasks=True)
            assert calls == [(row.entity_id, state) for state in ('on', 'off', 'on')]
    finally:
        tracker.detach()


@pytest.mark.asyncio
async def test_member_demand_qualifies_after_the_configured_delay(alarm):
    owner, hass, row, calls, *_ = alarm
    registry = er.async_get(hass)
    probe = registry.async_get_or_create('sensor', 'test_probe', 'probe_delay')
    zones = [{'tanks': [{'id': 'a', 'level_sensor': probe.entity_id, 'level_sensor_registry_id': probe.id}]}]
    tracker = alarm_group.SharedAlarmDemand(hass, ('a',), zones=lambda: zones, eligible=lambda _: True,
                                            policy=lambda _: {'alarm': (1, 1)}, changed=owner.reconcile)
    try:
        with patch.object(owner, '_demands', tracker.demanding):
            tracker.reconcile()
            owner.arm()
            hass.states.async_set(probe.entity_id, '0.5', {'unit_of_measurement': 'm'})
            await hass.async_block_till_done(wait_background_tasks=True)
            # Qualification is running: no demand and no output yet.
            assert tracker.demanding() == set()
            assert calls == []

            async def qualified():
                while not tracker.demanding():
                    await asyncio.sleep(0.02)

            await asyncio.wait_for(qualified(), 3)
            await hass.async_block_till_done(wait_background_tasks=True)
            assert calls == [(row.entity_id, 'on')]
            # Recovery releases the demand immediately.
            hass.states.async_set(probe.entity_id, '1.5', {'unit_of_measurement': 'm'})
            await hass.async_block_till_done(wait_background_tasks=True)
            assert tracker.demanding() == set()
            assert calls == [(row.entity_id, 'on'), (row.entity_id, 'off')]
    finally:
        tracker.detach()


@pytest.mark.asyncio
@pytest.mark.parametrize('scenario', ['queued_on', 'idle_loss', 'immediate_rearm', 'changed_identity', 'restored_identity'])
async def test_source_event_order_and_exact_identity(alarm, scenario):
    owner, hass, row, calls, *_ = alarm
    registry = er.async_get(hass)
    probe = registry.async_get_or_create('sensor', 'test_probe', 'probe_a')
    zones = [{'tanks': [{'id': 'a', 'level_sensor': probe.entity_id, 'level_sensor_registry_id': probe.id}]}]
    tracker = alarm_group.SharedAlarmDemand(hass, ('a',), zones=lambda: zones,
                                            eligible=lambda _: True, policy=lambda _: {'alarm': (1,)},
                                            changed=owner.reconcile)

    def level(value):
        hass.states.async_set(probe.entity_id, value, {'unit_of_measurement': 'm'})

    try:
        with patch.object(owner, '_demands', tracker.demanding):
            tracker.reconcile()
            if scenario == 'changed_identity':
                level('0.8')
                registry.async_update_entity(probe.entity_id, new_unique_id='different_probe')
                owner.arm()
                with pytest.raises(HomeAssistantError):
                    tracker.rearm('a')
                expected, status = [], 'source_unavailable'
            elif scenario == 'restored_identity':
                level('1.2')
                owner.arm()
                registry.async_update_entity(probe.entity_id, new_unique_id='different_probe')
                level('0.8')
                registry.async_update_entity(probe.entity_id, new_unique_id=probe.unique_id)
                await hass.async_block_till_done(wait_background_tasks=True)
                assert (row.entity_id, 'on') not in calls
                with pytest.raises(HomeAssistantError):
                    tracker.rearm('a')
                expected, status = [], 'source_unavailable'
            else:
                if scenario != 'idle_loss':
                    level('0.8')
                owner.arm()
                if scenario == 'idle_loss':
                    level('1.2')
                level('unavailable')
                level('0.8')
                if scenario == 'immediate_rearm':
                    tracker.rearm('a')
                # Fencing an already queued ON may issue protective OFF, but
                # no physical ON is allowed without a fresh deliberate rearm.
                expected, status = {
                    'queued_on': ([(row.entity_id, 'off')], 'rearm_required'),
                    'idle_loss': ([(row.entity_id, 'on')], 'demanding'),
                    'immediate_rearm': ([(row.entity_id, 'off'), (row.entity_id, 'on')], 'demanding'),
                }[scenario]
            await hass.async_block_till_done(wait_background_tasks=True)
            assert calls == expected
            assert tracker.member_status()['a'] == status
    finally:
        tracker.detach()
