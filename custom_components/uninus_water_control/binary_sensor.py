"""Read-only, immediate level alarms; no notifications or commands."""

from decimal import Decimal
from operator import gt, lt

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback, async_get_current_platform

from .inventory import Tank, Zone, inventory
from .sensor import ThresholdEntity
from .settings import ALARM_ENTITY_KINDS, ALARM_THRESHOLDS


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Expose each enabled alarm with a configured threshold."""
    platform = async_get_current_platform()
    entry.runtime_data.settings.platforms[platform.domain] = platform
    alarms = []
    for zone in inventory(entry):
        for tank in zone["tanks"]:
            effective = entry.runtime_data.settings.with_thresholds(tank)
            alarms.extend(alarm(entry, zone, effective) for alarm in LEVEL_ALARMS if alarm.configured(effective))
    async_add_entities(alarms)


class LevelAlarm(ThresholdEntity, BinarySensorEntity):
    """Classify the current sample against one configured threshold."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_is_on = False

    def __init__(self, entry: ConfigEntry, zone: Zone, tank: Tank) -> None:
        super().__init__(entry, zone, tank, self.kind)
        self._configure_thresholds(tank)

    def _configure_thresholds(self, tank):
        threshold, = self._threshold_values(tank)
        self._threshold = Decimal(str(threshold))

    def _observe(self, level: Decimal | None) -> None:
        self._attr_available = level is not None
        self._attr_is_on = level is not None and self._qualifies(level, self._threshold)


class LowLevelAlarm(LevelAlarm):
    kind = ALARM_ENTITY_KINDS["alarm"]
    _attr_icon = "mdi:arrow-down-bold"
    _policy_keys = (ALARM_THRESHOLDS["alarm"],)
    _qualifies = staticmethod(lt)


class HighLevelAlarm(LevelAlarm):
    kind = ALARM_ENTITY_KINDS["high_alarm"]
    _attr_icon = "mdi:arrow-up-bold"
    _policy_keys = (ALARM_THRESHOLDS["high_alarm"],)
    _qualifies = staticmethod(gt)


LEVEL_ALARMS = (LowLevelAlarm, HighLevelAlarm)
