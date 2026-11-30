"""Trusted keyboard visibility through the shipped scale editor."""

import json

import pytest

from test_dashboard_browser import browser_page
from test_dashboard_editor import SETUP, open_scale_editor


@pytest.mark.parametrize('width,height', [(390, 844), (390, 600), (1100, 480)])
def test_scrolled_fields_visible_with_forward_and_backward_tab(browser_page, width, height):
    page = browser_page
    page.set_viewport_size({'width': width, 'height': height})
    page.evaluate(SETUP)
    card = page.locator("uninus-water-dashboard")
    card.evaluate("el => el.remove()")
    open_scale_editor(page)
    scale = page.locator('input[data-tank-id]')
    scale.wait_for()
    scale.fill('7.125')
    panel = page.get_by_role('tabpanel', name='每桶量程')
    assert panel.count() == 1

    def focused_field_visible():
        measured = page.evaluate("""() => {
            const root = document.querySelector('uninus-water-dashboard-editor').shadowRoot;
            const el = root.activeElement;
            if (!el) return {field:null, inView:false, retained:root.querySelectorAll('input[data-tank-id]').length > 0};
            const r = el.getBoundingClientRect();
            return {field:el.dataset.tankId || el.id || el.tagName, top:r.top, bottom:r.bottom,
                    inView: r.bottom > 0 && r.top < window.innerHeight};
        }""")
        print('KEYBOARD_FIELD', json.dumps({'width': width, 'height': height, **measured}))
        assert measured['retained'] if measured.get('retained') is not None else True
        if measured['field'] is None:
            return None
        assert measured['inView'], 'focused field must stay in the viewport'
        return measured['field']

    assert focused_field_visible() == '0' * 31 + '2'
    for _ in range(8):
        page.keyboard.press('Shift+Tab')
        focused_field_visible()
    for _ in range(8):
        page.keyboard.press('Tab')
        focused_field_visible()
    assert scale.input_value() == '7.125'
