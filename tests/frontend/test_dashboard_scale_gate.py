"""Scale-gated refill controls (defect ②) and settings reload recovery (defect ⑥).

Not a native Home Assistant frontend test. Uses the shared controlled-Chromium
fixture (tests/frontend/test_dashboard_browser.py) with the editor's stub WS
server (tests/frontend/test_dashboard_editor.py SETUP).
"""

from test_dashboard_browser import browser_page
from test_dashboard_editor import SETUP, expect


def expand_thresholds(page):
    page.locator(".zone-thresholds summary").click()


def ensure_thresholds_open(page):
    # Clicking a details that is already open would close it; a closed panel
    # leaves its controls out of the accessibility tree, so query by attribute.
    if page.evaluate("() => card.shadowRoot.querySelector('.zone-thresholds').open") is False:
        page.locator(".zone-thresholds summary").click()


def refill_slider(page, which):
    label = "補水下限" if which == "min" else "補水上限"
    return page.get_by_role("slider", name=f"Water zone · {label}", exact=True)


def set_slider(page, which, value):
    page.evaluate(
        """([which, value]) => {
            const label = which === 'min' ? '補水下限' : '補水上限';
            const input = card.shadowRoot.querySelector(
                `input[aria-label="Water zone · ${label}"]`);
            const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
            set.call(input, String(value));
            input.dispatchEvent(new Event('input', {bubbles: true}));
            input.dispatchEvent(new Event('change', {bubbles: true}));
        }""", [which, value])


def update_scale(page, entity, scale):
    page.evaluate(
        """([entity, scale]) => {
            hass.states[entity].attributes.uninus_water_display.scale_max_m = scale;
            card.hass = {...hass};
        }""", [entity, scale])


def slider_output(slider):
    return slider.evaluate("node => node.parentElement.querySelector('output').textContent")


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
    assert min_slider.is_disabled() and max_slider.is_disabled()
    hint = page.locator(".scale-hint")
    assert hint.is_visible()
    assert "1 桶尚未設定水位量程" in hint.text_content()
    # Alarm controls stay available: only refill depends on a known scale.
    assert page.get_by_role("slider", name="Water zone · 低告警門檻", exact=True).is_enabled()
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
    assert min_slider.is_enabled() and max_slider.is_enabled()
    assert page.locator(".scale-hint").is_hidden()
    # Valid while entered, this draft exceeds the cap after a public refresh.
    # The native thumb must clamp, but an explicit Save must still reject the
    # now-invalid draft rather than silently submitting the thumb's value.
    max_slider.press("End")
    assert max_slider.input_value() == "2"
    save = page.get_by_role("button", name="儲存共用門檻", exact=True)
    assert save.is_enabled()
    update_scale(page, "sensor.p1", 1.6)
    assert max_slider.input_value() == "1.6"
    assert slider_output(max_slider) == "2.00 m"
    assert save.is_disabled()
    assert "量程" in (page.locator(".zone-thresholds-help").nth(1).text_content() or "")
    save.dispatch_event("click")  # Exercise the handler guard, not just disabled UI.
    assert zone_writes(page) == []
    page.get_by_role("button", name="取消修改", exact=True).click()
    assert max_slider.input_value() == "1.5"
    # Inside the new cap a deliberate refill change still saves normally.
    set_slider(page, "min", 1.2)
    assert save.is_enabled()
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
    expect(max_slider).to_be_enabled()
    cap = "2.375"  # Exact endpoint even off the original 0.05 m grid.
    for slider in (min_slider, max_slider):
        assert slider.get_attribute("max") == cap
        slider.press("End")
        assert slider.input_value() == cap
        assert slider_output(slider) == f"{cap} m"
    min_slider.press("Home")
    # Chromium cannot represent the full physical cap as a native range value;
    # the UI must offer a reachable endpoint without ever rounding up past it.
    update_scale(page, "sensor.p3", 2.373456789012345)
    cap = "2.37345678901234"
    for slider in (min_slider, max_slider):
        assert slider.get_attribute("max") == cap
        slider.press("Home")
        slider.press("End")
        assert slider.evaluate("node => node.valueAsNumber") == float(cap)
        assert slider_output(slider) == f"{cap} m"
    min_slider.press("Home")
    save = page.get_by_role("button", name="儲存共用門檻", exact=True)
    save.click()
    page.get_by_text("已儲存並重新讀回確認。", exact=True).wait_for()
    [write] = zone_writes(page)
    assert write["changes"]["zones"][0]["refill"] == [0, float(cap)]
    update_scale(page, "sensor.p3", 7)
    for slider in (min_slider, max_slider):
        assert slider.get_attribute("max") == "5"
        slider.press("End")
        assert slider.input_value() == "5"
    for label in ("低告警門檻", "高告警門檻"):
        alarm = page.get_by_role("slider", name=f"Water zone · {label}", exact=True)
        assert alarm.get_attribute("max") == "5"
        assert alarm.get_attribute("step") == "0.05"


def test_scale_refresh_restores_a_clamped_saved_thumb_without_drafting(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    update_scale(page, "sensor.p1", 2)
    expand_thresholds(page)
    max_slider = refill_slider(page, "max")
    expect(max_slider).to_be_enabled()
    assert max_slider.input_value() == "1.5"
    max_slider.focus()
    max_slider.evaluate("node => { window.originalRefillMax = node; }")
    update_scale(page, "sensor.p1", 0.75)
    assert max_slider.input_value() == "0.75"
    assert slider_output(max_slider) == "1.50 m"
    assert max_slider.evaluate("node => node === originalRefillMax && node.getRootNode().activeElement === node")
    save = page.get_by_role("button", name="儲存共用門檻", exact=True)
    assert save.is_disabled()
    assert page.get_by_role("button", name="取消修改", exact=True).is_disabled()
    update_scale(page, "sensor.p1", None)
    assert max_slider.is_disabled()
    update_scale(page, "sensor.p1", 2)
    assert max_slider.is_enabled()
    assert max_slider.input_value() == "1.5"
    assert save.is_disabled()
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
    assert refill.is_disabled()
    page.get_by_role("slider", name="Water zone · 低告警門檻", exact=True).wait_for()
    # ...and the timer-driven retry recovers without any user interaction.
    # Recovery shows as the alarm slider becoming editable again (the refill
    # stays locked because this fixture has no scale — defect ② still applies).
    page.wait_for_function(
        "() => !card.shadowRoot.querySelector('input[aria-label=\"Water zone · 低告警門檻\"]').disabled",
        timeout=5000)
    assert refill.is_disabled()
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
