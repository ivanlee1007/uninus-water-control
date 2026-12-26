"""Offline Chromium: native-editor surface and shared parameter ownership."""

import pytest

from test_dashboard_browser import browser_page, playwright, set_gauge  # noqa: F401
from test_dashboard_editor import MOUNT_EDITOR, SETUP, open_scale_editor

expect = playwright.expect


@pytest.mark.parametrize('direction, field', [('低', 'low_alarm_enabled'), ('高', 'high_alarm_enabled')])
def test_alarm_checkbox_saves_only_its_flag_and_preserves_both_thresholds(browser_page, direction, field):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("() => Object.assign(server.zones[0], {alarm:[0.25,12], high_alarm:[2.75,15]})")
    details = page.locator('.zone-thresholds')
    details.locator('summary').click()
    toggle = details.get_by_role('checkbox', name=f'Water zone · 啟用{direction}液位告警', exact=True)
    expect(toggle).to_be_checked()
    expect(details.get_by_role('slider', name='延遲')).to_have_count(0)
    toggle.uncheck()
    assert page.evaluate("wire.filter(m => m.type.endsWith('/config_save'))") == []
    details.get_by_role('button', name='取消修改').click()
    expect(toggle).to_be_checked()
    toggle.uncheck()
    details.get_by_role('button', name='儲存共用門檻').click()
    expect(details.get_by_text('已儲存並重新讀回確認。', exact=True)).to_be_visible()
    [write] = page.evaluate("wire.filter(m => m.type.endsWith('/config_save'))")
    assert write['changes'] == {'zones': [{'id': f'{1:032x}', field: False}]}
    assert write['if_revision'] == 'a' * 64 and write['if_source_snapshot'] == 'b' * 64
    assert page.evaluate("[server.zones[0].alarm, server.zones[0].high_alarm]") == [[0.25,12], [2.75,15]]
    expect(toggle).not_to_be_checked()


@pytest.mark.parametrize('direction, field', [('低', 'alarm_lower_m'), ('高', 'high_alarm_upper_m')])
def test_editing_either_direction_sends_only_its_numeric_field(browser_page, direction, field):
    page = browser_page
    page.evaluate(SETUP)
    details = page.locator('.zone-thresholds')
    assert details.locator('input[data-tank-id]').count() == 0
    details.locator('summary').click()
    low = details.get_by_role('slider', name='Water zone · 低告警門檻', exact=True)
    expect(low).to_have_attribute('aria-disabled', 'false')
    assert [low.get_attribute(key) for key in ('aria-valuemin', 'aria-valuemax')] == ['0', '3']
    high = details.get_by_role('slider', name='Water zone · 高告警門檻', exact=True)
    expect(high).to_have_attribute('aria-disabled', 'false')
    assert [high.get_attribute(key) for key in ('aria-valuemin', 'aria-valuemax')] == ['0', '3']
    assert details.get_by_role('checkbox').count() == 2
    # The two qualification-delay spinbuttons are the only number inputs.
    assert details.get_by_role('spinbutton').count() == 2
    assert details.get_by_role('slider', name='延遲').count() == 0
    save = details.get_by_role('button', name='儲存共用門檻', exact=True)
    expect(save).to_be_disabled()
    edited = low if direction == '低' else high
    edited.press('End')
    edited.press('ArrowLeft')

    assert page.evaluate("wire.filter(m => m.type.endsWith('/config_save'))") == []
    save.click()
    expect(details.get_by_text('已儲存並重新讀回確認。', exact=True)).to_be_visible()
    [write] = page.evaluate("wire.filter(m => m.type.endsWith('/config_save'))")
    assert write['changes'] == {'zones': [{'id': f'{1:032x}', field: 2.95}]}
    assert write['if_revision'] == 'a' * 64 and write['if_source_snapshot'] == 'b' * 64
    assert page.evaluate("wire.at(-1).type.endsWith('/config_get')")
    rule = 'alarm' if direction == '低' else 'high_alarm'
    other = 'high_alarm' if direction == '低' else 'alarm'
    assert page.evaluate('server.zones[0]')[rule] == [2.95, 0]
    assert page.evaluate('server.zones[0]').get(other) is None


def test_viewer_does_not_infer_enabled_alarm_from_a_retained_threshold(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("""() => {
        hass.user = {id:'viewer', is_admin:false};
        hass.states['sensor.p1'].attributes.uninus_water_display.alarm = [0.25, 12];
        card.hass = hass;
    }""")
    details = page.locator('.zone-thresholds')
    details.locator('summary').click()
    low = details.get_by_role('checkbox', name='Water zone · 啟用低液位告警', exact=True)
    expect(low).to_be_disabled()
    assert low.evaluate('el => el.indeterminate')
    expect(details.get_by_text('< 0.25 m', exact=True)).to_be_visible()
    assert page.evaluate('wire') == []


def test_live_high_alarm_projection_keeps_legacy_display(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("""() => {
        card.setConfig({type:'custom:uninus-water-dashboard',show_details:true});
        const level = hass.states['sensor.p1'];
        Object.assign(level.attributes.uninus_water_display, {alarm:[0.25,12],scale_max_m:4});
        level.attributes.uninus_water_high_alarm = {version:1,high_alarm:[2.75,15]};
        hass.states['binary_sensor.high'] = {entity_id:'binary_sensor.high',state:'off',attributes:{
            uninus_water_thresholds:{version:1,zone_id:id(1),tank_id:id(2),kind:'high_level_alarm'}
        }};
        window.push = () => { card.hass = {...hass, states:structuredClone(hass.states)}; };
        push();
    }""")
    expect(page.get_by_text('> 2.75 m', exact=True)).to_be_visible()
    expect(page.get_by_text('< 0.25 m', exact=True)).to_be_visible()
    delay_chip = page.locator('.zone-thresholds .chip').filter(has_text='告警延遲')
    expect(delay_chip).to_have_count(0)
    expect(page.get_by_text('15 秒', exact=False)).to_have_count(0)
    expect(page.get_by_text('0.5 – 1.5 m', exact=True)).to_be_visible()
    expect(page.get_by_text('水位量程：0–4 m', exact=True)).to_have_count(1)
    expect(page.get_by_text('高液位告警未觸發', exact=True)).to_be_visible()
    page.evaluate("() => { hass.states['binary_sensor.high'].state = 'on'; push(); }")
    expect(page.get_by_text('告警中 1 桶', exact=True)).to_be_visible()
    page.evaluate("() => { delete hass.states['binary_sensor.high']; push(); }")
    expect(page.get_by_text('高液位告警預覽無法取得', exact=True)).to_be_visible()
    page.evaluate("() => { hass.states['sensor.p1'].attributes.uninus_water_high_alarm.extra = true; push(); }")
    expect(page.get_by_text('> 2.75 m', exact=True)).to_have_count(0)
    expect(page.get_by_text('高液位告警預覽無法取得', exact=True)).to_have_count(0)
    expect(page.get_by_text('< 0.25 m', exact=True)).to_be_visible()
    assert page.evaluate('wire') == []


def test_legacy_pair_metadata_is_not_displayed_or_written_by_unrelated_edits(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("""() => {
        server.zones[0].alarm = [0.25,Number.MAX_VALUE];
        const attributes = hass.states['sensor.p1'].attributes;
        attributes.uninus_water_display.alarm = structuredClone(server.zones[0].alarm);
        card.hass = hass;
    }""")
    details = page.locator('.zone-thresholds')
    details.locator('summary').click()
    high = page.get_by_role('slider', name='Water zone · 高告警門檻', exact=True)
    expect(high).to_have_attribute('aria-disabled', 'false')
    expect(details.get_by_text('1.7976931348623157e+308 秒', exact=True)).to_have_count(0)
    set_gauge(page, 'alarm', 'hi', 2.75)
    save = page.get_by_role('button', name='儲存共用門檻')
    assert page.evaluate("wire.filter(m => m.type.endsWith('/config_save'))") == []
    save.click()
    expect(details.get_by_text('已儲存並重新讀回確認。', exact=True)).to_be_visible()
    open_scale_editor(page)
    scale = page.locator('input[data-tank-id]')
    expect(scale).to_be_enabled()
    scale.fill('4.25')
    page.get_by_role('button', name='套用量程').click()
    expect(page.get_by_text('已套用並重新讀回確認。', exact=True)).to_be_visible()
    assert page.evaluate("wire.filter(m => m.type.endsWith('/config_save')).map(m => m.changes)") == [
        {'zones': [{'id': f'{1:032x}', 'high_alarm_upper_m': 2.75}]},
        {'tanks': [{'id': f'{2:032x}', 'scale_max_m': 4.25}]},
    ]
    assert page.evaluate('server.zones[0].high_alarm[1] === 0 && server.zones[0].alarm[1] === Number.MAX_VALUE')


def test_clearing_legacy_low_does_not_require_any_delay_edit(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("""() => {
        server.zones[0].alarm = [0.25, 2147483904];
        server.zones[0].high_alarm = [2.75, 2147483647];
        card.hass = hass;
    }""")
    details = page.locator('.zone-thresholds')
    details.locator('summary').click()
    clear = details.get_by_role('button', name='清除低告警門檻')
    expect(clear).to_be_enabled()
    clear.click()
    save = details.get_by_role('button', name='儲存共用門檻')
    expect(save).to_be_enabled()
    assert page.evaluate("wire.filter(m => m.type.endsWith('/config_save'))") == []
    save.click()
    expect(details.get_by_text('已儲存並重新讀回確認。', exact=True)).to_be_visible()
    [write] = page.evaluate("wire.filter(m => m.type.endsWith('/config_save'))")
    assert write['changes'] == {'zones': [{'id': f'{1:032x}', 'alarm_lower_m': None}]}
    assert page.evaluate('server.zones[0].high_alarm') == [2.75, 2147483647]


def test_delay_inputs_prefill_and_save_the_flat_qualification_fields(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("""() => {
        Object.assign(server.zones[0], {alarm: [0.25, 12], refill_delay_seconds: 7});
        hass.states['sensor.p1'].attributes.uninus_water_display.scale_max_m = 4;
        card.hass = {...hass, states: structuredClone(hass.states)};
    }""")
    details = page.locator('.zone-thresholds')
    details.locator('summary').click()
    alarm_delay = page.get_by_role('spinbutton', name='Water zone · 告警延遲', exact=True)
    refill_delay = page.get_by_role('spinbutton', name='Water zone · 補水延遲', exact=True)
    expect(alarm_delay).to_have_value('12')
    expect(refill_delay).to_have_value('7')
    expect(alarm_delay).to_be_enabled()
    expect(refill_delay).to_be_enabled()
    alarm_delay.fill('30')
    save = details.get_by_role('button', name='儲存共用門檻', exact=True)
    expect(save).to_be_enabled()
    save.click()
    expect(details.get_by_text('已儲存並重新讀回確認。', exact=True)).to_be_visible()
    [write] = page.evaluate("wire.filter(m => m.type.endsWith('/config_save'))")
    assert write['changes'] == {'zones': [{'id': f'{1:032x}', 'alarm_delay_seconds': 30}]}
    assert page.evaluate('server.zones[0].alarm') == [0.25, 30]
    expect(alarm_delay).to_have_value('30')
    # Gating: with no threshold left, the alarm delay input is disabled.
    details.get_by_role('button', name='清除低告警門檻').click()
    expect(alarm_delay).to_be_disabled()


@pytest.mark.parametrize('denied_by', ['zone_save', 'scale_reload'])
def test_settings_denial_revokes_same_connection_peers_and_fences_late_success(browser_page, denied_by):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("""() => {
        window.deny = false;
        window.hold = false;
        hass.callWS = async msg => {
            if (deny && msg.type.startsWith('uninus_water_control/')) {
                wire.push(structuredClone(msg));
                throw Object.assign(new Error('denied'), {code:'unauthorized'});
            }
            const result = await ws(msg);
            if (hold && msg.type.endsWith('/config_get')) {
                return new Promise(resolve => { window.releaseSettings = () => resolve(result); });
            }
            return result;
        };
        server.zones[0].tanks[0].scale_max_m = 9.123;
        server.zones[0].high_alarm = [5.987,14];
        card.hass = hass;
        window.peer = mount();
    }""")
    cards = page.locator('uninus-water-dashboard')
    card = cards.nth(0)
    peer = cards.nth(1)
    summary = card.locator('.zone-thresholds summary')
    summary.click()
    upper = card.get_by_role('slider', name='Water zone · 高告警門檻', exact=True)
    saved_upper = card.get_by_text('> 5.987 m', exact=True)
    expect(saved_upper).to_be_visible()
    expect(upper).to_have_attribute('aria-valuetext', '5.987 m')
    set_gauge(page, 'alarm', 'hi', 2.65)
    drafted_upper = card.get_by_text('> 2.65 m', exact=True)
    expect(drafted_upper).to_be_visible()
    editor = page.locator('uninus-water-dashboard-editor')
    if denied_by == 'zone_save':
        open_scale_editor(page)
        scale = editor.locator('input[data-tank-id]')
        expect(scale).to_have_value('9.123')
        scale.fill('8.765')
    page.evaluate('hold = true')
    peer_summary = peer.locator('.zone-thresholds summary')
    peer_summary.click()
    page.wait_for_function('typeof releaseSettings === "function"')
    page.evaluate('() => { hold = false; deny = true; }')
    if denied_by == 'zone_save':
        card.get_by_role('button', name='儲存共用門檻').click()
    else:
        open_scale_editor(page)
    reload = editor.get_by_role('button', name='重新讀取量程')
    expect(reload).to_be_disabled()
    expect(editor.locator('input[data-tank-id]')).to_have_count(0)
    expect(drafted_upper).to_have_count(0)
    expect(saved_upper).to_have_count(0)
    expect(card.get_by_text('14 秒', exact=True)).to_have_count(0)
    page.evaluate('releaseSettings()')
    expect(peer.get_by_text('> 5.987 m', exact=True)).to_have_count(0)
    expect(peer.get_by_text('14 秒', exact=True)).to_have_count(0)
    count = page.evaluate('wire.length')
    page.evaluate("""() => {
        deny = false;
        const echo = {...hass, states:structuredClone(hass.states)};
        card.hass = peer.hass = editor.hass = echo;
        editor.setConfig({type:'custom:uninus-water-dashboard',display_mode:'dense'});
        for (const x of [card,peer]) x.shadowRoot.querySelector('details.zone-thresholds').open = true;
    }""")
    expect(reload).to_be_disabled()
    expect(upper).to_have_attribute('aria-disabled', 'true')
    assert page.evaluate('wire.length') == count
    page.evaluate("""() => {
        const renewed = {...hass, connection:{connected:true}};
        card.hass = peer.hass = editor.hass = renewed;
    }""")
    expect(reload).to_be_enabled()
    reload.click()
    expect(editor.locator('input[data-tank-id]')).to_have_value('9.123')
    summary.click()
    expect(saved_upper).to_be_visible()
    expect(upper).to_have_attribute('aria-valuetext', '5.987 m')


def test_scale_tab_has_explicit_shared_apply_and_fresh_readback(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate(MOUNT_EDITOR)
    assert page.evaluate('wire') == []
    assert page.locator('iframe').count() == 0
    tabs = page.get_by_role('tab')
    assert tabs.all_text_contents() == ['顯示', '顯示範圍', '每桶量程', '設備清單', '操作履歷', '共用告警']
    tabs.first.focus()
    page.keyboard.press('ArrowRight')
    expect(tabs.nth(1)).to_be_focused()
    assert page.evaluate('wire') == []
    page.keyboard.press('ArrowRight')
    scale = page.locator('input[data-tank-id]')
    expect(scale).to_be_enabled()
    apply = page.get_by_role('button', name='套用量程', exact=True)
    expect(apply).to_be_disabled()
    scale.fill('2.75')
    apply.click()
    expect(page.get_by_text('已套用並重新讀回確認。', exact=True)).to_be_visible()
    [write] = page.evaluate("wire.filter(x => x.type.endsWith('/config_save'))")
    assert write['changes'] == {'tanks': [{'id': '0' * 31 + '2', 'scale_max_m': 2.75}]}
    assert write['if_revision'] == 'a' * 64
    assert page.evaluate("wire.at(-1).type.endsWith('/config_get')")
    assert page.evaluate('activity.events') == []
    expect(scale).to_have_value('2.75')


def test_settings_failures_stay_local_and_obsolete_denial_cannot_latch_a_reconnected_session(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("""() => {
        window.transportMode = 'normal';
        window.scaleWS = async msg => {
            if (!msg.type.endsWith('/config_get') || transportMode === 'normal') return ws(msg);
            wire.push(structuredClone(msg));
            if (transportMode === 'generic') throw {code:'settings_unavailable'};
            return new Promise((_, reject) => {window.finishDenied = () => reject({code:'unauthorized'});});
        };
        server.zones[0].high_alarm = [2.75,15];
    }""")
    summary = page.locator('.zone-thresholds summary')
    summary.click()
    upper = page.get_by_role('slider', name='Water zone · 高告警門檻', exact=True)
    expect(upper).to_have_attribute('aria-valuenow', '2.75')
    set_gauge(page, 'alarm', 'hi', 2.95)
    page.evaluate(MOUNT_EDITOR)
    page.evaluate("""() => { editor.hass = {...hass,callWS:scaleWS}; transportMode = 'generic'; }""")
    page.get_by_role('tab', name='每桶量程').click()
    expect(page.get_by_text('無法安全讀取整合設定', exact=False)).to_be_visible()
    expect(upper).to_have_attribute('aria-valuenow', '2.95')
    expect(upper).to_have_attribute('aria-disabled', 'false')
    reload = page.get_by_role('button', name='重新讀取量程')
    page.evaluate("transportMode = 'hold'")
    reload.click()
    page.wait_for_function('typeof finishDenied === "function"')
    page.evaluate("""() => {
        for (const connected of [false,true]) {
            card.hass = {...hass,connected};
            editor.hass = {...hass,connected,callWS:scaleWS};
        }
        transportMode = 'normal';
    }""")
    summary.click()
    expect(upper).to_have_attribute('aria-valuenow', '2.75')
    page.evaluate('finishDenied()')
    expect(reload).to_be_enabled()
    expect(upper).to_have_attribute('aria-disabled', 'false')
    reload.click()
    expect(page.locator('input[data-tank-id]')).to_be_enabled()


@pytest.mark.parametrize('enabled', [True, False])
def test_new_threshold_can_be_saved_with_an_explicit_alarm_flag(browser_page, enabled):
    page = browser_page
    page.evaluate(SETUP)
    details = page.locator('.zone-thresholds')
    details.locator('summary').click()
    low = details.get_by_role('checkbox', name='Water zone · 啟用低液位告警', exact=True)
    expect(low).to_be_enabled()
    low.check()
    expect(details.get_by_role('button', name='儲存共用門檻', exact=True)).to_be_disabled()
    expect(details.get_by_text('請先設定低液位告警門檻。')).to_be_visible()
    set_gauge(page, 'alarm', 'lo', 0.25)
    if not enabled:
        low.uncheck()
    details.get_by_role('button', name='儲存共用門檻', exact=True).click()
    expect(details.get_by_text('已儲存並重新讀回確認。', exact=True)).to_be_visible()
    assert page.evaluate('server.zones[0].alarm') == [0.25, 0]
    assert page.evaluate('server.zones[0].low_alarm_enabled') is enabled
    assert page.evaluate("wire.filter(x => x.type.endsWith('/config_save')).map(x => x.changes)") == [
        {'zones': [{'id': f'{1:032x}', 'alarm_lower_m': 0.25, 'low_alarm_enabled': enabled}]},
    ]


def test_save_does_not_confirm_an_ignored_enable_flag(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("""() => {
        Object.assign(server.zones[0], {alarm: [0.25, 12], high_alarm: [2.75, 12]});
        hass.callWS = async msg => {
            const reply = await ws(msg);
            if (msg.type.endsWith('/config_save')) {
                server.zones[0].high_alarm_enabled = reply.zones[0].high_alarm_enabled = true;
            }
            return reply;
        };
        card.hass = hass;
    }""")
    details = page.locator('.zone-thresholds')
    details.locator('summary').click()
    high = details.get_by_role('checkbox', name='Water zone · 啟用高液位告警', exact=True)
    expect(high).to_be_enabled()
    high.uncheck()
    save = details.get_by_role('button', name='儲存共用門檻')
    save.click()
    expect(details.get_by_text('無法確認', exact=False)).to_be_visible()
    expect(high).not_to_be_checked()
    expect(save).to_be_disabled()
    assert page.evaluate("wire.filter(m => m.type.endsWith('/config_save')).length") == 1
    assert page.evaluate("wire.at(-1).type.endsWith('/config_get')")


@pytest.mark.parametrize('direction, field', [('低', 'alarm_lower_m'), ('高', 'high_alarm_upper_m')])
def test_clearing_either_threshold_leaves_the_other_unchanged(browser_page, direction, field):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("() => Object.assign(server.zones[0], {alarm: [0.25, 12], high_alarm: [2.75, 12]})")
    details = page.locator('.zone-thresholds')
    details.locator('summary').click()
    clear = details.get_by_role('button', name=f'清除{direction}告警門檻', exact=True)
    other = details.get_by_role('button', name=f'清除{"高" if direction == "低" else "低"}告警門檻', exact=True)
    toggle = details.get_by_role('checkbox', name=f'Water zone · 啟用{direction}液位告警', exact=True)
    expect(clear).to_be_enabled()
    clear.click()
    expect(clear).to_be_disabled()
    expect(toggle).not_to_be_checked()
    other.click()
    details.get_by_role('button', name='取消修改', exact=True).click()
    expect(clear).to_be_enabled()
    expect(other).to_be_enabled()
    expect(toggle).to_be_checked()
    clear.click()
    assert page.evaluate("wire.filter(m => m.type.endsWith('/config_save'))") == []
    details.get_by_role('button', name='儲存共用門檻', exact=True).click()
    expect(details.get_by_text('已儲存並重新讀回確認。', exact=True)).to_be_visible()
    [write] = page.evaluate("wire.filter(m => m.type.endsWith('/config_save'))")
    assert write['changes'] == {'zones': [{'id': f'{1:032x}', field: None}]}
    zone = page.evaluate('server.zones[0]')
    assert zone.get('alarm') == (None if direction == '低' else [0.25, 12])
    assert zone.get('high_alarm') == (None if direction == '高' else [2.75, 12])


def test_clearing_last_threshold_drops_a_redundant_enable_draft(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("() => { server.zones[0].alarm = [0.25, 12]; }")
    details = page.locator('.zone-thresholds')
    details.locator('summary').click()
    low = details.get_by_role('checkbox', name='Water zone · 啟用低液位告警', exact=True)
    expect(low).to_be_enabled()
    low.uncheck()
    details.get_by_role('button', name='清除低告警門檻').click()
    details.get_by_role('button', name='儲存共用門檻', exact=True).click()
    expect(details.get_by_text('已儲存並重新讀回確認。', exact=True)).to_be_visible()
    [write] = page.evaluate("wire.filter(m => m.type.endsWith('/config_save'))")
    assert write['changes'] == {'zones': [{'id': f'{1:032x}', 'alarm_lower_m': None}]}
    expect(low).not_to_be_checked()


def test_high_alarm_readonly_counts_union_of_high_and_low(browser_page):
    page = browser_page
    page.evaluate("""() => {
        window.card = normalCard();
        card.setConfig({type:'custom:uninus-water-dashboard',show_details:true});
        const alarm = (entity_id, kind, tank) => ({entity_id,state:'on',attributes:{
            uninus_water_thresholds:{version:1,zone_id:id(1),tank_id:id(tank),kind}
        }});
        card.hass = snapshot({'sensor.p1':projection(1), 'sensor.p2':projection(2),
          'binary_sensor.low':alarm('binary_sensor.low','low_level_alarm',1),
          'binary_sensor.high':alarm('binary_sensor.high','high_level_alarm',1),
          'binary_sensor.high2':alarm('binary_sensor.high2','high_level_alarm',2)});
        document.querySelector('#area').append(card);
    }""")
    expect(page.get_by_text('告警中 2 桶', exact=True)).to_be_visible()
    rows = page.locator('[data-preview-kind="high_level_alarm"]')
    assert rows.count() == 2
    rows.first.click()
    assert page.evaluate('activity.events') == [['hass-more-info', {'entityId': 'binary_sensor.high'}]]


def test_scale_unset_sends_only_the_changed_tank_and_survives_editor_cancel(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("""() => {
        server.zones[0].tanks[0].scale_max_m = 3.625;
        server.zones[0].high_alarm = [3, 11];
        server.zones.push({id:id(8),name:'西區',refill:null,alarm:[0.05,9],
            tanks:[{id:id(9),name:'同名桶',scale_max_m:7.125}]});
    }""")
    open_scale_editor(page)
    east = page.locator(f'input[data-tank-id="{2:032x}"]')
    west = page.locator(f'input[data-tank-id="{9:032x}"]')
    expect(east).to_have_value('3.625')
    expect(west).to_have_value('7.125')
    assert page.get_by_role('group', name='東區').count() == 1
    assert page.get_by_role('group', name='西區').count() == 1
    assert page.get_by_text('套用會立即生效並影響所有卡片', exact=False).is_visible()
    east.fill('')
    page.get_by_role('button', name='套用量程', exact=True).click()
    expect(page.get_by_text('已套用並重新讀回確認。', exact=True)).to_be_visible()
    page.evaluate('editor.remove()')
    assert page.evaluate('server.zones[0].tanks[0].scale_max_m') is None
    assert page.evaluate('server.zones[1].tanks[0].scale_max_m') == 7.125
    assert page.evaluate('server.zones[0].high_alarm') == [3, 11]
    assert page.evaluate("wire.filter(m => m.type.endsWith('/config_save')).map(m => m.changes)") == [
        {'tanks': [{'id': f'{2:032x}', 'scale_max_m': None}]},
    ]
    assert page.evaluate('activity.events') == []


def test_scale_tab_non_admin_cannot_read_and_late_authorized_read_is_purged(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("""() => {
        window.hold = true;
        window.admin = {...hass, callWS: (msg) => {
            if (!hold || !msg.type.endsWith('/config_get')) return ws(msg);
            wire.push(msg);
            return new Promise(resolve => window.resolveRead = resolve);
        }};
        hass = {...admin, user:{id:'admin',is_admin:false}};
    }""")
    open_scale_editor(page)
    assert page.evaluate('wire') == []
    reload = page.get_by_role('button', name='重新讀取量程', exact=True)
    expect(reload).to_be_disabled()
    page.evaluate('editor.hass = admin')
    assert page.evaluate('wire') == []
    reload.click()
    page.wait_for_function('typeof resolveRead === "function"')
    page.evaluate('editor.hass = hass')
    page.evaluate('resolveRead(structuredClone(server))')
    expect(reload).to_be_disabled()
    assert page.locator('input[data-tank-id]').count() == 0
    assert page.evaluate('wire.length') == 2


@pytest.mark.parametrize('transition', ['transport', 'config', 'target', 'detach', 'tab'])
def test_scale_save_held_at_discovery_cannot_migrate_or_duplicate(browser_page, transition):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("""() => {
        window.hold = false;
        hass.callWS = msg => {
            if (!hold || msg.type !== 'config_entries/get') return ws(msg);
            wire.push(msg);
            return new Promise(resolve => window.resolveDiscovery = resolve);
        };
    }""")
    open_scale_editor(page)
    scale = page.locator('input[data-tank-id]')
    expect(scale).to_be_enabled()
    scale.fill('3.25')
    apply = page.get_by_role('button', name='套用量程', exact=True)
    page.evaluate('hold = true')
    apply.click()
    page.wait_for_function('typeof resolveDiscovery === "function"')
    expect(apply).to_be_disabled()
    page.evaluate("""(transition) => {
        switch (transition) {
            case 'transport': editor.hass = {...hass, connection:{connected:true}, callWS:ws}; break;
            case 'config': editor.setConfig({type:'custom:uninus-water-dashboard',tank_ids:[id(2)]}); break;
            case 'target': editor.hass = {...hass, states:{'sensor.rebound':hass.states['sensor.p1']}}; break;
            case 'detach': editor.remove(); document.querySelector('#area').append(editor); break;
        }
    }""", transition)
    if transition == 'tab':
        page.get_by_role('tab', name='顯示', exact=True).click()
    if transition in {'tab', 'detach'}:
        page.get_by_role('tab', name='每桶量程', exact=True).click()
    assert scale.count() == 0
    reload = page.get_by_role('button', name='重新讀取量程', exact=True)
    expect(reload).to_be_disabled()
    assert page.evaluate('wire.length') == 3
    page.evaluate('() => { hold = false; resolveDiscovery(structuredClone(entries)); }')
    if transition == 'detach':
        expect(reload).to_be_disabled()
        assert page.evaluate('wire.length') == 3
        page.evaluate('editor.hass = hass')
    expect(reload).to_be_enabled()
    assert scale.count() == 0
    assert page.evaluate('wire.length') == 3
    reload.click()
    expect(scale).to_have_value('')
    assert page.evaluate("!wire.some(m => m.type.endsWith('/config_save'))")


def test_scale_readback_mismatch_does_not_acknowledge_or_retry(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("""() => {
        window.wrote = false;
        hass.callWS = async msg => {
            if (msg.type.endsWith('/config_save')) wrote = true;
            const response = await ws(msg);
            if (wrote && msg.type.endsWith('/config_get')) response.zones[0].tanks[0].scale_max_m = null;
            return response;
        };
    }""")
    open_scale_editor(page)
    scale = page.locator('input[data-tank-id]')
    scale.fill('3.25')
    apply = page.get_by_role('button', name='套用量程', exact=True)
    apply.click()
    expect(page.get_by_text('無法確認是否已套用', exact=False)).to_be_visible()
    expect(apply).to_be_disabled()
    expect(scale).to_have_value('3.25')
    assert page.evaluate("wire.filter(m => m.type.endsWith('/config_save')).length") == 1
    assert page.evaluate('activity.events') == []


def test_scale_readback_after_demotion_does_not_restore_draft_or_acknowledge(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("""() => {
        window.wrote = false;
        hass.callWS = async msg => {
            if (msg.type.endsWith('/config_save')) wrote = true;
            const response = await ws(msg);
            if (wrote && msg.type.endsWith('/config_get')) {
                return new Promise(resolve => window.finishReadback = () => resolve(response));
            }
            return response;
        };
    }""")
    open_scale_editor(page)
    scale = page.locator('input[data-tank-id]')
    scale.fill('4.25')
    page.get_by_role('button', name='套用量程', exact=True).click()
    page.wait_for_function('typeof finishReadback === "function"')
    assert page.evaluate('server.zones[0].tanks[0].scale_max_m') == 4.25
    page.evaluate('editor.hass = {...hass,user:{id:"admin",is_admin:false}}')
    assert scale.count() == 0
    page.evaluate('editor.hass = hass')
    reload = page.get_by_role('button', name='重新讀取量程', exact=True)
    expect(reload).to_be_disabled()
    page.evaluate('() => { wrote = false; finishReadback(); }')
    expect(reload).to_be_enabled()
    assert page.get_by_text('已套用並重新讀回確認。', exact=True).count() == 0
    assert scale.count() == 0
    assert page.evaluate("wire.filter(m => m.type.endsWith('/config_save')).length") == 1
    reload.click()
    expect(scale).to_have_value('4.25')
    assert page.get_by_text('已套用並重新讀回確認。', exact=True).count() == 0


def test_scale_draft_input_survives_equivalent_host_echo_and_live_telemetry(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    open_scale_editor(page)
    scale = page.locator('input[data-tank-id]')
    expect(scale).to_be_enabled()
    scale.press('3')
    page.evaluate("""() => {
        window.draftInput = editor.shadowRoot.querySelector('input[data-tank-id]');
        editor.setConfig({display_mode:'thin',tank_ids:[],show_details:false,type:'custom:uninus-water-dashboard'});
        const states = structuredClone(hass.states);
        states['sensor.p1'].state = '2.125';
        editor.hass = {...hass, states};
    }""")
    expect(scale).to_be_focused()
    page.keyboard.type('.625')
    expect(scale).to_have_value('3.625')
    assert scale.evaluate('el => el === draftInput')
    assert page.evaluate('wire.length') == 2
    assert page.evaluate('activity.events') == []
