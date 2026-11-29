"""C zone-thresholds conflict review; no public topology mutation surface."""
import pytest

from test_dashboard_browser import browser_page  # noqa: F401
from test_dashboard_editor import SETUP


@pytest.mark.parametrize(('key', 'notice'), [
    ('revision', '設定已被變更'), ('source_snapshot', '水桶來源已變更'),
])
def test_conflict_surfaces_error_keeps_draft_and_original_cas(browser_page, key, notice):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("""key => {
        hass.callWS = async msg => {
            if (!msg.type.endsWith('/config_save')) return ws(msg);
            wire.push(structuredClone(msg));
            server[key] = 'd'.repeat(64);
            server.zones[0].tanks[0].scale_max_m = 4;
            server.zones[0].tanks[0].name = '目前水桶';
            throw {code: key === 'revision' ? 'stale_revision' : 'stale_source'};
        };
    }""", key)
    details = page.locator('.zone-thresholds').first
    details.locator('summary').click()
    scale = page.get_by_role('spinbutton', name='試驗桶 水位顯示量程上限（m）', exact=True)
    scale.wait_for()
    scale.fill('2.75')
    draft = scale.element_handle()
    page.get_by_role('button', name='儲存共用門檻', exact=True).click()
    page.locator('.zone-thresholds-notice').get_by_text(notice, exact=False).wait_for()
    assert scale.input_value() == '2.75'
    assert scale.evaluate('(el, old) => el === old', draft)
    assert scale.is_enabled()
    [write] = page.evaluate("wire.filter(x => x.type.endsWith('_save'))")
    assert (write['if_revision'], write['if_source_snapshot']) == ('a' * 64, 'b' * 64)
    assert write['changes'] == {'tanks': [{'id': '0' * 31 + '2', 'scale_max_m': 2.75}]}
    assert 'zones' not in write and 'remove' not in write


def test_quick_save_cannot_clear_optional_binding_or_rebind_level(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.locator('.zone-thresholds summary').click()
    scale = page.get_by_role('spinbutton', name='試驗桶 水位顯示量程上限（m）', exact=True)
    scale.wait_for()
    scale.fill('2.75')
    assert page.locator('ha-entity-picker').count() == 0
    page.get_by_role('button', name='儲存共用門檻', exact=True).click()
    page.get_by_text('已儲存並重新讀回確認。', exact=True).wait_for()
    [write] = page.evaluate("wire.filter(x => x.type.endsWith('_save'))")
    assert write['changes'] == {'tanks': [{'id': '0' * 31 + '2', 'scale_max_m': 2.75}]}
    assert 'zones' not in write and 'remove' not in write
    assert not page.evaluate("wire.some(x => x.type.includes('/topology_'))")
