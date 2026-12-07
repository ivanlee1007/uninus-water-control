"""Shared navigation for the categorized Options menu.

The init menu offers categories only, and HA validates ``next_step_id``
against the current menu's options. Every operation must therefore be
entered through its category step before the operation itself.
"""

from homeassistant.data_entry_flow import FlowResultType

CATEGORY_OF = {
    "add_zone": "manage_inventory",
    "edit_zone": "manage_inventory",
    "remove_zone": "manage_inventory",
    "add_tank": "manage_inventory",
    "edit_tank": "manage_inventory",
    "remove_tank": "manage_inventory",
    "zone_parameters": "parameters",
    "tank_parameters": "parameters",
    "tank_auto_policy": "automation",
    "auto_refill_cutoff": "automation",
    "topology_status": "migration",
    "enroll_topology": "migration",
}


async def category(manager, menu, operation):
    """Configure an init MENU result into the category offering ``operation``."""
    name = CATEGORY_OF[operation]
    assert name in menu["menu_options"], (operation, menu["menu_options"])
    child = await manager.async_configure(menu["flow_id"], {"next_step_id": name})
    assert child["type"] is FlowResultType.MENU, child
    assert operation in child["menu_options"], (operation, child)
    return child