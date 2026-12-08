"""Offline Playwright coverage of the bundled shared-alarm Lovelace console."""

import pytest

from test_dashboard_browser import browser_page, playwright  # noqa: F401
from test_dashboard_editor import SETUP, open_scale_editor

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


def group_panel(page):
    return page.get_by_role('region', name='共用告警：共同警報')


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
    primary = tile(page)
    expect(primary.get_by_text('本桶正常', exact=True)).to_be_visible()
    expect(primary.get_by_text('觸發桶：遠端蓄水桶', exact=True)).to_be_visible()
    expect(primary.get_by_text('共用輸出回報：開', exact=True)).to_be_visible()
    expect(group_panel(page)).to_be_visible()
    expect(group_panel(page).get_by_role('button')).to_have_count(0)
    expect(tile(page, '遠端蓄水桶')).to_have_count(0)
    expect(page.locator('.global-pill')).to_contain_text('共用告警運轉中')
    assert page.evaluate("() => document.documentElement.scrollWidth === innerWidth")
    assert page.evaluate('wire') == []
    passive(page)

    page.evaluate("""() => {
        group.actual = 'unknown'; group.phase = 'starting'; publishGroup(group);
    }""")
    expect(primary.get_by_text('共用輸出回報：未確認', exact=True)).to_be_visible()
    expect(primary.get_by_text('觸發桶：遠端蓄水桶', exact=True)).to_be_visible()
    expect(page.locator('.global-pill')).not_to_contain_text('全部正常')

    page.evaluate("""() => {
        Object.assign(group, {actual:'off', requested:'off', phase:'fault', fault:'runtime_limit'});
        publishGroup(group);
    }""")
    expect(primary.get_by_text('共用輸出回報：關', exact=True)).to_be_visible()
    expect(group_panel(page).get_by_text('故障：已達運轉上限', exact=True)).to_be_visible()
    expect(page.locator('.global-pill')).not_to_contain_text('全部正常')

    page.evaluate("""() => {
        Object.assign(group, {fault:null, phase:'idle', demanding:[],
            members:{[id(2)]:'normal', [id(3)]:'source_unavailable'}});
        publishGroup(group);
    }""")
    expect(group_panel(page).get_by_text('遠端蓄水桶：水位來源不可用', exact=True)).to_be_visible()
    expect(page.locator('.global-pill')).not_to_contain_text('全部正常')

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
    expect(primary.get_by_role('button', name='停用', exact=True)).to_have_count(0)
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
    expect(page.locator('.global-pill')).to_have_text('全部正常')
    page.evaluate("() => { hass.states['sensor.p1'].state = 'unavailable'; publishGroup(group); }")
    expect(page.locator('.global-pill')).to_contain_text('共用告警需確認')
    expect(tile(page).get_by_text('本桶水位來源不可用', exact=True)).to_be_visible()
    passive(page)


@pytest.mark.parametrize('width', [320, 1100])
def test_group_controls_confirm_server_state_separately_from_output(browser_page, width):
    page = browser_page
    page.set_viewport_size({'width': width, 'height': 760})
    page.evaluate("width => document.querySelector('#area').style.width = `${width - 16}px`", width)
    page.evaluate(SETUP)
    page.evaluate(SHARED)
    panel = group_panel(page)
    disarm = panel.get_by_role('button', name='停用', exact=True)
    expect(disarm).to_be_enabled()
    assert disarm.bounding_box()['height'] >= 44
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
    expect(page.locator('.global-pill')).not_to_contain_text('全部正常')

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
    assert rearm.bounding_box()['height'] >= 44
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
        panel = page.get_by_role('region', name='共用告警：新群組')
    elif result == 'demote':
        expect(panel.get_by_role('button')).to_have_count(0)
    else:
        expect(panel.get_by_text('無法確認告警群組', exact=False)).to_be_visible()
        expect(panel.get_by_role('button', name='停用', exact=True)).to_be_disabled()
        panel.get_by_role('button', name='重新讀取告警群組', exact=True).click()
        expect(panel.get_by_role('button', name='停用', exact=True)).to_be_enabled()
    expect(panel.get_by_text('共用輸出回報：開', exact=True)).to_be_visible()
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
    expect(tile(page).get_by_text('觸發桶：僅存在設定中的深水桶', exact=True)).to_be_visible()
    expect(group_panel(page).get_by_text('僅存在設定中的深水桶：要求告警', exact=True)).to_be_visible()
    assert page.evaluate("wire.filter(m => m.type.endsWith('/config_get')).length") == 1
    passive(page)
