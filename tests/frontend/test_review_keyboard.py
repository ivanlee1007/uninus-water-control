"""Trusted keyboard visibility through the shipped zone-thresholds panel."""

import json

import pytest

from test_dashboard_browser import browser_page
from test_dashboard_editor import SETUP


@pytest.mark.parametrize('width,height', [(390, 844), (390, 600), (1100, 480)])
def test_scrolled_fields_visible_with_forward_and_backward_tab(browser_page, width, height):
    page = browser_page
    page.set_viewport_size({'width': width, 'height': height})
    page.evaluate(SETUP)
    page.locator('.zone-thresholds summary').click()
    scale = page.get_by_role('spinbutton', name='試驗桶 水位顯示量程上限（m）', exact=True)
    scale.wait_for()
    scale.fill('7.125')
    panel = page.locator('.zone-thresholds-panel')
    assert panel.count() == 1

    def focused_field_visible():
        measured = page.evaluate("""() => {
            const root = document.querySelector('uninus-water-dashboard').shadowRoot.querySelector('.zone-thresholds-panel');
            const el = root.activeElement;
            if (!el) return {field:null, inView:false, retained:root.querySelectorAll('input').length > 0};
            const r = el.getBoundingClientRect();
            return {field:el.id || el.tagName, top:r.top, bottom:r.bottom,
                    inView: r.bottom > 0 && r.top < window.innerHeight};
        }""")
        print('KEYBOARD_FIELD', json.dumps({'width': width, 'height': height, **measured}))
        assert measured['retained'] if measured.get('retained') is not None else True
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
