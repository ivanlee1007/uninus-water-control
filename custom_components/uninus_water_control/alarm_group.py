"""Single guarded physical owner for a shared alarm; no tank owns its relay."""
from __future__ import annotations

import asyncio
from decimal import Decimal
from uuid import uuid4

from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import Context, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .inventory import DOMAIN, registry_identity
from .manual import CLOSE_SECONDS, RETRY_SECONDS, Binding, ManualRole, source_conflicts
from .settings import MAX_ALARM_DELAY_SECONDS
from .sensor import _threshold_level_metres

# Normal closing has a finite dispatch budget. A lifecycle shutdown imposes
# its own earlier deadline; neither path abandons unconfirmed ownership.
OFF_RETRY_WINDOW = 3 * RETRY_SECONDS


def alarm_thresholds(policy):
    return tuple(policy[key][0] if policy.get(key) is not None and policy.get(f'{side}_alarm_enabled', True)
                 else None for key, side in (('alarm', 'low'), ('high_alarm', 'high')))


def alarm_side_delay(policy, level, limits):
    """The delay slot of the side currently in violation; 0 means immediate."""
    if level is None or level < 0:
        return 0
    low, high = limits
    if low is not None and level <= Decimal(str(low)):
        return _effective_delay(policy.get('alarm'))
    if high is not None and level >= Decimal(str(high)):
        return _effective_delay(policy.get('high_alarm'))
    return 0


def _effective_delay(pair):
    # Legacy wide-range slots were stored but never enforced; only
    # in-range whole values qualify, everything else stays immediate.
    # Synthetic single-slot pairs carry no delay and stay immediate.
    delay = pair[1] if pair is not None and len(pair) > 1 else 0
    return delay if type(delay) in (int, float) and 0 <= delay <= MAX_ALARM_DELAY_SECONDS else 0


def alarm_active(level, limits):
    if level is None or level < 0:
        return False
    low, high = limits
    return (low is not None and level <= Decimal(str(low))) or (high is not None and level >= Decimal(str(high)))


class SharedAlarmDemand:
    """Observe member sources without giving any member physical ownership."""

    def __init__(self, hass, members, *, zones, eligible, policy, changed):
        self._hass = hass
        self._registry = er.async_get(hass)
        self._members = frozenset(members)
        self._zones = zones
        self._eligible = eligible
        self._policy = policy
        self._changed = changed
        self._blocked = set()
        self._last_demands = set()
        self._since = {}
        self._timers = {}
        self._sigs = {}
        self._source_proofs = {ident: tuple(registry_identity(row)) for ident, row in self._rows().items()}
        self._revoked_sources = set()
        self._watched = set()
        self._unsubscribe = self._unsubscribe_registry = None
        self._detached = False

    def _rows(self):
        zones = self._zones()
        return {ident: row for zone in zones for tank in zone['tanks']
                if (ident := tank['id']) in self._members and (key := tank.get('level_sensor_registry_id'))
                and (row := self._registry.async_get(key)) is not None and row.domain == 'sensor'
                and row.platform != DOMAIN and not row.disabled_by and not source_conflicts(zones, ident, row)}

    def _sources(self):
        # A registry identity that changed is not restored by rolling its
        # metadata back: the entity's cached sample could belong to the other
        # provider. Only a newly verified binding can restore a source.
        for ident, proof in self._source_proofs.items():
            if (row := self._registry.async_get(proof[0])) is None or tuple(registry_identity(row)) != proof:
                self._revoked_sources.add(ident)
        sources = {}
        for ident, row in self._rows().items():
            if ident in self._revoked_sources:
                continue
            identity = tuple(registry_identity(row))
            proof = self._source_proofs.get(ident)
            if proof is None:
                # A farm group can attach before its zone peers finish
                # loading (the farm entry sets up faster than its zones),
                # leaving members without a proof. The first resolution
                # with the peer present is that member's verification; a
                # source whose identity ever changed stays revoked above.
                self._source_proofs[ident] = identity
            elif proof != identity:
                continue
            sources[ident] = row.entity_id
        return sources

    def _samples(self, sources):
        return {ident: _threshold_level_metres(self._hass.states.get(entity_id))
                for ident, entity_id in sources.items()}

    def _evaluate(self, samples):
        now = self._hass.loop.time()
        demands = set()
        for ident, level in samples.items():
            if ident in self._blocked or not self._eligible(ident):
                self._unqualify(ident)
                continue
            policy = self._policy(ident)
            limits = alarm_thresholds(policy)
            if not alarm_active(level, limits):
                self._unqualify(ident)
                continue
            delay = alarm_side_delay(policy, level, limits)
            sig = (limits, delay)
            if self._sigs.get(ident) != sig or self._since.get(ident) is None:
                # A new violation, or a changed policy, qualifies from now on.
                self._unqualify(ident)
                self._since[ident] = now
                self._sigs[ident] = sig
            if delay <= 0 or now - self._since[ident] >= delay:
                demands.add(ident)
            elif ident not in self._timers:
                self._timers[ident] = self._hass.loop.call_later(
                    delay - (now - self._since[ident]), self._qualify_fire, ident)
        for ident in tuple(self._since):
            if ident not in samples:
                self._unqualify(ident)
        return demands

    def _unqualify(self, ident):
        timer = self._timers.pop(ident, None)
        if timer is not None:
            timer.cancel()
        self._since.pop(ident, None)
        self._sigs.pop(ident, None)

    @callback
    def _qualify_fire(self, ident):
        self._timers.pop(ident, None)
        if not self._detached:
            self.reconcile()

    def demanding(self):
        """Read current state and authority at the ON boundary, not cached demand."""
        return set() if self._detached else self._evaluate(self._samples(self._sources()))

    def member_status(self):
        samples = {} if self._detached else self._samples(self._sources())
        demanding = self._evaluate(samples)
        statuses = {}
        for ident in sorted(self._members):
            level = samples.get(ident)
            if level is None or level < 0:
                statuses[ident] = 'source_unavailable'
            elif not self._eligible(ident) or alarm_thresholds(self._policy(ident)) == (None, None):
                statuses[ident] = 'inactive'
            elif ident in self._blocked:
                statuses[ident] = 'rearm_required'
            else:
                statuses[ident] = 'demanding' if ident in demanding else 'normal'
        return statuses

    @callback
    def _source_changed(self, event):
        entity = event.data['entity_id']
        new = _threshold_level_metres(event.data['new_state'])
        if new is None or new < 0:
            # Read the event itself: a recovered current state can mask the loss.
            old = _threshold_level_metres(event.data['old_state'])
            for ident, entity_id in self._sources().items():
                if entity == entity_id and self._eligible(ident) and (
                    ident in self._last_demands or alarm_active(old, alarm_thresholds(self._policy(ident)))
                ):
                    self._blocked.add(ident)
        self.reconcile()

    @callback
    def _registry_changed(self, _event):
        self.reconcile()

    @callback
    def _source_filter(self, event_data):
        return event_data['entity_id'] in self._watched

    @callback
    def reconcile(self):
        if self._detached:
            return
        if self._unsubscribe_registry is None:
            self._unsubscribe_registry = self._hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED,
                                                                     self._registry_changed)
            # The keyed helper defers callbacks to the next loop iteration. A
            # filtered bus callback records loss before a queued ON can run.
            self._unsubscribe = self._hass.bus.async_listen(EVENT_STATE_CHANGED, self._source_changed,
                                                             event_filter=self._source_filter)
        sources = self._sources()
        self._watched = set(sources.values())
        samples = self._samples(sources)
        self._blocked.update(ident for ident in self._last_demands if self._eligible(ident)
                             and ((value := samples.get(ident)) is None or value < 0))
        self._last_demands = self._evaluate(samples)
        self._changed()

    @callback
    def rearm(self, ident):
        value = self._samples(self._sources()).get(ident)
        if self._detached or not self._eligible(ident) or value is None or value < 0:
            raise HomeAssistantError('A healthy, authorized alarm source is required to rearm')
        self._blocked.discard(ident)
        self.reconcile()

    @callback
    def detach(self):
        self._detached = True
        for ident in tuple(self._since):
            self._unqualify(ident)
        for unsubscribe in (self._unsubscribe, self._unsubscribe_registry):
            if unsubscribe is not None:
                unsubscribe()
        self._unsubscribe = self._unsubscribe_registry = None


class SharedAlarmOutput:
    """Drive an exact, commissioned output from a synchronous demand snapshot.

    The controller supplies current authorized tank demands, topology and ON
    authority. All raw switch calls and feedback proof remain in ManualRole.
    Only the controller can intentionally arm this instance; arm is not restored.
    """

    shared_alarm_feedback = True

    def __init__(self, hass, entry, group, *, zones, demands, authorized):
        self.hass = hass
        self.entry = entry
        self.options = entry.options
        self.registry = er.async_get(hass)
        self.tank_id = None  # Do not mask any tank in ManualRole.output_safe.
        self._zones = zones
        self._demands = demands
        self._authorized = authorized
        self._members = frozenset(group['members'])
        self._id = group['id']
        self.binding_version = uuid4().hex
        self.stop_epoch = 0
        self._armed = False
        self.retiring = True
        self.restart_required = False
        self.shutdown_deadline = None
        self._off_until = None
        self._queued = None
        self._unsubs = []
        self._listeners = set()
        proof = group['output_identity']
        self._role = None if proof is None else ManualRole(
            self, 'alarm', Binding(group['output_registry_id'], None, group['max_runtime_seconds'], tuple(proof)),
        )

    @property
    def zones(self):
        return self._zones()

    @property
    def off_attempt_allowed(self):
        return self._off_until is None or self.hass.loop.time() < self._off_until

    def _demanding(self):
        return self._members.intersection(self._demands())

    @callback
    def start_authorized(self, role):
        return (role is self._role and self._armed and not self.retiring and not self.restart_required
                and self._authorized() and bool(self._demanding()))

    @callback
    def activate(self):
        if self._unsubs or not self.retiring or self.shutdown_deadline is not None:
            raise RuntimeError('Alarm output owner cannot be reactivated')
        self.retiring = False
        if role := self._role:
            self._unsubs = [role.subscribe(self._changed),
                            self.hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, self._registry_changed)]
            role.observe(initial=True)

    @callback
    def _registry_changed(self, _event):
        if role := self._role:
            role.observe()

    @callback
    def subscribe(self, listener):
        self._listeners.add(listener)
        return lambda: self._listeners.discard(listener)

    @callback
    def _publish(self):
        for listener in tuple(self._listeners):
            listener()

    @callback
    def _changed(self):
        role = self._role
        if role.closing and self._off_until is None:
            self._off_until = self.hass.loop.time() + OFF_RETRY_WINDOW
        elif role.closed:
            self._off_until = None
        if role.fault:
            self._armed = False
        self.schedule()
        self._publish()

    @callback
    def schedule(self):
        if self._queued is None and not self.retiring:
            self._queued = self.hass.loop.call_soon(self.reconcile)

    @property
    def armed(self):
        return self._armed

    @property
    def can_release(self):
        return self._role is None or self._role.can_release

    @property
    def commissioned(self):
        return self._role is not None and self._role.output() is not None

    @property
    def member_rearmable(self):
        role = self._role
        return bool(role and not role.fault and (self._armed or role.closed))

    @callback
    def require_armable(self):
        role = self._role
        if self._armed and not self.retiring and not self.restart_required and self._authorized():
            return
        if (role is None or self.retiring or self.restart_required or not self.hass.is_running
                or self.options is not self.entry.options or not self._authorized()
                or role.fault or not role.closed or not role.output_safe()):
            raise HomeAssistantError('Shared alarm needs commissioning and confirmed OFF before arming')

    @callback
    def arm(self):
        self.require_armable()
        self._armed = True
        self.reconcile()

    @callback
    def disarm(self):
        self._armed = False
        self.reconcile()

    @callback
    def request_disarm(self):
        """Fence queued arm commands and start OFF without a storage lock."""
        self.stop_epoch += 1
        self.disarm()
        if self._role is not None and not self.can_release and not self._role.closing:
            self._role.stop()

    @callback
    def recover(self):
        """An unclean process exit invalidates all pre-activation OFF reports."""
        if self._role is not None:
            self._role.stop('restart_recovery', require_report=True)

    async def async_confirm_off(self):
        if self.can_release:
            return True
        if not self._role.closing:
            self._role.stop()
        try:
            async with asyncio.timeout(CLOSE_SECONDS):
                await self._role.settled.wait()
        except TimeoutError:
            return False
        return self.can_release

    @callback
    def reset(self):
        if self._role is None:
            raise HomeAssistantError('Shared alarm is not commissioned')
        self._role.reset()
        self.disarm()

    @callback
    def reconcile(self):
        if self._queued is not None:
            self._queued.cancel()
            self._queued = None
        if role := self._role:
            if self._armed and (not self._authorized() or not role.output_safe()
                                or self.entry.options is not self.options):
                self._armed = False
                role.stop('output_binding_changed' if not role.output_safe() else 'start_guard_changed',
                          require_report=True)
            if role.requested:
                if not role.output_safe():
                    role.stop('output_binding_changed')
                elif self.entry.options is not self.options:
                    role.stop('start_guard_changed')
                elif not self.start_authorized(role):
                    role.stop()
            elif self.start_authorized(role) and role.can_start():
                role.start(Context())
        self._publish()

    def snapshot(self):
        role = self._role
        state = role.snapshot() if role is not None else {'phase': 'uncommissioned', 'actual': 'unknown',
                                                         'requested': 'off', 'fault': None}
        # No caller can reach the enclosed ManualRole via a tank button.
        state.pop('can_start', None)
        state['off_unconfirmed'] = role is not None and (
            role.off_unconfirmed or not role.requested and not role.can_release
        )
        return {'id': self._id, 'armed': self._armed, 'demanding': sorted(self._demanding()), **state}

    async def async_close(self, deadline=None, *, detach=True):
        """Fence ON and retain this exact owner on an unconfirmed close."""
        self.retiring = True
        deadline = self.hass.loop.time() + CLOSE_SECONDS if deadline is None else deadline
        self.shutdown_deadline = deadline if self.shutdown_deadline is None else min(deadline, self.shutdown_deadline)
        self.disarm()
        if role := self._role:
            if not role.can_release:
                role.stop()
                try:
                    async with asyncio.timeout_at(self.shutdown_deadline):
                        await role.settled.wait()
                except TimeoutError:
                    pass
            if not role.can_release:
                self.restart_required = True
                self._publish()
                return False
        if detach:
            self.detach()
        return True

    @callback
    def detach(self):
        self.retiring = True
        if self._queued is not None:
            self._queued.cancel()
            self._queued = None
        if self._role is not None:
            self._role.detach()
        for unsubscribe in self._unsubs:
            unsubscribe()
        self._unsubs.clear()
