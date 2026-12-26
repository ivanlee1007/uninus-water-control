"""Bridge coverage: a zone entry synthesizes its zone from tank subentries."""
import unittest

from custom_components.uninus_water_control.inventory import (
    ZONE_ENTRY_MODEL, inventory, tank_from_subentry,
)


class _FakeSubentry:
    def __init__(self, subentry_id, title, data):
        self.subentry_id = subentry_id
        self.title = title
        self.data = data


class _FakeEntry:
    def __init__(self, data, subentries, entry_id="entry-1", title="West Zone"):
        self.entry_id = entry_id
        self.title = title
        self.data = data
        self.subentries = subentries


class TestTankFromSubentry(unittest.TestCase):
    def test_subentry_id_is_stable_identity(self):
        sub = _FakeSubentry("sub-abc", "Tank A", {
            "name": "Tank A",
            "level_sensor": "sensor.level_a",
            "level_sensor_registry_id": "reg-1",
            "refill_switch": "switch.r",
            "alarm_switch": None,
            "thresholds": {"refill_lower_m": 1.0},
        })
        tank = tank_from_subentry(sub)
        self.assertEqual(tank["id"], "sub-abc")
        self.assertEqual(tank["name"], "Tank A")
        self.assertEqual(tank["level_sensor"], "sensor.level_a")
        self.assertEqual(tank["level_sensor_registry_id"], "reg-1")
        self.assertEqual(tank["refill_switch"], "switch.r")
        self.assertIsNone(tank["alarm_switch"])
        self.assertEqual(tank["thresholds"], {"refill_lower_m": 1.0})

    def test_refill_runtime_seconds_is_carried(self):
        sub = _FakeSubentry("sub-rt", "Tank", {
            "level_sensor": "sensor.l", "refill_runtime_seconds": 7200})
        tank = tank_from_subentry(sub)
        self.assertEqual(tank["refill_runtime_seconds"], 7200)

    def test_invalid_refill_runtime_seconds_is_dropped(self):
        sub = _FakeSubentry("sub-rt2", "Tank", {
            "level_sensor": "sensor.l", "refill_runtime_seconds": "fast"})
        self.assertNotIn("refill_runtime_seconds", tank_from_subentry(sub))

    def test_name_falls_back_to_title(self):
        sub = _FakeSubentry("sub-2", "Title Name", {"level_sensor": "sensor.l"})
        self.assertEqual(tank_from_subentry(sub)["name"], "Title Name")


class TestInventoryBridge(unittest.TestCase):
    def test_zone_entry_synthesizes_single_zone(self):
        subs = {
            "s1": _FakeSubentry("s1", "T1", {"name": "T1", "level_sensor": "sensor.l1"}),
            "s2": _FakeSubentry("s2", "T2", {"name": "T2", "level_sensor": "sensor.l2"}),
        }
        entry = _FakeEntry({"model": ZONE_ENTRY_MODEL}, subs, entry_id="e1", title="West")
        zones = inventory(entry)
        self.assertEqual(len(zones), 1)
        self.assertEqual(zones[0]["id"], "e1")
        self.assertEqual(zones[0]["name"], "West")
        self.assertEqual([t["id"] for t in zones[0]["tanks"]], ["s1", "s2"])

    def test_zone_entry_without_tanks(self):
        entry = _FakeEntry({"model": ZONE_ENTRY_MODEL}, {}, entry_id="e2", title="Empty")
        zones = inventory(entry)
        self.assertEqual(len(zones), 1)
        self.assertEqual(zones[0]["tanks"], [])


if __name__ == "__main__":
    unittest.main()
