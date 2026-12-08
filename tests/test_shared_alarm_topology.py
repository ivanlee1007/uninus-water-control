"""Shared alarm topology preserves one physical owner and legacy shape."""
from copy import deepcopy

import pytest

from custom_components.uninus_water_control.settings import SettingsError, _number, _pair
from custom_components.uninus_water_control.topology_lifecycle import validate_topology

ZONE = '1' * 32
A = '2' * 32
B = '3' * 32
GROUP = '4' * 32
OUTPUT = '5' * 32


def topology():
    return {'zones': [{'id': ZONE, 'name': 'Zone A', 'tanks': [
        {'id': A, 'name': 'A', 'level_sensor': 'sensor.a', 'refill_switch': None, 'alarm_switch': None},
        {'id': B, 'name': 'B', 'level_sensor': 'sensor.b', 'refill_switch': None, 'alarm_switch': None},
    ]}], 'manual': {}, 'display_scales_m': {}}


def group():
    return {'id': GROUP, 'name': '共用告警', 'members': [A, B], 'output': 'switch.siren',
            'output_registry_id': OUTPUT, 'output_identity': None, 'max_runtime_seconds': 60}


def validate(raw):
    return validate_topology(raw, _pair, _number)


def test_two_tanks_share_one_uncommissioned_physical_output():
    raw = topology() | {'alarm_groups': [group()]}
    before = deepcopy(raw)
    assert validate(raw) == before
    assert raw == before


def test_legacy_topology_does_not_gain_group_fields():
    raw = topology()
    assert validate(raw) == raw
    assert 'alarm_groups' not in raw


def test_commissioning_proof_belongs_to_exact_registry_id():
    proof = [OUTPUT, 'switch', 'mqtt', None, None, 'siren-unique']
    assert validate(topology() | {'alarm_groups': [group() | {'output_identity': proof}]})
    with pytest.raises(SettingsError):
        validate(topology() | {'alarm_groups': [group() | {'output_identity': [B, *proof[1:]]}]})


@pytest.mark.parametrize('field,value', [
    ('members', []), ('members', [A, A]), ('members', [A, ZONE]),
    ('members', [{'id': A}]), ('output', 'sensor.siren'),
    ('max_runtime_seconds', True), ('max_runtime_seconds', 301),
])
def test_invalid_group_is_rejected(field, value):
    with pytest.raises(SettingsError):
        validate(topology() | {'alarm_groups': [group() | {field: value}]})


@pytest.mark.parametrize('output,registry_id', [('switch.siren', None), ('switch.renamed', OUTPUT)])
def test_group_cannot_reuse_a_refill_output(output, registry_id):
    raw = topology() | {'alarm_groups': [group()]}
    tank = raw['zones'][0]['tanks'][0]
    tank['refill_switch'] = output
    if registry_id is not None:
        tank['refill_switch_registry_id'] = registry_id
    with pytest.raises(SettingsError):
        validate(raw)


def test_member_cannot_keep_a_different_dedicated_alarm():
    raw = topology() | {'alarm_groups': [group()]}
    raw['zones'][0]['tanks'][0]['alarm_switch'] = 'switch.other'
    with pytest.raises(SettingsError):
        validate(raw)


def test_membership_cannot_overlap_between_groups():
    other = group() | {'id': '6' * 32, 'output': 'switch.other', 'output_registry_id': '7' * 32}
    with pytest.raises(SettingsError):
        validate(topology() | {'alarm_groups': [group(), other]})


def test_switch_cannot_be_owned_by_two_groups_even_with_distinct_members_and_names():
    other = group() | {'id': '6' * 32, 'members': [B], 'output': 'switch.renamed'}
    with pytest.raises(SettingsError):
        validate(topology() | {'alarm_groups': [group() | {'members': [A]}, other]})
