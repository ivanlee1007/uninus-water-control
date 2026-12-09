"""Concatenate the dashboard_src parts into the shipped single-file module.

dashboard.js stays one served file on purpose: the integration's HTTP view
exposes exactly one module and the browser tests load it inline. The parts in
dashboard_src/ exist for reviewability. After editing any part, run this tool
and commit both the parts and the regenerated dashboard.js. The freshness gate
in tests/test_dashboard_build.py fails if the shipped file drifts.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "dashboard_src"
TARGET = ROOT / "custom_components" / "uninus_water_control" / "dashboard.js"


def main() -> None:
    parts = sorted(SRC.glob("*.js"))
    if not parts:
        raise SystemExit("no dashboard part files found in dashboard_src/")
    blob = b"".join(part.read_bytes() for part in parts)
    TARGET.write_bytes(blob)
    print("wrote", TARGET.name, len(blob), "bytes from", len(parts), "parts")


if __name__ == "__main__":
    main()
