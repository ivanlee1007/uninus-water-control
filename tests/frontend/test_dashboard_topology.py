"""C boundary: topology belongs to native Options, never the Card editor.

Mutation/Registry acceptance remains in test_native_card_topology and native
Options suites. This module covers the replacement public display boundary.
"""
import pytest

from test_dashboard_browser import browser_page  # noqa: F401
from test_dashboard_editor import SETUP, open_scale_editor


def test_display_selection_cancel_does_not_enroll_or_add_a_tank(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("""() => {
      card.remove(); wire.length=0;
      editor = customElements.get('uninus-water-dashboard').getConfigElement();
      const state = projection(2,1,0);
      editor.hass={...hass,states:{'sensor.p2':state}};
      editor.setConfig({type:'custom:uninus-water-dashboard'});
      document.querySelector('#area').append(editor);
    }""")
    page.get_by_role('tab', name='顯示範圍', exact=True).click()
    page.get_by_role('checkbox', name='Water zone · Tank 2', exact=True).check()
    assert page.evaluate('wire') == []
    assert page.get_by_role('button', name='新增水桶', exact=True).count() == 0
    assert page.get_by_role('button', name='編輯區域與水桶', exact=True).count() == 0
    page.evaluate("editor.remove()")
    assert page.evaluate('wire') == []
    [event] = page.evaluate("activity.events.filter(e=>e[0]==='config-changed')")
    assert event[1]['config']['tank_ids'] == ['0'*31+'2']
    assert page.evaluate('server.zones[0].tanks.length') == 1


@pytest.mark.parametrize('surface', ['thresholds', 'scales'])
def test_no_public_topology_mutator_or_binding_picker(browser_page, surface):
    page = browser_page
    page.evaluate(SETUP)
    if surface == 'scales':
        open_scale_editor(page)
        page.locator('input[data-tank-id]').wait_for()
    else:
        page.locator('.zone-thresholds summary').click()
        page.get_by_role('checkbox', name='Water zone · 啟用低液位告警').wait_for()
        assert page.locator('input[data-tank-id]').count() == 0
    assert page.get_by_role('textbox', name='水桶名稱', exact=True).count() == 0
    assert page.get_by_role('button', name='移除區域', exact=True).count() == 0
    assert page.locator('ha-entity-picker,ha-selector').count() == 0
    assert page.evaluate("!wire.some(m=>m.type.includes('/topology_') || m.type.endsWith('_save'))")


@pytest.mark.parametrize('code,status', [
    ('settings_unavailable', '無法安全讀取整合設定'),
    ('entry_not_loaded', '找不到已載入的補水整合'),
    ('unauthorized', '只有整合管理員可以讀取及套用設定'),
    (None, '無法驗證整合回傳的設定'),
], ids=['unavailable', 'entry-not-loaded', 'unauthorized', 'wrong-entry-readback'])
@pytest.mark.parametrize('surface', ['thresholds', 'scales'])
def test_unavailable_settings_never_open_a_writable_settings_draft(browser_page, code, status, surface):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("""code => {
      card.remove();
      hass.callWS=async msg=>{
        if (!msg.type.endsWith('/config_get')) return ws(msg);
        wire.push(msg);
        if (code === null) return {...server, entry_id: '01K00A00000000000000000001'};
        throw {code};
      };
      card = mount();
    }""", code)
    if surface == 'scales':
        open_scale_editor(page)
        page.get_by_text(status, exact=False).wait_for()
        assert page.locator('input[data-tank-id]').count() == 0
        assert page.get_by_role('button', name='套用量程', exact=True).is_disabled()
    else:
        page.locator('.zone-thresholds summary').click()
        page.get_by_text(status, exact=False).wait_for()
        grips = page.locator('.zone-thresholds [role="slider"]')
        assert grips.count() == 4
        clears = page.locator('.zone-thresholds .alarm-side button')
        assert clears.count() == 2
        enables = page.locator('.zone-thresholds input[type=checkbox]')
        assert enables.count() == 2
        assert all(grip.get_attribute('aria-disabled') == 'true' for grip in grips.all())
        assert all(clear.is_disabled() for clear in clears.all())
        assert all(enable.is_disabled() for enable in enables.all())
        assert page.get_by_role('button', name='儲存共用門檻', exact=True).is_disabled()
    assert page.evaluate("!wire.some(x => x.type.endsWith('_save') || x.type.includes('/topology_'))")
