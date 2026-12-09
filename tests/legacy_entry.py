"""Build legacy-model entries directly, mirroring the retired merged config flow.

The native config flow now creates zone entries (zone＝entry, tank＝subentry
refactor, v0.17.0 line). Legacy production paths keep their coverage by
constructing the exact entry image the old merged flow used to produce:
one entry whose data carries the full zone/tank inventory.

The integration imports are deliberately lazy: cold-core subprocess workers
execute these test modules with only ``tests/`` on ``sys.path``, so a module
level ``custom_components`` import would break them.
"""

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.helpers import entity_registry as er

DOMAIN = "uninus_water_control"


async def add_legacy_entry(hass, **fields):
    """Create and set up one legacy farm entry (zones live in entry data)."""
    from custom_components.uninus_water_control.inventory import TITLE, new_zone
    from custom_components.uninus_water_control.topology_lifecycle import VERSION as TOPOLOGY_VERSION

    zones = [new_zone(er.async_get(hass), fields)]
    entry = ConfigEntry(
        domain=DOMAIN,
        title=TITLE,
        source="user",
        version=TOPOLOGY_VERSION,
        minor_version=1,
        discovery_keys={},
        subentries_data=[],
        unique_id=DOMAIN,
        data={"zones": zones},
        options={},
    )
    await hass.config_entries.async_add(entry)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED, entry.state
    return entry