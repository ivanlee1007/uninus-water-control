"""The zone-entry transport schema must accept ULID tank ids.

Zone entries carry subentry ULIDs as tank ids (see ``_card_ident``), while
``auto/set`` and ``alarm_group/set`` used to validate ``tank_id`` against the
bare 32-hex ``IDENT`` pattern — so the card's automatic switch was rejected
with ``invalid_format`` on every zone entry. The engine's membership checks
stay authoritative; the transport schema now mirrors ``_card_ident``.
"""
import unittest

import voluptuous as vol

from custom_components.uninus_water_control.config_api import _tank_ident
from custom_components.uninus_water_control.settings import _card_ident

ULID = "01M9FHCFDA3Y26NRXJHQDQCQ0P"  # 26-char Crockford base32 (zone subentry id)
HEX = "0123456789abcdef0123456789abcdef"  # 32-char lowercase hex (legacy tank id)


class TankIdentTest(unittest.TestCase):
    def test_accepts_legacy_hex_and_zone_ulid(self):
        self.assertEqual(_tank_ident(HEX), HEX)
        self.assertEqual(_tank_ident(ULID), ULID)

    def test_matches_card_ident_semantics(self):
        samples = [
            ULID, HEX,
            "0123456789ABCDEF0123456789ABCDEF",  # upper-case hex — invalid
            "01M9FHCFDA3Y26NRXJHQDQCQ0",         # 25 chars — invalid
            "01M9FHCFDA3Y26NRXJHQDQCQ0PP",       # 27 chars — invalid
            "01m9hfcfda3y26nrxjhqdcqcq0p",       # lower-cased ULID — invalid
            "0123456789abcdef0123456789abcde",  # 31 hex chars — invalid
            "z" * 26, "garbage", "", None, 42,
        ]
        for value in samples:
            with self.subTest(value=value):
                try:
                    _tank_ident(value)
                    accepted = True
                except vol.Invalid:
                    accepted = False
                self.assertEqual(accepted, _card_ident(value))

    def test_rejects_garbage_with_vol_invalid(self):
        for value in ("garbage", ULID.lower(), "z" * 26, None):
            with self.subTest(value=value):
                with self.assertRaises(vol.Invalid):
                    _tank_ident(value)


if __name__ == "__main__":
    unittest.main()