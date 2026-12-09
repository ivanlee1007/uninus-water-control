"""tank_order: the card renders the configured tank order; the scope editor moves tanks within zones."""

from test_dashboard_browser import browser_page  # noqa: F401 - pytest fixture

SETUP = """() => {
    window.t1 = id(1); window.t3 = id(3); window.t4 = id(4); window.t5 = id(5);
    window.z1 = id(1); window.z2 = id(2);
    // Zone 1 'Water zone': tanks 1,3,4 in creation order; zone 2: tank 5.
    // projection(2) renders 'unavailable' on purpose, so it is avoided here.
    const states = {'sensor.a1': projection(1), 'sensor.a3': projection(3),
        'sensor.a4': projection(4), 'sensor.b5': projection(5, 2)};
    window.hass2 = {...snapshot(states), user: {id: 'admin', is_admin: true},
        connected: true, connection: {connected: true}};
    window.mountCard = (extra) => {
        window.card = normalCard();
        card.setConfig({type: 'custom:uninus-water-dashboard', ...(extra ?? {})});
        card.hass = hass2;
        document.querySelector('#area').append(card);
        return card;
    };
    window.mountEditor = (extra) => {
        window.editor = card.constructor.getConfigElement();
        editor.hass = hass2;
        editor.setConfig({type: 'custom:uninus-water-dashboard', ...(extra ?? {})});
        document.querySelector('#area').append(editor);
    };
    window.tileOrder = () => [...card.shadowRoot.querySelectorAll('.tank')].map((el) => el.dataset.tankId);
    window.zoneSections = () => [...card.shadowRoot.querySelectorAll('.zone')].map((el) => el.dataset.zoneId);
    window.rowNames = () => [...editor.shadowRoot.querySelectorAll('.chk-row .tank-name')].map((el) => el.textContent);
    window.moveDisabled = (focusKey) => editor.shadowRoot.querySelector(`[data-editor-focus="${focusKey}"]`).disabled;
    window.clickMove = (focusKey) => editor.shadowRoot.querySelector(`[data-editor-focus="${focusKey}"]`).click();
    window.orderEvents = () => activity.events.filter((e) => e[0] === 'config-changed').map((e) => e[1].config);
}"""


def test_default_order_is_creation_order_without_config(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("mountCard()")
    assert page.evaluate("tileOrder()") == page.evaluate("[t1, t3, t4, t5]")
    assert page.evaluate("zoneSections()") == page.evaluate("[z1, z2]")
    assert page.evaluate("activity.routes") == []


def test_card_renders_configured_tank_order(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("mountCard({tank_order: [t4, t1, t3, t5]})")
    assert page.evaluate("tileOrder()") == page.evaluate("[t4, t1, t3, t5]")
    # Zone sections keep topology order; only the tank panels reorder.
    assert page.evaluate("zoneSections()") == page.evaluate("[z1, z2]")


def test_unlisted_and_stale_ids_fall_back_and_invalid_config_throws(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    # id(9) is stale: that tank no longer exists. Unlisted tanks keep creation order behind it.
    page.evaluate("mountCard({tank_order: [t4, id(9)]})")
    assert page.evaluate("tileOrder()") == page.evaluate("[t4, t1, t3, t5]")
    message = page.evaluate("""(() => {
        try { card.setConfig({type: 'custom:uninus-water-dashboard', tank_order: ['zz']}); return null; }
        catch (error) { return error.message; }
    })()""")
    assert message == "Invalid tank_order"


def test_hidden_tank_keeps_its_configured_slot(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("mountCard({tank_ids: [t1, t4], tank_order: [t4, t1, t3, t5]})")
    assert page.evaluate("tileOrder()") == page.evaluate("[t4, t1]")


def test_editor_move_buttons_emit_config_and_never_cross_zones(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("mountCard()")
    page.evaluate("mountEditor()")
    page.get_by_role("tab", name="顯示範圍", exact=True).click()
    assert page.evaluate("rowNames()") == ["Tank 1", "Tank 3", "Tank 4", "Tank 5"]
    # Zone edges are dead ends: the first tank cannot move up, the last tank of a zone cannot move down.
    assert page.evaluate("moveDisabled(`tank:${t1}:up`)")
    assert page.evaluate("moveDisabled(`tank:${t4}:down`)")
    assert page.evaluate("moveDisabled(`tank:${t5}:up`)")
    assert page.evaluate("moveDisabled(`tank:${t5}:down`)")
    assert not page.evaluate("moveDisabled(`tank:${t1}:down`)")
    page.evaluate("clickMove(`tank:${t1}:down`)")
    orders = page.evaluate("orderEvents()")
    assert len(orders) == 1
    assert orders[0]["tank_order"] == page.evaluate("[t3, t1, t4, t5]")
    # Ordering is display-only: it never touches the backend.
    assert page.evaluate("activity.routes") == []
    # The editor list follows its own emitted order; echoing the config reorders the card.
    assert page.evaluate("rowNames()") == ["Tank 3", "Tank 1", "Tank 4", "Tank 5"]
    page.evaluate("card.setConfig({type: 'custom:uninus-water-dashboard', tank_order: orderEvents()[0].tank_order})")
    assert page.evaluate("tileOrder()") == page.evaluate("[t3, t1, t4, t5]")


def test_reset_button_clears_the_configured_order(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("mountCard({tank_order: [t4, t1, t3, t5]})")
    page.evaluate("mountEditor({tank_order: [t4, t1, t3, t5]})")
    page.get_by_role("tab", name="顯示範圍", exact=True).click()
    reset = "editor.shadowRoot.querySelector('.order-reset')"
    assert not page.evaluate(f"{reset}.disabled")
    page.evaluate(f"{reset}.click()")
    orders = page.evaluate("orderEvents()")
    assert len(orders) == 1
    assert orders[0]["tank_order"] == []
    assert page.evaluate(f"{reset}.disabled")
    page.evaluate("card.setConfig({type: 'custom:uninus-water-dashboard', tank_order: []})")
    assert page.evaluate("tileOrder()") == page.evaluate("[t1, t3, t4, t5]")


def test_focus_returns_to_the_same_move_button_after_rebuild(browser_page):
    page = browser_page
    page.evaluate(SETUP)
    page.evaluate("mountCard()")
    page.evaluate("mountEditor()")
    page.get_by_role("tab", name="顯示範圍", exact=True).click()
    page.evaluate("editor.shadowRoot.querySelector(`[data-editor-focus=\"tank:${t3}:up\"]`).focus()")
    page.evaluate("clickMove(`tank:${t3}:down`)")
    # t3 moved down but stays inside the zone; its still-enabled up control gets refocused.
    assert page.evaluate("editor.shadowRoot.activeElement?.dataset.editorFocus ?? ''") == page.evaluate("`tank:${t3}:up`")
