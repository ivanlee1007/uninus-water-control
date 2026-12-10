"""Zone-level automatic-control master switch on the zone device.

One switch per zone entry; legacy entries keep their current behaviour and
get no entity. The flag lives in the entry's Options zone policy and the
engine reads it through the same projection as thresholds. Default ON
preserves prior behaviour; turning it off zeroes every demand, and turning
it back on resumes ordinary hysteresis semantics.
"""

from __future__ import annotations

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback, async_get_current_platform,
)

from .inventory import Zone, is_zone_entry, zone_device_info
from .settings import SettingsError


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Expose the automatic-control master on the zone device (zone entries)."""
    if not is_zone_entry(entry):
        return
    platform = async_get_current_platform()
    entry.runtime_data.settings.platforms[platform.domain] = platform
    async_add_entities(
        ZoneMasterSwitch(entry, zone) for zone in entry.runtime_data.settings.zones
    )


async def _server_authorize() -> None:
    """Integration-originated writes; HA already authorized the service call."""
    return None


class ZoneMasterSwitch(SwitchEntity):
    """Pause or resume the whole zone's automatic control at once."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(self, entry: ConfigEntry, zone: Zone) -> None:
        self._entry = entry
        self._zone = zone
        self._zone_id = zone["id"]
        self._attr_device_info = zone_device_info(entry, zone)
        self._attr_unique_id = f"{zone['id']}_auto_master"
        self._attr_translation_key = "auto_master"

    @property
    def is_on(self) -> bool:
        settings = self._entry.runtime_data.settings
        zone = next((z for z in settings.zones if z["id"] == self._zone_id), self._zone)
        return bool(settings._zone_policy(zone).get("auto_master", True))

    async def async_turn_on(self, **kwargs) -> None:
        await self._commit(True)

    async def async_turn_off(self, **kwargs) -> None:
        await self._commit(False)

    async def _commit(self, value: bool) -> None:
        settings = self._entry.runtime_data.settings
        try:
            await settings.async_edit_zone_policy({"auto_master": value}, _server_authorize)
        except SettingsError as err:
            raise HomeAssistantError(str(err)) from err
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self.hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED, self._async_registry_changed))

    @callback
    def _async_registry_changed(self, event) -> None:
        self.async_write_ha_state()