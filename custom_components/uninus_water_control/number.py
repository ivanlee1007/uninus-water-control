"""Per-zone threshold and delay number entities, created on demand per policy."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback, async_get_current_platform,
)

from .inventory import DOMAIN, Zone, inventory, is_zone_entry, zone_device_info
from .settings import MAX_ALARM_DELAY_SECONDS, SettingsError

_UNIT_M = "m"
_UNIT_S = "s"
_LEVEL_MIN, _LEVEL_MAX, _LEVEL_STEP = 0.0, 5.0, 0.05


async def _server_authorize() -> None:
    """Integration-originated writes; HA already authorized the service call."""
    return None


def _read_refill_lower(policy):
    refill = policy.get("refill")
    return refill[0] if refill else None


def _read_refill_upper(policy):
    refill = policy.get("refill")
    return refill[1] if refill else None


def _read_alarm_lower(policy):
    alarm = policy.get("alarm")
    return alarm[0] if alarm else None


def _read_high_alarm_upper(policy):
    high = policy.get("high_alarm")
    return high[0] if high else None


def _read_refill_delay(policy):
    return policy.get("refill_delay_seconds") or 0


def _read_alarm_delay(policy):
    alarm = policy.get("alarm")
    if alarm:
        return alarm[1]
    high = policy.get("high_alarm")
    return high[1] if high else None


def _edit_refill_lower(value, policy):
    refill = policy.get("refill")
    if refill is None:
        raise HomeAssistantError("refill_threshold_required")
    return {"refill": [value, refill[1]]}


def _edit_refill_upper(value, policy):
    refill = policy.get("refill")
    if refill is None:
        raise HomeAssistantError("refill_threshold_required")
    return {"refill": [refill[0], value]}


def _edit_alarm_lower(value, policy):
    return {"alarm_lower_m": value}


def _edit_high_alarm_upper(value, policy):
    return {"high_alarm_upper_m": value}


def _edit_refill_delay(value, policy):
    return {"refill_delay_seconds": int(value)}


def _edit_alarm_delay(value, policy):
    return {"alarm_delay_seconds": int(value)}


def _exists_refill(policy):
    return policy.get("refill") is not None


def _exists_alarm(policy):
    return policy.get("alarm") is not None


def _exists_high_alarm(policy):
    return policy.get("high_alarm") is not None


def _exists_any_alarm(policy):
    return policy.get("alarm") is not None or policy.get("high_alarm") is not None


class _Spec:
    __slots__ = ("key", "translation_key", "unit", "min_value", "max_value",
                 "step", "read", "edit", "exists")

    def __init__(self, key, translation_key, unit, min_value, max_value, step,
                 read, edit, exists):
        self.key = key
        self.translation_key = translation_key
        self.unit = unit
        self.min_value = min_value
        self.max_value = max_value
        self.step = step
        self.read = read
        self.edit = edit
        self.exists = exists


ZONE_NUMBER_SPECS = (
    _Spec("refill_lower_m", "refill_lower", _UNIT_M, _LEVEL_MIN, _LEVEL_MAX, _LEVEL_STEP,
          _read_refill_lower, _edit_refill_lower, _exists_refill),
    _Spec("refill_upper_m", "refill_upper", _UNIT_M, _LEVEL_MIN, _LEVEL_MAX, _LEVEL_STEP,
          _read_refill_upper, _edit_refill_upper, _exists_refill),
    _Spec("alarm_lower_m", "alarm_lower", _UNIT_M, _LEVEL_MIN, _LEVEL_MAX, _LEVEL_STEP,
          _read_alarm_lower, _edit_alarm_lower, _exists_alarm),
    _Spec("high_alarm_upper_m", "high_alarm_upper", _UNIT_M, _LEVEL_MIN, _LEVEL_MAX, _LEVEL_STEP,
          _read_high_alarm_upper, _edit_high_alarm_upper, _exists_high_alarm),
    _Spec("refill_delay_seconds", "refill_delay", _UNIT_S, 0, MAX_ALARM_DELAY_SECONDS, 1,
          _read_refill_delay, _edit_refill_delay, _exists_refill),
    _Spec("alarm_delay_seconds", "alarm_delay", _UNIT_S, 0, MAX_ALARM_DELAY_SECONDS, 1,
          _read_alarm_delay, _edit_alarm_delay, _exists_any_alarm),
)


def _wanted(entry, settings):
    """Map number unique_id -> (zone, spec) for every policy currently present."""
    wanted = {}
    for zone in inventory(entry):
        policy = settings._zone_policy(zone)
        for spec in ZONE_NUMBER_SPECS:
            if spec.exists(policy):
                wanted[f"{zone['id']}_{spec.key}"] = (zone, spec)
    return wanted


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Expose each configured zone policy as number entities on its zone device."""
    platform = async_get_current_platform()
    settings = entry.runtime_data.settings
    settings.platforms[platform.domain] = platform
    async_add_entities(
        ZoneNumber(entry, zone, spec)
        for uid, (zone, spec) in _wanted(entry, settings).items()
    )


async def reconcile_number_entities(hass, entry, settings) -> None:
    """Create or remove number entities so they mirror the current zone policies."""
    platform = settings.platforms.get("number")
    if platform is None:
        return
    registry = er.async_get(hass)
    wanted = _wanted(entry, settings)
    for row in er.async_entries_for_config_entry(registry, entry.entry_id):
        if row.platform == DOMAIN and row.domain == "number" and row.unique_id not in wanted:
            if row.entity_id in platform.entities:
                await platform.async_remove_entity(row.entity_id)
            registry.async_remove(row.entity_id)
    additions = []
    for uid, (zone, spec) in wanted.items():
        entity_id = registry.async_get_entity_id("number", DOMAIN, uid)
        if entity_id is not None and entity_id in platform.entities:
            platform.entities[entity_id].async_write_ha_state()
            continue
        if entity_id is not None and registry.async_get(entity_id).disabled_by:
            continue
        additions.append(ZoneNumber(entry, zone, spec))
    if additions:
        await platform.async_add_entities(additions)


class ZoneNumber(NumberEntity):
    """One adjustable value of a zone policy; exists only while that policy is set."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_mode = NumberMode.BOX

    def __init__(self, entry: ConfigEntry, zone: Zone, spec: _Spec) -> None:
        self._entry = entry
        self._zone = zone
        self._zone_id = zone["id"]
        self._spec = spec
        self._attr_device_info = zone_device_info(entry, zone)
        self._attr_unique_id = f"{zone['id']}_{spec.key}"
        self._attr_translation_key = spec.translation_key
        self._attr_native_unit_of_measurement = spec.unit
        self._attr_native_min_value = spec.min_value
        self._attr_native_max_value = spec.max_value
        self._attr_native_step = spec.step

    @property
    def _settings(self):
        return self._entry.runtime_data.settings

    def _policy(self):
        settings = self._settings
        zone = next((z for z in settings.zones if z["id"] == self._zone_id), self._zone)
        return settings._zone_policy(zone)

    @property
    def native_value(self):
        value = self._spec.read(self._policy())
        return None if value is None else float(value)

    @property
    def available(self):
        return self._spec.read(self._policy()) is not None

    async def async_set_native_value(self, value) -> None:
        settings = self._settings
        edit = self._spec.edit(float(value), self._policy())
        if is_zone_entry(self._entry):
            # Zone entries commit their shared policy to native Options; the
            # private CAS Store is not part of this model's threshold source.
            try:
                await settings.async_edit_zone_policy(edit, _server_authorize)
            except SettingsError as err:
                raise HomeAssistantError(str(err)) from err
            self.async_write_ha_state()
            return
        changes = {"zones": [{"id": self._zone_id, **edit}]}
        revision, source = settings.tokens()
        msg = {
            "type": f"{DOMAIN}/config_save",
            "if_revision": revision,
            "if_source_snapshot": source,
            "changes": changes,
        }
        try:
            await settings.async_request(_server_authorize, msg)
        except SettingsError as err:
            raise HomeAssistantError(str(err)) from err
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self.hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED, self._async_registry_changed))

    @callback
    def _async_registry_changed(self, event) -> None:
        self.async_write_ha_state()
