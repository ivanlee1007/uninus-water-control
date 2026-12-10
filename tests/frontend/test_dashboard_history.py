"""Offline browser coverage of the zone operation-history panel (roadmap item 4 v2).

The panel fetches the per-entry audit trail through ``history_get`` when the
zone section is opened, renders labelled rows with result badges and actors,
and supports category filters, refresh and honest error states.
"""

import re

import pytest

from test_dashboard_browser import browser_page, playwright  # noqa: F401
from test_dashboard_editor import SETUP

expect = playwright.expect

HISTORY = """() => {
    window.historyCalls = 0;
    const now = Date.now();
    window.historyRecords = [
        {operation:'manual_start', timestamp:new Date(now-60000).toISOString(), entry_id:entry, zone_id:id(1), tank_id:id(2), role:'refill', output:'switch.x', actor:'admin', result:'ok', reason:null},
        {operation:'auto_arm', timestamp:new Date(now-120000).toISOString(), entry_id:entry, zone_id:id(1), tank_id:id(2), role:null, output:null, actor:'admin', result:'error', reason:'auto_not_configured'},
        {operation:'fault', timestamp:new Date(now-180000).toISOString(), entry_id:entry, zone_id:id(1), tank_id:id(2), role:'refill', output:null, actor:null, result:'ok', reason:'off_unconfirmed'},
        {operation:'source_unavailable', timestamp:new Date(now-172800000).toISOString(), entry_id:entry, zone_id:id(1), tank_id:id(2), role:'refill', output:null, actor:null, result:'ok', reason:null},
    ];
    const base = hass.callWS;
    hass.callWS = msg => {
        if (!msg.type.endsWith('/history_get')) return base(msg);
        window.lastHistoryMsg = structuredClone(msg);
        historyCalls += 1;
        if (window.historyFail) return Promise.reject({code: window.historyFail});
        return Promise.resolve({records: structuredClone(window.historyRecords)});
    };
    window.publish = () => { card.hass = {...hass, states:structuredClone(hass.states)}; };
}"""


def open_panel(page):
    page.locator('.zone-history > summary').click()


def test_history_panel_lists_records_with_labels_badges_and_actors(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate(HISTORY)
    page.evaluate('publish()')
    open_panel(page)
    rows = page.locator('.zone-history-row')
    expect(rows).to_have_count(4)
    expect(page.locator('.zone-history-row .hist-op')).to_have_text(
        ['手動開始', '自動開啟', '故障', '來源失效'])
    expect(page.locator('.zone-history-row .hist-result')).to_have_text(
        ['成功', '失敗', '成功', '成功'])
    expect(page.locator('.zone-history-row .hist-actor')).to_have_text(
        ['admin', 'admin', '系統', '系統'])
    expect(page.locator('.zone-history-row .hist-tank')).to_have_text(
        ['試驗桶'] * 4)
    # Same-day rows show only the clock; the two-day-old row carries its date.
    times = page.locator('.zone-history-row .hist-time').all_text_contents()
    import re
    assert re.fullmatch(r'\d{2}:\d{2}:\d{2}', times[0]), times[0]
    assert re.fullmatch(r'\d{1,2}-\d{1,2} \d{2}:\d{2}:\d{2}', times[3]), times[3]
    # The failed record is tinted and its reason mapped to zh-Hant text.
    error_row = rows.nth(1)
    assert 'error' in (error_row.get_attribute('class') or '')
    expect(error_row.locator('.hist-reason')).to_have_text('自動輸出未設定')
    expect(rows.nth(2).locator('.hist-reason')).to_have_text('未確認關閉')
    # The fetch used the zone entry and the shared limit.
    assert page.evaluate(
        'lastHistoryMsg.type === "uninus_water_control/history_get" && '
        'lastHistoryMsg.entry_id === id(1) && lastHistoryMsg.limit === 50')


def test_history_filter_chips_narrow_the_list(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate(HISTORY)
    page.evaluate('publish()')
    open_panel(page)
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


def test_history_error_shows_notice_then_refresh_recovers(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate(HISTORY)
    page.evaluate('publish()')
    open_panel(page)
    expect(page.locator('.zone-history-row')).to_have_count(4)
    page.evaluate('window.historyFail = "boom"')
    page.get_by_role('button', name='重新整理', exact=True).click()
    notice = page.locator('.zone-history-notice')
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
    page.evaluate('publish()')
    open_panel(page)
    expect(page.locator('.zone-history-empty')).to_have_text('尚無操作記錄')
    expect(page.locator('.zone-history-row')).to_have_count(0)


def test_history_refresh_refetches_without_reopening(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate(HISTORY)
    page.evaluate('publish()')
    open_panel(page)
    expect(page.locator('.zone-history-row')).to_have_count(4)
    assert page.evaluate('historyCalls') == 1
    page.get_by_role('button', name='重新整理', exact=True).click()
    expect(page.locator('.zone-history-row')).to_have_count(4)
    assert page.evaluate('historyCalls') == 2