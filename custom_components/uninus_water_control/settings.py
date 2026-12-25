"""Entry-owned durable settings, independent of the manual-control options."""

import asyncio
from copy import deepcopy
from hashlib import sha256
import json
import logging
from math import isfinite
from pathlib import Path
import re
from uuid import uuid4

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF
from homeassistant.core import CoreState, valid_entity_id
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.storage import Store

from .inventory import DISPLAY_SCALES, DOMAIN, inventory, is_farm_entry, is_zone_entry, registry_identity
from .topology_lifecycle import (
    ALARM_GROUPS, MARK, MAX_RUNTIME_SECONDS, _valid_output_identity, enrollment_fence, fence_enrollment, fenced,
    labels_only, legacy_topology, mark_owned, validate_topology, valid_witness, witness,
)

KEY = f"{DOMAIN}.settings"
# Native Options stores provenance only; all numbers remain in this Store.
LEGACY_PROVENANCE = "parameter_provenance"
# Zone entries keep their shared threshold policy in native Options instead of
# the private CAS Store: the row holds the same projected pairs, flags and
# delays the Store would carry, validated by the same stored-row rules.
ZONE_POLICY = "zone_policy"
# The second v1 alarm-pair slot is retained for old Store and wire formats.
ALARM_DELAY = "alarm_delay_seconds"
REFILL_DELAY = "refill_delay_seconds"
HIGH_ALARM_DELAY = "high_alarm_delay_seconds"
# 0 keeps legacy rows immediate: delay was never enforced before this rule.
LEGACY_ALARM_PLACEHOLDER = 0
LEGACY_PAIRS = {"refill": ("refill_lower_m", "refill_upper_m"), "alarm": ("alarm_lower_m", ALARM_DELAY)}
PAIRS = {**LEGACY_PAIRS, "high_alarm": ("high_alarm_upper_m", ALARM_DELAY)}
ALARM_ENTITY_KINDS = {"alarm": "low_level_alarm", "high_alarm": "high_level_alarm"}
ALARM_THRESHOLDS = {kind: PAIRS[kind][0] for kind in ALARM_ENTITY_KINDS}
ALARM_ENABLE_FIELDS = {"alarm": "low_alarm_enabled", "high_alarm": "high_alarm_enabled"}
BINDINGS = ("level_sensor", "refill_switch", "alarm_switch")
ENTRY = re.compile(r"[0-9A-HJKMNP-TV-Z]{26}")
IDENT = re.compile(r"[0-9a-f]{32}")
TOKEN = re.compile(r"[0-9a-f]{64}")
MAX_SAFE_NUMBER = 2**53 - 1
MAX_ALARM_DELAY_SECONDS = 2_147_483_647
_LOGGER = logging.getLogger(__name__)


class SettingsError(Exception):
    """A sanitized wire error."""

    def __init__(self, code, *, detail=None):
        super().__init__(code)
        self.detail = detail  # Local Options form feedback, not a wire field.


def matches(pattern, value):
    return type(value) is str and pattern.fullmatch(value) is not None


def _hex_ident(value):
    return matches(IDENT, value)


def _card_ident(value):
    """Card-edit identifiers: legacy hex rows or zone-entry ULIDs.

    A zone entry's zone ID IS its entry ID and a tank ID IS its subentry
    ID; both are ULIDs on current Core, while legacy installs carry 32-hex.
    """
    return matches(IDENT, value) or matches(ENTRY, value)


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _invalid(*, detail=None):
    raise SettingsError("invalid_format", detail=detail)


def _fields(value, allowed, required=()):
    if type(value) is not dict or value.keys() - set(allowed) or set(required) - value.keys():
        _invalid()
    return value


def _number(value, *, stored=False):
    # New numbers must survive Core's JSON decoder and the browser's Number,
    # including integer tokens Core may already have rounded to a float.
    if type(value) not in (float, int):
        return False
    if not stored:
        return -MAX_SAFE_NUMBER <= value <= MAX_SAFE_NUMBER
    try:
        # v0.2.0 wrote binary64 floats. An existing integer outside the safe
        # range is usable only when it denotes exactly one binary64 value.
        return isfinite(value) and float(value) == value
    except OverflowError:
        return False


def _wire_number(value):
    # Older exact large integers use a binary64 JSON token on the wire and
    # when carried forward; HA's serializer has a bounded integer range.
    return float(value) if type(value) is int and abs(value) > MAX_SAFE_NUMBER else value


def _delay(value):
    """Qualification delay: whole seconds from 0 (immediate) to the int32 cap."""
    if value is None:
        return 0
    if type(value) not in (int, float):
        _invalid()
    try:
        whole = int(value)
    except (ValueError, OverflowError):
        _invalid()
    if whole != value or not 0 <= whole <= MAX_ALARM_DELAY_SECONDS:
        _invalid()
    return whole


def _pair(kind, value, *, stored=False):
    if value is None:
        return None
    if type(value) is not list or len(value) != 2:
        _invalid()
    lower, upper = value
    # The high threshold is newer and never had the wider legacy range.
    if not _number(lower, stored=stored and kind in LEGACY_PAIRS):
        _invalid()
    if kind == "refill" and _number(upper, stored=stored) and lower < upper:
        return [_wire_number(lower), _wire_number(upper)]
    legacy_delay = stored and kind == "alarm"
    if (kind in ALARM_ENTITY_KINDS and _number(upper, stored=legacy_delay)
            and upper >= 0 and int(upper) == upper):
        if upper <= MAX_ALARM_DELAY_SECONDS:
            return [_wire_number(lower), upper if legacy_delay else int(upper)]
        if legacy_delay:
            # Keep the original NumberSelector delay in the low rule only.
            return [_wire_number(lower), _wire_number(upper)]
    _invalid()


def _zone_rows(edit_zones, stored, ident_ok=_hex_ident):
    """Validate one per-zone threshold edit list (from a card/native flow edit)."""
    if type(edit_zones) is not list:
        _invalid()
    fields = ("id", *PAIRS, *ALARM_ENABLE_FIELDS.values(), REFILL_DELAY)
    if not stored:
        fields = (*fields, *ALARM_THRESHOLDS.values(), ALARM_DELAY)
    else:
        # The master gate is committed by the native writer only; card edits
        # never carry it.
        fields = (*fields, "auto_master")
    result = {}
    for row in edit_zones:
        _fields(row, fields, ("id", *LEGACY_PAIRS) if stored else ("id",))
        ident = row["id"]
        if not ident_ok(ident) or ident in result:
            _invalid()
        target = result[ident] = {"id": ident}
        for kind in PAIRS:
            if kind in row:
                target[kind] = _pair(kind, row[kind], stored=stored)
        for kind, field in ALARM_THRESHOLDS.items():
            if field in row:
                value = row[field]
                if kind in row or (value is not None and not _number(value)):
                    _invalid()
                target[field] = value
            flag = ALARM_ENABLE_FIELDS[kind]
            if flag in row:
                if type(row[flag]) is not bool or (stored and row[flag] and target.get(kind) is None):
                    _invalid()
                target[flag] = row[flag]
            elif stored:
                target[flag] = target.get(kind) is not None
        if REFILL_DELAY in row:
            target[REFILL_DELAY] = _delay(row[REFILL_DELAY])
        if ALARM_DELAY in row:
            target[ALARM_DELAY] = _delay(row[ALARM_DELAY])
        if "auto_master" in row:
            if type(row["auto_master"]) is not bool:
                _invalid()
            target["auto_master"] = row["auto_master"]
    return result


def _tank_rows(edit_tanks, stored, ident_ok=_hex_ident):
    """Validate one per-tank scale edit list (id + scale_max_m only)."""
    if type(edit_tanks) is not list:
        _invalid()
    result = {}
    fields = ("id", "scale_max_m", *(("anchor",) if stored else ()))
    for row in edit_tanks:
        _fields(row, fields, fields if stored else ("id",))
        ident = row["id"]
        if not ident_ok(ident) or ident in result:
            _invalid()
        target = result[ident] = {"id": ident}
        if stored:
            if not matches(TOKEN, row["anchor"]):
                _invalid()
            target["anchor"] = row["anchor"]
        scale = row.get("scale_max_m")
        if scale is not None and not (_number(scale, stored=stored) and scale > 0):
            _invalid()
        if "scale_max_m" in row:
            target["scale_max_m"] = _wire_number(scale)
    return result


def _validate(edit, *, stored=False, ident_ok=_hex_ident):
    fields = ("zones", "tanks")
    _fields(edit, fields, fields if stored else ())
    zones = _zone_rows(edit.get("zones", []), stored, ident_ok)
    tanks = _tank_rows(edit.get("tanks", []), stored, ident_ok)
    return zones, tanks


def _migrate_legacy(data):
    """Discard the old per-tank threshold model and keep only safe topology state."""
    topology = data.get("topology") or {}
    scales = topology.get(DISPLAY_SCALES, {}) if type(topology) is dict else {}
    zones = [{"id": zone["id"], "refill": None, "alarm": None}
             for zone in topology.get("zones", [])
             if type(zone) is dict and isinstance(zone.get("id"), str)]
    tanks = []
    for zone in topology.get("zones", []):
        for tank in zone.get("tanks", []):
            if type(tank) is not dict:
                continue
            ident = tank.get("id")
            if not isinstance(ident, str):
                continue
            row = next((row for row in data.get("tanks", []) if isinstance(row, dict) and row.get("id") == ident), None)
            scale = scales.get(ident)
            if scale is not None and not (_number(scale, stored=True) and scale > 0):
                scale = None
            tanks.append({"id": ident, "anchor": row.get("anchor") if row else None,
                          "scale_max_m": scale})
    tanks = [tank for tank in tanks if tank["anchor"]]
    migrated = dict(data)
    migrated["zones"] = zones
    migrated["tanks"] = tanks
    migrated.pop("common", None)
    migrated.pop("integrity", None)
    if "topology" in migrated:
        migrated["integrity"] = _digest({k: v for k, v in migrated.items() if k != "integrity"})
    return migrated


def _read_disk(path, key, entry_id):
    """Bypass HA Store's cache: its awaited write can log a failure and return."""
    try:
        with Path(path).open(encoding="utf-8") as stream:
            envelope = json.load(stream)
    except FileNotFoundError:
        return None
    if (type(envelope) is not dict or type(envelope.get("version")) is not int
            or envelope["version"] != 1 or type(envelope.get("minor_version")) is not int
            or envelope["minor_version"] != 1 or envelope.get("key") != key):
        _invalid()
    data = envelope.get("data")
    if (type(data) is dict and ("common" in data
            or any(isinstance(row, dict) and ("use_common" in row or "local" in row)
                   for row in data.get("tanks", [])))):
        # Legacy per-tank threshold image: discard it (test data on this deployment)
        # and keep only the safe topology-backed metadata.
        data = _migrate_legacy(data)
    fields = ("entry_id", "generation", "zones", "tanks")
    image_fields = ("topology", "enrollment", "integrity")
    _fields(data, (*fields, *image_fields), fields)
    if data["entry_id"] != entry_id or not matches(IDENT, data["generation"]):
        _invalid()
    if data.keys() & set(image_fields):
        _fields(data, (*fields, *image_fields), (*fields, *image_fields))
        if (not matches(IDENT, data["enrollment"])
                or data["integrity"] != _digest({k: v for k, v in data.items() if k != "integrity"})):
            _invalid()
        validate_topology(data["topology"], _pair, _number)
    zones, tanks = _validate({"zones": data["zones"], "tanks": data["tanks"]}, stored=True)
    return {**data, "zones": list(zones.values()), "tanks": list(tanks.values())}


def _legacy(scales, tank):
    return {"scale_max_m": scales.get(tank["id"])}


def _legacy_zone_policy(tanks):
    """Use only unanimously configured legacy thresholds; unset delays stay immediate."""
    saved = [tank.get("thresholds", {}) for tank in tanks]
    lower, upper = PAIRS["refill"]
    refill_pairs = {(row.get(lower), row.get(upper)) for row in saved}
    low_thresholds = {row.get(ALARM_THRESHOLDS["alarm"]) for row in saved}
    refill = next(iter(refill_pairs)) if len(refill_pairs) == 1 else (None, None)
    low = next(iter(low_thresholds)) if len(low_thresholds) == 1 else None
    return _zone_pairs({
        "refill": list(refill) if None not in refill else None,
        "alarm": [low, saved[0].get(ALARM_DELAY, LEGACY_ALARM_PLACEHOLDER)] if low is not None else None,
    })


def _options_zone_policy(row):
    """Project one validated native Options zone-policy row; None when unset.

    A malformed row (hand-edited storage) falls back instead of poisoning
    every projection with it; the native writer only ever commits the
    validated projection shape.
    """
    if not isinstance(row, dict):
        return None
    ident = "0" * 32
    try:
        zones = _zone_rows([{"id": ident, **row}], stored=True)
    except SettingsError:
        _LOGGER.error("Invalid %s options row; falling back to tank thresholds", ZONE_POLICY)
        return None
    return _zone_pairs(zones[ident])


def _zone_pairs(row):
    """Project optional v1 pairs and independently default legacy enable flags."""
    pairs = {kind: row.get(kind) for kind in LEGACY_PAIRS}
    if (high := row.get("high_alarm")) is not None:
        pairs["high_alarm"] = high
    for kind, flag in ALARM_ENABLE_FIELDS.items():
        pairs[flag] = row.get(flag, pairs.get(kind) is not None)
    pairs[REFILL_DELAY] = row.get(REFILL_DELAY, 0)
    # Zone-wide automatic-control master; only the zone writer commits it, so
    # legacy rows keep their exact v0.17.3 schema. Absence means ON.
    if "auto_master" in row:
        pairs["auto_master"] = row["auto_master"]
    return pairs


def _merge_zone_pairs(current, edit):
    """Set or clear each side independently, retaining disabled values."""
    merged = {"refill": edit.get("refill", current["refill"])}
    # A flattened delay edit rewrites the delay slot of every alarm pair;
    # without a pair there is nothing to qualify, so the edit is discarded.
    delay_edit = edit.get(ALARM_DELAY)
    for kind, field in ALARM_THRESHOLDS.items():
        previous = current.get(kind)
        pair = edit.get(kind, previous)
        if field in edit:
            value = edit[field]
            slot = delay_edit if delay_edit is not None else (
                previous[1] if previous is not None else LEGACY_ALARM_PLACEHOLDER)
            pair = [value, slot] if value is not None else None
        elif delay_edit is not None and kind not in edit and pair is not None:
            # A delay-only edit rewrites the slot of an existing pair; an
            # explicit pair clear or set always wins over the flat delay.
            pair = [pair[0], delay_edit]
        flag = ALARM_ENABLE_FIELDS[kind]
        enabled = edit.get(flag, pair is not None and (previous is None or current[flag]))
        if enabled and pair is None:
            _invalid(detail=f"{flag}_requires_threshold")
        merged[kind] = pair
        merged[flag] = enabled
    merged[REFILL_DELAY] = edit.get(REFILL_DELAY, current.get(REFILL_DELAY, 0))
    master = edit.get("auto_master", current.get("auto_master"))
    if master is not None:
        if type(master) is not bool:
            _invalid()
        merged["auto_master"] = master
    return _zone_pairs(merged)


def _validate_zone_alarm_groups(groups, tanks):
    """Validate zone-entry alarm group rows; ``tanks=None`` checks format only.

    Zone-entry twin of the CAS group validation: a member ID is a tank
    subentry ID (ULID) or a legacy-format hex ID. The Options reader passes
    ``None`` so a deleted tank subentry cannot fail the whole row closed —
    member existence and the alarm-switch exclusion stay with the writer,
    which validates against the live inventory.
    """
    if type(groups) is not list:
        _invalid()
    ids, members, outputs, names = set(), set(), set(), set()
    tank_outputs = ([(tank[field], tank.get(f'{field}_registry_id'))
                     for tank in tanks.values() for field in ('refill_switch', 'alarm_switch') if tank[field]]
                    if tanks is not None else [])
    fields = ('id', 'name', 'members', 'output', 'output_registry_id', 'output_identity', 'max_runtime_seconds')
    for group in groups:
        _fields(group, fields, fields)
        ident, name = group['id'], group['name']
        output, row = group['output'], group['output_registry_id']
        proof, seconds = group['output_identity'], group['max_runtime_seconds']
        if (not matches(IDENT, ident) or ident in ids or type(name) is not str or not name.strip()
                or len(name) > 128 or type(output) is not str or not valid_entity_id(output)
                or not output.startswith('switch.') or not matches(IDENT, row) or row in outputs
                or output in names
                or (proof is not None and not _valid_output_identity(proof, row))
                or type(seconds) is not int or not 1 <= seconds <= MAX_RUNTIME_SECONDS['alarm']):
            _invalid()
        if any(other == row or (other is None and saved == output) for saved, other in tank_outputs):
            _invalid()
        ids.add(ident)
        outputs.add(row)
        names.add(output)
        if type(group['members']) is not list or not group['members']:
            _invalid()
        for member in group['members']:
            if not (matches(IDENT, member) or matches(ENTRY, member)) or member in members:
                _invalid()
            if tanks is not None and (member not in tanks or tanks[member]['alarm_switch'] is not None):
                _invalid()
            members.add(member)


def _validate_farm_alarm_groups(groups, tanks):
    """Validate farm-entry alarm group rows (cross-zone members).

    Structurally identical to :func:`_validate_zone_alarm_groups`: the farm
    writer supplies ``tanks`` merged from every zone entry, so a member ID
    resolves to exactly one zone's tank subentry. Member existence, the
    dedicated-alarm-switch exclusion, output de-duplication and the output
    versus tank-binding collision are therefore the same checks. Cross-entry
    member uniqueness (D3) and output exclusivity (D4) are enforced by the
    farm writer against peer entries, not here. ``tanks=None`` checks format
    only, so a deleted tank subentry cannot fail the whole row closed.
    """
    return _validate_zone_alarm_groups(groups, tanks)


def _farm_zone_tanks(hass):
    """Merge every zone entry's tank records, keyed by stable tank ID.

    Farm group members are zone tank subentries, so the farm writer validates
    against the union of all zones' inventories. Subentry IDs are unique ULIDs,
    so a member resolves to exactly one zone's tank.
    """
    tanks = {}
    for entry in hass.config_entries.async_entries(DOMAIN):
        if is_zone_entry(entry):
            for zone in inventory(entry):
                for tank in zone["tanks"]:
                    tanks[tank["id"]] = tank
    return tanks


def _foreign_member_claims(hass, entry_id):
    """Tank IDs already claimed by an alarm group of another entry (D3).

    Scans every peer entry's Options-backed groups (zone and farm alike) so a
    tank can never sit in two groups installation-wide. Legacy entries keep
    their groups in the CAS Store, not Options, and cannot coexist with a farm
    entry, so they contribute nothing here.
    """
    claimed = set()
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.entry_id == entry_id:
            continue
        for row in entry.options.get(ALARM_GROUPS) or []:
            if type(row) is dict and type(row.get("members")) is list:
                claimed.update(row["members"])
    return claimed


def _binding(tank, field):
    if row := tank.get(f"{field}_registry_id"):
        return ("row", row)
    return ("name", tank.get(field))


class Settings:
    """One owner and write gate per loaded integration entry."""

    def __init__(self, hass, entry):
        self.hass = hass
        self.entry = entry
        self.store = Store(hass, 1, f"{KEY}.{entry.entry_id}", private=True, atomic_writes=True)
        self.lock = asyncio.Lock()
        self.platforms = {}
        self.data = None
        self.enrollment = witness(entry)
        self.topology = None
        self.topology_busy = False
        self.indeterminate_topology = None
        self._pending_projection = False

    @property
    def zones(self):
        return self.topology["zones"] if self.topology is not None else inventory(self.entry)

    @property
    def manual(self):
        return self.topology["manual"] if self.topology is not None else self.entry.options.get("manual") or {}

    @property
    def alarm_groups(self):
        if is_zone_entry(self.entry) or is_farm_entry(self.entry):
            # Zone and farm entries keep shared alarm groups in native Options. A
            # malformed row (hand-edited storage) fails closed to no groups
            # instead of poisoning the runtime; the writer only ever commits
            # the validated shape. Member existence is not checked here: a
            # deleted tank subentry must not fail the whole row closed, and
            # the demand watcher already drops members without a source.
            row = self.entry.options.get(ALARM_GROUPS)
            if row is None:
                return []
            try:
                if is_farm_entry(self.entry):
                    _validate_farm_alarm_groups(row, None)
                else:
                    _validate_zone_alarm_groups(row, None)
            except SettingsError:
                _LOGGER.error("Invalid %s options rows; shared alarm groups are disabled", ALARM_GROUPS)
                return []
            return row
        return (self.topology or {}).get(ALARM_GROUPS, [])

    def _zone_group_output_taken(self, output, *, except_group=None):
        """True when another live owner already claims this exact output row.

        Covers this entry's retained arm intents and every peer entry's
        configured groups, so two zones can never commission one relay.
        """
        owner = getattr(self.entry, "runtime_data", None)
        auto = getattr(owner, "auto", None) if owner is not None else None
        if auto is not None and any(record["row"][0] == output
                                    for ident, record in auto._alarm_intents.items() if ident != except_group):
            return True
        for other in self.hass.config_entries.async_entries(DOMAIN):
            if other.entry_id == self.entry.entry_id:
                continue
            for row in other.options.get(ALARM_GROUPS) or []:
                if type(row) is dict and row.get("output_registry_id") == output:
                    return True
        return False

    def _check_alarm_reservations(self, topology):
        """Reserve registry rows and unresolved saved names across all output roles."""
        groups = topology.get(ALARM_GROUPS)
        if not groups:
            return
        registry = er.async_get(self.hass)

        def keys(name, ident):
            row = registry.async_get(ident or name)
            return row.id if row else ident, row.entity_id if row else name

        def conflicts(left, right):
            return (left[0] is not None and left[0] == right[0]) or left[1] == right[1]

        # Only group-related comparisons here. The ordinary writer still
        # handles pre-existing tank-to-tank conflicts and their legacy rules.
        taken = [keys(tank[field], tank.get(f"{field}_registry_id"))
                 for zone in topology["zones"] for tank in zone["tanks"]
                 for field in BINDINGS[1:] if tank[field]]
        for group in groups:
            proposed = keys(group["output"], group["output_registry_id"])
            if any(conflicts(proposed, saved) for saved in taken):
                raise SettingsError("binding_conflict")
            taken.append(proposed)

    def _validate_owned_edit(self, topology):
        # Existing tank writers must explicitly remove a membership before
        # deleting the tank or equipping it with a dedicated alarm instead.
        tanks = {tank["id"]: tank for zone in topology["zones"] for tank in zone["tanks"]}
        for group in self.alarm_groups:
            for ident in group["members"]:
                if ident not in tanks or tanks[ident]["alarm_switch"] is not None:
                    raise SettingsError("protected_topology")
        self._check_alarm_reservations(topology)
        return validate_topology(topology, _pair, _number)

    async def _async_read_file(self):
        try:
            return await self.hass.async_add_executor_job(_read_disk, self.store.path, self.store.key, self.entry.entry_id)
        except (SettingsError, ValueError, OSError) as err:
            raise SettingsError("settings_unavailable") from err

    async def async_read(self):
        try:
            data = await self._async_read_file()
            if MARK not in self.entry.data:
                if data and "topology" in data:
                    raise SettingsError("settings_unavailable")
            elif (not valid_witness(self.enrollment) or self.enrollment != witness(self.entry)
                  or self.enrollment["phase"] != "owned" or fenced(self.hass, self.entry)
                  or not data or data.get("enrollment") != self.enrollment["token"]
                  or self.topology is not None and data["topology"] != self.topology):
                raise SettingsError("settings_unavailable")
        except SettingsError:
            if self.topology is not None and not self.topology_busy:
                self._freeze_topology()
                _LOGGER.error("Owned water topology unavailable. Use the independent cutoff and topology recovery instructions")
            raise
        return data

    async def async_confirm_owned(self) -> bool:
        """Verify ownership on disk and withdraw Start if the live image is lost."""
        async with self.lock:
            self.require_live()
            try:
                verified = await self._async_read_file()
            except SettingsError:
                verified = None
            # A retired owner or a pending writer must not be frozen by this read.
            self.require_live()
            if self.topology is None or fenced(self.hass, self.entry):
                raise SettingsError("settings_unavailable")
            if verified is None or verified != self.data:
                self._freeze_topology()
                return False
            return True

    async def async_initialize(self):
        if MARK in self.entry.data:
            if reason := enrollment_fence(self.hass, self.entry):
                raise SettingsError(reason)
            if not valid_witness(self.enrollment):
                raise SettingsError("topology_recovery_required")
            try:
                if self.enrollment["phase"] == "requested":
                    try:
                        await self._async_prepare_topology()
                    except SettingsError as err:
                        # Even a failed preparation is a cold attempt. Preserve
                        # its verdict on reload; only another process may retry.
                        fence_enrollment(self.hass, self.entry, "topology_restart_required"
                                         if str(err) == "topology_restart_required" else "topology_recovery_required")
                        raise
                    raise SettingsError("topology_restart_required")
                self.data = await self.async_read()
                self.topology = self.data["topology"]
            except SettingsError as err:
                if str(err) == "topology_restart_required":
                    raise
                raise SettingsError("topology_recovery_required") from err
            return
        try:
            self.data = await self.async_read()
        except SettingsError:
            # Legacy projections and guarded controls still load. Unreadable data
            # remains on disk; Get and Save both report it instead of replacing it.
            _LOGGER.error("Water card settings unavailable for entry %s", self.entry.entry_id)

    async def _async_prepare_topology(self):
        entry = self.entry
        core_data, core_options = entry.data, entry.options
        topology = validate_topology(legacy_topology(entry), _pair, _number)
        data = await self._async_read_file()
        token = self.enrollment["token"]
        if data and "topology" in data:
            # A previous process may have saved the image but not the mark.
            # Never erase a different image or silently accept a different seed.
            if data["enrollment"] != token or data["topology"] != topology:
                raise SettingsError("settings_unavailable")
        else:
            previous = data
            policies = {row["id"]: row for row in (data or {}).get("tanks", [])}
            stored = {z["id"]: z for z in (data or {}).get("zones", [])}
            zones = []
            for zone in topology["zones"]:
                row = stored.get(zone["id"])
                policy = row if row is not None else _legacy_zone_policy(zone["tanks"])
                zones.append({"id": zone["id"], **_zone_pairs(policy)})
            rows = []
            for zone in topology["zones"]:
                for tank in zone["tanks"]:
                    anchor = self._anchor(tank)
                    row = policies.get(tank["id"])
                    rows.append({**row, "anchor": anchor} if row and self._row_matches(row, tank, data) else {
                        "id": tank["id"], "anchor": anchor, **self._legacy_policy(tank),
                    })
            zones, tanks = _validate({"zones": zones, "tanks": rows}, stored=True)
            data = {"entry_id": entry.entry_id, "generation": uuid4().hex,
                    "zones": list(zones.values()), "tanks": list(tanks.values()), "topology": topology,
                    "enrollment": token}
            data["integrity"] = _digest(data)
            await self.store.async_save(data)
            verified = await self._async_read_file()
            if verified != data:
                # Core's Store may swallow a write failure. If independent
                # readback proves the old starting point is unchanged, a cold
                # retry is safe without writing the Core ownership witness.
                if verified == previous:
                    raise SettingsError("topology_restart_required")
                raise SettingsError("settings_unavailable")
        if (self.hass.config_entries.async_get_entry(entry.entry_id) is not entry
                or entry.data is not core_data or entry.options is not core_options):
            raise SettingsError("settings_unavailable")
        mark_owned(self.hass, entry, self.enrollment)
        if LEGACY_PROVENANCE in entry.options:
            # The verified owned image has canonical rows and no dependency on
            # this bridge. Retiring metadata shares Core's witness save; it is
            # not a second numeric write or an enrollment durability claim.
            self.hass.config_entries.async_update_entry(entry, options={
                k: v for k, v in entry.options.items() if k != LEGACY_PROVENANCE})

    def _legacy_policy(self, tank):
        owner = self.topology if self.topology is not None else self.entry.data
        return _legacy(owner.get(DISPLAY_SCALES, {}), tank)

    def _anchor(self, tank):
        return _digest([[_binding(tank, field) for field in BINDINGS], self._legacy_policy(tank)])

    @property
    def generation(self):
        return self.data["generation"] if self.data else None

    def _zone_of_tank(self, tank):
        for zone in self.zones:
            if tank["id"] in [t["id"] for t in zone["tanks"]]:
                return zone
        return None

    def _stored_zone_policy(self, zone_id):
        if not self.data:
            return None
        for row in self.data["zones"]:
            if row["id"] == zone_id:
                return _zone_pairs(row)
        return None

    def _zone_policy(self, zone):
        if is_zone_entry(self.entry):
            # Zone entries source their shared policy from native Options;
            # unanimous per-tank subentry thresholds remain the bootstrap.
            policy = _options_zone_policy(self.entry.options.get(ZONE_POLICY))
            return policy if policy is not None else _legacy_zone_policy(zone["tanks"])
        policy = self._stored_zone_policy(zone["id"])
        if policy is not None:
            return policy
        return _legacy_zone_policy(zone["tanks"])

    def _tank_source(self, tank):
        # A tank-local scope avoids invalidating a bridge on unrelated zone edits.
        return self.source_snapshot([{"id": tank["id"], "tanks": [tank]}])

    def _row_matches(self, row, tank, data):
        if row["id"] != tank["id"]:
            return False
        anchor = self._anchor(tank)
        if row["anchor"] == anchor:
            return True
        if self.topology is not None:
            return False
        bridges = self.entry.options.get(LEGACY_PROVENANCE)
        bridge = bridges.get(tank["id"]) if type(bridges) is dict else None
        return (type(bridge) is dict and bridge.keys() == {"generation", "anchor", "target", "source"}
                and bridge["generation"] == data["generation"] and bridge["anchor"] == row["anchor"]
                and bridge["target"] == anchor and bridge["source"] == self._tank_source(tank))

    def legacy_provenance(self, zones, data):
        """Bridge only verified active rows, in the same Options image as bindings.

        No numeric Store write is needed: either old Options/old anchor or new
        Options/exact bridge resolves the same row, including after a crash.
        A later parameter Save consumes the bridge by writing a canonical anchor;
        the next native edit prunes its now-obsolete generation-bound metadata.
        """
        previous = {t["id"]: t for z in self.zones for t in z["tanks"]}
        rows = {r["id"]: r for r in (data or {}).get("tanks", [])}
        bridges = {}
        for zone in zones:
            for tank in zone["tanks"]:
                old, row = previous.get(tank["id"]), rows.get(tank["id"])
                if (old is not None and row is not None and self._row_matches(row, old, data)
                        and row["anchor"] != self._anchor(tank)):
                    bridges[tank["id"]] = {"generation": data["generation"], "anchor": row["anchor"],
                                          "target": self._anchor(tank), "source": self._tank_source(tank)}
        return bridges

    def _policy(self, tank):
        if is_zone_entry(self.entry):
            # Tank scale (量程) lives in the tank subentry data, not the Store.
            return {"scale_max_m": tank.get("scale_max_m")}
        if self.data:
            for row in self.data["tanks"]:
                if self._row_matches(row, tank, self.data):
                    return row
        return self._legacy_policy(tank)

    def tank_view(self, tank):
        policy = self._policy(tank)
        zone = self._zone_of_tank(tank)
        effective = self._zone_policy(zone) if zone is not None else _zone_pairs({})
        return {"id": tank["id"], "name": tank["name"], "scale_max_m": policy.get("scale_max_m"),
                **effective}

    def with_thresholds(self, tank):
        policy = self.tank_view(tank)
        refill = policy["refill"]
        thresholds = dict(zip(PAIRS["refill"], refill, strict=True)) if refill is not None else {}
        for kind, field in ALARM_THRESHOLDS.items():
            if policy[ALARM_ENABLE_FIELDS[kind]]:
                thresholds[field] = policy[kind][0]
                # Each alarm entity qualifies against its own side's delay slot.
                # Legacy wide-range slots were inert; enforce only in-range values.
                slot = policy[kind][1]
                thresholds[ALARM_DELAY if kind == "alarm" else HIGH_ALARM_DELAY] = (
                    slot if type(slot) in (int, float) and 0 <= slot <= MAX_ALARM_DELAY_SECONDS else 0)
        return dict(tank, thresholds=thresholds)

    def tokens(self):
        entry = self.entry
        revision = _digest([entry.entry_id, self.enrollment, self.generation] if self.topology is not None
                           else [entry.entry_id, dict(entry.data), dict(entry.options), self.generation])
        return revision, self.source_snapshot(self.zones)

    def source_snapshot(self, zones, *, exact=False):
        entry = self.entry
        registry = er.async_get(self.hass)
        sources = []
        for zone in zones:
            for tank in zone["tanks"]:
                bindings = []
                for field in BINDINGS:
                    binding = _binding(tank, field)
                    row = registry.async_get(binding[1]) if binding[1] else None
                    item = [binding, row.id if row else None, row.domain if row else None,
                            row.platform if row else None, row.disabled_by if row else None,
                            row.device_id if row else None]
                    if exact:
                        # The default digest is stored by older parameter bridges.
                        # Native actuator drafts additionally fence provider identity.
                        item.extend([row.config_entry_id if row else None, row.unique_id if row else None])
                    bindings.append(item)
                sources.append([zone["id"], tank["id"], bindings])
        return _digest([entry.entry_id, sources])

    def view(self):
        revision, source = self.tokens()
        return {"version": 1, "entry_id": self.entry.entry_id, "revision": revision, "source_snapshot": source,
                "zones": [{"id": z["id"], "name": z["name"], **self._zone_policy(z),
                           "tanks": [self.tank_view(t) for t in z["tanks"]]}
                          for z in self.zones]}

    def candidate(self, changes, topology=None):
        zone_edits, tank_edits = _validate(changes)
        live_zones = {z["id"]: z for z in (topology["zones"] if topology is not None else self.zones)}
        live_tanks = {t["id"]: t for z in live_zones.values() for t in z["tanks"]}
        if set(zone_edits) - set(live_zones) or set(tank_edits) - set(live_tanks):
            _invalid()
        before = {t["id"]: t for z in self.zones for t in z["tanks"]} if topology is not None else live_tanks
        stored_rows = {row["id"]: row for row in (self.data or {}).get("tanks", [])}
        active = {}
        for ident, live in before.items():
            row = stored_rows.get(ident)
            if row is not None and self._row_matches(row, live, self.data):
                active[ident] = {**row, "anchor": self._anchor(live)}
            else:
                active[ident] = {"id": ident, "anchor": self._anchor(live), **self._legacy_policy(live)}
        zone_image = {}
        for zone in live_zones.values():
            stored = next((z for z in (self.data or {}).get("zones", []) if z["id"] == zone["id"]), None)
            policy = stored if stored is not None else _legacy_zone_policy(zone["tanks"])
            zone_image[zone["id"]] = {"id": zone["id"], **_zone_pairs(policy)}
        previous_refills = {ident: row["refill"] for ident, row in zone_image.items()}
        for ident, edit in zone_edits.items():
            zone_image[ident] = {"id": ident, **_merge_zone_pairs(zone_image[ident], edit)}
        previous_scales = {}
        for ident, edit in tank_edits.items():
            row = active.get(ident) or {"id": ident, "anchor": self._anchor(live_tanks[ident]),
                                        **self._legacy_policy(live_tanks[ident])}
            if "scale_max_m" in edit:
                previous_scales[ident] = row.get("scale_max_m")
                row["scale_max_m"] = edit["scale_max_m"]
            active[ident] = row
        zones, tanks = _validate({"zones": list(zone_image.values()), "tanks": list(active.values())}, stored=True)
        for row in zones.values():
            # A zero refill delay keeps stored rows schema-compatible with
            # pre-delay releases; only an explicit delay widens the row.
            if not row.get(REFILL_DELAY):
                row.pop(REFILL_DELAY, None)
        for ident, zone in live_zones.items():
            refill = zones[ident]["refill"]
            if refill is None:
                continue
            if refill != previous_refills[ident]:
                # Use the final effective scale of every tank, not only those edited.
                scales = [tanks.get(tank["id"], {}).get("scale_max_m") for tank in zone["tanks"]]
                if not scales or any(scale is None or refill[1] > scale for scale in scales):
                    _invalid()
                continue
            for tank in zone["tanks"]:
                tank_id = tank["id"]
                old_scale = previous_scales.get(tank_id)
                if old_scale is not None:
                    scale = tanks[tank_id]["scale_max_m"]
                    # Keep calibration independent except where a numeric shrink
                    # would newly cut through a band that fit this tank's scale.
                    if scale is not None and _number(old_scale, stored=True) and scale < refill[1] <= old_scale:
                        _invalid()
        result = {"entry_id": self.entry.entry_id, "generation": uuid4().hex,
                  "zones": list(zones.values()), "tanks": list(tanks.values())}
        if self.topology is not None:
            result.update(topology=self.topology if topology is None else topology, enrollment=self.enrollment["token"])
            result["integrity"] = _digest(result)
        return result

    def require_live(self, *, reconcile=False):
        owner = getattr(self.entry, "runtime_data", None)
        if ((self.topology_busy and not (reconcile and self.indeterminate_topology is not None))
                or witness(self.entry) != self.enrollment or (MARK in self.entry.data and self.topology is None)):
            raise SettingsError("settings_unavailable")
        if (self.hass.state is not CoreState.running or self.entry.state is not ConfigEntryState.LOADED
                or self.hass.config_entries.async_get_entry(self.entry.entry_id) is not self.entry
                or owner is None or owner.retiring or owner.settings is not self or owner.options is not self.entry.options):
            raise SettingsError("entry_not_loaded")

    def _freeze_topology(self):
        self.topology_busy = True
        self._publish_roles()

    def _publish_roles(self):
        owner = getattr(self.entry, "runtime_data", None)
        if owner is not None and owner.settings is self:
            for role in owner.roles.values():
                role._publish()
            if (automatic := getattr(owner, "auto", None)) is not None:
                automatic.reconcile()

    def _protect_automatic_topology(self, topology):
        owner = getattr(self.entry, "runtime_data", None)
        if (automatic := getattr(owner, "auto", None)) is not None:
            automatic.protect_topology(topology["zones"], topology["manual"])
            automatic.protect_alarm_groups(topology)

    async def async_guard_native_reload(self):
        """Native inventory saves reload the entry; do not resume selected outputs."""
        owner = getattr(self.entry, "runtime_data", None)
        if (automatic := getattr(owner, "auto", None)) is not None:
            if (not automatic.manual_reload_safe() or not await automatic.async_verify_mode()
                    or not automatic.manual_reload_safe()):
                raise SettingsError("auto_enabled")

    def require_new_manual_outputs_off(self, zones, manual):
        """Do not acquire new physical output ownership while its feedback is ON or unknown."""
        from .manual import manual_bindings, output_row

        registry = er.async_get(self.hass)
        previous = manual_bindings(self.zones, self.manual)
        for key, binding in manual_bindings(zones, manual).items():
            if ((prior := previous.get(key)) is not None and prior.output == binding.output
                    and prior.output_identity == binding.output_identity):
                continue
            output = output_row(registry, binding.output)
            if (output is None or (binding.output_identity is not None
                                   and tuple(registry_identity(output)) != binding.output_identity)
                    or (feedback := self.hass.states.get(output.entity_id)) is None or feedback.state != STATE_OFF):
                raise SettingsError("manual_output_not_off")

    async def async_start_manual(self, role, context, authorize):
        """Require the owned image at the actual Start admission boundary."""
        async with self.lock:
            self.require_live()
            await self.async_read()
            await authorize(context)
            self.require_live()
            role.start(context)

    def _sync_zone_device_names(self, zones):
        """Keep zone device names aligned with labels on the no-reload rename path."""
        dev_reg = dr.async_get(self.hass)
        for zone in zones:
            dev = dev_reg.async_get_device(
                identifiers={(DOMAIN, f"{self.entry.entry_id}:{zone['id']}")})
            if dev is not None and dev.name != zone["name"]:
                dev_reg.async_update_device(dev.id, name=zone["name"])

    async def async_edit_labels(self, zones, authorize, admitted):
        """Persist only labels without unloading any hardware owner."""
        async with self.lock:
            self.require_live()
            data = await self.async_read()
            await authorize()
            self.require_live()
            admitted()
            if data != self.data or not labels_only(self.zones, zones):
                raise SettingsError("configuration_changed")
            if zones == self.zones:
                return
            if self.topology is not None:
                topology = validate_topology(deepcopy(self.topology | {"zones": zones}), _pair, _number)
                candidate = {key: value for key, value in data.items() if key != "integrity"}
                candidate.update(topology=topology, generation=uuid4().hex)
                candidate["integrity"] = _digest(candidate)
                await self._async_commit_hot_topology(data, candidate)
                self._sync_zone_device_names(zones)
                return

            # Legacy labels are still Core-owned. Change the one Options image
            # synchronously with the live owners, leaving all policy bytes alone.
            owner = self.entry.runtime_data
            self.hass.config_entries.async_update_entry(self.entry, options=dict(self.entry.options) | {"zones": zones})
            owner.options = owner.auto.options = self.entry.options
            owner.zones = self.zones
            from .sensor import async_reconcile_settings

            await async_reconcile_settings(self.hass, self.entry, self)
            self._sync_zone_device_names(zones)

    async def async_edit_zone_policy(self, edit, authorize):
        """Commit one zone-policy edit to native Options (zone entries only).

        The zone entry has no CAS Store image: the shared policy lives in
        ``entry.options[ZONE_POLICY]`` and each tank's scale in its subentry
        data. The validated projection is committed under the write gate, the
        live owners adopt the new Options image, and the projection reconcile
        refreshes thresholds, previews, alarms and number entities in place —
        no reload and no Store write are involved.
        """
        if not is_zone_entry(self.entry):
            raise SettingsError("settings_unavailable")
        async with self.lock:
            self.require_live()
            await authorize()
            self.require_live()
            current = _options_zone_policy(self.entry.options.get(ZONE_POLICY)) or _zone_pairs({})
            merged = _merge_zone_pairs(current, edit)
            refill = merged["refill"]
            if refill is not None and refill != current["refill"]:
                # Same band rule as the CAS path: the refill band must fit the
                # final effective scale of every tank in this zone.
                scales = [self.tank_view(tank)["scale_max_m"]
                          for zone in self.zones for tank in zone["tanks"]]
                if not scales or any(scale is None or refill[1] > scale for scale in scales):
                    _invalid(detail="refill_band_exceeds_tank_scale")
            owner = getattr(self.entry, "runtime_data", None)
            if owner is None or owner.settings is not self or owner.retiring:
                raise SettingsError("entry_not_loaded")
            options = dict(self.entry.options)
            options[ZONE_POLICY] = merged
            self.hass.config_entries.async_update_entry(self.entry, options=options)
            owner.options = owner.auto.options = self.entry.options
            owner.zones = self.zones
            # Policy edits must re-evaluate demand at once — a master-OFF
            # pause has to stop running roles without waiting for the next
            # source change. The leases keep their armed state across this
            # Options commit (tank twin of refresh_zone_group_owners).
            owner.auto.refresh_zone_policy_owners()
            owner.auto.reconcile()
            from .sensor import async_reconcile_settings

            await async_reconcile_settings(self.hass, self.entry, self)

    async def _async_commit_zone_card_changes(self, changes):
        """Commit one card settings edit to native Options and subentry data.

        Zone entries have no CAS Store: zone thresholds merge into the
        Options policy with the same band rules the CAS candidate enforces,
        and tank scales land in the subentry data. The card readback then
        consumes this projected view; its revision moves with the Options
        commit while the source snapshot stays binding-stable.
        """
        zone_edits, tank_edits = _validate(changes, ident_ok=_card_ident)
        live_zones = {z["id"]: z for z in self.zones}
        live_tanks = {t["id"]: t for z in live_zones.values() for t in z["tanks"]}
        if set(zone_edits) - set(live_zones) or set(tank_edits) - set(live_tanks):
            _invalid()
        owner = getattr(self.entry, "runtime_data", None)
        if owner is None or owner.settings is not self or owner.retiring:
            raise SettingsError("entry_not_loaded")
        # Final scales carry the tank edits, so the band rules see the same
        # projected image the CAS candidate would validate.
        scales = {ident: self.tank_view(tank)["scale_max_m"] for ident, tank in live_tanks.items()}
        for ident, edit in tank_edits.items():
            if "scale_max_m" in edit:
                scales[ident] = edit["scale_max_m"]
        current = _options_zone_policy(self.entry.options.get(ZONE_POLICY)) or _zone_pairs({})
        merged = current
        for edit in zone_edits.values():
            merged = _merge_zone_pairs(merged, edit)
        refill = merged["refill"]
        if refill is not None:
            if refill != current["refill"]:
                # Same band rule as the CAS path and the native writer: the
                # refill band must fit the final effective scale of every tank.
                if not scales or any(scale is None or refill[1] > scale for scale in scales.values()):
                    _invalid(detail="refill_band_exceeds_tank_scale")
            else:
                for ident, edit in tank_edits.items():
                    if "scale_max_m" not in edit:
                        continue
                    old_scale = live_tanks[ident].get("scale_max_m")
                    new_scale = edit["scale_max_m"]
                    # A shrink may not newly cut through a band that fit old_scale.
                    if (old_scale is not None and new_scale is not None
                            and _number(old_scale, stored=True) and new_scale < refill[1] <= old_scale):
                        _invalid()
        options = dict(self.entry.options)
        options[ZONE_POLICY] = merged
        self.hass.config_entries.async_update_entry(self.entry, options=options)
        for ident, edit in tank_edits.items():
            if "scale_max_m" not in edit:
                continue
            subentry = self.entry.subentries[ident]
            data = dict(subentry.data or {})
            scale = edit["scale_max_m"]
            if scale is None:
                data.pop("scale_max_m", None)
            else:
                data["scale_max_m"] = scale
            self.hass.config_entries.async_update_subentry(self.entry, subentry, data=data)
        owner.options = owner.auto.options = self.entry.options
        owner.zones = self.zones
        from .sensor import async_reconcile_settings

        await async_reconcile_settings(self.hass, self.entry, self)
        return self.view()

    async def async_edit_zone_alarm_group(self, group_id, draft, expected_identity, confirm_cutoff, authorize):
        """Save one zone alarm group into native Options; members stay inside this zone.

        The zone twin of the CAS-gated group writer: no Store read, generation
        or integrity gate (Options are the store), but every physical safety
        check stays — exact output identity, confirmed OFF for a new or
        changed binding, members bound to this zone's tanks without a
        dedicated alarm switch, and no relay reuse inside or across entries.
        """
        from .manual import output_row

        async with self.lock:
            self.require_live()
            await authorize()
            owner = getattr(self.entry, "runtime_data", None)
            if owner is None or owner.settings is not self or owner.retiring:
                raise SettingsError("entry_not_loaded")
            auto = owner.auto
            groups = {row["id"]: row for row in self.alarm_groups}
            if group_id is not None and group_id not in groups:
                raise SettingsError("configuration_changed")
            previous = groups.get(group_id, {})
            if draft is None:
                if group_id is None:
                    _invalid()
                auto.guard_zone_group_change(previous or None, None)
                del groups[group_id]
            else:
                fields = ("name", "members", "output_registry_id", "max_runtime_seconds")
                _fields(draft, fields, fields)
                if not matches(IDENT, draft["output_registry_id"]):
                    _invalid()
                registry = er.async_get(self.hass)
                row = output_row(registry, draft["output_registry_id"])
                if row is None or registry_identity(row) != expected_identity:
                    raise SettingsError("configuration_changed")
                proof = previous.get("output_identity")
                if proof != expected_identity:
                    proof = None
                if confirm_cutoff is True or previous.get("output_registry_id") != row.id:
                    if (feedback := self.hass.states.get(row.entity_id)) is None or feedback.state != STATE_OFF:
                        raise SettingsError("manual_output_not_off")
                if confirm_cutoff is True:
                    proof = registry_identity(row)
                ident = group_id or uuid4().hex
                candidate = {**draft, "id": ident, "output": row.entity_id, "output_identity": proof}
                tanks = {tank["id"]: tank for zone in self.zones for tank in zone["tanks"]}
                _validate_zone_alarm_groups([row for key, row in groups.items() if key != ident] + [candidate],
                                            tanks)
                if _foreign_member_claims(self.hass, self.entry.entry_id) & set(candidate["members"]):
                    raise SettingsError("binding_conflict")
                if self._zone_group_output_taken(draft["output_registry_id"], except_group=group_id):
                    raise SettingsError("binding_conflict")
                auto.guard_zone_group_change(previous or None, candidate)
                groups[ident] = candidate
            options = dict(self.entry.options)
            if groups:
                options[ALARM_GROUPS] = list(groups.values())
            else:
                options.pop(ALARM_GROUPS, None)
            self.hass.config_entries.async_update_entry(self.entry, options=options)
            owner.options = auto.options = self.entry.options
            owner.zones = self.zones
            # Unchanged groups keep their armed state across this Options
            # commit; the runtime then attaches, detaches or re-signs itself.
            auto.refresh_zone_group_owners(groups.values())
            auto.reconcile()
            if draft is not None:
                observed = output_row(er.async_get(self.hass), draft["output_registry_id"])
                if observed is None or registry_identity(observed) != expected_identity:
                    raise SettingsError("readback_required")

    def _reconcile_peer_zones(self):
        """Re-publish loaded zone entries after a farm group commit.

        A farm save changes no zone entry's Options, so zone tank entities
        would keep a stale alarm_group projection until their next local
        change. Reconciling each loaded zone re-publishes its tanks, which
        re-read the committed farm group cross-entry. A zone with no member in
        any farm group writes no state (its snapshots are unchanged), so this
        stays cheap.
        """
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            if is_farm_entry(entry):
                continue
            runtime = getattr(entry, "runtime_data", None)
            if runtime is None or getattr(runtime, "retiring", True):
                continue
            peer_auto = getattr(runtime, "auto", None)
            if peer_auto is None:
                continue
            peer_auto.reconcile()

    async def async_edit_farm_alarm_group(self, group_id, draft, expected_identity, confirm_cutoff, authorize):
        """Save one farm alarm group into native Options; members span zones.

        Farm twin of :meth:`async_edit_zone_alarm_group`: no CAS gate (Options
        are the store), but every physical safety check stays — exact output
        identity, confirmed OFF for a new or changed binding, members bound to
        zone tanks without a dedicated alarm switch, and no relay reuse inside
        or across entries. The cross-zone rules layer on top: a member may
        belong to no other entry's group (D3) and the output stays exclusive
        against every peer (D4). The runtime keeps the group inert until the
        farm engine lands, so this only persists validated Options.
        """
        from .manual import output_row

        async with self.lock:
            self.require_live()
            await authorize()
            owner = getattr(self.entry, "runtime_data", None)
            if owner is None or owner.settings is not self or owner.retiring:
                raise SettingsError("entry_not_loaded")
            auto = owner.auto
            groups = {row["id"]: row for row in self.alarm_groups}
            if group_id is not None and group_id not in groups:
                raise SettingsError("configuration_changed")
            previous = groups.get(group_id, {})
            if draft is None:
                if group_id is None:
                    _invalid()
                auto.guard_zone_group_change(previous or None, None)
                del groups[group_id]
            else:
                fields = ("name", "members", "output_registry_id", "max_runtime_seconds")
                _fields(draft, fields, fields)
                if not matches(IDENT, draft["output_registry_id"]):
                    _invalid()
                registry = er.async_get(self.hass)
                row = output_row(registry, draft["output_registry_id"])
                if row is None or registry_identity(row) != expected_identity:
                    raise SettingsError("configuration_changed")
                proof = previous.get("output_identity")
                if proof != expected_identity:
                    proof = None
                if confirm_cutoff is True or previous.get("output_registry_id") != row.id:
                    if (feedback := self.hass.states.get(row.entity_id)) is None or feedback.state != STATE_OFF:
                        raise SettingsError("manual_output_not_off")
                if confirm_cutoff is True:
                    proof = registry_identity(row)
                ident = group_id or uuid4().hex
                candidate = {**draft, "id": ident, "output": row.entity_id, "output_identity": proof}
                tanks = _farm_zone_tanks(self.hass)
                _validate_farm_alarm_groups([row for key, row in groups.items() if key != ident] + [candidate],
                                             tanks)
                if _foreign_member_claims(self.hass, self.entry.entry_id) & set(candidate["members"]):
                    raise SettingsError("binding_conflict")
                if self._zone_group_output_taken(draft["output_registry_id"], except_group=group_id):
                    raise SettingsError("binding_conflict")
                auto.guard_zone_group_change(previous or None, candidate)
                groups[ident] = candidate
            options = dict(self.entry.options)
            if groups:
                options[ALARM_GROUPS] = list(groups.values())
            else:
                options.pop(ALARM_GROUPS, None)
            self.hass.config_entries.async_update_entry(self.entry, options=options)
            owner.options = auto.options = self.entry.options
            owner.zones = self.zones
            auto.refresh_zone_group_owners(groups.values())
            auto.reconcile()
            # Batch-2 notification: a farm commit touches no zone Options, so
            # republish each loaded zone to refresh its tanks' cross-entry
            # alarm_group projection live (D3 keeps membership single-owner).
            self._reconcile_peer_zones()
            if draft is not None:
                observed = output_row(er.async_get(self.hass), draft["output_registry_id"])
                if observed is None or registry_identity(observed) != expected_identity:
                    raise SettingsError("readback_required")

    async def async_edit_alarm_group(self, group_id, draft, expected_identity, confirm_cutoff, generation, authorize):
        """Save one group under the owned topology gate; never accept proof from a form."""
        from .manual import output_row

        async with self.lock:
            self.require_live()
            if self.topology is None:
                raise SettingsError("topology_not_enrolled")
            data = await self.async_read()
            await authorize()
            self.require_live()
            if data != self.data or generation != self.generation:
                raise SettingsError("configuration_changed")
            if len(self.hass.config_entries.async_entries(DOMAIN)) != 1:
                # Normal setup allows one entry. Refuse authoring in an
                # imported multi-entry installation with ambiguous ownership.
                raise SettingsError("protected_topology")
            groups = {row["id"]: row for row in self.alarm_groups}
            if group_id is not None and group_id not in groups:
                raise SettingsError("configuration_changed")
            if draft is None:
                if group_id is None:
                    _invalid()
                del groups[group_id]
            else:
                fields = ("name", "members", "output_registry_id", "max_runtime_seconds")
                _fields(draft, fields, fields)
                if not matches(IDENT, draft["output_registry_id"]):
                    _invalid()
                registry = er.async_get(self.hass)
                row = output_row(registry, draft["output_registry_id"])
                if row is None or registry_identity(row) != expected_identity:
                    raise SettingsError("configuration_changed")
                previous = groups.get(group_id, {})
                proof = previous.get("output_identity")
                if proof != expected_identity:
                    proof = None
                if confirm_cutoff is True or previous.get("output_registry_id") != row.id:
                    if (feedback := self.hass.states.get(row.entity_id)) is None or feedback.state != STATE_OFF:
                        raise SettingsError("manual_output_not_off")
                if confirm_cutoff is True:
                    proof = registry_identity(row)
                ident = group_id or uuid4().hex
                groups[ident] = {**draft, "id": ident, "output": row.entity_id, "output_identity": proof}
            topology = deepcopy(self.topology)
            if groups:
                topology[ALARM_GROUPS] = list(groups.values())
            else:
                topology.pop(ALARM_GROUPS, None)
            self._check_alarm_reservations(topology)
            validate_topology(topology, _pair, _number)
            self._protect_automatic_topology(topology)
            if topology == self.topology:
                return
            candidate = {key: value for key, value in data.items() if key != "integrity"}
            candidate.update(topology=topology, generation=uuid4().hex)
            candidate["integrity"] = _digest(candidate)
            await self._async_commit_hot_topology(data, candidate)
            await authorize()
            self.require_live()
            if draft is not None:
                observed = output_row(registry, draft["output_registry_id"])
                if observed is None or registry_identity(observed) != expected_identity:
                    raise SettingsError("readback_required")

    async def async_edit_topology(self, zones, manual, generation, authorize, admitted, isolate):
        """Serialize a protected native edit with Card writes, then load the verified image."""
        if self.topology is None:
            raise SettingsError("settings_unavailable")
        async with self.lock:
            self.require_live()
            data = await self.async_read()
            await authorize()
            self.require_live()
            if self.generation != generation or data != self.data:
                raise SettingsError("configuration_changed")
            await self.async_guard_native_reload()
            self.require_live()
            # The additional automatic Store read is an await; refresh authority
            # and native admission checks before any topology mutation.
            await authorize()
            self.require_live()
            admitted()
            from .binding_validation import binding_errors

            if binding_errors(er.async_get(self.hass), self.zones, zones):
                raise SettingsError("binding_conflict")
            live = {tank["id"] for zone in zones for tank in zone["tanks"]}
            topology = self._validate_owned_edit(deepcopy(self.topology | {"zones": zones, "manual": manual,
                DISPLAY_SCALES: {key: value for key, value in self.topology[DISPLAY_SCALES].items() if key in live}}))
            self._protect_automatic_topology(topology)
            self.require_new_manual_outputs_off(zones, manual)
            by_id = {row["id"]: row for row in data["tanks"]}
            previous = {tank["id"]: tank for zone in self.zones for tank in zone["tanks"]}
            rows = []
            for zone in topology["zones"]:
                for tank in zone["tanks"]:
                    old = by_id.get(tank["id"])
                    anchor = self._anchor(tank)
                    rows.append({**old, "anchor": anchor} if old and tank["id"] in previous
                                and old["anchor"] == self._anchor(previous[tank["id"]]) else {
                        "id": tank["id"], "anchor": anchor, **self._legacy_policy(tank),
                    })
            zone_image = {}
            for zone in topology["zones"]:
                stored = next((z for z in data.get("zones", []) if z["id"] == zone["id"]), None)
                zone_image[zone["id"]] = {"id": zone["id"], **_zone_pairs(stored or {})}
            zones, tanks = _validate({"zones": list(zone_image.values()), "tanks": rows}, stored=True)
            candidate = {**data, "generation": uuid4().hex, "topology": topology,
                        "zones": list(zones.values()), "tanks": list(tanks.values())}
            del candidate["integrity"]
            candidate["integrity"] = _digest(candidate)
            isolate()
            self._freeze_topology()
            await self._async_commit_topology(candidate)
        # Core's unload drains this same gate. Never await native reload inside it.
        if not await self.hass.config_entries.async_reload(self.entry.entry_id):
            raise SettingsError("readback_required")
        owner = getattr(self.entry, "runtime_data", None)
        if owner is None or owner.settings is self or owner.settings.data != candidate:
            raise SettingsError("readback_required")

    async def _async_commit_topology(self, candidate):
        """One Store write and verify path for native and ordinary topology edits."""
        try:
            await self.store.async_save(candidate)
            observed = await self._async_read_file()
        except Exception as err:
            self._freeze_topology()
            raise SettingsError("readback_required") from err
        if observed != candidate:
            if observed != self.data:
                self._freeze_topology()
            raise SettingsError("readback_required")

    async def _async_use_topology(self, candidate):
        owner = self.entry.runtime_data
        self.topology = candidate["topology"]
        owner.zones = self.zones
        await self.async_use(candidate)

    async def _async_commit_hot_topology(self, data, candidate):
        try:
            await self._async_commit_topology(candidate)
        except SettingsError:
            if self.topology_busy:
                self.indeterminate_topology = (data, candidate)
            raise
        try:
            self.require_live()
            await self._async_use_topology(candidate)
        except Exception as err:
            self.indeterminate_topology = (data, candidate)
            self._freeze_topology()
            raise SettingsError("readback_required") from err

    async def _async_reconcile_topology(self, authorize):
        """A fresh Get may prove either prior or exact admitted bytes; never write."""
        previous, candidate = self.indeterminate_topology
        try:
            observed = await self._async_read_file()
        except SettingsError as err:
            raise SettingsError("topology_recovery_required") from err
        await authorize()
        self.require_live(reconcile=True)
        if observed == candidate:
            try:
                await self._async_use_topology(candidate)
            except Exception as err:
                raise SettingsError("topology_recovery_required") from err
        elif observed != previous or self.data != previous:
            raise SettingsError("topology_recovery_required")
        self.require_live(reconcile=True)
        self.indeterminate_topology = None
        self.topology_busy = False
        self._publish_roles()
        await authorize()
        self.require_live()

    async def async_use(self, data):
        if self.data != data:
            self.data = data
            self._pending_projection = True
        if self._pending_projection:
            from .sensor import async_reconcile_settings

            await async_reconcile_settings(self.hass, self.entry, self)
            self._pending_projection = False

    async def async_request(self, authorize, msg):
        """Complete admitted storage under the gate even if its client leaves."""
        async with self.lock:
            await authorize()
            topology_get = msg["type"].endswith("/topology_get")
            if topology_get and self.indeterminate_topology is not None:
                from . import card_topology

                self.require_live(reconcile=True)
                await self._async_reconcile_topology(authorize)
                return card_topology.view(self)
            self.require_live()
            data = await self.async_read()
            await authorize()
            self.require_live()
            await self.async_use(data)
            await authorize()
            self.require_live()
            topology = topology_get or msg["type"].endswith("/topology_save")
            if topology:
                from . import card_topology

                if self.topology is None:
                    # A zone entry projects its subentry inventory read-only;
                    # inventory edits stay on the native subentry surface.
                    if not (is_zone_entry(self.entry) and topology_get):
                        raise SettingsError("topology_not_enrolled")
                    return card_topology.view(self)
            if "changes" not in msg:
                return card_topology.view(self) if topology else self.view()
            revision, source = self.tokens()
            if revision != msg["if_revision"]:
                raise SettingsError("stale_revision")
            if source != msg["if_source_snapshot"]:
                raise SettingsError("stale_source")
            if topology:
                zones = self._validate_owned_edit(card_topology.build(self, msg))
                self._protect_automatic_topology(zones)
                next_source = self.source_snapshot(zones["zones"])
                candidate = self.candidate(msg["changes"], zones)
                await self._async_commit_hot_topology(data, candidate)
                await authorize()
                self.require_live()
                if self.tokens()[1] != next_source:
                    raise SettingsError("readback_required")
                return card_topology.view(self)
            if is_zone_entry(self.entry):
                return await self._async_commit_zone_card_changes(msg["changes"])
            candidate = self.candidate(msg["changes"])
            try:
                await self.store.async_save(candidate)
                observed = await self.async_read()
                if observed != candidate:
                    raise SettingsError("readback_required")
                self.require_live()
                await self.async_use(observed)
            except Exception as err:
                raise SettingsError("readback_required") from err
            await authorize()
            self.require_live()
            if self.tokens()[1] != source:
                raise SettingsError("readback_required")
            return self.view()
