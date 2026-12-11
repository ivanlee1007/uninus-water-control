"""Operation history: ring buffer, events, persistence, and audit surfaces.

Roadmap item 4's audit trail: user commands, engine actuations, fault
transitions and source loss must land in the per-entry ring buffer, fire
``uninus_water_control_operation``, survive restarts, and feed the zone
history sensor. The bus and storage are faked so the module logic runs
without a full HA setup; wiring on real entries is verified against .223.
"""
import asyncio
import unittest
from datetime import datetime
from types import SimpleNamespace

from homeassistant.config_entries import ConfigEntryState

from custom_components.uninus_water_control import history as history_mod
from custom_components.uninus_water_control.history import (
    EVENT_OPERATION,
    HISTORY_CAP,
    OperationHistory,
)
from custom_components.uninus_water_control.manual import ManualRole


class _FakeBus:
    def __init__(self):
        self.events = []

    def async_fire(self, event_type, data=None):
        self.events.append((event_type, data))


class _FakeHass:
    def __init__(self):
        self.bus = _FakeBus()

    def async_create_background_task(self, coro, name, eager_start=False):
        return asyncio.ensure_future(coro)


class _FakeEntry:
    def __init__(self, entry_id="entry_x"):
        self.entry_id = entry_id
        self.title = "測試區"
        self.data = {}
        self.subentries = {}


class _MemoryStore:
    """Keyed in-memory stand-in for homeassistant.helpers.storage.Store."""

    registry = {}

    def __init__(self, hass, version, key):
        self.key = key
        self._slot = _MemoryStore.registry.setdefault(key, {"data": None})

    async def async_load(self):
        return self._slot["data"]

    async def async_save(self, data):
        self._slot["data"] = data
        return data


class _HistoryTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        _MemoryStore.registry.clear()
        self._original_store = history_mod.Store
        history_mod.Store = _MemoryStore
        self.hass = _FakeHass()
        self.entry = _FakeEntry()

    def tearDown(self):
        history_mod.Store = self._original_store
        _MemoryStore.registry.clear()

    def make_history(self, entry=None):
        return OperationHistory(self.hass, entry or self.entry)


class OperationHistoryTest(_HistoryTestCase):
    async def test_records_are_newest_first_and_capped(self):
        history = self.make_history()
        for i in range(HISTORY_CAP + 50):
            history.record(f"op_{i}")
        recent = history.recent(HISTORY_CAP + 50)
        self.assertEqual(len(recent), HISTORY_CAP)
        self.assertEqual(recent[0]["operation"], f"op_{HISTORY_CAP + 49}")
        self.assertEqual(recent[-1]["operation"], "op_50")
        self.assertEqual(history.last()["operation"], f"op_{HISTORY_CAP + 49}")

    async def test_every_record_fires_the_event(self):
        history = self.make_history()
        history.record("manual_start", tank_id="t1", actor="u1")
        history.record("manual_stop", tank_id="t1", actor="u1",
                       result="error", reason="boom")
        self.assertEqual(len(self.hass.bus.events), 2)
        event_type, data = self.hass.bus.events[0]
        self.assertEqual(event_type, EVENT_OPERATION)
        self.assertEqual(data["operation"], "manual_start")
        self.assertEqual(data["entry_id"], self.entry.entry_id)
        self.assertEqual(data["actor"], "u1")
        self.assertEqual(data["result"], "ok")
        self.assertIsNotNone(datetime.fromisoformat(data["timestamp"]))

    async def test_a_broken_listener_does_not_blind_the_others(self):
        history = self.make_history()
        seen = []

        def first():
            seen.append("first")

        def broken():
            raise RuntimeError("listener down")

        def third():
            seen.append("third")

        history.on_record(first)
        history.on_record(broken)
        history.on_record(third)
        history.record("engine_start")
        # Listeners fan out over a set of functions: invocation order follows
        # hash order, not registration order. The guarantee is that every
        # healthy listener still runs when one raises — never a sequence.
        self.assertEqual(sorted(seen), ["first", "third"])
        history.off_record(broken)
        history.off_record(first)
        history.off_record(third)

    async def test_records_survive_a_restart(self):
        history = self.make_history()
        history.record("auto_arm", tank_id="t1")
        history.record("auto_disarm", tank_id="t1")
        await history._save_task  # let the background save land
        reloaded = self.make_history()
        await reloaded.async_load()
        operations = [row["operation"] for row in reloaded.recent()]
        self.assertEqual(operations, ["auto_disarm", "auto_arm"])

    async def test_malformed_rows_are_dropped_on_load(self):
        history = self.make_history()
        history.record("fault", reason="off_unconfirmed")
        await history._save_task
        key = f"{history_mod.DOMAIN}_history_{self.entry.entry_id}"
        _MemoryStore.registry[key]["data"] = {
            "records": [{"operation": "x"}, "garbage", 42, None, {"nope": 1}]}
        reloaded = self.make_history()
        await reloaded.async_load()
        self.assertEqual([row["operation"] for row in reloaded.recent()], ["x"])

    async def test_record_schema_fields(self):
        history = self.make_history()
        rec = history.record(
            "source_unavailable", zone_id="z1", tank_id="t1", role="refill",
            output="switch.out", actor=None, reason="unavailable")
        self.assertEqual(rec["zone_id"], "z1")
        self.assertEqual(rec["tank_id"], "t1")
        self.assertEqual(rec["role"], "refill")
        self.assertEqual(rec["output"], "switch.out")
        self.assertIsNone(rec["actor"])
        self.assertEqual(rec["reason"], "unavailable")
        self.assertEqual(rec["result"], "ok")


class FaultTransitionTest(_HistoryTestCase):
    """The fault property is the single choke point for every fault write."""

    class _Owner:
        def __init__(self, history):
            self.history = history

        def zone_for(self, ident):
            return {"id": "z1", "tanks": [{"id": ident}]}

    def _role(self, history):
        role = ManualRole.__new__(ManualRole)
        role._fault = None
        role.owner = self._Owner(history)
        role.tank_id = "t1"
        role.name = "refill"
        role.output = lambda: None
        return role

    async def test_fault_transitions_record_once_each(self):
        history = self.make_history()
        role = self._role(history)
        role.fault = "off_unconfirmed"
        role.fault = "off_unconfirmed"  # same value: no duplicate record
        role.fault = None
        operations = [(row["operation"], row["reason"]) for row in history.recent()]
        # newest first: the clear happened after the fault.
        self.assertEqual(operations, [("fault_cleared", "off_unconfirmed"),
                                      ("fault", "off_unconfirmed")])

    async def test_without_history_the_setter_is_silent(self):
        role = self._role(None)
        role.fault = "x"  # must not raise
        self.assertEqual(role.fault, "x")


class HistoryQueryTest(_HistoryTestCase):
    """history_get returns the newest-first trail for one loaded entry."""

    async def test_returns_records_and_rejects_unknown_entry(self):
        from custom_components.uninus_water_control.config_api import get_history

        history = self.make_history()
        history.record("manual_start", actor="u1")
        runtime = SimpleNamespace(history=history)
        entry = SimpleNamespace(entry_id=self.entry.entry_id,
                                state=ConfigEntryState.LOADED,
                                runtime_data=runtime)

        class _Entries:
            def async_get_entry(self, entry_id):
                return entry if entry_id == entry.entry_id else None

        hass = SimpleNamespace(config_entries=_Entries())
        connection = SimpleNamespace(user=SimpleNamespace(id="u1", is_admin=True),
                                     result=None, error=None)
        connection.send_result = (
            lambda msg_id, result: setattr(connection, "result", result))
        connection.send_error = (
            lambda msg_id, code, message: setattr(connection, "error", (code, message)))
        connection.async_handle_exception = (
            lambda msg, err: setattr(connection, "error", ("exception", str(err))))
        # async_response schedules the handler as a background task; capture
        # and await those tasks to observe the synchronous schedule_handler.
        tasks = []

        def _spawn(coro, name=None, eager_start=False):
            task = asyncio.ensure_future(coro)
            tasks.append(task)
            return task

        hass.async_create_background_task = _spawn

        get_history(hass, connection,
                    {"id": 1, "entry_id": self.entry.entry_id, "limit": 10})
        await asyncio.gather(*tasks)
        tasks.clear()
        self.assertIsNone(connection.error)
        self.assertEqual(connection.result["entry_id"], self.entry.entry_id)
        self.assertEqual([row["operation"] for row in connection.result["records"]],
                         ["manual_start"])

        get_history(hass, connection, {"id": 2, "entry_id": "missing"})
        await asyncio.gather(*tasks)
        self.assertEqual(connection.error[0], "entry_not_loaded")


class OperationHistorySensorTest(_HistoryTestCase):
    """The zone sensor exposes the newest operation and the recent trail."""

    async def test_state_and_attributes_follow_the_history(self):
        from custom_components.uninus_water_control.sensor import OperationHistorySensor

        history = self.make_history()
        zone = {"id": "z1", "name": "測試區"}
        sensor = OperationHistorySensor(self.entry, zone)
        self.assertEqual(sensor.native_value, "idle")
        self.assertEqual(sensor.extra_state_attributes, {})  # history not attached

        sensor._history = history
        self.assertEqual(sensor.native_value, "idle")  # empty ring

        history.record("manual_start", tank_id="t1")
        self.assertEqual(sensor.native_value, "manual_start")
        attrs = sensor.extra_state_attributes
        self.assertEqual([row["operation"] for row in attrs["recent"]],
                         ["manual_start"])
        self.assertIsNotNone(attrs["last_timestamp"])


if __name__ == "__main__":
    unittest.main()