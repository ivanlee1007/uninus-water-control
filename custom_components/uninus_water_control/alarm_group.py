"""Single guarded physical owner for a shared alarm; no tank owns its relay."""
from __future__ import annotations

import asyncio

from homeassistant.core import Context, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .manual import CLOSE_SECONDS, RETRY_SECONDS, Binding, ManualRole

# Normal closing has a finite dispatch budget. A lifecycle shutdown imposes
# its own earlier deadline; neither path abandons unconfirmed ownership.
OFF_RETRY_WINDOW = 3 * RETRY_SECONDS


class SharedAlarmOutput:
    """Drive an exact, commissioned output from a synchronous demand snapshot.

    The controller supplies current authorized tank demands, topology and ON
    authority. All raw switch calls and feedback proof remain in ManualRole.
    Only the controller can intentionally arm this instance; arm is not restored.
    """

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
        if self._queued is None and not self.retiring:
            self._queued = self.hass.loop.call_soon(self.reconcile)
        self._publish()

    @callback
    def arm(self):
        role = self._role
        if self._armed and not self.retiring and not self.restart_required and self._authorized():
            self.reconcile()
            return
        if (role is None or self.retiring or self.restart_required or not self.hass.is_running
                or self.options is not self.entry.options or not self._authorized()
                or role.fault or not role.closed or not role.output_safe()):
            raise HomeAssistantError('Shared alarm needs commissioning and confirmed OFF before arming')
        self._armed = True
        self.reconcile()

    @callback
    def disarm(self):
        self._armed = False
        self.reconcile()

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
        if role is not None:
            state['off_unconfirmed'] = role.off_unconfirmed
        return {'id': self._id, 'armed': self._armed, 'demanding': sorted(self._demanding()), **state}

    async def async_close(self, deadline=None):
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
            role.detach()
        for unsubscribe in self._unsubs:
            unsubscribe()
        self._unsubs.clear()
        return True
