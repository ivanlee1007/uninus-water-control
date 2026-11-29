"""Trusted keyboard visibility through the shipped parameters panel."""

import json

import pytest

from test_dashboard_browser import browser_page
from test_dashboard_editor import SETUP


@pytest.mark.parametrize('width,height', [(390, 844), (390, 600), (1100, 480)])
def test_scrolled_fields_visible_with_forward_and_backward_tab(browser_page, width, height):
    page = browser_page
    page.set_viewport_size({'width': width, 'height': height})
    page.evaluate(SETUP)
    scale = page.get_by_role('spinbutton', name='水位顯示量程上限（m）', exact=True)
    scale.fill('7.125')
    page.evaluate("""() => {
        window.panel = editor.shadowRoot.querySelector('uninus-water-dashboard-parameters') ?? editor;
        window.fieldNodes = [...panel.shadowRoot.querySelectorAll('input,select')];
    }""")

    def focused_field_visible():
        measured = page.evaluate("""() => {
            const root=panel.shadowRoot, el=root.activeElement;
            if (!el) return {field:null, top:0, bottom:0, connected:fieldNodes.every(n=>n.isConnected), retained:fieldNodes.every((n,i)=>root.querySelectorAll('input,select')[i]===n), inView:false};
            const r=el.getBoundingClientRect();
            return {field:el.dataset.field || el.tagName, top:r.top, bottom:r.bottom,
                connected:fieldNodes.every(n=>n.isConnected),
                retained:fieldNodes.every((n,i)=>root.querySelectorAll('input,select')[i]===n),
                inView: r.bottom > 0 && r.top < window.innerHeight};
        }""")
        print('KEYBOARD_FIELD', json.dumps({'width':width,'height':height,**measured}))
        assert measured['connected'] and measured['retained']
        if measured['field'] is None:
            return
        assert measured['inView'], 'focused field must stay in the viewport'

    focused_field_visible()
    for _ in range(8):
        page.keyboard.press('Shift+Tab')
        focused_field_visible()
    for _ in range(8):
        page.keyboard.press('Tab')
        focused_field_visible()
    assert scale.input_value() == '7.125'
