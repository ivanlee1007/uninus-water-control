"""Offline browser coverage of per-tank automation policy, authority and running display."""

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


def test_dip_ignores_the_retired_cutoff_field_and_sends_no_proof(browser_page):
    """The removed requires_cutoff field must not gate the DIP or reach the wire."""
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate(AUTO)
    page.evaluate("""() => {
       autoRows[0].requires_cutoff = true;
       hass.states['sensor.p1'].attributes.uninus_water_auto.requires_cutoff = true;
       publish();
    }""")
    switch = dip(page, '試驗桶')
    expect(switch).to_be_enabled()
    switch.click()
    assert page.evaluate("!('cutoff_confirmed' in wire.at(-1))")
    page.evaluate("finishAuto('success')")
    expect(switch).to_be_checked()


def test_manual_bindings_accept_ulid_tank_ids(browser_page):
    """Zone installs carry ULID tank ids; the manual projection must bind them
    (regression: the 32-hex-only filter dropped every ULID manual claim)."""
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate(AUTO)
    page.evaluate("""() => {
       const ulid = '01M9FHCFDA3Y26NRXJHQDQCQ0P';
       hass.states['sensor.p1'].attributes.uninus_water_dashboard.tank.id = ulid;
       for (const action of ['status', 'start', 'stop']) {
           const entity_id = `${action === 'status' ? 'sensor' : 'button'}.ulid_${action}`;
           hass.states[entity_id] = {entity_id, state: action === 'status' ? 'idle' : 'unknown',
               attributes: {uninus_water_manual: {version: 1, tank_id: ulid, role: 'refill', action,
                   ...(action === 'status' ? {phase: 'idle', requested: 'off', actual: 'off',
                       pending_on: false, pending_off: false, fault: null,
                       max_runtime_seconds: 60, can_start: true} : {})}}};
       }
       publish();
    }""")
    details(page)
    tile = page.locator('.tank').filter(has=page.get_by_role('heading', name='試驗桶', exact=True))
    expect(tile.get_by_text('補水輸出：關', exact=True)).to_be_visible()
    expect(tile.get_by_text('狀態：待命', exact=True)).to_be_visible()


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


def test_confirmed_auto_shows_read_only_per_tank_output_policy(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate(AUTO)
    page.evaluate("() => { hass.user = {id:'viewer',is_admin:false}; publish(); }")
    tank = page.locator('.tank').filter(has=page.get_by_role('heading', name='Tank 3', exact=True))
    for refill, alarm, label in [(True, True, '補水＋告警'), (False, True, '僅告警'),
                                 (True, False, '僅補水'), (False, False, '僅監測'),
                                 ('false', True, '輸出策略未知'), (True, None, '輸出策略未知')]:
        page.evaluate("""([r,a]) => {
            Object.assign(hass.states['sensor.p3'].attributes, {
                uninus_water_auto_refill_enabled:r, uninus_water_auto_alarm_enabled:a});
            publish();
        }""", [refill, alarm])
        expect(tank.get_by_text(label, exact=True)).to_be_visible(timeout=1500)
    page.evaluate("() => { hass.states['sensor.p3'].attributes.uninus_water_auto.mode_confirmed = false; publish(); }")
    expect(tank.get_by_text('輸出策略未知', exact=True)).not_to_be_visible()
    assert page.evaluate('wire') == []
    assert page.evaluate('manualCalls') == []


def test_unbound_monitoring_reports_no_configured_output_and_cannot_submit_manual_actions(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate(AUTO)
    page.evaluate("""() => {
        hass.user = {id:'viewer',is_admin:false};
        const level = hass.states['sensor.p3'];
        level.entity_id = 'sensor.p3';
        level.state = '1.54';
        Object.assign(level.attributes, {
            uninus_water_auto_refill_enabled:false, uninus_water_auto_alarm_enabled:false,
            uninus_water_display:{version:1, scale_max_m:2, refill:[0.5, 1.9]},
        });
        Object.assign(level.attributes.uninus_water_auto, {
            refill_status:'not_configured', alarm_status:'not_configured',
        });
        publish();
    }""")
    tank = page.locator('.tank').filter(has=page.get_by_role('heading', name='Tank 3', exact=True))
    expect(tank.get_by_text('僅監測', exact=True)).to_be_visible()
    expect(tank.get_by_role('meter')).to_have_attribute('aria-valuenow', '1.54')
    details(page, 'Tank 3')
    expect(tank.get_by_text('自動補水：未設定 · 自動告警：未設定', exact=True)).to_be_visible()
    for name in ('開始', '停止'):
        action = tank.get_by_role('button', name=name, exact=True)
        expect(action).to_be_disabled()
        action.dispatch_event('click')
    assert page.evaluate('wire') == []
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


def test_automatic_tank_badge_distinguishes_reported_off_from_unbound(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate(AUTO)
    page.evaluate("() => { hass.user = {id:'viewer',is_admin:false}; publish(); }")
    tank = page.locator('.tank').filter(has=page.get_by_role('heading', name='Tank 3', exact=True))
    for report, label in [('off', '待命'), ('off_unconfirmed', '未確認關閉'), ('not_configured', '未提供')]:
        page.evaluate("""report => {
            hass.states['sensor.p3'].attributes.uninus_water_auto.refill_status = report;
            publish();
        }""", report)
        expect(tank.get_by_role('button', name=f'{label}：詳細狀態', exact=True)).to_be_visible(timeout=1500)
    assert page.evaluate('wire') == []
    assert page.evaluate('manualCalls') == []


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


ROLE_INTERLOCKS = """() => {
    const attrs = hass.states['sensor.p1'].attributes;
    const mode = attrs.uninus_water_auto;
    window.setMode = (enabled, refill, alarm) => {
        const reports = {enabled, mode_confirmed:true,
            refill_status:enabled ? (refill === false ? 'not_configured' : 'off') : 'disabled',
            alarm_status:enabled ? (alarm === false ? 'not_configured' : 'off') : 'disabled'};
        Object.assign(mode, reports);
        Object.assign(autoRows[0], reports);
        delete attrs.uninus_water_auto_refill_enabled;
        delete attrs.uninus_water_auto_alarm_enabled;
        if (refill !== null) attrs.uninus_water_auto_refill_enabled = refill;
        if (alarm !== null) attrs.uninus_water_auto_alarm_enabled = alarm;
    };
    const plant = (role, action, status) => {
        const entity_id = `${action === 'status' ? 'sensor' : 'button'}.${role}_${action}`;
        hass.states[entity_id] = {entity_id, state:status?.phase ?? 'unknown', attributes:{
            uninus_water_manual:{version:1, tank_id:id(2), role, action, ...status}}};
    };
    window.setManual = (role, phase, patch = {}) => {
        const output = phase === 'running' ? 'on' : 'off';
        plant(role, 'status', {phase, requested:output, actual:output, pending_on:false, pending_off:false,
            fault:phase === 'fault' ? 'unexpected_on' : null, can_start:phase === 'idle',
            max_runtime_seconds:60, ...patch});
    };
    for (const role of ['refill', 'alarm']) {
        for (const action of ['start', 'stop', 'reset']) plant(role, action);
        setManual(role, 'idle');
    }
}"""


def setup_role_interlocks(page):
    for setup in (SETUP, AUTO, ROLE_INTERLOCKS):
        page.evaluate(setup)
    return page.locator('.tank').filter(has=page.get_by_role('heading', name='試驗桶', exact=True))


@pytest.mark.parametrize('busy_role', ['refill', 'alarm'])
def test_dip_only_interlocks_manual_roles_it_can_acquire(browser_page, busy_role):
    page = browser_page
    tank = setup_role_interlocks(page)
    page.evaluate("""role => {
        setMode(false, role === 'alarm', role === 'refill');
        setManual(role, 'running');
        publish();
    }""", busy_role)
    switch = dip(page, '試驗桶')
    expect(switch).to_be_enabled()
    stop = tank.get_by_role('button', name='停止', exact=True)
    if busy_role == 'refill':
        expect(stop).to_be_enabled()
    switch.click()
    assert page.evaluate("wire.filter(m => m.type.endsWith('/auto/set'))") == [
        {'type': 'uninus_water_control/auto/set', 'entry_id': '01K00A00000000000000000000',
         'tank_id': f'{2:032x}', 'enabled': True},
    ]
    expect(switch).to_be_disabled()
    if busy_role == 'refill':
        expect(stop).to_be_enabled()
    assert page.evaluate('manualCalls') == []
    page.evaluate("finishAuto('success')")
    expect(switch).to_be_checked()


@pytest.mark.parametrize('role', ['refill', 'alarm'])
def test_dip_keeps_affected_or_unknown_roles_interlocked(browser_page, role):
    page = browser_page
    setup_role_interlocks(page)
    page.evaluate("""role => {
        setMode(false, role === 'refill', role === 'alarm');
        setManual(role, 'fault');
        publish();
    }""", role)
    switch = dip(page, '試驗桶')
    expect(switch).to_be_disabled()
    switch.dispatch_event('click')
    page.evaluate("""role => {
        setMode(false, false, 'false');
        setManual(role, 'idle', {pending_on:true});
        publish();
    }""", role)
    expect(switch).to_be_disabled()
    switch.dispatch_event('click')
    assert page.evaluate("wire.filter(m => m.type.endsWith('/auto/set'))") == []


def test_dip_preserves_role_lock_after_an_unconfirmed_manual_start(browser_page):
    page = browser_page
    tank = setup_role_interlocks(page)
    page.evaluate("""() => {
        setMode(false, true, false);
        hass.callService = (...args) => {
            manualCalls.push(args);
            return new Promise((_ok, reject) => { window.failManual = reject; });
        };
        publish();
    }""")
    switch = dip(page, '試驗桶')
    stop = tank.get_by_role('button', name='停止', exact=True)
    tank.get_by_role('button', name='開始', exact=True).click()
    expect(switch).to_be_disabled()
    expect(stop).to_be_enabled()
    page.evaluate("() => failManual(new Error('ambiguous response'))")
    expect(tank.get_by_text('未確認按鈕請求。')).to_be_visible()
    expect(switch).to_be_disabled()
    page.evaluate("() => { setMode(false, false, true); publish(); }")
    expect(switch).to_be_enabled()
    expect(stop).to_be_enabled()
    assert page.evaluate("wire.filter(m => m.type.endsWith('/auto/set'))") == []


def test_manual_refill_start_in_alarm_only_auto_still_needs_native_eligibility(browser_page):
    page = browser_page
    tank = setup_role_interlocks(page)
    start = tank.get_by_role('button', name='開始', exact=True)
    stop = tank.get_by_role('button', name='停止', exact=True)
    cases = [
        (True, True, True, None, False),                # Owned role.
        (False, True, None, None, False),               # Unconfirmed legacy report cannot waive Auto lock.
        (False, None, True, None, False),               # Missing peer flag.
        ('false', True, True, None, False),             # Not a boolean.
        (False, True, False, None, False),              # Unconfirmed mode.
        (False, True, 'true', None, False),             # Invalid confirmation.
        (False, True, True, 'off_unconfirmed', False),  # Narrowing still closing this role.
        (False, True, True, None, True),                # Core denies Start.
    ]
    for refill, alarm, confirmed, report, native_denies in cases:
        page.evaluate("""([r,a,confirmed,report,denied]) => {
            setMode(true,r,a);
            const mode = hass.states['sensor.p1'].attributes.uninus_water_auto;
            if (confirmed === null) delete mode.mode_confirmed;
            else mode.mode_confirmed = confirmed;
            if (report) mode.refill_status = report;
            setManual('refill', 'idle', {can_start:!denied});
            publish();
        }""", [refill, alarm, confirmed, report, native_denies])
        expect(start).to_be_disabled()
        start.dispatch_event('click')
    page.evaluate("""() => {
        setMode(true, false, true);
        setManual('refill', 'idle');
        setManual('alarm', 'running');
        // The last private read says Auto. Do not use Manual plus policy bits
        // as proof that the native state has caught up to that read.
        hass.states['sensor.p1'].attributes.uninus_water_auto.enabled = false;
        publish();
    }""")
    expect(start).to_be_disabled()
    start.dispatch_event('click')
    assert page.evaluate('manualCalls') == []
    page.evaluate("() => { setMode(true, false, true); publish(); }")
    expect(dip(page, '試驗桶')).to_be_checked()
    expect(start).to_be_enabled()
    start.click()
    assert page.evaluate('manualCalls') == [['button', 'press', {}, {'entity_id': 'button.refill_start'}]]
    expect(stop).to_be_enabled()


def test_alarm_reset_is_available_only_for_the_unowned_role(browser_page):
    page = browser_page
    tank = setup_role_interlocks(page)
    page.evaluate("""() => {
        setMode(true, false, true);
        setManual('alarm', 'fault');
        publish();
    }""")
    details(page)
    reset = tank.get_by_role('button', name='清除警報故障', exact=True)
    expect(reset).to_be_disabled()
    reset.dispatch_event('click')
    assert page.evaluate('manualCalls') == []
    page.evaluate("""() => {
        setMode(true, true, false);
        setManual('refill', 'running');
        publish();
    }""")
    expect(reset).to_be_enabled()
    reset.click()
    assert page.evaluate('manualCalls') == [['button', 'press', {}, {'entity_id': 'button.alarm_reset'}]]


def test_running_water_decorations_stop_under_reduced_motion(browser_page):
    """The reduce block must list .water.running::after and .water.running .sr
    explicitly: the running selectors outrank the plain forms, so without them
    flow stripes and splash rings survive prefers-reduced-motion during refill."""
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
        // A measurable in-band reading so the gauge renders while refilling.
        hass.states['sensor.p1'].state = '1.0';
        hass.states['sensor.p1'].attributes.uninus_water_display.scale_max_m = 2.5;
        manualStatus('running', 'on');
    }""")
    tank = page.locator('.tank').filter(has=page.get_by_role('heading', name='試驗桶', exact=True))
    water = tank.locator('.water.running')
    expect(water).to_have_count(1)
    splash = water.locator('.sr')
    expect(splash).to_have_count(2)

    def animations():
        return [water.evaluate("el => getComputedStyle(el, '::after').animationName"),
                *splash.evaluate_all("els => els.map(el => getComputedStyle(el).animationName)")]

    # Positive control: the running decorations really animate without emulation.
    flow, *rings = animations()
    assert flow != 'none' and all(ring != 'none' for ring in rings), animations()
    page.emulate_media(reduced_motion='reduce')
    assert animations() == ['none', 'none', 'none']
    page.emulate_media(reduced_motion='no-preference')
    flow, *rings = animations()
    assert flow != 'none' and all(ring != 'none' for ring in rings), animations()


SETUP_MULTI_AUTO = """() => {
    const type = 'custom:uninus-water-dashboard';
    const east = '01K00A0000000000000000000E';
    const west = '01K00A0000000000000000000F';
    window.east = east;
    window.west = west;
    window.autoRows = {
        [east]: [{id: id(41), enabled: false, refill_status: 'off', alarm_status: 'off'}],
        [west]: [{id: id(42), enabled: true, refill_status: 'off', alarm_status: 'off'}],
    };
    window.wire = [];
    window.entries = [
        {domain: 'uninus_water_control', state: 'loaded', entry_id: east},
        {domain: 'uninus_water_control', state: 'loaded', entry_id: west},
    ];
    window.ws = async msg => {
        wire.push(structuredClone(msg));
        if (msg.type === 'config_entries/get') return structuredClone(entries);
        if (msg.type.endsWith('/auto/get')) return {tanks: structuredClone(autoRows[msg.entry_id] ?? [])};
        if (msg.type.endsWith('/auto/set')) {
            const row = autoRows[msg.entry_id].find(r => r.id === msg.tank_id);
            row.enabled = msg.enabled;
            return {tanks: structuredClone(autoRows[msg.entry_id])};
        }
        throw new Error('unexpected route ' + msg.type);
    };
    window.states = {};
    const level = (entity, zoneId, zoneName, tankId, tankName, auto) => {
        states[entity] = {
            state: '1.0',
            attributes: {
                unit_of_measurement: 'm', friendly_name: 'DO NOT USE RAW NAME',
                uninus_water_dashboard: {version: 1,
                    zone: {id: zoneId, name: zoneName, index: 0},
                    tank: {id: tankId, name: tankName, index: 0}},
                uninus_water_auto: {enabled: auto.enabled, refill_status: 'off', alarm_status: 'off'},
            },
        };
    };
    level('sensor.dong_1', east, '東區補水/告警', id(41), '東1桶', autoRows[east][0]);
    level('sensor.xi_1', west, '西區補水/告警', id(42), '西1桶', autoRows[west][0]);
    window.hass = {user: {id: 'admin', is_admin: true}, connected: true,
        connection: {connected: true}, callWS: ws, states};
    window.card = (() => {
        const c = normalCard();
        c.setConfig({type});
        c.hass = hass;
        document.querySelector('#area').append(c);
        return c;
    })();
}"""


def test_auto_toggle_resolves_each_tank_own_entry_on_multi_entry_install(browser_page):
    """Every tank's auto write targets the entry that owns its zone.

    Regression: the auto layer demanded one unambiguous entry, so a multi-entry
    install could neither read merged auto rows nor toggle any tank.
    """
    page = browser_page
    page.evaluate(SETUP_MULTI_AUTO)
    east_switch = page.get_by_role('switch', name='東1桶 · DIP 自動控制', exact=True)
    expect(east_switch).to_be_enabled()
    east_switch.click()
    page.wait_for_function("wire.some(m => m.type.endsWith('/auto/set'))")
    sets = page.evaluate("wire.filter(m => m.type.endsWith('/auto/set'))")
    assert len(sets) == 1
    assert sets[0]['entry_id'] == '01K00A0000000000000000000E'
    assert sets[0]['tank_id'] == '0' * 30 + '29'
    gets = page.evaluate("wire.filter(m => m.type.endsWith('/auto/get'))")
    # Initial merged read (2 entries) + post-set refresh (2 entries).
    assert len(gets) == 4
    assert {m['entry_id'] for m in gets[2:]} == {
        '01K00A0000000000000000000E', '01K00A0000000000000000000F'}
    expect(east_switch).to_be_checked()


SETUP_MULTI_PANEL = """() => {
    const type = 'custom:uninus-water-dashboard';
    const east = '01K00A0000000000000000000E';
    const west = '01K00A0000000000000000000F';
    window.servers = {
        [east]: {version: 1, entry_id: east, revision: 'a'.repeat(64), source_snapshot: 'b'.repeat(64),
            zones: [{id: east, name: '東區補水/告警', refill: [0.5, 1.5], alarm: [0.2, 1.0],
                tanks: [{id: id(51), name: '東1桶', scale_max_m: null}]}]},
        [west]: {version: 1, entry_id: west, revision: 'c'.repeat(64), source_snapshot: 'd'.repeat(64),
            zones: [{id: west, name: '西區補水/告警', refill: [0.5, 1.5], alarm: null,
                tanks: [{id: id(52), name: '西1桶', scale_max_m: null}]}]},
    };
    window.wire = [];
    window.entries = [
        {domain: 'uninus_water_control', state: 'loaded', entry_id: east},
        {domain: 'uninus_water_control', state: 'loaded', entry_id: west},
    ];
    window.ws = async msg => {
        wire.push(structuredClone(msg));
        if (msg.type === 'config_entries/get') return structuredClone(entries);
        if (msg.type.endsWith('/config_get')) return structuredClone(servers[msg.entry_id]);
        if (msg.type.endsWith('/config_save')) {
            const server = servers[msg.entry_id];
            for (const row of msg.changes.zones ?? []) {
                const zone = server.zones.find(z => z.id === row.id);
                if ('refill' in row) zone.refill = row.refill;
                const low = 'alarm_lower_m' in row ? row.alarm_lower_m : zone.alarm?.[0] ?? null;
                const high = 'high_alarm_upper_m' in row ? row.high_alarm_upper_m : zone.high_alarm?.[0] ?? null;
                const oldLow = zone.alarm, oldHigh = zone.high_alarm;
                const oldLowEnabled = zone.low_alarm_enabled ?? !!oldLow;
                const oldHighEnabled = zone.high_alarm_enabled ?? !!oldHigh;
                zone.alarm = low === null ? null : [low, oldLow?.[1] ?? 0];
                if (high === null) delete zone.high_alarm;
                else zone.high_alarm = [high, oldHigh?.[1] ?? 0];
                zone.low_alarm_enabled = row.low_alarm_enabled ?? (low !== null && (!oldLow || oldLowEnabled));
                zone.high_alarm_enabled = row.high_alarm_enabled ?? (high !== null && (!oldHigh || oldHighEnabled));
            }
            server.revision = (server.revision[0] === 'a' ? 'c' : 'a').repeat(64);
            return structuredClone(server);
        }
        throw new Error('unexpected route ' + msg.type);
    };
    window.states = {};
    const level = (entity, zoneId, zoneName, tankId, tankName) => {
        states[entity] = {state: '1.0', attributes: {
            unit_of_measurement: 'm', friendly_name: 'DO NOT USE RAW NAME',
            uninus_water_dashboard: {version: 1,
                zone: {id: zoneId, name: zoneName, index: 0},
                tank: {id: tankId, name: tankName, index: 0}}}};
    };
    level('sensor.dong_2', east, '東區補水/告警', id(51), '東1桶');
    level('sensor.xi_2', west, '西區補水/告警', id(52), '西1桶');
    window.hass = {user: {id: 'admin', is_admin: true}, connected: true,
        connection: {connected: true}, callWS: ws, states};
    window.card = (() => {
        const c = normalCard();
        c.setConfig({type});
        c.hass = hass;
        document.querySelector('#area').append(c);
        return c;
    })();
}"""


def test_zone_threshold_panel_loads_and_saves_its_own_entry_on_multi_entry(browser_page):
    """Each zone's shared-threshold panel reads and writes its own entry."""
    page = browser_page
    page.evaluate(SETUP_MULTI_PANEL)
    page.locator('.zone-thresholds summary').first.click()
    low = page.get_by_role('checkbox', name='東區補水/告警 · 啟用低液位告警', exact=True)
    expect(low).to_be_enabled()
    gets = page.evaluate("wire.filter(m => m.type.endsWith('/config_get'))")
    assert [m['entry_id'] for m in gets] == ['01K00A0000000000000000000E']
    low.uncheck()
    page.get_by_role('button', name='儲存共用門檻', exact=True).click()
    page.get_by_text('已儲存並重新讀回確認。', exact=True).wait_for()
    saves = page.evaluate("wire.filter(m => m.type.endsWith('/config_save'))")
    assert len(saves) == 1
    assert saves[0]['entry_id'] == '01K00A0000000000000000000E'
    assert saves[0]['if_revision'] == 'a' * 64
    assert saves[0]['changes']['zones'][0]['id'] == '01K00A0000000000000000000E'
    assert saves[0]['changes']['zones'][0]['low_alarm_enabled'] is False
    assert page.evaluate("servers['01K00A0000000000000000000E'].zones[0].low_alarm_enabled") is False
