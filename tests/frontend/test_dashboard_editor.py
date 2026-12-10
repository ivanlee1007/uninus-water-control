"""Trusted Chromium coverage of the card zone-shared threshold panel."""

import pytest

from test_dashboard_browser import browser_page, playwright  # noqa: F401 - pytest fixture

expect = playwright.expect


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
                const zone = server.zones.find(zone => zone.id === row.id);
                if ('refill' in row) zone.refill = row.refill;
                const low = 'alarm_lower_m' in row ? row.alarm_lower_m : zone.alarm?.[0] ?? null;
                const high = 'high_alarm_upper_m' in row ? row.high_alarm_upper_m : zone.high_alarm?.[0] ?? null;
                const oldLow = zone.alarm, oldHigh = zone.high_alarm;
                const oldLowEnabled = zone.low_alarm_enabled ?? !!oldLow;
                const oldHighEnabled = zone.high_alarm_enabled ?? !!oldHigh;
                zone.alarm = low === null ? null : [low, oldLow?.[1] ?? 0];
                if (high === null) delete zone.high_alarm;
                else zone.high_alarm = [high, oldHigh?.[1] ?? 0];
                const delay = row.alarm_delay_seconds;
                if (delay !== undefined) {
                    if (zone.alarm) zone.alarm = [zone.alarm[0], delay];
                    if (zone.high_alarm) zone.high_alarm = [zone.high_alarm[0], delay];
                }
                if (row.refill_delay_seconds !== undefined) zone.refill_delay_seconds = row.refill_delay_seconds;
                zone.low_alarm_enabled = row.low_alarm_enabled ?? (low !== null && (!oldLow || oldLowEnabled));
                zone.high_alarm_enabled = row.high_alarm_enabled ?? (high !== null && (!oldHigh || oldHighEnabled));
            }
            for (const row of msg.changes.tanks ?? []) {
                if ('scale_max_m' in row) server.zones[0].tanks[0].scale_max_m = row.scale_max_m;
            }
            server.revision = (server.revision[0] === 'c' ? 'd' : 'c').repeat(64);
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


MOUNT_EDITOR = """() => {
    window.editor = card.constructor.getConfigElement();
    editor.hass = hass;
    editor.setConfig({type:'custom:uninus-water-dashboard'});
    document.querySelector('#area').append(editor);
}"""


def open_scale_editor(page):
    page.evaluate(MOUNT_EDITOR)
    page.get_by_role('tab', name='每桶量程', exact=True).click()


def test_zone_thresholds_chips_render_shared_values_without_loading_settings(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    chips = page.locator('.zone-thresholds .chip:visible')
    chips.first.wait_for()
    assert chips.count() == 3
    assert chips.filter(has_text="高告警").get_by_text("未設定", exact=True).count() == 1
    assert page.evaluate("wire") == []
    assert chips.filter(has_text="補水").get_by_text("– 1.5 m", exact=False).count() == 1
    assert chips.filter(has_text="低告警").get_by_text("未設定", exact=True).count() == 1


def test_scale_tab_loads_settings_and_drafts_then_saves(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    open_scale_editor(page)
    scale = page.locator('input[data-tank-id]')
    expect(scale).to_be_enabled()
    assert scale.input_value() == ''
    save = page.get_by_role('button', name='套用量程', exact=True)
    assert save.is_disabled()
    scale.fill('2.75')
    assert save.is_enabled()
    save.click()
    page.get_by_text('已套用並重新讀回確認。', exact=True).wait_for()
    [write] = page.evaluate("wire.filter(x => x.type.endsWith('_save'))")
    assert write['changes'] == {'tanks': [{'id': '0' * 31 + '2', 'scale_max_m': 2.75}]}
    assert write['if_revision'] == 'a' * 64
    assert scale.input_value() == '2.75'


SETUP_MULTI = """() => {
    const type = 'custom:uninus-water-dashboard';
    const east = '01K00A0000000000000000000E';
    const west = '01K00A0000000000000000000F';
    window.wire = [];
    window.servers = {
        [east]: {version:1, entry_id:east, revision:'a'.repeat(64), source_snapshot:'b'.repeat(64),
            zones:[{id:east, name:'東區補水/告警', refill:null, alarm:null,
                tanks:[{id:id(31), name:'東1桶', scale_max_m:null}]}]},
        [west]: {version:1, entry_id:west, revision:'c'.repeat(64), source_snapshot:'d'.repeat(64),
            zones:[{id:west, name:'西區補水/告警', refill:null, alarm:null,
                tanks:[{id:id(32), name:'西1桶', scale_max_m:null}]}]},
    };
    window.entries = [
        {domain:'uninus_water_control', state:'loaded', entry_id:east},
        {domain:'uninus_water_control', state:'loaded', entry_id:west},
    ];
    window.ws = async msg => {
        wire.push(structuredClone(msg));
        if (msg.type === 'config_entries/get') return structuredClone(entries);
        if (msg.type.endsWith('/config_get')) return structuredClone(servers[msg.entry_id]);
        if (msg.type.endsWith('/config_save')) {
            const server = servers[msg.entry_id];
            for (const row of msg.changes.tanks ?? []) {
                for (const zone of server.zones) {
                    for (const tank of zone.tanks) {
                        if (tank.id === row.id && 'scale_max_m' in row) tank.scale_max_m = row.scale_max_m;
                    }
                }
            }
            // source_snapshot identifies the topology source and stays stable
            // across saves; only the settings revision advances.
            server.revision = server.revision[0] === 'a' ? 'c'.repeat(64) : 'a'.repeat(64);
            return structuredClone(server);
        }
        throw new Error('unexpected route');
    };
    window.hass = {user:{id:'admin',is_admin:true}, connected:true, connection:{connected:true},
        callWS:ws, states:{}};
    window.mount = () => {
        const card = normalCard();
        card.setConfig({type});
        card.hass = hass;
        document.querySelector('#area').append(card);
        return card;
    };
    window.card = mount();
}"""


def test_scale_tab_edits_every_loaded_entry_when_unscoped(browser_page):
    """An unscoped card on a multi-entry install edits scales for every entry.

    Regression: the scale tab demanded a single unambiguous entry and showed
    an error instead of rows whenever two zone entries were loaded.
    """
    page = browser_page
    page.evaluate(SETUP_MULTI)
    page.evaluate(MOUNT_EDITOR)
    page.get_by_role('tab', name='每桶量程', exact=True).click()
    legends = page.locator('.scale-zone legend')
    expect(legends).to_have_count(2)
    assert legends.all_text_contents() == ['東區補水/告警', '西區補水/告警']
    rows = page.locator('input[data-tank-id]')
    expect(rows).to_have_count(2)
    rows.nth(0).fill('2.5')
    rows.nth(1).fill('3.0')
    save = page.get_by_role('button', name='套用量程', exact=True)
    assert save.is_enabled()
    save.click()
    page.get_by_text('已套用並重新讀回確認。', exact=True).wait_for()
    writes = page.evaluate("wire.filter(x => x.type.endsWith('_save'))")
    assert len(writes) == 2
    east_write, west_write = writes
    assert east_write['entry_id'] == '01K00A0000000000000000000E'
    assert east_write['changes'] == {'tanks': [{'id': '0' * 30 + '1f', 'scale_max_m': 2.5}]}
    assert east_write['if_revision'] == 'a' * 64
    assert west_write['entry_id'] == '01K00A0000000000000000000F'
    assert west_write['changes'] == {'tanks': [{'id': '0' * 30 + '20', 'scale_max_m': 3.0}]}
    assert west_write['if_revision'] == 'c' * 64
    assert page.evaluate("servers['01K00A0000000000000000000E'].zones[0].tanks[0].scale_max_m") == 2.5
    assert page.evaluate("servers['01K00A0000000000000000000F'].zones[0].tanks[0].scale_max_m") == 3.0
    # 讀回後列顯示新值、輸入保持可編輯（未誤鎖）。
    assert float(rows.nth(0).input_value()) == 2.5
    assert float(rows.nth(1).input_value()) == 3.0


def test_zone_thresholds_save_requires_admin_and_operates_only_configured_mode(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate('server.zones[0].alarm = [0, 1]')
    summary = page.locator('.zone-thresholds summary')
    page.evaluate("""() => { card.preview = true; }""")
    summary.click()
    low = page.get_by_role('checkbox', name='Water zone · 啟用低液位告警', exact=True)
    assert low.is_disabled()
    assert page.evaluate('wire') == []
    summary.click()
    page.evaluate("""() => { card.preview = false; }""")
    summary.click()
    expect(low).to_be_enabled()
    page.evaluate("""() => { card.hass = {...hass, user:{id:'admin', is_admin:false}}; }""")
    summary.click()
    assert low.is_disabled()
    assert page.evaluate('wire.length') == 2
    page.evaluate("""() => { card.hass = hass; }""")
    summary.click()
    expect(low).to_be_enabled()
    low.uncheck()
    page.get_by_role('button', name='儲存共用門檻', exact=True).click()
    page.get_by_text('已儲存並重新讀回確認。', exact=True).wait_for()
    [write] = page.evaluate("wire.filter(x => x.type.endsWith('_save'))")
    assert write['changes'] == {'zones': [{'id': '0' * 31 + '1', 'low_alarm_enabled': False}]}
    assert page.evaluate('server.zones[0].alarm') == [0, 1]
    assert page.evaluate('server.zones[0].high_alarm ?? null') is None


def test_scale_save_surfaces_stale_revision_and_keeps_draft_and_cas(browser_page):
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
    open_scale_editor(page)
    scale = page.locator('input[data-tank-id]')
    expect(scale).to_be_enabled()
    scale.fill('2.75')
    page.get_by_role('button', name='套用量程', exact=True).click()
    page.get_by_text('設定已被變更', exact=False).wait_for()
    assert scale.input_value() == '2.75'
    [write] = page.evaluate("wire.filter(x => x.type.endsWith('_save'))")
    assert write['if_revision'] == 'a' * 64


def test_scale_tab_exit_discards_only_unapplied_draft(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    open_scale_editor(page)
    scale = page.locator('input[data-tank-id]')
    expect(scale).to_be_enabled()
    scale.fill('2.75')
    apply = page.get_by_role('button', name='套用量程', exact=True)
    expect(apply).to_be_enabled()
    page.get_by_role('tab', name='顯示', exact=True).click()
    assert scale.count() == 0
    page.get_by_role('tab', name='每桶量程', exact=True).click()
    expect(scale).to_be_enabled()
    assert scale.input_value() == ''
    assert not page.evaluate("wire.some(x => x.type.endsWith('_save'))")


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
    old = start.element_handle()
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
    tile = page.locator('.tank').first
    toggle = tile.locator('.diagnostics-toggle')
    if toggle.get_attribute('aria-expanded') != 'true':
        toggle.click()
    for label in ("停止", "解除故障鎖定"):
        action = tile.get_by_role("button", name=label, exact=True)
        assert action.is_visible() and action.is_disabled()
        action.dispatch_event("click")
    assert page.evaluate("calls") == []


def test_entry_picker_selects_zone_entry_and_scopes_rendering(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("""() => {
      window.entry2 = '01K00A00000000000000000002';
      // The client-side entry cache drives the picker without any WS read.
      hass.config = {entries: {
        [entry]: {domain: 'uninus_water_control', title: '東區'},
        [entry2]: {domain: 'uninus_water_control', title: '西區'}}};
      const west = projection(4);
      west.entity_id = 'sensor.p4';
      west.attributes.uninus_water_dashboard.zone = {id: entry2, name: '西區', index: 1};
      west.attributes.uninus_water_dashboard.tank = {id: id(5), name: '西桶', index: 0};
      hass.states['sensor.p4'] = west;
      window.events = [];
      const cls = customElements.get('uninus-water-dashboard');
      editor = cls.getConfigElement();
      editor.hass = hass;
      editor.addEventListener('config-changed', (e) => events.push(e.detail.config));
      editor.setConfig({type: 'custom:uninus-water-dashboard'});
      document.querySelector('#area').append(editor);
    }""")
    page.get_by_role('tab', name='顯示範圍', exact=True).click()
    select = page.locator('select.entry-select')
    expect(select).to_be_visible()
    expect(select.locator('option')).to_have_count(3)
    select.select_option('01K00A00000000000000000002')
    page.wait_for_function("window.events.some(e => e.entry_id === '01K00A00000000000000000002')")
    # The display editor stays free of private reads: the picker never calls WS.
    assert page.evaluate('wire') == []
    # The picked entry scopes the card: only its zone renders.
    page.evaluate("""() => {
      card.remove();
      card = normalCard();
      card.setConfig({type: 'custom:uninus-water-dashboard', entry_id: entry2});
      card.hass = hass;
      document.querySelector('#area').append(card);
    }""")
    expect(page.locator('.tank')).to_have_count(1)
    card_view = page.locator('uninus-water-dashboard')
    expect(card_view.get_by_text('西桶')).to_be_visible()
    expect(card_view.get_by_text('試驗桶')).to_have_count(0)
