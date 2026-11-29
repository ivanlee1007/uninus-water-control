"""Trusted Chromium coverage of the card zone-shared threshold panel."""

import pytest

from test_dashboard_browser import browser_page  # noqa: F401 - pytest fixture


SETUP = """() => {
    const type = 'custom:uninus-water-dashboard';
    window.entry = '01K00A00000000000000000000';
    const zone = id(1), tank = id(2);
    window.server = {version:1, entry_id:entry, revision:'a'.repeat(64), source_snapshot:'b'.repeat(64),
        zones:[{id:zone, name:'東區', refill:[0.5,1.5], alarm:null,
            tanks:[{id:tank,name:'試驗桶',scale_max_m:null}]}]};
    window.wire = [];
    window.entries = [{domain:'uninus_water_control', state:'loaded',entry_id:entry}];
    window.ws = async msg => {
        wire.push(structuredClone(msg));
        if (msg.type === 'config_entries/get') return structuredClone(entries);
        if (msg.type.endsWith('/config_get')) return structuredClone(server);
        if (msg.type.endsWith('/config_save')) {
            for (const row of msg.changes.zones ?? []) {
                if ('refill' in row) server.zones[0].refill = row.refill;
                if ('alarm' in row) server.zones[0].alarm = row.alarm;
            }
            for (const row of msg.changes.tanks ?? []) {
                if ('scale_max_m' in row) server.zones[0].tanks[0].scale_max_m = row.scale_max_m;
            }
            server.revision = 'c'.repeat(64);
            return structuredClone(server);
        }
        throw new Error('unexpected route');
    };
    const states = {'sensor.p1': projection(1)};
    states['sensor.p1'].entity_id = 'sensor.p1';
    states['sensor.p1'].attributes.uninus_water_dashboard.tank.id = id(2);
    states['sensor.p1'].attributes.uninus_water_dashboard.tank.name = '試驗桶';
    states['sensor.p1'].attributes.uninus_water_display = {version: 1, refill: [0.5, 1.5], alarm: null, scale_max_m: null};
    window.hass = {user:{id:'admin',is_admin:true}, connected:true, connection:{connected:true},
        callWS:ws, states};
    window.mount = () => {
        const card = normalCard();
        card.setConfig({type});
        card.hass = hass;
        document.querySelector('#area').append(card);
        return card;
    };
    window.card = mount();
}"""


def test_zone_thresholds_chips_render_shared_values_without_loading_settings(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    chips = page.locator('.zone-thresholds .chip')
    chips.first.wait_for()
    assert chips.count() == 2
    assert chips.filter(has_text="補水").get_by_text("– 1.5 m", exact=False).count() == 1
    assert chips.filter(has_text="低告警").get_by_text("未設定", exact=True).count() == 1


def test_zone_thresholds_expand_loads_settings_and_drafts_then_saves(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    details = page.locator('.zone-thresholds').first
    details.locator('summary').click()
    scale = page.get_by_role('spinbutton', name='試驗桶 水位顯示量程上限（m）', exact=True)
    scale.wait_for()
    assert scale.input_value() == ''
    save = page.get_by_role('button', name='儲存共用門檻', exact=True)
    assert save.is_disabled()
    scale.fill('2.75')
    assert save.is_enabled()
    save.click()
    page.get_by_text('已儲存並重新讀回確認。', exact=True).wait_for()
    [write] = page.evaluate("wire.filter(x => x.type.endsWith('_save'))")
    assert write['changes'] == {'tanks': [{'id': '0' * 31 + '2', 'scale_max_m': 2.75}]}
    assert write['if_revision'] == 'a' * 64
    assert scale.input_value() == '2.75'


def test_zone_thresholds_save_requires_admin_and_operates_only_configured_mode(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    details = page.locator('.zone-thresholds').first
    page.evaluate("""() => { card.preview = true; }""")
    assert details.locator('summary').is_visible()
    page.evaluate("""() => { card.preview = false; }""")
    details.locator('summary').click()
    scale = page.get_by_role('spinbutton', name='試驗桶 水位顯示量程上限（m）', exact=True)
    scale.wait_for()
    assert scale.is_enabled()
    page.evaluate("""() => { card.hass = {...hass, user:{id:'user', is_admin:false}}; }""")
    assert scale.is_disabled()
    page.evaluate("""() => { card.hass = {...hass, user:{id:'admin', is_admin:true}}; }""")
    scale.fill('2.75')
    page.get_by_role('button', name='儲存共用門檻', exact=True).click()
    page.get_by_text('已儲存並重新讀回確認。', exact=True).wait_for()


def test_zone_thresholds_stale_save_surfaces_error_keeps_draft_and_cas(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("""() => {
        hass.callWS = async msg => {
            if (!msg.type.endsWith('/config_save')) return ws(msg);
            wire.push(structuredClone(msg));
            server.revision = 'd'.repeat(64);
            throw {code: 'stale_revision'};
        };
    }""")
    details = page.locator('.zone-thresholds').first
    details.locator('summary').click()
    scale = page.get_by_role('spinbutton', name='試驗桶 水位顯示量程上限（m）', exact=True)
    scale.wait_for()
    scale.fill('2.75')
    page.get_by_role('button', name='儲存共用門檻', exact=True).click()
    page.get_by_text('設定已被變更', exact=False).wait_for()
    assert scale.input_value() == '2.75'
    [write] = page.evaluate("wire.filter(x => x.type.endsWith('_save'))")
    assert write['if_revision'] == 'a' * 64


def test_zone_thresholds_cancel_resets_draft_to_saved(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    details = page.locator('.zone-thresholds').first
    details.locator('summary').click()
    scale = page.get_by_role('spinbutton', name='試驗桶 水位顯示量程上限（m）', exact=True)
    scale.wait_for()
    scale.fill('2.75')
    page.get_by_text('草稿', exact=False).wait_for()
    page.get_by_role('button', name='取消修改', exact=True).click()
    assert scale.input_value() == ''


def test_preview_and_incomplete_host_flags_block_action_methods(browser_page):
    page = browser_page
    page.evaluate("""() => {
        const cls = customElements.get('uninus-water-dashboard');
        window.card = document.createElement('uninus-water-dashboard');
        const s = window.previewStates = {'sensor.p1':projection(1)};
        const manual = (action) => ({version:1, tank_id:id(1), role:'refill', action});
        for (const action of ['start','stop','reset','status']) {
            const entity_id = (action === 'status' ? 'sensor' : 'button')+'.test_'+action;
            s[entity_id] = {entity_id,state:action === 'status' ? 'idle' : 'unknown',
                attributes:{uninus_water_manual:{...manual(action), ...(action === 'status' ? {
                    requested:'off',actual:'off',phase:'idle',pending_on:false,pending_off:false,
                    fault:null,can_start:true,max_runtime_seconds:60} : {})}}};
        }
        window.calls = [];
        card.setConfig(cls.getStubConfig());
        card.hass = {...snapshot(s), callService:(...args) => calls.push(args)};
        document.querySelector('#area').append(card);
    }""")
    start = page.get_by_role("button", name="開始", exact=True)
    assert start.is_disabled()
    page.evaluate("card.preview = false")
    assert start.is_disabled()
    page.evaluate("card.editMode = false")
    assert start.is_enabled()
    start.click()
    confirm = page.get_by_role("button", name="確認開始", exact=True)
    old = confirm.element_handle()
    page.evaluate("card.preview = true")
    assert start.is_disabled()
    old.evaluate("el => el.dispatchEvent(new MouseEvent('click', {bubbles:true}))")
    assert page.evaluate("calls") == []
    page.evaluate("() => { card.editMode = true; card.preview = false; }")
    assert start.is_disabled()
    page.evaluate("""() => {
        const state = previewStates['sensor.test_status'];
        state.state = 'fault';
        Object.assign(state.attributes.uninus_water_manual, {phase:'fault',fault:'command_failed',can_start:false});
        card.hass = {...snapshot(previewStates), callService:(...args) => calls.push(args)};
    }""")
    refill = page.locator('[data-manual-role="refill"]')
    for label in ("停止", "重置"):
        action = refill.get_by_role("button", name=label, exact=True)
        assert action.is_visible() and action.is_disabled()
        action.dispatch_event("click")
    assert page.evaluate("calls") == []
