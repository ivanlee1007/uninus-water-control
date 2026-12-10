"""Generated names and user Registry overrides on real isolated Core entities."""

from importlib import import_module
from pathlib import Path
from unittest.mock import patch

from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er

import test_dashboard_projection as projection
import test_native_manual_lifecycle as lifecycle
import test_zone_aggregates as aggregates
import legacy_entry
from custom_components.uninus_water_control.inventory import DOMAIN
from unittest import IsolatedAsyncioTestCase


class TestAuditEntityNames(projection.DashboardProjectionTest):
    # Reuse only the source-relative isolated-Core harness, not its test methods.
    test_native_inventory_projects_only_layout_metadata_even_when_level_unavailable = None
    test_native_http_serves_only_the_dashboard_module_without_caching = None

    async def setup_level(self):
        hass = await self.start_core()
        registry = er.async_get(hass)
        source = registry.async_get_or_create('sensor', 'audit_probe', 'depth')
        hass.states.async_set(source.entity_id, '125', {'unit_of_measurement': 'cm'})
        # Legacy-model entry built directly; the native flow creates zone entries.
        entry = await legacy_entry.add_legacy_entry(
            hass, zone_name='Old zone', tank_name='Old tank', level_sensor=source.entity_id)
        module = import_module('custom_components.uninus_water_control.sensor')
        self.assertEqual(Path(module.__file__).resolve(), self.integration / 'sensor.py')
        zone = entry.data['zones'][0]
        tank = zone['tanks'][0]
        entity_id = registry.async_get_entity_id('sensor', projection.DOMAIN, tank['id'])
        entity = entry.runtime_data.settings.platforms['sensor'].entities[entity_id]
        return hass, registry, entry, entity, zone, tank

    async def test_native_level_rename_updates_generated_and_registry_names_not_custom_name(self):
        hass, registry, entry, entity, zone, tank = await self.setup_level()
        entity_id = entity.entity_id
        identity = registry.async_get(entity_id).id
        for index, custom_name in enumerate((None, 'User-owned title')):
            if custom_name:
                registry.async_update_entity(entity_id, name=custom_name)
                await hass.async_block_till_done()
            next_zone = dict(zone, name=f'New zone {index}')
            next_tank = dict(tank, name=f'New tank {index}')
            entity.async_apply_topology(next_zone, next_tank, 0, 0)
            await hass.async_block_till_done()
            state = hass.states.get(entity_id)
            row = registry.async_get(entity_id)
            generated = f'New tank {index} water level'
            device = dr.async_get(hass).async_get(row.device_id)
            self.assertEqual(state.attributes['uninus_water_dashboard']['tank']['name'], next_tank['name'])
            self.assertEqual(state.attributes['friendly_name'], custom_name or f'{device.name} {generated}')
            self.assertEqual(row.original_name, generated)
            self.assertEqual(row.name, custom_name)
            self.assertEqual(row.id, identity)
            self.assertEqual(entity.translation_placeholders, {'zone': next_zone['name'], 'tank': next_tank['name']})
            print('NATIVE_NAME', {'entity': entity_id, 'friendly_name': state.attributes['friendly_name'],
                                  'original_name': row.original_name, 'name': row.name})

    async def test_native_preview_names_follow_topology_without_resetting_observation(self):
        from water_settings_ws import compare, settings_client

        hass, registry, entry, _, zone, tank = await self.setup_level()
        request, _ = await settings_client(hass, entry)
        base = await request('get')
        self.assertTrue(base['success'], base)
        saved = await request('save', **compare(base['result']), changes={
            'zones': [{'id': zone['id'], 'refill': [1.0, 2.0], 'alarm': [1.0, 30]}],
            'tanks': [{'id': tank['id'], 'scale_max_m': 3}],
        })
        self.assertTrue(saved['success'], saved)
        await hass.async_block_till_done()
        settings = entry.runtime_data.settings
        sensor = import_module('custom_components.uninus_water_control.sensor')
        rows = {row.unique_id: row for row in er.async_entries_for_config_entry(registry, entry.entry_id)}
        ids = [f"{tank['id']}_refill_preview", f"{tank['id']}_low_level_alarm"]
        before = {ident: rows[ident].id for ident in ids}
        for index, custom in enumerate((None, 'User preview title')):
            if custom:
                for ident in ids:
                    registry.async_update_entity(rows[ident].entity_id, name=custom)
                await hass.async_block_till_done()
            renamed = dict(zone, name=f'Renamed zone {index}', tanks=[dict(tank, name=f'Renamed tank {index}')])
            # Inject only the topology input at the inventory seam. EntityPlatform,
            # translations, registry/state writes and policy reconciliation are real Core.
            with patch.object(sensor, 'inventory', return_value=[renamed]):
                await sensor.async_reconcile_settings(hass, entry, settings)
            await hass.async_block_till_done()
            for ident, suffix in zip(ids, ['refill threshold preview', 'low-level alarm preview']):
                row = registry.async_get(rows[ident].entity_id)
                state = hass.states.get(row.entity_id)
                generated = f'Renamed tank {index} {suffix}'
                device = dr.async_get(hass).async_get(row.device_id)
                self.assertEqual(state.attributes['friendly_name'], custom or f'{device.name} {generated}')
                self.assertEqual(row.original_name, generated)
                self.assertEqual(row.name, custom)
                self.assertEqual(row.id, before[ident])
                self.assertEqual(state.state, 'between_thresholds' if suffix == 'refill threshold preview' else 'off')
                print('PREVIEW_NAME', {'entity': row.entity_id, 'friendly_name': state.attributes['friendly_name'],
                                       'original_name': row.original_name, 'name': row.name})


class TestAuditManualNames(IsolatedAsyncioTestCase):
    asyncSetUp = lifecycle.NativeManualLifecycleTest.asyncSetUp
    boot_core = lifecycle.NativeManualLifecycleTest.boot_core
    seed_feedback = lifecycle.NativeManualLifecycleTest.seed_feedback
    handle_switch = lifecycle.NativeManualLifecycleTest.handle_switch
    status = lifecycle.NativeManualLifecycleTest.status

    async def test_commissioned_names_update_in_place_without_device_calls(self):
        sensor = import_module('custom_components.uninus_water_control.sensor')
        self.assertEqual(Path(sensor.__file__).resolve(), lifecycle.SOURCE / 'sensor.py')
        owner = self.entry.runtime_data
        initial_roles = dict(owner.roles)
        rows = [row for row in er.async_entries_for_config_entry(self.registry, self.entry.entry_id)
                if row.unique_id.endswith(('_refill_status', '_refill_start', '_refill_stop', '_refill_reset'))]
        self.assertEqual(len(rows), 4)
        suffix = {'status': 'refill status', 'start': 'start refill', 'stop': 'stop refill', 'reset': 'reset refill fault'}
        for index, custom in enumerate((None, 'User manual title')):
            if custom:
                for row in rows:
                    self.registry.async_update_entity(row.entity_id, name=custom)
                await self.hass.async_block_till_done()
            owner.zones = [{**zone, 'name': f'Changed zone {index}', 'tanks': [
                {**tank, 'name': f'Changed tank {index}'} for tank in zone['tanks']
            ]} for zone in owner.zones]
            await sensor.async_reconcile_settings(self.hass, self.entry, owner.settings)
            await self.hass.async_block_till_done()
            for initial in rows:
                row = self.registry.async_get(initial.entity_id)
                state = self.hass.states.get(row.entity_id)
                action = row.unique_id.rsplit('_', 1)[1]
                generated = f'Changed tank {index} {suffix[action]}'
                device = dr.async_get(self.hass).async_get(row.device_id)
                self.assertEqual(state.attributes['friendly_name'], custom or f'{device.name} {generated}')
                self.assertEqual(row.original_name, generated)
                self.assertEqual(row.name, custom)
                self.assertEqual(row.id, initial.id)
                print('MANUAL_NAME', {'entity': row.entity_id, 'friendly_name': state.attributes['friendly_name'],
                                      'original_name': row.original_name, 'name': row.name})
            self.assertEqual(owner.roles, initial_roles)
            self.assertEqual(self.effects, [])


class TestAuditZoneDeviceNames(aggregates.ZoneAggregateTest):
    # Reuse only the zone harness; the aggregate assertions live in their file.
    test_aggregates_exist_on_zone_device_without_subentry = None
    test_counts_follow_source_and_output_states = None
    test_tank_count_follows_subentry_additions = None
    test_alarm_count_and_summary_follow_level_alarms = None
    test_legacy_entry_gets_no_aggregates = None

    async def test_zone_device_names_drop_the_tank_prefix(self):
        entry = await self.setup_zone()
        depth = self.register_depth("zone-names", object_id="zone_names")
        self.set_depth(depth.entity_id, "1.2", "m")
        tank_id, _out = self.add_tank_with_output(
            entry, aggregates.ULID_A, "Tank A", depth.entity_id, "zone_names_out")
        await self.settle()
        registry = er.async_get(self.hass)
        # The tank level and the manual status live on the tank device — the
        # device name already carries the tank, so generated names must not
        # repeat it (the legacy zone-device names keep their {tank} prefix).
        level_id = registry.async_get_entity_id("sensor", DOMAIN, tank_id)
        self.assertIsNotNone(level_id)
        state = self.hass.states.get(level_id)
        self.assertEqual(state.attributes["friendly_name"], "Tank A water level")
        self.assertEqual(registry.async_get(level_id).original_name, "water level")
        # ManualStatus naming follows the same selection; its roles only exist
        # once saved manual bindings enroll them, which this harness does not.

    async def test_zone_projection_names_drop_the_tank_prefix(self):
        entry = await self.setup_zone()
        depth = self.register_depth("zone-names2", object_id="zone_names2")
        self.set_depth(depth.entity_id, "1.2", "m")
        tank_id, _out = self.add_tank_with_output(
            entry, aggregates.ULID_A, "Tank A", depth.entity_id, "zone_names2_out")
        await self.settle()
        manager = self.hass.config_entries.options
        menu = await manager.async_init(entry.entry_id)
        form = await manager.async_configure(menu["flow_id"], {"next_step_id": "zone_parameters"})
        saved = await manager.async_configure(form["flow_id"], {
            "refill_enabled": True, "refill_lower_m": 0.5, "refill_upper_m": 1.5,
            "refill_delay_seconds": 0, "alarm_lower_m": 1.0, "low_alarm_enabled": True})
        self.assertEqual(saved["type"], FlowResultType.CREATE_ENTRY, saved)
        await self.settle()
        registry = er.async_get(self.hass)
        for domain, unique, want in (
                ("sensor", f"{tank_id}_refill_preview", "Tank A refill threshold preview"),
                ("binary_sensor", f"{tank_id}_low_level_alarm", "Tank A low-level alarm preview")):
            entity_id = registry.async_get_entity_id(domain, DOMAIN, unique)
            self.assertIsNotNone(entity_id, unique)
            self.assertEqual(
                self.hass.states.get(entity_id).attributes["friendly_name"], want)
