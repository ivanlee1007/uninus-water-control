"""Native configuration for a single water controller."""

from __future__ import annotations

import asyncio
from copy import deepcopy

import voluptuous as vol
from homeassistant.components.http.const import KEY_HASS_REFRESH_TOKEN_ID, KEY_HASS_USER
from homeassistant.config_entries import ConfigEntry, ConfigEntryState, ConfigFlow, ConfigFlowResult, OptionsFlowWithReload
from homeassistant.core import HomeAssistant, callback, valid_entity_id
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.http import current_request
from homeassistant.helpers.selector import BooleanSelector, EntitySelector, NumberSelector, SelectSelector, TextSelector

from . import async_prune_disabled_levels
from .auto import refill_output
from .binding_validation import binding_errors
from .inventory import (
    AUTO_REFILL_CUTOFF, DOMAIN, TITLE, Zone, binding_source, inventory, level_source,
    new_tank, new_zone, registry_identity,
)
from .manual import DEFAULT_SECONDS, ROLES, output_conflicts, output_row, source_conflicts
from .settings import LEGACY_PROVENANCE, PAIRS, Settings, SettingsError
from .topology_lifecycle import (
    MARK,
    MAX_RUNTIME_SECONDS,
    VERSION as TOPOLOGY_VERSION,
    enrollment_fence,
    request_enrollment,
    valid_witness,
    witness,
)

LEVEL_SENSOR = "level_sensor"
ENTITY_FIELDS = {LEVEL_SENSOR: "sensor", "refill_switch": "switch", "alarm_switch": "switch"}
_ZONE_ALARM_LEVELS = {"low": "alarm_lower_m", "high": "high_alarm_upper_m"}
_ALARM_LEVEL_SLIDER = {"min": 0, "max": 5, "step": 0.05, "mode": "slider", "unit_of_measurement": "m"}


class _AlarmSlider(NumberSelector):
    """Accept an unchanged legacy value even when the UI range is narrower."""

    def __init__(self, config, original):
        super().__init__(config)
        self._original = original

    def __call__(self, value):
        if type(value) not in (int, float) or value != value:
            raise vol.Invalid("An alarm setting must be a number")
        if value == self._original:
            return self._original
        try:
            return super().__call__(value)
        except OverflowError as err:
            raise vol.Invalid("Alarm setting outside slider range") from err


def _zone_parameter_fields(values, original):
    fields = {
        vol.Optional("refill_enabled", description={"suggested_value": values["refill_enabled"]}): BooleanSelector(),
    }
    for field in PAIRS["refill"]:
        fields[vol.Optional(field, description={"suggested_value": values[field]})] = NumberSelector({"mode": "box"})
    for direction, field in _ZONE_ALARM_LEVELS.items():
        enabled = f"{direction}_alarm_enabled"
        fields[vol.Optional(enabled, description={"suggested_value": values[enabled]})] = BooleanSelector()
        value = values[field]
        # An unset threshold has no suggestion; disabling never blanks a value.
        marker = vol.Optional(field, description=None if value is None else {"suggested_value": value})
        fields[marker] = _AlarmSlider(_ALARM_LEVEL_SLIDER, original[field])
    clears = values.get("clear_alarm_thresholds")
    fields[vol.Optional("clear_alarm_thresholds", description={"suggested_value": clears} if clears else None)] = (
        SelectSelector({"options": list(_ZONE_ALARM_LEVELS), "multiple": True, "mode": "dropdown",
                        "translation_key": "clear_alarm_thresholds"})
    )
    return fields


def _zone_parameter_values(zone):
    refill, low, high = (zone.get(name) for name in ("refill", "alarm", "high_alarm"))
    return {
        "refill_enabled": refill is not None,
        **dict(zip(PAIRS["refill"], refill or (None, None), strict=True)),
        "alarm_lower_m": low[0] if low is not None else None,
        "high_alarm_upper_m": high[0] if high is not None else None,
        "low_alarm_enabled": zone["low_alarm_enabled"],
        "high_alarm_enabled": zone["high_alarm_enabled"],
    }


def _zone_parameter_delta(zone, original, values):
    delta = {}
    refill = [values[field] for field in PAIRS["refill"]] if values["refill_enabled"] else None
    if refill != zone["refill"]:
        delta["refill"] = refill
    # An untouched/blank slider is not a request to clear. Use the explicit
    # clear action, which also wins over HA echoing a saved threshold.
    clears = values.get("clear_alarm_thresholds", ())
    for direction, field in _ZONE_ALARM_LEVELS.items():
        flag = f"{direction}_alarm_enabled"
        clearing = direction in clears
        value = None if clearing else values[field]
        enabled = not clearing and values[flag]
        if value != original[field]:
            delta[field] = value
        if enabled != original[flag] or (original[field] is None and value is not None):
            delta[flag] = enabled
    return delta


def _text_field(field: str, values: dict) -> dict:
    return {vol.Required(field, description={"suggested_value": values.get(field)}): TextSelector()}


def _tank_fields(values: dict) -> dict:
    fields = _text_field("tank_name", values)
    for field, domain in ENTITY_FIELDS.items():
        marker = vol.Required if field == LEVEL_SENSOR else vol.Optional
        fields[marker(field, description={"suggested_value": values.get(field)})] = EntitySelector(
            {"filter": [{"domain": domain}]}
        )
    return fields


def _field_errors(hass: HomeAssistant, values: dict) -> dict[str, str]:
    errors = {
        field: "blank_name" for field in ("zone_name", "tank_name") if field in values and not values[field].strip()
    }
    # The EntitySelector's filter is UI metadata and its validator accepts UUIDs.
    for field, domain in ENTITY_FIELDS.items():
        if field not in values:
            continue
        value = values[field]
        if not valid_entity_id(value) or value.partition(".")[0] != domain:
            errors[field] = f"invalid_{domain}"
        elif field == LEVEL_SENSOR:
            entity = er.async_get(hass).async_get(value)
            if entity is not None and entity.platform == DOMAIN:
                errors[field] = "own_level_sensor"
    return errors


class _BindingSuggestions:
    """Fence every selector default, including passive outputs and error echoes."""

    def __init__(self) -> None:
        self._shown: dict[str, str | None] = {}

    @staticmethod
    def _row_id(registry: er.EntityRegistry, source: str) -> str | None:
        row = registry.async_get(source)
        return row.id if row is not None else None

    def form_input(
        self, hass: HomeAssistant, user_input: dict | None, defaults: dict | None = None
    ) -> tuple[dict, dict[str, str]]:
        registry = er.async_get(hass)
        values = dict(user_input if user_input is not None else defaults or {})
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _field_errors(hass, user_input)
            for field in ENTITY_FIELDS:
                selected = user_input.get(field)
                if selected and selected in self._shown and self._shown[selected] != self._row_id(registry, selected):
                    # An unchanged default and a deliberate choice of the same
                    # string are indistinguishable. Retain the first identity.
                    errors[field] = "level_source_changed" if field == LEVEL_SENSOR else "output_source_changed"
                    values[field] = (defaults or {}).get(field)
        return values, errors

    def capture(self, registry: er.EntityRegistry, values: dict) -> None:
        """Record what the form will show, after all submission checks."""
        for field in ENTITY_FIELDS:
            if suggested := values.get(field):
                row_id = self._row_id(registry, suggested)
                if self._shown.setdefault(suggested, row_id) != row_id:
                    values[field] = None


class WaterControlConfigFlow(ConfigFlow, domain=DOMAIN):
    """Create the controller with its first zone and tank."""

    VERSION = TOPOLOGY_VERSION

    def __init__(self) -> None:
        self._binding_suggestions = _BindingSuggestions()

    async def async_step_user(self, user_input: dict | None = None) -> ConfigFlowResult:
        """Set up the initial inventory in one native form."""
        await self.async_set_unique_id(DOMAIN, raise_on_progress=False)
        self._abort_if_unique_id_configured()
        values, errors = self._binding_suggestions.form_input(self.hass, user_input)
        if user_input is not None and not errors:
            zones = [new_zone(er.async_get(self.hass), user_input)]
            errors = {field: error for (_, field), error in binding_errors(er.async_get(self.hass), [], zones).items()}
            if not errors:
                return self.async_create_entry(title=TITLE, data={"zones": zones})
        self._binding_suggestions.capture(er.async_get(self.hass), values)
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({**_text_field("zone_name", values), **_tank_fields(values)}),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> WaterControlOptionsFlow:
        """Use Core's native options manager for the inventory."""
        return WaterControlOptionsFlow()


class WaterControlOptionsFlow(OptionsFlowWithReload):
    """Apply one complete inventory change per native options transaction."""

    def __init__(self) -> None:
        self._entry: ConfigEntry | None = None
        self._zones: list[Zone]
        self._operation: str
        self._zone_index: int
        self._tank_index: int | None
        self._target_label: str
        self._binding_suggestions = _BindingSuggestions()
        self._manual_delta: dict = {}
        self._parameter_zone_id: str | None = None
        self._parameter_tank_id: str | None = None

    @callback
    def async_remove(self) -> None:
        """Retire cached parameters on native cancellation, denial or completion."""
        self.__dict__.pop("_parameter_snapshot", None)
        self.__dict__.pop("_auto_original", None)
        self._binding_suggestions._shown.clear()
        super().async_remove()

    async def async_step_init(self, user_input: dict | None = None) -> ConfigFlowResult:
        """Take a draft snapshot and show available operations."""
        if self._entry is None:
            self._entry = entry = self.config_entry
            self._actor = self._native_actor()
            if MARK in entry.data:
                if (reason := self._enrollment_block(entry)) is not None:
                    return self.async_abort(reason=reason)
            self._require_writer(entry)
            self._base_options = entry.options
            self._base_data = entry.data
            self._base_owner = getattr(entry, "runtime_data", None)
            settings = getattr(self._base_owner, "settings", None)
            self._owned = MARK in entry.data
            self._base_manual = settings.manual if self._owned else self._base_options.get("manual") or {}
            self._base_settings_generation = settings.generation if settings else None
            self._zones = deepcopy(inventory(entry))
            self._original_zones = deepcopy(self._zones)
        self._require_fresh()
        # The menu admits native operations for both inventory owners; the
        # owned writer remains the only persistence boundary.
        operations = ["add_zone", "edit_zone", "remove_zone", "add_tank", "edit_tank", "remove_tank"]
        if not self._owned and self._entry.state is ConfigEntryState.LOADED:
            operations.append("enroll_topology")
        operations.append("topology_status")
        operations.extend(["zone_parameters", "tank_parameters"])
        if self._entry.state is ConfigEntryState.LOADED:
            operations.append("tank_auto_policy")
        if self._cutoff_outputs():
            operations.append(AUTO_REFILL_CUTOFF)
        return self.async_show_menu(
            step_id="init",
            menu_options=operations,
        )

    def _enrollment_block(self, entry: ConfigEntry) -> str | None:
        mark = witness(entry)
        if not valid_witness(mark) or entry.error_reason_translation_key == "topology_recovery_required":
            return "topology_recovery_required"
        if reason := enrollment_fence(self.hass, entry):
            return reason
        if mark["phase"] == "requested":
            return "topology_restart_required"
        if entry.state is not ConfigEntryState.LOADED or getattr(entry, "runtime_data", None) is None:
            return "entry_not_loaded"
        if entry.runtime_data.settings.topology_busy:
            return "topology_writer_unavailable"
        return None

    async def async_step_topology_status(self, user_input: dict | None = None) -> ConfigFlowResult:
        """Show only lifecycle status, not settings or actuator state."""
        entry = self._require_fresh()
        step = "topology_not_requested"
        if self._owned:
            try:
                verified = await entry.runtime_data.settings.async_confirm_owned()
            except SettingsError as err:
                return self.async_abort(reason="entry_not_loaded" if str(err) == "entry_not_loaded"
                                        else "topology_writer_unavailable")
            # A failed disk confirmation has already withdrawn writer access.
            # Recheck the flow's owner and actor before reporting that verdict.
            self._require_fresh(require_writer=verified)
            if not verified:
                return self.async_abort(reason="topology_recovery_required")
            step = "topology_owned_active"
        return self.async_show_form(step_id=step, data_schema=vol.Schema({}), last_step=False)

    async def async_step_topology_not_requested(self, user_input: dict | None = None) -> ConfigFlowResult:
        return await self.async_step_init()

    async def async_step_topology_owned_active(self, user_input: dict | None = None) -> ConfigFlowResult:
        return await self.async_step_init()

    async def async_step_enroll_topology(self, user_input: dict | None = None) -> ConfigFlowResult:
        """Arm an explicit, cutoff-confirmed handoff without writing topology."""
        entry = self._require_fresh()
        if self._owned:
            return self.async_abort(reason="topology_writer_unavailable")
        runtime = getattr(entry, "runtime_data", None)
        if entry.state is not ConfigEntryState.LOADED or runtime is None:
            return self.async_abort(reason="entry_not_loaded")
        if user_input and user_input.get("confirm_device_cutoff") is True:
            if runtime.settings.lock.locked():
                return self.async_abort(reason="configuration_changed")
            self._require_settled(entry)
            request_enrollment(self.hass, entry)
            # The already-loaded exact owner can still Stop, but never Start.
            for role in runtime.roles.values():
                role._publish()
            return self.async_create_entry(data=None)
        return self.async_show_form(step_id="enroll_topology", data_schema=vol.Schema({
            vol.Required("confirm_device_cutoff", default=False): BooleanSelector(),
        }), errors={"confirm_device_cutoff": "cutoff_required"} if user_input is not None else {})

    async def async_step_add_zone(self, user_input: dict | None = None) -> ConfigFlowResult:
        self._operation = "add_zone"
        return await self._zone_form("add_zone", user_input)

    async def async_step_edit_zone(self, user_input: dict | None = None) -> ConfigFlowResult:
        return await self._choose("edit_zone")

    async def async_step_remove_zone(self, user_input: dict | None = None) -> ConfigFlowResult:
        return await self._choose("remove_zone")

    async def async_step_add_tank(self, user_input: dict | None = None) -> ConfigFlowResult:
        return await self._choose("add_tank")

    async def async_step_edit_tank(self, user_input: dict | None = None) -> ConfigFlowResult:
        return await self._choose("edit_tank")

    async def async_step_remove_tank(self, user_input: dict | None = None) -> ConfigFlowResult:
        return await self._choose("remove_tank")

    async def async_step_zone_parameters(self, user_input: dict | None = None) -> ConfigFlowResult:
        if user_input is None:
            return await self._choose("zone_parameters")
        return await self._parameters("zone_parameters", user_input)

    async def async_step_tank_parameters(self, user_input: dict | None = None) -> ConfigFlowResult:
        return await self._choose("tank_parameters")

    async def async_step_tank_auto_policy(self, user_input: dict | None = None) -> ConfigFlowResult:
        return await self._choose("tank_auto_policy")

    async def async_step_save_auto_policy(self, user_input: dict | None = None) -> ConfigFlowResult:
        entry = self._require_fresh()
        runtime = getattr(entry, "runtime_data", None)
        if runtime is None or runtime is not self._base_owner:
            raise AbortFlow("entry_not_loaded")
        ident = self._zone["tanks"][self._tank_index]["id"]
        auto = runtime.auto

        async def authorize():
            await self._authorize_parameters()
            self._require_fresh()
            runtime.settings.require_live()

        if user_input is None:
            verified = await auto.async_verify_mode()
            # The original owner can retire while the independent Store read waits.
            self._require_fresh()
            try:
                await authorize()
            except SettingsError as err:
                raise AbortFlow("entry_not_loaded" if str(err) == "entry_not_loaded" else
                                "topology_writer_unavailable") from err
            if not verified:
                return self.async_abort(reason="readback_required")
            self._auto_original = auto.policy(ident)
        else:
            flags = {name: user_input[f"auto_{name}_enabled"] for name in ROLES}
            expected = self._auto_original

            async def save():
                async with runtime.settings.lock:
                    await authorize()
                    await auto.async_policy(ident, expected, flags, authorize)
                    await authorize()

            try:
                await asyncio.shield(self.hass.async_create_task(save(), "water automatic output policy"))
            except SettingsError as err:
                reason = str(err)
                if reason == "stale_source":
                    reason = "configuration_changed"
                elif reason not in ("entry_not_loaded", "readback_required", "auto_off_unconfirmed",
                                    "auto_policy_manual_required"):
                    reason = "topology_writer_unavailable"
                return self.async_abort(reason=reason)
            return self.async_create_entry(data=None)
        return self.async_show_form(
            step_id="save_auto_policy", description_placeholders={"target": self._target_label},
            data_schema=vol.Schema({vol.Required(f"auto_{name}_enabled", default=enabled): BooleanSelector()
                                    for name, enabled in self._auto_original.items()}),
        )

    def _cutoff_outputs(self):
        if self._entry.state is not ConfigEntryState.LOADED:
            return {}
        registry = er.async_get(self.hass)
        return {tank["id"]: row for zone in self._zones for tank in zone["tanks"]
                if (row := refill_output(registry, self._zones, tank)) is not None}

    async def async_step_auto_refill_cutoff(self, user_input: dict | None = None) -> ConfigFlowResult:
        self._require_fresh()
        if not self._cutoff_outputs():
            return self.async_abort(reason="invalid_target")
        return await self._choose(AUTO_REFILL_CUTOFF)

    def _require_cutoff_target(self):
        assert self._tank_index is not None
        tank = self._zone["tanks"][self._tank_index]
        row = refill_output(er.async_get(self.hass), self._zones, tank)
        if row is None or (row.entity_id, registry_identity(row)) != self._cutoff_target:
            raise AbortFlow("configuration_changed")
        return tank

    async def async_step_confirm_auto_refill_cutoff(self, user_input: dict | None = None) -> ConfigFlowResult:
        self._require_fresh()
        tank = self._require_cutoff_target()
        output, identity = self._cutoff_target
        if user_input is not None and user_input.get("confirm_device_cutoff") is True:
            if tank.get(AUTO_REFILL_CUTOFF) == identity:
                return self.async_create_entry(data=None)
            tank[AUTO_REFILL_CUTOFF] = identity
            return await self._commit_owned_inventory() if self._owned else await self._commit_legacy_inventory()
        return self.async_show_form(
            step_id="confirm_auto_refill_cutoff",
            description_placeholders={"target": self._target_label, "output": output},
            data_schema=vol.Schema({vol.Required("confirm_device_cutoff", default=False): BooleanSelector()}),
            errors={"confirm_device_cutoff": "cutoff_required"} if user_input is not None else {},
        )

    async def async_step_save_parameters(self, user_input: dict | None = None) -> ConfigFlowResult:
        return await self._parameters("save_parameters", user_input)

    async def _authorize_parameters(self):
        entry = self.hass.config_entries.async_get_entry(self.handler)
        if (entry is not self._entry or entry.data is not self._base_data or entry.options is not self._base_options
                or getattr(entry, "runtime_data", None) is not self._base_owner):
            raise AbortFlow("configuration_changed")
        actor = self._native_actor()
        if actor is not self._actor:
            raise AbortFlow("topology_admin_required")
        if actor is not None and await self.hass.auth.async_get_user(actor.id) is not actor:
            raise AbortFlow("topology_admin_required")
        if self._native_actor() is not self._actor:
            raise AbortFlow("topology_admin_required")

    async def _parameters(self, step_id, user_input):
        entry = self._require_fresh()
        settings = getattr(getattr(entry, "runtime_data", None), "settings", None)
        if settings is None:
            raise AbortFlow("entry_not_loaded")
        errors = {}
        try:
            if not hasattr(self, "_parameter_snapshot"):
                self._parameter_snapshot = await settings.async_request(
                    self._authorize_parameters, {"type": f"{DOMAIN}/config_get"})
                self._require_fresh()
            snapshot = self._parameter_snapshot
            zone_mode = self._operation == "zone_parameters"
            zone = next((z for z in snapshot["zones"] if z["id"] == self._parameter_zone_id), None) if zone_mode else None
            tank = None if zone_mode else next(
                (t for z in snapshot["zones"] for t in z["tanks"] if t["id"] == self._parameter_tank_id), None)
            if zone_mode:
                if zone is None:
                    raise AbortFlow("configuration_changed")
            elif tank is None:
                raise AbortFlow("configuration_changed")
            if zone_mode:
                original = _zone_parameter_values(zone)
            else:
                original = {"scale_enabled": tank["scale_max_m"] is not None, "scale_max_m": tank["scale_max_m"]}
            values = original | (user_input or {})
            if user_input is not None:
                if zone_mode:
                    delta = _zone_parameter_delta(zone, original, values)
                else:
                    scale = values.get("scale_max_m") if values["scale_enabled"] else None
                    delta = {"scale_max_m": scale} if scale != tank["scale_max_m"] else {}
                changes = ({"zones": [{"id": self._parameter_zone_id, **delta}]} if zone_mode and delta else
                           {"tanks": [{"id": self._parameter_tank_id, **delta}]} if delta else {})
                message = {"type": f"{DOMAIN}/config_save", "if_revision": snapshot["revision"],
                           "if_source_snapshot": snapshot["source_snapshot"], "changes": changes}

                async def save_and_verify():
                    saved = await settings.async_request(self._authorize_parameters, message)
                    observed = await settings.async_request(self._authorize_parameters, {"type": f"{DOMAIN}/config_get"})
                    if observed != saved:
                        raise SettingsError("readback_required")

                await asyncio.shield(self.hass.async_create_task(save_and_verify(), "water native parameters"))
                return self.async_create_entry(data=None)
        except SettingsError as err:
            reason = str(err)
            if reason == "invalid_format":
                field = next((f"{side}_alarm_enabled" for side in _ZONE_ALARM_LEVELS
                              if err.detail == f"{side}_alarm_enabled_requires_threshold"), "base")
                errors = {field: err.detail or "invalid_parameters"}
            else:
                raise AbortFlow("configuration_changed" if reason in ("stale_revision", "stale_source") else
                                reason if reason in ("entry_not_loaded", "readback_required") else
                                "topology_writer_unavailable") from err
        self._require_fresh()
        if zone_mode:
            fields = _zone_parameter_fields(values, original)
        else:
            fields = {
                vol.Optional("scale_enabled", description={"suggested_value": values["scale_enabled"]}): BooleanSelector(),
                vol.Optional("scale_max_m", description={"suggested_value": values["scale_max_m"]}): NumberSelector({"mode": "box"}),
            }
        return self.async_show_form(step_id=step_id, data_schema=vol.Schema(fields), errors=errors)

    def _require_fresh(self, *, require_writer: bool = True) -> ConfigEntry:
        entry = self.hass.config_entries.async_get_entry(self.handler)
        if require_writer and entry is not None:
            self._require_writer(entry)
        if (
            entry is not self._entry
            or entry is None
            or (entry.options is not self._base_options or entry.data is not self._base_data)
            or (self._owned and getattr(entry, "runtime_data", None) is not self._base_owner)
        ):
            raise AbortFlow("configuration_changed")
        if self._native_actor() is not self._actor:
            raise AbortFlow("topology_admin_required")
        settings = getattr(getattr(entry, "runtime_data", None), "settings", None)
        if (settings.generation if settings else None) != self._base_settings_generation:
            raise AbortFlow("configuration_changed")
        return entry

    @staticmethod
    def _require_writer(entry: ConfigEntry) -> None:
        owner = getattr(entry, "runtime_data", None)
        if MARK in entry.data:
            if entry.state is not ConfigEntryState.LOADED or owner is None or owner.retiring:
                raise AbortFlow("entry_not_loaded")
            if owner.settings.topology is None:
                raise AbortFlow("topology_writer_unavailable")
            try:
                owner.settings.require_live()
            except SettingsError as err:
                raise AbortFlow("topology_writer_unavailable") from err
            return
        # Preserve intentional edits to a user-disabled, never-enrolled entry;
        # a transient unload or pending/owned handoff is not that workflow.
        if entry.state is ConfigEntryState.NOT_LOADED and entry.disabled_by:
            return
        if entry.state is not ConfigEntryState.LOADED or owner is None or owner.retiring:
            raise AbortFlow("entry_not_loaded")

    def _native_actor(self):
        request = current_request.get()
        if request is None:
            return None  # Trusted in-process native manager, not an HTTP request.
        actor = request.get(KEY_HASS_USER)
        if actor is None or not actor.is_active or not actor.is_admin or actor.system_generated:
            raise AbortFlow("topology_admin_required")
        token = self.hass.auth.async_get_refresh_token(request.get(KEY_HASS_REFRESH_TOKEN_ID))
        if token is None or token.user is not actor:
            raise AbortFlow("topology_admin_required")
        return actor

    @staticmethod
    def _require_settled(entry: ConfigEntry) -> None:
        runtime = getattr(entry, "runtime_data", None)
        if runtime and (runtime.retiring or any(not role.closed for role in runtime.roles.values())):
            raise AbortFlow("manual_outputs_unsettled")

    async def _commit_legacy_inventory(self) -> ConfigFlowResult:
        entry = self._require_fresh()
        settings = getattr(getattr(entry, "runtime_data", None), "settings", None)
        if settings is None:
            # User-disabled legacy entries have no active numeric writer. Read
            # the SAME Store without writing/activating an owner, then recheck
            # disabled admission and native CAS before one Options transaction.
            reader = Settings(self.hass, entry)
            source = reader.source_snapshot(self._zones)
            try:
                data = await reader.async_read()
            except SettingsError as err:
                raise AbortFlow("topology_writer_unavailable") from err
            await self._authorize_parameters()
            self._require_fresh()
            if (entry.state is not ConfigEntryState.NOT_LOADED or not entry.disabled_by
                    or getattr(entry, "runtime_data", None) is not None
                    or reader.source_snapshot(self._zones) != source
                    or binding_errors(er.async_get(self.hass), self._original_zones, self._zones)):
                raise AbortFlow("configuration_changed")
            return self._commit(reader.legacy_provenance(self._zones, data))
        cutoff_confirmation = self._operation == AUTO_REFILL_CUTOFF
        # A card's automatic-mode readback can hold the gate without changing
        # the draft. Serialize cutoff confirmation; keep rebind fail-fast.
        if not cutoff_confirmation and settings.lock.locked():
            raise AbortFlow("configuration_changed")
        source = settings.source_snapshot(self._zones)
        try:
            async with settings.lock:
                settings.require_live()
                if cutoff_confirmation:
                    self._require_fresh()
                data = await settings.async_read()
                await self._authorize_parameters()
                settings.require_live()
                self._require_fresh()
                self._require_settled(entry)
                if data != settings.data or settings.source_snapshot(self._zones) != source:
                    raise AbortFlow("configuration_changed")
                if binding_errors(er.async_get(self.hass), self._original_zones, self._zones):
                    raise AbortFlow("configuration_changed")
                # The bridge and new bindings are one native Options image.
                # No numeric write, no two-file commit or rollback is implied.
                return self._commit(settings.legacy_provenance(self._zones, data))
        except SettingsError as err:
            raise AbortFlow("entry_not_loaded" if str(err) == "entry_not_loaded"
                            else "topology_writer_unavailable") from err

    def _commit(self, provenance) -> ConfigFlowResult:
        # Core's OptionsFlowManager updates the options synchronously on this
        # return path; do not put an await between this check and that update.
        entry = self._require_fresh()
        if self._owned:
            raise AbortFlow("topology_writer_unavailable")
        self._require_settled(entry)
        if self._operation == AUTO_REFILL_CUTOFF:
            self._require_cutoff_target()
        if (manual := self._base_options.get("manual")) and not any(
            tank["id"] == manual["tank_id"] for zone in self._zones for tank in zone["tanks"]
        ):
            self._manual_delta = {"manual": {}}
        if entry.disabled_by and self._operation in ("remove_zone", "remove_tank"):
            # Disabled entries do not set up on reload. Read only the committed
            # native options on the next loop turn, never this private draft.
            self.hass.loop.call_soon(async_prune_disabled_levels, self.hass, entry)
        options = {**self._base_options, "zones": self._zones} | self._manual_delta
        if (runtime := getattr(entry, "runtime_data", None)) is not None:
            try:
                runtime.settings._protect_automatic_topology({"zones": self._zones, "manual": options.get("manual", {})})
            except SettingsError as err:
                raise AbortFlow("auto_enabled") from err
        options.pop(LEGACY_PROVENANCE, None)
        if provenance:
            options[LEGACY_PROVENANCE] = provenance
        return self.async_create_entry(data=options)

    async def _commit_owned_inventory(self) -> ConfigFlowResult:
        entry = self._require_fresh()
        self._require_settled(entry)
        settings = entry.runtime_data.settings
        source = settings.source_snapshot(self._zones)
        manual = self._manual_delta.get("manual", self._base_manual)
        if manual and not any(t["id"] == manual["tank_id"] for z in self._zones for t in z["tanks"]):
            manual = {}

        async def authorize():
            actor = self._native_actor()
            if actor is not None:
                current = await self.hass.auth.async_get_user(actor.id)
                if current is not actor or self._native_actor() is not self._actor:
                    raise AbortFlow("topology_admin_required")

        def admitted():
            self._require_fresh()
            self._require_settled(entry)
            if self._operation == AUTO_REFILL_CUTOFF:
                self._require_cutoff_target()
            if settings.source_snapshot(self._zones) != source:
                raise AbortFlow("configuration_changed")

        try:
            await asyncio.shield(self.hass.async_create_task(settings.async_edit_topology(
                self._zones, manual, self._base_settings_generation, authorize, admitted), "water protected tank edit"))
        except SettingsError as err:
            reason = str(err)
            raise AbortFlow(reason if reason in ("configuration_changed", "entry_not_loaded", "readback_required", "auto_enabled")
                            else "topology_writer_unavailable") from err
        return self.async_create_entry(data=None)

    async def _choose(self, operation: str) -> ConfigFlowResult:
        self._operation = operation
        return await self._target_form(None)

    async def async_step_select_target(self, user_input: dict | None = None) -> ConfigFlowResult:
        if self._operation == "tank_parameters" and user_input is not None:
            self._require_fresh()
            self._parameter_tank_id = user_input["tank_id"]
            if not any(t["id"] == self._parameter_tank_id for z in self._zones for t in z["tanks"]):
                return self.async_abort(reason="invalid_target")
            return await self._parameters("save_parameters", None)
        if self._operation == "zone_parameters" and user_input is not None:
            self._require_fresh()
            self._parameter_zone_id = user_input["zone_id"]
            if not any(z["id"] == self._parameter_zone_id for z in self._zones):
                return self.async_abort(reason="invalid_target")
            return await self._parameters("zone_parameters", None)
        return await self._target_form(user_input)

    async def _target_form(self, user_input: dict | None) -> ConfigFlowResult:
        self._require_fresh()
        cutoff = self._operation == AUTO_REFILL_CUTOFF
        outputs = self._cutoff_outputs() if cutoff else {}
        tank_target = self._operation in ("edit_tank", "remove_tank", "tank_parameters", "tank_auto_policy", AUTO_REFILL_CUTOFF)
        field = "tank_id" if tank_target else "zone_id"
        targets = {}
        registry = er.async_get(self.hass)
        for zi, zone in enumerate(self._zones):
            if tank_target:
                for ti, tank in enumerate(zone["tanks"]):
                    if cutoff and tank["id"] not in outputs:
                        continue
                    label = f"{zi + 1}.{ti + 1} · {zone['name']} / {tank['name']}"
                    if source := level_source(registry, tank):
                        label += f" · {source}"
                    targets[tank["id"]] = (zi, ti, label)
            else:
                targets[zone["id"]] = (zi, None, f"{zi + 1} · {zone['name']}")
        if user_input is None:
            options = [{"value": ident, "label": target[2]} for ident, target in targets.items()]
            return self.async_show_form(
                step_id="select_target",
                data_schema=vol.Schema({vol.Required(field): SelectSelector({"options": options, "mode": "dropdown"})}),
            )

        target = targets.get(user_input[field])
        if target is None:
            return self.async_abort(reason="invalid_target")
        self._zone_index, self._tank_index, self._target_label = target
        if self._operation == "tank_auto_policy":
            return await self.async_step_save_auto_policy()
        if cutoff:
            row = outputs[user_input[field]]
            self._cutoff_target = row.entity_id, registry_identity(row)
            return await self.async_step_confirm_auto_refill_cutoff()
        if self._operation == "edit_zone":
            return await self._zone_form("rename_zone", None)
        if self._operation in ("add_tank", "edit_tank"):
            result = self._tank_form(None)
            assert result is not None
            return result
        if self._operation == "remove_zone" and len(self._zones) == 1:
            return self.async_abort(reason="minimum_zones")
        if self._operation == "remove_tank" and len(self._zone["tanks"]) == 1:
            return self.async_abort(reason="minimum_tanks")
        return await self._confirm_remove(None)

    @property
    def _zone(self) -> Zone:
        return self._zones[self._zone_index]

    async def async_step_rename_zone(self, user_input: dict | None = None) -> ConfigFlowResult:
        return await self._zone_form("rename_zone", user_input)

    async def _zone_form(self, step_id: str, user_input: dict | None) -> ConfigFlowResult:
        self._require_fresh()
        add = step_id == "add_zone"
        if add:
            values, errors = self._binding_suggestions.form_input(self.hass, user_input)
        elif user_input is not None:
            values, errors = user_input, _field_errors(self.hass, user_input)
        else:
            values, errors = {"zone_name": self._zone["name"]}, {}
        if user_input is not None and not errors:
            if add:
                proposed = self._zones + [new_zone(er.async_get(self.hass), user_input)]
                errors = {field: error for (_, field), error in binding_errors(
                    er.async_get(self.hass), self._original_zones, proposed).items()}
                if not errors:
                    self._zones = proposed
            else:
                self._zone["name"] = user_input["zone_name"].strip()
            if not errors:
                return await self._commit_owned_inventory() if self._owned else await self._commit_legacy_inventory()
        fields = _text_field("zone_name", values)
        if add:
            self._binding_suggestions.capture(er.async_get(self.hass), values)
            fields.update(_tank_fields(values))
        return self.async_show_form(step_id=step_id, data_schema=vol.Schema(fields), errors=errors)

    async def async_step_save_tank(self, user_input: dict | None = None) -> ConfigFlowResult:
        result = self._tank_form(user_input)
        if result is not None:
            return result
        return await self._commit_owned_inventory() if self._owned else await self._commit_legacy_inventory()

    def _tank_form(self, user_input: dict | None) -> ConfigFlowResult | None:
        self._require_fresh()
        index = self._tank_index
        tank = self._zone["tanks"][index] if index is not None else None
        registry = er.async_get(self.hass)
        defaults = (
            dict(tank, tank_name=tank["name"], level_sensor=level_source(registry, tank)) if tank is not None else None
        )
        if defaults is not None:
            for role in ROLES:
                field = f"{role}_switch"
                defaults[field] = binding_source(registry, tank, field)
        values, errors = self._binding_suggestions.form_input(self.hass, user_input, defaults)
        manual = self._base_manual
        manual_delta = {}
        if tank is not None and user_input is not None and not errors:
            manual_delta, errors = self._commission(registry, tank, user_input, manual)
        if user_input is not None and not errors:
            edited = new_tank(registry, user_input, tank["id"] if tank else None)
            if tank is not None and "thresholds" in tank:
                edited["thresholds"] = tank["thresholds"]
            if (tank is not None and (proof := tank.get(AUTO_REFILL_CUTOFF)) is not None
                    and (output_id := edited.get("refill_switch_registry_id"))
                    and (row := output_row(registry, output_id)) is not None and proof == registry_identity(row)):
                edited[AUTO_REFILL_CUTOFF] = proof
            proposed = deepcopy(self._zones)
            if index is None:
                proposed[self._zone_index]["tanks"].append(edited)
            else:
                proposed[self._zone_index]["tanks"][index] = edited
            errors = {field: error for (_, field), error in binding_errors(
                registry, self._original_zones, proposed).items()}
        if user_input is not None and not errors:
            self._manual_delta = manual_delta
            self._zones = proposed
            return None
        # Any rejected submission, including cutoff confirmation, can echo a
        # newly selected entity. Capture identities only once rendering is known.
        self._binding_suggestions.capture(registry, values)

        fields = _tank_fields(values)
        if tank is not None:
            show_saved_commissioning = user_input is None and manual.get("tank_id") == tank["id"]
            for role in ROLES:
                field = f"commission_{role}"
                enabled = bool(manual.get(role)) if show_saved_commissioning else values.get(field, False)
                fields[vol.Optional(field, description={"suggested_value": enabled})] = BooleanSelector()
                seconds = f"{role}_max_runtime_seconds"
                saved = (manual.get(role) or {}).get("max_runtime_seconds", DEFAULT_SECONDS)
                fields[vol.Optional(seconds, description={"suggested_value": values.get(seconds, saved)})] = (
                    NumberSelector({
                        "min": 1, "max": MAX_RUNTIME_SECONDS[role], "step": 1,
                        "mode": "box", "unit_of_measurement": "s",
                    })
                )
            fields[vol.Optional("confirm_device_cutoff")] = BooleanSelector()
        return self.async_show_form(
            step_id="save_tank",
            description_placeholders={"target": self._target_label},
            data_schema=vol.Schema(fields),
            errors=errors,
        )

    def _commission(self, registry, tank, values, manual):
        tank_id = tank["id"]
        requested = [role for role in ROLES if values.get(f"commission_{role}") is True]
        if not requested:
            return ({"manual": {}} if manual.get("tank_id") == tank_id else {}), {}
        if manual and manual.get("tank_id") != tank_id:
            return {}, {f"commission_{role}": "one_manual_tank" for role in requested}
        if values.get("confirm_device_cutoff") is not True:
            return {}, {"confirm_device_cutoff": "cutoff_required"}
        proposed = new_tank(registry, values, tank_id)
        zones = [
            dict(zone, tanks=[proposed if t["id"] == tank_id else t for t in zone["tanks"]]) for zone in self._zones
        ]
        settings = {"tank_id": tank_id}
        for role in requested:
            field = f"{role}_switch"
            entity_id = values.get(field, "")
            output = output_row(registry, entity_id)
            if output is None:
                return {}, {field: "registered_output_required"}

            if output_conflicts(registry, zones, tank_id, role, output):
                return {}, {field: "shared_output"}
            source_id = None
            if role == "refill":
                source = registry.async_get(values[LEVEL_SENSOR])
                if source is None or source.disabled_by:
                    return {}, {LEVEL_SENSOR: "registered_source_required"}
                if source_conflicts(zones, tank_id, source):
                    return {}, {LEVEL_SENSOR: "shared_source"}
                source_id = source.id
            seconds_field = f"{role}_max_runtime_seconds"
            seconds = values.get(seconds_field, DEFAULT_SECONDS)
            if not float(seconds).is_integer():
                return {}, {seconds_field: "whole_seconds_required"}
            settings[role] = {
                "output": output.id,
                "source": source_id,
                "cutoff_confirmed": True,
                "max_runtime_seconds": int(seconds),
            }
        return {"manual": settings}, {}

    async def async_step_confirm_remove(self, user_input: dict | None = None) -> ConfigFlowResult:
        return await self._confirm_remove(user_input)

    async def _confirm_remove(self, user_input: dict | None) -> ConfigFlowResult:
        self._require_fresh()
        if user_input is not None and user_input["confirm"] is True:
            if self._tank_index is None:
                del self._zones[self._zone_index]
            else:
                del self._zone["tanks"][self._tank_index]
            return await self._commit_owned_inventory() if self._owned else await self._commit_legacy_inventory()
        return self.async_show_form(
            step_id="confirm_remove",
            description_placeholders={"target": self._target_label},
            data_schema=vol.Schema({vol.Required("confirm", default=False): BooleanSelector()}),
            errors={"confirm": "confirm_required"} if user_input is not None else {},
        )
