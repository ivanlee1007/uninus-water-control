"""Read-only tank level sensors."""

from asyncio import Handle
from decimal import Decimal, InvalidOperation
from math import isfinite
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.config_entries import SIGNAL_CONFIG_ENTRY_CHANGED, ConfigEntry, ConfigEntryChange, ConfigEntryState
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, EVENT_STATE_CHANGED, UnitOfLength
from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, HomeAssistant, State, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback, async_get_current_platform
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util.unit_conversion import DistanceConverter

from .inventory import (
    DOMAIN, Tank, Zone, controller_device_info, inventory, is_zone_entry, level_source, tank_device_info,
    zone_device_info,
)
from .history import SENSOR_RECENT
from .settings import ENTRY, IDENT, LEGACY_PAIRS, PAIRS, _binding, matches
from .zone_view import (ZoneAggregateTracker, alarm_count, refilling_count, unavailable_count,
                        zone_tanks)

LEVEL_UNITS = (UnitOfLength.METERS, UnitOfLength.CENTIMETERS, UnitOfLength.MILLIMETERS)
_METRE_SHIFTS = {
    unit: Decimal(str(DistanceConverter.convert(1, unit, UnitOfLength.METERS))).adjusted() for unit in LEVEL_UNITS
}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Expose level and any configured read-only previews."""
    platform = async_get_current_platform()
    entry.runtime_data.settings.platforms[platform.domain] = platform
    # A zone entry binds every tank entity to its stable subentry ID. Core
    # associates a whole add batch with one subentry, so zone entries add
    # per tank; legacy entries keep their single unbound batches.
    zone_entry = is_zone_entry(entry)
    levels = [(TankLevel(entry, zone, tank, zone_index, tank_index), tank["id"])
              for zone_index, zone in enumerate(inventory(entry))
              for tank_index, tank in enumerate(zone["tanks"])]
    if zone_entry:
        for entity, tank_id in levels:
            async_add_entities([entity], config_subentry_id=tank_id)
    else:
        async_add_entities([entity for entity, _ in levels])
    statuses = [(ManualStatus(role), role.tank_id) for role in entry.runtime_data.roles.values()]
    if zone_entry:
        for entity, tank_id in statuses:
            async_add_entities([entity], config_subentry_id=tank_id)
    else:
        async_add_entities([entity for entity, _ in statuses])
    previews = [(RefillPreview(entry, zone, effective), tank["id"])
                for zone in inventory(entry)
                for tank in zone["tanks"]
                if "refill_lower_m" in (effective := entry.runtime_data.settings.with_thresholds(tank))["thresholds"]]
    if zone_entry:
        for entity, tank_id in previews:
            async_add_entities([entity], config_subentry_id=tank_id)
        # Zone-level aggregates live on the zone device (entry-bound, no
        # subentry), one batch for the whole zone.
        async_add_entities([kind(entry, zone)
                            for zone in inventory(entry)
                            for kind in (ZoneTankCount, ZoneRefillingCount, ZoneAlarmCount,
                                         ZoneUnavailableCount, OperationHistorySensor)])
    else:
        async_add_entities([entity for entity, _ in previews])


class ManualStatus(SensorEntity):
    """A command and HA feedback snapshot, never a claim of physical flow."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(self, role):
        self._role = role
        if is_zone_entry(role.owner.entry) and (tank := role.owner.tank_for(role.tank_id)) is not None:
            self._attr_device_info = tank_device_info(role.owner.entry, tank)
        else:
            _zone = role.owner.zone_for(role.tank_id)
            self._attr_device_info = (zone_device_info(role.owner.entry, _zone) if _zone is not None
                                      else controller_device_info(role.owner.entry))
        self._attr_icon = "mdi:water-pump" if role.name == "refill" else "mdi:alarm-light"
        self._attr_unique_id = f"{role.tank_id}_{role.name}_status"
        # Tank-device placement (zone entries) drops the {tank} prefix — the
        # device name already carries it.
        self._attr_translation_key = (f"{role.name}_status_short" if is_zone_entry(role.owner.entry)
                                      else f"{role.name}_status")
        self._attr_translation_placeholders = dict(role.owner.labels_for(role.tank_id))

    async def async_added_to_hass(self):
        self.async_on_remove(self._role.subscribe(self.async_write_ha_state))

    @property
    def native_value(self):
        return self._role.snapshot()["phase"]

    @property
    def extra_state_attributes(self):
        return {"uninus_water_manual": self._role.identity("status") | self._role.snapshot()}


@callback
def async_update_labels(entity: Entity, labels: dict[str, str]) -> bool:
    """Refresh generated labels while leaving the Registry's user name alone."""
    if dict(entity.translation_placeholders) == labels:
        return False
    entity._attr_translation_placeholders = dict(labels)
    # Core caches the formatted name independently of its placeholders.
    entity.__dict__.pop("name", None)
    if entity.registry_entry is not None:
        er.async_get(entity.hass).async_update_entity(entity.entity_id, original_name=entity.name)
    return True


class TankLevel(SensorEntity):
    """Publish a source level in metres, or unavailable if it cannot be read."""

    _attr_device_class = SensorDeviceClass.DISTANCE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfLength.METERS
    _attr_suggested_unit_of_measurement = UnitOfLength.METERS
    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_translation_key = "tank_level"
    _attr_icon = "mdi:waves"
    _attr_native_value = None
    _attr_available = False

    def __init__(self, entry: ConfigEntry, zone: Zone, tank: Tank, zone_index: int, tank_index: int) -> None:
        """Bind one stable tank identity to its configured source."""
        self._entry = entry
        # Zone entries place the level on the tank device — the device name
        # carries the tank, so the generated name drops the {tank} prefix.
        self._attr_translation_key = "tank_level_short" if is_zone_entry(entry) else "tank_level"
        self._attr_device_info = (tank_device_info(entry, tank) if is_zone_entry(entry)
                                  else zone_device_info(entry, zone))
        self._attr_unique_id = tank["id"]
        self._attr_translation_placeholders = {"zone": zone["name"], "tank": tank["name"]}
        self._attr_extra_state_attributes = {
            "uninus_water_settings_entry": entry.entry_id,
            "uninus_water_dashboard": {
                "version": 1,
                "zone": {"id": zone["id"], "name": zone["name"], "index": zone_index},
                "tank": {"id": tank["id"], "name": tank["name"], "index": tank_index},
            }
        }
        self._tank = tank
        self._writing_state = False
        self._state_write_pending = False
        self._refresh_display()
        self._source: str | None = None
        self._unsub_source: CALLBACK_TYPE | None = None

    @property
    def capability_attributes(self) -> dict[str, Any]:
        """Keep layout metadata discoverable when Core omits unavailable state extras."""
        return (super().capability_attributes or {}) | self._attr_extra_state_attributes

    @callback
    def async_write_ha_state(self) -> None:
        # Core can notify registry listeners after capturing these attributes,
        # but before writing the StateMachine. Reconciliation may settle an
        # OFF-only owner inline; write that newer projection after this frame.
        if self._writing_state:
            self._state_write_pending = True
            return
        self._writing_state = True
        try:
            while True:
                self._state_write_pending = False
                super().async_write_ha_state()
                if not self._state_write_pending:
                    return
        finally:
            self._writing_state = False

    async def async_added_to_hass(self) -> None:
        """Subscribe and read the initial state without an intervening yield."""
        self.async_on_remove(self._entry.runtime_data.auto.subscribe(self._tank["id"], self._async_auto_changed))
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_CONFIG_ENTRY_CHANGED, self._async_entry_changed))
        self.async_on_remove(self.hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, self._async_registry_changed))
        self.async_on_remove(self._async_clear_source)
        self._async_refresh_source(level_source(er.async_get(self.hass), self._tank))

    @callback
    def _async_auto_changed(self):
        extra = self._attr_extra_state_attributes
        snapshot = self._entry.runtime_data.auto.snapshot(self._tank["id"])
        policy = self._auto_policy_attributes()
        if extra.get("uninus_water_auto") != snapshot or any(extra.get(k) != v for k, v in policy.items()):
            extra.update(policy)
            extra["uninus_water_auto"] = snapshot
            self.async_write_ha_state()

    def _auto_policy_attributes(self):
        return {f'uninus_water_auto_{name}_enabled': value
                for name, value in self._entry.runtime_data.auto.policy(self._tank['id']).items()}

    def _refresh_display(self) -> bool:
        """Update only the public effective display fields."""
        policy = self._entry.runtime_data.settings.tank_view(self._tank)
        display = {"version": 1, **{kind: tuple(policy[kind]) for kind in LEGACY_PAIRS
                                   if policy.get(kind) is not None}}
        if policy["scale_max_m"] is not None:
            display["scale_max_m"] = policy["scale_max_m"]
        extra = self._attr_extra_state_attributes
        # Shipped v1 cards reject unknown keys inside their display attribute.
        high_alarm = policy.get("high_alarm")
        projections = {
            **self._auto_policy_attributes(),
            "uninus_water_display": display if len(display) > 1 else None,
            "uninus_water_high_alarm": {"version": 1, "high_alarm": tuple(high_alarm)} if high_alarm else None,
            "uninus_water_alarm_enabled": {
                "low_alarm_enabled": policy.get("low_alarm_enabled", bool(policy.get("alarm"))),
                "high_alarm_enabled": policy.get("high_alarm_enabled", bool(high_alarm)),
            } if policy.get("alarm") or high_alarm else None,
            "uninus_water_auto": self._entry.runtime_data.auto.snapshot(self._tank["id"]),
        }
        changed = False
        for key, value in projections.items():
            if extra.get(key) == value:
                continue
            changed = True
            if value is None:
                extra.pop(key, None)
            else:
                extra[key] = value
        return changed

    @callback
    def async_apply_topology(self, zone, tank, zone_index, tank_index):
        before = self._attr_extra_state_attributes["uninus_water_dashboard"]
        after = {"version": 1, "zone": {"id": zone["id"], "name": zone["name"], "index": zone_index},
                 "tank": {"id": tank["id"], "name": tank["name"], "index": tank_index}}
        source_changed = _binding(self._tank, "level_sensor") != _binding(tank, "level_sensor")
        self._tank = tank
        if before != after:
            self._attr_extra_state_attributes["uninus_water_dashboard"] = after
        if source_changed:
            self._async_refresh_source(level_source(er.async_get(self.hass), tank))
        labels_changed = async_update_labels(self, {"zone": zone["name"], "tank": tank["name"]})
        display_changed = self._refresh_display()
        if before != after or source_changed or display_changed or labels_changed:
            self.async_write_ha_state()

    @callback
    def _async_entry_changed(self, change: ConfigEntryChange, entry: ConfigEntry) -> None:
        if (change is ConfigEntryChange.UPDATED and entry is self._entry
                and entry.state is ConfigEntryState.LOADED and self._refresh_display()):
            self.async_write_ha_state()

    @callback
    def _async_clear_source(self) -> None:
        if self._unsub_source is not None:
            self._unsub_source()
            self._unsub_source = None
        self._source = None

    @callback
    def _async_refresh_source(self, source: str | None) -> None:
        if source != self._source:
            self._async_clear_source()
            self._source = source
            if source is not None:
                self._unsub_source = async_track_state_change_event(self.hass, [source], self._async_source_changed)
        self._read_source(self.hass.states.get(source) if source is not None else None)

    @callback
    def _async_registry_changed(self, event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        source = level_source(er.async_get(self.hass), self._tank)
        if source != self._source:
            self._async_refresh_source(source)
            self.async_write_ha_state()

    @callback
    def _async_source_changed(self, event: Event[EventStateChangedData]) -> None:
        # Resolve again: a previously queued state event may refer to the old
        # entity ID after a registry move or removal has already happened.
        self._async_refresh_source(level_source(er.async_get(self.hass), self._tank))
        self.async_write_ha_state()

    def _read_source(self, state: State | None) -> None:
        self._attr_native_value = _level_metres(state)
        self._attr_available = self._attr_native_value is not None


def _level_metres(state: State | None) -> float | None:
    if state is None or (unit := state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)) not in LEVEL_UNITS:
        return None
    try:
        value = float(state.state)
    except (ValueError, OverflowError):
        return None
    if not isfinite(value):
        return None
    metres = DistanceConverter.convert(value, unit, UnitOfLength.METERS)
    return metres if isfinite(metres) else None


def _threshold_level_metres(state: State | None) -> Decimal | None:
    """Reuse the level admission rules and scale the actual decimal sample exactly."""
    if state is None or _level_metres(state) is None:
        return None
    shift = _METRE_SHIFTS[state.attributes[ATTR_UNIT_OF_MEASUREMENT]]
    try:
        sign, digits, exponent = Decimal(state.state).as_tuple()
        # Metric conversions are powers of ten. Shifting the exponent avoids
        # both binary float artifacts and rounding an above-threshold sample.
        return Decimal((sign, digits, exponent + shift))
    except InvalidOperation:
        return None


class ThresholdEntity(Entity):
    """Observe the configured level source; never restore a previous projection."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_available = False

    @classmethod
    def configured(cls, tank: Tank) -> bool:
        return cls._policy_keys[0] in tank["thresholds"]

    def __init__(self, entry: ConfigEntry, zone: Zone, tank: Tank, kind: str) -> None:
        self._entry = entry
        self._attr_device_info = (tank_device_info(entry, tank) if is_zone_entry(entry)
                                  else zone_device_info(entry, zone))
        self._tank = tank
        self._source: str | None = None
        self._attached = False
        self._pending_publish: Handle | None = None
        self._attr_unique_id = f"{tank['id']}_{kind}"
        # Zone entries place these on the tank device — the device name
        # carries the tank, so the generated name drops the {tank} prefix.
        self._attr_translation_key = f"{kind}_short" if is_zone_entry(entry) else kind
        self._attr_translation_placeholders = {"zone": zone["name"], "tank": tank["name"]}
        self._metadata = {"version": 1, "zone_id": zone["id"], "tank_id": tank["id"], "kind": kind}

    @property
    def capability_attributes(self) -> dict[str, Any]:
        return (super().capability_attributes or {}) | {"uninus_water_thresholds": self._metadata}

    @property
    def _live(self) -> bool:
        return self._attached and self._entry.state in (ConfigEntryState.SETUP_IN_PROGRESS, ConfigEntryState.LOADED)

    def _resolve_source(self) -> str | None:
        registry = er.async_get(self.hass)
        source = level_source(registry, self._tank)
        if source is not None and (row := registry.async_get(source)) is not None and row.disabled_by:
            return None
        return source

    async def async_added_to_hass(self) -> None:
        self._attached = True
        self.async_on_remove(self._async_detach)
        self.async_on_remove(self.hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, self._async_registry_changed))
        # Filter the native bus delivery synchronously. The keyed helper defers
        # its callbacks and may deliver old events to a just-added subscriber.
        self.async_on_remove(self.hass.bus.async_listen(
            EVENT_STATE_CHANGED, self._async_state_changed, event_filter=self._matches_source,
        ))
        self._async_rebind(self._resolve_source())

    @callback
    def _matches_source(self, data: EventStateChangedData) -> bool:
        return self._source == data["entity_id"]

    @callback
    def _async_detach(self) -> None:
        self._attached = False
        if self._pending_publish is not None:
            self._pending_publish.cancel()
            self._pending_publish = None
        self._async_rebind(None)

    @callback
    def _async_rebind(self, source: str | None) -> None:
        self._observe(None)
        self._source = source
        if source is not None:
            self._observe(_threshold_level_metres(self.hass.states.get(source)))

    @callback
    def _async_registry_changed(self, event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        if self._live and (source := self._resolve_source()) != self._source:
            self._async_rebind(source)
            self._async_queue_publish()

    @callback
    def _async_state_changed(self, event: Event[EventStateChangedData]) -> None:
        if not self._live:
            return
        if (source := self._resolve_source()) != self._source:
            self._async_rebind(source)
        else:
            captured = event.data["new_state"]
            self._observe(_threshold_level_metres(captured))
            # An earlier bus listener can update this source inline, delivering
            # the nested frame first. Honor the outer frame's interruption, but
            # settle to the current State before publishing or yielding.
            current = self.hass.states.get(event.data["entity_id"])
            if current is not captured:
                self._observe(_threshold_level_metres(current))
        self._async_queue_publish()

    @callback
    def _async_queue_publish(self) -> None:
        # Consume each source event now, but publish after the bus finishes
        # dispatching it to all observers. Downstream reactions can update the
        # source synchronously and must not overtake the original frame.
        if self._pending_publish is None:
            self._pending_publish = self.hass.loop.call_soon(self._async_publish)

    @callback
    def _async_publish(self) -> None:
        self._pending_publish = None
        if self._live:
            self.async_write_ha_state()

    @callback
    def async_policy_changed(self, tank: Tank, zone: Zone) -> None:
        labels = {"zone": zone["name"], "tank": tank["name"]}
        labels_changed = async_update_labels(self, labels)
        policy_changed = (self._threshold_values(self._tank) != self._threshold_values(tank)
                          or _binding(self._tank, "level_sensor") != _binding(tank, "level_sensor"))
        self._tank = tank
        if policy_changed:
            self._configure_thresholds(tank)
            self._async_rebind(self._resolve_source())
        # A rename must not restart an in-progress alarm qualification timer.
        if policy_changed or labels_changed:
            self._async_queue_publish()

    def _threshold_values(self, tank: Tank) -> tuple:
        return tuple(tank["thresholds"][key] for key in self._policy_keys)

    def _configure_thresholds(self, tank):
        raise NotImplementedError

    def _observe(self, level: Decimal | None) -> None:
        raise NotImplementedError


class RefillPreview(ThresholdEntity, SensorEntity):
    """Classify the current level, without inferring any actuator state."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_icon = "mdi:eye"
    _attr_options = ["refill_threshold", "between_thresholds", "stop_threshold"]
    _attr_native_value = None
    kind = "refill_preview"
    _policy_keys = PAIRS["refill"]

    def __init__(self, entry: ConfigEntry, zone: Zone, tank: Tank) -> None:
        super().__init__(entry, zone, tank, self.kind)
        self._configure_thresholds(tank)

    def _configure_thresholds(self, tank):
        self._lower = Decimal(str(tank["thresholds"]["refill_lower_m"]))
        self._upper = Decimal(str(tank["thresholds"]["refill_upper_m"]))

    def _observe(self, level: Decimal | None) -> None:
        self._attr_available = level is not None
        if level is None:
            self._attr_native_value = None
        elif level <= self._lower:
            self._attr_native_value = "refill_threshold"
        elif level >= self._upper:
            self._attr_native_value = "stop_threshold"
        else:
            self._attr_native_value = "between_thresholds"


async def async_reconcile_settings(hass, entry, settings):
    """Refresh only this entry's projections; do not reload platform owners."""
    from .binary_sensor import LEVEL_ALARMS
    from .button import ManualButton

    wanted = {"sensor": {}, "binary_sensor": {}}
    projections = {"sensor": (RefillPreview,), "binary_sensor": LEVEL_ALARMS}
    levels = {}
    for zi, zone in enumerate(inventory(entry)):
        for ti, tank in enumerate(zone["tanks"]):
            levels[tank["id"]] = (zone, tank, zi, ti)
            effective = settings.with_thresholds(tank)
            for domain, classes in projections.items():
                for cls in classes:
                    if cls.configured(effective):
                        wanted[domain][f"{tank['id']}_{cls.kind}"] = (cls, zone, effective)
    registry = er.async_get(hass)
    for platform in settings.platforms.values():
        for entity in platform.entities.values():
            if isinstance(entity, (ManualStatus, ManualButton)) and async_update_labels(entity, entity._role.owner.labels_for(entity._role.tank_id)):
                entity.async_write_ha_state()
        if platform.domain not in projections:
            continue
        upcoming = wanted[platform.domain]
        suffixes = tuple(f"_{cls.kind}" for cls in projections[platform.domain])
        for row in er.async_entries_for_config_entry(registry, entry.entry_id):
            if row.platform != DOMAIN or row.domain != platform.domain:
                continue
            obsolete_preview = row.unique_id.endswith(suffixes) and row.unique_id not in upcoming
            # Tank levels carry the bare tank identity: a legacy UUID hex or,
            # for zone entries, the subentry's ULID. Suffixed rows (status,
            # preview) never match either shape.
            obsolete_level = (
                platform.domain == "sensor"
                and (matches(IDENT, row.unique_id) or matches(ENTRY, row.unique_id))
                and row.unique_id not in levels
            )
            if obsolete_preview or obsolete_level:
                if row.entity_id in platform.entities:
                    await platform.async_remove_entity(row.entity_id)
                registry.async_remove(row.entity_id)
        additions = []
        if platform.domain == "sensor":
            for ident, args in levels.items():
                entity_id = registry.async_get_entity_id("sensor", DOMAIN, ident)
                if isinstance(entity := platform.entities.get(entity_id), TankLevel):
                    entity.async_apply_topology(*args)
                elif entity_id is None or not registry.async_get(entity_id).disabled_by:
                    additions.append(TankLevel(entry, *args))
        for ident, (cls, zone, tank) in upcoming.items():
            entity_id = registry.async_get_entity_id(platform.domain, DOMAIN, ident)
            entity = platform.entities.get(entity_id)
            if isinstance(entity, ThresholdEntity):
                entity.async_policy_changed(tank, zone)
            elif entity_id is None or not registry.async_get(entity_id).disabled_by:
                additions.append(cls(entry, zone, tank))
        if additions:
            if is_zone_entry(entry):
                # Core binds one add batch to one subentry: group the additions
                # by their tank so every registry row keeps its stable binding.
                grouped = {}
                for entity in additions:
                    grouped.setdefault(entity._tank["id"], []).append(entity)
                for tank_id, group in grouped.items():
                    await platform.async_add_entities(group, config_subentry_id=tank_id)
            else:
                await platform.async_add_entities(additions)
    from .number import reconcile_number_entities
    await reconcile_number_entities(hass, entry, settings)
    entry.runtime_data.auto.reconcile()


class ZoneCountSensor(SensorEntity):
    """One zone-level count, derived live from settings and entity states.

    Read-only aggregate on the zone device; refreshed event-driven by
    :class:`~.zone_view.ZoneAggregateTracker` — sources, outputs, alarm
    entities, and registry changes. No polling, no cached value.
    """

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_state_class = SensorStateClass.MEASUREMENT

    KIND = ""
    ICON = ""

    def __init__(self, entry, zone):
        self._entry = entry
        self._zone = zone
        self._zone_id = zone["id"]
        self._attr_device_info = zone_device_info(entry, zone)
        self._attr_unique_id = f"{zone['id']}_{self.KIND}"
        self._attr_translation_key = self.KIND
        self._attr_icon = self.ICON
        self._tracker = None

    @property
    def native_value(self):
        return self._count()

    def _count(self):
        raise NotImplementedError

    async def async_added_to_hass(self):
        self._tracker = ZoneAggregateTracker(self.hass, self._entry, self._zone_id,
                                             self.async_write_ha_state)
        self._tracker.start()
        self.async_on_remove(self._tracker.stop)


class ZoneTankCount(ZoneCountSensor):
    """How many tanks the zone currently has."""

    KIND = "tank_count"
    ICON = "mdi:counter"

    def _count(self):
        return len(zone_tanks(self._entry, self._zone_id))


class ZoneRefillingCount(ZoneCountSensor):
    """Tanks whose refill output currently reports on (auto or manual)."""

    KIND = "refilling_count"
    ICON = "mdi:water-pump"

    def _count(self):
        return refilling_count(self.hass, zone_tanks(self._entry, self._zone_id))


class ZoneAlarmCount(ZoneCountSensor):
    """Tanks whose level alarm currently reports on."""

    KIND = "alarm_count"
    ICON = "mdi:alarm-light"

    def _count(self):
        return alarm_count(self.hass, zone_tanks(self._entry, self._zone_id))


class ZoneUnavailableCount(ZoneCountSensor):
    """Tanks whose bound level source is missing, unavailable, or unknown."""

    KIND = "unavailable_count"
    ICON = "mdi:wifi-off"

    def _count(self):
        return unavailable_count(self.hass, zone_tanks(self._entry, self._zone_id))


class OperationHistorySensor(SensorEntity):
    """Zone operation history: the latest recorded operation and recent trail.

    Read-only audit surface on the zone device; refreshed by the entry's
    OperationHistory listeners — no polling. State is the newest operation
    label (``idle`` before anything is recorded); the ``recent`` attribute
    carries the newest trail for cards and automations.
    """

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_icon = "mdi:history"
    _attr_translation_key = "operation_history"

    def __init__(self, entry, zone):
        self._entry = entry
        self._zone = zone
        self._zone_id = zone["id"]
        self._attr_device_info = zone_device_info(entry, zone)
        self._attr_unique_id = f"{zone['id']}_operation_history"
        self._history = None

    @property
    def native_value(self):
        last = self._history.last() if self._history is not None else None
        return last["operation"] if last else "idle"

    @property
    def extra_state_attributes(self):
        if self._history is None:
            return {}
        last = self._history.last()
        return {
            "recent": self._history.recent(SENSOR_RECENT),
            "last_timestamp": last["timestamp"] if last else None,
        }

    async def async_added_to_hass(self):
        runtime = getattr(self._entry, "runtime_data", None)
        self._history = getattr(runtime, "history", None)
        if self._history is not None:
            self._history.on_record(self.async_write_ha_state)
            self.async_on_remove(
                lambda: self._history.off_record(self.async_write_ha_state))
