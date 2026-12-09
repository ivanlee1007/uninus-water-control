"""Read-only, qualified level alarms; no notifications or commands."""

from decimal import Decimal
from operator import ge, le

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback, async_get_current_platform

from .inventory import Tank, Zone, inventory, is_zone_entry
from .sensor import ThresholdEntity
from .settings import ALARM_DELAY, ALARM_ENTITY_KINDS, ALARM_THRESHOLDS, HIGH_ALARM_DELAY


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
