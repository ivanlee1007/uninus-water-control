"""Offline Playwright coverage of the bundled shared-alarm Lovelace console.

The shared-alarm group panel moved from the card body into the settings editor
as its own tab (共用告警). These tests drive the new operation surface: the
body keeps only tank-level projection semantics, while the tab carries the
group list, actions, pending-confirmation badge and read-back confirmation.
"""

import pytest

from test_dashboard_browser import browser_page, playwright  # noqa: F401
from test_dashboard_editor import MOUNT_EDITOR, SETUP, open_scale_editor

expect = playwright.expect

SHARED = """() => {
    const first = id(2), second = id(3);
    window.group = {id:id(4), binding_version:id(20), name:'共同警報', armed:true, actual:'on', requested:'on',
        fault:null, phase:'running', off_unconfirmed:false, commissioned:true,
        members:{[first]:'normal', [second]:'demanding'}, demanding:[second]};
    const peer = projection(3, 5);
    peer.attributes.uninus_water_dashboard.tank.name = '遠端蓄水桶';
    hass.states['sensor.p3'] = peer;
    window.publishGroup = source => {
        for (const key of ['sensor.p1', 'sensor.p3']) {
            hass.states[key].attributes.uninus_water_auto = {enabled:true, mode_confirmed:true,
                refill_status:'not_configured', alarm_status:'not_configured', alarm_group:structuredClone(source)};
        }
        card.hass = {...hass, states:structuredClone(hass.states)};
        if (window.editor) editor.hass = {...hass, states:structuredClone(hass.states)};
    };
    const dto = (source) => ({tanks:[first, second].map(id => ({id, enabled:true,
        mode_confirmed:true, refill_status:'not_configured', alarm_status:'not_configured',
        alarm_group:structuredClone(source)})), alarm_groups:[structuredClone(source)]});
    window.readGroup = structuredClone(group);
    window.serviceCalls = [];
    hass.callService = (...args) => serviceCalls.push(args);
    hass.callWS = msg => {
        if (!/\\/(auto|alarm_group)\\//.test(msg.type)) return ws(msg);
        wire.push(structuredClone(msg));
        if (msg.type.endsWith('/auto/get')) return Promise.resolve(dto(readGroup));
        if (msg.type.endsWith('/alarm_group/set')) return new Promise((resolve, reject) => {
            window.finishGroup = (result = readGroup) => result === 'reject' ? reject({code:'request_failed'}) : resolve(dto(result));
        });
        throw new Error(`unexpected route ${msg.type}`);
    };
    publishGroup(group);
}"""


def tile(page, name='試驗桶'):
    return page.locator('.tank').filter(has=page.get_by_role('heading', name=name, exact=True))


def group_panel(page, name='共同警報'):
    return page.get_by_role('region', name=f'共用告警：{name}')


def open_group_tab(page):
    page.evaluate(MOUNT_EDITOR)
    page.get_by_role('tab', name='共用告警').click()


def group_badge(page):
    return page.get_by_role('tab', name='共用告警').locator('.tab-badge')


def passive(page):
    assert page.evaluate('serviceCalls') == []
    assert not page.evaluate("activity.events.some(([name]) => name === 'call-service')")


@pytest.mark.parametrize('width', [320, 1100])
def test_shared_alarm_distinguishes_peer_demand_from_local_status(browser_page, width):
    page = browser_page
    page.set_viewport_size({'width': width, 'height': 760})
    page.evaluate("width => document.querySelector('#area').style.width = `${width - 16}px`", width)
    page.evaluate(SETUP)
    page.evaluate("() => { hass.user = {id:'viewer', is_admin:false}; }")
    page.evaluate(SHARED)
    page.evaluate("() => card.setConfig({type:'custom:uninus-water-dashboard', tank_ids:[id(2)]})")
    open_group_tab(page)
    primary = tile(page)
    # The tank-level group projection moved into the collapsed 詳細狀態 drawer;
    # open it so the projection semantics stay assertable.
    primary.locator('.diagnostics-toggle').click()
    expect(primary.get_by_text('本桶正常', exact=True)).to_be_visible()
    expect(primary.get_by_text('觸發桶：遠端蓄水桶', exact=True)).to_be_visible()
    expect(primary.get_by_text('共用輸出回報：開', exact=True)).to_be_visible()
    # The group panel itself is gone from the body: no group DOM, and the
    # shared pill carries no group summary or badge anymore.
    expect(page.locator('uninus-water-dashboard').locator('.alarm-group')).to_have_count(0)
    expect(page.locator('.global-pill')).not_to_contain_text('共用告警')
    # The panel lives in the settings tab; a viewer reads it passively with no
    # action buttons and zero WS traffic.
    expect(group_panel(page)).to_be_visible()
    expect(group_panel(page).get_by_role('button')).to_have_count(0)
    expect(tile(page, '遠端蓄水桶')).to_have_count(0)
    assert page.evaluate("() => document.documentElement.scrollWidth === innerWidth")
    assert page.evaluate('wire') == []
    passive(page)

    page.evaluate("""() => {
        group.actual = 'unknown'; group.phase = 'starting'; publishGroup(group);
    }""")
    expect(primary.get_by_text('共用輸出回報：未確認', exact=True)).to_be_visible()
    expect(primary.get_by_text('觸發桶：遠端蓄水桶', exact=True)).to_be_visible()
    expect(group_panel(page).get_by_text('共用輸出回報：未確認', exact=True)).to_be_visible()
    # The pending-confirmation signal moved from the body pill to the tab badge.
    expect(group_badge(page)).to_be_visible()
    expect(group_badge(page)).to_have_text('1')

    page.evaluate("""() => {
        Object.assign(group, {actual:'off', requested:'off', phase:'fault', fault:'runtime_limit'});
        publishGroup(group);
    }""")
    expect(primary.get_by_text('共用輸出回報：關', exact=True)).to_be_visible()
    expect(group_panel(page).get_by_text('故障：已達運轉上限', exact=True)).to_be_visible()
    expect(page.locator('.global-pill')).not_to_contain_text('共用告警')

    page.evaluate("""() => {
        Object.assign(group, {fault:null, phase:'idle', demanding:[],
            members:{[id(2)]:'normal', [id(3)]:'source_unavailable'}});
        publishGroup(group);
    }""")
    expect(group_panel(page).get_by_text('遠端蓄水桶：水位來源不可用', exact=True)).to_be_visible()
    expect(page.locator('.global-pill')).not_to_contain_text('共用告警')

    # A separate read-only tank alarm is still visible when the group is OFF
    # and disarmed; neither signal substitutes for the other.
    page.evaluate("""() => {
        const entity_id = 'binary_sensor.local_high';
        hass.states[entity_id] = {entity_id, state:'on', attributes:{uninus_water_thresholds:{
            version:1, zone_id:id(1), tank_id:id(2), kind:'high_level_alarm'}}};
        group.armed = false; group.members[id(2)] = 'inactive'; publishGroup(group);
    }""")
    expect(primary.locator('.relation')).to_have_text('高液位告警中')
    expect(primary.get_by_text('共用輸出回報：關', exact=True)).to_be_visible()
    expect(group_panel(page).get_by_role('button')).to_have_count(0)
    expect(page.locator('.global-pill')).to_contain_text('告警中 1 桶')
    passive(page)


def test_lost_level_sensor_prevents_normal_summary_before_group_projection_updates(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("() => { hass.user = {id:'viewer', is_admin:false}; }")
    page.evaluate(SHARED)
    page.evaluate("""() => {
        Object.assign(group, {actual:'off', requested:'off', phase:'idle',
            members:{[id(2)]:'normal', [id(3)]:'normal'}, demanding:[]});
        publishGroup(group);
    }""")
    open_group_tab(page)
    expect(page.locator('.global-pill')).to_have_text('全部正常')
    expect(group_badge(page)).to_be_hidden()
    page.evaluate("() => { hass.states['sensor.p1'].state = 'unavailable'; publishGroup(group); }")
    # The body pill no longer carries the group-level "needs confirmation"
    # summary; the settings tab badge takes that signal over.
    expect(page.locator('.global-pill')).to_have_text('全部正常')
    expect(group_badge(page)).to_be_visible()
    expect(group_badge(page)).to_have_text('1')
    tile(page).locator('.diagnostics-toggle').click()
    expect(tile(page).get_by_text('本桶水位來源不可用', exact=True)).to_be_visible()
    expect(group_panel(page).get_by_text('試驗桶：水位來源不可用', exact=True)).to_be_visible()
    passive(page)


@pytest.mark.parametrize('width', [320, 1100])
def test_group_controls_confirm_server_state_separately_from_output(browser_page, width):
    page = browser_page
    page.set_viewport_size({'width': width, 'height': 760})
    page.evaluate("width => document.querySelector('#area').style.width = `${width - 16}px`", width)
    page.evaluate(SETUP)
    page.evaluate(SHARED)
    open_group_tab(page)
    panel = group_panel(page)
    disarm = panel.get_by_role('button', name='停用', exact=True)
    expect(disarm).to_be_enabled()
    disarm.focus()
    page.keyboard.press('Enter')
    expect(panel.get_by_text('正在更新告警群組…')).to_be_visible()
    expect(panel.get_by_text('共用輸出回報：開', exact=True)).to_be_visible()
    assert page.evaluate('wire.at(-1)') == {
        'type': 'uninus_water_control/alarm_group/set', 'entry_id': '01K00A00000000000000000000',
        'group_id': f'{4:032x}', 'binding_version': f'{20:032x}', 'action': 'disarm',
    }
    page.evaluate("""() => {
        Object.assign(readGroup, {armed:false, actual:'unknown', requested:'off',
            off_unconfirmed:true, phase:'fault', fault:'off_unconfirmed', demanding:[]});
        finishGroup();
    }""")
    expect(panel.get_by_text('共用輸出回報：未確認關閉', exact=True)).to_be_visible()
    expect(panel.get_by_role('button', name='復歸', exact=True)).to_be_disabled()
    expect(panel.get_by_role('button', name='啟用', exact=True)).to_be_disabled()
    # The body keeps no group badge; the tab badge carries the pending signal.
    expect(group_badge(page)).to_be_visible()

    page.evaluate("""() => {
        Object.assign(readGroup, {actual:'off', off_unconfirmed:false, members:{[id(2)]:'inactive', [id(3)]:'rearm_required'}});
        publishGroup(readGroup);
    }""")
    reset = panel.get_by_role('button', name='復歸', exact=True)
    expect(reset).to_be_enabled()
    reset.click()
    expect(panel.get_by_text('正在更新告警群組…')).to_be_visible()
    page.evaluate("() => { Object.assign(readGroup, {phase:'idle', fault:null}); finishGroup(); }")
    arm = panel.get_by_role('button', name='啟用', exact=True)
    expect(arm).to_be_enabled()
    expect(panel.get_by_text('共用輸出回報：關', exact=True)).to_be_visible()
    arm.click()
    expect(panel.get_by_text('正在更新告警群組…')).to_be_visible()
    page.evaluate("() => { readGroup.armed = true; finishGroup(); }")
    rearm = panel.get_by_role('button', name='重新啟用成員：遠端蓄水桶', exact=True)
    expect(rearm).to_be_enabled()
    assert page.evaluate("() => document.documentElement.scrollWidth === innerWidth")
    rearm.click()
    expect(panel.get_by_text('正在更新告警群組…')).to_be_visible()
    page.evaluate("() => { readGroup.members[id(3)] = 'normal'; finishGroup(); }")
    expect(rearm).to_have_count(0)
    assert page.evaluate("wire.filter(msg => msg.type.endsWith('/alarm_group/set'))") == [
        {'type':'uninus_water_control/alarm_group/set', 'entry_id':'01K00A00000000000000000000',
         'group_id':f'{4:032x}', 'binding_version':f'{20:032x}', 'action':action,
         **({'tank_id':f'{3:032x}'} if action == 'rearm_member' else {})}
        for action in ['disarm', 'reset', 'arm', 'rearm_member']
    ]
    assert page.evaluate("wire.at(-1).type.endsWith('/auto/get')")
    passive(page)


@pytest.mark.parametrize('result', ['reject', 'mismatch', 'readback_mismatch', 'demote', 'rebind'])
def test_group_write_cannot_override_current_projection_on_failure_or_scope_change(browser_page, result):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate(SHARED)
    open_group_tab(page)
    panel = group_panel(page)
    panel.get_by_role('button', name='停用', exact=True).click()
    expect(panel.get_by_text('正在更新告警群組…')).to_be_visible()
    page.evaluate("""result => {
        const reply = {...readGroup, armed:false, actual:'off', requested:'off', phase:'idle'};
        if (result === 'demote') {
            hass.user = {id:'viewer', is_admin:false}; publishGroup(group);
        } else if (result === 'rebind') {
            group = {...group, id:id(8), name:'新群組'}; readGroup = structuredClone(group); publishGroup(group);
        }
        finishGroup(result === 'reject' ? 'reject' : result === 'mismatch' ? readGroup : reply);
    }""", result)
    if result == 'rebind':
        expect(panel).to_have_count(0)
        panel = group_panel(page, '新群組')
    elif result == 'demote':
        expect(panel.get_by_role('button')).to_have_count(0)
    else:
        expect(panel.get_by_text('無法確認告警群組', exact=False)).to_be_visible()
        expect(panel.get_by_role('button', name='停用', exact=True)).to_be_disabled()
        panel.get_by_role('button', name='重新讀取告警群組', exact=True).click()
        expect(panel.get_by_role('button', name='停用', exact=True)).to_be_enabled()
    expect(panel.get_by_text('共用輸出回報：開', exact=True)).to_be_visible()
    passive(page)


def test_group_tab_fetches_on_activation_and_refetches_on_reentry(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate(SHARED)
    page.evaluate(MOUNT_EDITOR)
    # The card's own auto read settles first; clear the accumulated wire so the
    # tab-driven fetch counts below are unambiguous (fixture convention).
    page.evaluate("wire.length = 0")
    # Mounting alone never reads group data: fetching is driven by tab switch,
    # exactly like the operation-history tab.
    assert page.evaluate("wire.filter(m => m.type.endsWith('/auto/get')).length") == 0
    page.get_by_role('tab', name='共用告警').click()
    panel = group_panel(page)
    disarm = panel.get_by_role('button', name='停用', exact=True)
    # Enabled only after the server-confirmed read landed (no optimistic UI).
    expect(disarm).to_be_enabled()
    assert page.evaluate("wire.filter(m => m.type.endsWith('/auto/get')).length") == 1
    # Leaving the tab purges its state; re-entering fetches again.
    page.get_by_role('tab', name='顯示', exact=True).click()
    page.get_by_role('tab', name='共用告警').click()
    expect(disarm).to_be_enabled()
    assert page.evaluate("wire.filter(m => m.type.endsWith('/auto/get')).length") == 2
    # The manual refresh entry re-reads without leaving the tab. The fake WS
    # settles in microtasks, so wait on the wire count instead of the transient
    # disabled state.
    refresh = page.get_by_role('button', name='重新整理', exact=True)
    expect(refresh).to_be_enabled()
    refresh.click()
    page.wait_for_function("wire.filter(m => m.type.endsWith('/auto/get')).length === 3")
    expect(refresh).to_be_enabled()
    assert page.evaluate("wire.filter(m => m.type.endsWith('/auto/get')).length") == 3
    passive(page)


def test_shared_binding_is_not_in_card_settings_write(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate(SHARED)
    open_scale_editor(page)
    scale = page.locator('input[data-tank-id]')
    expect(scale).to_be_enabled()
    scale.fill('2.75')
    page.get_by_role('button', name='套用量程', exact=True).click()
    expect(page.get_by_text('已套用並重新讀回確認。', exact=True)).to_be_visible()
    [write] = page.evaluate("wire.filter(msg => msg.type.endsWith('_save'))")
    assert write['changes'] == {'tanks': [{'id': f'{2:032x}', 'scale_max_m': 2.75}]}
    assert not page.evaluate("wire.some(msg => msg.type.includes('/topology_') || msg.type.includes('/alarm_group/'))")
    passive(page)


def test_admin_uses_configured_member_name_when_its_tile_is_missing(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate(SHARED)
    page.evaluate("""() => {
        server.zones[0].tanks.push({id:id(3), name:'僅存在設定中的深水桶', scale_max_m:null});
        delete hass.states['sensor.p3'];
        card.hass = {...hass, states:structuredClone(hass.states)};
    }""")
    open_group_tab(page)
    tile(page).locator('.diagnostics-toggle').click()
    expect(tile(page).get_by_text('觸發桶：僅存在設定中的深水桶', exact=True)).to_be_visible()
    expect(group_panel(page).get_by_text('僅存在設定中的深水桶：要求告警', exact=True)).to_be_visible()
    # Both surfaces resolve the missing member name through the settings channel.
    assert page.evaluate("wire.filter(m => m.type.endsWith('/config_get')).length") >= 1
    passive(page)


def test_group_member_hides_alarm_output_and_projection_lives_in_drawer(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate(SHARED)
    tank = tile(page)  # the scoped, visible member tank
    # The group projection moved into the collapsed details drawer.
    drawer = tank.locator('.diagnostics')
    expect(drawer.locator('.tank-alarm-group')).to_have_count(1)
    expect(tank.locator('.tank-alarm-group')).to_be_hidden()
    tank.locator('.diagnostics-toggle').click()
    expect(tank.locator('.tank-alarm-group')).to_be_visible()
    # A member's per-tank alarm output is owned by the group, so its block is
    # hidden while the refill-output block stays visible.
    expect(tank.locator('[data-control-details="alarm"]')).to_be_hidden()
    expect(tank.locator('[data-control-details="refill"]')).to_be_visible()


def test_demanding_member_vessel_pulses_group_trigger(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate(SHARED)
    tank = tile(page)
    vessel = tank.locator('.vessel')
    trigger = "el => el.classList.contains('group-trigger')"
    # SHARED fixture: id(3) demands while id(2) is normal -> no trigger here.
    assert not vessel.evaluate(trigger)
    page.evaluate("""() => {
        Object.assign(group, {members:{[id(2)]:'demanding', [id(3)]:'normal'},
            demanding:[id(2)]});
        publishGroup(group);
    }""")
    assert vessel.evaluate(trigger)
    page.evaluate("""() => {
        Object.assign(group, {members:{[id(2)]:'normal', [id(3)]:'demanding'},
            demanding:[id(3)]});
        publishGroup(group);
    }""")
    assert not vessel.evaluate(trigger)