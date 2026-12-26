"""Own each verified tank’s fixed native switch operations."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from homeassistant.const import EVENT_HOMEASSISTANT_STOP, EVENT_STATE_CHANGED, SERVICE_TURN_OFF, SERVICE_TURN_ON, STATE_OFF, STATE_ON
from homeassistant.core import Context, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later, async_track_state_change_event, async_track_state_report_event

from .inventory import DOMAIN, registry_identity
from .settings import MAX_RUNTIME_SECONDS
from .sensor import _level_metres

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant, State

    from .settings import Settings

ROLES = ("refill", "alarm")
ACTIONS = ("start", "stop", "reset")
DEFAULT_SECONDS = 60
REFILL_DEFAULT_SECONDS = 4800  # 1 h 20 min; per-tank adjustable up to MAX_RUNTIME_SECONDS["refill"]
FEEDBACK_SECONDS = 2
RETRY_SECONDS = 2

# A blocking Core service awaits the provider inline: cancellation reaches it.
# Keep its one task owned until it really exits, even if it suppresses cancellation.
OFF_CALL_SECONDS = 2
CLOSE_SECONDS = 3
RESTART_REQUIRED = "restart_required"
VIRTUAL_OUTPUTS = {DOMAIN, "group", "template", "switch_as_x"}


@dataclass(frozen=True)
class Binding:
    """One tank role's fixed output binding and runtime cap.

    ``output_identity`` is an optional exact-registry drift fence; the
    resolved binding itself is the authorization.
    """

    output: str
    source: str | None
    seconds: int
    output_identity: tuple | None = None


def output_row(registry: er.EntityRegistry, ident: str):
    row = registry.async_get(ident)
    if row is None or row.domain != "switch" or row.disabled_by or row.platform in VIRTUAL_OUTPUTS:
        return None
    return row


def output_conflicts(registry: er.EntityRegistry, zones: list, tank_id: str, role: str, row) -> bool:
    """Reject reuse of a switch entity, not of its parent device."""
    for zone in zones:
        for tank in zone["tanks"]:
            for other_role in ROLES:
                if tank["id"] == tank_id and other_role == role:
                    continue
                if not (ident := tank.get(f"{other_role}_switch")):
                    continue
                other_id = tank.get(f"{other_role}_switch_registry_id")
                other = registry.async_get(other_id or ident)
                # A resolved binding owns its current name, not the old name
                # now possibly held by a distinct device. Without a resolved
                # identity, retain the conservative saved-name collision gate.
                if (other.entity_id if other else ident) == row.entity_id or other_id == row.id or (
                    other is not None
                    and other.id == row.id
                ):
                    return True
    return False


def source_conflicts(zones: list, tank_id: str, row) -> bool:
    return any(
        tank["id"] != tank_id
        and (
            tank.get("level_sensor_registry_id") == row.id
            or ("level_sensor_registry_id" not in tank and tank["level_sensor"] == row.entity_id)
        )
        for zone in zones
        for tank in zone["tanks"]
    )


def manual_binding(tank, role, saved):
    """Project the tank's bound switch; the verified binding is the proof.

    A legacy saved row may refine the runtime cap and carry an exact
    output-identity fence. A row that no longer matches the live binding is
    ignored instead of blocking the projection: rebinding a switch never
    demands a new confirmation.
    """
    output = tank.get(f"{role}_switch_registry_id")
    source = tank.get("level_sensor_registry_id") if role == "refill" else None
    if not isinstance(output, str) or (role == "refill" and not isinstance(source, str)):
        return None
    if isinstance(saved, Mapping) and saved.get("output") == output and saved.get("source") == source:
        seconds = saved.get("max_runtime_seconds")
        if type(seconds) is int and 1 <= seconds <= MAX_RUNTIME_SECONDS[role]:
            proof = saved.get("output_identity")
            if type(proof) is list and len(proof) == 6 and proof[0] == output and proof[1] == "switch":
                return Binding(output, source, seconds, tuple(proof))
            return Binding(output, source, seconds)
    if role == "refill":
        # Per-tank adjustable runtime cap (tank subentry field); else the
        # 1 h 20 min default. Alarm keeps the shared DEFAULT_SECONDS cap.
        configured = tank.get("refill_runtime_seconds")
        if type(configured) is int and 1 <= configured <= MAX_RUNTIME_SECONDS["refill"]:
            return Binding(output, source, configured)
        return Binding(output, source, REFILL_DEFAULT_SECONDS)
    return Binding(output, source, DEFAULT_SECONDS)


def manual_rows(manual):
    """Read single-tank and multi-tank control records without changing disk."""
    if not isinstance(manual, Mapping) or not manual:
        return {}
    if isinstance(manual.get("by_tank"), Mapping):
        return manual["by_tank"]
    if isinstance(ident := manual.get("tank_id"), str):
        return {ident: {name: manual[name] for name in MAX_RUNTIME_SECONDS if name in manual}}
    return {}


def manual_bindings(zones, manual):
    rows = manual_rows(manual)
    return {(tank["id"], name): binding for zone in zones for tank in zone["tanks"]
            if isinstance(saved := rows.get(tank["id"], {}), Mapping)
            for name in ROLES if (binding := manual_binding(tank, name, saved.get(name))) is not None}


class ManualController:
    """Own role lifetimes without exposing a raw service or caller-selected target."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, settings: Settings):
        self.hass = hass
        self.entry = entry
        self.options = entry.options
        self.settings = settings
        self.registry = er.async_get(hass)
        self.zones = settings.zones
        # Platform setup must succeed before this controller can own outputs.
        self.retiring = True
        self.restart_required = False
        self.shutdown_deadline: float | None = None
        self.roles: dict[tuple[str, str], ManualRole] = {
            (ident, name): ManualRole(self, name, binding, tank_id=ident)
            for (ident, name), binding in manual_bindings(self.zones, settings.manual).items()
        }
        self._unsubs = []
        # Zone-entry reconcile state, owned by the update listener in __init__.py:
        # the snapshot fingerprints the loaded tank set; the listener reloads the
        # entry when a subentry add/reconfigure/delete changes it.
        self.tank_snapshot = None
        self.zone_update_unsub = None

    def labels_for(self, ident):
        return next(({"zone": z["name"], "tank": t["name"]} for z in self.zones
                     for t in z["tanks"] if t["id"] == ident), {})

    def tank_for(self, ident):
        """Return the tank record with this identity, or None."""
        return next((t for z in self.zones for t in z["tanks"] if t["id"] == ident), None)

    def zone_for(self, ident):
        """Return the zone that contains tank ident, or None."""
        return next((z for z in self.zones for t in z["tanks"] if t["id"] == ident), None)

    @callback
    def activate(self):
        """Acquire observation/closure ownership only after platform setup."""
        self.retiring = False
        if self.roles:
            self._unsubs = [
                self.hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, self._registry_changed),
                self.hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, self._on_shutdown),
            ]
            for role in self.roles.values():
                role.observe(initial=True)

    @property
    def off_attempt_allowed(self) -> bool:
        return self.shutdown_deadline is None or self.hass.loop.time() < self.shutdown_deadline

    def start_authorized(self, role) -> bool:
        automatic = getattr(self, "auto", None)
        return automatic is None or automatic.manual_start_allowed(role)

    @callback
    def _registry_changed(self, event):
        for role in self.roles.values():
            role.observe()

    async def _on_shutdown(self, event):
        # Core cancels pre-existing background tasks before this event. OFFs
        # created here have their own bounded, Core-tracked STOP lifetime.
        self.shutdown_deadline = self.hass.loop.time() + CLOSE_SECONDS
        try:
            if await self.async_close():
                self.detach()
        finally:
            for role in self.roles.values():
                role._clear_timer("_retry_timer")

    async def async_close(self) -> bool:
        """Arm every role before waiting; retain unresolved owners across unload refusal."""
        self.retiring = True
        waiting = tuple(role for role in self.roles.values() if not role.can_release)
        for role in waiting:
            role.stop()
        if waiting:
            try:
                deadline = self.shutdown_deadline
                if deadline is None:
                    deadline = self.hass.loop.time() + CLOSE_SECONDS
                async with asyncio.timeout_at(deadline):
                    await asyncio.gather(*(role.settled.wait() for role in waiting))
            except TimeoutError:
                return False
        return all(role.can_release for role in self.roles.values())

    @callback
    def require_restart(self):
        """Keep the retained owner visibly retired until a new Core instance."""
        self.restart_required = True
        for role in self.roles.values():
            role._publish()

    @callback
    def detach(self):
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        for role in self.roles.values():
            role.detach()


class ManualRole:
    """Separate requested action, pending service I/O and current HA feedback."""

    def __init__(self, owner: ManualController, name: str, binding: Binding, *, tank_id=None):
        self.owner = owner
        self.hass = owner.hass
        self.name = name
        self.tank_id = owner.tank_id if tank_id is None else tank_id
        self.binding = binding
        self.requested = False
        self.closing = False
        self.running_seen = False
        self._fault: str | None = None
        self.on_task = None
        self.off_task = None
        self.settled = asyncio.Event()
        self._runtime_timer = self._feedback_timer = self._retry_timer = None
        self._unsub_state = None
        self._unsub_report = None
        self._watched = frozenset()
        self._listeners = set()
        self._context_id = None
        self._off_again = False
        self._off_baseline = None
        self.auto_owner = None
        self.off_unconfirmed = False
        self._proved_closed = False
        self._idle_feedback_loss = None
        self._missing_at_activation = False
        self._isolated = False
        self._shared_alarm_feedback = getattr(owner, 'shared_alarm_feedback', False)

    @property
    def fault(self) -> str | None:
        return self._fault

    @fault.setter
    def fault(self, value: str | None) -> None:
        previous = self._fault
        self._fault = value
        if previous == value:
            return
        history = getattr(self.owner, "history", None)
        if history is None:
            return
        zone = self.owner.zone_for(self.tank_id)
        row = self.output()
        history.record(
            "fault" if value else "fault_cleared",
            zone_id=zone["id"] if zone else None,
            tank_id=self.tank_id,
            role=self.name,
            output=row.entity_id if row is not None else None,
            actor=None,  # fault states are engine-observed, never user-authored
            reason=value or previous,
        )

    def _record_engine(self, operation: str, reason: str | None = None) -> None:
        """Record an engine-driven actuation; the actor is always the system."""
        history = getattr(self.owner, "history", None)
        if history is None:
            return
        zone = self.owner.zone_for(self.tank_id)
        row = self.output()
        history.record(
            operation,
            zone_id=zone["id"] if zone else None,
            tank_id=self.tank_id,
            role=self.name,
            output=row.entity_id if row is not None else None,
            actor=None,
            result="ok",
            reason=reason,
        )

    def output(self):
        if self._isolated:
            return None
        row = output_row(self.owner.registry, self.binding.output)
        if row is not None and self.binding.output_identity is not None and (
            tuple(registry_identity(row)) != self.binding.output_identity
        ):
            return None
        if row is not None and self.auto_owner is not None and not self.auto_owner.matches_output(row):
            return None
        return row

    def source(self):
        if (
            self.binding.source
            and (row := self.owner.registry.async_get(self.binding.source))
            and row.domain == "sensor"
            and row.platform != DOMAIN
            and not row.disabled_by
        ):
            return row
        return None

    def source_healthy(self, frame: State | None = None, *, captured: bool = False) -> bool:
        if self.name != "refill":
            return True
        if not (row := self.source()) or source_conflicts(self.owner.zones, self.tank_id, row):
            return False
        value = _level_metres(frame if captured else self.hass.states.get(row.entity_id))
        return value is not None and value >= 0

    def output_safe(self) -> bool:
        row = self.output()
        return row is not None and not output_conflicts(
            self.owner.registry, self.owner.zones, self.tank_id, self.name, row
        )

    @property
    def actual(self) -> str:
        row = self.output()
        state = self.hass.states.get(row.entity_id) if row is not None else None
        if state is None or state.state not in (STATE_ON, STATE_OFF):
            return "unknown"
        if state.state == STATE_OFF and self.closing:
            if self._off_baseline is None:
                return "unknown"
            target, previous, last_reported = self._off_baseline
            # An unchanged OFF written by the provider is reported separately by
            # Core. Do not accept the same pre-dispatch State/report as new proof.
            if row.entity_id != target or (state is previous and state.last_reported is last_reported):
                return "unknown"
        return state.state

    @property
    def closed(self) -> bool:
        return not (self.requested or self.closing or self.on_task or self.off_task or self._idle_feedback_loss) and self.actual == STATE_OFF

    @property
    def _retired_identity(self) -> bool:
        proof = self.binding.output_identity
        if (proof is None or not self._proved_closed or self.auto_owner is not None
                or self.requested or self.closing or self.on_task or self.off_task or self._off_again):
            return False
        row = self.owner.registry.async_get(self.binding.output)
        # Only the *original* endpoint's previously settled OFF can justify
        # dropping inactive ownership. Never read OFF from the replacement.
        return row is None or tuple(registry_identity(row)) != proof

    @property
    def can_release(self) -> bool:
        return self._isolated or self.closed or self._retired_identity

    @property
    def startup_identity_missing(self) -> bool:
        return self._missing_at_activation and self._identity_missing()

    @property
    def can_confirm_isolation(self) -> bool:
        """Only an exact identity that was already lost at activation."""
        return (self.startup_identity_missing
                and not (self.auto_owner or self.requested or self.on_task or self.off_task or self._off_again))

    def _identity_missing(self):
        proof = self.binding.output_identity
        row = self.owner.registry.async_get(self.binding.output)
        return proof is not None and (row is None or tuple(registry_identity(row)) != proof)

    @callback
    def confirm_isolation(self):
        """Retire this owner without projecting or accepting device OFF."""
        assert self.can_confirm_isolation
        self._isolated = True
        self.closing = False
        self._clear_timer("_retry_timer")
        self.fault = "output_binding_changed"
        self._publish()

    def snapshot(self) -> dict:
        actual = "unknown" if self._idle_feedback_loss else self.actual
        fault = RESTART_REQUIRED if self.owner.restart_required else self.fault
        if self.closing or self.off_task:
            phase = "stopping"
        elif self.requested:
            phase = "starting" if actual != STATE_ON or self.on_task else "running"
        elif fault:
            phase = "fault"
        else:
            phase = "idle" if actual == STATE_OFF else "unknown"
        return {
            "phase": phase,
            "requested": STATE_ON if self.requested else STATE_OFF,
            "actual": actual,
            "pending_on": self.on_task is not None,
            "pending_off": self.off_task is not None,
            "fault": fault,
            "max_runtime_seconds": self.binding.seconds,
            "can_start": self.can_start(),
        }

    def identity(self, action: str) -> dict:
        return {"version": 1, "tank_id": self.tank_id, "role": self.name, "action": action}

    def _start_authorized(self, auto) -> bool:
        if self.auto_owner is not auto:
            return False
        return self.owner.start_authorized(self) if auto is None else auto.start_authorized(self)

    def can_start(self, *, auto=None) -> bool:
        return (
            self.hass.is_running
            and not self.owner.retiring
            and self.owner.entry.options is self.owner.options
            and self._start_authorized(auto)
            and not self.fault
            and self.closed
            and self.source_healthy()
            and self.output_safe()
        )

    def subscribe(self, listener):
        self._listeners.add(listener)
        return lambda: self._listeners.discard(listener)

    @callback
    def _publish(self):
        if self.closed:
            self._proved_closed = True
            self.settled.set()
        else:
            if not self._retired_identity:
                self._proved_closed = False
            self.settled.clear()
        for listener in tuple(self._listeners):
            listener()

    @callback
    def observe(self, *, initial=False):
        if initial:
            self._missing_at_activation = self._identity_missing()
        elif not self._identity_missing() and not self._isolated:
            self._missing_at_activation = False
        output, source = self.output(), self.source()
        watched = frozenset(row.entity_id for row in (output, source) if row is not None)
        if watched != self._watched:
            self._clear_timer("_unsub_state")
            self._clear_timer("_unsub_report")
            self._watched = watched
            if watched:
                if self._shared_alarm_feedback:
                    # Revoke queued ON on the exact feedback transition even
                    # if the provider recovers within the same loop turn.
                    self._unsub_state = self.hass.bus.async_listen(
                        EVENT_STATE_CHANGED, self._changed, event_filter=self._feedback_filter
                    )
                else:
                    self._unsub_state = async_track_state_change_event(self.hass, watched, self._changed)
            if output:
                self._unsub_report = async_track_state_report_event(self.hass, output.entity_id, self._output_reported)
        if (initial and not self._shared_alarm_feedback and output is not None and self.auto_owner is None and self.actual == "unknown"
            and not (self.fault or self.requested or self.closing or self.on_task or self.off_task or self._off_again)
            and self.output_safe()):
            # MQTT readiness is event-driven. Missing initial feedback alone
            # must not latch a fault or allow START, however long it lasts.
            self._idle_feedback_loss = (output.entity_id, registry_identity(output))
        self._evaluate()

    @callback
    def _output_reported(self, event):
        if self.closing and (output := self.output()) and event.data["entity_id"] == output.entity_id:
            self._evaluate()

    @callback
    def _feedback_filter(self, data):
        return data['entity_id'] in self._watched

    @callback
    def _changed(self, event):
        ident = event.data["entity_id"]
        state = event.data["new_state"]
        output = self.output()
        if output and output.entity_id == ident:
            if self._idle_feedback_loss and state is not None and state.state == STATE_ON:
                self.stop("unexpected_on")
                return
            previous = event.data["old_state"]
            if (self._shared_alarm_feedback and self.owner.armed and not self.requested
                    and (state is None or state.state not in (STATE_ON, STATE_OFF))):
                self.stop('output_unknown', require_report=True)
                return
            if (not self._shared_alarm_feedback and not self._idle_feedback_loss and self.auto_owner is None
                and not (self.fault or self.owner.restart_required or self.owner.retiring
                         or self.requested or self.closing or self.on_task or self.off_task or self._off_again)
                and previous is not None and previous.state == STATE_OFF
                and state is not None and state.state not in (STATE_ON, STATE_OFF)
                and self.output_safe()):
                self._idle_feedback_loss = (ident, registry_identity(output))
        if self.requested:
            source, output = self.source(), self.output()
            if source and source.entity_id == ident and not self.source_healthy(state, captured=True):
                self.stop("source_invalid")
                return
            if output and output.entity_id == ident and (state is None or state.state not in (STATE_ON, STATE_OFF)):
                self.stop("output_unknown")
                return
        self._evaluate(output_event=state if output and output.entity_id == ident else None)

    @callback
    def _evaluate(self, *, output_event=None):
        if self._isolated or self._retired_identity:
            self.fault = self.fault or "output_binding_changed"
            self._publish()
            return
        actual = self.actual
        if self._idle_feedback_loss:
            output = self.output()
            if (output is None or (output.entity_id, registry_identity(output)) != self._idle_feedback_loss
                or not self.output_safe() or self.auto_owner is not None):
                self.stop("output_binding_changed")
                return
            if actual == STATE_OFF and output_event is self.hass.states.get(output.entity_id):
                self._idle_feedback_loss = None
            elif actual != STATE_ON:
                self._publish()
                return
        if self.requested:
            if not self.output_safe():
                self.stop("output_binding_changed")
                return
            if not self.source_healthy():
                self.stop("source_invalid")
                return
            if actual == "unknown" or (self.running_seen and actual != STATE_ON):
                self.stop("output_unknown" if actual == "unknown" else "unexpected_off")
                return
            if actual == STATE_ON:
                self.running_seen = True
                if not self.on_task:
                    self._clear_timer("_feedback_timer")
        elif self.closing:
            if actual == STATE_ON and not self.off_task:
                self._arm_off()
            self._settle_off()
        elif (actual == 'unknown' and self._shared_alarm_feedback and not self.owner.armed
              and not self.fault and self.output() is not None):
            # A disarmed, never-requested relay isn't an active ownership
            # hazard. Wait passively for feedback, including a same-row rename.
            pass
        elif actual != STATE_OFF:
            self.stop("unexpected_on" if actual == STATE_ON else "output_unknown")
            return
        self._publish()

    @callback
    def start(self, context: Context, *, auto=None):
        if self.owner.restart_required:
            raise HomeAssistantError("Restart Home Assistant after the failed unload")
        if not self.can_start(auto=auto):
            raise HomeAssistantError("Manual start is not safe or commissioned")
        self._context_id = context.id
        self._proved_closed = False
        self.requested = True
        self.running_seen = False
        if auto is None or self.name == "refill":
            self._runtime_timer = async_call_later(self.hass, self.binding.seconds, self._runtime_expired)
        self._feedback_timer = async_call_later(self.hass, FEEDBACK_SECONDS, self._feedback_expired)
        self._send(STATE_ON)
        self._publish()
        if auto is not None:
            self._record_engine("engine_start")

    @callback
    def reset(self):
        if self.owner.restart_required:
            raise HomeAssistantError("Restart Home Assistant after the failed unload")
        if self.auto_owner is not None or self.owner.retiring or not self.closed or not self.output_safe() or not self.source_healthy():
            raise HomeAssistantError("Off feedback, settled commands and healthy bindings are required")
        self.fault = None
        self._publish()

    @callback
    def _runtime_expired(self, _now):
        self._runtime_timer = None
        self.stop("runtime_limit")

    @callback
    def _feedback_expired(self, _now):
        self._feedback_timer = None
        self.stop("on_unconfirmed")

    @callback
    def stop(self, fault: str | None = None, *, context: Context | None = None, require_report=False):
        if self._isolated or self._retired_identity:
            self.fault = self.fault or "output_binding_changed"
            self._publish()
            return
        was_open = require_report or not self.closed
        engine_stop = context is None and self.auto_owner is not None and (was_open or self.requested)
        self._idle_feedback_loss = None
        if context is not None:
            self._context_id = context.id
            if self.auto_owner is not None:
                fault = fault or "manual_stop"
        self.fault = self.fault or fault
        self.requested = False
        self._clear_timer("_runtime_timer")
        self._clear_timer("_feedback_timer")
        if was_open:
            if not self.closing:
                self.closing = True
                self.off_unconfirmed = False
                if require_report:
                    self._require_fresh_off()
                self._arm_off()
            elif self.actual != STATE_OFF:
                self._arm_off()
            self._settle_off()
        self._publish()
        if engine_stop:
            self._record_engine("engine_stop", reason=fault)

    @callback
    def _arm_off(self):
        if self.off_task or not self._off_attempt_allowed:
            return
        if self.output() is None:
            self.fault = self.fault or "output_binding_changed"
            return
        self._off_baseline = None
        self._send(STATE_OFF)

    @callback
    def _capture_off_baseline(self, entity_id: str):
        state = self.hass.states.get(entity_id)
        self._off_baseline = (entity_id, state, state.last_reported if state else None)

    @callback
    def _require_fresh_off(self):
        # Preserve a report boundary even when the dispatch deadline bars OFF.
        self._off_baseline = None
        if row := self.output():
            self._capture_off_baseline(row.entity_id)
        self.off_unconfirmed = True

    @callback
    def _settle_off(self):
        if not (self.on_task or self.off_task or self._off_again) and self.actual == STATE_OFF:
            self.closing = False
            self.off_unconfirmed = False
            self._off_baseline = None
            self._clear_timer("_retry_timer")
        elif not self._retry_timer and self._off_attempt_allowed:
            self._retry_timer = async_call_later(self.hass, RETRY_SECONDS, self._retry_off)

    @callback
    def _retry_off(self, _now):
        self._retry_timer = None
        if self.closing:
            if self.actual != STATE_OFF or self.off_task:
                self.off_unconfirmed = True
                self.fault = self.fault or "off_unconfirmed"
            if self.actual != STATE_OFF and not self.off_task:
                self._arm_off()
            self._settle_off()
        self._publish()

    @callback
    def _send(self, desired: str):
        self._missing_at_activation = False
        stopping = desired == STATE_OFF and self._shutdown_deadline is not None
        create_task = self.owner.entry.async_create_task if stopping else self.owner.entry.async_create_background_task
        task = create_task(self.hass, self._dispatch(desired), f"water {self.name} {desired}", eager_start=False)
        if desired == STATE_ON:
            self.on_task = task
        else:
            self.off_task = task
        task.add_done_callback(lambda task: self._dispatch_done(desired, task))

    @callback
    def _dispatch_done(self, desired: str, task: asyncio.Task):
        # A coroutine cancelled before its first instruction never runs its
        # finally. Reap only that still-owned slot, not a replacement dispatch.
        owned = self.on_task if desired == STATE_ON else self.off_task
        if owned is task:
            self._completed(desired, False, "command_interrupted")

    @property
    def _shutdown_deadline(self):
        manual = self.owner.shutdown_deadline
        auto = self.auto_owner.shutdown_deadline if self.auto_owner is not None else None
        if auto is None:
            return manual
        return auto if manual is None else min(manual, auto)

    @property
    def _off_attempt_allowed(self):
        deadline = self._shutdown_deadline
        return self.owner.off_attempt_allowed and (deadline is None or self.hass.loop.time() < deadline)

    async def _dispatch(self, desired: str):
        failure = None
        sent = False
        try:
            if desired == STATE_OFF and not self._off_attempt_allowed:
                return
            row = self.output()
            if row is None:
                failure = "output_binding_changed"
            elif desired == STATE_OFF or (
                self.requested
                and self.hass.is_running
                and not self.owner.retiring
                and self.owner.entry.options is self.owner.options
                and self._start_authorized(self.auto_owner)
                and self.output_safe()
                and self.source_healthy()
                and self.actual == STATE_OFF
            ):
                # This is the sole raw service boundary. No caller data is forwarded.
                if desired == STATE_OFF:
                    self._capture_off_baseline(row.entity_id)
                sent = True
                deadline = None
                if desired == STATE_OFF:
                    deadline = self.hass.loop.time() + OFF_CALL_SECONDS
                    if self._shutdown_deadline is not None:
                        deadline = min(deadline, self._shutdown_deadline)
                async with asyncio.timeout_at(deadline):
                    await self.hass.services.async_call(
                        "switch",
                        SERVICE_TURN_ON if desired == STATE_ON else SERVICE_TURN_OFF,
                        {"entity_id": row.entity_id},
                        blocking=True,
                        context=Context(parent_id=self._context_id),
                    )
            elif self.requested:
                failure = "start_guard_changed"
        except TimeoutError:
            failure = "off_unconfirmed" if desired == STATE_OFF else "command_failed"
        except asyncio.CancelledError:
            failure = "command_interrupted"
            raise
        except Exception:  # noqa: BLE001 - Provider errors must not bypass safety OFF.
            failure = "command_failed"
        finally:
            self._completed(desired, sent, failure)

    @callback
    def _completed(self, desired, sent, failure):
        if desired == STATE_ON:
            self.on_task = None
            if not self.requested and self.closing and sent:
                # A provider may apply ON after our first OFF.
                self._require_fresh_off()
                if self.off_task:
                    self._off_again = True
                else:
                    self._arm_off()
            if failure:
                # Even an errored ON may have reached the provider.
                self.closing = True
                self._arm_off()
                self.stop(failure)
            else:
                self._evaluate()
        else:
            self.off_task = None
            if not sent and self._off_baseline is None:
                # An expired or cancelled dispatch did not capture a baseline.
                # Continue listening for new evidence without treating cached OFF as proof.
                self._require_fresh_off()
            if failure:
                self.off_unconfirmed = True
            self.fault = self.fault or failure
            if self._off_again or (
                failure == "command_interrupted" and self._shutdown_deadline is not None
            ):
                if self._off_again:
                    self._require_fresh_off()
                self._off_again = False
                self._arm_off()
            self._settle_off()
            self._publish()

    @callback
    def _clear_timer(self, key):
        if cancel := getattr(self, key):
            cancel()
            setattr(self, key, None)

    @callback
    def detach(self):
        for key in ("_runtime_timer", "_feedback_timer", "_retry_timer", "_unsub_state", "_unsub_report"):
            self._clear_timer(key)
