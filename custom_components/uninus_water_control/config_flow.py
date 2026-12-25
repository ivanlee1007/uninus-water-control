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

from . import async_prune_disabled_levels
from .auto import refill_output
from .binding_validation import binding_errors
from .inventory import (
    AUTO_REFILL_CUTOFF, DOMAIN, FARM_ENTRY_MODEL, SUBENTRY_TYPE_TANK, TITLE, ZONE_ENTRY_MODEL, Zone,
    binding_source, inventory, is_farm_entry, is_zone_entry, level_source, new_tank, new_zone,
    registry_identity,
)
from .manual import DEFAULT_SECONDS, ROLES, output_conflicts, output_row, source_conflicts
from .settings import LEGACY_PROVENANCE, Settings, SettingsError, _foreign_member_claims
from .topology_lifecycle import (
    MARK,
    MAX_RUNTIME_SECONDS,
    VERSION as TOPOLOGY_VERSION,
    _valid_output_identity,
    enrollment_fence,
    labels_only,
    manual_rows,
    pack_manual,
    request_enrollment,
    valid_witness,
    witness,
)
from .config_flow_fields import (
    LEVEL_SENSOR, _CUTOFF_ACK, _ISOLATION_ACK, _ZONE_ALARM_LEVELS, _BindingSuggestions,
    _field_errors, _tank_fields, _text_field, _zone_parameter_delta, _zone_parameter_fields,
    _zone_parameter_values,
)


class WaterControlConfigFlow(ConfigFlow, domain=DOMAIN):
    """One entry per water zone; each tank is a subentry of the zone."""

    VERSION = TOPOLOGY_VERSION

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
                # D8 transitional guard: refuse a farm entry while any legacy
                # entry exists (ambiguous group ownership). This check is removed
                # together with legacy support in v0.27.0.
                if any(not is_zone_entry(e) and not is_farm_entry(e)
                       for e in self.hass.config_entries.async_entries(DOMAIN)):
                    return self.async_show_form(
                        step_id="user", data_schema=schema,
                        errors={"entry_type": "legacy_entries_present"})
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
        self._operation: str
        self._zone_index: int
        self._tank_index: int | None
        self._target_label: str
        self._binding_suggestions = _BindingSuggestions()
        self._manual_delta: dict = {}
        self._isolations = ()
        self._parameter_zone_id: str | None = None
        self._parameter_tank_id: str | None = None
        self._alarm_group_id: str | None = None

    @callback
    def async_remove(self) -> None:
        """Retire cached parameters on native cancellation, denial or completion."""
        self.__dict__.pop("_parameter_snapshot", None)
        self.__dict__.pop("_auto_original", None)
        self.__dict__.pop("_alarm_output_choices", None)
        self._binding_suggestions._shown.clear()
        self._binding_suggestions._cutoff_candidates.clear()
        self._binding_suggestions._cutoff_identities.clear()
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
        if is_zone_entry(self._entry):
            # A zone entry owns its tanks as native subentries: inventory
            # management and enrollment stay on their native surfaces, and
            # Options exposes the zone policy plus this zone's shared alarm
            # groups. The entry update listener owns reloading, so never
            # auto-reload here. Re-checked on every re-entry: a group menu's
            # back navigation must land on the zone root, not the legacy menu.
            self.automatic_reload = False
            return self.async_show_menu(step_id="init",
                                        menu_options=["zone_parameters", "manage_alarm_groups"])
        if is_farm_entry(self._entry):
            # A farm entry owns cross-zone alarm groups only; its Options root
            # offers group management and nothing else. The writer reconciles
            # the runtime, so never auto-reload here.
            self.automatic_reload = False
            return self.async_show_menu(step_id="init", menu_options=["manage_alarm_groups"])
        self._require_fresh()
        # Categories keep the flat operation list scannable. The menu admits
        # native operations for both inventory owners; the owned writer
        # remains the only persistence boundary.
        categories = ["manage_inventory", "parameters"]
        if self._automation_operations():
            categories.append("automation")
        categories.append("migration")
        return self.async_show_menu(
            step_id="init",
            menu_options=categories,
        )

    def _automation_operations(self) -> list[str]:
        operations = []
        if self._entry.state is ConfigEntryState.LOADED:
            operations.append("tank_auto_policy")
        if self._cutoff_outputs():
            operations.append(AUTO_REFILL_CUTOFF)
        return operations

    def _migration_operations(self) -> list[str]:
        operations = ["topology_status"]
        if not self._owned and self._entry.state is ConfigEntryState.LOADED:
            operations.append("enroll_topology")
        return operations

    async def async_step_manage_inventory(self, user_input: dict | None = None) -> ConfigFlowResult:
        """List operations, each addition ahead of the removals below it."""
        self._require_fresh()
        if is_zone_entry(self._entry):
            # A zone entry manages its tanks through native subentries; the
            # legacy merged-form inventory writer must never touch it.
            return self.async_abort(reason="invalid_target")
        return self.async_show_menu(step_id="manage_inventory", menu_options=[
            "add_zone", "edit_zone", "remove_zone",
            "add_tank", "edit_tank", "remove_tank",
            *(["manage_alarm_groups"] if self._owned else []), "back_to_main",
        ])

    def _alarm_settings(self):
        entry = self._require_fresh()
        if not self._owned and not is_zone_entry(entry) and not is_farm_entry(entry):
            raise AbortFlow("topology_writer_unavailable")
        return entry.runtime_data.settings

    async def async_step_manage_alarm_groups(self, user_input=None):
        settings = self._alarm_settings()
        # A zone or farm entry has no legacy inventory menu behind this step;
        # its back navigation returns to its own Options root.
        if is_zone_entry(self._entry) or is_farm_entry(self._entry):
            back = "back_to_main"
        else:
            back = "manage_inventory"
        return self.async_show_menu(step_id="manage_alarm_groups", menu_options=[
            "add_alarm_group", *(["edit_alarm_group", "remove_alarm_group"] if settings.alarm_groups else []),
            back,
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
                    await self._save_alarm_group(settings, draft, self._alarm_output_choices[output][1],
                                                 user_input.get("confirm_alarm_cutoff") is True)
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
            vol.Optional("confirm_alarm_cutoff", default=False): BooleanSelector(),
        }), errors=errors)

    async def _save_alarm_group(self, settings, draft, expected_identity=None, confirm=False):
        try:
            if is_zone_entry(self._entry):
                # Zone entries persist groups in native Options; the writer
                # carries the same physical safety checks without the CAS gate.
                await asyncio.shield(self.hass.async_create_task(settings.async_edit_zone_alarm_group(
                    self._alarm_group_id, draft, expected_identity, confirm, self._authorize_parameters),
                    "water shared alarm group edit"))
            elif is_farm_entry(self._entry):
                # Farm entries persist cross-zone groups in native Options; the
                # writer layers D3/D4 exclusivity on the zone safety checks.
                await asyncio.shield(self.hass.async_create_task(settings.async_edit_farm_alarm_group(
                    self._alarm_group_id, draft, expected_identity, confirm, self._authorize_parameters),
                    "water farm alarm group edit"))
            else:
                await asyncio.shield(self.hass.async_create_task(settings.async_edit_alarm_group(
                    self._alarm_group_id, draft, expected_identity, confirm, self._base_settings_generation,
                    self._authorize_parameters), "water shared alarm group edit"))
        except SettingsError as err:
            reason = str(err)
            if draft is not None and reason in ("binding_conflict", "manual_output_not_off"):
                raise
            if reason in ("auto_enabled", "auto_off_unconfirmed"):
                reason = "alarm_group_edit_blocked"
            elif reason not in ("configuration_changed", "entry_not_loaded", "readback_required", "protected_topology"):
                reason = "topology_writer_unavailable"
            raise AbortFlow(reason) from err

    async def async_step_parameters(self, user_input: dict | None = None) -> ConfigFlowResult:
        self._require_fresh()
        return self.async_show_menu(
            step_id="parameters", menu_options=["zone_parameters", "tank_parameters", "back_to_main"])

    async def async_step_automation(self, user_input: dict | None = None) -> ConfigFlowResult:
        self._require_fresh()
        operations = self._automation_operations()
        if not operations:
            return self.async_abort(reason="invalid_target")
        return self.async_show_menu(step_id="automation", menu_options=[*operations, "back_to_main"])

    async def async_step_migration(self, user_input: dict | None = None) -> ConfigFlowResult:
        self._require_fresh()
        return self.async_show_menu(
            step_id="migration", menu_options=[*self._migration_operations(), "back_to_main"])

    async def async_step_back_to_main(self, user_input: dict | None = None) -> ConfigFlowResult:
        return await self.async_step_init()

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
        if is_zone_entry(entry):
            # A zone entry is natively owned by HA's entry system: it has no
            # CAS topology whose lifecycle could be reported.
            return self.async_abort(reason="invalid_target")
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
        if is_zone_entry(entry):
            # Zone entries are natively owned: there is no CAS topology to
            # enroll or hand off. Stamping MARK would also fence the Options
            # flow behind the required restart once the entry reloads.
            return self.async_abort(reason="invalid_target")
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
        if is_zone_entry(self._entry):
            return await self._zone_entry_parameters(user_input)
        if user_input is None:
            return await self._choose("zone_parameters")
        return await self._parameters("zone_parameters", user_input)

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
        fields = {vol.Required("confirm_device_cutoff", default=False): BooleanSelector()}
        errors = {}
        candidates = self._isolation_candidates(tank, ("refill",))
        if user_input is not None:
            if user_input.get("confirm_device_cutoff") is not True:
                errors = {"confirm_device_cutoff": "cutoff_required"}
            else:
                errors = self._check_isolations(candidates, {"refill": tuple(identity)}, user_input)
        if user_input is not None and not errors:
            rows = dict(manual_rows(self._base_manual))
            current = rows.get(tank["id"], {})
            refill = current.get("refill")
            if (refill and refill.get("output") == identity[0]
                    and refill.get("source") == tank.get("level_sensor_registry_id")
                    and refill.get("output_identity") != identity):
                rows[tank["id"]] = current | {"refill": refill | {"output_identity": identity}}
                self._manual_delta = {"manual": pack_manual(rows)}
            if tank.get(AUTO_REFILL_CUTOFF) == identity and not self._manual_delta:
                return self.async_create_entry(data=None)
            tank[AUTO_REFILL_CUTOFF] = identity
            return await self._commit_owned_inventory() if self._owned else await self._commit_legacy_inventory()
        for candidate in candidates:
            fields[vol.Optional(_ISOLATION_ACK[candidate.name])] = BooleanSelector()
        return self.async_show_form(
            step_id="confirm_auto_refill_cutoff",
            description_placeholders={"target": self._target_label, "output": output},
            data_schema=vol.Schema(fields), errors=errors,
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
                # Display-scale meters step 0.05 like the card sliders; an
                # unset step would reject every decimal value.
                vol.Optional("scale_max_m", description={"suggested_value": values["scale_max_m"]}): (
                    NumberSelector({"mode": "box", "step": 0.05})),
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
    def _require_settled(entry: ConfigEntry, isolations=()) -> None:
        runtime = getattr(entry, "runtime_data", None)
        if runtime and (runtime.retiring
                        or any(runtime.roles.get((role.tank_id, role.name)) is not role
                               or not role.can_confirm_isolation for role in isolations)
                        or any(not role.can_release and role not in isolations for role in runtime.roles.values())):
            raise AbortFlow("manual_outputs_unsettled")

    def _isolation_candidates(self, tank, roles=ROLES):
        owner = self._base_owner
        if tank is None or owner is None:
            return ()
        return tuple(role for name in roles if (role := owner.roles.get((tank["id"], name))) is not None
                     and role.can_confirm_isolation)

    def _check_isolations(self, candidates, next_proofs, values):
        replacing = tuple(role for role in candidates if next_proofs.get(role.name)
                          and next_proofs[role.name] != role.binding.output_identity)
        errors = {_ISOLATION_ACK[role.name]: "old_output_isolation_required" for role in replacing
                  if values.get(_ISOLATION_ACK[role.name]) is not True}
        if not errors:
            self._isolations = replacing
        return errors

    async def _commit_legacy_inventory(self) -> ConfigFlowResult:
        entry = self._require_fresh()
        if self._rename_without_reload():
            return await self._commit_labels()
        settings = getattr(getattr(entry, "runtime_data", None), "settings", None)
        if settings is None:
            # User-disabled legacy entries have no active numeric writer. Read
            # the SAME Store without writing/activating an owner, then recheck
            # disabled admission and native CAS before one Options transaction.
            reader = Settings(self.hass, entry)
            source = reader.source_snapshot(self._zones, exact=True)
            try:
                data = await reader.async_read()
            except SettingsError as err:
                raise AbortFlow("topology_writer_unavailable") from err
            await self._authorize_parameters()
            self._require_fresh()
            if (entry.state is not ConfigEntryState.NOT_LOADED or not entry.disabled_by
                    or getattr(entry, "runtime_data", None) is not None
                    or reader.source_snapshot(self._zones, exact=True) != source
                    or binding_errors(er.async_get(self.hass), self._original_zones, self._zones)):
                raise AbortFlow("configuration_changed")
            return self._commit(reader.legacy_provenance(self._zones, data))
        cutoff_confirmation = self._operation == AUTO_REFILL_CUTOFF
        # A card's automatic-mode readback can hold the gate without changing
        # the draft. Serialize cutoff confirmation; keep rebind fail-fast.
        if not cutoff_confirmation and settings.lock.locked():
            raise AbortFlow("configuration_changed")
        source = settings.source_snapshot(self._zones, exact=True)
        try:
            async with settings.lock:
                settings.require_live()
                if cutoff_confirmation:
                    self._require_fresh()
                data = await settings.async_read()
                await self._authorize_parameters()
                settings.require_live()
                self._require_fresh()
                self._require_settled(entry, self._isolations)
                if data != settings.data or settings.source_snapshot(self._zones, exact=True) != source:
                    raise AbortFlow("configuration_changed")
                if binding_errors(er.async_get(self.hass), self._original_zones, self._zones):
                    raise AbortFlow("configuration_changed")
                try:
                    await settings.async_guard_native_reload()
                except SettingsError as err:
                    raise AbortFlow(str(err)) from err
                await self._authorize_parameters()
                self._require_fresh()
                if settings.source_snapshot(self._zones, exact=True) != source:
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
        self._require_settled(entry, self._isolations)
        if self._operation == AUTO_REFILL_CUTOFF:
            self._require_cutoff_target()
        manual = self._next_manual()
        if entry.disabled_by and self._operation in ("remove_zone", "remove_tank"):
            # Disabled entries do not set up on reload. Read only the committed
            # native options on the next loop turn, never this private draft.
            self.hass.loop.call_soon(async_prune_disabled_levels, self.hass, entry)
        options = {**self._base_options, "zones": self._zones}
        if manual != self._base_manual:
            options["manual"] = manual
        runtime = getattr(entry, "runtime_data", None)
        settings = runtime.settings if runtime is not None else Settings(self.hass, entry)
        try:
            settings._protect_automatic_topology({"zones": self._zones, "manual": manual})
            settings.require_new_manual_outputs_off(self._zones, manual)
        except SettingsError as err:
            raise AbortFlow(str(err)) from err
        options.pop(LEGACY_PROVENANCE, None)
        if provenance:
            options[LEGACY_PROVENANCE] = provenance
        for role in self._isolations:
            role.confirm_isolation()
        return self.async_create_entry(data=options)

    def _next_manual(self):
        manual = self._manual_delta.get("manual", self._base_manual)
        rows = manual_rows(manual)
        live = {t["id"] for z in self._zones for t in z["tanks"]}
        return pack_manual({ident: saved for ident, saved in rows.items() if ident in live}) if rows.keys() - live else manual

    def _rename_without_reload(self):
        return (self._operation in ("edit_zone", "edit_tank") and self._base_owner is not None
                and any(role.startup_identity_missing for role in self._base_owner.roles.values())
                and self._next_manual() == self._base_manual
                and labels_only(self._original_zones, self._zones))

    async def _commit_labels(self):
        try:
            await asyncio.shield(self.hass.async_create_task(self._base_owner.settings.async_edit_labels(
                self._zones, self._authorize_parameters, self._require_fresh), "water native label edit"))
        except SettingsError as err:
            reason = str(err)
            raise AbortFlow(reason if reason in ("configuration_changed", "entry_not_loaded", "readback_required")
                            else "topology_writer_unavailable") from err
        return self.async_create_entry(data=None)

    async def _commit_owned_inventory(self) -> ConfigFlowResult:
        entry = self._require_fresh()
        if self._rename_without_reload():
            return await self._commit_labels()
        self._require_settled(entry, self._isolations)
        settings = entry.runtime_data.settings
        source = settings.source_snapshot(self._zones, exact=True)
        manual = self._next_manual()

        async def authorize():
            actor = self._native_actor()
            if actor is not None:
                current = await self.hass.auth.async_get_user(actor.id)
                if current is not actor or self._native_actor() is not self._actor:
                    raise AbortFlow("topology_admin_required")

        def admitted():
            self._require_fresh()
            self._require_settled(entry, self._isolations)
            if self._operation == AUTO_REFILL_CUTOFF:
                self._require_cutoff_target()
            if settings.source_snapshot(self._zones, exact=True) != source:
                raise AbortFlow("configuration_changed")

        def isolate():
            for role in self._isolations:
                role.confirm_isolation()

        try:
            await asyncio.shield(self.hass.async_create_task(settings.async_edit_topology(
                self._zones, manual, self._base_settings_generation, authorize, admitted, isolate), "water protected tank edit"))
        except SettingsError as err:
            reason = str(err)
            if reason == "binding_conflict" and settings.alarm_groups:
                reason = "protected_topology"
            raise AbortFlow(reason if reason in ("configuration_changed", "entry_not_loaded", "readback_required",
                            "auto_enabled", "manual_output_not_off", "protected_topology", "alarm_group_edit_blocked")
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
        saved = manual_rows(self._base_manual).get(tank["id"], {}) if tank else {}
        candidates = self._isolation_candidates(tank)
        if user_input is not None and not errors:
            edited = new_tank(registry, user_input, tank["id"] if tank else None)
            if tank is not None and "thresholds" in tank:
                edited["thresholds"] = tank["thresholds"]
            if (tank is not None and (output_id := edited.get("refill_switch_registry_id"))
                    and _valid_output_identity(proof := tank.get(AUTO_REFILL_CUTOFF), output_id)):
                row = output_row(registry, output_id)
                if user_input.get(_CUTOFF_ACK["refill"]) is not True or (row and proof == registry_identity(row)):
                    edited[AUTO_REFILL_CUTOFF] = proof
            proposed = deepcopy(self._zones)
            if index is None:
                proposed[self._zone_index]["tanks"].append(edited)
            else:
                proposed[self._zone_index]["tanks"][index] = edited
            if (duplicate := binding_errors(registry, self._original_zones, proposed)):
                # Report the selected tank's own field, rather than a sibling's
                # field, when two roles on one tank or two tanks share an output.
                errors = {field: error for (ident, field), error in duplicate.items() if ident == edited["id"]}
                if not errors:
                    errors = {field: error for (_, field), error in duplicate.items()}
            else:
                commissioned, errors = self._commission(registry, edited, user_input, saved, proposed)
            if not errors:
                errors = self._check_isolations(candidates, {
                    name: tuple(commissioned.get(name, {}).get("output_identity", ())) for name in ROLES
                }, user_input)
            if not errors:
                records = dict(manual_rows(self._base_manual))
                if commissioned:
                    records[edited["id"]] = commissioned
                else:
                    records.pop(edited["id"], None)
                self._manual_delta = {"manual": pack_manual(records)}
                self._zones = proposed
                return None
        # A rejected submission can echo a new selection; snapshot what is shown.
        self._binding_suggestions.capture(registry, values)
        self._binding_suggestions.capture_cutoff_candidates(registry)
        fields = _tank_fields(values)
        fields[vol.Optional("commission_alarm", description={
            "suggested_value": values.get("commission_alarm", bool(saved.get("alarm")) if user_input is None else False),
        })] = BooleanSelector()
        for role in ROLES:
            seconds = f"{role}_max_runtime_seconds"
            limit = (saved.get(role) or {}).get("max_runtime_seconds", DEFAULT_SECONDS)
            fields[vol.Optional(seconds, description={"suggested_value": values.get(seconds, limit)})] = (
                NumberSelector({
                    "min": 1, "max": MAX_RUNTIME_SECONDS[role], "step": 1,
                    "mode": "box", "unit_of_measurement": "s",
                })
            )
        for field in _CUTOFF_ACK.values():
            fields[vol.Optional(field)] = BooleanSelector()
        for candidate in candidates:
            fields[vol.Optional(_ISOLATION_ACK[candidate.name])] = BooleanSelector()
        return self.async_show_form(
            step_id="save_tank",
            description_placeholders={"target": self._target_label},
            data_schema=vol.Schema(fields),
            errors=errors,
        )

    def _commission(self, registry, tank, values, saved, zones):
        tank_id = tank["id"]
        settings = {}
        for role in ROLES:
            field = f"{role}_switch"
            cutoff = _CUTOFF_ACK[role]
            confirmed = values.get(cutoff) is True
            previous = saved.get(role) or {}
            output_id = tank.get(f"{field}_registry_id")
            source_id = tank.get("level_sensor_registry_id") if role == "refill" else None
            same_output = bool(previous and previous.get("cutoff_confirmed") is True and previous.get("output") == output_id)
            same = same_output and previous.get("source") == source_id
            if role == "alarm":
                if values.get("commission_alarm", bool(previous)) is not True:
                    continue
                if not (confirmed or same):
                    return {}, {cutoff: "cutoff_required"}
            elif not tank.get(field):
                continue
            elif not (confirmed or same_output or AUTO_REFILL_CUTOFF in tank):
                if values.get("refill_max_runtime_seconds", DEFAULT_SECONDS) != DEFAULT_SECONDS:
                    return {}, {cutoff: "cutoff_required"}
                continue  # A passive binding does not grant control.
            seconds_field = f"{role}_max_runtime_seconds"
            seconds = values.get(seconds_field, previous.get("max_runtime_seconds", DEFAULT_SECONDS) if same_output else DEFAULT_SECONDS)
            if not float(seconds).is_integer():
                return {}, {seconds_field: "whole_seconds_required"}
            if role == "refill" and not previous and not confirmed and seconds == DEFAULT_SECONDS:
                # A pre-existing output cutoff already provides default refill
                # eligibility where the level source qualifies. A metadata-only
                # save must not force commissioning on a monitoring-only tank.
                continue
            # An unrelated edit can preserve an unchanged, currently unavailable
            # binding; it must not manufacture fresh proof or ownership.
            if same and not confirmed:
                settings[role] = previous | {"max_runtime_seconds": int(seconds)}
                continue
            output = output_row(registry, output_id) if output_id else None
            if output is None:
                return {}, {field: "registered_output_required"}
            if output_conflicts(registry, zones, tank_id, role, output):
                return {}, {field: "shared_output"}
            if role == "refill":
                source = registry.async_get(source_id) if source_id else None
                if source is None or source.domain != "sensor" or source.platform == DOMAIN or source.disabled_by:
                    return {}, {LEVEL_SENSOR: "registered_source_required"}
                if source_conflicts(zones, tank_id, source):
                    return {}, {LEVEL_SENSOR: "shared_source"}
            if same_output and not confirmed:
                proof = previous.get("output_identity")
                if proof is not None and proof != registry_identity(output):
                    return {}, {cutoff: "cutoff_required"}
                # Cutoff proof describes the unchanged output. The replacement
                # level source was separately revalidated above; keep its cap.
                settings[role] = previous | {"source": source_id, "max_runtime_seconds": int(seconds)}
                continue
            settings[role] = {
                "output": output.id,
                "source": source_id,
                "cutoff_confirmed": True,
                "max_runtime_seconds": int(seconds),
                "output_identity": registry_identity(output),
            }
        return settings, {}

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
