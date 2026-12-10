"""Field builders and selector fences shared by the configuration flows."""

import voluptuous as vol

from homeassistant.core import HomeAssistant, valid_entity_id
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.selector import (
    BooleanSelector, EntitySelector, NumberSelector, SelectSelector, TextSelector,
)

from .inventory import DOMAIN, registry_identity
from .manual import ROLES
from .settings import MAX_ALARM_DELAY_SECONDS, PAIRS


LEVEL_SENSOR = "level_sensor"
_CUTOFF_ACK = {"refill": "confirm_device_cutoff", "alarm": "confirm_alarm_cutoff"}
_ISOLATION_ACK = {role: f"confirm_old_{role}_isolated" for role in ROLES}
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
        # Meter thresholds take decimals: the card sliders and the alarm
        # slider both step 0.05; an unset step renders integer-only fields.
        fields[vol.Optional(field, description={"suggested_value": values[field]})] = NumberSelector(
            {"mode": "box", "step": 0.05})
    fields[vol.Optional("refill_delay_seconds", description={"suggested_value": values["refill_delay_seconds"]})] = (
        NumberSelector({"mode": "box", "min": 0, "step": 1}))
    for direction, field in _ZONE_ALARM_LEVELS.items():
        enabled = f"{direction}_alarm_enabled"
        fields[vol.Optional(enabled, description={"suggested_value": values[enabled]})] = BooleanSelector()
        value = values[field]
        # An unset threshold has no suggestion; disabling never blanks a value.
        marker = vol.Optional(field, description=None if value is None else {"suggested_value": value})
        fields[marker] = _AlarmSlider(_ALARM_LEVEL_SLIDER, original[field])
    fields[vol.Optional("alarm_delay_seconds", description={"suggested_value": values["alarm_delay_seconds"]})] = (
        NumberSelector({"mode": "box", "min": 0, "step": 1}))
    clears = values.get("clear_alarm_thresholds")
    fields[vol.Optional("clear_alarm_thresholds", description={"suggested_value": clears} if clears else None)] = (
        SelectSelector({"options": list(_ZONE_ALARM_LEVELS), "multiple": True, "mode": "dropdown",
                        "translation_key": "clear_alarm_thresholds"})
    )
    return fields


def _display_delay(value):
    """Form suggestion: only in-range whole delays; legacy slots show 0."""
    if type(value) in (int, float) and 0 <= value <= MAX_ALARM_DELAY_SECONDS:
        return value
    return 0


def _zone_parameter_values(zone):
    refill, low, high = (zone.get(name) for name in ("refill", "alarm", "high_alarm"))
    return {
        "refill_enabled": refill is not None,
        **dict(zip(PAIRS["refill"], refill or (None, None), strict=True)),
        "refill_delay_seconds": zone.get("refill_delay_seconds") or 0,
        "alarm_lower_m": low[0] if low is not None else None,
        "high_alarm_upper_m": high[0] if high is not None else None,
        # One delay edits both alarm sides; out-of-range legacy slots show 0.
        "alarm_delay_seconds": _display_delay(low[1] if low is not None else (high[1] if high is not None else 0)),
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
    for field in ("alarm_delay_seconds", "refill_delay_seconds"):
        value = values.get(field)
        value = 0 if value is None else value
        if value != (original.get(field) or 0):
            delta[field] = value
    return delta


def _text_field(field: str, values: dict) -> dict:
    return {vol.Required(field, description={"suggested_value": values.get(field)}): TextSelector()}


def _tank_fields(values: dict) -> dict:
    fields = _text_field("tank_name", values)
    scale = values.get("scale_max_m")
    # Native scale input: the card stays the primary surface, but a tank must
    # be able to carry a display scale without ever touching the card.
    fields[vol.Optional("scale_max_m",
                        description={"suggested_value": scale} if scale is not None else None)] = (
        NumberSelector({"mode": "box", "min": 0, "step": 0.05}))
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
    scale = values.get("scale_max_m")
    if scale is not None:
        try:
            positive = float(scale) > 0
        except (TypeError, ValueError):
            positive = False
        if not positive:
            errors["scale_max_m"] = "invalid_scale"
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
        self._shown: dict[str, tuple | None] = {}
        self._cutoff_candidates: dict[str, tuple] = {}
        self._cutoff_identities: set[tuple] = set()

    @staticmethod
    def _identity(registry: er.EntityRegistry, source: str) -> tuple | None:
        row = registry.async_get(source)
        return tuple(registry_identity(row)) if row is not None else None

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
                if selected and selected in self._shown and self._shown[selected] != self._identity(registry, selected):
                    # An unchanged default and a deliberate choice of the same
                    # string are indistinguishable. Retain the first identity.
                    errors[field] = "level_source_changed" if field == LEVEL_SENSOR else "output_source_changed"
                    values[field] = (defaults or {}).get(field)
                cutoff = _CUTOFF_ACK.get(field.removesuffix("_switch"))
                if (selected and cutoff is not None and user_input.get(cutoff) is True
                        and (current := self._identity(registry, selected)) is not None
                        and (current not in self._cutoff_identities
                             or self._cutoff_candidates.get(selected, current) != current)):
                    errors[field] = "output_source_changed"
                    values[field] = None
        return values, errors

    def capture_cutoff_candidates(self, registry: er.EntityRegistry) -> None:
        # Native EntitySelector candidates can include switches that were not a
        # suggested default. A confirmation cannot follow an existing name to
        # a different physical identity while the Options form is open.
        for entity_id, row in registry.entities.items():
            if row.domain == "switch":
                identity = self._cutoff_candidates.setdefault(entity_id, tuple(registry_identity(row)))
                self._cutoff_identities.add(identity)

    def capture(self, registry: er.EntityRegistry, values: dict) -> None:
        """Record what the form will show, after all submission checks."""
        for field in ENTITY_FIELDS:
            if suggested := values.get(field):
                row_id = self._identity(registry, suggested)
                if self._shown.setdefault(suggested, row_id) != row_id:
                    values[field] = None
