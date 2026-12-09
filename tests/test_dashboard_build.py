"""The shipped dashboard.js must equal the concatenation of dashboard_src parts."""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "dashboard_src"
TARGET = ROOT / "custom_components" / "uninus_water_control" / "dashboard.js"


class TestDashboardBuild(unittest.TestCase):
    def test_dashboard_js_matches_its_sources(self):
        parts = sorted(SRC.glob("*.js"))
        self.assertGreaterEqual(len(parts), 1, "no dashboard part files found")
        expected = b"".join(part.read_bytes() for part in parts)
        actual = TARGET.read_bytes()
        self.assertEqual(
            actual,
            expected,
            "dashboard.js drifted from dashboard_src; run: python tools/build_dashboard.py",
        )


if __name__ == "__main__":
    unittest.main()
