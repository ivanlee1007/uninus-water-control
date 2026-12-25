"""Uninus Water Control: monitoring and per-tank control."""

import asyncio
import logging
from pathlib import Path
from urllib.parse import urlsplit

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .config_api import register
from .inventory import (
    DOMAIN, inventory, is_farm_entry, is_zone_entry, tank_device_info, tank_subentry_snapshot,
    zone_device_info,
)
from .manual import ACTIONS, ManualController, manual_bindings
from .services import register as register_services
from .settings import ALARM_ENTITY_KINDS, PAIRS, Settings, SettingsError
from .topology_lifecycle import MARK, VERSION

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.NUMBER]


def _entry_platforms(entry, roles):
    """Platforms this entry type actually populates.

    BUTTON serves manual roles; SWITCH serves the zone-entry master switch.
    Forwarding SWITCH for legacy entries would needlessly load the switch
    component, whose generic switch.turn_on/turn_off entity services would
    then own those service calls for every entry of this integration.
    """
    if is_farm_entry(entry):
        # A farm entry owns no tanks and creates no entities; its cross-zone
        # alarm groups are driven by the runtime and managed in Options.
        return []
    platforms = [*PLATFORMS]
    if roles:
        platforms.append(Platform.BUTTON)
    if is_zone_entry(entry):
        platforms.append(Platform.SWITCH)
    return platforms
URL_BASE = f"/{DOMAIN}"
DASHBOARD_RESOURCE = f"{URL_BASE}/dashboard.js"
_RESOURCE_LOCK = f"{DOMAIN}.dashboard_resource_lock"
_RESOURCE_REMOVED = f"{DOMAIN}.dashboard_resource_removed"


def _integration_version() -> str:
    try:
        return str(Path(__file__).with_name("manifest.json").read_text(encoding="utf-8").split('"version"')[1].split('"')[1])
    except (IndexError, OSError, ValueError):
        return "0"


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Expose the single public module and its dashboard resource."""
    register(hass)
    register_services(hass)
    if hass.http is not None:
        from aiohttp import web
        from homeassistant.helpers.http import HomeAssistantView

        class DashboardModuleView(HomeAssistantView):
            url = f"{URL_BASE}/dashboard.js"
            name = f"{DOMAIN}:dashboard"
            requires_auth = False

            async def get(self, request: web.Request) -> web.FileResponse:
                return web.FileResponse(
                    Path(__file__).with_name("dashboard.js"),
                    headers={"Content-Type": "text/javascript", "Cache-Control": "no-store"},
                )

        hass.http.register_view(DashboardModuleView)
    _async_schedule_resource_registration(hass)
    return True


def _async_schedule_resource_registration(hass: HomeAssistant) -> None:
    """Register the dashboard resource once the Lovelace resource collection is ready.

    A one-shot ``EVENT_HOMEASSISTANT_STARTED`` listener can be missed when the
    core restarts quickly (the event fires before this listener registers), which
    silently skips registration. Instead, run a background task that waits (bounded)
    for the resource collection so the card's module resource converges on every
    start regardless of component startup ordering.
    """
    from homeassistant.components.lovelace.const import LOVELACE_DATA

    async def _ensure_when_ready() -> None:
        # Lovelace is a core component, ready on the live host by the time this
        # runs (the core is still `starting`). The bounded retry covers the rare
        # case where our setup briefly precedes it on a quick core restart.
        for _ in range(10):
            lovelace = hass.data.get(LOVELACE_DATA)
            if lovelace is not None and getattr(lovelace, "resources", None) is not None:
                break
            # Core already fully up with Lovelace still absent (a minimal core, as
            # in the subprocess tests): it will not appear, so stop and let the
            # ensure below skip cleanly. This keeps every integration setup
            # cost-free on a core without Lovelace, so the full suite stays fast.
            if hass.state is CoreState.running:
                break
            await asyncio.sleep(0.5)
        async with hass.data.setdefault(_RESOURCE_LOCK, asyncio.Lock()):
            if not hass.data.get(_RESOURCE_REMOVED):
                await _async_converge_dashboard_resource(hass)

    hass.async_create_task(_ensure_when_ready())


def _ours(hass: HomeAssistant, url: str) -> bool:
    """True only for resources that point at this integration's own module."""
    parts = urlsplit(url)
    if parts.path != DASHBOARD_RESOURCE:
        return False
    if not parts.netloc:
        return True
    # Absolute URL: accept it only when it targets our own instance. `server_host`
    # is frequently unset, so also compare against the internal/external URLs
    # (a resource saved as http://<our host>/… is ours even without server_host).
    own = [getattr(hass.config, "server_host", None)]
    for field in ("internal_url", "external_url"):
        value = getattr(hass.config, field, None)
        if value:
            own.append(urlsplit(value).netloc)
    own = [value for value in own if value]
    if not own:
        return False
    for value in own:
        if parts.netloc == value:
            return True
        own_host = urlsplit(f"http://{value}").hostname
        if parts.hostname and parts.hostname == own_host:
            return True
    return False


async def _async_ensure_dashboard_resource(hass: HomeAssistant) -> None:
    """Serialize startup and config-entry repairs of the shared resource."""
    async with hass.data.setdefault(_RESOURCE_LOCK, asyncio.Lock()):
        await _async_converge_dashboard_resource(hass)


def _storage_resources(hass: HomeAssistant):
    from homeassistant.components.lovelace.const import LOVELACE_DATA, MODE_STORAGE

    lovelace = hass.data.get(LOVELACE_DATA)
    mode = getattr(lovelace, "resource_mode", None)
    if mode is None:
        mode = getattr(lovelace, "mode", None)
    return getattr(lovelace, "resources", None) if mode == MODE_STORAGE else None


async def _async_converge_dashboard_resource(hass: HomeAssistant) -> None:
    """Create or update the Lovelace module resource so the card loads itself.

    Mirrors the documented pattern for integrations that ship a card: serve the
    file over HTTP, then register it in the storage-mode resource collection.
    Registration is idempotent and never blocks or fails integration setup.
    """
    resources = _storage_resources(hass)
    if resources is None:
        _LOGGER.warning(
            "Dashboard resource registration skipped (Lovelace storage mode unavailable). "
            "Add it manually under Settings > Dashboards > Resources: %s",
            DASHBOARD_RESOURCE,
        )
        return
    try:
        await resources.async_get_info()
    except Exception:  # noqa: BLE001 - registration is best effort
        _LOGGER.exception("Could not load the Lovelace resource collection; the dashboard card will not load automatically")
        return
    desired = f"{DASHBOARD_RESOURCE}?v={_integration_version()}"
    try:
        items = [item for item in resources.async_items()]
        ours = [item for item in items if _ours(hass, item.get("url") or "")]
        # Prefer a copy already at the desired version; otherwise adopt the first.
        keep = next((item for item in ours if item.get("url") == desired), None)
        if keep is None:
            keep = ours[0] if ours else None
        if keep is None:
            await resources.async_create_item({"res_type": "module", "url": desired})
            _LOGGER.info("Registered dashboard resource %s", desired)
            return
        if keep.get("url") != desired or keep.get("type") != "module":
            await resources.async_update_item(keep["id"], {"res_type": "module", "url": desired})
        # Converge to exactly one copy: redundant duplicates of our own module
        # would otherwise load the card twice.
        for item in ours:
            if item["id"] != keep["id"]:
                await resources.async_delete_item(item["id"])
        _LOGGER.info("Converged dashboard resource to %s", desired)
    except Exception:  # noqa: BLE001 - registration is best effort
        _LOGGER.exception("Could not register the dashboard resource; add it manually under Settings > Dashboards > Resources: %s", desired)


@callback
def _async_prune_levels(hass: HomeAssistant, entry: ConfigEntry, settings: Settings | None = None) -> None:
    """Remove only our registry records for projections no longer configured."""
    if MARK in entry.data and (settings is None or settings.topology is None or settings.topology_busy):
        # Pending and recovery states retain registry identity for restoration.
        return
    tanks = [tank for zone in (settings.zones if settings else inventory(entry)) for tank in zone["tanks"]]
    active_ids = {tank["id"] for tank in tanks}
    # Without an active settings owner, only remove rows for retired tanks.
    projected = [settings.with_thresholds(t) if settings else t for t in tanks]
    previews = {f"{t['id']}_refill_preview" for t in projected if settings is None or t["thresholds"].get("refill_lower_m") is not None}
    alarms = {f"{t['id']}_{kind}" for t in projected for policy, kind in ALARM_ENTITY_KINDS.items()
              if settings is None or PAIRS[policy][0] in t["thresholds"]}
    manual = settings.manual if settings else entry.options.get("manual") or {}
    roles = manual_bindings(settings.zones if settings else inventory(entry), manual)
    buttons = {f"{tank_id}_{role}_{action}" for tank_id, role in roles for action in ACTIONS}
    active_ids.update(f"{tank_id}_{role}_status" for tank_id, role in roles)
    registry = er.async_get(hass)
    for row in er.async_entries_for_config_entry(registry, entry.entry_id):
        if row.platform == DOMAIN and (
            (row.domain == Platform.SENSOR and row.unique_id not in active_ids | previews)
            or (row.domain == Platform.BINARY_SENSOR and row.unique_id not in alarms)
            or (row.domain == Platform.BUTTON and row.unique_id not in buttons)
        ):
            registry.async_remove(row.entity_id)


@callback
def async_prune_disabled_levels(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reconcile committed options when a disabled entry will not set up again."""
    if entry.disabled_by and entry.state is ConfigEntryState.NOT_LOADED:
        _async_prune_levels(hass, entry)


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Introduce the lifecycle schema without implicitly enrolling old entries."""
    if entry.version == 1 and MARK not in entry.data:
        hass.config_entries.async_update_entry(entry, version=VERSION)
        return True
    return False


def _async_remove_legacy_controller_device(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete the empty legacy controller device; zone devices own all entities.

    v0.16.0 created one controller device (identifier (DOMAIN, entry_id)) then
    re-parented every entity onto per-zone devices, leaving it empty. Remove it
    only while no entity — disabled ones included — still references it.

    A zone entry is exempt: its entry-level device IS the zone device.
    """
    if is_zone_entry(entry):
        return
    dev_reg = dr.async_get(hass)
    legacy = dev_reg.async_get_device(identifiers={(DOMAIN, entry.entry_id)})
    if legacy is None:
        return
    if er.async_entries_for_device(er.async_get(hass), legacy.id, include_disabled_entities=True):
        return
    dev_reg.async_remove_device(legacy.id)


def _async_prune_orphan_tank_devices(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove tank devices orphaned by a deleted tank subentry.

    Core unlinks a deleted subentry's devices but never removes them; the
    empty shells stay until this sweep. Only devices whose subentry ID is no
    longer configured and that hold no entity — disabled ones included — are
    touched, so a device that merely lost its registry rows mid-reload
    survives until it is really empty.
    """
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    live = set(entry.subentries)
    prefix = f"{entry.entry_id}:"
    for device in list(dev_reg.devices.values()):
        for domain, ident in device.identifiers:
            if domain != DOMAIN or not ident.startswith(prefix):
                continue
            if ident[len(prefix):] in live:
                continue
            if er.async_entries_for_device(ent_reg, device.id, include_disabled_entities=True):
                continue
            dev_reg.async_remove_device(device.id)
            break


async def _async_zone_entry_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reconcile a loaded zone entry whose tank subentries or title changed.

    Subentry add/reconfigure/delete mutates the parent entry and fires this
    listener (the tank subentry flow deliberately does not request a second
    reload). A changed tank set or title needs a reload so the platforms
    rebuild with the new inventory and device bindings. Options-only edits
    carry the same snapshot: entities read the zone policy live and the
    policy writer reconciles its own projections, so nothing reloads there.
    """
    runtime = getattr(entry, "runtime_data", None)
    if runtime is None or entry.state is not ConfigEntryState.LOADED:
        return
    snapshot = tank_subentry_snapshot(entry)
    if snapshot == runtime.tank_snapshot:
        # Options-only or projection-only change (scale/threshold rows):
        # converge the runtime and the entity projections in place. A
        # structural change above tears the platforms down and rebuilds.
        runtime.auto.reconcile()
        from .sensor import async_reconcile_settings

        await async_reconcile_settings(hass, entry, runtime.settings)
        return
    runtime.tank_snapshot = snapshot
    hass.config_entries.async_schedule_reload(entry.entry_id)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Reconcile the registry and load the current sensors."""
    from .auto import AutoController

    settings = Settings(hass, entry)
    try:
        await settings.async_initialize()
    except SettingsError as err:
        restart = str(err) == "topology_restart_required"
        message = ("Water topology handoff awaits a fresh Home Assistant process. Keep the independent cutoff in effect."
                   if restart else "Water topology recovery required. Output identity and physical state are unverified. "
                   "Use the independent device cutoff; restore the matching backup before restarting.")
        raise ConfigEntryError(message, translation_domain=DOMAIN, translation_key=str(err)) from None
    _async_prune_levels(hass, entry, settings)
    runtime = ManualController(hass, entry, settings)
    from .history import OperationHistory
    runtime.history = OperationHistory(hass, entry)
    try:
        await runtime.history.async_load()
    except Exception:  # noqa: BLE001 - corrupt history must not block setup
        _LOGGER.exception("operation history restore failed; starting empty")
    runtime.auto = AutoController(hass, entry, settings, runtime)
    await runtime.auto.async_initialize()
    entry.runtime_data = runtime
    _zone_version = _integration_version()
    dev_reg = dr.async_get(hass)
    for _zone in runtime.zones:
        dev_reg.async_get_or_create(
            config_entry_id=entry.entry_id,
            **zone_device_info(entry, _zone),
            sw_version=_zone_version,
        )
        if is_zone_entry(entry):
            # One device per tank subentry. Entities bind the stable subentry
            # ID, so deleting a tank cleans up exactly its entities and this
            # device loses its association without touching sibling tanks.
            for _tank in _zone["tanks"]:
                dev_reg.async_get_or_create(
                    config_entry_id=entry.entry_id,
                    config_subentry_id=_tank["id"],
                    **tank_device_info(entry, _tank),
                    sw_version=_zone_version,
                )
    platforms = _entry_platforms(entry, runtime.roles)
    try:
        await hass.config_entries.async_forward_entry_setups(entry, platforms)
    except BaseException:
        runtime.auto.detach()
        raise
    runtime.activate()
    runtime.auto.activate()
    _async_remove_legacy_controller_device(hass, entry)
    if is_zone_entry(entry):
        # Sweep devices orphaned by an earlier subentry deletion, then start
        # the reconcile listener. A subentry mutation arriving while this
        # setup is still in progress is skipped by the listener's state check;
        # that narrow window only matters for API-driven mutations during a
        # reload and converges on the next reload.
        _async_prune_orphan_tank_devices(hass, entry)
        runtime.tank_snapshot = tank_subentry_snapshot(entry)
        runtime.zone_update_unsub = entry.add_update_listener(_async_zone_entry_updated)
    # Config-entry setup runs again on a warm reinstall; component setup does
    # not. Repair the collection before reporting the new entry as loaded.
    from homeassistant.components.lovelace.const import LOVELACE_DATA

    if hass.http is not None and hass.data.get(LOVELACE_DATA) is not None:
        await _async_ensure_dashboard_resource(hass)
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove our shared module only after the last entry is permanently removed."""
    async with hass.data.setdefault(_RESOURCE_LOCK, asyncio.Lock()):
        if any(other.entry_id != entry.entry_id for other in hass.config_entries.async_entries(DOMAIN)):
            return
        # A delayed component-startup check must not restore the removed
        # resource. A subsequent config-entry setup still registers normally.
        hass.data[_RESOURCE_REMOVED] = True
        if (resources := _storage_resources(hass)) is None:
            return
        await resources.async_get_info()
        for item in list(resources.async_items()):
            if _ours(hass, item.get("url") or ""):
                await resources.async_delete_item(item["id"])


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload the sensors and their source listeners before pruning stale rows."""
    runtime = entry.runtime_data
    # Retire the reconcile listener first: a subentry mutation during unload
    # must not schedule a reload this unload is still answering.
    if (unsub := getattr(runtime, "zone_update_unsub", None)) is not None:
        runtime.zone_update_unsub = None
        unsub()
    automatic_closed, manual_closed = await asyncio.gather(runtime.auto.async_close(), runtime.async_close())
    if not automatic_closed or not manual_closed:
        # Core has already entered UNLOAD_IN_PROGRESS and a false result is
        # terminal (FAILED_UNLOAD). Keep the old owner for late OFF cleanup.
        runtime.require_restart()
        return False
    async with runtime.settings.lock:
        platforms = _entry_platforms(entry, runtime.roles)
        if not await hass.config_entries.async_unload_platforms(entry, platforms):
            runtime.require_restart()
            return False
        runtime.detach()
        runtime.auto.detach()
        _async_prune_levels(hass, entry, runtime.settings)
    return True
