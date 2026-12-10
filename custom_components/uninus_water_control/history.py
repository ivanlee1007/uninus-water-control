"""Persistent operation history for the water-control audit trail.

Every user command, engine actuation, fault transition and source loss is
recorded into a per-entry ring buffer that survives restarts, fired as an
event for logbook/automations, and exposed through the ``history_get`` WS
command and the zone operation-history sensor.  Recording never changes
command behaviour: a failing listener or store write is logged, not raised.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
from itertools import islice
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .inventory import DOMAIN

LOGGER = logging.getLogger(__name__)

EVENT_OPERATION = f"{DOMAIN}_operation"
HISTORY_CAP = 200
SENSOR_RECENT = 20

#: Operations the recorder knows about (documentation + tests).
OPERATIONS = (
    "manual_start", "manual_stop",
    "auto_arm", "auto_disarm",
    "engine_start", "engine_stop",
    "fault", "fault_cleared",
    "source_unavailable", "source_recovered",
)


class OperationHistory:
    """Per-entry ring buffer (newest first) plus event and listener fan-out."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self._hass = hass
        self._entry = entry
        self._store = Store(hass, 1, f"{DOMAIN}_history_{entry.entry_id}")
        self._records: deque = deque(maxlen=HISTORY_CAP)
        self._listeners: set = set()
        self._save_task = None
        self._dirty = False

    async def async_load(self) -> None:
        """Restore the persisted image; malformed rows are dropped."""
        data = await self._store.async_load()
        records = data.get("records") if isinstance(data, dict) else None
        if isinstance(records, list):
            rows = [row for row in records
                    if isinstance(row, dict) and isinstance(row.get("operation"), str)]
            # The deque keeps the newest record first; extendleft over the
            # reversed (newest-first) list restores that order.
            self._records.extendleft(reversed(rows[-HISTORY_CAP:]))

    def record(self, operation: str, *, zone_id: str | None = None,
               tank_id: str | None = None, role: str | None = None,
               output: str | None = None, actor: str | None = None,
               result: str = "ok", reason: str | None = None) -> dict:
        """Append one record, fire the event, and wake listeners."""
        rec = {
            "operation": operation,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "entry_id": self._entry.entry_id,
            "zone_id": zone_id,
            "tank_id": tank_id,
            "role": role,
            "output": output,
            "actor": actor,  # None marks a system action.
            "result": result,
            "reason": reason,
        }
        self._records.appendleft(rec)
        self._hass.bus.async_fire(EVENT_OPERATION, dict(rec))
        self._schedule_save()
        for listener in tuple(self._listeners):
            try:
                listener()
            except Exception:  # noqa: BLE001 - one bad listener must not blind the trail
                LOGGER.exception("operation history listener failed")
        return rec

    def recent(self, limit: int = SENSOR_RECENT) -> list:
        """Newest-first slice of the ring buffer."""
        return list(islice(self._records, max(0, limit)))

    def last(self) -> dict | None:
        return self._records[0] if self._records else None

    def on_record(self, callback) -> None:
        self._listeners.add(callback)

    def off_record(self, callback) -> None:
        self._listeners.discard(callback)

    def _schedule_save(self) -> None:
        self._dirty = True
        if self._save_task is not None and not self._save_task.done():
            return
        self._save_task = self._hass.async_create_background_task(
            self._save_loop(), f"{DOMAIN} history save", eager_start=False)

    async def _save_loop(self) -> None:
        # Records appended while a save runs set _dirty again, so the final
        # image always lands; concurrent writers cannot overwrite with an
        # older snapshot because saves are serialised through this loop.
        while True:
            self._dirty = False
            await self._store.async_save({"records": list(self._records)})
            if not self._dirty:
                return