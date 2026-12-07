"""Exercise the actual bundled Home Assistant frontend on disposable localhost only.

Run with the repo's Python 3.13 test environment after installing Playwright and
HA's matching frontend; set WATER_CHROMIUM_EXECUTABLE for a local Chromium fork.
This fixture has no connection to any existing HA host or browser profile.
"""

from __future__ import annotations

import argparse
import asyncio
from copy import deepcopy
import importlib.metadata
import json
import logging
from math import ceil
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

# HA's bootstrap imports LiteLLM indirectly; skip its optional remote price map.
os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

from homeassistant import bootstrap, loader
from homeassistant.auth.const import GROUP_ID_ADMIN
from homeassistant.components.recorder import get_instance as get_recorder
from homeassistant.components.recorder.tasks import SynchronizeTask
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_CALL_SERVICE
from homeassistant.core import HomeAssistant, ServiceRegistry, callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from playwright.async_api import async_playwright, expect

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tests'))
import options_menu

ROOT = Path(__file__).resolve().parents[1]
DOMAIN = "uninus_water_control"
TITLE = "水量總覽驗證"
CARD_TAG = "uninus-water-dashboard"
EDITOR_TAG = f"{CARD_TAG}-editor"
URL_PATH = "/uninus_water_control/dashboard.js"
MANUAL = "uninus_water_manual"
PREVIEW = "uninus_water_thresholds"
OUTPUTS = {role: f"switch.browser_{role}" for role in ("refill", "alarm")}


class SyntheticOutputs:
    """Registry-bound outputs, deliberately separate service receipt and HA feedback."""

    def __init__(self, hass):
        self.hass = hass
        self.calls = asyncio.Queue()
        self.alarm_on = asyncio.Event()
        registry = er.async_get(hass)
        for role, entity_id in OUTPUTS.items():
            row = registry.async_get_or_create(
                "switch", "browser_probe", role, suggested_object_id=f"browser_{role}"
            )
            assert row.entity_id == entity_id
            hass.states.async_set(entity_id, "off")
        for index in (1, 3):
            row = registry.async_get_or_create(
                "sensor", "browser_probe", f"depth_{index}", suggested_object_id=f"test_depth_{index}"
            )
            assert row.entity_id == f"sensor.test_depth_{index}"
        for service in ("turn_on", "turn_off"):
            hass.services.async_register("switch", service, self.handle)

    async def handle(self, call):
        entity_id = call.data["entity_id"]
        assert entity_id in OUTPUTS.values()
        state = "on" if call.service == "turn_on" else "off"
        self.calls.put_nowait((entity_id, state))
        if entity_id == OUTPUTS["alarm"] and state == "on":
            await self.alarm_on.wait()
        self.hass.states.async_set(entity_id, state)

    async def expect(self, role, state):
        assert await asyncio.wait_for(self.calls.get(), 4) == (OUTPUTS[role], state)


async def native_commission(hass, entry):
    """Drive real HA Options FlowManager and verify persisted native setup."""
    manager = hass.config_entries.options
    menu = await manager.async_init(entry.entry_id)
    category = await options_menu.category(manager, menu, "edit_tank")
    select = await manager.async_configure(category["flow_id"], {"next_step_id": "edit_tank"})
    tank = entry.options.get("zones", entry.data["zones"])[0]["tanks"][0]
    form = await manager.async_configure(select["flow_id"], {"tank_id": tank["id"]})
    result = await manager.async_configure(form["flow_id"], {
        "tank_name": "一號水桶", "level_sensor": "sensor.test_depth_1",
        "refill_switch": OUTPUTS["refill"], "alarm_switch": OUTPUTS["alarm"],
        "commission_alarm": True, "confirm_alarm_cutoff": True, "confirm_device_cutoff": True,
    })
    assert result["type"] == FlowResultType.CREATE_ENTRY, result
    await hass.async_block_till_done()
    assert entry.state == ConfigEntryState.LOADED
    from custom_components.uninus_water_control.inventory import registry_identity

    registry = er.async_get(hass)
    assert entry.options["manual"] == {
        "tank_id": tank["id"],
        **{
            role: {"output": registry.async_get(entity_id).id,
                   "source": registry.async_get("sensor.test_depth_1").id if role == "refill" else None,
                   "cutoff_confirmed": True, "max_runtime_seconds": 60,
                   "output_identity": registry_identity(registry.async_get(entity_id))}
            for role, entity_id in OUTPUTS.items()
        },
    }
    native = {}
    for state in hass.states.async_all():
        identity = state.attributes.get(MANUAL)
        if not identity:
            continue
        assert identity["version"] == 1 and identity["tank_id"] == tank["id"], identity
        key = identity["role"], identity["action"]
        assert key not in native
        native[key] = state.entity_id
    assert set(native) == {(role, action) for role in OUTPUTS for action in ("status", "start", "stop", "reset")}
    return tank["id"], native


def loopback_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def stage_fixture(root: Path) -> None:
    shutil.copytree(ROOT / "custom_components" / DOMAIN, root / "custom_components" / DOMAIN,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    storage = root / ".storage"
    storage.mkdir()
    # Only skip unrelated onboarding steps in this fresh fixture. Auth and all
    # Lovelace writes below use the actual registered HA frontend/WS path.
    (storage / "onboarding").write_text(json.dumps({
        "version": 4, "minor_version": 1, "key": "onboarding",
        "data": {"done": ["user", "core_config", "integration", "analytics"]},
    }), encoding="utf-8")


async def native_entry(hass, *, bind_synthetic_outputs=False):
    setup = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(setup["flow_id"], {
        "zone_name": "育苗區", "tank_name": "一號水桶", "level_sensor": "sensor.test_depth_1",
        **({f"{role}_switch": entity for role, entity in OUTPUTS.items()} if bind_synthetic_outputs else {}),
    })
    assert result["type"] == FlowResultType.CREATE_ENTRY, result
    await hass.async_block_till_done()
    entry = result["result"]
    assert entry.state == ConfigEntryState.LOADED, entry.state
    return entry


async def native_add_tank(hass, entry, number: int, alarm=None) -> None:
    menu = await hass.config_entries.options.async_init(entry.entry_id)
    category = await options_menu.category(hass.config_entries.options, menu, "add_tank")
    select = await hass.config_entries.options.async_configure(category["flow_id"], {"next_step_id": "add_tank"})
    zone = next(iter(entry.options.get("zones", entry.data["zones"])))
    form = await hass.config_entries.options.async_configure(select["flow_id"], {"zone_id": zone["id"]})
    result = await hass.config_entries.options.async_configure(form["flow_id"], {
        "tank_name": f"第 {number} 桶", "level_sensor": f"sensor.test_depth_{number}",
        **({"alarm_switch": alarm} if alarm else {}),
    })
    assert result["type"] == FlowResultType.CREATE_ENTRY, result
    await hass.async_block_till_done()


REFERENCE_LEVELS = ("1.23", "0.37", "1.67", "0.88", "1.13", "1.41", "0.63", "1.30")


async def seed_reference_layout(hass, entry):
    """Only the disposable synthetic inventory is shaped like the reference."""
    from custom_components.uninus_water_control.inventory import DISPLAY_SCALES, new_tank, new_zone

    options = deepcopy(dict(entry.options))
    first = options["zones"][0]
    first["name"] = "東區"
    del first["tanks"][4:]
    registry = er.async_get(hass)
    second = new_zone(registry, {"zone_name": "西區", "tank_name": "西 1 桶", "level_sensor": "sensor.test_depth_7"})
    second["tanks"].extend(new_tank(registry, {"tank_name": f"西 {i - 6} 桶", "level_sensor": f"sensor.test_depth_{i}"})
                           for i in (8, 9, 10))
    options["zones"].append(second)
    scales = {}
    for zone_label, zone, source_start, samples in (("東", first, 1, REFERENCE_LEVELS[:4]),
                                                      ("西", second, 7, REFERENCE_LEVELS[4:])):
        for index, (tank, sample) in enumerate(zip(zone["tanks"], samples, strict=True)):
            tank["name"] = f"{zone_label} {index + 1} 桶"
            scales[tank["id"]] = 2.5  # Explicit display scale for this fixture only.
            tank["thresholds"] = {"refill_lower_m": 0.5, "refill_upper_m": 1.5,
                                  "alarm_lower_m": 0.4, "alarm_delay_seconds": 1}
            hass.states.async_set(f"sensor.test_depth_{source_start + index}", sample, {"unit_of_measurement": "m"})
    commissioned, east3 = first["tanks"][0], first["tanks"][2]
    source = registry.async_get("sensor.test_depth_3")
    assert source is not None
    for role in OUTPUTS:
        for suffix in ("switch", "switch_registry_id"):
            key = f"{role}_{suffix}"
            if key in commissioned:
                east3[key] = commissioned.pop(key)
    east3["level_sensor_registry_id"] = source.id
    options["manual"]["tank_id"] = east3["id"]
    options["manual"]["refill"]["source"] = source.id
    original_manual = deepcopy(options["manual"])
    assert hass.config_entries.async_update_entry(entry, options=options, data={**entry.data, DISPLAY_SCALES: scales})
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state == ConfigEntryState.LOADED and entry.options["manual"] == original_manual
    levels = [hass.states.get(registry.async_get_entity_id("sensor", DOMAIN, tank["id"]))
              for zone in options["zones"] for tank in zone["tanks"]]
    assert [float(state.state) for state in levels] == [float(value) for value in REFERENCE_LEVELS], levels


SETTINGS_CALL = "msg => document.querySelector('home-assistant').hass.callWS(msg)"


async def read_settings(page, entry):
    return await page.evaluate(SETTINGS_CALL, {"type": f"{DOMAIN}/config_get", "version": 1, "entry_id": entry.entry_id})


async def publish_settings(page, current, changes):
    return await page.evaluate(SETTINGS_CALL, {
        "type": f"{DOMAIN}/config_save", "version": 1, "entry_id": current["entry_id"],
        "if_revision": current["revision"], "if_source_snapshot": current["source_snapshot"], "changes": changes,
    })


async def verify_browser_scale(options, base_url, shell, entry):
    """Exercise the private RPC over native browser auth, not a mock UI."""
    await native_login(options, base_url)
    current = await read_settings(options, entry)
    target = current["zones"][0]["tanks"][0]
    assert target["scale_max_m"] is None
    prior_options, owner = entry.options, entry.runtime_data
    result = await publish_settings(options, current, {"tanks": [{"id": target["id"], "scale_max_m": 2.5}]})
    assert result["revision"] != current["revision"]
    await expect(shell.get_by_role("meter", name="水位量程：0–2.5 m")).to_have_attribute("aria-valuemax", "2.5")
    await native_login(options, base_url)
    assert await read_settings(options, entry) == result
    assert entry.options is prior_options and entry.runtime_data is owner
    assert not await options.evaluate("window.waterTestUncaught")
    await options.close()
    print("PASS: native browser-authenticated scale settings RPC, fresh readback and live measured meter")


async def native_login(page, url: str) -> None:
    await page.goto(url, wait_until="domcontentloaded")
    await page.wait_for_function(
        "() => !!document.querySelector('home-assistant')?.hass?.user?.is_admin",
        timeout=12000,
    )


async def verify_manual(page, shell, hass, entry, outputs, calls, screenshot_dir):
    await expect(shell.get_by_role("button", name="開始", exact=True).first).to_be_disabled()
    tank_id, native = await native_commission(hass, entry)
    tank = shell.locator(f'.tank[data-tank-id="{tank_id}"]')
    refill = tank.locator('[data-manual-role="refill"]')
    dialog = shell.get_by_role("dialog")
    await expect(tank.get_by_role("button", name="開始", exact=True)).to_be_enabled()
    other = shell.locator(f'.tank[data-tank-id]:not([data-tank-id="{tank_id}"])')
    for button in await other.get_by_role("button", name="開始", exact=True).all():
        await expect(button).to_be_disabled()
    for width in (260, 380, 740):
        await shell.evaluate("(el, w) => { el.style.width = `${w}px`; }", width)
        assert await tank.evaluate("""el => {
            const {left, right} = el.getBoundingClientRect();
            return [...el.querySelectorAll('.action-slot, .action-slot button:not([hidden])')].every(node => {
                const r = node.getBoundingClientRect();
                return r.width > 0 && r.left >= left && r.right <= right && node.scrollWidth <= node.clientWidth + 1;
            });
        }"""), width
        if screenshot_dir is not None and width == 380:
            await shell.screenshot(path=screenshot_dir / "native-manual-idle-380.png")
    assert not calls and outputs.calls.empty()

    async def start(panel):
        button = panel.locator('[data-action="start"]')
        assert await panel.locator("button").count() == 2
        await expect(button.locator('svg path')).to_have_attribute('d', 'm8 5 11 7-11 7Z')
        await button.click()
        await expect(dialog).to_have_count(0)

    toggle = tank.locator('.diagnostics-toggle')

    async def feedback(role, actual):
        label = {"refill": "補水輸出", "alarm": "告警輸出"}[role]
        if await toggle.get_attribute('aria-expanded') != 'true':
            await toggle.click()
        await expect(tank.locator('.diagnostics').get_by_text(
            f"{label}：{'開' if actual == 'on' else '關'}", exact=True)).to_be_visible()
        assert hass.states.get(OUTPUTS[role]).state == actual
        status = hass.states.get(native[(role, "status")]).attributes[MANUAL]
        assert status["actual"] == actual, status
        return status

    await start(refill)
    await outputs.expect("refill", "on")
    await expect(tank.get_by_text("補水中", exact=True)).to_be_visible()
    assert (await feedback("refill", "on"))["requested"] == "on"
    await feedback("alarm", "off")
    if screenshot_dir is not None:
        await shell.screenshot(path=screenshot_dir / "native-manual-running-740.png")
    await refill.get_by_role("button", name="停止", exact=True).click()
    await outputs.expect("refill", "off")
    await expect(tank.get_by_text("待命", exact=True)).to_be_visible()
    assert (await feedback("refill", "off"))["requested"] == "off"

    reset = tank.locator('.manual-status-row').get_by_role("button", name="解除故障鎖定", exact=True)
    await expect(reset).to_have_count(0)
    hass.states.async_set(OUTPUTS["refill"], "on")  # Simulate unrequested feedback, not a browser command.
    await outputs.expect("refill", "off")
    await expect(refill.get_by_text("故障：非預期開啟", exact=True)).to_be_visible()
    await feedback("refill", "off")
    await expect(refill.get_by_role("button", name="停止", exact=True)).to_be_enabled()
    if await toggle.get_attribute('aria-expanded') != 'true':
        await toggle.click()
    await expect(reset).to_be_enabled()
    assert await reset.evaluate("el => el.previousElementSibling.textContent === '狀態：故障'")
    await reset.focus()
    await reset.click()
    await expect(tank.get_by_text("待命", exact=True)).to_be_visible()
    assert hass.states.get(native[("refill", "status")]).attributes[MANUAL]["fault"] is None
    await expect(tank.locator(".level")).to_be_focused()
    await expect(reset).to_have_count(0)

    alarm = tank.locator('[data-control-details="alarm"]')
    alarm_row = alarm.locator('.manual-status-row')
    alarm_reset = alarm_row.get_by_role('button', name='清除警報故障', exact=True)
    await expect(alarm_reset).to_have_count(0)
    hass.states.async_set(OUTPUTS['alarm'], 'on')  # Unrequested synthetic feedback.
    await outputs.expect('alarm', 'off')  # The runtime's independent safety stop.
    await expect(alarm_row.get_by_text('狀態：故障', exact=True)).to_be_visible()
    assert (await feedback('alarm', 'off'))['fault'] == 'unexpected_on'
    await expect(alarm_reset).to_be_visible()
    await expect(alarm_reset).to_be_enabled()
    assert await alarm_reset.evaluate("el => el.previousElementSibling.textContent === '狀態：故障'")
    await expect(alarm.get_by_role('button')).to_have_count(1)
    await expect(other.get_by_role('button', name='清除警報故障', exact=True)).to_have_count(0)
    await alarm_reset.click()
    await expect(alarm_row.get_by_text('狀態：待命', exact=True)).to_be_visible()
    status = hass.states.get(native[('alarm', 'status')]).attributes[MANUAL]
    assert status['fault'] is None and status['requested'] == status['actual'] == 'off', status
    await expect(alarm_reset).to_have_count(0)
    await expect(toggle).to_be_focused()

    await toggle.click()  # Leave diagnostics in their original collapsed state for the preview scenario.
    assert outputs.calls.empty()
    assert [(m.get("domain"), m.get("service"), m.get("target"), m.get("service_data")) for m in calls] == [
        ("button", "press", {"entity_id": native[(role, action)]}, {})
        for role, action in (("refill", "start"), ("refill", "stop"), ("refill", "reset"), ("alarm", "reset"))
    ], calls
    print("PASS: native Options commissioning readback; bundled HA refill Start/Stop/Reset and contextual alarm Reset; exact button.press targets; independent synthetic feedback; no alarm Start/Stop; other tank controls visibly disabled")


async def verify_threshold_previews(page, options, shell, hass, entry, outputs, calls, base_url, screenshot_dir):
    """Use authenticated browser settings RPC; previews only open native More info."""
    expected_settings = {"refill": [1.25, 1.85], "alarm": [1.2, 4]}
    zone = entry.options["zones"][0]
    tank_id = zone["tanks"][0]["id"]
    options_before, owner = entry.options, entry.runtime_data
    tank = shell.locator(f'.tank[data-tank-id="{tank_id}"]')
    refill = tank.locator('[data-preview-kind="refill_preview"]')
    alarm = tank.locator('[data-preview-kind="low_level_alarm"]')
    await expect(shell.locator("[data-preview-kind]")).to_have_count(0)
    core_calls = []

    original_call = ServiceRegistry.async_call

    async def record_service(registry, domain, service, *args, **kwargs):
        # Observe attempts before schema and lookup so even an absent notifier counts.
        if registry is hass.services and domain.lower() in {"switch", "notify", "persistent_notification"}:
            core_calls.append((domain, service))
        return await original_call(registry, domain, service, *args, **kwargs)

    observer = patch.object(ServiceRegistry, "async_call", record_service)
    browser_call_count = len(calls)

    source = "sensor.test_depth_1"

    async def refill_state(value, label):
        await expect(refill).to_have_text(label)
        assert hass.states.get(native["refill_preview"]).state == value

    async def assert_preview_labels_fit():
        for tile in (refill, alarm):
            bounds = await tile.evaluate("el => [el.textContent, el.clientWidth, el.scrollWidth]")
            assert 0 < bounds[1] and bounds[2] <= bounds[1] + 1, bounds

    async def alarm_state(value, label):
        await expect(alarm).to_have_text(label)
        assert hass.states.get(native["low_level_alarm"]).state == value
        await expect(tank.locator('.diagnostics').get_by_text("告警輸出：關", exact=True)).to_be_visible()
        assert hass.states.get(OUTPUTS["alarm"]).state == "off"

    observer.start()
    try:
        await native_login(options, base_url)
        original = await read_settings(options, entry)
        assert all(original["zones"][0][kind] is None for kind in expected_settings)
        # The preceding scale check configured the primary tank; calibrate its peers
        # in the same admitted transaction as the new zone refill band.
        saved = await publish_settings(options, original, {
            "zones": [{"id": zone["id"], **expected_settings}],
            "tanks": [{"id": peer["id"], "scale_max_m": 2.5} for peer in original["zones"][0]["tanks"]
                      if peer["scale_max_m"] is None],
        })
        assert saved["revision"] != original["revision"]
        assert entry.state == ConfigEntryState.LOADED
        assert entry.options is options_before and entry.runtime_data is owner
        assert all(saved["zones"][0][kind] == pair for kind, pair in expected_settings.items())
        native = {}
        for kind, domain in (("refill_preview", "sensor"), ("low_level_alarm", "binary_sensor")):
            entity = er.async_get(hass).async_get_entity_id(domain, DOMAIN, f"{tank_id}_{kind}")
            assert entity and hass.states.get(entity).attributes[PREVIEW] == {
                "version": 1, "zone_id": zone["id"], "tank_id": tank_id, "kind": kind,
            }
            native[kind] = entity
        await tank.locator(".diagnostics-toggle").click()
        await expect(refill).to_be_visible()
        await expect(alarm).to_be_visible()
        await expect(shell.locator("[data-preview-kind]")).to_have_count(2 * len(saved["zones"][0]["tanks"]))

        # A fresh frontend connection must read the same durable configuration.
        await native_login(options, base_url)
        assert await read_settings(options, entry) == saved
        assert not await options.evaluate("window.waterTestUncaught")
        await options.close()

        await refill_state("between_thresholds", "水位在補水門檻內")
        await alarm_state("off", "低液位告警未觸發")
        await expect(tank.locator(".marker-label:visible")).to_have_text(["下 1.25", "上 1.85"])
        tile_before = await refill.element_handle()
        icon = refill
        await icon.focus()
        await expect(icon).to_be_focused()
        for reading, label, state in (
            ("1250.1", "水位在補水門檻內", "between_thresholds"),
            ("1250", "↓ 達補水低門檻", "refill_threshold"),
            ("1849.9", "水位在補水門檻內", "between_thresholds"),
            ("1850", "↑ 達補水高門檻", "stop_threshold"),
        ):
            hass.states.async_set(source, reading, {"unit_of_measurement": "mm"})
            await refill_state(state, label)
            if reading == "1250" and screenshot_dir is not None:
                await shell.screenshot(path=screenshot_dir / "native-p4-refill-boundary.png")
            await assert_preview_labels_fit()
            assert await refill.evaluate("(el, previous) => el === previous", tile_before)
            await expect(icon).to_be_focused()

        # A sample equal to the low threshold is not an alarm.
        hass.states.async_set(source, "120", {"unit_of_measurement": "cm"})
        await refill_state("refill_threshold", "↓ 達補水低門檻")
        await alarm_state("off", "低液位告警未觸發")
        hass.states.async_set(source, "119.9", {"unit_of_measurement": "cm"})
        await hass.async_block_till_done()
        assert hass.states.get(native["low_level_alarm"]).state == "on"
        await alarm_state("on", "低液位告警中")
        if screenshot_dir is not None:
            await shell.screenshot(path=screenshot_dir / "native-p4-immediate-alarm.png")

        await alarm.click()
        details = page.locator("ha-more-info-dialog ha-dialog[open]")
        await details.wait_for(state="attached")
        if screenshot_dir is not None:
            await page.screenshot(path=screenshot_dir / "native-p4-alarm-more-info.png")
        await page.keyboard.press("Escape")
        await details.wait_for(state="detached")
        hass.states.async_set(source, "121", {"unit_of_measurement": "cm"})
        await alarm_state("off", "低液位告警未觸發")
        hass.states.async_set(source, "unavailable")
        await refill_state("unavailable", "補水預覽無法取得")
        await alarm_state("unavailable", "低液位告警預覽無法取得")
        hass.states.async_set(source, "121", {"unit_of_measurement": "cm"})
        await alarm_state("off", "低液位告警未觸發")
        await refill_state("refill_threshold", "↓ 達補水低門檻")
        for width in (260, 380, 740):
            await shell.evaluate("(el, w) => { el.style.width = `${w}px`; }", width)
            assert await tank.evaluate("""el => {
                const tank = el.getBoundingClientRect();
                return [...el.querySelectorAll('[data-preview-kind]')].every(tile => {
                    const r = tile.getBoundingClientRect();
                    return r.width > 0 && r.left >= tank.left && r.right <= tank.right;
                });
            }"""), width
            await assert_preview_labels_fit()
            if screenshot_dir is not None and width == 380:
                await shell.screenshot(path=screenshot_dir / "native-p4-recovered-380.png")
        await hass.async_block_till_done()
        assert not core_calls and len(calls) == browser_call_count and outputs.calls.empty(), (
            core_calls, calls[browser_call_count:],
        )
        print("PASS: browser-authenticated settings RPC and fresh readback; refill boundaries and immediate strict alarm preview; unavailable and recovery; retained preview node/focus; native More info; zero preview service calls")
    except Exception:
        if screenshot_dir is not None and not options.is_closed():
            await options.screenshot(path=screenshot_dir / "native-p4-rpc-failure.png")
            print(await options.locator("body").aria_snapshot())
        raise
    finally:
        observer.stop()


async def verify_automatic_mode(shell, hass, entry, outputs, calls):
    """Click the shipped DIP in native Lovelace against synthetic HA devices."""
    zone = entry.options["zones"][0]
    tank = shell.locator(f'.tank[data-tank-id="{zone["tanks"][0]["id"]}"]')
    other = shell.locator(f'.tank[data-tank-id="{zone["tanks"][1]["id"]}"]')
    dip = tank.locator('header').get_by_role("switch", name="一號水桶 · DIP 自動控制")
    peer = other.locator('.auto-mode [role="switch"]')
    await expect(dip).to_be_enabled()
    await expect(dip).to_have_attribute("aria-checked", "false")
    await expect(peer).to_have_attribute("aria-checked", "false")
    before = len(calls)
    toggle = tank.locator('.diagnostics-toggle')
    if await toggle.get_attribute('aria-expanded') != 'true':
        await toggle.click()
    await dip.click()
    await expect(dip).to_have_attribute("aria-checked", "true")
    await outputs.expect("refill", "on")
    await expect(tank.get_by_text("補水＋告警", exact=True)).to_be_visible()
    await expect(tank.get_by_text("自動補水：開 · 自動告警：關", exact=True)).to_be_visible()
    outputs.alarm_on.set()
    hass.states.async_set("sensor.test_depth_1", "119.9", {"unit_of_measurement": "cm"})
    await outputs.expect("alarm", "on")
    await expect(tank.get_by_text("自動補水：開 · 自動告警：開", exact=True)).to_be_visible()
    await dip.click()
    actual = {await asyncio.wait_for(outputs.calls.get(), 4) for _ in range(2)}
    assert actual == {(OUTPUTS["refill"], "off"), (OUTPUTS["alarm"], "off")}, actual
    await expect(dip).to_have_attribute("aria-checked", "false")
    await expect(peer).to_have_attribute("aria-checked", "false")
    assert all(hass.states.get(entity).state == "off" for entity in OUTPUTS.values())
    assert len(calls) == before, calls[before:]
    print("PASS: native Lovelace per-tank DIP; immediate alarm and refill; confirmed OFF on manual transition; peer unchanged; no direct browser service call")


async def verify_inset(page, shell, hass, entry, outputs, calls, reference, screenshots):
    """Compare the approved B gauge with a native card; never contact a real controller."""
    first, unbound, *_ = entry.options["zones"][0]["tanks"]
    ident = first["id"]

    async def configure_tank(step, values, target=ident):
        manager = hass.config_entries.options
        menu = await manager.async_init(entry.entry_id)
        category = await options_menu.category(manager, menu, step)
        select = await manager.async_configure(category["flow_id"], {"next_step_id": step})
        form = await manager.async_configure(select["flow_id"], {"tank_id": target})
        done = await manager.async_configure(form["flow_id"], values)
        assert done["type"] == FlowResultType.CREATE_ENTRY, done
        await hass.async_block_till_done()

    # The initial native ConfigFlow binds the fixture outputs without commissioning them.
    assert first["refill_switch"] == OUTPUTS["refill"] and first["alarm_switch"] == OUTPUTS["alarm"]
    assert not unbound.get("refill_switch") and not unbound.get("alarm_switch")
    await expect(shell.locator(f'.tank[data-tank-id="{ident}"]')).to_be_visible()
    hass.states.async_set("sensor.test_depth_1", "1.54", {"unit_of_measurement": "m"})
    current = await read_settings(page, entry)
    zone = current["zones"][0]
    await publish_settings(page, current, {
        "zones": [{"id": zone["id"], "refill": [0.5, 1.9], "alarm": [0.4, 1]}],
        "tanks": [{"id": t["id"], "scale_max_m": 2} for t in zone["tanks"]],
    })
    tank = shell.locator(f'.tank[data-tank-id="{ident}"]')
    dip = tank.get_by_role("switch")
    options_monitor = {"auto_refill_enabled": False, "auto_alarm_enabled": False}
    peer = shell.locator(f'.tank[data-tank-id="{unbound["id"]}"]')
    peer_dip = peer.get_by_role("switch")
    await configure_tank("tank_auto_policy", options_monitor, unbound["id"])
    await expect(peer_dip).to_be_enabled()
    await peer_dip.click()
    await expect(peer_dip).to_be_checked()
    await expect(peer.get_by_text("僅監測", exact=True)).to_be_visible()
    await expect(peer.get_by_role("meter")).to_have_attribute("aria-valuenow", "1.4")
    for action in ("開始", "停止"):
        await expect(peer.get_by_role("button", name=action, exact=True)).to_be_disabled()
    await peer.locator(".diagnostics-toggle").click()
    await expect(peer.get_by_text("自動補水：未設定 · 自動告警：未設定", exact=True)).to_be_visible()
    await peer_dip.click()
    await expect(peer_dip).not_to_be_checked()

    demo = await page.context.new_page()
    await demo.set_content(reference.read_text(encoding="utf-8"))
    variant = demo.locator("article").filter(has_text="B　桶內標籤")
    await expect(variant.locator("svg text")).to_have_text(["上 1.90", "下 0.50"])
    await expect(tank.locator(".marker-label")).to_have_text(["下 0.50", "上 1.90"])
    await expect(tank.get_by_role("meter")).to_have_attribute("aria-valuenow", "1.54")
    if screenshots:
        screenshots.mkdir(parents=True, exist_ok=True)
    for refill, alarm, label in [(False, True, "僅告警"), (False, False, "僅監測"),
                                 (True, True, "補水＋告警"), (True, False, "僅補水")]:
        await configure_tank("tank_auto_policy", {"auto_refill_enabled": refill, "auto_alarm_enabled": alarm})
        if refill and alarm:
            assert entry.runtime_data.auto.snapshot(ident)["requires_cutoff"]
            await expect(dip).to_be_disabled()
            await configure_tank("auto_refill_cutoff", {"confirm_device_cutoff": True})
            await native_login(page, page.url)
        assert not entry.runtime_data.auto.snapshot(ident)["requires_cutoff"]
        # An unchecked DIP in an intermediate unconfirmed frame retries OFF,
        # not ON. Wait for the confirmed native Manual label before clicking.
        await expect(dip).to_have_text("手動")
        await expect(dip).to_be_enabled()
        await dip.click()
        await expect(dip).to_be_checked()
        await expect(tank.get_by_text(label, exact=True)).to_be_visible()
        if refill and alarm:
            await expect(tank.get_by_role("button", name="待命：詳細狀態", exact=True)).to_be_visible()
            for width in (260, 984):
                await shell.evaluate("(e,w) => {e.style.width=w+'px'}", width)
                await expect(shell).to_have_js_property("offsetWidth", width)
                tile_width = (await tank.bounding_box())["width"]
                # Match the subject tile, not the width of the two-variant demo grid.
                await variant.evaluate("(e,w) => { e.style.width = `${w}px`; }", tile_width)
                assert abs((await variant.bounding_box())["width"] - tile_width) < 1
                assert await tank.get_by_role("meter").evaluate("""v => {
                    const water = v.querySelector('.water').getBoundingClientRect();
                    const ticks = [...v.querySelectorAll('.vessel-marker')].map(n => n.getBoundingClientRect());
                    const at = (m) => v.getBoundingClientRect().top + v.clientTop + v.clientHeight * (1 - m / 2);
                    return Math.abs(water.top - at(1.54)) < 1 && ticks.every((r, i) =>
                        Math.abs((r.top + r.bottom) / 2 - at([0.5, 1.9][i])) < 1);
                }""")
                if screenshots:
                    await variant.screenshot(path=screenshots / f"approved-B-{width}.png")
                    await tank.screenshot(path=screenshots / f"native-tank-B-{width}.png")
                    await shell.evaluate("""el => {
                        for (let n=el; n; n=n.assignedSlot ?? n.parentNode ?? n.host ?? null) {
                            if (n instanceof HTMLElement) { n.scrollTop=0; n.scrollLeft=0; }
                        }
                        window.scrollTo(0, 0);
                    }""")
                    await shell.screenshot(path=screenshots / f"native-B-{width}.png")
            # An Options edit which removes an output must converge on the open card
            # without toggling the master or issuing a policy write from Lovelace.
            await configure_tank("tank_auto_policy", {"auto_refill_enabled": True, "auto_alarm_enabled": False})
            await expect(tank.get_by_text("僅補水", exact=True)).to_be_visible()
            await expect(dip).to_be_checked()
        await dip.click()
        await expect(dip).not_to_be_checked()
        await expect(dip).to_have_text("手動")
        await expect(tank.locator(".auto-policy")).to_be_hidden()
        assert all(hass.states.get(entity).state == "off" for entity in OUTPUTS.values())
    await demo.close()
    assert outputs.calls.empty(), "Within-band policy and mode changes must not write to either synthetic switch"
    assert not calls, calls
    print("PASS: four native Options policies, unbound monitor-only peer, zero output calls; calibrated native gauge and approved B at 260 and 984 px")
    await verify_mixed_role_controls(page, shell, hass, entry, outputs, calls, configure_tank)


async def verify_mixed_role_controls(page, shell, hass, entry, outputs, calls, configure_tank):
    """Exercise independent manual refill and automatic alarm in bundled Lovelace."""
    tank_id, native = await native_commission(hass, entry)
    await configure_tank("tank_auto_policy", {"auto_refill_enabled": False, "auto_alarm_enabled": True})
    await native_login(page, page.url)
    tank = shell.locator(f'.tank[data-tank-id="{tank_id}"]')
    dip = tank.get_by_role("switch")
    start = tank.get_by_role("button", name="開始", exact=True)
    stop = tank.get_by_role("button", name="停止", exact=True)

    def manual_status():
        return hass.states.get(native[("refill", "status")]).attributes[MANUAL]

    def auto_status():
        return entry.runtime_data.auto.snapshot(tank_id)

    await expect(start).to_be_enabled()
    assert manual_status()["can_start"] is True
    await start.click()
    await outputs.expect("refill", "on")
    await expect(tank.locator('.diagnostics-toggle')).to_have_text("補水中")
    await dip.click()
    await expect(dip).to_be_checked()
    await expect(tank.get_by_text("僅告警", exact=True)).to_be_visible()
    assert auto_status()["refill_status"] == "not_configured"
    assert auto_status()["alarm_status"] == "off"
    assert manual_status()["actual"] == "on"
    await stop.click()
    await outputs.expect("refill", "off")
    await expect(start).to_be_enabled()
    assert manual_status()["can_start"] is True
    assert auto_status()["enabled"] is True
    await expect(dip).to_be_checked()
    await start.click()
    await outputs.expect("refill", "on")
    await expect(tank.locator('.diagnostics-toggle')).to_have_text("補水中")
    await dip.click()
    await expect(dip).not_to_be_checked()
    await expect(dip).to_have_text("手動")
    assert manual_status()["actual"] == "on"
    await stop.click()
    await outputs.expect("refill", "off")
    await expect(start).to_be_enabled()
    assert manual_status()["actual"] == "off" and auto_status()["enabled"] is False
    assert outputs.calls.empty()
    assert [(m.get("domain"), m.get("service"), m.get("target"), m.get("service_data")) for m in calls] == [
        ("button", "press", {"entity_id": native[("refill", action)]}, {})
        for action in ("start", "stop", "start", "stop")
    ], calls
    print("PASS: native DIP arms alarm during manual refill; alarm-only Auto permits native Start and Stop; DIP OFF preserves manual refill")


async def run_browser(hass, entry, outputs, base_url: str, screenshot_dir: Path | None, login_only: bool, reference: Path | None, inset_reference: Path | None = None) -> None:
    async with async_playwright() as playwright:
        exe = os.environ.get("WATER_CHROMIUM_EXECUTABLE")
        browser = await playwright.chromium.launch(executable_path=exe, headless=True)
        viewport = {"width": 1440, "height": 1800} if inset_reference else {"width": 1180, "height": 900}
        async with await browser.new_context(viewport=viewport, locale="en-US",
                                             reduced_motion="reduce" if inset_reference else None) as context:
            external_requests: list[str] = []
            errors: list[str] = []
            async def restrict(route) -> None:
                if route.request.url.startswith(base_url + "/"):
                    await route.continue_()
                else:
                    external_requests.append(route.request.url.split("?", 1)[0])
                    await route.abort()
            await context.route("**/*", restrict)
            await context.add_init_script("""
                window.waterTestUncaught = [];
                window.waterEditorDialogEvents = [];
                window.addEventListener('unhandledrejection', e => {
                    const r=e.reason;
                    window.waterTestUncaught.push({code:r?.code, message:r?.message, name:r?.name});
                });
                window.addEventListener('show-dialog', e => waterEditorDialogEvents.push(['show',e.detail?.dialogTag,performance.now()]), true);
                window.addEventListener('dialog-closed', e => waterEditorDialogEvents.push(['close',e.detail?.dialog,performance.now()]), true);
                window.addEventListener('popstate', e => waterEditorDialogEvents.push(['popstate',e.state?.dialog ?? null,performance.now()]), true);
            """)
            page = await context.new_page()
            calls: list[dict] = []

            def record_frame(payload):
                if isinstance(payload, str):
                    message = json.loads(payload)
                    if message.get("type") == "call_service":
                        calls.append(message)

            def watch_socket(socket):
                socket.on("framesent", record_frame)

            page.on("websocket", watch_socket)
            page.on("pageerror", lambda error: errors.append(str(error)))
            await native_login(page, base_url)
            if login_only:
                print("PASS: fresh native Home Assistant frontend and localhost-only trusted session")
                return
            version = json.loads((ROOT / "custom_components" / DOMAIN / "manifest.json").read_bytes())["version"]
            resource_url = f"{URL_PATH}?v={version}"
            resources = await page.evaluate(SETTINGS_CALL, {"type": "lovelace/resources"})
            owned = [row for row in resources if row["url"].split("?")[0] == URL_PATH]
            assert len(owned) == 1 and owned[0]["url"] == resource_url and owned[0]["type"] == "module", owned
            await page.evaluate("""async ([title, tag]) => {
                const {hass} = document.querySelector('home-assistant');
                await hass.callWS({type:'lovelace/config/save', config:{title, views:[{
                    title, path: 'water-test', type:'panel', cards:[{type:'custom:' + tag}]
                }, {title:'Card picker', path:'water-picker', type:'masonry', cards:[]}]}});
            }""", [TITLE, CARD_TAG])
            async with page.expect_response(base_url + resource_url) as served_module:
                await page.goto(base_url + "/lovelace/water-test", wait_until="domcontentloaded")
            served = await served_module.value
            assert served.ok
            # Chromium may evict a previous document's response body during
            # navigation. Keep the browser load assertion and fetch the exact
            # same URL independently to verify the bytes.
            module = await context.request.get(served.url)
            assert module.ok and await module.body() == (ROOT / "custom_components" / DOMAIN / "dashboard.js").read_bytes()
            if inset_reference:
                await verify_inset(page, page.locator(CARD_TAG), hass, entry, outputs, calls, inset_reference, screenshot_dir)
                assert not errors, errors
                assert not await page.evaluate("window.waterTestUncaught")
                return
            await page.goto(base_url + "/lovelace/water-picker?edit=1", wait_until="domcontentloaded")
            await page.get_by_role("button", name="Add card", exact=True).click()
            await expect(page.get_by_text("補水控制", exact=True).first).to_be_visible()
            if screenshot_dir:
                await page.screenshot(path=screenshot_dir / "native-reinstall-card-picker.png")
            print("PASS: same-Core reinstall restores one versioned module; native Add card lists 補水控制")
            await page.goto(base_url + "/lovelace/water-test", wait_until="domcontentloaded")
            shell = page.locator(CARD_TAG)
            tiles = shell.locator(".tank")
            readings = shell.locator(".level")
            await tiles.first.wait_for()
            assert await tiles.count() == 5
            assert await shell.locator(".zone-head h2").count() == 1
            assert await page.evaluate("document.querySelector('home-assistant').hass.locale.language") == "en"
            await expect(shell.get_by_role("heading", name="補水控制", exact=True)).to_have_count(0)
            await expect(shell.locator(".zone-head").get_by_role("heading", name="育苗區", exact=True)).to_be_visible()
            await expect(shell.locator(".zone-head").get_by_text("5 桶 · 水位單位 m", exact=True)).to_be_visible()
            await expect(shell.get_by_role("meter")).to_have_count(0)
            await expect(readings.first).to_have_attribute("aria-label", "一號水桶 · 1.25 m")
            await readings.first.click(timeout=8000)
            details = page.locator("ha-more-info-dialog ha-dialog[open]")
            await details.wait_for(state="attached", timeout=10000)
            await page.keyboard.press("Escape")
            await details.wait_for(state="detached", timeout=10000)
            before = await readings.first.element_handle()
            hass.states.async_set("sensor.test_depth_1", "183", {"unit_of_measurement": "cm"})
            await expect(readings.first).to_have_attribute("aria-label", "一號水桶 · 1.83 m")
            assert await readings.first.evaluate("(node, old) => node === old", before)
            await native_add_tank(hass, entry, 6)
            await expect(tiles).to_have_count(6)
            geometry = []
            for width in (260, 380, 530, 900, 1020, 1280):
                await shell.evaluate("(el, w) => { el.style.width = `${w}px`; }", width)
                positions = await tiles.evaluate_all("list => list.map(el => {const r=el.getBoundingClientRect(); return [r.x,r.y,r.width,r.right]})")
                first = sum(abs(x[1] - positions[0][1]) < 1 for x in positions)
                bounds = await shell.bounding_box()
                assert bounds and all(x[0] >= bounds["x"] - 1 and x[3] <= bounds["x"] + bounds["width"] + 1 for x in positions), (width, positions, bounds)
                geometry.append((width, first))
                if screenshot_dir is not None and width in (380, 740, 1020):
                    screenshot_dir.mkdir(parents=True, exist_ok=True)
                    await shell.screenshot(path=screenshot_dir / f"native-water-{width}.png")
            assert set(groups for _, groups in geometry) >= {1, 2, 3, 4}, geometry
            await shell.evaluate("el => { el.style.width = '740px'; }")
            await verify_manual(page, shell, hass, entry, outputs, calls, screenshot_dir)
            options = await context.new_page()
            options.set_default_timeout(8000)
            options.on("websocket", lambda ws: ws.on("framesent", record_frame))
            options.on("pageerror", lambda error: errors.append(str(error)))
            await expect(shell.get_by_role("link")).to_have_count(0)
            await enter_dashboard_edit(page, "Edit dashboard")
            modal, editor = await open_card_editor(page, "Edit")
            await editor.get_by_role("tab", name="設備清單", exact=True).click()
            await expect(editor.get_by_text("此處列出可讀取的水桶與手動控制", exact=False)).to_be_visible()
            settings = editor.get_by_role("link", name="前往整合設定：區域與水桶", exact=True)
            async with context.expect_page() as opened:
                await settings.click(modifiers=["Control"])
            target = await opened.value
            await expect(target.get_by_role("button", name="Configure", exact=True)).to_be_visible()
            await target.close()
            await modal.get_by_role("button", name="Cancel", exact=True).click()
            await expect(modal).to_have_count(0)
            await page.locator("hui-root .exit-edit-mode").click()
            scale_options = await context.new_page()
            scale_options.on("pageerror", lambda error: errors.append(str(error)))
            await verify_browser_scale(scale_options, base_url, shell, entry)
            await verify_threshold_previews(page, options, shell, hass, entry, outputs, calls, base_url, screenshot_dir)
            await verify_automatic_mode(shell, hass, entry, outputs, calls)
            assert not errors and not await page.evaluate("window.waterTestUncaught"), errors
            print(f"PASS: exact native resource, native More info and live inventory; en-US shell with Chinese card; grid {geometry}; external requests blocked={len(external_requests)}")
            if not login_only:
                await verify_reference(browser, base_url, hass, entry, outputs, screenshot_dir, reference, restrict)


async def enter_dashboard_edit(page, fallback):
    label = await page.evaluate("document.querySelector('home-assistant').hass.localize('ui.panel.lovelace.menu.configure_ui')")
    tooltip = page.locator('hui-root ha-tooltip').filter(has_text=label)
    menu = page.locator('#dashboardmenu:visible')
    await expect(tooltip.or_(menu).first).to_be_attached()
    if label and await tooltip.count():
        ident = await tooltip.first.evaluate("el => el.for ?? el.getAttribute('for')")
        await page.locator(f'hui-root ha-icon-button#{ident}').click()
    else:
        await menu.click()
        await page.get_by_text(label or fallback, exact=True).click()


async def open_card_editor(page, label):
    """Use only the on-screen Edit button in the current live panel."""
    modal = page.locator("hui-dialog-edit-card ha-dialog[open]")
    deck = page.locator("hui-panel-view hui-card-options:visible")
    await expect(modal).to_have_count(0)
    # HA reuses the dialog host. A late native `closed`/popstate during a quick
    # reopen can close the new editor; wait for that specific lifecycle to settle.
    await page.wait_for_function("""() => !history.state?.dialog &&
        performance.now() - (waterEditorDialogEvents.findLast(e => e[0] !== 'show')?.[2] ?? -1000) >= 300""")
    action = deck.get_by_role("button", name=label, exact=True)
    await expect(action).to_have_count(1)
    await expect(action).to_be_visible()
    # Activate the native control itself, not a text span (which can hit the
    # closing mobile scrim while the retained dialog transitions out).
    await action.press("Enter")
    await expect(modal).to_have_count(1)
    editor = modal.locator(f"{EDITOR_TAG}:visible")
    await expect(editor.get_by_role("switch", name="顯示詳細狀態", exact=True)).to_be_visible()
    return modal, editor


async def verify_display_switch_saves(page, card_edit, cancel, save, messages):
    """Each isolated switch edit must reach native Save without touching other fields."""
    fields = (
        ("show_details", "顯示詳細狀態", False, ".diagnostics"),
        ("show_refill_low_marker", "顯示補水低門檻", True, ".marker-label.low"),
        ("show_refill_high_marker", "顯示補水高門檻", True, ".marker-label.high"),
    )
    stored = await page.evaluate(SETTINGS_CALL, {"type": "lovelace/config"})
    tracks_dirty_state = await page.locator("hui-dialog-edit-card").evaluate("el => 'isDirtyState' in el") if await page.locator("hui-dialog-edit-card").count() else False
    modal, editor = await open_card_editor(page, card_edit)
    for key, label, default, selector in fields:
        for _ in range(2):
            before = stored["views"][0]["cards"][0].get(key, default)
            control = editor.get_by_role("switch", name=label, exact=True)
            preview = modal.locator(CARD_TAG).locator(selector)
            await expect(control).to_be_checked(checked=before)
            await expect(preview).to_be_visible(visible=before)
            save_button = modal.get_by_role("button", name=save, exact=True)
            # Older HA can render Save enabled on mount even with no card edit.
            # Compare the exact saved config and event count on both generations.
            if tracks_dirty_state:
                await expect(save_button).to_be_disabled()
            events = await page.evaluate("waterEditorEvents")
            saves = len(messages("lovelace/config/save"))
            if before:
                await control.click()
            else:
                await control.press("Space")
            await expect(control).to_be_checked(checked=not before)
            await expect(save_button).to_be_enabled()
            await expect(preview).to_be_visible(visible=not before)
            assert await page.evaluate("waterEditorEvents") == events + 1
            assert len(messages("lovelace/config/save")) == saves
            await save_button.click()
            await expect(modal).to_have_count(0)
            assert len(messages("lovelace/config/save")) == saves + 1
            stored["views"][0]["cards"][0][key] = not before
            assert await page.evaluate(SETTINGS_CALL, {"type": "lovelace/config"}) == stored
            modal, editor = await open_card_editor(page, card_edit)
            await expect(editor.get_by_role("switch", name=label, exact=True)).to_be_checked(checked=not before)
    await modal.get_by_role("button", name=cancel, exact=True).click()
    await expect(modal).to_have_count(0)


async def verify_native_editor(hass, entry, outputs, url, screenshots):
    """Real Lovelace display config plus zone-shared Settings CAS/readback."""
    tank_id, _ = await native_commission(hass, entry)
    synthetic = hass.states.get("sensor.test_depth_1")
    store = Path(entry.runtime_data.settings.store.path)
    asserted_asset = (ROOT / "custom_components" / DOMAIN / "dashboard.js").read_bytes()
    if screenshots:
        screenshots.mkdir(parents=True, exist_ok=True)

    async def restrict(route):
        if route.request.url.startswith(url + "/"):
            await route.continue_()
        else:
            await route.abort()

    async with async_playwright() as playwright, await playwright.chromium.launch(
        executable_path=os.environ.get("WATER_CHROMIUM_EXECUTABLE"), headless=True
    ) as browser:
        widths = {}
        for language, width, height, card_edit, cancel, save in (
            ("en-US", 1180, 910, "Edit", "Cancel", "Save"),
            ("zh-Hant", 390, 844, "編輯", "取消", "儲存"),
        ):
            async with await browser.new_context(locale=language, viewport={"width": width, "height": height}) as ctx:
                await ctx.route("**/*", restrict)
                page = await ctx.new_page()
                page.set_default_timeout(8000)
                await page.add_init_script("""
                    window.waterEditorErrors = []; window.waterEditorEvents = 0;
                    window.waterEditorDialogEvents = [];
                    addEventListener('show-dialog', e => waterEditorDialogEvents.push(['show',e.detail?.dialogTag,performance.now()]),true);
                    addEventListener('dialog-closed', e => waterEditorDialogEvents.push(['close',e.detail?.dialog,performance.now()]),true);
                    addEventListener('popstate',e=>waterEditorDialogEvents.push(['popstate',e.state?.dialog??null,performance.now()]),true);
                    addEventListener('unhandledrejection',e=>waterEditorErrors.push(e.reason?.code??String(e.reason)));
                    addEventListener('config-changed',e=>{
                      if(e.composedPath().some(el=>el.localName==='uninus-water-dashboard-editor'))waterEditorEvents++;
                    },true);
                """)
                seen, errors = [], []

                def record(raw):
                    if isinstance(raw, str):
                        message = json.loads(raw)
                        if "id" in message:  # Never capture auth frames or credentials.
                            seen.append(message)

                def messages(kind):
                    return [message for message in seen if message["type"] == kind]

                page.on("websocket", lambda ws: ws.on("framesent", record))
                page.on("pageerror", lambda error: errors.append(str(error)))
                if language == "en-US":
                    await native_login(page, url)

                    await page.evaluate(SETTINGS_CALL, {"type": "lovelace/config/save", "config": {"title": TITLE, "views": [
                        {"title": TITLE, "path": "water-editor", "type": "panel", "cards": [{"type": f"custom:{CARD_TAG}"}]},
                    ]}})
                dashboard = url + "/lovelace/water-editor"
                try:
                    async with page.expect_response(lambda res: res.url.split("?", 1)[0] == url + URL_PATH) as asset:
                        if language == "en-US":
                            await page.goto(dashboard, wait_until="domcontentloaded")
                        else:
                            await native_login(page, dashboard)
                    loaded_asset = await asset.value
                    assert loaded_asset.ok
                    module = await page.request.get(loaded_asset.url)
                    assert module.ok and await module.body() == asserted_asset
                    await page.wait_for_function("lang=>document.querySelector('home-assistant')?.hass?.locale?.language===lang",
                                                 arg="en" if language == "en-US" else language)
                    shell = page.locator(f"hui-panel-view {CARD_TAG}:visible")
                    start = shell.get_by_role("button", name="開始", exact=True).first
                    await expect(start).to_be_enabled()
                    assert await shell.evaluate("card=>[card.preview,card.editMode]") == [False, False]
                    baseline = await read_settings(page, entry)
                    if language == "en-US":
                        target_zone = next(z for z in baseline["zones"] if any(t["id"] == tank_id for t in z["tanks"]))
                        peers = [{"id": t["id"], "scale_max_m": 2.5} for t in target_zone["tanks"]
                                 if t["id"] != tank_id and t["scale_max_m"] is None]
                        if peers:
                            # The refill sliders require an explicit scale for every bucket in the zone.
                            baseline = await publish_settings(page, baseline, {"tanks": peers})
                    disk_before = store.read_bytes() if store.exists() else None
                    prior_options, runtime = entry.options, entry.runtime_data
                    yaml_before = await page.evaluate(SETTINGS_CALL, {"type": "lovelace/config"})
                    seen.clear()

                    # Real Lovelace edit/Cancel/Save is now display-only.
                    label = await page.evaluate("document.querySelector('home-assistant').hass.localize('ui.panel.lovelace.menu.configure_ui')")
                    tooltip = page.locator("hui-root ha-tooltip").filter(has_text=label)
                    if label and await tooltip.count():
                        ident = await tooltip.first.evaluate("el=>el.for??el.getAttribute('for')")
                        await page.locator(f"hui-root ha-icon-button#{ident}").click()
                    else:
                        await page.locator("#dashboardmenu").click()
                        await page.get_by_text(label or "Edit dashboard", exact=True).click()
                    await expect(start).to_be_disabled()
                    modal, display = await open_card_editor(page, card_edit)
                    preview = modal.locator(CARD_TAG)
                    assert await preview.evaluate("card=>[card.preview,card.editMode]") == [True, True]
                    # Display-only section carries no spinbuttons; the zone-
                    # shared thresholds live in the live card expander instead.
                    await expect(display.locator(".settings").get_by_role("spinbutton")).to_have_count(0)
                    await expect(display.locator("ha-card")).to_have_count(0)
                    await expect(preview.locator("uninus-water-dashboard-parameters")).to_have_count(0)
                    preview_start = preview.get_by_role("button", name="開始", exact=True).first
                    await expect(preview_start).to_be_disabled()
                    await preview_start.dispatch_event("click")
                    await expect(preview.get_by_role("dialog")).to_have_count(0)
                    details = display.get_by_role("switch", name="顯示詳細狀態", exact=True)
                    original_details = await details.is_checked()
                    marker_switches = [display.get_by_role("switch", name=f"顯示補水{kind}門檻", exact=True)
                                       for kind in ("低", "高")]
                    original_markers = [await marker.is_checked() for marker in marker_switches]
                    if language == "en-US":
                        assert original_markers == [True, True]
                    await details.set_checked(not original_details)
                    for marker, checked in zip(marker_switches, original_markers, strict=True):
                        await marker.set_checked(not checked)
                    assert await page.evaluate("waterEditorEvents") == 3
                    await modal.get_by_role("button", name=cancel, exact=True).click()
                    await expect(page.locator("hui-dialog-edit-card ha-dialog[open]")).to_have_count(0)
                    assert not messages(f"{DOMAIN}/config_save")
                    assert not messages(f"{DOMAIN}/topology_save")
                    assert not messages("lovelace/config/save") and (store.read_bytes() if store.exists() else None) == disk_before
                    assert await page.evaluate(SETTINGS_CALL, {"type": "lovelace/config"}) == yaml_before

                    modal, display = await open_card_editor(page, card_edit)
                    await expect(display.get_by_role("switch", name="顯示詳細狀態", exact=True)).to_be_checked(checked=original_details)
                    for marker, checked in zip(marker_switches, original_markers, strict=True):
                        await expect(marker).to_be_checked(checked=checked)
                    mode = modal.locator(".gui-mode-button")
                    await mode.click()
                    yaml_field = modal.locator(".cm-content[contenteditable=true]")
                    await yaml_field.click(); await page.keyboard.press("Control+a")
                    columns = 6 if language == "en-US" else 7
                    await page.keyboard.insert_text(f"type: custom:{CARD_TAG}\nshow_details: true\ngrid_options:\n  columns: {columns}\n")
                    await mode.click()
                    await expect(display.get_by_role("switch", name="顯示詳細狀態", exact=True)).to_be_checked()
                    hidden_marker = 0 if language == "en-US" else 1
                    for marker in marker_switches:
                        await expect(marker).to_be_checked()
                    await marker_switches[hidden_marker].set_checked(False)
                    await expect(marker_switches[1 - hidden_marker]).to_be_checked()
                    selected_zone = next(z for z in baseline["zones"] if any(t["id"] == tank_id for t in z["tanks"]))
                    selected_tank = next(t for t in selected_zone["tanks"] if t["id"] == tank_id)
                    await display.get_by_role("tab", name="顯示範圍", exact=True).click()
                    accordion = display.locator(f'.accordion[data-zone-id="{selected_zone["id"]}"]')
                    if await accordion.locator(".acc-head").get_attribute("aria-expanded") == "false":
                        await accordion.locator(".acc-head").click()
                    await display.get_by_role("checkbox", name=selected_zone["name"], exact=True).check()
                    await display.get_by_role("checkbox", name=f"{selected_zone['name']} · {selected_tank['name']}", exact=True).check()
                    await modal.get_by_role("button", name=save, exact=True).click()
                    await expect(page.locator("hui-dialog-edit-card ha-dialog[open]")).to_have_count(0)
                    assert len(messages("lovelace/config/save")) == 1
                    assert not messages(f"{DOMAIN}/config_save")
                    assert (store.read_bytes() if store.exists() else None) == disk_before
                    yaml_saved = await page.evaluate(SETTINGS_CALL, {"type": "lovelace/config"})
                    expected_yaml = deepcopy(yaml_before)
                    expected_yaml["views"][0]["cards"][0] = {"type": f"custom:{CARD_TAG}", "show_details": True,
                        "zone_ids": [selected_zone["id"]], "tank_ids": [tank_id], "grid_options": {"columns": columns},
                        "display_mode": "thin",
                        ("show_refill_low_marker", "show_refill_high_marker")[hidden_marker]: False}
                    assert yaml_saved == expected_yaml, (yaml_saved, expected_yaml)
                    modal, display = await open_card_editor(page, card_edit)
                    await expect(marker_switches[hidden_marker]).not_to_be_checked()
                    await expect(marker_switches[1 - hidden_marker]).to_be_checked()
                    await display.get_by_role("tab", name="顯示範圍", exact=True).click()
                    accordion = display.locator(f'.accordion[data-zone-id="{selected_zone["id"]}"]')
                    if await accordion.locator(".acc-head").get_attribute("aria-expanded") == "false":
                        await accordion.locator(".acc-head").click()
                    await expect(display.get_by_role("checkbox", name=selected_zone["name"], exact=True)).to_be_checked()
                    await expect(display.get_by_role("checkbox", name=f"{selected_zone['name']} · {selected_tank['name']}", exact=True)).to_be_checked()
                    # Scale drafts are independent of Lovelace Save. Test a
                    # trusted partial edit across sensor refresh and cancellation.
                    await display.get_by_role("tab", name="每桶量程", exact=True).click()
                    scale = display.locator(f'input[data-tank-id="{tank_id}"]')
                    await expect(scale).to_be_enabled()
                    old_value = await scale.input_value()
                    await scale.fill(""); await scale.press_sequentially("7.")
                    remembered = await scale.element_handle()
                    await scale.evaluate("el=>{el.dataset.blurs=0;el.addEventListener('blur',()=>el.dataset.blurs++);}")
                    sample = "160" if language == "en-US" else "161"
                    hass.states.async_set(synthetic.entity_id, sample, synthetic.attributes)
                    await expect(preview.get_by_role("button", name=f"一號水桶 · {int(sample)/100:.2f} m")).to_be_visible()
                    await page.keyboard.type("125")
                    await expect(scale).to_have_value("7.125")
                    assert await scale.evaluate("(el,old)=>el===old&&el.getRootNode().activeElement===el&&el.dataset.blurs==='0'", remembered)
                    if screenshots:
                        await page.screenshot(path=screenshots / f"native-scale-editor-{language}.png")
                    await modal.get_by_role("button", name=cancel, exact=True).click()
                    await expect(page.locator("hui-dialog-edit-card ha-dialog[open]")).to_have_count(0)
                    assert not messages(f"{DOMAIN}/config_save")
                    assert (store.read_bytes() if store.exists() else None) == disk_before
                    assert await read_settings(page, entry) == baseline

                    modal, display = await open_card_editor(page, card_edit)
                    await display.get_by_role("tab", name="每桶量程", exact=True).click()
                    scale = display.locator(f'input[data-tank-id="{tank_id}"]')
                    await expect(scale).to_be_enabled()
                    await expect(scale).to_have_value(old_value)
                    maximum = 2.75 if language == "en-US" else 3.25
                    await scale.fill(str(maximum))
                    editor_events = await page.evaluate("waterEditorEvents")
                    await display.get_by_role("button", name="套用量程", exact=True).click()
                    await expect(display.get_by_text("已套用並重新讀回確認。", exact=True)).to_be_visible()
                    [scale_write] = messages(f"{DOMAIN}/config_save")
                    assert (scale_write["version"], scale_write["entry_id"], scale_write["if_revision"], scale_write["if_source_snapshot"]) == (
                        1, entry.entry_id, baseline["revision"], baseline["source_snapshot"])
                    assert scale_write["changes"] == {"tanks": [{"id": tank_id, "scale_max_m": maximum}]}
                    assert any(msg["id"] > scale_write["id"] and msg.get("entry_id") == entry.entry_id
                               for msg in messages(f"{DOMAIN}/config_get"))
                    assert await page.evaluate("waterEditorEvents") == editor_events
                    await modal.get_by_role("button", name=cancel, exact=True).click()
                    await expect(page.locator("hui-dialog-edit-card ha-dialog[open]")).to_have_count(0)
                    scaled = await read_settings(page, entry)
                    expected_zones = deepcopy(baseline["zones"])
                    scaled_tank = next(t for z in expected_zones for t in z["tanks"] if t["id"] == tank_id)
                    scaled_tank["scale_max_m"] = maximum
                    assert scaled["zones"] == expected_zones
                    assert len(messages("lovelace/config/save")) == 1
                    await page.locator("hui-root .exit-edit-mode").click()
                    await expect(start).to_be_enabled()
                    print(f"PASS {language}: native display-only Cancel/GUI/YAML/Save; separate tank-scale apply and durable readback")

                    # Zone-shared settings expander in the live card: chips read
                    # live values, trusted draft continuity/cancel, one CAS Save.
                    second = await ctx.new_page()
                    await second.goto(dashboard, wait_until="domcontentloaded")
                    ordinary = second.locator(CARD_TAG)
                    selected_zone = next(z for z in baseline["zones"] if any(t["id"] == tank_id for t in z["tanks"]))
                    await expect(ordinary.locator(".zone-head").get_by_role("heading", name=selected_zone["name"], exact=True)).to_be_visible()
                    zone_section = shell.locator("section.zone", has_text=selected_zone["name"]).first
                    details = zone_section.locator(".zone-thresholds").first
                    await expect(details.locator(".summary-label")).to_be_visible()
                    await expect(details.locator(".chip").first).to_be_visible()
                    chips = details.locator(".chip")
                    await expect(chips).to_have_count(3)
                    await expect(chips.filter(has_text="告警延遲")).to_have_count(0)
                    await details.locator("summary").click()
                    await expect(details.locator("input[data-tank-id]")).to_have_count(0)
                    widths[language] = await details.evaluate("""el=>{
                      const host=el.getBoundingClientRect();
                      const visible=[...el.querySelectorAll('input,select,button')].filter(x=>x.getClientRects().length);
                      return {width:host.width,noOverflow:visible.every(x=>{const r=x.getBoundingClientRect();return host.left<=r.left&&r.right<=host.right;})};
                    }""")
                    assert widths[language]["noOverflow"]
                    if screenshots:
                        await page.screenshot(path=screenshots / f"native-quick-{language}.png")
                    # Draft, then cancel: discard must not write anything.
                    refill_min = zone_section.locator(f'[aria-label="{selected_zone["name"]} · 補水下限"]')
                    await expect(refill_min).to_be_enabled()
                    old_refill_min = await refill_min.input_value()
                    await refill_min.press("ArrowRight")
                    await expect(refill_min).not_to_have_value(old_refill_min)
                    await zone_section.get_by_role("button", name="取消修改", exact=True).click()
                    await expect(refill_min).to_have_value(old_refill_min)
                    assert messages(f"{DOMAIN}/config_save") == [scale_write]
                    assert await read_settings(page, entry) == scaled
                    # A second CAS applies only the shared thresholds.
                    await refill_min.evaluate("el => { el.value = '0.45'; el.dispatchEvent(new Event('input', { bubbles: true })); }")
                    refill_max = zone_section.locator(f'[aria-label="{selected_zone["name"]} · 補水上限"]')
                    await refill_max.evaluate("el => { el.value = '1.55'; el.dispatchEvent(new Event('input', { bubbles: true })); }")
                    alarm_min = details.get_by_role("slider", name=f'{selected_zone["name"]} · 低告警門檻', exact=True)
                    await alarm_min.fill("0.3")
                    high_max = details.get_by_role("slider", name=f'{selected_zone["name"]} · 高告警門檻', exact=True)
                    await expect(high_max).to_be_enabled()
                    await expect(details.get_by_role("checkbox")).to_have_count(2)
                    high_limit = 1.65 if language == "en-US" else 1.7
                    await details.get_by_role("checkbox", name=f'{selected_zone["name"]} · 啟用高液位告警').check()
                    await high_max.fill(str(high_limit))
                    await zone_section.get_by_role("button", name="儲存共用門檻", exact=True).click()
                    await expect(zone_section.get_by_text("已儲存並重新讀回確認。", exact=True)).to_be_visible()
                    [_, write] = messages(f"{DOMAIN}/config_save")
                    assert len(messages("lovelace/config/save")) == 1
                    assert (write["version"],write["entry_id"],write["if_revision"],write["if_source_snapshot"]) == (
                        1,entry.entry_id,scaled["revision"],scaled["source_snapshot"])
                    expected_changes = {"id": selected_zone["id"], "high_alarm_upper_m": high_limit}
                    if not selected_zone.get("high_alarm_enabled"):
                        expected_changes["high_alarm_enabled"] = True
                    if selected_zone["refill"] != [0.45, 1.55]:
                        expected_changes["refill"] = [0.45, 1.55]
                    if selected_zone["alarm"] is None or selected_zone["alarm"][0] != 0.3:
                        expected_changes["alarm_lower_m"] = 0.3
                    assert write["changes"] == {"zones": [expected_changes]}
                    assert any(msg["id"]>write["id"] and msg.get("entry_id")==entry.entry_id for msg in messages(f"{DOMAIN}/config_get"))
                    persisted = await read_settings(page, entry)
                    persisted_zone = next(z for z in persisted["zones"] if z["id"]==selected_zone["id"])
                    persisted_tank = next(t for t in persisted_zone["tanks"] if t["id"]==tank_id)
                    assert persisted_zone["refill"] == [0.45,1.55]
                    assert persisted_zone["alarm"][0] == 0.3 and persisted_zone["low_alarm_enabled"]
                    assert persisted_zone["high_alarm"][0] == high_limit and persisted_zone["high_alarm_enabled"]
                    assert persisted_tank["scale_max_m"] == maximum
                    for before_zone, after_zone in zip(baseline["zones"],persisted["zones"],strict=True):
                        if before_zone["id"] == selected_zone["id"]:
                            continue
                        assert [{k:v for k,v in t.items()} for t in before_zone["tanks"]] == [t for t in after_zone["tanks"]]
                    assert entry.options is prior_options and entry.runtime_data is runtime
                    physical = store.read_bytes()
                    assert physical != disk_before
                    assert await page.evaluate(SETTINGS_CALL,{"type":"lovelace/config"}) == yaml_saved
                    assert len(messages(f"{DOMAIN}/config_save")) == 2 and await read_settings(page,entry) == persisted
                    assert store.read_bytes() == physical
                    await expect(shell.get_by_role("button", name="開始", exact=True)).to_be_enabled()
                    for card in (ordinary,shell):
                        await expect(card.get_by_role("meter",name=f"水位量程：0–{maximum} m")).to_be_visible()
                        await expect(card.locator(".marker-label:visible")).to_have_count(1)
                        selector = (".marker-label.high", ".marker-label.low")[hidden_marker]
                        await expect(card.locator(selector)).to_be_visible()
                    if screenshots:
                        await shell.screenshot(path=screenshots / f"native-refill-marker-{language}.png")
                    for card in (ordinary, shell):
                        # An unopened peer must render the public live rule,
                        # rather than borrowing the admin editor's saved copy.
                        await expect(card.locator(".zone-thresholds .chip").filter(has_text="高告警")).to_contain_text(f"> {high_limit} m")
                        await expect(card.locator(".zone-thresholds .chip").filter(has_text="低告警")).to_contain_text("< 0.3 m")
                        await expect(card.locator(".zone-thresholds .chip").filter(has_text="告警延遲")).to_have_count(0)
                    # Equality and a strictly larger centimetre sample.
                    projected = [s for s in hass.states.async_all("binary_sensor")
                                 if s.attributes.get("uninus_water_thresholds", {}).get("kind") == "high_level_alarm"
                                 and s.attributes["uninus_water_thresholds"]["tank_id"] == tank_id]
                    assert len(projected) == 1 and projected[0].state == "off"
                    hass.states.async_set(synthetic.entity_id, f"{high_limit * 100:.0f}", synthetic.attributes)
                    await hass.async_block_till_done()
                    assert hass.states.get(projected[0].entity_id).state == "off"
                    hass.states.async_set(synthetic.entity_id, f"{high_limit * 100 + 1:.0f}", synthetic.attributes)
                    for card in (ordinary, shell):
                        await expect(card.get_by_text("告警中 1 桶", exact=True)).to_be_visible()
                    assert hass.states.get(projected[0].entity_id).state == "on"
                    hass.states.async_set(synthetic.entity_id, sample, synthetic.attributes)
                    await expect(shell.get_by_text("告警中 1 桶", exact=True)).to_have_count(0)
                    assert hass.states.get(projected[0].entity_id).state == "off"
                    assert not messages("call_service") and outputs.calls.empty()
                    assert len(messages(f"{DOMAIN}/config_save")) == 2 and not messages(f"{DOMAIN}/topology_save")
                    assert not errors and not await page.evaluate("waterEditorErrors")
                    print(f"PASS {language}: zone-shared settings expander, durable readback, two cards converge")
                    await enter_dashboard_edit(page, "Edit dashboard")
                    await verify_display_switch_saves(page, card_edit, cancel, save, messages)
                    assert store.read_bytes() == physical and entry.options is prior_options and entry.runtime_data is runtime
                    assert len(messages(f"{DOMAIN}/config_save")) == 2 and not messages(f"{DOMAIN}/topology_save")
                    assert not messages("call_service") and outputs.calls.empty()
                    assert not errors and not await page.evaluate("waterEditorErrors")
                    print(f"PASS {language}: all three switches independently reach native Save in both directions; preview and reopen match")

                except Exception:
                    print(f"C EDITOR DIAGNOSTIC {language}: {await page.locator('body').aria_snapshot()}")
                    if screenshots:
                        await page.screenshot(path=screenshots / f"native-c-diagnostic-{language}.png")
                    raise
        if screenshots:
            (screenshots / "native-quick-geometry.json").write_text(json.dumps(widths,indent=2),encoding="utf-8")


async def verify_reference(browser, base_url, hass, entry, outputs, screenshots, reference, restrict):
    """Matched proposal measurements using the exact shipped card on a zh-Hant native shell."""
    await seed_reference_layout(hass, entry)
    async with await browser.new_context(viewport={"width": 1316, "height": 1050}, locale="zh-Hant") as ctx:
        await ctx.route("**/*", restrict)
        page = await ctx.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        await page.add_init_script("window.waterTestUncaught = []; addEventListener('unhandledrejection', e => waterTestUncaught.push(e.reason?.message ?? String(e.reason)))")
        async with page.expect_response(lambda res: res.url.split("?", 1)[0] == base_url + URL_PATH) as served_module:
            await native_login(page, base_url + "/lovelace/water-test")
        loaded_asset = await served_module.value
        assert loaded_asset.ok
        module = await page.request.get(loaded_asset.url)
        assert module.ok and await module.body() == (ROOT / "custom_components" / DOMAIN / "dashboard.js").read_bytes()
        await page.wait_for_function("() => document.querySelector('home-assistant')?.hass?.locale?.language === 'zh-Hant'")
        shell = page.locator(CARD_TAG)
        await expect(shell.locator(".zone-head h2")).to_have_text(["東區", "西區"])
        await expect(shell.locator(".zone-head .dim")).to_have_text(["4 桶 · 水位單位 m"] * 2)
        # The reference fixture intentionally uses zone-shared thresholds (same as
        # the stored state): make the reference readback exact and explicit.
        current = await read_settings(page, entry)
        await publish_settings(page, current, {"zones": [
            {"id": zone["id"], "refill": [0.5, 1.5], "alarm": [0.4, 1]} for zone in current["zones"]
        ]})
        chips = shell.locator(".zone-thresholds .chip")
        assert await chips.count() >= 2
        await expect(chips.filter(has_text="補水").first).to_contain_text("0.5 – 1.5 m")
        await expect(chips.filter(has_text="低告警").first).to_contain_text("< 0.4 m")
        await expect(chips.filter(has_text="告警延遲")).to_have_count(0)
        await expect(shell.get_by_role("meter")).to_have_count(8)
        await expect(shell.locator("[data-low-level-active]")).to_have_count(1)
        for i, (reading, sample) in enumerate(zip(await shell.locator(".level").all(), REFERENCE_LEVELS, strict=True)):
            await expect(reading).to_have_attribute("aria-label", f"{'東' if i < 4 else '西'} {i % 4 + 1} 桶 · {sample} m")
        await expect(shell.locator(".relation").nth(1)).to_have_text("↓ 低於告警門檻")
        await expect(shell.locator(".relation").nth(2)).to_have_text("↑ 高於補水門檻")
        prior = shell.locator(".level").nth(2)
        await prior.click()
        details = page.locator("ha-more-info-dialog ha-dialog[open]")
        await details.wait_for(state="attached")
        if screenshots:
            await page.screenshot(path=screenshots / "native-more-info-zh-Hant.png")
        await page.keyboard.press("Escape")
        await details.wait_for(state="detached")
        if screenshots:
            await shell.screenshot(path=screenshots / "native-overview-zh-Hant.png")
        await page.get_by_role("button", name="開始", exact=True).nth(2).click()
        await expect(shell.locator('dialog')).to_have_count(0)
        await outputs.expect("refill", "on")
        await expect(shell.locator(".tank").nth(2).get_by_text("補水中", exact=True)).to_be_visible()
        await expect(shell.locator(".tank").nth(2).get_by_role("button", name="停止", exact=True)).to_be_enabled()
        offline = await ctx.new_page() if reference else None
        if offline:
            await offline.set_content(reference.read_text(encoding="utf-8"))
            await offline.locator(".host").evaluate("el => { el.hidden = true; }")
        responsive = {}
        for name, vw, width, rows in (("desktop", 1316, 1060, 4), ("desktop-1030", 1286, 1030, 4),
                                      ("desktop-984", 1240, 984, 4), ("mobile", 390, 390, 1)):
            await page.set_viewport_size({"width": vw, "height": 1050 if vw > 390 else 844})
            console = shell.locator(".shell")
            # HA applies its mobile drawer breakpoint asynchronously after resize.
            await expect(console).to_have_js_property("offsetWidth", width)
            actual = await console.evaluate(MEASURE)
            assert actual["width"] == width, (name, actual)
            assert actual["zones_columns"] == 1, (name, actual)
            assert actual["first_rows"] == [rows, rows] and actual["tank_counts"] == [4, 4], (name, actual)
            assert actual["contained"], (name, actual)
            assert actual["action_heights"] == [40] * 16, (name, actual)
            if screenshots:
                # An element capture in a short viewport can include HA's fixed
                # toolbar over the card. Preserve width; increase capture height
                # only and reset the composed scroll chain for a clean product crop.
                if actual["height"] + 160 > page.viewport_size["height"]:
                    await page.set_viewport_size({"width": vw, "height": ceil(actual["height"]) + 160})
                await shell.evaluate("""el => {
                    for (let n = el; n; n = n.assignedSlot ?? n.parentNode ?? n.host ?? null) {
                        if (n instanceof HTMLElement) n.scrollTop = 0;
                    }
                    window.scrollTo(0, 0);
                }""")
                await shell.screenshot(path=screenshots / f"water-console-{name}.png")
            pair = {"native": actual}
            if offline:
                await offline.set_viewport_size({"width": width, "height": 1050 if vw > 390 else 844})
                frozen = offline.locator(".shell")
                ref = await frozen.evaluate(MEASURE)
                assert [ref[k] for k in ("width", "zones_columns", "first_rows", "tank_counts")] == [
                    actual[k] for k in ("width", "zones_columns", "first_rows", "tank_counts")], (name, ref, actual)
                assert all(abs(a-b) <= 16 for az, rz in zip(actual["row_heights"], ref["row_heights"], strict=True)
                           for a,b in zip(az, rz, strict=True)), (name, ref, actual)
                assert actual["gauge_fills"] == ref["gauge_fills"], (name, ref, actual)
                pair["reference"] = ref
                if screenshots:
                    await frozen.screenshot(path=screenshots / f"reference-{name}.png")
            responsive[name] = pair
            print(f"PASS: {name}, width {width}, zone row heights {actual['row_heights']}"
                  + (f" vs reference {pair['reference']['row_heights']}" if offline else ""))
        await shell.locator(".tank").nth(2).get_by_role("button", name="停止", exact=True).click()
        await outputs.expect("refill", "off")
        assert not errors and not await page.evaluate("window.waterTestUncaught"), errors
        if screenshots:
            (screenshots / "native-geometry.json").write_text(json.dumps(responsive, indent=2), encoding="utf-8")


MEASURE = """root => {
    const card = root.getBoundingClientRect();
    const rect = node => node.getBoundingClientRect();
    const zones = [...root.querySelectorAll('.zone')];
    const tanks = zones.map(zone => [...zone.querySelectorAll('.tank')]);
    const rows = all => [...new Set(all.map(t => rect(t).top))].map(y => all.filter(t => rect(t).top === y));
    const bounds = root.querySelectorAll('.zone,.tank,.commands button:not([hidden]),.vessel:not([hidden]),.relation,.reading,.zone-thresholds');
    return {
        width: card.width, height: card.height,
        header_height: rect(root.querySelector('.pagehead')).height,
        zones_columns: new Set(zones.map(z => rect(z).x)).size,
        zone_widths: zones.map(z => rect(z).width),
        tank_counts: tanks.map(list => list.length),
        first_rows: tanks.map(list => rows(list)[0].length),
        row_heights: tanks.map(list => rows(list).map(row => Math.max(...row.map(t => rect(t).height)))),
        action_heights: [...root.querySelectorAll('.tank .commands button:not([hidden])')].map(b => rect(b).height),
        gauge_fills: [...root.querySelectorAll('.tank .water')].map(fill => Math.round(rect(fill).height * 10) / 10),
        contained: [...bounds].every(n => rect(n).left >= card.left - 1 && rect(n).right <= card.right + 1 && n.scrollWidth <= n.clientWidth + 1),
    };
}"""


async def main(login_only: bool, screenshots: Path | None, reference: Path | None, editor_only: bool = False, inset_reference: Path | None = None) -> None:
    print(f"Core {importlib.metadata.version('homeassistant')}; frontend {importlib.metadata.version('home-assistant-frontend')}")
    with TemporaryDirectory(prefix="water-native-browser-") as temp:
        root = Path(temp)
        stage_fixture(root)
        hass = HomeAssistant(str(root))
        loader.async_setup(hass)
        hass.config.skip_pip = True
        port = loopback_port()
        # Keep the copied integration import first for the entire fixture lifecycle.
        # A namespace package can otherwise recompute its paths after Core's preload.
        sys.path.insert(0, str(root))
        auth_provider = {"type": "trusted_networks", "trusted_networks": ["127.0.0.1/32"], "allow_bypass_login": True}
        core_config = {"homeassistant": {"auth_providers": [auth_provider]},
                       "http": {"server_host": "127.0.0.1", "server_port": port},
                       "frontend": {}, "history": {}, "recorder": {}}
        outputs = None
        try:
            assert await bootstrap.async_from_config_dict(core_config, hass) is hass
            assert "frontend" in hass.config.components and "lovelace" in hass.config.components
            # Native Options is an operation on a running Core, not a startup
            # seed bypass. Keep the real Settings live-owner guard intact.
            await hass.async_start()
            owner = await hass.auth.async_create_user("Local Water Test", group_ids=[GROUP_ID_ADMIN], local_only=True)
            assert owner.is_admin
            if not login_only:
                outputs = SyntheticOutputs(hass)
                for i in range(1, 11):
                    hass.states.async_set(f"sensor.test_depth_{i}", str(110 + 15 * i), {"unit_of_measurement": "cm"})
                entry = await native_entry(hass)
                module = sys.modules[f"custom_components.{DOMAIN}"]
                assert Path(module.__file__).resolve() == root / "custom_components" / DOMAIN / "__init__.py"
                if not editor_only:
                    from homeassistant.components.lovelace.const import LOVELACE_DATA

                    resources = hass.data[LOVELACE_DATA].resources
                    assert sum(row["url"].split("?")[0] == URL_PATH for row in resources.async_items()) == 1
                    old_entry_id = entry.entry_id
                    await hass.config_entries.async_remove(old_entry_id)
                    assert not any(row["url"].split("?")[0] == URL_PATH for row in resources.async_items())
                    entry = await native_entry(hass, bind_synthetic_outputs=inset_reference is not None)
                    assert entry.entry_id != old_entry_id
                for pos in range(2, 6):
                    await native_add_tank(hass, entry, pos)
            else:
                entry = None
            url = f"http://127.0.0.1:{port}"
            if editor_only:
                await verify_native_editor(hass, entry, outputs, url, screenshots)
            else:
                await run_browser(hass, entry, outputs, url, screenshots, login_only, reference, inset_reference)
        finally:
            if outputs:
                outputs.alarm_on.set()
            try:
                await hass.async_stop()
                assert not get_recorder(hass).is_alive()
            finally:
                sys.path.remove(str(root))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--login-only", action="store_true", help="Check loopback HA frontend boot only")
    mode.add_argument("--editor-only", action="store_true", help="Run only the native Lovelace editor acceptance")
    parser.add_argument("--screenshots", type=Path, help="Explicit destination for optional PNGs")
    parser.add_argument("--reference", type=Path, help="Frozen approved proposal HTML for matched measurements and captures")
    mode.add_argument("--inset-reference", type=Path, help="Verify the native gauge and output policies against the supplied variant B HTML")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("aiohttp.access").disabled = True
    asyncio.run(main(args.login_only, args.screenshots, args.reference, args.editor_only, args.inset_reference))
    if not args.login_only and not args.editor_only and not args.inset_reference:
        # Each branch gets virgin state and its own Core/runtime.
        command = [sys.executable, "-u", str(Path(__file__).resolve()), "--editor-only"]
        if args.screenshots:
            command += ["--screenshots", str(args.screenshots)]
        subprocess.run(command, check=True, timeout=180)
