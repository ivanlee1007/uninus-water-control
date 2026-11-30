"""C zone-thresholds conflict review; no public topology mutation surface."""
import pytest

from test_dashboard_browser import browser_page  # noqa: F401
from test_dashboard_editor import SETUP, open_scale_editor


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
    open_scale_editor(page)
    scale = page.locator('input[data-tank-id]')
    scale.wait_for()
    scale.fill('2.75')
    draft = scale.element_handle()
    page.get_by_role('button', name='套用量程', exact=True).click()
    page.get_by_role('tabpanel', name='每桶量程').get_by_text(notice, exact=False).wait_for()
    assert scale.input_value() == '2.75'
    assert scale.evaluate('(el, old) => el === old', draft)
    assert scale.is_disabled()
    assert page.get_by_role('button', name='套用量程', exact=True).is_disabled()
    [write] = page.evaluate("wire.filter(x => x.type.endsWith('_save'))")
    assert (write['if_revision'], write['if_source_snapshot']) == ('a' * 64, 'b' * 64)
    assert write['changes'] == {'tanks': [{'id': '0' * 31 + '2', 'scale_max_m': 2.75}]}
    assert 'zones' not in write and 'remove' not in write


def test_scale_apply_cannot_clear_optional_binding_or_rebind_level(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    open_scale_editor(page)
    scale = page.locator('input[data-tank-id]')
    scale.wait_for()
    scale.fill('2.75')
    assert page.locator('ha-entity-picker').count() == 0
    page.get_by_role('button', name='套用量程', exact=True).click()
    page.get_by_text('已套用並重新讀回確認。', exact=True).wait_for()
    [write] = page.evaluate("wire.filter(x => x.type.endsWith('_save'))")
    assert write['changes'] == {'tanks': [{'id': '0' * 31 + '2', 'scale_max_m': 2.75}]}
    assert 'zones' not in write and 'remove' not in write
    assert not page.evaluate("wire.some(x => x.type.includes('/topology_'))")
