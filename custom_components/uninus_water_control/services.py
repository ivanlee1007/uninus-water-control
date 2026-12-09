"""Read-only service surface for automations and external tooling.

Actuation services are intentionally not registered here: every output command
must pass the per-binding admission and authenticated-principal checks that a
service call from an automation cannot satisfy (see button.py and config_api.py).
This module exposes one consolidated, read-only status snapshot instead, so
automations can react to water state without a second, less-guarded control
path to a physical output.
"""

import voluptuous as vol

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError

from .inventory import DOMAIN, integration_version

GET_STATUS = "get_status"
_KEY =f"{DOMAIN}.services"

GET_STATUS_SCHEMA = vol.Schema({})


async def async_handle_get_status(call: ServiceCall) -> dict:
    """Return one consolidated JSON-safe snapshot; never actuates an output."""
    entry = next(
        (candidate for candidate in call.hass.config_entries.async_entries(DOMAIN)
         if candidate.state is ConfigEntryState.LOADED
         and getattr(candidate, "runtime_data", None) is not None),
        None,
    )
    if entry is None:
        raise HomeAssistantError("Uninus Water Control has no loaded config entry")
    runtime = entry.runtime_data
    return {
        "version": integration_version(),
        "entry_title": entry.title,
        "zones": [
            {"id": zone["id"], "name": zone["name"],
             "tanks": [{"id": tank["id"], "name": tank["name"],
                        "level_sensor": tank.get("level_sensor")}
                       for tank in zone["tanks"]]}
            for zone in runtime.settings.zones
        ],
        "automatic": runtime.auto.view(),
        "manual": {f"{role.tank_id}:{role.name}": role.snapshot()
                   for role in runtime.roles.values()},
    }


def register(hass: HomeAssistant) -> None:
    """Register the read-only status service once per core instance."""
    if _KEY in hass.data:
        return
    hass.services.async_register(
        DOMAIN,
        GET_STATUS,
        async_handle_get_status,
        schema=GET_STATUS_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.data[_KEY] = True
