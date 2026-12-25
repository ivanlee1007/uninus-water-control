"""Entry-owned, opt-in automatic control with exact registry binding leases."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from decimal import Decimal
import inspect
import json
import logging
from pathlib import Path

from homeassistant.const import EVENT_HOMEASSISTANT_STARTED, EVENT_HOMEASSISTANT_STOP, STATE_OFF, STATE_ON
from homeassistant.core import Context, CoreState, callback, valid_entity_id
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.storage import Store

from .alarm_group import SharedAlarmDemand, SharedAlarmOutput, alarm_active, alarm_side_delay, alarm_thresholds
from .manual import (
    CLOSE_SECONDS, DEFAULT_SECONDS, ROLES, Binding, ManualRole, manual_binding, manual_bindings, output_conflicts, output_row,
    source_conflicts,
)
from .settings import BINDINGS, REFILL_DELAY, SettingsError
from .sensor import _threshold_level_metres
from .topology_lifecycle import ALARM_GROUPS, MAX_RUNTIME_SECONDS, manual_rows, witness
from .inventory import AUTO_REFILL_CUTOFF, DOMAIN, is_farm_entry, is_zone_entry, registry_identity

_LOGGER = logging.getLogger(__name__)
_UNREAD = object()


def refill_output(registry, zones, tank):
    """Resolve only the tank's exact, exclusive, currently usable refill output."""
    ident = tank.get('refill_switch_registry_id')
    if (ident and (row := output_row(registry, ident)) is not None
            and not output_conflicts(registry, zones, tank['id'], 'refill', row)):
        return row
    return None


def _tanks(zones):
    return {tank['id']: tank for zone in zones for tank in zone['tanks']}


def _saved(tank):
    return [tank.get(f'{field}_registry_id') for field in BINDINGS]


def _valid_row(row, domain):
    return (type(row) is list and len(row) == 6 and row[1] == domain
            and all(type(row[i]) is str and row[i] for i in (0, 1, 2, 5))
            and all(row[i] is None or type(row[i]) is str for i in (3, 4)))


def _read(path, key):
    try:
        with Path(path).open(encoding='utf8') as stream:
            image = json.load(stream)
    except FileNotFoundError:
        return None
    if image['key'] != key or image['version'] != 1 or image['minor_version'] != 1:
        raise ValueError('invalid automatic Store envelope')
    return image['data']


class AutoController:
    """Persist selection and hold all old targets until their OFF is confirmed."""

    def __init__(self, hass, entry, settings, manual):
        self.hass = hass
        self.entry = entry
        self.options = entry.options
        self.settings = settings
        self.manual = manual
        self.registry = er.async_get(hass)
        self.store = Store(hass, 1, f'{DOMAIN}.auto.{entry.entry_id}', private=True, atomic_writes=True)
        self._image = {}
        self._policies = {}
        self._closures = {}
        self._disk_image = self._write_candidate = _UNREAD
        self._leases = {}
        self._closing = {}
        self._alarm_groups = {}
        self._alarm_intents = {}
        self._alarm_member_bindings = {}
        self._listeners = {}
        self._unsubs = []
        self._lock = asyncio.Lock()
        self._available = True
        self.retiring = True
        self.shutdown_deadline = None
        self._boot_task = None

    async def _read(self):
        return await self.hass.async_add_executor_job(_read, self.store.path, self.store.key)

    async def async_initialize(self):
        """Load identity and mode before taking observation or service ownership."""
        try:
            data = await self._read()
            if data is None:
                self._disk_image = None
                return
            if type(data) is not dict or set(data) - {'policies', 'closures', 'alarm_outputs'} != {
                'entry_id', 'enrollment', 'tanks'
            }:
                raise ValueError('invalid automatic Store data')
            if data['entry_id'] != self.entry.entry_id or type(data['tanks']) is not dict:
                raise ValueError('invalid automatic Store owner')
            policies = data.get('policies', {})
            if (type(policies) is not dict or any(type(key) is not str or type(flags) is not dict
                    or set(flags) != set(ROLES) or any(type(value) is not bool for value in flags.values())
                    for key, flags in policies.items())):
                raise ValueError('invalid automatic output policy')
            output_ids = set()
            for ident, record in data['tanks'].items():
                if (type(ident) is not str or type(record) is not dict
                        or set(record) - {'cutoff_confirmed', 'shared_alarm_member'} != {'rows', 'dirty'}
                        or ('shared_alarm_member' in record and record['shared_alarm_member'] is not True)
                        or type(record.get('cutoff_confirmed', False)) is not bool
                        or type(record['dirty']) is not bool or type(record['rows']) is not list
                        or len(record['rows']) != len(BINDINGS)
                        or (record['rows'][0] is None and (any(record['rows'][1:]) or ident not in policies
                                                           or any(policies[ident].values())))
                        or (all(row is None for row in record['rows'][1:])
                            and ident not in policies and not record.get('shared_alarm_member'))):
                    raise ValueError('invalid automatic binding record')
                for index, row in enumerate(record['rows']):
                    if row is None:
                        continue
                    if not _valid_row(row, 'sensor' if index == 0 else 'switch'):
                        raise ValueError('invalid automatic registry identity')
                    if index > 0:
                        if ident in policies and not policies[ident][ROLES[index - 1]]:
                            raise ValueError('disabled output in automatic binding record')
                        if row[0] in output_ids:
                            raise ValueError('shared automatic output in Store')
                        output_ids.add(row[0])
            closures = data.get('closures', {})
            if type(closures) is not dict or any(
                    type(record) is not dict or set(record) != {'tank', 'role', 'row'}
                    or type(record['tank']) is not str or not record['tank']
                    or record['role'] not in ROLES or not _valid_row(record['row'], 'switch')
                    or ident != record['row'][0] or ident in output_ids for ident, record in closures.items()):
                raise ValueError('invalid automatic closure intent')
            intents = data.get('alarm_outputs', {})
            if type(intents) is not dict:
                raise ValueError('invalid shared alarm closure intent')
            output_ids.update(closures)
            for ident, record in intents.items():
                if (type(ident) is not str or not ident or type(record) is not dict
                        or set(record) != {'row', 'seconds', 'entity_id'} or not _valid_row(record['row'], 'switch')
                        or type(record['entity_id']) is not str or not record['entity_id'].startswith('switch.')
                        or not valid_entity_id(record['entity_id'])
                        or record['row'][0] in output_ids or type(record['seconds']) is not int
                        or not 1 <= record['seconds'] <= MAX_RUNTIME_SECONDS['alarm']):
                    raise ValueError('invalid shared alarm closure intent')
                output_ids.add(record['row'][0])
            self._alarm_intents = intents
            self._policies, self._closures = policies, closures
            self._image = data['tanks']
            self._disk_image = data
            for ident, record in self._image.items():
                lease = self._claim(ident, record['rows'])
                lease.tripped = (record['dirty'] or data['enrollment'] != self.settings.enrollment
                                 or (lease.rows[1] is not None and record.get('cutoff_confirmed') is not True))
            for record in closures.values():
                self._claim_closure(record)
        except (KeyError, TypeError, ValueError, OSError):
            self._available = False
            _LOGGER.error('Automatic water control data unavailable; no automatic ON is authorized')

    def _storage_unknown(self):
        self._available = False
        for lease in self._leases.values():
            lease.tripped = True
        self.reconcile()

    async def _read_known(self, *, recovering=False):
        """Never merge or overwrite a Store image we did not load or attempt."""
        try:
            observed = await self._read()
            if observed == self._disk_image or (recovering and observed == self._write_candidate):
                return observed
        except (KeyError, TypeError, ValueError, OSError) as err:
            self._storage_unknown()
            raise SettingsError('readback_required') from err
        self._storage_unknown()
        raise SettingsError('readback_required')

    async def async_verify_mode(self):
        async with self._lock:
            if self._available:
                try:
                    await self._read_known()
                except SettingsError:
                    pass  # GET and the level entity expose unknown until explicit recovery.
            return self._available

    async def _persist(self, image, enrollment, *, policies=None, closures=None, alarm_intents=None,
                       policy_cutover=False, defer_on_stop=False):
        data = {'entry_id': self.entry.entry_id, 'enrollment': enrollment, 'tanks': image}
        policies = self._policies if policies is None else policies
        closures = self._closures if closures is None else closures
        alarm_intents = self._alarm_intents if alarm_intents is None else alarm_intents
        if policies:
            data['policies'] = policies
        if closures:
            data['closures'] = closures
        if alarm_intents:
            data['alarm_outputs'] = alarm_intents
        self._write_candidate = data
        try:
            try:
                await self.store.async_save(data)
                if defer_on_stop and self.hass.state is CoreState.stopping:
                    # Core writes Stores in FINAL_WRITE, after STOP listeners.
                    # Keep the last independently verified image in memory.
                    return
            except Exception:
                if not policy_cutover:
                    raise
                # The Store may fail before or after physical replacement.
                # Decide from independent readback, not from its exception.
            observed = await self._read()
        except Exception as err:
            self._storage_unknown()
            raise SettingsError('readback_required') from err
        if observed != data:
            if policy_cutover and observed == self._disk_image:
                # The old policy stayed durable. Keep only the selected roles
                # fenced OFF for an explicit retry; do not trip healthy peers.
                self._write_candidate = _UNREAD
            else:
                self._storage_unknown()
            raise SettingsError('readback_required')
        self._disk_image = data
        self._write_candidate = _UNREAD
        self._alarm_intents = alarm_intents
        if not policy_cutover:
            self._image = image
            self._policies = policies
            self._closures = closures

    @callback
    def activate(self):
        self.retiring = False
        self._unsubs = [
            self.hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, self._registry_changed),
            self.hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, self._on_stop),
            self.hass.bus.async_listen(EVENT_HOMEASSISTANT_STARTED, self._started),
        ]
        self.reconcile()
        self._started()

    @callback
    def _started(self, _event=None):
        if self.hass.is_running and self._boot_task is None and self._leases:
            self._boot_task = self.entry.async_create_task(self.hass, self._resume(), 'water automatic startup')

    async def _resume(self):
        async with self._lock:
            if self.retiring or not self._available:
                return
            leases = [lease for lease in self._leases.values()
                      if not lease.armed and not lease.tripped and not lease.suspended and lease.binding_valid()]
            if not leases:
                return
            # Fail closed on a crash, power loss or safety trip: only a clean
            # shutdown may clear this marker without explicit disable/enable.
            image = self._image | {lease.tank_id: self._image[lease.tank_id] | {'dirty': True} for lease in leases}
            try:
                await self._read_known()
                await self._persist(image, self._disk_image['enrollment'])
            except SettingsError:
                return
            if not self.retiring:
                for lease in leases:
                    lease.armed = True
            self.reconcile()

    @callback
    def _registry_changed(self, _event):
        self.reconcile()

    @callback
    def reconcile(self):
        self._sync_alarm_groups()
        for lease in (*self._closing.values(), *self._leases.values()):
            lease.observe()
        for group, demand, owner in self._alarm_groups.values():
            demand.reconcile()
            owner.reconcile()
        for ident in tuple(self._listeners):
            self._publish(ident)

    @callback
    def _publish(self, ident):
        for listener in tuple(self._listeners.get(ident, ())):
            listener()

    def subscribe(self, tank_id, callback):
        listeners = self._listeners.setdefault(tank_id, set())
        listeners.add(callback)
        def unsubscribe():
            listeners.discard(callback)
            if not listeners and self._listeners.get(tank_id) is listeners:
                self._listeners.pop(tank_id)
        return unsubscribe

    def _requires_cutoff(self, tank, *, check_selection=True):
        if tank is None or not self.policy(tank['id'])['refill']:
            return False
        if ((proof := tank.get(AUTO_REFILL_CUTOFF)) is not None
                and (row := refill_output(self.registry, self.settings.zones, tank)) is not None
                and proof == registry_identity(row)):
            return False
        ident = tank['id']
        if check_selection and self._available:
            # Older confirmations belong only to this exact retained selection.
            record = self._image.get(ident)
            lease = self._leases.get(ident)
            if (record and record.get('cutoff_confirmed') is True and lease and lease.binding_valid()
                    and self._disk_image['enrollment'] == self.settings.enrollment == witness(self.entry)):
                return False
        role = self.manual.roles.get((ident, 'refill'))
        saved = manual_rows(self.settings.manual).get(ident, {})
        return not (role is not None and role.binding == manual_binding(tank, 'refill', saved.get('refill'))
                    and role.output_safe() and role.source() is not None)

    def manual_start_allowed(self, role):
        return self._available and not self._group_claims(role.binding.output) and not any(
            owned.binding.output == role.binding.output for lease in (*self._leases.values(), *self._closing.values())
            for owned in lease.roles.values()
        )

    def manual_reload_safe(self):
        # A native reload may otherwise resume a previously selected automatic ON.
        return self._available and not self._alarm_intents and all(
            not owner.armed and owner.can_release for _, _, owner in self._alarm_groups.values()
        ) and not any(
            any(lease.rows[1:]) for lease in (*self._leases.values(), *self._closing.values())
        )

    def _topology(self):
        return getattr(self.settings, 'topology', None) or {}

    def _configured_groups(self):
        # Zone entries source their groups from native Options; legacy entries
        # keep the CAS topology image. Both arrive through one validated read.
        return {group['id']: group for group in self.settings.alarm_groups}

    def _member_group(self, ident):
        return next((g for g in self._configured_groups().values() if ident in g['members']), None)

    def _local_group_claims(self, output, entity_id):
        def matches(ident, saved_name):
            return output == ident or (saved_name == entity_id and self.registry.async_get(ident) is None)

        return any(matches(group['output_registry_id'], group['output'])
                   for group in (*self._configured_groups().values(), *(g for g, _, _ in self._alarm_groups.values()))) or any(
            matches(record['row'][0], record['entity_id']) for record in self._alarm_intents.values())

    def _other_entries(self):
        manager = self.hass.config_entries
        return () if manager is None else tuple(entry for entry in manager.async_entries(DOMAIN)
                                                 if entry is not self.entry)

    def _group_claims(self, output):
        row = self.registry.async_get(output)
        entity_id = row.entity_id if row else None
        if self._local_group_claims(output, entity_id):
            return True
        return any((peer := getattr(getattr(entry, 'runtime_data', None), 'auto', None)) is not None
                   and peer._local_group_claims(output, entity_id) for entry in self._other_entries())

    def _peer_group_claims(self, output):
        """True when another loaded entry already claims this output row.

        A legacy installation admits exactly one group owner, so any peer
        entry blocks; a zone entry coexists with peer zones and is blocked
        only by a peer that actually claims this exact output.
        """
        row = self.registry.async_get(output)
        entity_id = row.entity_id if row else None
        return any((peer := getattr(getattr(entry, 'runtime_data', None), 'auto', None)) is not None
                   and peer._local_group_claims(output, entity_id) for entry in self._other_entries())

    def _alarm_member_eligible(self, ident):
        if is_farm_entry(self.entry):
            # A farm member qualifies only while its owning zone entry is
            # loaded (D7), the level source is a valid enabled sensor, and the
            # member sits in one of this farm's groups. Thresholds and enable
            # flags come from the owning zone's policy via _group_member_policy,
            # never a farm-local copy (D5).
            peer = self._farm_peer_runtime(ident)
            return bool(self._available and not self.retiring and not self.manual.restart_required
                        and self.options is self.entry.options
                        and peer is not None
                        and self.policy(ident)["alarm"]
                        and (tank := _tanks(peer.settings.zones).get(ident))
                        and tank.get("level_sensor_registry_id")
                        and (source := self.registry.async_get(tank["level_sensor_registry_id"])) is not None
                        and source.domain == "sensor" and not source.disabled_by)
        if is_zone_entry(self.entry):
            # Zone entries carry no automatic leases: a member qualifies
            # through its own subentry binding, and the group's physical
            # safety stays in SharedAlarmOutput's commissioned role plus the
            # binding checks in _alarm_authorized.
            tank = _tanks(self.settings.zones).get(ident)
            return bool(self._available and not self.retiring and not self.manual.restart_required
                        and self.options is self.entry.options and tank
                        and tank.get('level_sensor_registry_id')
                        and (source := self.registry.async_get(tank['level_sensor_registry_id'])) is not None
                        and source.domain == 'sensor' and not source.disabled_by
                        and self.policy(ident)['alarm'])
        lease = self._leases.get(ident)
        tank = _tanks(self.settings.zones).get(ident)
        return bool(self._available and not self.retiring and not self.manual.restart_required
                    and not self.settings.topology_busy and witness(self.entry) == self.settings.enrollment
                    and self.options is self.entry.options and ident in self._image
                    and tank and lease and lease.armed and not lease.tripped and not lease.suspended
                    and (source := lease.source()) is not None and source.id == tank.get('level_sensor_registry_id')
                    and self.policy(ident)['alarm'])

    @callback
    def _alarm_member_changed(self, ident):
        for group, demand, _ in self._alarm_groups.values():
            if ident in group['members']:
                demand.reconcile()

    @staticmethod
    def _alarm_signature(group):
        return (group['output_registry_id'], group['output_identity'], group['max_runtime_seconds'],
                frozenset(group['members']))

    @staticmethod
    def _member_bindings(group, zones):
        return {tank['id']: tank.get('level_sensor_registry_id') or tank.get('level_sensor')
                for tank in _tanks(zones).values() if tank['id'] in group['members']}

    def _farm_peer_runtime(self, tank_id):
        """The owning zone entry's runtime for a farm member tank, or None.

        A farm member resolves to the loaded zone entry that owns its tank
        subentry. When that entry is unloaded or retiring the member is simply
        absent, so the group keeps running on its remaining eligible members.
        """
        for entry in self._other_entries():
            if not is_zone_entry(entry):
                continue
            owner = getattr(entry, "runtime_data", None)
            if owner is None or getattr(owner, "retiring", True):
                continue
            if _tanks(owner.settings.zones).get(tank_id) is not None:
                return owner
        return None

    def _farm_member_zones(self):
        """Merged zone records from every loaded zone entry; farm members span zones."""
        zones = []
        for entry in self._other_entries():
            if not is_zone_entry(entry):
                continue
            owner = getattr(entry, "runtime_data", None)
            if owner is None or getattr(owner, "retiring", True):
                continue
            zones.extend(owner.settings.zones)
        return zones

    def _group_zones(self):
        """Tank zones for alarm-group resolution across entry types.

        Zone and legacy entries resolve members from their own inventory; a
        farm entry resolves them from the merged inventory of its loaded zone
        peers, so one group can span zones (D5).
        """
        return self._farm_member_zones() if is_farm_entry(self.entry) else self.settings.zones

    def _group_member_policy(self, ident):
        """Threshold policy for a group member: own tank_view, or the owning zone's for farm."""
        if is_farm_entry(self.entry):
            peer = self._farm_peer_runtime(ident)
            tank = _tanks(peer.settings.zones).get(ident) if peer is not None else None
            return peer.settings.tank_view(tank) if tank is not None else {}
        tank = _tanks(self.settings.zones).get(ident)
        return self.settings.tank_view(tank) if tank is not None else {}

    def _farm_membership(self, tank_id):
        """True when a peer farm entry's group lists this tank (lightweight)."""
        for entry in self._other_entries():
            if not is_farm_entry(entry):
                continue
            peer = getattr(entry, "runtime_data", None)
            if peer is None or getattr(peer, "retiring", True):
                continue
            auto = getattr(peer, "auto", None)
            if auto is None:
                continue
            if any(tank_id in group["members"] for group in auto._configured_groups().values()):
                return True
        return False

    def _farm_group_view_for_tank(self, tank_id):
        """Live view of a farm group (peer farm entry) that lists this tank.

        Projects the farm group's commissioned state onto the zone tank entity so
        the card's per-tank shared-alarm row resolves across entries. Returns None
        when no loaded farm entry claims the tank.
        """
        for entry in self._other_entries():
            if not is_farm_entry(entry):
                continue
            peer = getattr(entry, "runtime_data", None)
            if peer is None or getattr(peer, "retiring", True):
                continue
            auto = getattr(peer, "auto", None)
            if auto is None:
                continue
            for group in auto.alarm_groups_view():
                if tank_id in group.get("members", {}):
                    return group
        return None

    def _alarm_intent(self, group):
        return {'row': group['output_identity'], 'seconds': group['max_runtime_seconds'],
                'entity_id': self.registry.async_get(group['output_registry_id']).entity_id}

    def _alarm_binding_safe(self, group, zones):
        output = group['output_registry_id']
        row = output_row(self.registry, output)
        return (row is not None and registry_identity(row) == group['output_identity']
                and not output_conflicts(self.registry, zones, None, 'alarm', row)
                and not self._retained_alarm_conflict(group['id'], row)
                and not self._tank_claims(output, row))

    def _retained_alarm_conflict(self, group_id, row):
        return any(ident != group_id and (record['row'][0] == row.id
                   or (record['entity_id'] == row.entity_id and self.registry.async_get(record['row'][0]) is None))
                   for ident, record in self._alarm_intents.items())

    def _tank_claims(self, output, row):
        return (output in self._closing or any(lease.rows[i] and lease.rows[i][0] == output
                    for lease in self._leases.values() for i in range(1, len(BINDINGS)))
                or any(role.binding.output == output for role in self.manual.roles.values())
                or ((previous := self._closures.get(output)) is not None
                    and (row is None or previous['row'] != registry_identity(row))))

    def _alarm_authorized(self, group):
        current = self._configured_groups().get(group['id'])
        if (self.retiring or not self._available or not current or self.manual.restart_required
                or not self.hass.is_running or self.settings.topology_busy
                or (self._peer_group_claims(group['output_registry_id'])
                    if (is_zone_entry(self.entry) or is_farm_entry(self.entry))
                    else self._other_entries())
                or witness(self.entry) != self.settings.enrollment
                or self.options is not self.entry.options or self._alarm_signature(current) != self._alarm_signature(group)
                or self._alarm_member_bindings[group['id']] != self._member_bindings(current, self._group_zones())
                or not self._alarm_binding_safe(group, self._group_zones())
                or any(other['id'] != group['id'] and other['output_registry_id'] == group['output_registry_id']
                       for other in self._configured_groups().values())):
            return False
        try:
            self.settings.require_live()
        except SettingsError:
            return False
        return True

    @callback
    def _sync_alarm_groups(self):
        if self.retiring:
            return
        current = self._configured_groups()
        for ident, (previous, demand, owner) in tuple(self._alarm_groups.items()):
            updated = current.get(ident)
            if (updated and self._alarm_signature(updated) == self._alarm_signature(previous)
                    and self._alarm_member_bindings[ident] == self._member_bindings(updated, self._group_zones())):
                continue
            if ident not in self._alarm_intents and not owner.armed and owner.can_release:
                demand.detach()
                owner.detach()
                del self._alarm_groups[ident]
                del self._alarm_member_bindings[ident]
        for ident, record in self._alarm_intents.items():
            if ident in self._alarm_groups:
                continue
            group = current.get(ident)
            if group is None or (group['output_identity'], group['max_runtime_seconds']) != (record['row'], record['seconds']):
                # Recover exactly the endpoint whose ON was authorized, never
                # whatever a newer or restored topology happens to configure.
                group = {'id': ident, 'name': group['name'] if group else ident, 'members': [],
                         'output': record['entity_id'],
                         'output_identity': record['row'], 'output_registry_id': record['row'][0],
                         'max_runtime_seconds': record['seconds']}
            self._attach_alarm_group(group, recovering=True)
        for ident, group in current.items():
            if ident in self._alarm_groups:
                continue
            if not (is_zone_entry(self.entry) or is_farm_entry(self.entry)) and self._other_entries():
                # A legacy installation admits exactly one group owner; a zone
                # or farm entry owns its own groups and peer outputs stay
                # conflict-checked.
                continue
            # A verified group never delegates its switch to a tank role.
            # Do not create a second physical owner for an inconsistent image.
            registered = group['output_registry_id']
            row = output_row(self.registry, registered)
            if (self._tank_claims(registered, row) or (row and self._retained_alarm_conflict(ident, row))
                    or any(old['output_registry_id'] == registered for old, _, _ in self._alarm_groups.values())):
                continue
            self._attach_alarm_group(group)

    def _attach_alarm_group(self, group, *, recovering=False):
        group = deepcopy(group)  # Captured authority must not mutate with live Settings.
        demand = SharedAlarmDemand(
            self.hass, group['members'], zones=self._group_zones,
            eligible=self._alarm_member_eligible, policy=self._group_member_policy,
            changed=lambda: owner.schedule(),
        )
        owner = SharedAlarmOutput(self.hass, self.entry, group, zones=lambda: self.settings.zones,
                                  demands=demand.demanding, authorized=lambda: self._alarm_authorized(group))
        self._alarm_groups[group['id']] = group, demand, owner
        self._alarm_member_bindings[group['id']] = self._member_bindings(group, self._group_zones())

        @callback
        def notify():
            for member in group['members']:
                self._publish(member)

        owner.subscribe(notify)
        owner.activate()
        if recovering:
            owner.recover()

    @callback
    def guard_zone_group_change(self, previous, proposed):
        """Refuse live edits or removals exactly like the CAS protection gate.

        An unchanged group (same output, identity, runtime and members) may
        be re-saved while armed; a changed or removed group must first be
        disarmed, which also drops its retained ON-authorization intent.
        """
        ident = (proposed or previous or {}).get('id')
        if ident is None:
            return
        if (previous is not None and proposed is not None
                and self._alarm_signature(previous) == self._alarm_signature(proposed)):
            return
        runtime = self._alarm_groups.get(ident)
        if ident in self._alarm_intents or runtime is not None and (runtime[2].armed or not runtime[2].can_release):
            raise SettingsError('auto_enabled')

    @callback
    def refresh_zone_group_owners(self, current):
        """Re-anchor unchanged runtime owners at freshly committed Options.

        A zone Options commit replaces the entry options image; owners whose
        group configuration did not change keep their armed state, while
        changed or removed groups are handled by the following reconcile.
        """
        current = {group['id']: group for group in current}
        for ident, (group, _demand, owner) in tuple(self._alarm_groups.items()):
            updated = current.get(ident)
            if (updated is not None and self._alarm_signature(updated) == self._alarm_signature(group)
                    and self._alarm_member_bindings[ident] == self._member_bindings(updated, self.settings.zones)):
                owner.options = self.entry.options

    @callback
    def refresh_zone_policy_owners(self):
        """Re-anchor tank leases at freshly committed Options (zone entries).

        The tank twin of :meth:`refresh_zone_group_owners`: a zone Options
        commit replaces the options image, while bindings and leases live in
        subentry data and memory, so every lease keeps its armed state and
        the following reconcile re-evaluates demand against the new policy.
        """
        for lease in (*self._leases.values(), *self._closing.values()):
            lease.options = self.entry.options

    def alarm_groups_view(self):
        groups = {ident: runtime[0] for ident, runtime in self._alarm_groups.items()
                  if ident in self._alarm_intents} | self._configured_groups()
        snapshots = []
        # Every view names its OWNER entry: a card routes group actions to the
        # owner (a farm entry for cross-zone groups), not to a member's zone.
        for ident, group in groups.items():
            if (runtime := self._alarm_groups.get(ident)) is not None:
                bound, demand, owner = runtime
                current = self._alarm_signature(bound) == self._alarm_signature(group)
                snapshot = owner.snapshot()
                if not current:
                    snapshot['demanding'] = []
                snapshots.append({**snapshot, 'name': group['name'], 'binding_version': owner.binding_version,
                                  'owner_entry_id': self.entry.entry_id,
                                  'commissioned': current and owner.commissioned,
                                  'members': (demand.member_status() if current
                                              else dict.fromkeys(group['members'], 'inactive'))})
            else:
                snapshots.append({'id': ident, 'name': group['name'], 'binding_version': None,
                                  'owner_entry_id': self.entry.entry_id,
                                  'armed': False, 'actual': 'unknown',
                                  'requested': 'off', 'fault': None, 'phase': 'uncommissioned',
                                  'off_unconfirmed': group['output_identity'] is not None, 'commissioned': False,
                                  'members': dict.fromkeys(group['members'], 'inactive'), 'demanding': []})
        return snapshots

    @callback
    def prepare_alarm_group(self, group_id, binding_version, *, stopping):
        """Admit only the published binding; protective OFF never waits on I/O."""
        runtime = self._alarm_groups.get(group_id)
        if runtime is None or runtime[2].binding_version != binding_version:
            raise SettingsError('stale_source')
        owner = runtime[2]
        if stopping:
            owner.request_disarm()
        return binding_version, owner.stop_epoch

    async def async_alarm_group(self, group_id, action, *, tank_id=None, authorize=None, expected=None):
        """Operate an exact group after the caller admits the principal under the Settings lock."""
        if (type(group_id) is not str or action not in ('arm', 'disarm', 'reset', 'rearm_member')
                or (type(tank_id) is not str if action == 'rearm_member' else tank_id is not None)):
            raise SettingsError('invalid_format')
        async with self._lock:
            if authorize is not None:
                await self._authorize(authorize, enabling=action != 'disarm')
            if (runtime := self._alarm_groups.get(group_id)) is None:
                raise SettingsError('auto_binding_invalid' if group_id in self._configured_groups() else 'invalid_format')
            group, demand, owner = runtime

            def require_current_command():
                if (self._alarm_groups.get(group_id) is not runtime or (expected is not None and (
                        owner.binding_version != expected[0]
                        or (action != 'disarm' and owner.stop_epoch != expected[1])))):
                    raise SettingsError('stale_source')

            require_current_command()
            if action == 'disarm':
                if expected is None:
                    owner.request_disarm()
                if not await owner.async_confirm_off():
                    raise SettingsError('auto_off_unconfirmed')
                await self._forget_alarm_intent(group_id, owner)
                return self.view()
            self.settings.require_live()
            observed = await self._read_known()
            self.settings.require_live()
            if not self._available or self.retiring or self.manual.restart_required:
                raise SettingsError('entry_not_loaded')
            if (observed and (observed['tanks'] or self._alarm_intents)
                    and observed['enrollment'] != self.settings.enrollment):
                raise SettingsError('readback_required')
            if group['output_identity'] is None:
                raise SettingsError('auto_cutoff_required')
            if not self._alarm_authorized(group):
                raise SettingsError('auto_binding_invalid')
            if tank_id is not None and tank_id not in group['members']:
                raise SettingsError('invalid_format')
            if action == 'rearm_member' and not owner.member_rearmable:
                raise SettingsError('auto_off_unconfirmed')
            if authorize is not None:
                await self._authorize(authorize)
            require_current_command()
            try:
                if action == 'arm':
                    owner.require_armable()
                    if group_id not in self._alarm_intents:
                        await self._persist(self._image, self.settings.enrollment,
                                            alarm_intents=self._alarm_intents | {group_id: self._alarm_intent(group)},
                                            closures={key: value for key, value in self._closures.items()
                                                      if key != group['output_registry_id']})
                    # Persistence is an await: authorization must still be
                    # current at the earliest possible physical ON cutover.
                    if authorize is not None:
                        await self._authorize(authorize)
                    require_current_command()
                    owner.arm()
                elif action == 'reset':
                    owner.reset()
                    await self._forget_alarm_intent(group_id, owner)
                else:
                    demand.rearm(tank_id)
            except (SettingsError, Unauthorized):
                raise
            except HomeAssistantError as err:
                raise SettingsError('auto_binding_invalid' if tank_id is not None else 'auto_off_unconfirmed') from err
            return self.view()

    async def _forget_alarm_intent(self, ident, owner):
        if ident in self._alarm_intents:
            await self._read_known()
            if not owner.can_release:
                raise SettingsError('auto_off_unconfirmed')
            intents = self._alarm_intents
            enrollment = self._disk_image['enrollment']
            await self._persist(self._image, enrollment, alarm_intents={
                key: value for key, value in intents.items() if key != ident
            })
            if not owner.can_release:
                await self._persist(self._image, enrollment, alarm_intents=intents)
                raise SettingsError('auto_off_unconfirmed')
            self.reconcile()

    def policy(self, tank_id):
        tank = _tanks(self.settings.zones).get(tank_id) or {}
        if tank_id in self._policies:
            stored = self._policies[tank_id].copy()
            stored['alarm'] = stored['alarm'] or self._farm_membership(tank_id)
            return stored
        flags = {name: bool(tank.get(f'{name}_switch_registry_id') or tank.get(f'{name}_switch')) for name in ROLES}
        flags['alarm'] |= self._member_group(tank_id) is not None or self._farm_membership(tank_id)
        return flags

    async def async_policy(self, ident, expected, flags, authorize):
        async with self._lock:
            await self._read_known()
            await self._authorize(authorize)
            if not self._available:
                raise SettingsError('readback_required')
            if self.policy(ident) != expected or ident not in _tanks(self.settings.zones):
                raise SettingsError('stale_source')
            if set(flags) != set(ROLES) or any(type(v) is not bool for v in flags.values()):
                raise SettingsError('invalid_format')
            if flags == expected and ident in self._policies:
                if not await self._close_leases(self._pending_closures(ident)):
                    raise SettingsError('auto_off_unconfirmed')
                await self._authorize(authorize)
                return
            enrollment = self._disk_image['enrollment'] if self._disk_image else self.settings.enrollment
            image, closures = self._image, self._closures
            lease = self._leases.get(ident)
            if any(flags[name] and not expected[name] for name in ROLES):
                # A verified master OFF can remove the active record before
                # its exact OFF-only owner has settled. Historical closure
                # records with no live owner do not block manual policy edits.
                if ident in image or lease is not None or self._pending_closures(ident):
                    raise SettingsError('auto_policy_manual_required')
            removing = {}
            if lease:
                if any(flags[name] for name in lease.blocked):
                    raise SettingsError('auto_off_unconfirmed')
                removing = {name: role for name, role in lease.roles.items() if not flags[name]}
                if removing and not image[ident]['dirty']:
                    # A still-clean startup lease may rearm its prior policy
                    # on restart. Do not start a narrowing operation before
                    # startup has durably parked it or explicit OFF recovers it.
                    raise SettingsError('auto_policy_manual_required')
                # Fence queued and in-flight starts before the first stop or await.
                lease.blocked.update(removing)
                for role in removing.values():
                    if not role.closed:
                        role.stop()
                try:
                    async with asyncio.timeout(CLOSE_SECONDS):
                        await asyncio.gather(*(role.settled.wait() for role in removing.values()))
                except TimeoutError as err:
                    raise SettingsError('auto_off_unconfirmed') from err
                await self._authorize(authorize)
                if not all(role.closed for role in removing.values()):
                    raise SettingsError('auto_off_unconfirmed')
                rows = [lease.rows[0], *(None if name in removing else row
                                        for name, row in zip(ROLES, lease.rows[1:], strict=True))]
                if not any(flags.values()):
                    rows[0] = None
                image = image | {ident: image[ident] | {'rows': rows, 'cutoff_confirmed': rows[1] is not None
                                                        and image[ident].get('cutoff_confirmed') is True}}
                closures = closures | self._closure_records(ident, lease.rows, removing)
            policies = self._policies | {ident: flags.copy()}
            await self._persist(image, enrollment, policies=policies, closures=closures, policy_cutover=True)
            if self._accept_closure_cutover(image, policies, closures):
                raise SettingsError('auto_off_unconfirmed')
            self.reconcile()

    def snapshot(self, tank_id, *, _groups=None):
        lease = self._leases.get(tank_id)
        closing = self._pending_closures(tank_id)
        enabled = tank_id in self._image
        statuses = {name: lease.status(name) if lease else 'disabled' for name in ROLES}
        for owner in closing:
            for name, role in owner.roles.items():
                if not role.closed:
                    statuses[name] = 'off_unconfirmed'
        groups = self.alarm_groups_view() if _groups is None else _groups
        group = next((group for group in groups if tank_id in group['members']), None)
        if group is None:
            group = self._farm_group_view_for_tank(tank_id)
        return {'enabled': enabled,
                'mode_confirmed': self._available and (enabled or (lease is None and not closing)),
                'requires_cutoff': self._requires_cutoff(_tanks(self.settings.zones).get(tank_id)),
                **{f'{name}_status': status for name, status in statuses.items()},
                **({'alarm_group': group} if group is not None else {})}

    def view(self):
        groups = self.alarm_groups_view()
        return {'tanks': [{'id': ident, **self.snapshot(ident, _groups=groups)} for ident in _tanks(self.settings.zones)],
                **({'alarm_groups': groups}
                   if ('alarm_groups' in self._topology() or self._alarm_intents
                       or ((is_zone_entry(self.entry) or is_farm_entry(self.entry)) and ALARM_GROUPS in self.entry.options)) else {})}

    def protect_alarm_groups(self, proposed_topology):
        """Guard membership and exact relay handoffs under the Settings writer lock."""
        current = self._configured_groups()
        proposed = {group['id']: group for group in proposed_topology.get('alarm_groups', ())}
        if not (current or proposed or self._alarm_intents):
            return
        zones = proposed_topology['zones']
        previous, tanks = _tanks(self.settings.zones), _tanks(zones)
        affected = set()
        seen_outputs = set()
        for ident in current.keys() | proposed.keys() | self._alarm_intents.keys() | self._alarm_groups.keys():
            old, new = current.get(ident), proposed.get(ident)
            unchanged = (old is not None and new is not None and self._alarm_signature(old) == self._alarm_signature(new)
                         and self._member_bindings(old, self.settings.zones) == self._member_bindings(new, zones))
            runtime = self._alarm_groups.get(ident)
            if not unchanged and (ident in self._alarm_intents or runtime and (runtime[2].armed or not runtime[2].can_release)):
                raise SettingsError('auto_enabled')
            if not unchanged:
                affected.update(old['members'] if old else ())
                affected.update(new['members'] if new else ())
            if new is None:
                continue
            output = new['output_registry_id']
            row = output_row(self.registry, output)
            if (output in seen_outputs or any(
                tank.get(f'{role}_switch_registry_id') == output for tank in tanks.values() for role in ROLES
            ) or (row is not None and output_conflicts(self.registry, zones, None, 'alarm', row))):
                raise SettingsError('binding_conflict')
            seen_outputs.add(output)
            if self._tank_claims(output, row) or (row and self._retained_alarm_conflict(ident, row)):
                raise SettingsError('auto_enabled')
            if not unchanged and (not self._available or row is None or (
                new['output_identity'] is not None and registry_identity(row) != new['output_identity']
            )):
                raise SettingsError('auto_binding_invalid')
            if not unchanged and new['output_identity'] is not None and (
                (state := self.hass.states.get(row.entity_id)) is None or state.state != STATE_OFF
            ):
                raise SettingsError('auto_off_unconfirmed')
        for lease in (*self._leases.values(), *self._closing.values()):
            if lease.tank_id in affected and lease.rows[2] is not None:
                raise SettingsError('auto_enabled')
        for (ident, name), role in self.manual.roles.items():
            if (name == 'alarm' and ident in affected and not role.can_release
                    and (ident not in tanks or previous.get(ident, {}).get('alarm_switch_registry_id')
                         != tanks[ident].get('alarm_switch_registry_id'))):
                raise SettingsError('auto_enabled')

    def protect_topology(self, zones, manual):
        """Reject changes to retained leases. Caller holds the Settings gate."""
        old, new = _tanks(self.settings.zones), _tanks(zones)
        if any(self._group_claims(output) for tank in new.values() for name in ROLES
               if (output := tank.get(f'{name}_switch_registry_id')
                   or (row.id if (row := self.registry.async_get(tank.get(f'{name}_switch') or '')) else None))):
            raise SettingsError('binding_conflict')
        previous_manual = manual_bindings(self.settings.zones, self.settings.manual)
        next_manual = manual_bindings(zones, manual)
        for lease in (*self._leases.values(), *self._closing.values()):
            ident = lease.tank_id
            if ident not in old and ident in new:
                raise SettingsError('auto_enabled')
            if ident in old and (ident not in new or _saved(old[ident]) != _saved(new[ident])
                    or any(not old[ident].get(f'{field}_registry_id') and old[ident].get(field) != new[ident].get(field)
                           for field in BINDINGS)):
                raise SettingsError('auto_enabled')
            for index, role in enumerate(ROLES, 1):
                if not lease.rows[index]:
                    continue
                row = lease.output(role)
                if row is not None and output_conflicts(self.registry, zones, ident, role, row):
                    raise SettingsError('auto_enabled')
                if (previous_manual.get((ident, role)) != next_manual.get((ident, role))
                        or any(key != (ident, role) and binding.output == lease.rows[index][0]
                               for key, binding in next_manual.items())):
                    raise SettingsError('auto_enabled')
            if (source := lease.source()) and source_conflicts(zones, ident, source):
                raise SettingsError('auto_enabled')

    def _capture(self, ident, tank):
        flags = self.policy(ident)
        if ident in self._policies and not any(flags.values()):
            return [None] * len(BINDINGS)  # Monitoring takes no hardware lease.
        rows = []
        for index, row_id in enumerate(_saved(tank)):
            field = BINDINGS[index]
            if index > 0 and (not flags[ROLES[index - 1]] or (tank.get(field) is None and row_id is None)):
                rows.append(None)
                continue
            row = self.registry.async_get(row_id) if row_id else None
            if row is None or row.disabled_by:
                raise SettingsError('auto_binding_invalid')
            if index == 0:
                if (row.domain != 'sensor' or row.platform == DOMAIN
                        or source_conflicts(self.settings.zones, ident, row)):
                    raise SettingsError('auto_binding_invalid')
            elif (output_row(self.registry, row_id) is None
                  or output_conflicts(self.registry, self.settings.zones, ident, ROLES[index - 1], row)
                  or self._group_claims(row.id)):
                raise SettingsError('auto_binding_invalid')
            elif any(saved and row.id == saved[0]
                     for lease in self._leases.values() for saved in lease.rows[1:]):
                raise SettingsError('auto_enabled')
            elif (row.id in self._closing or
                  (prior := self._closures.get(row.id)) is not None and prior['row'] != registry_identity(row)):
                raise SettingsError('auto_off_unconfirmed')
            rows.append(registry_identity(row))
        policy = self.settings.tank_view(tank)
        if not (flags['alarm'] and self._member_group(ident) and any(v is not None for v in alarm_thresholds(policy))) and not any(
                   row is not None and (pair := _Lease.policy_for(policy, role)) is not None
                   and any(value is not None for value in pair)
                   for role, row in zip(ROLES, rows[1:], strict=True)):
            raise SettingsError('auto_not_configured')
        return rows

    def _claim(self, ident, rows):
        lease = self._leases[ident] = _Lease(self, ident, rows)
        return lease

    @staticmethod
    def _closure_records(ident, rows, names):
        return {row[0]: {'tank': ident, 'role': name, 'row': row}
                for name, row in zip(ROLES, rows[1:], strict=True) if row is not None and name in names}

    def _claim_closure(self, record, previous=None):
        name, row = record['role'], record['row']
        rows = [None, *(row if role == name else None for role in ROLES)]
        owner = _Lease(self, record['tank'], rows, closure_id=row[0], previous=previous)
        self._closing[row[0]] = owner
        return owner

    def _pending_closures(self, ident):
        return tuple(owner for owner in self._closing.values() if owner.tank_id == ident)

    def _accept_closure_cutover(self, image, policies, closures):
        # No await between the verified image and handing exact ownership to
        # OFF-only leases. Closed witnesses stay on disk, not in live ownership.
        previous_closures = self._closures
        self._image, self._policies, self._closures = image, policies, closures
        moved = set()
        owners = []
        for ident, record in closures.items():
            tank, name = record['tank'], record['role']
            previous = self._leases.get(tank)
            if (previous is not None and name in previous.roles
                    and previous.rows[ROLES.index(name) + 1] == record['row']):
                moved.add(tank)
            else:
                if ident in previous_closures:
                    continue
                previous = None
            owners.append(self._claim_closure(record, previous=previous))
        pending = tuple(owner.closure_id for owner in owners)
        for tank in moved:
            lease = self._leases[tank]
            if tank in image:
                lease.rows = image[tank]['rows']
                owners.append(lease)
            else:
                lease.detach()
                del self._leases[tank]
        for owner in owners:
            owner.observe()
        return any(ident in self._closing for ident in pending)

    async def async_set(self, tank_id, enabled, authorize, *, cutoff_confirmed=False):
        """Authorize just before durable cutover. Parent serializes against topology."""
        async with self._lock:
            if enabled and not self._available:
                raise SettingsError('settings_unavailable')
            if enabled and (self.retiring or not self.hass.is_running):
                raise SettingsError('entry_not_loaded')
            lease = self._leases.get(tank_id)
            closing = self._pending_closures(tank_id)
            # OFF is admitted by retained identity, not by the current tank bindings.
            tank = _tanks(self.settings.zones).get(tank_id) if enabled or (lease is None and not closing) else None
            if type(enabled) is not bool or (tank is None and (enabled or (lease is None and not closing))):
                raise SettingsError('invalid_format')
            if enabled:
                observed = await self._read_known()
                if (observed and observed['tanks'] and observed['enrollment'] != self.settings.enrollment):
                    # Never transfer another tank's automatic authority to a new enrollment.
                    raise SettingsError('readback_required')
                if closing:
                    raise SettingsError('auto_off_unconfirmed')
            if enabled and lease:
                # Repeating ON must never clear a trip or cancel a pending OFF.
                if lease.suspended:
                    raise SettingsError('auto_off_unconfirmed')
                await self._authorize(authorize)
                if self._requires_cutoff(tank):
                    raise SettingsError('auto_cutoff_required')
                return self.view()
            rows = self._capture(tank_id, tank) if enabled else None
            await self._authorize(authorize, enabling=enabled)
            if enabled:
                current = _tanks(self.settings.zones).get(tank_id)
                if current is None or self._capture(tank_id, current) != rows:
                    raise SettingsError('auto_binding_invalid')
                if self._requires_cutoff(current, check_selection=False) and cutoff_confirmed is not True:
                    raise SettingsError('auto_cutoff_required')
                output_ids = {row[0] for row in rows[1:] if row is not None}
                if any(role.binding.output in output_ids and (not role.closed or role.fault)
                       for role in self.manual.roles.values()):
                    raise SettingsError('auto_manual_active')
                lease = self._claim(tank_id, rows)
                lease.observe()
                # Keep a conservatively owned lease even on ambiguous storage.
                # A historical witness can only be consumed atomically by an
                # authorized active record holding that same exact identity.
                await self._persist(self._image | {tank_id: {
                    'rows': rows, 'dirty': True, 'cutoff_confirmed': rows[1] is not None,
                    **({'shared_alarm_member': True} if self._member_group(tank_id) and rows[0] else {})}}, self.settings.enrollment,
                    closures={ident: record for ident, record in self._closures.items() if ident not in output_ids})
                await self._authorize(authorize)
                lease.armed = True
                self.reconcile()
            elif lease or closing:
                if lease:
                    lease.suspended = True
                    self._alarm_member_changed(tank_id)
                targets = closing + ((lease,) if lease else ())
                if not await self._close_leases(targets):
                    raise SettingsError('auto_off_unconfirmed')
                observed = await self._read_known(recovering=True)
                await self._authorize(authorize, enabling=False)
                if not all(role.closed for target in targets for role in target.roles.values()):
                    raise SettingsError('auto_off_unconfirmed')
                previous = observed['tanks'] if observed is not None else {}
                enrollment = observed['enrollment'] if observed is not None else self.settings.enrollment
                policies = observed.get('policies', {}) if observed is not None else {}
                closures = observed.get('closures', {}) if observed is not None else {}
                # Record what we just proved so a failing retry can still recognize it.
                self._disk_image = observed
                if closures.keys() - self._closures.keys():
                    self._accept_closure_cutover(previous, policies, closures)
                    lease = self._leases.get(tank_id)
                if not lease:
                    if self._pending_closures(tank_id):
                        raise SettingsError('auto_off_unconfirmed')
                    self._write_candidate = _UNREAD
                    self._available = True
                    self._publish(tank_id)
                    return self.view()
                image = {ident: record for ident, record in previous.items() if ident != tank_id}
                if tank_id in policies:
                    closures = closures | self._closure_records(tank_id, lease.rows, lease.roles)
                    await self._persist(image, enrollment, policies=policies, closures=closures, policy_cutover=True)
                    pending = self._accept_closure_cutover(image, policies, closures)
                    if self._leases.get(tank_id) is lease:
                        # Monitor-only has no roles to transfer.
                        lease.detach()
                        del self._leases[tank_id]
                    self._available = True
                    self._publish(tank_id)
                    if pending or self._pending_closures(tank_id):
                        raise SettingsError('auto_off_unconfirmed')
                    return self.view()
                await self._persist(image, enrollment, policies=policies, closures=closures)
                if not all(role.closed for role in lease.roles.values()):
                    # Provider state may change while the write is pending. Keep a
                    # restart-safe, dirty record until all feedback settles again.
                    retained = previous.get(tank_id, {'rows': lease.rows}) | {'dirty': True}
                    await self._persist(previous | {tank_id: retained}, enrollment)
                    raise SettingsError('auto_off_unconfirmed')
                lease.release()
                self._leases.pop(tank_id)
                self._available = True
                self.reconcile()
            else:
                # No retained targets to stop; do not report a verified no-op
                # if selection is unknown or the Store has changed.
                if not self._available:
                    raise SettingsError('readback_required')
                await self._read_known()
            self._publish(tank_id)
            return self.view()

    async def _authorize(self, authorize, *, enabling=True):
        result = authorize()
        if inspect.isawaitable(result):
            await result
        if enabling and (self.retiring or self.settings.topology_busy or not self.hass.is_running
                         or witness(self.entry) != self.settings.enrollment or self.options is not self.entry.options):
            raise SettingsError('entry_not_loaded')

    async def _close_leases(self, leases):
        for lease in leases:
            if lease.closure_id is not None:
                # Duplicate requests join this owner's pending I/O; its retry
                # timer, not the number of callers, owns repeated dispatch.
                lease.stop()
                continue
            for role in lease.roles.values():
                if not role.closed:
                    role.stop()
        try:
            deadline = self.shutdown_deadline or (self.hass.loop.time() + CLOSE_SECONDS)
            async with asyncio.timeout_at(deadline):
                await asyncio.gather(*(role.settled.wait() for lease in leases for role in lease.roles.values()))
            return all(role.closed for lease in leases for role in lease.roles.values())
        except TimeoutError:
            return False

    async def async_close(self) -> bool:
        self.retiring = True
        groups = tuple(owner for _, _, owner in self._alarm_groups.values())
        if groups:
            deadline = self.shutdown_deadline or (self.hass.loop.time() + CLOSE_SECONDS)
            groups_done = asyncio.gather(*(owner.async_close(deadline, detach=False) for owner in groups))
        else:
            groups_done = None
        # Do not defer initial OFF behind an in-progress storage operation.
        for lease in (*self._leases.values(), *self._closing.values()):
            lease.stop()
        async with self._lock:
            leases = (*self._leases.values(), *self._closing.values())
            leases_closed = await self._close_leases(leases)
            groups_closed = groups_done is None or all(await groups_done)
            if not leases_closed or not groups_closed:
                return False
            # Do not discard the dirty marker after a trip or unresolved disable.
            image = {ident: (rec | {'dirty': False} if (lease := self._leases.get(ident))
                            and lease.armed and not lease.tripped and not lease.suspended and not lease.blocked
                            and lease.binding_valid() else rec)
                     for ident, rec in self._image.items()}
            if self._available and (image != self._image or self._alarm_intents):
                try:
                    await self._read_known()
                    await self._persist(image, self._disk_image['enrollment'], alarm_intents={}, defer_on_stop=True)
                except SettingsError:
                    # OFF is proven independently of persistence; a dirty restart is safe.
                    _LOGGER.warning('Automatic water control requires explicit re-arm after restart')
            return all(owner.can_release for owner in groups) and all(
                role.closed for lease in leases for role in lease.roles.values())

    async def _on_stop(self, _event):
        self.shutdown_deadline = self.hass.loop.time() + CLOSE_SECONDS
        try:
            if await self.async_close():
                self.detach()
        finally:
            for lease in (*self._leases.values(), *self._closing.values()):
                for role in lease.roles.values():
                    role._clear_timer('_retry_timer')

    @callback
    def detach(self):
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        for _, demand, owner in self._alarm_groups.values():
            demand.detach()
            owner.detach()
        for lease in (*self._leases.values(), *self._closing.values()):
            lease.detach()


class _Lease:
    """Tank-local policy driving one ManualRole per persisted output identity."""

    def __init__(self, controller, tank_id, rows, *, closure_id=None, previous=None):
        self.controller = controller
        self.hass, self.entry, self.options = controller.hass, controller.entry, controller.options
        self.registry = controller.registry
        self.tank_id, self.rows = tank_id, rows
        self.closure_id = closure_id
        self.roles = {}
        self._shared = set()
        self.blocked = set()
        self._role_unsubs = {}
        self._unsubs = []
        self._source_unsub = None
        self._source_id = None
        self._queued = None
        self._qualify_state = {}
        self.armed = self.suspended = self.tripped = False
        manual = controller.manual
        for name, saved in zip(ROLES, rows[1:], strict=True):
            if saved is None:
                continue
            if previous is not None:
                previous._role_unsubs.pop(name)()
                role = previous.roles.pop(name)
                previous.blocked.discard(name)
                if role in previous._shared:
                    previous._shared.remove(role)
                    self._shared.add(role)
                else:
                    role.owner = self
            else:
                def same_output(candidate):
                    return (candidate.auto_owner is None and candidate.binding.output == saved[0]
                            and (candidate.binding.output_identity is None
                                 or candidate.binding.output_identity == tuple(saved)))

                role = manual.roles.get((tank_id, name))
                if role is None or not same_output(role):
                    role = next((candidate for candidate in manual.roles.values() if same_output(candidate)), None)
                # Different logical bindings may share OFF ownership for the
                # exact same endpoint. binding_valid still prevents Auto ON.
                if role is not None:
                    self._shared.add(role)
                    # Transfer an already-running manual request only through OFF.
                    if role.requested:
                        self.suspended = True
                else:
                    role = ManualRole(self, name, Binding(saved[0], rows[0][0] if rows[0] else None, DEFAULT_SECONDS))
            if closure_id is not None:
                self.blocked.add(name)
            role.auto_owner = self
            self.roles[name] = role
            self._role_unsubs[name] = role.subscribe(self._changed)

    @property
    def zones(self):
        return self.controller.settings.zones

    @property
    def retiring(self):
        return self.controller.retiring

    @property
    def restart_required(self):
        return self.controller.manual.restart_required

    @property
    def shutdown_deadline(self):
        return self.controller.shutdown_deadline

    @property
    def off_attempt_allowed(self):
        return self.shutdown_deadline is None or self.hass.loop.time() < self.shutdown_deadline

    def source(self):
        row = self.registry.async_get(self.rows[0][0]) if self.rows[0] else None
        return row if row and not row.disabled_by and registry_identity(row) == self.rows[0] else None

    def output(self, name):
        saved = self.rows[ROLES.index(name) + 1]
        row = output_row(self.registry, saved[0]) if saved else None
        return row if row and self.matches_output(row) else None

    def matches_output(self, row):
        # When retiring an old topology, a matching ManualRole can have a
        # different label; OFF still belongs to that exact endpoint.
        return registry_identity(row) in self.rows[1:]

    def binding_valid(self):
        tank = _tanks(self.zones).get(self.tank_id)
        if tank is None:
            return False
        active = self.roles.keys() - self.blocked
        if not active:
            return True
        saved = _saved(tank)
        source = self.source()
        return (source is not None and source.id == saved[0] and not source_conflicts(self.zones, self.tank_id, source)
                and all((row := self.output(name)) is not None and row.id == saved[index]
                        and not output_conflicts(self.registry, self.zones, self.tank_id, name, row)
                        and not self.controller._group_claims(row.id)
                        and self.roles[name].name == name and self.roles[name].auto_owner is self
                        and self.roles[name].tank_id == self.tank_id
                        and (name != 'refill' or self.roles[name].binding.source == source.id)
                        for index, name in enumerate(ROLES, 1) if name in active))

    @staticmethod
    def policy_for(policy, name):
        if name == 'refill':
            return policy.get('refill')
        return alarm_thresholds(policy)

    def _desired(self, name, requested):
        tank = _tanks(self.zones).get(self.tank_id)
        source = self.source()
        level = _threshold_level_metres(self.hass.states.get(source.entity_id)) if source else None
        if name in self.blocked or tank is None or level is None or level < 0:
            self._unqualify(name)
            return False
        policy = self.controller.settings.tank_view(tank)
        if not policy.get('auto_master', True):
            # The zone master gate zeroes every demand while it is off;
            # turning it back on resumes ordinary hysteresis semantics.
            self._unqualify(name)
            return False
        if name == 'alarm':
            limits = alarm_thresholds(policy)
            if not alarm_active(level, limits):
                self._unqualify(name)
                return False
            delay = alarm_side_delay(policy, level, limits)
            return self._qualify(name, (limits, delay), delay) or requested
        pair = policy.get('refill')
        if pair is None or level >= Decimal(str(pair[1])):
            self._unqualify(name)
            return False
        if level > Decimal(str(pair[0])):
            # Hysteresis band: a running role keeps running; nothing new starts.
            self._unqualify(name)
            return requested
        delay = policy.get(REFILL_DELAY) or 0
        return self._qualify(name, (pair, delay), delay) or requested

    def _qualify(self, name, sig, delay):
        """True when the violation persisted for delay seconds; 0 is immediate."""
        now = self.hass.loop.time()
        state = self._qualify_state.get(name)
        if state is None or state['sig'] != sig:
            if state is not None and state['timer'] is not None:
                state['timer'].cancel()
            state = self._qualify_state[name] = {'since': now, 'timer': None, 'sig': sig}
        if delay <= 0 or now - state['since'] >= delay:
            return True
        if state['timer'] is None:
            state['timer'] = self.hass.loop.call_later(delay - (now - state['since']), self._qualify_fire, name)
        return False

    def _unqualify(self, name):
        state = self._qualify_state.pop(name, None)
        if state is not None and state['timer'] is not None:
            state['timer'].cancel()

    @callback
    def _qualify_fire(self, name):
        state = self._qualify_state.get(name)
        if state is not None:
            state['timer'] = None
        self._evaluate()

    def start_authorized(self, role):
        controller = self.controller
        return (self.closure_id is None and self.armed and not self.suspended and not self.tripped and controller._available
                and not self.retiring and not self.restart_required and not controller.settings.topology_busy
                and witness(self.entry) == controller.settings.enrollment and self.binding_valid()
                and self._desired(role.name, role.requested))

    def status(self, name):
        role = self.roles.get(name)
        if role is None:
            return 'not_configured'
        if role.off_unconfirmed or (role.closing and role.output() is None):
            return 'off_unconfirmed'
        if role.closing:
            return 'stopping'
        if role.requested:
            return 'on' if role.actual == STATE_ON and not role.on_task else 'starting'
        if role.closed:
            return role.fault or ('rearm_required' if self.tripped else STATE_OFF)
        return 'off_unconfirmed'

    @callback
    def _changed(self):
        # Faults of a role already fenced OFF stay local to that closing owner.
        # The live roles still share the source and trip on its loss.
        if any(role.fault for name, role in self.roles.items() if name not in self.blocked):
            self.tripped = True
        self.controller._alarm_member_changed(self.tank_id)
        if not self._queued:
            self._queued = self.hass.loop.call_soon(self._evaluate)
        self.controller._publish(self.tank_id)

    @callback
    def _source_changed(self, event):
        value = _threshold_level_metres(event.data['new_state'])
        if value is None or value < 0:
            if any(role.requested for role in self.roles.values()):
                self.tripped = True
                for role in self.roles.values():
                    if role.requested:
                        role.stop('source_invalid')
        self._changed()

    @callback
    def observe(self):
        source = self.source()
        ident = source.entity_id if source else None
        if ident != self._source_id:
            if self._source_unsub:
                self._source_unsub()
            self._source_id = ident
            self._source_unsub = async_track_state_change_event(self.hass, ident, self._source_changed) if ident else None
        # Publishing settled feedback can synchronously notify an observer
        # that retires this OFF-only owner. Do not iterate a mutable owner map.
        for role in tuple(self.roles.values()):
            if role.auto_owner is self:
                role.observe()
        self._evaluate()

    @callback
    def _evaluate(self):
        if self._queued:
            self._queued.cancel()
            self._queued = None
        if self.closure_id is not None:
            if all(role.closed for role in self.roles.values()):
                if self.controller._closing.get(self.closure_id) is self:
                    del self.controller._closing[self.closure_id]
                    self.detach()
                    self.controller._publish(self.tank_id)
            else:
                self.stop()
            return
        if not self.binding_valid():
            self.tripped = True
        if (self.retiring or self.suspended or self.tripped or not self.armed
                or not self.controller._available or self.controller.settings.topology_busy
                or witness(self.entry) != self.controller.settings.enrollment):
            self.stop()
            return
        for name, role in self.roles.items():
            desired = self._desired(name, role.requested)
            if role.requested:
                if not desired:
                    role.stop()
            elif desired and role.can_start(auto=self):
                role.start(Context(), auto=self)

    @callback
    def stop(self):
        for role in tuple(self.roles.values()):
            if role.auto_owner is self and (role.requested or (not role.closing and not role.closed)):
                role.stop()

    @callback
    def detach(self):
        if self._source_unsub:
            self._source_unsub()
            self._source_unsub = None
            self._source_id = None
        if self._queued:
            self._queued.cancel()
            self._queued = None
        for name in tuple(self._qualify_state):
            self._unqualify(name)
        for name in tuple(self.roles):
            self.release_role(name)

    def release_role(self, name):
        self._role_unsubs.pop(name)()
        role = self.roles.pop(name)
        self.blocked.discard(name)
        if role.auto_owner is self:
            role.auto_owner = None
            if role not in self._shared:
                role.detach()
            elif not self.controller.manual.retiring:
                role.observe()
        self._shared.discard(role)

    @callback
    def release(self):
        """A confirmed, explicit auto disable clears the shared trip latch."""
        for role in self._shared:
            if role.closed:
                role.fault = None
        self.detach()
