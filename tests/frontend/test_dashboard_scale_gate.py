"""Scale-gated refill controls (defect ②) and settings reload recovery (defect ⑥).

Not a native Home Assistant frontend test. Uses the shared controlled-Chromium
fixture (tests/frontend/test_dashboard_browser.py) with the editor's stub WS
server (tests/frontend/test_dashboard_editor.py SETUP).
"""

from test_dashboard_browser import browser_page, set_gauge
from test_dashboard_editor import SETUP, expect


def expand_thresholds(page):
    page.locator(".zone-thresholds summary").click()


def ensure_thresholds_open(page):
    # Clicking a details that is already open would close it; a closed panel
    # leaves its controls out of the accessibility tree, so query by attribute.
    if page.evaluate("() => card.shadowRoot.querySelector('.zone-thresholds').open") is False:
        page.locator(".zone-thresholds summary").click()


def refill_slider(page, which):
    side = "lo" if which == "min" else "hi"
    return page.locator(f'[data-grip="refill:{side}"]')


def gauge_chip_text(page, group, side):
    return page.locator(f'[data-chip="{group}:{side}"]').inner_text()


def gauge_disabled(page, group, side):
    return page.locator(f'[data-grip="{group}:{side}"]').get_attribute("aria-disabled") == "true"


def update_scale(page, entity, scale):
    page.evaluate(
        """([entity, scale]) => {
            hass.states[entity].attributes.uninus_water_display.scale_max_m = scale;
            card.hass = {...hass};
        }""", [entity, scale])


def zone_writes(page):
    return page.evaluate("wire.filter(x => x.type.endsWith('/config_save') && x.changes.zones)")


def test_refill_locked_until_scale_then_capped_at_scale(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("window.UNINUS_ZONE_RETRY_MS = 250")
    # scale_max_m is null in SETUP: the shared thresholds open but refill is
    # locked, and the card says why.
    expand_thresholds(page)
    min_slider = refill_slider(page, "min")
    max_slider = refill_slider(page, "max")
    min_slider.wait_for()
    assert gauge_disabled(page, "refill", "lo") and gauge_disabled(page, "refill", "hi")
    hint = page.locator(".scale-hint")
    assert hint.is_visible()
    assert "1 桶尚未設定水位量程" in hint.text_content()
    # Alarm controls stay available: only refill depends on a known scale.
    expect(page.get_by_role("slider", name="Water zone · 低告警門檻", exact=True)).to_have_attribute("aria-disabled", "false")
    # Set the scale through the editor, then refresh the card's display state
    # the way a republished sensor would.
    from test_dashboard_editor import open_scale_editor

    open_scale_editor(page)
    scale = page.locator("input[data-tank-id]")
    scale.fill("2")
    page.get_by_role("button", name="套用量程", exact=True).click()
    page.get_by_text("已套用並重新讀回確認。", exact=True).wait_for()
    page.evaluate(
        """() => {
            hass.states['sensor.p1'].attributes.uninus_water_display.scale_max_m = 2;
            card.hass = {...hass};
        }""")
    ensure_thresholds_open(page)
    expect(min_slider).to_have_attribute("aria-disabled", "false")
    expect(max_slider).to_have_attribute("aria-disabled", "false")
    assert page.locator(".scale-hint").is_hidden()
    # Valid while entered, this draft exceeds the cap after a public refresh.
    # The native thumb must clamp, but an explicit Save must still reject the
    # now-invalid draft rather than silently submitting the thumb's value.
    max_slider.press("End")
    assert max_slider.get_attribute("aria-valuenow") == "2"
    save = page.get_by_role("button", name="儲存共用門檻", exact=True)
    expect(save).to_be_enabled()
    update_scale(page, "sensor.p1", 1.6)
    # The grip position clamps at the cap, but the exact model value stays on
    # the chip, and an explicit Save must still reject the now-invalid draft.
    assert max_slider.get_attribute("aria-valuenow") == "2"
    assert max_slider.get_attribute("aria-valuemax") == "1.6"
    assert gauge_chip_text(page, "refill", "hi") == "2.00 上限"
    expect(save).to_be_disabled()
    assert "量程" in (page.locator(".zone-thresholds-help").nth(1).text_content() or "")
    save.dispatch_event("click")  # Exercise the handler guard, not just disabled UI.
    assert zone_writes(page) == []
    page.get_by_role("button", name="取消修改", exact=True).click()
    assert max_slider.get_attribute("aria-valuenow") == "1.5"
    # Inside the new cap a deliberate refill change still saves normally.
    set_gauge(page, "refill", "lo", 1.2)
    expect(save).to_be_enabled()
    save.click()
    page.get_by_text("已儲存並重新讀回確認。", exact=True).wait_for()
    # The scale save earlier also ends in /config_save; the threshold write is
    # the one carrying a zone change.
    [write] = zone_writes(page)
    assert write["changes"]["zones"][0]["refill"] == [1.2, 1.5]
    assert page.evaluate("server.zones[0].refill") == [1.2, 1.5]


def test_refill_keyboard_uses_strictest_full_zone_scale_and_wire_ceiling(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("""() => {
        hass.states['sensor.p3'] = {...projection(3), entity_id: 'sensor.p3'};
        hass.states['sensor.p3'].attributes.uninus_water_display = {
            ...hass.states['sensor.p1'].attributes.uninus_water_display, scale_max_m: 2.375,
        };
        card.setConfig({type: 'custom:uninus-water-dashboard', tank_ids: [id(2)]});
    }""")
    update_scale(page, "sensor.p1", 6)
    assert page.locator(".tank").count() == 1
    expand_thresholds(page)
    min_slider = refill_slider(page, "min")
    max_slider = refill_slider(page, "max")
    expect(max_slider).to_have_attribute("aria-disabled", "false")
    cap = "2.375"  # Exact endpoint even off the original 0.05 m grid.
    # The structural clamp keeps the lower grip from crossing the upper one,
    # so End on the upper bound goes first; both still reach the exact cap.
    max_slider.press("End")
    min_slider.press("End")
    for slider in (min_slider, max_slider):
        assert slider.get_attribute("aria-valuemax") == cap
        assert slider.get_attribute("aria-valuenow") == cap
        assert slider.get_attribute("aria-valuetext") == f"{cap} m"
    assert gauge_chip_text(page, "refill", "lo") == f"{cap} 下限"
    assert gauge_chip_text(page, "refill", "hi") == f"{cap} 上限"
    min_slider.press("Home")
    # Chromium cannot represent the full physical cap as a native range value;
    # the UI must offer a reachable endpoint without ever rounding up past it.
    update_scale(page, "sensor.p3", 2.373456789012345)
    cap = "2.37345678901234"
    for slider in (min_slider, max_slider):
        assert slider.get_attribute("aria-valuemax") == cap
        slider.press("Home")
        slider.press("End")
        assert float(slider.get_attribute("aria-valuenow")) == float(cap)
    min_slider.press("Home")
    save = page.get_by_role("button", name="儲存共用門檻", exact=True)
    save.click()
    page.get_by_text("已儲存並重新讀回確認。", exact=True).wait_for()
    [write] = zone_writes(page)
    assert write["changes"]["zones"][0]["refill"] == [0, float(cap)]
    update_scale(page, "sensor.p3", 7)
    max_slider.press("End")
    min_slider.press("End")
    for slider in (min_slider, max_slider):
        assert slider.get_attribute("aria-valuemax") == "3"
        assert slider.get_attribute("aria-valuenow") == "3"
    for label in ("低告警門檻", "高告警門檻"):
        alarm = page.get_by_role("slider", name=f"Water zone · {label}", exact=True)
        assert alarm.get_attribute("aria-valuemax") == "3"


def test_scale_refresh_restores_a_clamped_saved_thumb_without_drafting(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    update_scale(page, "sensor.p1", 2)
    expand_thresholds(page)
    max_slider = refill_slider(page, "max")
    expect(max_slider).to_have_attribute("aria-disabled", "false")
    assert max_slider.get_attribute("aria-valuenow") == "1.5"
    max_slider.focus()
    max_slider.evaluate("node => { window.originalRefillGrip = node; }")
    update_scale(page, "sensor.p1", 0.75)
    # Model retention: the position clamps at the new cap, the exact value
    # stays on the chip, and the grip node keeps its identity and focus.
    assert max_slider.get_attribute("aria-valuenow") == "1.5"
    assert gauge_chip_text(page, "refill", "hi") == "1.50 上限"
    assert max_slider.evaluate("node => node === window.originalRefillGrip && node.getRootNode().activeElement === node")
    save = page.get_by_role("button", name="儲存共用門檻", exact=True)
    expect(save).to_be_disabled()
    expect(page.get_by_role("button", name="取消修改", exact=True)).to_be_disabled()
    update_scale(page, "sensor.p1", None)
    expect(max_slider).to_have_attribute("aria-disabled", "true")
    update_scale(page, "sensor.p1", 2)
    expect(max_slider).to_have_attribute("aria-disabled", "false")
    assert max_slider.get_attribute("aria-valuenow") == "1.5"
    expect(save).to_be_disabled()
    assert zone_writes(page) == []


def test_failed_settings_read_retries_until_loadable(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("window.UNINUS_ZONE_RETRY_MS = 250")
    page.evaluate(
        """() => {
            const original = hass.callWS;
            window.__attempts = 0;
            hass.callWS = async (msg) => {
                if (msg.type.endsWith('/config_get')) {
                    window.__attempts += 1;
                    if (window.__attempts === 1) throw {code: 'settings_unavailable'};
                }
                return original(msg);
            };
        }""")
    expand_thresholds(page)
    refill = refill_slider(page, "min")
    # The first read fails with the sanitized message...
    page.get_by_text("無法安全讀取整合設定", exact=False).wait_for()
    assert gauge_disabled(page, "refill", "lo")
    page.get_by_role("slider", name="Water zone · 低告警門檻", exact=True).wait_for()
    # ...and the timer-driven retry recovers without any user interaction.
    # Recovery shows as the alarm slider becoming editable again (the refill
    # stays locked because this fixture has no scale — defect ② still applies).
    page.wait_for_function(
        "() => card.shadowRoot.querySelector('[data-grip=\"alarm:lo\"]').getAttribute('aria-disabled') !== 'true'",
        timeout=5000)
    assert gauge_disabled(page, "refill", "lo")
    attempts = page.evaluate("window.__attempts")
    assert attempts >= 2, f"expected a retry, saw {attempts} config_get attempts"


def test_topology_wait_message_replaces_generic_failure(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("window.UNINUS_ZONE_RETRY_MS = 250")
    page.evaluate(
        """() => {
            const original = hass.callWS;
            hass.callWS = async (msg) => {
                if (msg.type.endsWith('/config_get')) throw {code: 'topology_restart_required'};
                return original(msg);
            };
        }""")
    expand_thresholds(page)
    page.get_by_text("Topology 移轉等待新的 Home Assistant 程序", exact=False).wait_for()
    # Every retry keeps failing, so the message never flaps to the generic one.
    page.wait_for_timeout(700)
    assert "無法讀取共用設定" not in page.locator(".zone-thresholds").text_content()

def test_gauge_cross_clamp_blocks_crossed_values(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("window.UNINUS_ZONE_RETRY_MS = 250")
    expand_thresholds(page)
    from test_dashboard_editor import open_scale_editor

    open_scale_editor(page)
    scale = page.locator("input[data-tank-id]")
    scale.fill("2")
    page.get_by_role("button", name="套用量程", exact=True).click()
    page.get_by_text("已套用並重新讀回確認。", exact=True).wait_for()
    page.evaluate(
        """() => {
            hass.states['sensor.p1'].attributes.uninus_water_display.scale_max_m = 2;
            card.hass = {...hass};
        }""")
    ensure_thresholds_open(page)
    lo = refill_slider(page, "min")
    hi = refill_slider(page, "max")
    expect(hi).to_have_attribute("aria-disabled", "false")
    # Dragging the lower grip past the upper grip stops at the upper value.
    set_gauge(page, "refill", "lo", 1.9)
    assert lo.get_attribute("aria-valuenow") == "1.5"
    # Keyboard End clamps the same way; raising the upper grip lets the lower follow.
    lo.press("End")
    assert lo.get_attribute("aria-valuenow") == "1.5"
    hi.press("End")
    assert hi.get_attribute("aria-valuenow") == "2"
    lo.press("End")
    assert lo.get_attribute("aria-valuenow") == "2"
    # Alarms share the same range gate (zone scale is 2 here), so their cap
    # follows the refill cap; an unset high still does not constrain low.
    a_lo = page.get_by_role("slider", name="Water zone · 低告警門檻", exact=True)
    a_hi = page.get_by_role("slider", name="Water zone · 高告警門檻", exact=True)
    assert a_lo.get_attribute("aria-valuemax") == "2"
    a_lo.press("End")
    assert a_lo.get_attribute("aria-valuenow") == "2"
    a_hi.press("Home")
    assert a_hi.get_attribute("aria-valuenow") == "2"
    # Only the earlier scale-apply write exists; no zone threshold write.
    assert page.evaluate("wire.filter(m => m.type.endsWith('/config_save') && m.changes.zones)") == []
