"""Approved C entry points: display-only editor + card zone-shared expander."""

from test_dashboard_browser import browser_page
from test_dashboard_editor import SETUP


def test_lovelace_editor_emits_display_config_only(browser_page):
    page = browser_page
    page.evaluate("""() => {
        const cls = customElements.get('uninus-water-dashboard');
        window.editor = cls.getConfigElement();
        window.wire = [];
        editor.hass = {...snapshot({'sensor.p1': projection(1)}), user:{id:'admin',is_admin:true},
            connected:true,connection:{connected:true},callWS:async msg => {wire.push(msg); throw Error('private read');}};
        editor.setConfig({type:'custom:uninus-water-dashboard'});
        document.querySelector('#area').append(editor);
    }""")
    page.get_by_role('switch', name='顯示詳細狀態', exact=True).click()
    page.get_by_role('tab', name='顯示範圍', exact=True).click()
    page.get_by_role('checkbox', name='Water zone', exact=True).check(force=True)
    events = page.evaluate("activity.events.filter(e => e[0] === 'config-changed')")
    assert events[-1][1]['config'] == {'type': 'custom:uninus-water-dashboard', 'entry_id': None,
                                     'show_details': True,
                                     'zone_ids': ['0' * 31 + '1'], 'tank_ids': [], 'tank_order': [],
                                     'display_mode': 'thin'}
    assert page.evaluate('wire') == []


def test_display_selection_echo_reconfigures_existing_card_without_private_reads(browser_page):
    page = browser_page
    page.evaluate("""() => {
        window.card = normalCard(); card.setConfig({type:'custom:uninus-water-dashboard'});
        card.hass = snapshot({'sensor.p1':projection(1), 'sensor.p3':projection(3, 2)});
        document.querySelector('#area').append(card);
        window.original = card.shadowRoot.querySelector('.level');
        card.setConfig({type:'custom:uninus-water-dashboard',tank_ids:[id(1)],show_details:true});
    }""")
    assert page.locator('.tank').count() == 1
    assert page.locator('.tank .diagnostics').is_visible()
    assert page.evaluate("original === card.shadowRoot.querySelector('.level')")
    assert page.evaluate('activity.routes') == []


def test_no_quick_button_or_dialog_on_the_card(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    assert page.get_by_role('button', name='快捷參數', exact=True).count() == 0
    assert page.get_by_role('dialog').count() == 0
