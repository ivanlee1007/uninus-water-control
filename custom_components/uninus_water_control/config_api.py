"""Register the authenticated card-settings transport once per Core."""

import asyncio
from functools import partial

import voluptuous as vol
from homeassistant.components import websocket_api as ws
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError, Unauthorized

from .inventory import DOMAIN, is_zone_entry
from .settings import ENTRY, IDENT, KEY, TOKEN, SettingsError, _card_ident, matches
from .topology_lifecycle import MARK, enrollment_fence, valid_witness, witness


async def _authorize(hass, connection):
    current = await hass.auth.async_get_user(connection.user.id)
    token = hass.auth.async_get_refresh_token(connection.refresh_token_id)
    if (current is None or not current.is_active or not current.is_admin or current.system_generated
            or token is None or token.user is not current):
        raise Unauthorized
    return current


def _version(value):
    if type(value) is not int or value != 1:
        raise vol.Invalid("Unsupported version")
    return value


def _pattern(pattern):
    def validate(value):
        if not matches(pattern, value):
            raise vol.Invalid("Invalid settings identifier")
        return value
    return validate


def _tank_ident(value):
    """Tank ids are 32-hex on legacy entries and subentry ULIDs on zone entries.

    The engine membership checks stay authoritative; this only keeps the
    transport schema from rejecting the ULID form the card DTOs carry.
    """
    if not _card_ident(value):
        raise vol.Invalid("Invalid settings identifier")
    return value


async def _dispatch(hass, connection, msg):
    authorize = partial(_authorize, hass, connection)
    topology_get = msg["type"] == f"{DOMAIN}/topology_get"
    topology = topology_get or msg["type"] == f"{DOMAIN}/topology_save"

    async def owned(settings):
        # No suspension between the final current-principal check under the gate
        # and sending the resulting private data to this connection.
        try:
            result = await settings.async_request(authorize, msg)
        except Unauthorized:
            connection.send_error(msg["id"], "unauthorized", "Unauthorized")
        except SettingsError as err:
            code = str(err)
            if topology and code == "settings_unavailable" and settings.topology_busy:
                code = "topology_recovery_required"
            connection.send_error(msg["id"], code, code)
        else:
            connection.send_result(msg["id"], result)

    try:
        await authorize()
        entry = hass.config_entries.async_get_entry(msg["entry_id"])
        runtime = getattr(entry, "runtime_data", None) if entry and entry.domain == DOMAIN else None
        if entry and entry.domain == DOMAIN and topology:
            if not (is_zone_entry(entry) and topology_get):
                # A zone entry has no CAS ownership; only the read-only
                # topology_get projection is admitted, inventory edits stay
                # on the native subentry surface.
                if MARK not in entry.data:
                    raise SettingsError("topology_not_enrolled")
                marked = witness(entry)
                if not valid_witness(marked):
                    raise SettingsError("topology_recovery_required")
                if reason := enrollment_fence(hass, entry):
                    raise SettingsError(reason)
                if marked["phase"] == "requested":
                    raise SettingsError("topology_restart_required")
            busy = runtime and runtime.settings.topology_busy and not (topology_get and runtime.settings.indeterminate_topology)
            if busy or (runtime is None and entry.state is ConfigEntryState.SETUP_ERROR):
                raise SettingsError("topology_recovery_required")
        if runtime is None:
            raise SettingsError("entry_not_loaded")
        if topology_get:
            runtime.settings.require_live(reconcile=True)
        else:
            runtime.settings.require_live()
        await asyncio.shield(hass.async_create_task(owned(runtime.settings), "water card settings"))
    except SettingsError as err:
        connection.send_error(msg["id"], str(err), str(err))


_BASE = {vol.Required("version"): _version, vol.Required("entry_id"): _pattern(ENTRY)}


@ws.websocket_command({vol.Required("type"): f"{DOMAIN}/config_get", **_BASE})
@ws.require_admin
@ws.async_response
async def get_config(hass, connection, msg):
    await _dispatch(hass, connection, msg)


@ws.websocket_command({vol.Required("type"): f"{DOMAIN}/config_save", **_BASE,
                       vol.Required("if_revision"): _pattern(TOKEN), vol.Required("if_source_snapshot"): _pattern(TOKEN),
                       vol.Required("changes"): dict})
@ws.require_admin
@ws.async_response
async def save_config(hass, connection, msg):
    await _dispatch(hass, connection, msg)


@ws.websocket_command({vol.Required("type"): f"{DOMAIN}/topology_save", **_BASE,
                       vol.Required("if_revision"): _pattern(TOKEN), vol.Required("if_source_snapshot"): _pattern(TOKEN),
                       vol.Required("zones"): list, vol.Required("remove"): dict, vol.Required("changes"): dict})
@ws.require_admin
@ws.async_response
async def save_topology(hass, connection, msg):
    await _dispatch(hass, connection, msg)


@ws.websocket_command({vol.Required("type"): f"{DOMAIN}/topology_get", **_BASE})
@ws.require_admin
@ws.async_response
async def get_topology(hass, connection, msg):
    await _dispatch(hass, connection, msg)


async def _dispatch_auto(hass, connection, msg):
    authorize = partial(_authorize, hass, connection)
    enabling = msg.get("enabled") is True

    async def authorize_owner():
        await authorize()
        if (hass.config_entries.async_get_entry(msg["entry_id"]) is not entry
                or getattr(entry, "runtime_data", None) is not runtime):
            raise SettingsError("entry_not_loaded")
        if enabling:
            runtime.settings.require_live()

    async def owned():
        async with runtime.settings.lock:
            await authorize_owner()
            if enabling:
                data = await runtime.settings.async_read()
                if not await runtime.auto.async_verify_mode():
                    raise SettingsError("readback_required")
                await authorize_owner()
                await runtime.settings.async_use(data)
            if "enabled" in msg:
                await runtime.auto.async_set(msg["tank_id"], msg["enabled"], authorize_owner,
                                             cutoff_confirmed=msg.get("cutoff_confirmed", False))
                history = getattr(runtime, "history", None)
                if history is not None:
                    history.record(
                        "auto_arm" if msg["enabled"] else "auto_disarm",
                        zone_id=msg["entry_id"] if is_zone_entry(entry) else None,
                        tank_id=msg["tank_id"],
                        actor=connection.user.id if connection.user else None,
                        result="ok",
                    )
            else:
                await runtime.auto.async_verify_mode()
            await authorize_owner()
            connection.send_result(msg["id"], runtime.auto.view())

    try:
        await authorize()
        entry = hass.config_entries.async_get_entry(msg["entry_id"])
        runtime = getattr(entry, "runtime_data", None) if entry and entry.domain == DOMAIN else None
        if runtime is None:
            raise SettingsError("entry_not_loaded")
        await asyncio.shield(hass.async_create_task(owned(), "water automatic mode"))
    except Unauthorized:
        connection.send_error(msg["id"], "unauthorized", "Unauthorized")
    except SettingsError as err:
        if "enabled" in msg:
            ent = hass.config_entries.async_get_entry(msg["entry_id"])
            rt = getattr(ent, "runtime_data", None) if ent is not None else None
            history = getattr(rt, "history", None) if rt is not None else None
            if history is not None:
                history.record(
                    "auto_arm" if msg.get("enabled") else "auto_disarm",
                    zone_id=msg["entry_id"] if ent is not None and is_zone_entry(ent) else None,
                    tank_id=msg["tank_id"],
                    actor=connection.user.id if connection.user else None,
                    result="error",
                    reason=str(err),
                )
        connection.send_error(msg["id"], str(err), str(err))
    except HomeAssistantError:
        connection.send_error(msg["id"], "auto_mode_failed", "Could not change automatic mode")


_AUTO_BASE = {vol.Required("entry_id"): _pattern(ENTRY), vol.Optional("version"): _version}


@ws.websocket_command({vol.Required("type"): f"{DOMAIN}/auto/get", **_AUTO_BASE})
@ws.require_admin
@ws.async_response
async def get_auto(hass, connection, msg):
    await _dispatch_auto(hass, connection, msg)


@ws.websocket_command({vol.Required("type"): f"{DOMAIN}/auto/set", **_AUTO_BASE,
                       vol.Required("tank_id"): _tank_ident, vol.Required("enabled"): bool,
                       vol.Optional("cutoff_confirmed"): bool})
@ws.require_admin
@ws.async_response
async def set_auto(hass, connection, msg):
    await _dispatch_auto(hass, connection, msg)


@ws.websocket_command({vol.Required('type'): f'{DOMAIN}/alarm_group/set', **_AUTO_BASE,
                       vol.Required('group_id'): _pattern(IDENT),
                       vol.Required('binding_version'): _pattern(IDENT),
                       vol.Required('action'): vol.In(('arm', 'disarm', 'reset', 'rearm_member')),
                       vol.Optional('tank_id'): _tank_ident})
@ws.require_admin
@ws.async_response
async def set_alarm_group(hass, connection, msg):
    action, tank_id = msg['action'], msg.get('tank_id')
    stopping = action == 'disarm'

    async def require_current_owner():
        await _authorize(hass, connection)
        if (hass.config_entries.async_get_entry(entry.entry_id) is not entry
                or getattr(entry, 'runtime_data', None) is not runtime):
            raise SettingsError('entry_not_loaded')
        if not stopping:
            runtime.settings.require_live()

    async def owned():
        async with runtime.settings.lock:
            await require_current_owner()
            if not stopping:
                data = await runtime.settings.async_read()
                if not await runtime.auto.async_verify_mode():
                    raise SettingsError('readback_required')
                await require_current_owner()
                await runtime.settings.async_use(data)
                await require_current_owner()
            # OFF must remain available from the retained owner when storage
            # or the topology writer is unavailable. No raw target is accepted.
            await runtime.auto.async_alarm_group(msg['group_id'], action, tank_id=tank_id,
                                                authorize=require_current_owner, expected=expected)
            await require_current_owner()
            connection.send_result(msg['id'], runtime.auto.view())

    try:
        await _authorize(hass, connection)
        if (action == 'rearm_member') != (tank_id is not None):
            raise SettingsError('invalid_format')
        entry = hass.config_entries.async_get_entry(msg['entry_id'])
        runtime = getattr(entry, 'runtime_data', None) if entry and entry.domain == DOMAIN else None
        if runtime is None:
            raise SettingsError('entry_not_loaded')
        await require_current_owner()
        expected = runtime.auto.prepare_alarm_group(msg['group_id'], msg['binding_version'], stopping=stopping)
        await asyncio.shield(hass.async_create_task(owned(), 'water shared alarm command'))
    except Unauthorized:
        connection.send_error(msg['id'], 'unauthorized', 'Unauthorized')
    except SettingsError as err:
        connection.send_error(msg['id'], str(err), str(err))
    except HomeAssistantError:
        connection.send_error(msg['id'], 'alarm_group_failed', 'Could not change shared alarm state')


@ws.websocket_command({vol.Required("type"): f"{DOMAIN}/history_get",
                       vol.Required("entry_id"): _pattern(ENTRY),
                       vol.Optional("limit"): vol.All(vol.Coerce(int), vol.Range(min=1, max=200))})
@ws.require_admin
@ws.async_response
async def get_history(hass, connection, msg):
    """Read the persisted operation history of one entry, newest first."""
    entry = hass.config_entries.async_get_entry(msg["entry_id"])
    runtime = getattr(entry, "runtime_data", None) if entry is not None else None
    if entry is None or entry.state is not ConfigEntryState.LOADED or runtime is None:
        connection.send_error(msg["id"], "entry_not_loaded", "entry_not_loaded")
        return
    history = getattr(runtime, "history", None)
    if history is None:
        connection.send_error(msg["id"], "history_unavailable", "history_unavailable")
        return
    connection.send_result(msg["id"], {
        "entry_id": msg["entry_id"],
        "records": history.recent(msg.get("limit", 50)),
    })


@callback
def register(hass):
    if KEY not in hass.data:
        ws.async_register_command(hass, get_config)
        ws.async_register_command(hass, save_config)
        ws.async_register_command(hass, get_topology)
        ws.async_register_command(hass, save_topology)
        ws.async_register_command(hass, get_auto)
        ws.async_register_command(hass, set_auto)
        ws.async_register_command(hass, set_alarm_group)
        ws.async_register_command(hass, get_history)
        hass.data[KEY] = True
