"""Diagnostics support: a read-only, redacted snapshot for troubleshooting."""

from collections.abc import Mapping

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .inventory import integration_version


def _json_safe(value):
    """Rebuild mappings and lists so ConfigEntry proxy types never leak into the dump."""
    if isinstance(value, Mapping):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


async def async_get_config_entry_diagnostics(hass: HomeAssistant, config_entry: ConfigEntry) -> dict:
    """Return configuration and runtime state."""
    result = {
        "integration_version": integration_version(),
        "entry": {
            "title": config_entry.title,
            "version": config_entry.version,
            "state": config_entry.state.name,
            "settings": dict(config_entry.data),
            "options": config_entry.options,
        },
    }
    runtime = getattr(config_entry, "runtime_data", None)
    if runtime is not None:
        result["zones"] = [
            {"id": zone["id"], "name": zone["name"],
             "tanks": [{"id": tank["id"], "name": tank["name"], "level_sensor": tank.get("level_sensor")}
                       for tank in zone["tanks"]]}
            for zone in runtime.settings.zones
        ]
        result["automatic"] = runtime.auto.view()
        result["manual"] = {f"{role.tank_id}:{role.name}": role.snapshot()
                            for role in runtime.roles.values()}
    return _json_safe(result)
