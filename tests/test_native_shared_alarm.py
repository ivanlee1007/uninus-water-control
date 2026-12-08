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
