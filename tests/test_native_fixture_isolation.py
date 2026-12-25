"""Fixture namespace isolation must not alter product semantics."""
from importlib import import_module
from unittest import IsolatedAsyncioTestCase

from homeassistant.config_entries import HANDLERS

import test_dashboard_projection as projection


class TestNativeFixtureIsolation(IsolatedAsyncioTestCase):
    async def test_projection_fixture_restores_registered_flow_handler(self):
        prefix = f'custom_components.{projection.DOMAIN}'
        original_module = import_module(f'{prefix}.config_flow')
        original = HANDLERS[projection.DOMAIN]
        fixture = projection.DashboardProjectionTest()
        # This nested fixture only has synchronous cleanups; initialize its
        # native unittest runner so doCleanups actually executes those callbacks.
        fixture._setupAsyncioRunner()
        try:
            await fixture.asyncSetUp()
            temporary = import_module(f'{prefix}.config_flow')
            self.assertIsNot(temporary, original_module)
            self.assertIsNot(HANDLERS[projection.DOMAIN], original)
        finally:
            self.assertTrue(fixture.doCleanups())
            fixture._tearDownAsyncioRunner()
        self.assertIs(import_module(f'{prefix}.config_flow'), original_module)
        self.assertIs(HANDLERS[projection.DOMAIN], original)