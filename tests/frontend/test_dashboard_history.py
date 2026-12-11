"""Offline browser coverage of the editor's operation-history tab (roadmap item 4 v2).

The history tab lives in the card settings editor (not the card body): it
follows the card's scope like the scale tab, fetches through ``history_get``
on tab activation and refresh, and renders the per-entry audit trail with
category filters, result badges and actors.
"""

import re

import pytest

from test_dashboard_browser import browser_page, playwright  # noqa: F401
from test_dashboard_editor import MOUNT_EDITOR, SETUP

expect = playwright.expect

HISTORY = """() => {
    window.historyCalls = 0;
    const now = Date.now();
    window.historyRecords = [
        {operation:'manual_start', timestamp:new Date(now-60000).toISOString(), entry_id:entry, zone_id:entry, tank_id:id(2), role:'refill', output:'switch.x', actor:'admin', result:'ok', reason:null},
        {operation:'auto_arm', timestamp:new Date(now-120000).toISOString(), entry_id:entry, zone_id:entry, tank_id:id(2), role:null, output:null, actor:'admin', result:'error', reason:'auto_not_configured'},
        {operation:'fault', timestamp:new Date(now-180000).toISOString(), entry_id:entry, zone_id:entry, tank_id:id(2), role:'refill', output:null, actor:null, result:'ok', reason:'off_unconfirmed'},
        {operation:'source_unavailable', timestamp:new Date(now-172800000).toISOString(), entry_id:entry, zone_id:entry, tank_id:id(2), role:'refill', output:null, actor:null, result:'ok', reason:null},
    ];
    const base = hass.callWS;
    hass.callWS = msg => {
        if (!msg.type.endsWith('/history_get')) return base(msg);
        window.lastHistoryMsg = structuredClone(msg);
        historyCalls += 1;
        if (window.historyFail) return Promise.reject({code: window.historyFail});
        return Promise.resolve({records: structuredClone(window.historyRecords)});
    };
}"""


def mount_history(page):
    page.evaluate(SETUP)
    page.evaluate(HISTORY)
    page.evaluate(MOUNT_EDITOR)
    page.get_by_role('tab', name='操作履歷', exact=True).click()


def test_history_tab_lists_records_with_labels_badges_and_actors(browser_page):
    page = browser_page
    mount_history(page)
    rows = page.locator('.zone-history-row')
    expect(rows).to_have_count(4)
    expect(page.locator('.zone-history-row .hist-op')).to_have_text(
        ['手動開始', '自動開啟', '故障', '來源失效'])
    expect(page.locator('.zone-history-row .hist-result')).to_have_text(
        ['成功', '失敗', '成功', '成功'])
    expect(page.locator('.zone-history-row .hist-actor')).to_have_text(
        ['admin', 'admin', '系統', '系統'])
    expect(page.locator('.zone-history-row .hist-tank')).to_have_text(['試驗桶'] * 4)
    # Same-day rows show only the clock; the two-day-old row carries its date.
    times = page.locator('.zone-history-row .hist-time').all_text_contents()
    assert re.fullmatch(r'\d{2}:\d{2}:\d{2}', times[0]), times[0]
    assert re.fullmatch(r'\d{1,2}-\d{1,2} \d{2}:\d{2}:\d{2}', times[3]), times[3]
    # The failed record is tinted and its reason mapped to zh-Hant text.
    error_row = rows.nth(1)
    assert 'error' in (error_row.get_attribute('class') or '')
    expect(error_row.locator('.hist-reason')).to_have_text('自動輸出未設定')
    expect(rows.nth(2).locator('.hist-reason')).to_have_text('未確認關閉')
    # The fetch used the zone entry and the shared limit; a single loaded
    # entry keeps the zone selector hidden.
    assert page.evaluate(
        'lastHistoryMsg.type === "uninus_water_control/history_get" && '
        'lastHistoryMsg.entry_id === entry && lastHistoryMsg.limit === 50')
    expect(page.locator('.history-select')).to_be_hidden()


def test_history_filter_chips_narrow_the_list(browser_page):
    page = browser_page
    mount_history(page)
    expect(page.locator('.zone-history-row')).to_have_count(4)
    fault = page.get_by_role('button', name='故障', exact=True)
    fault.click()
    expect(page.locator('.zone-history-row .hist-op')).to_have_text(['故障'])
    expect(fault).to_have_attribute('aria-pressed', 'true')
    expect(page.get_by_role('button', name='全部', exact=True)).to_have_attribute(
        'aria-pressed', 'false')
    page.get_by_role('button', name='手動', exact=True).click()
    expect(page.locator('.zone-history-row .hist-op')).to_have_text(['手動開始'])
    page.get_by_role('button', name='自動', exact=True).click()
    expect(page.locator('.zone-history-row .hist-op')).to_have_text(['自動開啟'])
    page.get_by_role('button', name='來源', exact=True).click()
    expect(page.locator('.zone-history-row .hist-op')).to_have_text(['來源失效'])
    page.get_by_role('button', name='全部', exact=True).click()
    expect(page.locator('.zone-history-row')).to_have_count(4)
    # A filter without matches says so instead of showing an empty list.
    page.evaluate('window.historyRecords = window.historyRecords.filter(r => r.operation === "manual_start")')
    page.get_by_role('button', name='重新整理', exact=True).click()
    expect(page.locator('.zone-history-row')).to_have_count(1)
    fault.click()
    expect(page.locator('.zone-history-empty')).to_have_text('此篩選條件無記錄')


def test_history_error_shows_notice_then_refresh_recovers(browser_page):
    page = browser_page
    mount_history(page)
    expect(page.locator('.zone-history-row')).to_have_count(4)
    notice = page.locator('.history-notice')
    page.evaluate('window.historyFail = "boom"')
    page.get_by_role('button', name='重新整理', exact=True).click()
    expect(notice).to_have_text('無法載入操作履歷；請重試。')
    expect(page.locator('.zone-history-row')).to_have_count(0)
    # A known backend code maps to its dedicated zh-Hant message.
    page.evaluate('window.historyFail = "entry_not_loaded"')
    page.get_by_role('button', name='重新整理', exact=True).click()
    expect(notice).to_have_text('找不到已載入的補水整合；若已選擇區域，請確認該區域整合已載入。')
    page.evaluate('window.historyFail = null')
    page.get_by_role('button', name='重新整理', exact=True).click()
    expect(page.locator('.zone-history-row')).to_have_count(4)
    expect(notice).to_have_text('')


def test_history_empty_state(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate(HISTORY)
    page.evaluate('window.historyRecords = []')
    page.evaluate(MOUNT_EDITOR)
    page.get_by_role('tab', name='操作履歷', exact=True).click()
    expect(page.locator('.zone-history-empty')).to_have_text('尚無操作記錄')
    expect(page.locator('.zone-history-row')).to_have_count(0)


def test_history_zone_select_switches_entry(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate(HISTORY)
    page.evaluate("""() => {
        window.entries.push({domain:'uninus_water_control', state:'loaded', entry_id:id(3), title:'西區'});
        const inner = hass.callWS;
        hass.callWS = msg => {
            if (msg.type.endsWith('/history_get') && msg.entry_id === id(3)) {
                historyCalls += 1;
                window.lastHistoryMsg = structuredClone(msg);
                return Promise.resolve({records: structuredClone(historyRecords).slice(0, 1)});
            }
            if (msg.type.endsWith('/config_get') && msg.entry_id === id(3)) {
                return Promise.resolve({...structuredClone(server), entry_id: id(3)});
            }
            return inner(msg);
        };
    }""")
    page.evaluate(MOUNT_EDITOR)
    page.get_by_role('tab', name='操作履歷', exact=True).click()
    select = page.locator('.history-select')
    expect(select).to_be_visible()
    expect(select.locator('option')).to_have_count(2)
    expect(page.locator('.zone-history-row')).to_have_count(4)
    second = page.evaluate('id(3)')
    select.select_option(second)
    expect(page.locator('.zone-history-row')).to_have_count(1)
    assert page.evaluate('lastHistoryMsg.entry_id === id(3) && lastHistoryMsg.limit === 50')


def test_history_purges_and_refetches_on_reentry(browser_page):
    page = browser_page
    mount_history(page)
    expect(page.locator('.zone-history-row')).to_have_count(4)
    assert page.evaluate('historyCalls') == 1
    page.get_by_role('tab', name='顯示', exact=True).click()
    page.get_by_role('tab', name='操作履歷', exact=True).click()
    expect(page.locator('.zone-history-row')).to_have_count(4)
    assert page.evaluate('historyCalls') == 2