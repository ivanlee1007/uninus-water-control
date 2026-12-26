"""Native configuration for a single water controller."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from uuid import uuid4

import voluptuous as vol
from homeassistant.components.http.const import KEY_HASS_REFRESH_TOKEN_ID, KEY_HASS_USER
from homeassistant.config_entries import ConfigEntry, ConfigEntryState, ConfigFlow, ConfigFlowResult, ConfigSubentryFlow, OptionsFlowWithReload
from homeassistant.core import callback
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.http import current_request
from homeassistant.helpers.selector import BooleanSelector, NumberSelector, SelectSelector, TextSelector

from .inventory import (
    DOMAIN, FARM_ENTRY_MODEL, SUBENTRY_TYPE_TANK, ZONE_ENTRY_MODEL, Zone,
    inventory, is_farm_entry, is_zone_entry, registry_identity,
)
from .manual import DEFAULT_SECONDS, output_row
from .settings import MAX_RUNTIME_SECONDS, SettingsError, _foreign_member_claims
from .config_flow_fields import (
    _ZONE_ALARM_LEVELS, _BindingSuggestions, _tank_fields, _text_field,
    _zone_parameter_delta, _zone_parameter_fields, _zone_parameter_values,
)


class WaterControlConfigFlow(ConfigFlow, domain=DOMAIN):
    """One entry per water zone; each tank is a subentry of the zone."""

    # Existing entries are stamped version 2; keep the stamp stable so Core
    # never runs a migration against them.
    VERSION = 2

    def __init__(self) -> None:
        self._binding_suggestions = _BindingSuggestions()

    async def async_step_user(self, user_input: dict | None = None) -> ConfigFlowResult:
        """Create a zone or farm entry; zone tanks are added later as subentries."""
        schema = vol.Schema({
            vol.Optional("entry_type", default=ZONE_ENTRY_MODEL): SelectSelector({
                "options": [ZONE_ENTRY_MODEL, FARM_ENTRY_MODEL], "mode": "dropdown",
                "translation_key": "entry_type"}),
            **_text_field("zone_name", {}),
        })
        if user_input is not None:
            entry_type = user_input.get("entry_type") or ZONE_ENTRY_MODEL
            zone_name = (user_input.get("zone_name") or "").strip()
            if not zone_name:
                return self.async_show_form(
                    step_id="user", data_schema=schema, errors={"zone_name": "blank_name"}
                )
            if entry_type == FARM_ENTRY_MODEL:
                return self.async_create_entry(title=zone_name, data={"model": FARM_ENTRY_MODEL})
            return self.async_create_entry(title=zone_name, data={"model": ZONE_ENTRY_MODEL})
        return self.async_show_form(step_id="user", data_schema=schema)

    async def async_step_reconfigure(self, user_input: dict | None = None) -> ConfigFlowResult:
        """Rename the zone; tanks keep their bindings in their own flow."""
        entry = self._get_reconfigure_entry()
        if not is_zone_entry(entry) and not is_farm_entry(entry):
            return self.async_abort(reason="invalid_target")
        errors = {}
        if user_input is not None:
            name = (user_input.get("zone_name") or "").strip()
            if not name:
                errors = {"zone_name": "blank_name"}
            else:
                # Re-resolve: the entry may have changed while the form was open.
                entry = self._get_reconfigure_entry()
                if not is_zone_entry(entry) and not is_farm_entry(entry):
                    return self.async_abort(reason="invalid_target")
                renamed = name != (entry.title or "")
                if renamed:
                    registry = dr.async_get(self.hass)
                    device = registry.async_get_device(identifiers={(DOMAIN, entry.entry_id)})
                    if device is not None and device.name != name:
                        registry.async_update_device(device.id, name=name)
                return self.async_update_reload_and_abort(
                    entry, title=name, reload_even_if_entry_is_unchanged=renamed)
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(_text_field("zone_name", {"zone_name": entry.title or ""})),
            errors=errors,
        )

    @classmethod
    @callback
    def async_get_supported_subentry_types(cls, config_entry: ConfigEntry) -> dict:
        """Tanks are native subentries of the zone entry; farm entries own none."""
        if is_farm_entry(config_entry):
            return {}
        return {SUBENTRY_TYPE_TANK: TankSubentryFlowHandler}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> WaterControlOptionsFlow:
        """Use Core's native options manager for the inventory."""
        return WaterControlOptionsFlow()


class TankSubentryFlowHandler(ConfigSubentryFlow):
    """Add or reconfigure one tank (bucket) as a native subentry of the zone."""

    def __init__(self) -> None:
        self._binding_suggestions = _BindingSuggestions()

    @staticmethod
    def _defaults_from_subentry(subentry) -> dict:
        data = subentry.data or {}
        return {
            "tank_name": data.get("name") or subentry.title,
            "scale_max_m": data.get("scale_max_m"),
            "level_sensor": data.get("level_sensor"),
            "refill_switch": data.get("refill_switch"),
            "alarm_switch": data.get("alarm_switch"),
            "refill_runtime_seconds": data.get("refill_runtime_seconds"),
        }

    def _tank_data(self, values: dict) -> dict:
        data = {
            "name": values["tank_name"].strip(),
            "level_sensor": values["level_sensor"],
            "refill_switch": values.get("refill_switch"),
            "alarm_switch": values.get("alarm_switch"),
        }
        scale = values.get("scale_max_m")
        if scale is not None:
            data["scale_max_m"] = float(scale)
        runtime = values.get("refill_runtime_seconds")
        if runtime is not None and type(runtime) is int and 1 <= runtime <= MAX_RUNTIME_SECONDS["refill"]:
            data["refill_runtime_seconds"] = runtime
        registry = er.async_get(self.hass)
        for field in ("level_sensor", "refill_switch", "alarm_switch"):
            ident = data.get(field)
            row = registry.async_get(ident) if ident else None
            if row is not None:
                data[field + "_registry_id"] = row.id
        return data

    async def async_step_user(self, user_input: dict | None = None) -> ConfigFlowResult:
        values, errors = self._binding_suggestions.form_input(self.hass, user_input)
        if user_input is not None and not errors:
            return self.async_create_entry(
                title=values["tank_name"].strip(),
                data=self._tank_data(values),
                unique_id=uuid4().hex,
            )
        self._binding_suggestions.capture(er.async_get(self.hass), values)
        return self.async_show_form(
            step_id="user", data_schema=vol.Schema(_tank_fields(values)), errors=errors
        )

    async def async_step_reconfigure(self, user_input: dict | None = None) -> ConfigFlowResult:
        subentry = self._get_reconfigure_subentry()
        defaults = self._defaults_from_subentry(subentry)
        values, errors = self._binding_suggestions.form_input(self.hass, user_input, defaults)
        if user_input is not None and not errors:
            return self.async_update_and_abort(
                self._get_entry(),
                subentry,
                data=self._tank_data(values),
                title=values["tank_name"].strip(),
            )
        self._binding_suggestions.capture(er.async_get(self.hass), values)
        return self.async_show_form(
            step_id="reconfigure", data_schema=vol.Schema(_tank_fields(values)), errors=errors
        )


class WaterControlOptionsFlow(OptionsFlowWithReload):
    """Apply one complete inventory change per native options transaction."""

    def __init__(self) -> None:
        self._entry: ConfigEntry | None = None
        self._zones: list[Zone]
        self._alarm_group_id: str | None = None

    @callback
    def async_remove(self) -> None:
        """Retire cached parameters on native cancellation, denial or completion."""
        self.__dict__.pop("_alarm_output_choices", None)
        super().async_remove()

    async def async_step_init(self, user_input: dict | None = None) -> ConfigFlowResult:
        """Take a draft snapshot and show available operations."""
        if self._entry is None:
            self._entry = entry = self.config_entry
            self._actor = self._native_actor()
            self._require_writer(entry)
            self._base_options = entry.options
            self._base_data = entry.data
            self._base_owner = getattr(entry, "runtime_data", None)
            settings = getattr(self._base_owner, "settings", None)
            self._base_settings_generation = settings.generation if settings else None
            self._zones = deepcopy(inventory(entry))
        if is_zone_entry(self._entry):
            # A zone entry owns its tanks as native subentries; Options
            # exposes the zone policy plus this zone's shared alarm groups.
            # The entry update listener owns reloading, so never auto-reload
            # here. Re-checked on every re-entry: a group menu's back
            # navigation must land on the zone root.
            self.automatic_reload = False
            return self.async_show_menu(step_id="init",
                                        menu_options=["zone_parameters", "manage_alarm_groups"])
        if is_farm_entry(self._entry):
            # A farm entry owns cross-zone alarm groups only; its Options root
            # offers group management and nothing else. The writer reconciles
            # the runtime, so never auto-reload here.
            self.automatic_reload = False
            return self.async_show_menu(step_id="init", menu_options=["manage_alarm_groups"])
        return self.async_abort(reason="invalid_target")

    def _alarm_settings(self):
        entry = self._require_fresh()
        if not is_zone_entry(entry) and not is_farm_entry(entry):
            raise AbortFlow("topology_writer_unavailable")
        return entry.runtime_data.settings

    async def async_step_manage_alarm_groups(self, user_input=None):
        settings = self._alarm_settings()
        # Back navigation returns to this entry's own Options root.
        return self.async_show_menu(step_id="manage_alarm_groups", menu_options=[
            "add_alarm_group", *(["edit_alarm_group", "remove_alarm_group"] if settings.alarm_groups else []),
            "back_to_main",
        ])

    async def async_step_add_alarm_group(self, user_input=None):
        self._alarm_group_id = None
        return await self.async_step_save_alarm_group()

    async def async_step_edit_alarm_group(self, user_input=None):
        return await self._select_alarm_group("edit_alarm_group", user_input)

    async def async_step_remove_alarm_group(self, user_input=None):
        return await self._select_alarm_group("remove_alarm_group", user_input)

    async def _select_alarm_group(self, step, values):
        groups = {group["id"]: group for group in self._alarm_settings().alarm_groups}
        if not groups:
            return self.async_abort(reason="invalid_target")
        if values is None:
            options = [{"value": ident, "label": f"{group['name']} · {group['output']}"}
                       for ident, group in groups.items()]
            return self.async_show_form(step_id=step, data_schema=vol.Schema({
                vol.Required("group_id"): SelectSelector({"options": options, "mode": "dropdown"}),
            }))
        self._alarm_group_id = values["group_id"]
        if self._alarm_group_id not in groups:
            return self.async_abort(reason="invalid_target")
        if step == "edit_alarm_group":
            return await self.async_step_save_alarm_group()
        return await self.async_step_confirm_remove_alarm_group()

    async def async_step_confirm_remove_alarm_group(self, user_input=None):
        settings = self._alarm_settings()
        group = next((row for row in settings.alarm_groups if row["id"] == self._alarm_group_id), None)
        if group is None:
            return self.async_abort(reason="invalid_target")
        if user_input is not None and user_input.get("confirm_remove") is True:
            await self._save_alarm_group(settings, None)
            return self.async_create_entry(data=None)
        return self.async_show_form(step_id="confirm_remove_alarm_group",
            description_placeholders={"target": group["name"]},
            data_schema=vol.Schema({vol.Required("confirm_remove", default=False): BooleanSelector()}),
            errors={"confirm_remove": "confirm_required"} if user_input is not None else {})

    async def async_step_save_alarm_group(self, user_input=None):
        settings = self._alarm_settings()
        group = next((row for row in settings.alarm_groups if row["id"] == self._alarm_group_id), {})
        occupied = {tank for row in settings.alarm_groups if row is not group for tank in row["members"]}
        claimed = _foreign_member_claims(self.hass, self._entry.entry_id)
        if is_farm_entry(self._entry):
            # Farm members span every zone entry; a tank joins no other entry's
            # group (D3) and carries no dedicated alarm switch.
            source_zones = [zone for zone_entry in self.hass.config_entries.async_entries(DOMAIN)
                            if is_zone_entry(zone_entry) for zone in inventory(zone_entry)]
        else:
            source_zones = self._zones
        members = {tank["id"]: f"{zone['name']} / {tank['name']}"
                   for zone in source_zones for tank in zone["tanks"]
                   if tank["id"] not in occupied and tank["id"] not in claimed
                   and tank["alarm_switch"] is None}
        registry = er.async_get(self.hass)
        if user_input is None:
            # Present a bounded draft of exact candidate identities. A new or
            # changed row cannot be quietly substituted on submission.
            self._alarm_output_choices = {
                row.id: (row.entity_id, registry_identity(row))
                for row in registry.entities.values() if output_row(registry, row.id) is not None
            }
        errors = {}
        if user_input is not None:
            name = user_input["group_name"].strip()
            selected = user_input["members"]
            output = user_input["output"]
            seconds = user_input["max_runtime_seconds"]
            if not 1 <= len(name) <= 128 or any(ord(ch) < 32 or 127 <= ord(ch) <= 159 for ch in name):
                errors["group_name"] = "invalid_format"
            if not selected or any(ident not in members for ident in selected) or len(set(selected)) != len(selected):
                errors["members"] = "invalid_alarm_group_members"
            if output not in self._alarm_output_choices:
                errors["output"] = "invalid_target"
            if not 1 <= seconds <= MAX_RUNTIME_SECONDS["alarm"] or int(seconds) != seconds:
                errors["max_runtime_seconds"] = "invalid_format"
            if not errors:
                draft = {"name": name, "members": selected, "output_registry_id": output,
                         "max_runtime_seconds": int(seconds)}
                try:
                    await self._save_alarm_group(settings, draft, self._alarm_output_choices[output][1])
                except SettingsError as err:
                    errors["output"] = str(err)
                else:
                    return self.async_create_entry(data=None)
        values = user_input or {"group_name": group.get("name"), "members": group.get("members", []),
                                "output": group.get("output_registry_id"),
                                "max_runtime_seconds": group.get("max_runtime_seconds", DEFAULT_SECONDS)}

        def required(key):
            return vol.Required(key, description={"suggested_value": values[key]}) if values.get(key) is not None else vol.Required(key)

        def select(choices, *, multiple=False):
            return SelectSelector({"mode": "dropdown", "multiple": multiple, "options": [
                {"value": ident, "label": label} for ident, label in choices.items()]})

        return self.async_show_form(step_id="save_alarm_group", data_schema=vol.Schema({
            required("group_name"): TextSelector(),
            required("members"): select(members, multiple=True),
            required("output"): select({ident: label for ident, (label, _) in self._alarm_output_choices.items()}),
            required("max_runtime_seconds"): NumberSelector({"min": 1, "max": MAX_RUNTIME_SECONDS["alarm"],
                                                               "step": 1, "mode": "box", "unit_of_measurement": "s"}),
        }), errors=errors)

    async def _save_alarm_group(self, settings, draft, expected_identity=None):
        try:
            if is_zone_entry(self._entry):
                # Zone entries persist groups in native Options; the writer
                # carries the same physical safety checks without the CAS gate.
                await asyncio.shield(self.hass.async_create_task(settings.async_edit_zone_alarm_group(
                    self._alarm_group_id, draft, expected_identity, self._authorize_parameters),
                    "water shared alarm group edit"))
            elif is_farm_entry(self._entry):
                # Farm entries persist cross-zone groups in native Options; the
                # writer layers D3/D4 exclusivity on the zone safety checks.
                await asyncio.shield(self.hass.async_create_task(settings.async_edit_farm_alarm_group(
                    self._alarm_group_id, draft, expected_identity, self._authorize_parameters),
                    "water farm alarm group edit"))
        except SettingsError as err:
            reason = str(err)
            if draft is not None and reason in ("binding_conflict", "manual_output_not_off"):
                raise
            if reason in ("auto_enabled", "auto_off_unconfirmed"):
                reason = "alarm_group_edit_blocked"
            elif reason not in ("configuration_changed", "entry_not_loaded", "readback_required", "protected_topology"):
                reason = "topology_writer_unavailable"
            raise AbortFlow(reason) from err

    async def async_step_back_to_main(self, user_input: dict | None = None) -> ConfigFlowResult:
        return await self.async_step_init()

    async def async_step_zone_parameters(self, user_input: dict | None = None) -> ConfigFlowResult:
        if is_zone_entry(self._entry):
            return await self._zone_entry_parameters(user_input)
        return self.async_abort(reason="invalid_target")

    async def _zone_entry_parameters(self, user_input):
        """Edit this zone's shared policy directly in native Options.

        A zone entry keeps no CAS Store image: the validated projection is
        committed to ``entry.options[ZONE_POLICY]`` under the settings write
        gate, and the writer's own reconcile refreshes every threshold
        projection in place — no reload, no Store write.
        """
        entry = self._require_fresh()
        settings = getattr(getattr(entry, "runtime_data", None), "settings", None)
        if settings is None:
            raise AbortFlow("entry_not_loaded")
        errors = {}
        zone, = settings.zones
        policy = settings._zone_policy(zone)
        original = _zone_parameter_values(policy)
        values = original | (user_input or {})
        if user_input is not None:
            delta = _zone_parameter_delta(policy, original, values)
            if delta:
                try:
                    await asyncio.shield(self.hass.async_create_task(
                        settings.async_edit_zone_policy(delta, self._authorize_parameters),
                        "water zone policy edit"))
                except SettingsError as err:
                    reason = str(err)
                    if reason == "invalid_format":
                        if err.detail == "refill_band_exceeds_tank_scale":
                            errors = {"refill_upper_m": "refill_band_exceeds_tank_scale"}
                        else:
                            field = next((f"{side}_alarm_enabled" for side in _ZONE_ALARM_LEVELS
                                          if err.detail == f"{side}_alarm_enabled_requires_threshold"), "base")
                            errors = {field: err.detail or "invalid_parameters"}
                    else:
                        raise AbortFlow("configuration_changed" if reason in ("stale_revision", "stale_source")
                                        else reason if reason in ("entry_not_loaded", "readback_required")
                                        else "topology_writer_unavailable") from err
                else:
                    return self.async_create_entry(data=None)
            else:
                # An unchanged form saves nothing, exactly like the CAS path.
                return self.async_create_entry(data=None)
        self._require_fresh()
        fields = _zone_parameter_fields(values, original)
        return self.async_show_form(step_id="zone_parameters", data_schema=vol.Schema(fields), errors=errors)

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

    def _require_fresh(self, *, require_writer: bool = True) -> ConfigEntry:
        entry = self.hass.config_entries.async_get_entry(self.handler)
        if require_writer and entry is not None:
            self._require_writer(entry)
        if (
            entry is not self._entry
            or entry is None
            or (entry.options is not self._base_options or entry.data is not self._base_data)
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
        # Preserve intentional edits to a user-disabled entry; a transient
        # unload is not that workflow.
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
