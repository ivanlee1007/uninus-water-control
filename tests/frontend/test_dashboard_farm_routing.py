"""Offline Playwright coverage of farm-owned cross-zone group routing (Batch 3).

A farm entry owns groups whose members span zone entries. The group panel now
lives in the settings editor's 共用告警 tab (moved out of the card body): the
tab must show those groups, label their members "zone/tank" so same-name tanks
stay distinct, and route every group action to the OWNER entry — including on
a card/editor scoped to a single zone entry: the farm entry sits outside the
display scope but is folded into the loaded read set so routing and readback
see it. A group without a published owner keeps the legacy member-zone routing,
and an unloaded owner fails closed instead of rerouting to a member's zone.
"""

import pytest

from test_dashboard_browser import browser_page, playwright  # noqa: F401

expect = playwright.expect

EAST = '01K00A0000000000000000000E'
WEST = '01K00A0000000000000000000F'
FARM = '01K00A000000000000000000F0'
E_TANK = '0' * 30 + 'e1'
W_TANK = '0' * 30 + 'f1'
GROUP = '0' * 30 + 'a1'
BINDING = '0' * 30 + 'b1'

# Takes the card's scope (a zone entry id) or None for an unscoped card.
FARM_SETUP = """(scope) => {
    const type = 'custom:uninus-water-dashboard';
    const east = '01K00A0000000000000000000E', west = '01K00A0000000000000000000F';
    const farm = '01K00A000000000000000000F0';
    const eTank = id(0xE1), wTank = id(0xF1);
    window.ids = {east, west, farm, eTank, wTank};
    window.server = {
        [east]: {version:1, entry_id:east, revision:'a'.repeat(64), source_snapshot:'b'.repeat(64),
            zones:[{id:east, name:'東區', refill:null, alarm:null,
                tanks:[{id:eTank, name:'東1桶', scale_max_m:null}]}]},
        [west]: {version:1, entry_id:west, revision:'c'.repeat(64), source_snapshot:'d'.repeat(64),
            zones:[{id:west, name:'西區', refill:null, alarm:null,
                tanks:[{id:wTank, name:'西1桶', scale_max_m:null}]}]},
        [farm]: {version:1, entry_id:farm, revision:'e'.repeat(64), source_snapshot:'f'.repeat(64), zones:[]},
    };
    window.entries = [
        {domain:'uninus_water_control', state:'loaded', entry_id:east},
        {domain:'uninus_water_control', state:'loaded', entry_id:west},
        {domain:'uninus_water_control', state:'loaded', entry_id:farm},
    ];
    window.wire = [];
    window.serviceCalls = [];
    // The fake backend serves a group through its OWNER entry only, exactly
    // like the real auto/get transport (alarm_groups + tank projections).
    window.readGroup = {id:id(0xA1), binding_version:id(0xB1), name:'農場群組A', owner_entry_id:farm,
        armed:true, actual:'on', requested:'on', fault:null, phase:'running', off_unconfirmed:false,
        commissioned:true, max_runtime_seconds:45,
        members:{[eTank]:'normal', [wTank]:'demanding'}, demanding:[wTank]};
    window.dto = entryId => ({tanks:[],
        alarm_groups: readGroup && readGroup.owner_entry_id === entryId ? [structuredClone(readGroup)] : []});
    window.hass = {user:{id:'admin',is_admin:true}, connected:true, connection:{connected:true},
        states:{},
        callService: (...args) => serviceCalls.push(args),
        callWS: async msg => {
            wire.push(structuredClone(msg));
            if (msg.type === 'config_entries/get') return structuredClone(entries);
            if (msg.type.endsWith('/config_get')) return structuredClone(server[msg.entry_id]);
            if (msg.type.endsWith('/auto/get')) return structuredClone(dto(msg.entry_id));
            if (msg.type.endsWith('/alarm_group/set')) return new Promise((resolve, reject) => {
                window.finishGroup = result => result === 'reject' ? reject({code:'request_failed'}) : resolve(dto(msg.entry_id));
            });
            throw new Error('unexpected route ' + msg.type);
        }};
    // The farm group is projected onto BOTH member zone tanks (cross-entry
    // projection), carrying the farm owner in its view.
    window.publishGroup = source => {
        for (const [entity, zoneId, zoneName, tankId, tankName] of [
            ['sensor.e1', east, '東區', eTank, '東1桶'],
            ['sensor.w1', west, '西區', wTank, '西1桶']]) {
            hass.states[entity] = {entity_id: entity, state: '1.4', attributes: {
                unit_of_measurement: 'm',
                uninus_water_dashboard: {version:1,
                    zone:{id:zoneId, name:zoneName, index:0},
                    tank:{id:tankId, name:tankName, index:0}},
                uninus_water_auto: {enabled:false, mode_confirmed:true,
                    refill_status:'not_configured', alarm_status:'not_configured',
                    alarm_group: source ? structuredClone(source) : undefined},
                uninus_water_display: {version:1, refill:null, alarm:null, scale_max_m:null},
            }};
        }
        card.hass = {...hass, states:structuredClone(hass.states)};
        if (window.editor) editor.hass = {...hass, states:structuredClone(hass.states)};
    };
    window.mountCard = (entryScope) => {
        document.querySelector('#area').replaceChildren();
        const fresh = normalCard();
        fresh.setConfig(entryScope ? {type, entry_id: entryScope} : {type});
        fresh.hass = hass;
        document.querySelector('#area').append(fresh);
        window.card = fresh;
        publishGroup(readGroup);
        return fresh;
    };
    // The editor edits the card's config, so it carries the same scope.
    window.mountEditor = (entryScope) => {
        if (window.editor) window.editor.remove();
        window.editor = card.constructor.getConfigElement();
        editor.setConfig(entryScope ? {type, entry_id: entryScope} : {type});
        editor.hass = hass;
        document.querySelector('#area').append(editor);
        return editor;
    };
    window.mountCard(scope);
}"""


def panel(page, name='農場群組A'):
    return page.get_by_role('region', name=f'共用告警：{name}')


def open_group_tab(page, scope=None):
    page.evaluate("scope => mountEditor(scope)", scope)
    page.get_by_role('tab', name='共用告警').click()


def group_writes(page):
    return page.evaluate("wire.filter(msg => msg.type.endsWith('/alarm_group/set'))")


def passive(page):
    assert page.evaluate('serviceCalls') == []
    assert not page.evaluate("activity.events.some(([name]) => name === 'call-service')")


def test_farm_group_panel_labels_members_by_zone_and_routes_to_owner(browser_page):
    page = browser_page
    page.evaluate(FARM_SETUP, None)
    open_group_tab(page)
    region = panel(page)
    expect(region).to_be_visible()
    # Cross-zone members read "zone/tank"; the trigger list uses the same labels.
    expect(region.get_by_text('東區/東1桶：正常', exact=True)).to_be_visible()
    expect(region.get_by_text('西區/西1桶：要求告警', exact=True)).to_be_visible()
    expect(region.get_by_text('觸發桶：西區/西1桶', exact=True)).to_be_visible()
    disarm = region.get_by_role('button', name='停用', exact=True)
    expect(disarm).to_be_enabled()
    disarm.click()
    expect(region.get_by_text('正在更新告警群組…')).to_be_visible()
    # The write is addressed to the FARM OWNER — never to a member's zone.
    assert group_writes(page) == [
        {'type': 'uninus_water_control/alarm_group/set', 'entry_id': FARM,
         'group_id': GROUP, 'binding_version': BINDING, 'action': 'disarm'}]
    # The readback merge includes the owner entry's row.
    assert page.evaluate(
        "wire.some(msg => msg.type.endsWith('/auto/get') && msg.entry_id === window.ids.farm)")
    page.evaluate("""() => {
        Object.assign(readGroup, {armed:false, actual:'off', requested:'off', phase:'idle', demanding:[]});
        finishGroup();
    }""")
    expect(region.get_by_role('button', name='啟用', exact=True)).to_be_visible()
    expect(region.get_by_role('button', name='停用', exact=True)).to_be_hidden()
    passive(page)


def test_scoped_card_folds_the_farm_owner_into_its_read_set(browser_page):
    page = browser_page
    page.evaluate(FARM_SETUP, EAST)
    open_group_tab(page, EAST)
    region = panel(page)
    # The scoped surfaces still show the farm group (its 東1桶 is a member)…
    expect(region).to_be_visible()
    expect(region.get_by_text('西區/西1桶：要求告警', exact=True)).to_be_visible()
    # …but never render the other zone's tiles.
    expect(page.get_by_role('heading', name='東1桶', exact=True)).to_be_visible()
    expect(page.get_by_role('heading', name='西1桶', exact=True)).to_have_count(0)
    disarm = region.get_by_role('button', name='停用', exact=True)
    expect(disarm).to_be_enabled()
    disarm.click()
    expect(region.get_by_text('正在更新告警群組…')).to_be_visible()
    assert group_writes(page) == [
        {'type': 'uninus_water_control/alarm_group/set', 'entry_id': FARM,
         'group_id': GROUP, 'binding_version': BINDING, 'action': 'disarm'}]
    # The scoped read set is exactly the own zone + the farm owner: 西區 is
    # outside scope and stays unqueried.
    autos = page.evaluate("wire.filter(m => m.type.endsWith('/auto/get')).map(m => m.entry_id)")
    assert set(autos) == {EAST, FARM}
    page.evaluate("""() => {
        Object.assign(readGroup, {armed:false, actual:'off', requested:'off', phase:'idle', demanding:[]});
        finishGroup();
    }""")
    expect(region.get_by_role('button', name='停用', exact=True)).to_be_hidden()
    passive(page)


def test_zone_group_keeps_plain_labels_and_routes_to_its_own_entry(browser_page):
    page = browser_page
    page.evaluate(FARM_SETUP, None)
    page.evaluate("""() => {
        readGroup = {id:id(0xC1), binding_version:id(0xD1), name:'東區共用告警', owner_entry_id: window.ids.east,
            armed:true, actual:'on', requested:'on', fault:null, phase:'running', off_unconfirmed:false,
            commissioned:true, max_runtime_seconds:45,
            members:{[ids.eTank]:'demanding'}, demanding:[ids.eTank]};
        publishGroup(readGroup);
    }""")
    open_group_tab(page)
    region = panel(page, '東區共用告警')
    expect(region).to_be_visible()
    # A single-zone group keeps the plain tank name — zero display change.
    expect(region.get_by_text('東1桶：要求告警', exact=True)).to_be_visible()
    expect(region.get_by_text('東區/', exact=False)).to_have_count(0)
    expect(region.get_by_text('觸發桶：東1桶', exact=True)).to_be_visible()
    disarm = region.get_by_role('button', name='停用', exact=True)
    expect(disarm).to_be_enabled()
    disarm.click()
    expect(region.get_by_text('正在更新告警群組…')).to_be_visible()
    # The published owner routes the action to the zone entry itself.
    assert group_writes(page) == [
        {'type': 'uninus_water_control/alarm_group/set', 'entry_id': EAST,
         'group_id': '0' * 30 + 'c1', 'binding_version': '0' * 30 + 'd1', 'action': 'disarm'}]
    passive(page)


def test_farm_group_controls_fail_closed_when_owner_unloaded(browser_page):
    page = browser_page
    page.evaluate(FARM_SETUP, None)
    # The farm entry unloads while its projection still sits on the tank
    # entities: the panel stays visible but no action can be confirmed.
    page.evaluate("""() => {
        entries.find(row => row.entry_id === window.ids.farm).state = 'not_loaded';
        wire.length = 0;
        mountCard();
        mountEditor();
    }""")
    page.get_by_role('tab', name='共用告警').click()
    region = panel(page)
    expect(region).to_be_visible()
    expect(region.get_by_role('button', name='停用', exact=True)).to_be_disabled()
    assert group_writes(page) == []
    # The unloaded owner is never queried, and no write reroutes to a zone.
    assert not page.evaluate(
        "wire.some(m => m.type.endsWith('/auto/get') && m.entry_id === window.ids.farm)")
    passive(page)


def test_farm_rearm_member_routes_to_owner_with_zone_label(browser_page):
    page = browser_page
    page.evaluate(FARM_SETUP, None)
    page.evaluate("""() => {
        Object.assign(readGroup, {armed:false, actual:'off', requested:'off', phase:'idle', demanding:[],
            members:{[ids.eTank]:'normal', [ids.wTank]:'rearm_required'}});
        publishGroup(readGroup);
    }""")
    open_group_tab(page)
    region = panel(page)
    rearm = region.get_by_role('button', name='重新啟用成員：西區/西1桶', exact=True)
    expect(rearm).to_be_enabled()
    rearm.click()
    expect(region.get_by_text('正在更新告警群組…')).to_be_visible()
    assert group_writes(page) == [
        {'type': 'uninus_water_control/alarm_group/set', 'entry_id': FARM,
         'group_id': GROUP, 'binding_version': BINDING,
         'action': 'rearm_member', 'tank_id': W_TANK}]
    page.evaluate("""() => {
        readGroup.members[ids.wTank] = 'normal';
        finishGroup();
    }""")
    expect(rearm).to_be_hidden()
    passive(page)