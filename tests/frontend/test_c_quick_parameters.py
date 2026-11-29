"""Approved C entry points: display-only editor + zone-shared parameters panel."""

from test_dashboard_browser import browser_page
from test_dashboard_editor import SETUP


def test_lovelace_editor_emits_display_config_and_mounts_parameters(browser_page):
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
    # Display settings emit config-changed only; the parameters panel
    # is mounted inside the form but has no unsaved draft yet.
    page.get_by_role('tab', name='補水參數', exact=True).click()
    assert page.get_by_role('button', name='儲存共用參數', exact=True).count() == 1
    assert page.evaluate("wire.every(m => !m.type.endsWith('/config_save'))")
    page.get_by_role('tab', name='顯示與配置', exact=True).click()
    page.get_by_role('switch', name='顯示詳細狀態', exact=True).click()
    page.get_by_role('checkbox', name='Water zone', exact=True).check(force=True)
    events = page.evaluate("activity.events.filter(e => e[0] === 'config-changed')")
    assert events[-1][1]['config'] == {'type': 'custom:uninus-water-dashboard', 'show_details': True,
                                     'zone_ids': ['0' * 31 + '1'], 'tank_ids': [], 'display_mode': 'thin'}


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
    page.evaluate("""() => {
        editor.remove(); window.card = normalCard(); card.setConfig({type:'custom:uninus-water-dashboard'});
        card.hass = snapshot({'sensor.p2': projection(2)});
        document.querySelector('#area').append(card);
    }""")
    assert page.get_by_role('button', name='快捷參數', exact=True).count() == 0
    assert page.get_by_role('dialog').count() == 0
    assert page.locator('uninus-water-dashboard-parameters').count() == 0


def test_parameters_panel_renders_zone_shared_thresholds_and_per_tank_scale(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    refill = page.get_by_role("group", name="補水門檻", exact=True)
    assert refill.get_by_role("spinbutton", name="下限（m）").input_value() == "0.5"
    assert refill.get_by_role("spinbutton", name="上限（m）").input_value() == "1.5"
    assert page.get_by_role("button", name="儲存共用參數", exact=True).is_disabled()
    # Per-tank scale: one input for the tank.
    assert page.get_by_role("spinbutton", name="水位顯示量程上限（m）", exact=True).count() == 1
    # Saving is gated on a change, and no display-mode config is written by the panel.
    assert not page.evaluate("wire.some(m => m.type.endsWith('/config_save'))")


def test_detached_panel_requires_new_hass_before_any_replacement_read(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.get_by_role('spinbutton', name='水位顯示量程上限（m）', exact=True).wait_for()
    page.evaluate("""()=>{
      editor.remove(); window.requestCount=wire.length;
      document.querySelector('#area').append(editor);
    }""")
    # Drain settled JS microtasks without polling a product timer.
    page.evaluate('new Promise(resolve=>requestAnimationFrame(()=>resolve()))')
    assert page.evaluate('wire.length') == page.evaluate('requestCount')
    assert page.get_by_role('spinbutton').count() == 0
    page.evaluate('editor.hass=hass')
    page.get_by_role('spinbutton', name='水位顯示量程上限（m）', exact=True).wait_for()
