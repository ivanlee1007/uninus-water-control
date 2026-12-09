"""Pure helper coverage for qualification delays and inclusive bounds."""
import unittest
from decimal import Decimal

from custom_components.uninus_water_control.alarm_group import (
    alarm_active, alarm_side_delay, _effective_delay)
from custom_components.uninus_water_control.settings import SettingsError, _delay, _pair


class TestInclusiveBounds(unittest.TestCase):
    def test_low_side_inclusive(self):
        self.assertTrue(alarm_active(Decimal("1.25"), (Decimal("1.25"), None)))
        self.assertTrue(alarm_active(Decimal("1.24"), (Decimal("1.25"), None)))
        self.assertFalse(alarm_active(Decimal("1.26"), (Decimal("1.25"), None)))

    def test_high_side_inclusive(self):
        self.assertTrue(alarm_active(Decimal("2"), (None, Decimal("2"))))
        self.assertTrue(alarm_active(Decimal("2.01"), (None, Decimal("2"))))
        self.assertFalse(alarm_active(Decimal("1.99"), (None, Decimal("2"))))

    def test_invalid_levels_never_violate(self):
        self.assertFalse(alarm_active(None, (Decimal("1"), None)))
        self.assertFalse(alarm_active(Decimal("-1"), (Decimal("1"), None)))


class TestDelayHelpers(unittest.TestCase):
    def test_effective_delay_only_in_range_whole_values(self):
        self.assertEqual(_effective_delay([1.25, 30]), 30)
        self.assertEqual(_effective_delay([1.25, 0]), 0)
        self.assertEqual(_effective_delay([1.25, 2147483904.0]), 0)
        self.assertEqual(_effective_delay([1.25, -5]), 0)
        self.assertEqual(_effective_delay((1.25,)), 0)
        self.assertEqual(_effective_delay(None), 0)

    def test_side_delay_follows_the_violated_side(self):
        policy = {"alarm": [1.25, 30], "high_alarm": [2.0, 60]}
        limits = (Decimal("1.25"), Decimal("2"))
        self.assertEqual(alarm_side_delay(policy, Decimal("1.0"), limits), 30)
        self.assertEqual(alarm_side_delay(policy, Decimal("2.5"), limits), 60)
        self.assertEqual(alarm_side_delay(policy, Decimal("1.5"), limits), 0)
        self.assertEqual(alarm_side_delay(policy, None, limits), 0)
        self.assertEqual(alarm_side_delay(policy, Decimal("-1"), limits), 0)

    def test_pair_accepts_zero_and_rejects_negative_fractional(self):
        self.assertEqual(_pair("alarm", [1.25, 0]), [1.25, 0])
        self.assertEqual(_pair("alarm", [1.25, 30]), [1.25, 30])
        for bad in ([1.25, -1], [1.25, 1.5], [1.25, True], [1.25, 2**31]):
            with self.subTest(bad=bad), self.assertRaises(SettingsError):
                _pair("alarm", bad)

    def test_delay_helper_normalizes_and_rejects(self):
        self.assertEqual(_delay(None), 0)
        self.assertEqual(_delay(0), 0)
        self.assertEqual(_delay(30.0), 30)
        self.assertEqual(_delay(2147483647), 2147483647)
        for bad in (-1, 1.5, True, "5", 2**31):
            with self.subTest(bad=bad), self.assertRaises(SettingsError):
                _delay(bad)


if __name__ == "__main__":
    unittest.main()
