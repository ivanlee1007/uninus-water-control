"""Offline browser coverage of per-tank automation policy and authority."""

import pytest

from test_dashboard_browser import browser_page, playwright  # noqa: F401
from test_dashboard_editor import SETUP

expect = playwright.expect

AUTO = """() => {
    const row = (n, enabled) => ({id:id(n), enabled, refill_status:'off', alarm_status:'off'});
    window.autoRows = [row(2, false), row(3, true)];
    const setProjection = (entity, row) => {
        const {id:_id, ...policy} = row;
        entity.attributes.uninus_water_auto = policy;
    };
    hass.states['sensor.p3'] = projection(3);
    setProjection(hass.states['sensor.p1'], autoRows[0]);
    setProjection(hass.states['sensor.p3'], autoRows[1]);
    hass.callWS = msg => {
        if (!msg.type.includes('/auto/')) return ws(msg);
        wire.push(structuredClone(msg));
        if (msg.type.endsWith('/get')) return Promise.resolve({tanks:structuredClone(autoRows)});
        return new Promise((resolve, reject) => {
            window.finishAuto = outcome => {
                if (outcome === 'reject') return reject({code:'request_failed'});
                if (outcome === 'success') autoRows.find(row => row.id === msg.tank_id).enabled = msg.enabled;
                const tanks = structuredClone(autoRows);
                if (outcome === 'readback_mismatch') tanks.find(row => row.id === msg.tank_id).enabled = msg.enabled;
                resolve({tanks});
            };
        });
    };
    window.publish = () => { card.hass = {...hass, states:structuredClone(hass.states)}; };
    window.manualCalls = [];
    hass.callService = (...args) => manualCalls.push(args);
}"""


def dip(page, tank='Tank 3'):
    return page.get_by_role('switch', name=f'{tank} · DIP 自動控制', exact=True)


def details(page, tank='試驗桶'):
    tile = page.locator('.tank').filter(has=page.get_by_role('heading', name=tank, exact=True))
    tile.locator('.diagnostics-toggle').click()


def test_water_tank_uses_compact_top_switch_and_fan_action_icons(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate(AUTO)
    page.evaluate('publish()')
    tile = page.locator('.tank').filter(has=page.get_by_role('heading', name='試驗桶', exact=True))
    switch = tile.locator('header').get_by_role('switch')
    expect(switch).to_be_enabled()
    expect(switch).to_have_text('手動')
    expect(switch.locator('.switch-track')).to_be_visible()
    expect(tile.locator('.commands button')).to_have_count(2)
    expect(tile.get_by_role('button', name='開始', exact=True).locator('svg path')).to_have_attribute('d','m8 5 11 7-11 7Z')
    expect(tile.get_by_role('button', name='停止', exact=True).locator('svg rect')).to_have_attribute('rx','1')
    expect(tile.get_by_role('button', name='解除故障鎖定')).to_have_count(0)


def test_uncommissioned_dip_never_opens_dialog_or_sends_cutoff_proof(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate(AUTO)
    page.evaluate('() => { autoRows[0].requires_cutoff = true; publish(); }')
    switch = dip(page, '試驗桶')
    expect(switch).to_be_disabled()
    switch.dispatch_event('click')
    assert page.evaluate("wire.filter(m => m.type.endsWith('/auto/set'))") == []
    expect(switch).not_to_be_checked()
    page.evaluate("""() => {
       autoRows[0].requires_cutoff = false;
       hass.states['sensor.p1'].attributes.uninus_water_auto.requires_cutoff = false;
       publish();
    }""")
    switch.click()
    assert page.evaluate("!('cutoff_confirmed' in wire.at(-1))")
    page.evaluate("finishAuto('success')")
    expect(switch).to_be_checked()


def test_unconfirmed_mode_never_claims_auto_or_manual(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate(AUTO)
    page.evaluate('() => { autoRows[0].mode_confirmed = false; publish(); }')
    details(page)
    tile = page.locator('.tank').filter(has=page.get_by_role('heading', name='試驗桶', exact=True))
    expect(tile.get_by_text('自動模式未確認', exact=True)).to_be_visible()
    expect(tile.get_by_text('純手動', exact=True)).to_have_count(0)


def test_disabled_retained_alarm_is_not_unavailable_or_active(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate(AUTO)
    page.evaluate("""() => {
        const attrs = hass.states['sensor.p1'].attributes;
        attrs.uninus_water_display = {version:1, alarm:[4, 1]};
        attrs.uninus_water_alarm_enabled = {low_alarm_enabled:false, high_alarm_enabled:false};
        publish();
    }""")
    tile = page.locator('.tank').filter(has=page.get_by_role('heading', name='試驗桶', exact=True))
    tile.locator('.diagnostics-toggle').click()
    expect(tile.get_by_text('低液位告警已停用', exact=True)).to_be_visible()
    expect(tile.get_by_text('低液位告警預覽無法取得', exact=True)).to_have_count(0)
    expect(tile.locator('.relation')).not_to_contain_text('告警門檻')


@pytest.mark.parametrize('outcome', ['success', 'reject', 'mismatch', 'readback_mismatch'])
def test_dip_retains_confirmed_mode_while_saving_and_checks_target_reply(browser_page, outcome):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate(AUTO)
    page.evaluate('publish()')
    switch = dip(page, '試驗桶')
    details(page)
    expect(switch).to_be_enabled()
    expect(switch).not_to_be_checked()
    expect(dip(page)).to_be_checked()
    assert page.evaluate("wire.filter(m => m.type.includes('/auto/'))") == [
        {'type': 'uninus_water_control/auto/get', 'entry_id': '01K00A00000000000000000000'},
    ]
    water = page.locator('.water').first.element_handle()
    switch.click()
    expect(switch).to_be_disabled()
    expect(switch).not_to_be_checked()
    expect(page.get_by_text('正在儲存自動模式…')).to_be_visible()
    assert page.evaluate('wire.at(-1)') == {
        'type': 'uninus_water_control/auto/set', 'entry_id': '01K00A00000000000000000000',
        'tank_id': f'{2:032x}', 'enabled': True,
    }
    page.evaluate('outcome => finishAuto(outcome)', outcome)
    if outcome == 'success':
        expect(switch).to_be_checked()
        assert page.evaluate("wire.at(-1).type.endsWith('/auto/get')")
        expect(page.get_by_text('無法確認自動模式', exact=False)).to_have_count(0)
    else:
        expect(switch).not_to_be_checked()
        expect(page.get_by_text('無法確認自動模式', exact=False)).to_be_visible()
        page.get_by_role('button', name='讀取自動設定', exact=True).click()
        expect(switch).to_be_enabled()
        expect(switch).not_to_be_checked()
        assert page.evaluate("wire.filter(m => m.type.endsWith('/auto/set')).length") == 1
    expect(dip(page)).to_be_checked()
    assert water.evaluate("el => el === card.shadowRoot.querySelector('.water')")
    assert page.evaluate('manualCalls') == []


def test_general_user_reads_live_projection_without_private_requests(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate(AUTO)
    page.evaluate("() => { hass.user = {id:'viewer',is_admin:false}; publish(); }")
    details(page)
    expect(dip(page)).to_be_disabled()
    expect(dip(page)).to_be_checked()
    expect(page.get_by_text('純手動', exact=True)).to_be_visible()
    page.evaluate("() => { hass.states['sensor.p3'].attributes.uninus_water_auto.enabled = false; publish(); }")
    expect(dip(page)).not_to_be_checked()
    assert page.evaluate('wire') == []


def test_pending_dip_reply_cannot_override_projection_after_demotion(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate(AUTO)
    page.evaluate('publish()')
    switch = dip(page, '試驗桶')
    switch.click()
    page.evaluate("() => { hass.user = {id:'viewer',is_admin:false}; publish(); finishAuto('success'); }")
    expect(switch).to_be_disabled()
    expect(switch).not_to_be_checked()
    expect(page.get_by_text('正在儲存自動模式…')).to_have_count(0)
    assert page.evaluate("wire.filter(m => m.type.endsWith('/auto/set')).length") == 1


def test_automatic_output_report_updates_existing_display_and_animation(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate(AUTO)
    page.evaluate("""() => {
        hass.user = {id:'viewer',is_admin:false};
        const attrs = hass.states['sensor.p3'].attributes;
        attrs.uninus_water_display = {version:1, scale_max_m:40};
        Object.assign(attrs.uninus_water_auto, {refill_status:'on', alarm_status:'on'});
        publish();
    }""")
    tank = page.locator('.tank').filter(has=page.get_by_role('heading', name='Tank 3', exact=True))
    expect(tank.locator('.water')).to_have_class('water running')
    expect(page.locator('.zone-head .pill')).to_contain_text('1 桶告警輸出開啟')
    tank.locator('.diagnostics-toggle').click()
    expect(tank.locator('.diagnostics').get_by_text('告警輸出：開', exact=True)).to_be_visible()
    expect(page.get_by_text('運轉中 1 桶', exact=True)).to_be_visible()
    assert page.evaluate('wire') == []


def test_dip_and_existing_manual_start_are_interlocked_without_blocking_stop(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate(AUTO)
    page.evaluate("""() => {
        const projectManual = (action, status) => {
            const entity_id = (action === 'status' ? 'sensor' : 'button') + '.test_' + action;
            hass.states[entity_id] = {entity_id, state:status?.phase ?? 'unknown', attributes:{
                uninus_water_manual:{version:1, tank_id:id(2), role:'refill', action, ...status}}};
        };
        projectManual('start');
        projectManual('stop');
        window.manualStatus = (phase, output) => {
            projectManual('status', {phase, requested:output, actual:output, pending_on:false,
                pending_off:false, fault:null, can_start:phase==='idle', max_runtime_seconds:60});
            publish();
        };
        manualStatus('running','on');
    }""")
    switch = dip(page, '試驗桶')
    tank = page.locator('.tank').filter(has=page.get_by_role('heading', name='試驗桶', exact=True))
    start = tank.get_by_role('button', name='開始', exact=True)
    stop = tank.get_by_role('button', name='停止', exact=True)
    expect(stop).to_be_enabled()
    expect(switch).to_be_disabled()
    details(page)
    expect(tank.get_by_text('請先結束手動操作，再啟用自動模式。')).to_be_visible()
    page.evaluate("manualStatus('idle','off')")
    expect(start).to_be_enabled()
    expect(switch).to_be_enabled()
    switch.click()
    start.dispatch_event('click')
    expect(page.get_by_role('dialog')).to_have_count(0)
    expect(start).to_be_disabled()
    page.evaluate("finishAuto('success')")
    expect(switch).to_be_checked()
    expect(start).to_be_disabled()
    assert page.evaluate('manualCalls') == []
