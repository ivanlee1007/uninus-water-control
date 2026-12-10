"""Zone-level aggregate projections and their event-driven refresh.

Shared by the zone count sensors (sensor.py) and the zone alarm summary
(binary_sensor.py). Every value is derived on demand from the live settings,
the entity registry, and current entity states — no polling, no cached
counts. Refresh is event-driven: tracked source/output/alarm state changes
plus registry updates (tanks added, removed, or rebound).
"""

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event

from .inventory import DOMAIN
from .settings import ALARM_ENTITY_KINDS

_DEAD_STATES = (None, STATE_UNAVAILABLE, STATE_UNKNOWN)


def zone_tanks(entry, zone_id):
    """Live tank rows for one zone (empty when the zone is gone)."""
    zone = next((z for z in entry.runtime_data.settings.zones if z["id"] == zone_id), None)
    return zone["tanks"] if zone is not None else []


def bound_entity(hass, tank, key):
    """Entity ID of a tank binding, preferring its stable registry ID."""
    ident = tank.get(f"{key}_registry_id") or tank.get(key)
    row = er.async_get(hass).async_get(ident) if ident else None
    return row.entity_id if row is not None else None


def alarm_entity_ids(hass, tank_id):
    """Registry IDs of the tank's level-alarm binary sensors.

    ``ALARM_ENTITY_KINDS`` maps policy -> entity kind; the registry rows
    carry the kind suffix (``low_level_alarm`` / ``high_level_alarm``).
    """
    registry = er.async_get(hass)
    return [entity_id for kind in ALARM_ENTITY_KINDS.values()
            if (entity_id := registry.async_get_entity_id("binary_sensor", DOMAIN, f"{tank_id}_{kind}"))]


def source_state(hass, tank):
    entity_id = bound_entity(hass, tank, "level_sensor")
    state = hass.states.get(entity_id) if entity_id else None
    return state.state if state is not None else None


def output_state(hass, tank, role):
    entity_id = bound_entity(hass, tank, f"{role}_switch")
    state = hass.states.get(entity_id) if entity_id else None
    return state.state if state is not None else None


def alarm_count(hass, tanks):
    """Tanks whose level alarm currently reports on."""
    return sum(1 for tank in tanks
               if any((state := hass.states.get(eid)) is not None and state.state == "on"
                      for eid in alarm_entity_ids(hass, tank["id"])))


def refilling_count(hass, tanks):
    """Tanks whose refill output currently reports on (auto or manual)."""
    return sum(1 for tank in tanks if output_state(hass, tank, "refill") == "on")


def unavailable_count(hass, tanks):
    """Tanks whose bound level source is missing, unavailable, or unknown."""
    return sum(1 for tank in tanks if source_state(hass, tank) in _DEAD_STATES)


def tracked_entity_ids(hass, entry, zone_id):
    """Every entity whose state can move an aggregate: sources, outputs, alarms."""
    ids = set()
    for tank in zone_tanks(entry, zone_id):
        for key in ("level_sensor", "refill_switch", "alarm_switch"):
            if (entity_id := bound_entity(hass, tank, key)) is not None:
                ids.add(entity_id)
        ids.update(alarm_entity_ids(hass, tank["id"]))
    return ids


class ZoneAggregateTracker:
    """Keeps one zone aggregate entity's state fresh without polling.

    Re-tracks its entity set whenever the registry moves (a tank added,
    removed, or rebound) and writes state on every tracked change.
    """

    def __init__(self, hass, entry, zone_id, write_state):
        self._hass = hass
        self._entry = entry
        self._zone_id = zone_id
        self._write_state = write_state
        self._tracked = frozenset()
        self._unsub_state = None
        self._unsub_registry = None

    def start(self):
        self._unsub_registry = self._hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED, self._retarget)
        self._retarget()

    @callback
    def _retarget(self, event=None):
        ids = frozenset(tracked_entity_ids(self._hass, self._entry, self._zone_id))
        if ids != self._tracked:
            if self._unsub_state is not None:
                self._unsub_state()
            self._tracked = ids
            self._unsub_state = (async_track_state_change_event(self._hass, sorted(ids), self._changed)
                                 if ids else None)
        self._write_state()

    @callback
    def _changed(self, event):
        self._write_state()

    def stop(self):
        for unsub in (self._unsub_state, self._unsub_registry):
            if unsub is not None:
                unsub()
        self._unsub_state = self._unsub_registry = None