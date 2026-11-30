"""Offline Chromium: native-editor surface and shared parameter ownership."""

import pytest

from test_dashboard_browser import browser_page, playwright  # noqa: F401
from test_dashboard_editor import MOUNT_EDITOR, SETUP, open_scale_editor

expect = playwright.expect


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
    expect(page.get_by_text('≥ 2.75 m · 15 秒', exact=True)).to_be_visible()
    expect(page.get_by_text('≤ 0.25 m · 12 秒', exact=True)).to_be_visible()
    expect(page.get_by_text('0.5 – 1.5 m', exact=True)).to_be_visible()
    expect(page.get_by_text('水位量程：0–4 m', exact=True)).to_have_count(1)
    expect(page.get_by_text('高液位告警未觸發', exact=True)).to_be_visible()
    page.evaluate("() => { hass.states['binary_sensor.high'].state = 'on'; push(); }")
    expect(page.get_by_text('告警中 1 桶', exact=True)).to_be_visible()
    page.evaluate("() => { delete hass.states['binary_sensor.high']; push(); }")
    expect(page.get_by_text('高液位告警預覽無法取得', exact=True)).to_be_visible()
    page.evaluate("() => { hass.states['sensor.p1'].attributes.uninus_water_high_alarm.extra = true; push(); }")
    expect(page.get_by_text('≥ 2.75 m · 15 秒', exact=True)).to_have_count(0)
    expect(page.get_by_text('高液位告警預覽無法取得', exact=True)).to_have_count(0)
    expect(page.get_by_text('≤ 0.25 m · 12 秒', exact=True)).to_be_visible()
    assert page.evaluate('wire') == []


def test_legacy_low_delay_is_read_but_never_written_by_unrelated_high_or_scale_edit(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("""() => {
        server.zones[0].alarm = [0.25,Number.MAX_VALUE];
        const attributes = hass.states['sensor.p1'].attributes;
        attributes.uninus_water_display.alarm = structuredClone(server.zones[0].alarm);
        window.baseWS = ws;
        ws = async msg => {
            if (msg.type.endsWith('/config_save') && msg.changes.zones) {
                server.zones[0].high_alarm = msg.changes.zones[0].high_alarm;
            }
            const result = await baseWS(msg);
            if (msg.type.endsWith('/config_save') && msg.changes.tanks) server.revision = result.revision = 'd'.repeat(64);
            return result;
        };
        hass.callWS = ws;
        card.hass = hass;
    }""")
    details = page.locator('.zone-thresholds')
    details.locator('summary').click()
    high = page.get_by_role('checkbox', name='啟用高告警')
    expect(high).to_be_enabled()
    expect(details.get_by_text('≤ 0.25 m · 1.7976931348623157e+308 秒', exact=True)).to_be_visible()
    high.check()
    page.get_by_role('spinbutton', name='Water zone · 高告警門檻').fill('2.75')
    delay = page.get_by_role('spinbutton', name='Water zone · 高告警延遲')
    delay.fill('2147483648')
    save = page.get_by_role('button', name='儲存共用門檻')
    expect(save).to_be_disabled()
    assert page.evaluate("wire.filter(m => m.type.endsWith('/config_save'))") == []
    delay.fill('2147483647')
    save.click()
    expect(details.get_by_text('已儲存並重新讀回確認。', exact=True)).to_be_visible()
    open_scale_editor(page)
    scale = page.locator('input[data-tank-id]')
    expect(scale).to_be_enabled()
    scale.fill('4.25')
    page.get_by_role('button', name='套用量程').click()
    expect(page.get_by_text('已套用並重新讀回確認。', exact=True)).to_be_visible()
    assert page.evaluate("wire.filter(m => m.type.endsWith('/config_save')).map(m => m.changes)") == [
        {'zones': [{'id': f'{1:032x}', 'high_alarm': [2.75, 2147483647]}]},
        {'tanks': [{'id': f'{2:032x}', 'scale_max_m': 4.25}]},
    ]
    assert page.evaluate('server.zones[0].alarm[1] === Number.MAX_VALUE')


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
    upper = card.get_by_role('spinbutton', name='Water zone · 高告警門檻')
    expect(upper).to_have_value('5.987')
    upper.fill('7.654')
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
    expect(card.get_by_text('≥ 7.654 m · 14 秒', exact=True)).to_have_count(0)
    expect(card.get_by_text('≥ 5.987 m · 14 秒', exact=True)).to_have_count(0)
    page.evaluate('releaseSettings()')
    expect(peer.get_by_text('≥ 5.987 m · 14 秒', exact=True)).to_have_count(0)
    count = page.evaluate('wire.length')
    page.evaluate("""() => {
        deny = false;
        const echo = {...hass, states:structuredClone(hass.states)};
        card.hass = peer.hass = editor.hass = echo;
        editor.setConfig({type:'custom:uninus-water-dashboard',display_mode:'dense'});
        for (const x of [card,peer]) x.shadowRoot.querySelector('details.zone-thresholds').open = true;
    }""")
    expect(reload).to_be_disabled()
    expect(upper).to_be_disabled()
    assert page.evaluate('wire.length') == count
    page.evaluate("""() => {
        const renewed = {...hass, connection:{connected:true}};
        card.hass = peer.hass = editor.hass = renewed;
    }""")
    expect(reload).to_be_enabled()
    reload.click()
    expect(editor.locator('input[data-tank-id]')).to_have_value('9.123')
    summary.click()
    expect(upper).to_have_value('5.987')


def test_scale_tab_has_explicit_shared_apply_and_fresh_readback(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate(MOUNT_EDITOR)
    assert page.evaluate('wire') == []
    assert page.locator('iframe').count() == 0
    tabs = page.get_by_role('tab')
    assert tabs.all_text_contents() == ['顯示', '顯示範圍', '每桶量程', '設備清單']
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
    upper = page.get_by_role('spinbutton', name='Water zone · 高告警門檻')
    expect(upper).to_have_value('2.75')
    upper.fill('8.25')
    page.evaluate(MOUNT_EDITOR)
    page.evaluate("""() => { editor.hass = {...hass,callWS:scaleWS}; transportMode = 'generic'; }""")
    page.get_by_role('tab', name='每桶量程').click()
    expect(page.get_by_text('無法安全讀取整合設定', exact=False)).to_be_visible()
    expect(upper).to_have_value('8.25')
    expect(upper).to_be_enabled()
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
    expect(upper).to_have_value('2.75')
    page.evaluate('finishDenied()')
    expect(reload).to_be_enabled()
    expect(upper).to_be_enabled()
    reload.click()
    expect(page.locator('input[data-tank-id]')).to_be_enabled()


def test_header_has_independent_high_setting_and_no_scale_input(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("""() => {
        hass.callWS = async msg => {
            if (msg.type.endsWith('/config_save')) {
                for (const row of msg.changes.zones) {
                    if (row.high_alarm === null) delete server.zones[0].high_alarm;
                    else if ('high_alarm' in row) server.zones[0].high_alarm = row.high_alarm;
                }
                const old = server.revision;
                const reply = await ws(msg);
                if (old === reply.revision) server.revision = reply.revision = 'd'.repeat(64);
                return reply;
            }
            return ws(msg);
        };
        card.hass = hass;
    }""")
    details = page.locator('.zone-thresholds')
    assert details.locator('input[data-tank-id]').count() == 0
    details.locator('summary').click()
    high = page.get_by_role('checkbox', name='啟用高告警', exact=True)
    expect(high).to_be_enabled()
    high.check()
    page.get_by_role('spinbutton', name='Water zone · 高告警門檻', exact=True).fill('2.79')
    page.get_by_role('spinbutton', name='Water zone · 高告警延遲', exact=True).fill('13')
    save = page.get_by_role('button', name='儲存共用門檻', exact=True)
    save.click()
    expect(page.get_by_text('已儲存並重新讀回確認。', exact=True)).to_be_visible()
    high.uncheck()
    save.click()
    expect(page.get_by_text('已儲存並重新讀回確認。', exact=True)).to_be_visible()
    assert page.evaluate("wire.filter(x => x.type.endsWith('/config_save')).map(x => x.changes)") == [
        {'zones': [{'id': '0' * 31 + '1', 'high_alarm': [2.79, 13]}]},
        {'zones': [{'id': '0' * 31 + '1', 'high_alarm': None}]},
    ]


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
    assert page.get_by_text('取消不會復原已套用的量程', exact=False).is_visible()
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
