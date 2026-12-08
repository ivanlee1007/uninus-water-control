"""Enrollment witness and private topology validation; no Core Store access."""
from collections.abc import Mapping
from copy import deepcopy
from uuid import uuid4

from homeassistant.core import callback, valid_entity_id
from homeassistant.util.hass_dict import HassKey

from .inventory import AUTO_REFILL_CUTOFF, DISPLAY_SCALES, DOMAIN, legacy_inventory

MARK = 'topology_enrollment'
VERSION = 2
MAX_RUNTIME_SECONDS = {'refill': 1800, 'alarm': 300}
ALARM_GROUPS = 'alarm_groups'
_BOOT_FENCE: HassKey[dict[str, str]] = HassKey(f'{DOMAIN}.topology_boot_fence')


def _uuid(value):
    return type(value) is str and len(value) == 32 and all(c in '0123456789abcdef' for c in value)


def witness(entry):
    return entry.data.get(MARK)


def valid_witness(value):
    return (type(value) is dict and value.keys() == {'phase', 'token'}
            and value['phase'] in ('requested', 'owned') and _uuid(value['token']))


def fenced(hass, entry):
    return enrollment_fence(hass, entry) is not None


def enrollment_fence(hass, entry):
    return hass.data.get(_BOOT_FENCE, {}).get(entry.entry_id)


@callback
def fence_enrollment(hass, entry, reason='topology_restart_required'):
    hass.data.setdefault(_BOOT_FENCE, {})[entry.entry_id] = reason


@callback
def _advance(hass, entry, value):
    # Latch before the public in-memory update, even if Core later fails to
    # persist it. No reload in this process is a durability acknowledgment.
    fence_enrollment(hass, entry)
    hass.config_entries.async_update_entry(entry, data=entry.data | {MARK: value})


@callback
def request_enrollment(hass, entry):
    _advance(hass, entry, {'phase': 'requested', 'token': uuid4().hex})


@callback
def mark_owned(hass, entry, requested):
    _advance(hass, entry, requested | {'phase': 'owned'})


def legacy_topology(entry):
    return deepcopy({'zones': legacy_inventory(entry), 'manual': entry.options.get('manual') or {},
                     DISPLAY_SCALES: entry.data.get(DISPLAY_SCALES, {})})


def labels_only(before, after):
    """Only labels may change; retain all bindings, proofs, and ordering."""
    def strip_labels(zones):
        return [{k: v for k, v in zone.items() if k != 'name'} | {
            'tanks': [{k: v for k, v in tank.items() if k != 'name'} for tank in zone['tanks']]
        } for zone in zones]

    return strip_labels(before) == strip_labels(after)


def manual_rows(manual):
    """Read legacy singleton and multi-tank control records without changing disk."""
    if not isinstance(manual, Mapping) or not manual:
        return {}
    if isinstance(manual.get('by_tank'), Mapping):
        return manual['by_tank']
    if isinstance(ident := manual.get('tank_id'), str):
        return {ident: {name: manual[name] for name in MAX_RUNTIME_SECONDS if name in manual}}
    return {}


def pack_manual(rows):
    """Retain the existing on-disk shape when only one tank is configured."""
    if len(rows) == 1:
        ident, bindings = next(iter(rows.items()))
        return {'tank_id': ident, **bindings}
    return {'by_tank': rows} if rows else {}


def protected_manual_tanks(zones, manual):
    return set(manual_rows(manual)) | {tank['id'] for zone in zones for tank in zone['tanks']
                                       if AUTO_REFILL_CUTOFF in tank}


def _valid_output_identity(proof, ident):
    return (type(proof) is list and len(proof) == 6 and proof[1] == 'switch'
            and _uuid(proof[0]) and proof[0] == ident
            and all(type(proof[i]) is str and proof[i] for i in (2, 5))
            and all(proof[i] is None or type(proof[i]) is str for i in (3, 4)))


def _validate_alarm_groups(groups, tanks):
    from .settings import _fields, _invalid

    if type(groups) is not list:
        _invalid()
    ids, members, outputs, names = set(), set(), set(), set()
    tank_outputs = [(tank[field], tank.get(f'{field}_registry_id'))
                    for tank in tanks.values() for field in ('refill_switch', 'alarm_switch') if tank[field]]
    fields = ('id', 'name', 'members', 'output', 'output_registry_id', 'output_identity', 'max_runtime_seconds')
    for group in groups:
        _fields(group, fields, fields)
        ident, name = group['id'], group['name']
        output, row = group['output'], group['output_registry_id']
        proof, seconds = group['output_identity'], group['max_runtime_seconds']
        if (not _uuid(ident) or ident in ids or type(name) is not str or not name.strip()
                or len(name) > 128 or type(output) is not str or not valid_entity_id(output)
                or not output.startswith('switch.') or not _uuid(row) or row in outputs or output in names
                or (proof is not None and not _valid_output_identity(proof, row))
                or type(seconds) is not int or not 1 <= seconds <= MAX_RUNTIME_SECONDS['alarm']):
            _invalid()
        if any(other == row or (other is None and saved == output) for saved, other in tank_outputs):
            _invalid()
        ids.add(ident)
        outputs.add(row)
        names.add(output)
        if type(group['members']) is not list or not group['members']:
            _invalid()
        for member in group['members']:
            if (not _uuid(member) or member in members or member not in tanks
                    or tanks[member]['alarm_switch'] is not None):
                _invalid()
            members.add(member)


def validate_topology(topology, pair, number):
    """Validate every runtime-consumed field before projecting owned data."""
    from .settings import BINDINGS, LEGACY_PAIRS, _fields, _invalid

    fields = ('zones', 'manual', DISPLAY_SCALES)
    _fields(topology, (*fields, ALARM_GROUPS), fields)
    zones = topology['zones']
    if type(zones) is not list or not zones:
        _invalid()
    zone_ids, tanks = set(), {}
    threshold_keys = {key for keys in LEGACY_PAIRS.values() for key in keys}
    binding_ids = tuple(f'{key}_registry_id' for key in BINDINGS)
    for zone in zones:
        _fields(zone, ('id', 'name', 'tanks'), ('id', 'name', 'tanks'))
        if (not _uuid(zone['id']) or zone['id'] in zone_ids or type(zone['name']) is not str
                or not zone['name'].strip() or type(zone['tanks']) is not list or not zone['tanks']):
            _invalid()
        zone_ids.add(zone['id'])
        for tank in zone['tanks']:
            required = ('id', 'name', *BINDINGS)
            _fields(tank, (*required, *binding_ids, 'thresholds', AUTO_REFILL_CUTOFF), required)
            if (not _uuid(tank['id']) or tank['id'] in tanks or type(tank['name']) is not str
                    or not tank['name'].strip()):
                _invalid()
            tanks[tank['id']] = tank
            for field, domain in zip(BINDINGS, ('sensor', 'switch', 'switch'), strict=True):
                name = tank[field]
                if name is None and domain == 'switch':
                    if f'{field}_registry_id' in tank:
                        _invalid()
                    continue
                if type(name) is not str or not valid_entity_id(name) or name.partition('.')[0] != domain:
                    _invalid()
                if f'{field}_registry_id' in tank and not _uuid(tank[f'{field}_registry_id']):
                    _invalid()
            if AUTO_REFILL_CUTOFF in tank and not _valid_output_identity(
                tank[AUTO_REFILL_CUTOFF], tank.get('refill_switch_registry_id')
            ):
                _invalid()
            thresholds = _fields(tank.get('thresholds', {}), threshold_keys)
            for kind, keys in LEGACY_PAIRS.items():
                if any(key in thresholds for key in keys):
                    if not all(key in thresholds for key in keys):
                        _invalid()
                    pair(kind, [thresholds[key] for key in keys], stored=True)
    scales = topology[DISPLAY_SCALES]
    if type(scales) is not dict or any(not _uuid(key) or not number(scale, stored=True) or scale <= 0
                                      for key, scale in scales.items()):
        _invalid()
    manual = _fields(topology['manual'], ('tank_id', 'refill', 'alarm', 'by_tank'))
    if 'by_tank' in manual:
        if set(manual) != {'by_tank'} or type(manual['by_tank']) is not dict or not manual['by_tank']:
            _invalid()
    elif manual and not _uuid(manual.get('tank_id')):
        _invalid()
    for ident, roles in manual_rows(manual).items():
        if not _uuid(ident) or (tank := tanks.get(ident)) is None:
            _invalid()
        for role, raw in _fields(roles, MAX_RUNTIME_SECONDS).items():
            fields = ('output', 'source', 'cutoff_confirmed', 'max_runtime_seconds')
            binding = _fields(raw, (*fields, 'output_identity'), fields)
            if (not _uuid(binding['output']) or binding['output'] != tank.get(f'{role}_switch_registry_id')
                    or binding['cutoff_confirmed'] is not True or type(binding['max_runtime_seconds']) is not int
                    or not 1 <= binding['max_runtime_seconds'] <= MAX_RUNTIME_SECONDS[role]
                    or ('output_identity' in binding and not _valid_output_identity(
                        binding['output_identity'], binding['output']))):
                _invalid()
            source = binding['source']
            if role == 'refill':
                if not _uuid(source) or source != tank.get('level_sensor_registry_id'):
                    _invalid()
            elif source is not None:
                _invalid()
    if ALARM_GROUPS in topology:
        _validate_alarm_groups(topology[ALARM_GROUPS], tanks)
    return topology
