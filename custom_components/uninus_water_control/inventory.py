"""Canonical configuration records; never mutate config entry contents in place."""

from math import isfinite
from pathlib import Path
from typing import NotRequired, TypedDict
from uuid import uuid4

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.entity_registry import EntityRegistry

DOMAIN = "uninus_water_control"
TITLE = "Uninus Water Control"
DISPLAY_SCALES = "display_scales_m"
AUTO_REFILL_CUTOFF = "auto_refill_cutoff"
DEVICE_MANUFACTURER = "UNiNUS"
DEVICE_MODEL = "Water control"
SUBENTRY_TYPE_TANK = "tank"
ZONE_ENTRY_MODEL = "zone"
FARM_ENTRY_MODEL = "farm"
# Subentry data fields the reconciler applies in place. A change confined to
# them (the card's scale writeback, per-tank threshold rows) must not tear
# down the platforms; everything else is structural and reloads.
LIVE_SUBENTRY_DATA = ("scale_max_m", "thresholds")


def integration_version() -> str:
    """Read the shipped integration version from the manifest."""
    try:
        return str(Path(__file__).with_name("manifest.json").read_text(encoding="utf-8").split('"version"')[1].split('"')[1])
    except (IndexError, OSError, ValueError):
        return "0"


def controller_device_info(entry: ConfigEntry) -> dict:
    """Link every projected entity to this config entry's controller device."""
    return {
        "identifiers": {(DOMAIN, entry.entry_id)},
        "name": entry.title,
        "manufacturer": DEVICE_MANUFACTURER,
        "model": DEVICE_MODEL,
    }


def zone_device_info(entry: ConfigEntry, zone: dict) -> dict:
    """One device per water zone; entities re-parent here when device_info changes.

    A zone entry IS one zone, so its zone device is the entry-level device;
    legacy entries keep one device per topology zone.
    """
    if is_zone_entry(entry):
        identifier, name = entry.entry_id, entry.title
    else:
        identifier, name = f"{entry.entry_id}:{zone['id']}", zone["name"]
    return {
        "identifiers": {(DOMAIN, identifier)},
        "name": name,
        "manufacturer": DEVICE_MANUFACTURER,
        "model": DEVICE_MODEL,
    }


def tank_device_info(entry: ConfigEntry, tank) -> dict:
    """One device per tank subentry of a zone entry, bound to its stable ID.

    Accepts a tank record or a bare tank/subentry ID; a record also carries
    the device name.
    """
    if isinstance(tank, dict):
        identifier, name = tank["id"], tank["name"]
    else:
        identifier, name = tank, None
    info = {
        "identifiers": {(DOMAIN, f"{entry.entry_id}:{identifier}")},
        "manufacturer": DEVICE_MANUFACTURER,
        "model": DEVICE_MODEL,
    }
    if name is not None:
        info["name"] = name
    return info


def is_zone_entry(entry: ConfigEntry) -> bool:
    """True when this entry IS one water zone; its tanks are subentries."""
    return entry.data.get("model") == ZONE_ENTRY_MODEL


def is_farm_entry(entry: ConfigEntry) -> bool:
    """True when this entry owns farm-level cross-zone alarm groups.

    A farm entry has no tanks, refill or thresholds of its own; it only
    owns alarm groups whose members are tank subentries of zone entries.
    """
    return entry.data.get("model") == FARM_ENTRY_MODEL


def tank_subentry_snapshot(entry: ConfigEntry) -> dict:
    """Structural fingerprint of the entry title and tank subentries.

    The zone-entry update listener compares this against the loaded runtime
    copy: a change means the inventory or labels moved and platforms must
    rebuild. Projection-only data (scale, per-tank thresholds) is excluded —
    the reconciler applies those in place — and Options-only edits carry the
    same snapshot: entities read the zone policy live.
    """
    return {
        "title": entry.title,
        "tanks": {
            ident: [subentry.subentry_type, subentry.title,
                    {key: value for key, value in (subentry.data or {}).items()
                     if key not in LIVE_SUBENTRY_DATA}]
            for ident, subentry in entry.subentries.items()
        },
    }


class Tank(TypedDict):
    id: str
    name: str
    level_sensor: str
    level_sensor_registry_id: NotRequired[str]
    refill_switch: str | None
    alarm_switch: str | None
    refill_switch_registry_id: NotRequired[str]
    alarm_switch_registry_id: NotRequired[str]
    auto_refill_cutoff: NotRequired[list[str | None]]
    thresholds: NotRequired[dict[str, float]]
    scale_max_m: NotRequired[float | None]


class Zone(TypedDict):
    id: str
    name: str
    tanks: list[Tank]


def registry_identity(row):
    """A rename retains authority; a provider, device or unique-ID change does not."""
    return [row.id, row.domain, row.platform, row.config_entry_id, row.device_id, row.unique_id]


def new_tank(registry: EntityRegistry, fields: dict, tank_id: str | None = None) -> Tank:
    """Build one tank record, preserving its identity on edit."""
    tank = Tank(
        id=tank_id or uuid4().hex,
        name=fields["tank_name"].strip(),
        level_sensor=fields["level_sensor"],
        refill_switch=fields.get("refill_switch"),
        alarm_switch=fields.get("alarm_switch"),
    )
    if source := registry.async_get(tank["level_sensor"]):
        tank["level_sensor_registry_id"] = source.id
    for field in ("refill_switch", "alarm_switch"):
        if (ident := tank[field]) and (row := registry.async_get(ident)):
            tank[f"{field}_registry_id"] = row.id
    return tank


def new_zone(registry: EntityRegistry, fields: dict) -> Zone:
    """Build an initial zone and its mandatory first tank."""
    return Zone(id=uuid4().hex, name=fields["zone_name"].strip(), tanks=[new_tank(registry, fields)])


def level_source(registry: EntityRegistry, tank: Tank) -> str | None:
    """Resolve a binding without substituting a different registered source."""
    return binding_source(registry, tank, "level_sensor")


def binding_source(registry: EntityRegistry, tank: Tank, field: str) -> str | None:
    """Resolve a persisted input or passive output without inheriting an alias."""
    if f"{field}_registry_id" in tank:
        source = registry.async_get(tank[f"{field}_registry_id"])
        return source.entity_id if source is not None else None
    # Unregistered (including legacy name-only) bindings cannot distinguish
    # unregistered replacements. Never infer ownership of a new registry row.
    entity_id = tank.get(field)
    return None if entity_id and registry.async_is_registered(entity_id) else entity_id


def legacy_inventory(entry: ConfigEntry) -> list[Zone]:
    return entry.options["zones"] if "zones" in entry.options else entry.data["zones"]


def tank_from_subentry(subentry) -> Tank:
    """Build one tank record from a tank subentry; subentry_id is the stable identity."""
    data = subentry.data or {}
    tank = Tank(
        id=subentry.subentry_id,
        name=(data.get("name") or subentry.title or "").strip(),
        level_sensor=data["level_sensor"],
        refill_switch=data.get("refill_switch"),
        alarm_switch=data.get("alarm_switch"),
    )
    for field in ("level_sensor", "refill_switch", "alarm_switch"):
        if registry_id := data.get(field + "_registry_id"):
            tank[field + "_registry_id"] = registry_id
    if isinstance(data.get("thresholds"), dict):
        tank["thresholds"] = dict(data["thresholds"])
    if isinstance(data.get("auto_refill_cutoff"), list):
        tank["auto_refill_cutoff"] = list(data["auto_refill_cutoff"])
    scale = data.get("scale_max_m")
    if (isinstance(scale, (int, float)) and not isinstance(scale, bool)
            and isfinite(scale) and scale > 0):
        tank["scale_max_m"] = float(scale)
    return tank


def inventory(entry: ConfigEntry) -> list[Zone]:
    """New model: the entry IS one zone and its tanks are subentries.

    Farm entries own cross-zone alarm groups and carry no zones of their
    own. Legacy entries (no zone marker) keep the old topology path.
    """
    if is_farm_entry(entry):
        return []
    if is_zone_entry(entry):
        tanks = [tank_from_subentry(sub) for sub in entry.subentries.values()]
        return [Zone(id=entry.entry_id, name=entry.title, tanks=tanks)]
    from .topology_lifecycle import MARK, witness

    if MARK not in entry.data:
        return legacy_inventory(entry)
    owner = getattr(entry, "runtime_data", None)
    return owner.zones if owner and owner.enrollment == witness(entry) else []
