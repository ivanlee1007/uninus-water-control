"""Core-authorized buttons for the commissioned role owners."""

from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.components.button import ButtonEntity
from homeassistant.exceptions import HomeAssistantError, Unauthorized

from homeassistant.helpers.entity_platform import async_get_current_platform

from .inventory import controller_device_info, is_zone_entry, tank_device_info, zone_device_info
from .manual import ACTIONS
from .settings import SettingsError

_BUTTON_ICONS = {"start": "mdi:play", "stop": "mdi:stop", "reset": "mdi:refresh"}


async def async_setup_entry(hass, entry, async_add_entities):
    platform = async_get_current_platform()
    entry.runtime_data.settings.platforms[platform.domain] = platform
    # Zone entries bind each button to its tank subentry (one batch per tank,
    # because Core associates a whole batch with a single subentry).
    zone_entry = is_zone_entry(entry)
    buttons = [(ManualButton(role, action), role.tank_id)
               for role in entry.runtime_data.roles.values() for action in ACTIONS]
    if zone_entry:
        for entity, tank_id in buttons:
            async_add_entities([entity], config_subentry_id=tank_id)
    else:
        async_add_entities([entity for entity, _ in buttons])


class ManualButton(ButtonEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, role, action):
        self._role = role
        self._action = action
        if is_zone_entry(role.owner.entry) and (tank := role.owner.tank_for(role.tank_id)) is not None:
            self._attr_device_info = tank_device_info(role.owner.entry, tank)
        else:
            _zone = role.owner.zone_for(role.tank_id)
            self._attr_device_info = (zone_device_info(role.owner.entry, _zone) if _zone is not None
                                      else controller_device_info(role.owner.entry))
        self._attr_icon = _BUTTON_ICONS[action]
        self._attr_unique_id = f"{role.tank_id}_{role.name}_{action}"
        self._attr_translation_key = f"{role.name}_{action}"
        self._attr_translation_placeholders = dict(role.owner.labels_for(role.tank_id))
        self._attr_extra_state_attributes = {"uninus_water_manual": role.identity(action)}

    async def _async_authorize(self, context):
        if context is None or not context.user_id:
            raise Unauthorized(context=context)
        user = await self.hass.auth.async_get_user(context.user_id)
        if (
            user is None
            or not user.is_active
            or user.system_generated
            or (not user.is_admin and not user.permissions.check_entity(self.entity_id, POLICY_CONTROL))
        ):
            raise Unauthorized(context=context)

    async def async_press(self):
        """Manual controls require an authenticated principal, not a system call."""
        context = self._context
        await self._async_authorize(context)
        failure = None
        try:
            if self._action == "start":
                settings = self._role.owner.settings
                if settings.topology is None:
                    self._role.start(context)
                    return
                try:
                    await settings.async_start_manual(self._role, context, self._async_authorize)
                except SettingsError:
                    raise HomeAssistantError("Owned water topology unavailable; use the independent cutoff and recovery instructions",
                                             translation_domain="uninus_water_control",
                                             translation_key="topology_recovery_required") from None
            elif self._action == "stop":
                self._role.stop(context=context)
            else:
                self._role.reset()
        except Exception as err:
            failure = str(err)
            raise
        finally:
            if self._action in ("start", "stop"):
                self._record_operation(f"manual_{self._action}", context, failure)

    def _record_operation(self, operation: str, context, failure: str | None) -> None:
        """Append the user command to the entry's operation history."""
        history = getattr(self._role.owner, "history", None)
        if history is None:
            return
        zone = self._role.owner.zone_for(self._role.tank_id)
        row = self._role.output()
        history.record(
            operation,
            zone_id=zone["id"] if zone else None,
            tank_id=self._role.tank_id,
            role=self._role.name,
            output=row.entity_id if row is not None else None,
            actor=context.user_id if context is not None else None,
            result="error" if failure else "ok",
            reason=failure,
        )
