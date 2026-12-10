"""Read-only, qualified level alarms; no notifications or commands."""

from decimal import Decimal
from operator import ge, le

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback, async_get_current_platform
from homeassistant.helpers.event import async_track_state_change_event

from .inventory import Tank, Zone, inventory, is_zone_entry, tank_device_info, zone_device_info
from .sensor import ThresholdEntity
from .settings import ALARM_DELAY, ALARM_ENTITY_KINDS, ALARM_THRESHOLDS, HIGH_ALARM_DELAY
from .zone_view import ZoneAggregateTracker, alarm_count, zone_tanks


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Expose each enabled alarm with a configured threshold."""
    platform = async_get_current_platform()
    entry.runtime_data.settings.platforms[platform.domain] = platform
    # Zone entries bind each alarm to its tank subentry; Core associates one
    # add batch with one subentry, so the adds are grouped per tank.
    zone_entry = is_zone_entry(entry)
    alarms = []
    for zone in inventory(entry):
        for tank in zone["tanks"]:
            effective = entry.runtime_data.settings.with_thresholds(tank)
            alarms.extend((alarm(entry, zone, effective), tank["id"])
                          for alarm in LEVEL_ALARMS if alarm.configured(effective))
    if zone_entry:
        for entity, tank_id in alarms:
            async_add_entities([entity], config_subentry_id=tank_id)
        for zone in inventory(entry):
            for tank in zone["tanks"]:
                async_add_entities([TankFault(entry, zone, tank)], config_subentry_id=tank["id"])
        async_add_entities([ZoneAlarmActive(entry, zone) for zone in inventory(entry)])
    else:
        async_add_entities([entity for entity, _ in alarms])


class LevelAlarm(ThresholdEntity, BinarySensorEntity):
    """Qualify a sustained threshold violation after its configured delay."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_is_on = False

    def __init__(self, entry: ConfigEntry, zone: Zone, tank: Tank) -> None:
        super().__init__(entry, zone, tank, self.kind)
        self._qualify_since: float | None = None
        self._qualify_timer = None
        self._configure_thresholds(tank)

    def _configure_thresholds(self, tank):
        threshold, delay = self._threshold_values(tank)
        self._threshold = Decimal(str(threshold))
        self._delay = delay or 0

    def _observe(self, level: Decimal | None) -> None:
        self._attr_available = level is not None
        if level is None or level < 0 or not self._qualifies(level, self._threshold):
            self._cancel_qualification()
            self._attr_is_on = False
            return
        if self._delay <= 0:
            self._cancel_qualification()
            self._attr_is_on = True
            return
        now = self.hass.loop.time()
        if self._qualify_since is None:
            self._qualify_since = now
            self._qualify_timer = self.hass.loop.call_later(self._delay, self._qualification_elapsed)
        elif now - self._qualify_since >= self._delay:
            self._attr_is_on = True

    @callback
    def _qualification_elapsed(self) -> None:
        self._qualify_timer = None
        self._attr_is_on = True
        if self._live:
            self._async_queue_publish()

    def _cancel_qualification(self) -> None:
        if self._qualify_timer is not None:
            self._qualify_timer.cancel()
            self._qualify_timer = None
        self._qualify_since = None


class LowLevelAlarm(LevelAlarm):
    kind = ALARM_ENTITY_KINDS["alarm"]
    _attr_icon = "mdi:arrow-down-bold"
    _policy_keys = (ALARM_THRESHOLDS["alarm"], ALARM_DELAY)
    _qualifies = staticmethod(le)


class HighLevelAlarm(LevelAlarm):
    kind = ALARM_ENTITY_KINDS["high_alarm"]
    _attr_icon = "mdi:arrow-up-bold"
    _policy_keys = (ALARM_THRESHOLDS["high_alarm"], HIGH_ALARM_DELAY)
    _qualifies = staticmethod(ge)


LEVEL_ALARMS = (LowLevelAlarm, HighLevelAlarm)

# Role statuses that mean the automatic control is unhealthy. ``manual_stop``
# is a deliberate operator action and stays out of the set.
FAULT_STATUSES = frozenset({
    "off_unconfirmed", "on_unconfirmed", "source_invalid", "output_unknown",
    "unexpected_on", "output_binding_changed", "runtime_limit", "rearm_required",
})


class TankFault(BinarySensorEntity):
    """One tank's automatic-control health: engine faults plus source loss.

    Read-only. ON when the engine reports an unhealthy role status (an
    unconfirmed transition, a lost source, a safety stop) or when the bound
    level source is unavailable/unknown — reported even while the tank is
    unarmed, so manual-mode users still see a dead source.
    """

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_translation_key = "fault"
    _attr_icon = "mdi:alert-outline"

    def __init__(self, entry: ConfigEntry, zone: Zone, tank: Tank) -> None:
        self._entry = entry
        self._zone = zone
        self._tank = tank
        self._tank_id = tank["id"]
        self._attr_unique_id = f"{tank['id']}_fault"
        self._attr_device_info = tank_device_info(entry, tank)
        self._source_unsub = None
        self._source_id = None

    @property
    def is_on(self) -> bool:
        snapshot = self._entry.runtime_data.auto.snapshot(self._tank_id)
        if any(snapshot.get(f"{name}_status") in FAULT_STATUSES
               for name in ("refill", "alarm")):
            return True
        row = self._source_row()
        if row is None:
            return False
        state = self.hass.states.get(row.entity_id)
        return state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN)

    def _source_row(self):
        registry = er.async_get(self.hass)
        tank = next((t for z in self._entry.runtime_data.settings.zones
                     for t in z["tanks"] if t["id"] == self._tank_id), None) or self._tank
        ident = tank.get("level_sensor_registry_id") or tank.get("level_sensor")
        return registry.async_get(ident) if ident else None

    async def async_added_to_hass(self) -> None:
        auto = self._entry.runtime_data.auto
        self.async_on_remove(auto.subscribe(self._tank_id, self._engine_changed))
        self.async_on_remove(self.hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED, self._registry_changed))
        self._retarget_source()
        self.async_on_remove(self._drop_source)

    @callback
    def _engine_changed(self) -> None:
        self.async_write_ha_state()

    @callback
    def _registry_changed(self, event) -> None:
        self._retarget_source()
        self.async_write_ha_state()

    @callback
    def _source_changed(self, event) -> None:
        runtime = getattr(self._entry, "runtime_data", None)
        history = getattr(runtime, "history", None) if runtime is not None else None
        if history is not None:
            old = event.data.get("old_state")
            new = event.data.get("new_state")

            def _dead(state):
                return state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN)

            zone = next((z for z in runtime.settings.zones
                         for t in z["tanks"] if t["id"] == self._tank_id), None)
            zone_id = zone["id"] if zone else None
            # Only clear transitions are recorded; boundaries without a prior
            # state (old None on subscribe, new None on removal) stay silent.
            if _dead(new) and not _dead(old):
                history.record("source_unavailable", zone_id=zone_id, tank_id=self._tank_id,
                               actor=None, reason=new.state if new is not None else "gone")
            elif old is not None and _dead(old) and not _dead(new):
                history.record("source_recovered", zone_id=zone_id, tank_id=self._tank_id,
                               actor=None)
        self.async_write_ha_state()

    @callback
    def _retarget_source(self) -> None:
        row = self._source_row()
        ident = row.entity_id if row is not None else None
        if ident == self._source_id:
            return
        self._drop_source()
        self._source_id = ident
        if ident is not None:
            self._source_unsub = async_track_state_change_event(
                self.hass, ident, self._source_changed)

    @callback
    def _drop_source(self) -> None:
        if self._source_unsub is not None:
            self._source_unsub()
            self._source_unsub = None


class ZoneAlarmActive(BinarySensorEntity):
    """ON while any tank of the zone reports an active level alarm.

    Zone-level summary on the zone device; event-driven through the shared
    :class:`~.zone_view.ZoneAggregateTracker` — no polling.
    """

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_translation_key = "zone_alarm_active"
    _attr_icon = "mdi:alarm-light"

    def __init__(self, entry: ConfigEntry, zone: Zone) -> None:
        self._entry = entry
        self._zone = zone
        self._zone_id = zone["id"]
        self._attr_unique_id = f"{zone['id']}_zone_alarm_active"
        self._attr_device_info = zone_device_info(entry, zone)
        self._tracker = None

    @property
    def is_on(self) -> bool:
        return alarm_count(self.hass, zone_tanks(self._entry, self._zone_id)) > 0

    async def async_added_to_hass(self) -> None:
        self._tracker = ZoneAggregateTracker(self.hass, self._entry, self._zone_id,
                                             self.async_write_ha_state)
        self._tracker.start()
        self.async_on_remove(self._tracker.stop)
