"""Entry-owned, opt-in automatic control with exact registry binding leases."""

from __future__ import annotations

import asyncio
from decimal import Decimal
import inspect
import json
import logging
from pathlib import Path

from homeassistant.const import EVENT_HOMEASSISTANT_STARTED, EVENT_HOMEASSISTANT_STOP, STATE_OFF, STATE_ON
from homeassistant.core import Context, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.storage import Store

from .manual import (
    CLOSE_SECONDS, DEFAULT_SECONDS, ROLES, Binding, ManualRole, manual_binding, manual_bindings, output_conflicts, output_row,
    source_conflicts,
)
from .settings import BINDINGS, SettingsError
from .sensor import _threshold_level_metres
from .topology_lifecycle import manual_rows, witness
from .inventory import AUTO_REFILL_CUTOFF, DOMAIN, registry_identity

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
            if type(data) is not dict or set(data) - {'policies', 'closures'} != {'entry_id', 'enrollment', 'tanks'}:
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
                        or set(record) not in ({'rows', 'dirty'}, {'rows', 'dirty', 'cutoff_confirmed'})
                        or type(record.get('cutoff_confirmed', False)) is not bool
                        or type(record['dirty']) is not bool or type(record['rows']) is not list
                        or len(record['rows']) != len(BINDINGS)
                        or (record['rows'][0] is None and (any(record['rows'][1:]) or ident not in policies
                                                           or any(policies[ident].values())))
                        or (all(row is None for row in record['rows'][1:])
                            and ident not in policies)):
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

    async def _persist(self, image, enrollment, *, policies=None, closures=None, policy_cutover=False):
        data = {'entry_id': self.entry.entry_id, 'enrollment': enrollment, 'tanks': image}
        policies = self._policies if policies is None else policies
        closures = self._closures if closures is None else closures
        if policies:
            data['policies'] = policies
        if closures:
            data['closures'] = closures
        self._write_candidate = data
        try:
            try:
                await self.store.async_save(data)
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
        for lease in (*self._closing.values(), *self._leases.values()):
            lease.observe()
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
        return self._available and not any(
            owned.binding.output == role.binding.output for lease in (*self._leases.values(), *self._closing.values())
            for owned in lease.roles.values()
        )

    def manual_reload_safe(self):
        # A native reload may otherwise resume a previously selected automatic ON.
        return self._available and not any(
            any(lease.rows[1:]) for lease in (*self._leases.values(), *self._closing.values())
        )

    def policy(self, tank_id):
        tank = _tanks(self.settings.zones).get(tank_id) or {}
        return self._policies.get(tank_id, {name: bool(tank.get(f'{name}_switch_registry_id')
                                                       or tank.get(f'{name}_switch')) for name in ROLES}).copy()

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
            self._publish(ident)

    def snapshot(self, tank_id):
        lease = self._leases.get(tank_id)
        closing = self._pending_closures(tank_id)
        enabled = tank_id in self._image
        statuses = {name: lease.status(name) if lease else 'disabled' for name in ROLES}
        for owner in closing:
            for name, role in owner.roles.items():
                if not role.closed:
                    statuses[name] = 'off_unconfirmed'
        return {'enabled': enabled,
                'mode_confirmed': self._available and (enabled or (lease is None and not closing)),
                'requires_cutoff': self._requires_cutoff(_tanks(self.settings.zones).get(tank_id)),
                **{f'{name}_status': status for name, status in statuses.items()}}

    def view(self):
        return {'tanks': [{'id': ident, **self.snapshot(ident)} for ident in _tanks(self.settings.zones)]}

    def protect_topology(self, zones, manual):
        """Reject changes to retained leases. Caller holds the Settings gate."""
        old, new = _tanks(self.settings.zones), _tanks(zones)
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
                  or output_conflicts(self.registry, self.settings.zones, ident, ROLES[index - 1], row)):
                raise SettingsError('auto_binding_invalid')
            elif any(saved and row.id == saved[0]
                     for lease in self._leases.values() for saved in lease.rows[1:]):
                raise SettingsError('auto_enabled')
            elif (row.id in self._closing or
                  (prior := self._closures.get(row.id)) is not None and prior['row'] != registry_identity(row)):
                raise SettingsError('auto_off_unconfirmed')
            rows.append(registry_identity(row))
        policy = self.settings.tank_view(tank)
        if not any(row is not None and (pair := _Lease.policy_for(policy, role)) is not None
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
                    'rows': rows, 'dirty': True, 'cutoff_confirmed': rows[1] is not None}}, self.settings.enrollment,
                    closures={ident: record for ident, record in self._closures.items() if ident not in output_ids})
                await self._authorize(authorize)
                lease.armed = True
                lease.observe()
            elif lease or closing:
                if lease:
                    lease.suspended = True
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
        # Do not defer initial OFF behind an in-progress storage operation.
        for lease in (*self._leases.values(), *self._closing.values()):
            lease.stop()
        async with self._lock:
            leases = (*self._leases.values(), *self._closing.values())
            if not await self._close_leases(leases):
                return False
            # Do not discard the dirty marker after a trip or unresolved disable.
            image = {ident: (rec | {'dirty': False} if (lease := self._leases.get(ident))
                            and lease.armed and not lease.tripped and not lease.suspended and not lease.blocked
                            and lease.binding_valid() else rec)
                     for ident, rec in self._image.items()}
            if self._available and image != self._image:
                try:
                    await self._read_known()
                    await self._persist(image, self._disk_image['enrollment'])
                except SettingsError:
                    # OFF is proven independently of persistence; a dirty restart is safe.
                    _LOGGER.warning('Automatic water control requires explicit re-arm after restart')
            return all(role.closed for lease in leases for role in lease.roles.values())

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
                        and self.roles[name].name == name and self.roles[name].auto_owner is self
                        and self.roles[name].tank_id == self.tank_id
                        and (name != 'refill' or self.roles[name].binding.source == source.id)
                        for index, name in enumerate(ROLES, 1) if name in active))

    @staticmethod
    def policy_for(policy, name):
        if name == 'refill':
            return policy.get('refill')
        return tuple(policy[k][0] if policy.get(k) is not None and policy.get(f'{side}_alarm_enabled', True)
                     else None for k, side in (('alarm', 'low'), ('high_alarm', 'high')))

    def _desired(self, name, requested):
        tank = _tanks(self.zones).get(self.tank_id)
        source = self.source()
        level = _threshold_level_metres(self.hass.states.get(source.entity_id)) if source else None
        if name in self.blocked or tank is None or level is None or level < 0:
            return False
        pair = self.policy_for(self.controller.settings.tank_view(tank), name)
        if name == 'alarm':
            low, high = pair
            return (low is not None and level < Decimal(str(low))) or (high is not None and level > Decimal(str(high)))
        if pair is None or level > Decimal(str(pair[1])):
            return False
        return level < Decimal(str(pair[0])) or requested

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
