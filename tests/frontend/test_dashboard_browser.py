"""Chromium geometry and lifecycle of the shipped console with controlled HA state.

Not a native Home Assistant frontend test. Run explicitly under tests/frontend
with pytest, playwright==1.56.0 and `python -m playwright install chromium`.
Set P2_BROWSER_EXECUTABLE to use an existing Chromium-based browser instead.
"""

import json
import os
from pathlib import Path

import pytest

playwright = pytest.importorskip("playwright.sync_api")
DASHBOARD = (
    Path(__file__).resolve().parents[2]
    / "custom_components/uninus_water_control/dashboard.js"
)


@pytest.fixture
def browser_page():
    launch = {}
    if executable := os.environ.get("P2_BROWSER_EXECUTABLE"):
        launch["executable_path"] = executable
    with playwright.sync_playwright() as runtime, runtime.chromium.launch(**launch) as browser:
        page = browser.new_page(viewport={"width": 1100, "height": 760})
        page.set_default_timeout(2500)
        failures = []
        network = []
        page.on("pageerror", lambda error: failures.append(str(error)))
        page.on("request", lambda request: network.append(request.url))
        page.route("**/*", lambda route: route.abort())
        page.set_content('<style>#area { width: 300px; }</style><main id="area"></main>')
        page.evaluate("""() => {
            window.activity = {loads: 0, routes: [], events: []};
            for (const name of ['hass-more-info', 'config-changed', 'call-service']) {
                document.addEventListener(name, (e) => activity.events.push([name, e.detail]));
            }
            window.loadCardHelpers = async () => { activity.loads++; throw new Error('unexpected helper'); };
            window.id = (n) => n.toString(16).padStart(32, '0');
            window.normalCard = () => {
                const card = document.createElement('uninus-water-dashboard');
                card.preview = false;
                card.editMode = false;
                return card;
            };
            window.projection = (tank, zone = 1, index = tank - 1, zoneIndex = zone - 1) => ({
                state: tank === 2 ? 'unavailable' : String(tank * 10),
                attributes: {
                    unit_of_measurement: 'm', friendly_name: 'DO NOT USE RAW NAME',
                    uninus_water_dashboard: {
                        version: 1, zone: {id: id(zone), name: 'Water zone', index: zoneIndex},
                        tank: {id: id(tank), name: 'Tank ' + tank, index},
                    },
                },
            });
            window.snapshot = (states, language = 'en') => ({
                states, language, locale: {language},
                callService: (...args) => activity.routes.push(['service', args]),
                callWS: (...args) => activity.routes.push(['ws', args]),
                fetchWithAuth: (...args) => activity.routes.push(['fetch', args]),
            });
        }""")


        # The new module is absent at the P1 baseline: assert visible behavior instead
        # of using file absence or undefined registration as the RED assertion.
        if DASHBOARD.is_file():
            page.add_script_tag(content=DASHBOARD.read_text(encoding="utf-8"), type="module")
            page.evaluate("customElements.whenDefined('uninus-water-dashboard').then(() => undefined)")
        yield page
        assert not failures
        assert not network
        assert page.evaluate("activity.routes") == []


def set_gauge(page, group, side, value):
    """Set a threshold gauge to an on-grid value via synthetic pointer drag.

    Mirrors the native-range helper it replaces: pointerdown at the grip,
    pointermove to the value's band position, pointerup. Quantization happens
    in the card (0.05 m grid when the scale endpoint is on-grid).
    """
    page.evaluate("""([group, side, value]) => {
        const grip = card.shadowRoot.querySelector(`[data-grip="${group}:${side}"]`);
        const band = grip.closest('.gauge-wrap').querySelector('.gauge');
        const max = Number(grip.getAttribute('aria-valuemax'));
        const rect = band.getBoundingClientRect();
        const y = rect.top + rect.height / 2;
        const opts = (x) => ({bubbles: true, cancelable: true, clientX: x, clientY: y, pointerId: 7});
        const gr = grip.getBoundingClientRect();
        grip.dispatchEvent(new PointerEvent('pointerdown', opts(gr.left + gr.width / 2)));
        grip.dispatchEvent(new PointerEvent('pointermove', opts(rect.left + (value / max) * rect.width)));
        grip.dispatchEvent(new PointerEvent('pointerup', opts(rect.left + (value / max) * rect.width)));
    }""", [group, side, value])


def test_native_card_contract_and_container_geometry(browser_page):
    page = browser_page
    page.evaluate("""() => {
        window.card = normalCard();
        if (card.setConfig) card.setConfig({type: 'custom:uninus-water-dashboard'});
        window.states = Object.fromEntries([5, 2, 4, 1, 3].map(n => [`sensor.p${n}`, projection(n)]));
        card.hass = snapshot(states);
        document.querySelector('#area').append(card);
    }""")
    tiles = page.locator(".tank")
    try:
        tiles.first.wait_for()
    except playwright.TimeoutError:
        pass
    assert tiles.count() == 5, "five tank slots must be created from hass.states"
    assert page.locator(".zone-head h2").all_text_contents() == ["Water zone"]
    assert page.locator(".level").evaluate_all("els => els.map(el => el.getAttribute('aria-label'))") == [
        "Tank 1 · 10.00 m", "Tank 2 · 液位讀值不可用", "Tank 3 · 30.00 m", "Tank 4 · 40.00 m", "Tank 5 · 50.00 m"
    ]
    assert page.evaluate("""() => ({
        stub: card.constructor.getStubConfig(), grid: card.getGridOptions(),
        count: customCards.filter((item) => item.type === card.localName).length,
    })""") == {
        "stub": {"type": "custom:uninus-water-dashboard", "display_mode": "thin"},
        "grid": {"columns": "full", "rows": "auto", "min_columns": 3},
        "count": 1,
    }
    assert page.evaluate("activity.loads") == 0
    evidence = []
    evidence_dir = os.environ.get("P2_BROWSER_EVIDENCE")

    def measure(width, columns, zone_columns=1):
        page.evaluate("width => document.querySelector('#area').style.width = `${width}px`", width)
        geometry = page.evaluate("""() => {
            const zoneHosts = [...card.shadowRoot.querySelectorAll('[data-zone-id]')];
            const rect = (node) => {
                const {x, y, width, height, right} = node.getBoundingClientRect();
                return {x, y, width, height, right, overflow: node.scrollWidth - node.clientWidth};
            };
            return {viewport: innerWidth, card: rect(card), zones: zoneHosts.map(rect),
                tiles: [...zoneHosts[0].querySelectorAll('.tank')].map(rect)};
        }""")
        assert geometry["viewport"] == 1100
        assert geometry["card"]["width"] == width
        first = geometry["tiles"][0]
        assert len([t for t in geometry["tiles"] if t["y"] == first["y"]]) == columns
        assert len({z["x"] for z in geometry["zones"]}) == zone_columns
        assert all(0 < item["width"] and item["overflow"] == 0
                   for item in [geometry["card"], *geometry["zones"], *geometry["tiles"]])
        assert all(geometry["card"]["x"] <= t["x"] < t["right"] <= geometry["zones"][0]["right"]
                   for t in geometry["tiles"])
        if len(geometry["tiles"]) > columns:
            assert geometry["tiles"][columns]["x"] == first["x"]
            assert geometry["tiles"][columns]["y"] >= first["y"] + first["height"]
        evidence.append(geometry)

    for width, columns in ((300, 1), (344, 1), (512, 2), (692, 2)):
        measure(width, columns)
        if evidence_dir and width in (300, 692):
            page.locator("#area").screenshot(path=Path(evidence_dir) / f"shell-light-{width}.png")
    page.evaluate("""() => {
        card.hass = {...snapshot({...states, 'sensor.p6': projection(6, 2, 0)}), themes: {darkMode: true}};
    }""")
    page.locator(".tank").nth(5).wait_for()
    measure(690, 2)
    measure(740, 3)
    if evidence_dir:
        directory = Path(evidence_dir)
        page.locator("#area").screenshot(path=directory / "shell-dark-740.png")
        (directory / "geometry.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")


def test_overview_summarizes_per_tank_previews_without_inventing_scale_or_output(browser_page):
    page = browser_page
    page.evaluate("""() => {
        const preview = (entity_id, kind, state, tank) => ({entity_id, state,
            attributes: {uninus_water_thresholds: {version: 1, zone_id: id(1), tank_id: id(tank), kind}}});
        window.states = {
            'sensor.p1': projection(1), 'sensor.p2': projection(2), 'sensor.p3': projection(3),
            'sensor.band': preview('sensor.band', 'refill_preview', 'stop_threshold', 1),
            'binary_sensor.low': preview('binary_sensor.low', 'low_level_alarm', 'on', 1),
            'binary_sensor.unknown': preview('binary_sensor.unknown', 'low_level_alarm', 'unavailable', 2),
        };
        window.card = normalCard();
        card.setConfig(card.constructor.getStubConfig());
        card.hass = {...snapshot(states, 'zh-Hant'), user: {is_admin: true}};
        document.querySelector('#area').append(card);
    }""")
    page.locator(".tank").first.wait_for()
    assert page.get_by_role("heading", name="補水控制", exact=True).count() == 0
    assert page.get_by_text("1 區 · 3 桶 · 水位單位 m", exact=True).count() == 0
    zone_header = page.locator(".zone-head")
    assert zone_header.get_by_role("heading", name="Water zone", exact=True).is_visible()
    assert zone_header.get_by_text("3 桶 · 水位單位 m", exact=True).is_visible()
    assert page.get_by_text("UNiNUS / WATER CONTROL", exact=True).is_visible()
    assert page.get_by_text("告警中 1 桶", exact=True).is_visible()
    assert page.get_by_text("無告警輸出回報", exact=True).is_visible()
    assert page.locator("[data-low-level-active]").count() == 1
    assert page.get_by_role("meter").count() == 0
    first = page.locator(".tank").first
    first.locator(".diagnostics-toggle").click()
    assert first.get_by_role("button", name="低液位告警中", exact=True).is_visible()
    assert first.get_by_text("告警輸出：未提供", exact=True).is_visible()
    assert first.get_by_text("未設定水位量程", exact=True).is_visible()
    assert page.get_by_role("link").count() == 0
    # The live card is an edit surface only inside the collapsed expander.
    assert page.evaluate("() => [...document.querySelector('uninus-water-dashboard').shadowRoot.querySelectorAll('input,select')].every(el => el.closest('details.zone-thresholds'))")
    page.evaluate("""() => {
        states['binary_sensor.low'] = {...states['binary_sensor.low'], state: 'off'};
        card.hass = {...snapshot(states, 'en'), user: {is_admin: false}};
    }""")
    assert page.get_by_role("link").count() == 0
    assert page.evaluate("() => [...document.querySelector('uninus-water-dashboard').shadowRoot.querySelectorAll('input,select')].every(el => el.closest('details.zone-thresholds'))")
    assert page.locator("[data-low-level-active]").count() == 0
    assert first.get_by_role("button", name="低液位告警未觸發", exact=True).is_visible()


def test_reference_inventory_fits_three_tanks_per_zone_at_desktop_width(browser_page):
    page = browser_page
    page.evaluate("""() => {
        const states = Object.fromEntries(Array.from({length: 8}, (_, i) =>
            [`sensor.p${i}`, projection(i + 1, i < 4 ? 1 : 2, i % 4)]));
        window.card = normalCard();
        card.setConfig(card.constructor.getStubConfig());
        card.hass = snapshot(states);
        document.querySelector('#area').append(card);
    }""")
    page.locator(".tank").last.wait_for()
    for width, expected in ((984, 4), (1030, 4), (1060, 4), (390, 1)):
        rows = page.evaluate("""width => {
            document.querySelector('#area').style.width = `${width}px`;
            return [...card.shadowRoot.querySelectorAll('.zone')].map(zone => {
                const bounds = [...zone.querySelectorAll('.tank')].map(tank => tank.getBoundingClientRect());
                return bounds.filter(box => box.top === bounds[0].top).length;
            });
        }""", width)
        assert rows == [expected, expected], (width, rows)


def test_calibrated_level_and_threshold_summary_follow_current_projection(browser_page):
    page = browser_page
    page.evaluate("""() => {
        window.update = (reading, extras = {}) => {
            const entity = 'sensor.p1';
            const level = projection(1);
            level.state = reading;
            level.entity_id = entity;
            Object.assign(level.attributes, {unit_of_measurement: 'm', uninus_water_display: {
                version: 1, scale_max_m: 2.5, refill: [0.5, 1.5], alarm: [0.4, 5], ...extras,
            }});
            card.hass = snapshot({[entity]: level});
        };
        window.card = normalCard();
        card.setConfig(card.constructor.getStubConfig());
        update('2.5');
        document.querySelector('#area').append(card);
    }""")
    meter = page.get_by_role("meter")
    meter.wait_for()
    assert meter.get_attribute("aria-valuenow") == "2.5"
    assert meter.get_attribute("aria-valuemax") == "2.5"
    chips = page.locator(".zone-thresholds .chip")
    assert chips.filter(has_text="補水").get_by_text("0.5 – 1.5 m", exact=True).is_visible()
    assert chips.filter(has_text="低告警").get_by_text("< 0.4 m", exact=True).is_visible()
    assert chips.filter(has_text="告警延遲").count() == 0
    assert page.get_by_text("超出顯示量程", exact=True).count() == 0
    page.evaluate("update('2.51')")
    assert meter.get_attribute("aria-valuenow") == "2.5"
    assert page.get_by_text("超出顯示量程", exact=True).is_visible()
    page.evaluate("update('-0.01')")
    assert meter.get_attribute("aria-valuenow") == "0"
    page.evaluate("update('unavailable')")
    assert meter.count() == 0
    assert page.locator(".relation").get_by_text("液位讀值不可用", exact=True).is_visible()
    page.evaluate("update('1', {refill: [1.5, 0.5], version: 2})")
    assert meter.count() == 0
    assert page.locator(".zone-thresholds .chip").get_by_text("0.5 – 1.5 m", exact=True).count() == 0


@pytest.mark.parametrize("mode", ["thin", "dense"])
def test_tank_face_does_not_repeat_zone_or_output_feedback(browser_page, mode):
    page = browser_page
    page.evaluate("""mode => {
        const states = {'sensor.p1': projection(1), 'sensor.p2': projection(2)};
        window.card = normalCard();
        card.setConfig({...card.constructor.getStubConfig(), display_mode: mode});
        card.hass = snapshot(states);
        document.querySelector('#area').append(card);
    }""", mode)
    assert page.get_by_role("heading", name="Water zone", exact=True).count() == 1
    for tank in page.locator(".tank").all():
        assert tank.get_by_text("Water zone", exact=True).count() == 0
        assert tank.locator(":scope > :not(.diagnostics)").get_by_text("補水輸出：未提供", exact=True).count() == 0
        assert tank.locator(":scope > :not(.diagnostics)").get_by_text("告警輸出：未提供", exact=True).count() == 0
        assert tank.get_by_role("button", name="開始", exact=True).is_disabled()
        assert tank.get_by_role("button", name="停止", exact=True).is_disabled()
        tank.locator(".diagnostics-toggle").click()
        for label in ("補水", "告警"):
            assert tank.locator(".diagnostics").get_by_text(f"{label}輸出：未提供", exact=True).is_visible()


def test_refill_gauge_marks_exact_in_scale_bounds_without_label_overlap(browser_page):
    page = browser_page
    page.evaluate("""() => {
        window.card = normalCard();
        card.setConfig(card.constructor.getStubConfig());
        document.querySelector('#area').append(card);
        window.update = (refill, scale = 2.5, reading = '1.24') => {
            const states = {};
            for (const n of [1, 2, 3]) {
                const level = projection(n);
                level.entity_id = `sensor.p${n}`;
                level.state = reading;
                level.attributes.uninus_water_display = {version: 1, scale_max_m: scale, refill};
                states[`sensor.p${n}`] = level;
            }
            card.hass = snapshot(states);
        };
        update([1.23456789, 1.23456791]);
    }""")
    tank = page.locator(".tank").first
    for width, size in ((260, [62, 66]), (740, [70, 88]), (1020, [70, 88])):
        page.locator("#area").evaluate("(el, w) => { el.style.width = `${w}px`; }", width)
        assert page.locator("#area").bounding_box()["width"] == width
        assert tank.locator(".marker-label:visible").all_text_contents() == ["下 1.23", "上 1.23"]
        assert tank.locator(".vessel").evaluate("v => [v.offsetWidth, v.offsetHeight]") == size
        assert tank.locator(".gauge-key").count() == 0
        assert tank.evaluate("""tank => {
            const gauge = tank.querySelector('.vessel');
            const vessel = gauge.getBoundingClientRect();
            const [low, high] = [...gauge.querySelectorAll('.vessel-marker')].map(n => n.getBoundingClientRect());
            const [lowLabel, highLabel] = [...gauge.querySelectorAll('.marker-label')].map(n => n.getBoundingClientRect());
            return lowLabel.top >= highLabel.bottom && [lowLabel, highLabel].every(rect =>
                rect.top >= vessel.top && rect.bottom <= vessel.bottom &&
                Math.abs((rect.left + rect.right - vessel.left - vessel.right) / 2) <= 1) &&
                Math.abs((low.top + low.bottom) / 2 - (vessel.bottom - vessel.height * 1.23456789 / 2.5)) <= 2 &&
                Math.abs((high.top + high.bottom) / 2 - (vessel.bottom - vessel.height * 1.23456791 / 2.5)) <= 2 &&
                [...gauge.querySelectorAll('.vessel-marker')].every(n => getComputedStyle(n).borderTopStyle === 'solid') &&
                [...gauge.querySelectorAll('.marker-label')].every(n => n.scrollWidth <= n.clientWidth + 1);
        }"""), width
        water = tank.locator(".water")
        assert "linear-gradient" in water.evaluate("e => getComputedStyle(e).backgroundImage")
        assert water.locator(".ripple").evaluate("e => getComputedStyle(e).animationName") != "none"
        page.emulate_media(reduced_motion="reduce")
        assert water.locator(".ripple").evaluate("e => getComputedStyle(e).animationName") == "none"
        page.emulate_media(reduced_motion="no-preference")
        assert tank.locator(".marker-label.low").get_attribute("title") == "低補水 1.23456789 m"
        assert tank.locator(".marker-label.high").get_attribute("title") == "高補水 1.23456791 m"
        assert tank.locator(".marker-label.low").evaluate("el => getComputedStyle(el).backgroundColor") == "rgb(163, 41, 56)"
        assert tank.locator(".marker-label.high").evaluate("el => getComputedStyle(el).backgroundColor") == "rgb(8, 99, 82)"
        if evidence_dir := os.environ.get("P2_EVIDENCE_DIR"):
            directory = Path(evidence_dir)
            directory.mkdir(parents=True, exist_ok=True)
            page.locator("#area").screenshot(path=directory / f"refill-gauge-{width}.png")

    for refill, scale, reading, visible in (
        ([-0.1, 2.5], 2.5, "1.24", ["高補水 2.5 m"]),
        ([0, 2.6], 2.5, "1.24", ["低補水 0 m"]),
        ([0, 2.5], 2.5, "1.24", ["低補水 0 m", "高補水 2.5 m"]),
        ([0, 0.001], 2.5, "1.24", ["低補水 0 m", "高補水 0.001 m"]),
        ([2.499, 2.5], 2.5, "1.24", ["低補水 2.499 m", "高補水 2.5 m"]),
        ([2.6, 2.7], 2.5, "1.24", []),
        (None, 2.5, "1.24", []),
        ([0.5, 2], None, "1.24", []),
        ([0.5, 2], 2.5, "unavailable", []),
    ):
        page.evaluate("args => update(...args)", [refill, scale, reading])
        assert tank.locator(".vessel-marker:visible").count() == len(visible)
        assert tank.locator(".marker-label:visible").evaluate_all("labels => labels.map(label => label.title)") == visible
        assert tank.evaluate("""tank => {
            const vessel = tank.querySelector('.vessel').getBoundingClientRect();
            const rects = [...tank.querySelectorAll('.marker-label:not([hidden])')].map(n => n.getBoundingClientRect());
            return rects.every(rect => rect.top >= vessel.top && rect.bottom <= vessel.bottom) &&
                (rects.length < 2 || rects[0].top >= rects[1].bottom);
        }""")


@pytest.mark.parametrize("wide_font", [False, True], ids=["system-font", "wide-font"])
def test_inset_gauge_fill_ticks_and_labels_share_one_calibrated_inner_track(browser_page, wide_font):
    page = browser_page
    page.emulate_media(reduced_motion="reduce")
    page.evaluate("""() => {
        window.card = normalCard();
        card.setConfig(card.constructor.getStubConfig());
        document.querySelector('#area').append(card);
        window.publishGauge = (reading, refill, darkMode, scale) => {
            const level = projection(1);
            level.entity_id = 'sensor.p1';
            level.state = String(reading);
            level.attributes.uninus_water_display = {version: 1, scale_max_m: scale, refill};
            card.hass = {...snapshot({'sensor.p1': level}), themes: {darkMode}};
        };
    }""")
    if wide_font:
        page.evaluate("""() => {
            // Exercise wider glyph advances on Windows and Linux without network fonts.
            const style = document.createElement('style');
            style.textContent = '.marker-label { font-family: Verdana, "DejaVu Sans", sans-serif; }';
            card.shadowRoot.append(style);
        }""")
    gauge = page.get_by_role("meter")
    for width, dark_mode in ((260, False), (260, True), (984, False), (984, True)):
        page.locator("#area").evaluate("(el, w) => { el.style.width = `${w}px`; }", width)
        assert page.locator("uninus-water-dashboard").bounding_box()["width"] == width
        for reading, refill, scale, labels, titles in (
            (1.54, [0.5, 1.9], 2, ["下 0.50", "上 1.90"], ["低補水 0.5 m", "高補水 1.9 m"]),
            (0, [0, 0.001], 2, ["下 0.00", "上 0.00"], ["低補水 0 m", "高補水 0.001 m"]),
            (2, [1.999, 2], 2, ["下 2.00", "上 2.00"], ["低補水 1.999 m", "高補水 2 m"]),
            (1.54, [12345.678, 1e100], 1e100, ["下 1.2e4", "上 1.0e100"], ["低補水 12345.678 m", "高補水 1e+100 m"]),
            (1, [999.99, 1.79e308], 1.79e308, ["下 999.99", "上 1.8e308"], ["低補水 999.99 m", "高補水 1.79e+308 m"]),
        ):
            page.evaluate("args => publishGauge(...args)", [reading, refill, dark_mode, scale])
            geometry = gauge.evaluate("""(v, [reading, refill, scale]) => {
                const box = v.getBoundingClientRect();
                const top = box.top + v.clientTop, bottom = top + v.clientHeight;
                const at = (m) => bottom - m / scale * v.clientHeight;
                const water = v.querySelector('.water');
                const fill = water.getBoundingClientRect();
                const contrast = (style) => {
                    const lum = (rgb) => rgb.match(/\\d+/g).slice(0, 3).map(Number)
                        .map(n => n / 255).map(n => n <= .04045 ? n / 12.92 : ((n + .055) / 1.055) ** 2.4)
                        .reduce((sum, n, i) => sum + n * [.2126, .7152, .0722][i], 0);
                    const pair = [lum(style.color), lum(style.backgroundColor)].sort((a, b) => b - a);
                    return (pair[0] + .05) / (pair[1] + .05);
                };
                const badges = [...v.querySelectorAll('.marker-label')];
                const rects = badges.map(n => n.getBoundingClientRect());
                const badgeText = badges.map((n) => {
                    const range = document.createRange();
                    range.selectNodeContents(n);
                    return range.getBoundingClientRect();
                });
                return {
                    fillError: Math.abs(fill.top - at(reading)), bottomError: Math.abs(fill.bottom - bottom),
                    tickErrors: [...v.querySelectorAll('.vessel-marker')].map((n, i) => {
                        const r = n.getBoundingClientRect();
                        return Math.abs((r.top + r.bottom) / 2 - at(refill[i]));
                    }),
                    labelsFit: rects.every((r, i) => r.top >= top && r.bottom <= bottom &&
                        r.left >= box.left + v.clientLeft && r.right <= box.left + v.clientLeft + v.clientWidth &&
                        badges[i].scrollWidth === badges[i].clientWidth &&
                        Math.abs((r.left + r.right - box.left - box.right) / 2) <= .1),
                    textFits: badgeText.every((text, i) => text.width > 0 &&
                        text.left >= rects[i].left && text.right <= rects[i].right),
                    labelGap: rects[0].top - rects[1].bottom,
                    contrast: badges.map(n => contrast(getComputedStyle(n))),
                    ripple: getComputedStyle(water.querySelector('.ripple')).animationName,
                    duration: getComputedStyle(water).transitionDuration,
                    vessel: { rect: box.toJSON(), clientWidth: v.clientWidth, scrollWidth: v.scrollWidth },
                    description: v.getAttribute('aria-description'),
                    badges: badges.map((n, i) => ({
                        text: n.textContent, title: n.title, hidden: n.hidden, ariaHidden: n.getAttribute('aria-hidden'),
                        rect: rects[i].toJSON(), textRect: badgeText[i].toJSON(),
                        scrollWidth: n.scrollWidth, clientWidth: n.clientWidth, font: getComputedStyle(n).fontFamily,
                    })),
                };
            }""", [reading, refill, scale])
            assert geometry["fillError"] <= 0.05 and geometry["bottomError"] <= 0.05, geometry
            assert max(geometry["tickErrors"]) <= 1.05, geometry
            assert geometry["labelsFit"] and geometry["labelGap"] >= 2, (
                f"{width=}, {dark_mode=}, {refill=}: {json.dumps(geometry, ensure_ascii=False)}"
            )
            assert geometry["textFits"], geometry
            assert [badge["text"] for badge in geometry["badges"]] == labels
            assert [badge["title"] for badge in geometry["badges"]] == titles
            assert all(not badge["hidden"] and badge["ariaHidden"] == "true" for badge in geometry["badges"])
            assert geometry["description"] == "，".join(titles)
            assert min(geometry["contrast"]) >= 4.5, geometry
            assert (geometry["ripple"], geometry["duration"]) == ("none", "0s"), geometry


def test_refill_marker_display_switches_are_independent_card_booleans(browser_page):
    page = browser_page
    page.evaluate("""() => {
        window.card = normalCard();
        window.config = {type: 'custom:uninus-water-dashboard', grid_options: {columns: 6}};
        const level = projection(1);
        level.entity_id = 'sensor.p1';
        level.state = '1';
        level.attributes.uninus_water_display = {version: 1, scale_max_m: 2.5, refill: [0.5, 2]};
        const hass = snapshot({'sensor.p1': level});
        card.setConfig(config);
        card.hass = hass;
        window.editor = card.constructor.getConfigElement();
        editor.setConfig(config);
        editor.hass = hass;
        editor.addEventListener('config-changed', e => card.setConfig(e.detail.config));
        document.querySelector('#area').append(card, editor);
    }""")
    switches = [page.get_by_role("switch", name=f"顯示補水{kind}門檻", exact=True) for kind in ("低", "高")]
    assert all(control.is_checked() for control in switches)
    markers = page.locator(".marker-label:visible")
    marker_titles = lambda: markers.evaluate_all("labels => labels.map(label => label.title)")
    assert marker_titles() == ["低補水 0.5 m", "高補水 2 m"]
    for index, checked, expected in (
        (0, False, ["高補水 2 m"]), (1, False, []), (0, True, ["低補水 0.5 m"]),
    ):
        switches[index].click()
        assert switches[index].is_checked() is checked
        assert marker_titles() == expected
    configs = page.evaluate("activity.events.filter(([name]) => name === 'config-changed').map(([, data]) => data.config)")
    assert len(configs) == 3
    assert [(cfg.get("show_refill_low_marker"), cfg.get("show_refill_high_marker")) for cfg in configs] == [
        (False, None), (False, False), (True, False),
    ]
    assert all(isinstance(value, bool) for cfg in configs for key, value in cfg.items() if key.startswith("show_refill_"))
    assert all(cfg["grid_options"] == {"columns": 6} for cfg in configs)
    for key in ("show_refill_low_marker", "show_refill_high_marker"):
        with pytest.raises(playwright.Error, match=f"Invalid {key}"):
            page.evaluate("key => card.setConfig({...config, [key]: 'false'})", key)


@pytest.mark.parametrize("key,label,initial", [
    ("show_details", "顯示詳細狀態", True),
    ("show_refill_low_marker", "顯示補水低門檻", None),
    ("show_refill_high_marker", "顯示補水高門檻", None),
])
def test_native_style_switch_keeps_its_input_and_notifies_host_once(browser_page, key, label, initial):
    page = browser_page
    page.evaluate("""([key, initial]) => {
        // HA 20261028.4's Web Awesome base creates the focus target asynchronously
        // and emits composed change from the switch host after updateComplete.
        customElements.define('ha-switch', class extends HTMLElement {
            checked = false;
            constructor() { super(); this.attachShadow({mode:'open'}); }
            connectedCallback() {
                queueMicrotask(() => {
                    const input = document.createElement('input');
                    input.type = 'checkbox';
                    input.checked = this.checked;
                    input.setAttribute('role', 'switch');
                    input.setAttribute('aria-label', this.getAttribute('aria-label'));
                    input.addEventListener('click', () => {
                        this.checked = input.checked;
                        queueMicrotask(() => this.dispatchEvent(new Event('change', {bubbles:true, composed:true})));
                    });
                    this.shadowRoot.append(input);
                });
            }
            focus(options) { this.shadowRoot.querySelector('input').focus(options); }
        });
        const config = {type:'custom:uninus-water-dashboard'};
        if (initial !== null) config[key] = initial;
        window.editor = customElements.get('uninus-water-dashboard').getConfigElement();
        editor.setConfig(config);
        editor.addEventListener('config-changed', e => editor.setConfig(e.detail.config));
        document.querySelector('#area').append(editor);
    }""", [key, initial])
    switch = page.get_by_role("switch", name=label, exact=True)
    assert switch.is_checked()
    switch.evaluate("input => { window.originalInput = input; }")
    playwright.expect(switch).to_be_visible()
    for checked in (False, True):
        switch.press("Space")
        playwright.expect(switch).to_be_checked(checked=checked)
        assert switch.evaluate("input => input === originalInput && input.getRootNode().activeElement === input")
        assert page.evaluate("activity.events.filter(e=>e[0]==='config-changed').at(-1)?.[1].config") [key] is checked
    switch.evaluate("input => input.getRootNode().host.dispatchEvent(new Event('change'))")
    assert page.evaluate("activity.events.filter(e=>e[0]==='config-changed').length") == 2


def test_tank_readout_uses_a_vessel_without_claiming_a_measured_scale(browser_page):
    page = browser_page
    page.evaluate("""() => {
        window.card = normalCard();
        card.setConfig(card.constructor.getStubConfig());
        card.hass = snapshot({'sensor.p1': projection(1)});
        document.querySelector('#area').append(card);
    }""")
    readout = page.get_by_role("button", name="Tank 1 · 10.00 m", exact=True)
    readout.wait_for()
    page.locator(".tank .diagnostics-toggle").click()
    assert page.get_by_text("未設定水位量程", exact=True).is_visible()
    assert page.get_by_role("meter").count() == 0
    readout.click()
    assert page.evaluate("activity.events") == [["hass-more-info", {"entityId": "sensor.p1"}]]


def test_threshold_previews_are_tank_scoped_read_only_and_fail_closed(browser_page):
    page = browser_page
    page.evaluate("""() => {
        window.card = normalCard();
        card.setConfig(card.constructor.getStubConfig());
        window.preview = (entity, kind, state, zone = 1, tank = 1, extra = {}) => ({
            entity_id: entity, state, attributes: {uninus_water_thresholds: {
                version: 1, zone_id: id(zone), tank_id: id(tank), kind, ...extra,
            }},
        });
        window.states = {
            'sensor.p1': projection(1), 'sensor.p2': projection(2, 2, 0),
            'sensor.renamed_one': preview('sensor.renamed_one', 'refill_preview', 'refill_threshold'),
            'binary_sensor.renamed_two': preview('binary_sensor.renamed_two', 'low_level_alarm', 'off'),
            'sensor.wrong_zone': preview('sensor.wrong_zone', 'refill_preview', 'stop_threshold', 2),
            'binary_sensor.extra_key': preview('binary_sensor.extra_key', 'low_level_alarm', 'on', 2, 2, {output: 'switch.x'}),
        };
        card.hass = snapshot(states);
        document.querySelector('#area').append(card);
    }""")
    page.locator(".tank").first.wait_for()
    first = page.locator('[data-tank-id="00000000000000000000000000000001"]')
    second = page.locator('[data-tank-id="00000000000000000000000000000002"]')
    refill = first.locator('[data-preview-kind="refill_preview"]')
    alarm = first.locator('[data-preview-kind="low_level_alarm"]')
    assert first.locator("[data-preview-kind]").count() == 2
    assert second.locator("[data-preview-kind]").count() == 0
    first.locator(".diagnostics-toggle").click()
    assert refill.inner_text() == "↓ 達補水低門檻"
    assert alarm.inner_text() == "低液位告警未觸發"
    page.keyboard.press("Tab")
    old = refill.element_handle()
    refill.focus()
    page.evaluate("""() => {
        window.previewBlurs = 0;
        card.shadowRoot.activeElement.addEventListener('blur', () => previewBlurs++);
        states['sensor.renamed_one'] = {...states['sensor.renamed_one'], state: 'stop_threshold'};
        states['binary_sensor.renamed_two'] = {...states['binary_sensor.renamed_two'], state: 'unavailable'};
        card.hass = snapshot({...states});
    }""")
    assert refill.evaluate("(el, old) => el === old && el.getRootNode().activeElement === el", old)
    assert page.evaluate("previewBlurs") == 0
    assert refill.inner_text() == "↑ 達補水高門檻"
    assert alarm.inner_text() == "低液位告警預覽無法取得"
    refill.click()
    alarm.click()
    assert page.evaluate("activity.events") == [
        ["hass-more-info", {"entityId": "sensor.renamed_one"}],
        ["hass-more-info", {"entityId": "binary_sensor.renamed_two"}],
    ]
    # The valid refill claimant must not win over even a malformed duplicate.
    # Other rejected wire frames must not attach to the other tank.
    page.evaluate("""() => {
        card.hass = snapshot({...states,
            'switch.lookalike': preview('switch.lookalike', 'refill_preview', 'refill_threshold'),
            'sensor.bad_version': preview('sensor.bad_version', 'refill_preview', 'refill_threshold', 2, 2, {version: 2}),
            'binary_sensor.bad_state': preview('binary_sensor.bad_state', 'low_level_alarm', 'unknown', 2, 2),
        });
    }""")
    assert refill.count() == 0
    assert alarm.count() == 1
    assert second.locator("[data-preview-kind]").count() == 0
    page.evaluate("""() => {
        const withoutExtra = {...states};
        delete withoutExtra['binary_sensor.extra_key'];
        card.hass = snapshot({...withoutExtra,
            'sensor.bad_version': preview('sensor.bad_version', 'refill_preview', 'refill_threshold', 2, 2, {version: 2}),
            'binary_sensor.mismatched_key': preview('binary_sensor.different_entity_id', 'low_level_alarm', 'on', 2, 2),
        }, 'zh-TW');
    }""")
    assert refill.inner_text() == "↑ 達補水高門檻"
    assert alarm.inner_text() == "低液位告警預覽無法取得"
    assert second.locator("[data-preview-kind]").count() == 0


def test_live_inventory_keeps_native_nodes_and_keyboard_focus(browser_page):
    page = browser_page
    page.evaluate("""() => {
        window.card = normalCard();
        window.states = {'sensor.p1': projection(1), 'sensor.p2': projection(2),
            'sensor.p3': projection(3, 2, 0)};
        document.querySelector('#area').append(card);
        card.hass = snapshot(states);
        card.setConfig({type: 'custom:uninus-water-dashboard'});
    }""")
    page.locator(".level").first.focus()
    page.evaluate("""() => {
        window.level = card.shadowRoot.querySelector('.level');
        window.zone = card.shadowRoot.querySelector('[data-zone-id]');
        window.heading = zone.querySelector('.zone-head h2');
        window.blurCount = 0;
        level.addEventListener('blur', () => blurCount++);
    }""")
    assert page.evaluate("card.shadowRoot.activeElement === level")
    page.evaluate("""() => {
        states = {...states, 'sensor.p1': {...states['sensor.p1'], state: '59'}};
        card.hass = snapshot(states);
        card.setConfig({...card.constructor.getStubConfig(), grid_options: {columns: 'full'}});
    }""")
    page.get_by_role("button", name="Tank 1 · 59.00 m").wait_for()
    assert page.evaluate("card.shadowRoot.querySelector('.level') === level && activity.loads === 0")
    page.evaluate("""() => {
        const next = structuredClone(states);
        for (const key of ['sensor.p1', 'sensor.p2']) {
            next[key].attributes.uninus_water_dashboard.zone.name = '<b>同名</b>';
            next[key].attributes.uninus_water_dashboard.zone.index = 1;
        }
        next['sensor.p1'].attributes.uninus_water_dashboard.tank.name = '<img src=/bad> 水桶';
        next['sensor.p1'].attributes.uninus_water_dashboard.tank.index = 2;
        next['sensor.p3'].attributes.uninus_water_dashboard.zone.index = 0;
        delete next['sensor.p2'];
        next['sensor.p4'] = projection(4, 1, 0, 1);
        next['sensor.p4'].attributes.uninus_water_dashboard.zone.name = '<b>同名</b>';
        window.latest = snapshot(next);
        card.hass = latest;
    }""")
    page.get_by_role("button", name="<img src=/bad> 水桶 · 59.00 m").wait_for()
    assert page.locator(".zone-head h2").all_text_contents() == ["Water zone", "<b>同名</b>"]
    assert page.locator(".level").evaluate_all("els => els.map(el => el.getAttribute('aria-label'))") == [
        "Tank 3 · 30.00 m", "Tank 4 · 40.00 m", "<img src=/bad> 水桶 · 59.00 m"
    ]
    assert page.evaluate("""() =>
        card.shadowRoot.querySelectorAll('[data-zone-id]')[1] === zone &&
        zone.querySelector('.zone-head h2') === heading &&
        zone.querySelectorAll('.level')[1] === level &&
        card.shadowRoot.activeElement === level && blurCount === 0
    """)
    page.keyboard.press("Enter")
    page.locator(f'[data-zone-id="{1:032x}"] .level').nth(1).click()
    assert page.evaluate("activity.events") == [
        ["hass-more-info", {"entityId": "sensor.p1"}],
        ["hass-more-info", {"entityId": "sensor.p1"}],
    ]
    assert page.locator("img").count() == 0


def test_multiple_zone_entries_with_equal_zone_indices_all_render(browser_page):
    """Every zone entry carries zone index 0 — cross-zone index collisions are
    legitimate (the zone id is the identity), and all zones must render.

    Regression for the multi-entry dashboard blank-out: the legacy-era
    "duplicate zone slot" exclusion treated the shared index 0 as a collision
    and dropped every zone, so the card showed 沒有可顯示的水桶 while the
    backend had live zone-entry tanks.
    """
    page = browser_page
    page.evaluate("""() => {
        window.card = normalCard();
        if (card.setConfig) card.setConfig({type: 'custom:uninus-water-dashboard'});
        const meta = (zoneId, tankId, zoneName, tankName, value) => ({
            state: value,
            attributes: {
                unit_of_measurement: 'm', friendly_name: 'DO NOT USE RAW NAME',
                uninus_water_dashboard: {
                    version: 1,
                    zone: {id: zoneId, name: zoneName, index: 0},
                    tank: {id: tankId, name: tankName, index: 0},
                },
            },
        });
        window.states = {
            'sensor.dong_1tong_dong_1tong_water_level': meta(
                '01M9FA9XFEPRBG9XVJ8KV62GHP', '01M9FDGZ4ZTJWN6WXSVC4NW45T',
                '東區補水/告警', '東1桶', '1.4'),
            'sensor.xi_1tong_xi_1tong_water_level': meta(
                '01M9FAAQMBG5SHXNNQT2WWGZJZ', '01M9FDJ6WHXW6QSM71SPZ28BQE',
                '西區補水/告警', '西1桶', '1.8'),
        };
        card.hass = snapshot(states);
        document.querySelector('#area').append(card);
    }""")
    page.get_by_role("button", name="東1桶 · 1.40 m").wait_for()
    assert page.locator(".zone-head h2").all_text_contents() == ["東區補水/告警", "西區補水/告警"]
    assert page.locator(".level").count() == 2
    assert page.evaluate("card.shadowRoot.querySelector('.notice').hidden") is True


def test_disconnected_card_reads_latest_snapshot_without_ha_helpers(browser_page):
    page = browser_page
    page.evaluate("""() => {
        window.card = normalCard();
        card.setConfig(card.constructor.getStubConfig());
        document.querySelector('#area').append(card);
    }""")
    assert page.get_by_role("status").inner_text() == "正在載入總覽卡片…"
    page.evaluate("() => { card.hass = snapshot({}, 'zh-TW'); }")
    assert page.get_by_role("status").inner_text() == "沒有可顯示的水桶。"
    page.evaluate("""() => {
        card.remove();
        card.hass = snapshot({'sensor.p2': projection(2)});
        document.querySelector('#area').append(card);
        card.hass = snapshot({'sensor.p3': projection(3)});
    }""")
    page.get_by_role("button", name="Tank 3 · 30.00 m").wait_for()
    assert page.locator(".tank").count() == 1
    assert page.evaluate("activity.loads") == 0
    assert page.get_by_text("正在載入總覽卡片…", exact=True).count() == 0
    page.evaluate("() => { card.hass = snapshot({}); }")
    assert page.get_by_role("status").inner_text() == "沒有可顯示的水桶。"
    assert page.locator(".tank").count() == 0


def test_duplicate_labels_keep_distinct_tiles_through_resize_and_availability(browser_page):
    page = browser_page
    page.evaluate("""() => {
        window.states = {'sensor.p1': projection(1), 'sensor.p2': projection(2),
                         'sensor.p3': projection(3, 2, 0)};
        for (const state of Object.values(states)) {
            state.attributes.uninus_water_dashboard.tank.name = 'Same tank';
        }
        window.card = normalCard();
        card.setConfig(card.constructor.getStubConfig());
        card.hass = snapshot(states);
        document.querySelector('#area').append(card);
    }""")
    page.get_by_role("button", name="Same tank · 液位讀值不可用").wait_for()
    assert page.locator(".zone-head h2").all_text_contents() == ["Water zone", "Water zone"]
    page.locator(".tank .level").first.focus()
    page.keyboard.press("Tab")
    page.keyboard.press("Tab")
    page.evaluate("""() => {
        window.retained = [...card.shadowRoot.querySelectorAll('.level')];
        window.middleButton = retained[1];
        window.blurs = 0;
        middleButton.addEventListener('blur', () => blurs++);
    }""")
    assert page.evaluate("card.shadowRoot.activeElement === middleButton")
    page.evaluate("""() => {
        document.querySelector('#area').style.width = '620px';
        const next = {...states, 'sensor.renamed': {...states['sensor.p2'], state: '24'}};
        delete next['sensor.p2'];
        card.hass = snapshot(next);
    }""")
    assert page.locator(".level").evaluate_all("els => els.map(el => el.getAttribute('aria-label'))") == [
        "Same tank · 10.00 m", "Same tank · 24.00 m", "Same tank · 30.00 m"
    ]
    assert page.evaluate("""() => {
        const zones = [...card.shadowRoot.querySelectorAll('[data-zone-id]')];
        return innerWidth === 1100 && zones[0].offsetTop < zones[1].offsetTop &&
            [...card.shadowRoot.querySelectorAll('.level')].every((tile, i) => tile === retained[i]) &&
            card.shadowRoot.activeElement === middleButton && blurs === 0;
    }""")
    page.keyboard.press("Enter")
    assert page.evaluate("activity.events") == [["hass-more-info", {"entityId": "sensor.renamed"}]]


def test_malformed_or_conflicting_projections_cannot_create_tiles(browser_page):
    page = browser_page
    page.evaluate("""() => {
        const states = {};
        const add = (key, tank, zone, tankIndex, zoneIndex, edit = () => {}) => {
            const state = projection(tank, zone, tankIndex, zoneIndex);
            edit(state.attributes.uninus_water_dashboard);
            states[key] = state;
        };
        add('sensor.good', 1, 1, 7, 4);
        add('sensor.wrong_version', 2, 1, 8, 4, (m) => { m.version = '1'; });
        add('sensor.wrong_uuid', 3, 1, 9, 4, (m) => { m.tank.id = '0'.repeat(31) + 'A'; });
        add('sensor.wrong_index', 4, 1, 10, 4, (m) => { m.tank.index = -1; });
        add('sensor.wrong_name', 5, 1, 11, 4, (m) => { m.zone.name = []; });
        add('switch.not_a_level', 6, 1, 12, 4);
        add('sensor.malformed_key!', 7, 1, 13, 4);
        add('sensor.zone_conflict_first', 8, 2, 0, 5);
        add('sensor.zone_conflict_second', 9, 2, 1, 5, (m) => { m.zone.name = 'conflict'; });
        add('sensor.duplicate_id_first', 10, 3, 0, 6);
        add('sensor.duplicate_id_second', 10, 4, 0, 7);
        add('sensor.duplicate_slot_first', 11, 5, 0, 8);
        add('sensor.duplicate_slot_second', 12, 5, 0, 8);
        // Equal zone indices across DIFFERENT zone ids are legitimate — every
        // zone entry carries index 0 — and those zones render; see
        // test_multiple_zone_entries_with_equal_zone_indices_all_render.
        states['sensor.friendly_only'] = {state: '25', attributes: {friendly_name: 'Water zone Tank 1'}};
        window.card = normalCard();
        card.setConfig(card.constructor.getStubConfig());
        card.hass = snapshot(states);
        document.querySelector('#area').append(card);
    }""")
    page.get_by_role("button", name="Tank 1 · 10.00 m", exact=True).wait_for()
    assert page.locator(".zone-head h2").all_text_contents() == ["Water zone"]
    assert page.locator(".level").evaluate_all("els => els.map(el => el.getAttribute('aria-label'))") == ["Tank 1 · 10.00 m"]
    page.locator(".level").click()
    assert page.evaluate("activity.events") == [["hass-more-info", {"entityId": "sensor.good"}]]


@pytest.mark.parametrize("refill_seconds", (60, 1800))
def test_manual_controls_start_directly_keep_stop_and_refuse_stale_bindings(browser_page, refill_seconds):
    page = browser_page
    page.evaluate("""(refillSeconds) => {
        window.manual = (role, action, overrides = {}) => {
            const entity_id = `${action === 'status' ? 'sensor' : 'button'}.${role}_${action}`;
            return {entity_id, state: action === 'status' ? overrides.phase ?? 'idle' : 'unknown',
                attributes: {uninus_water_manual: {version: 1, tank_id: id(1), role, action,
                    ...(action === 'status' ? {phase: 'idle', requested: 'off', actual: 'off',
                        pending_on: false, pending_off: false, fault: null,
                        max_runtime_seconds: role === 'refill' ? refillSeconds : 60,
                        can_start: true} : {}), ...overrides}}};
        };
        window.states = {'sensor.p1': projection(1), 'sensor.p2': projection(2)};
        for (const role of ['refill', 'alarm']) {
            for (const action of ['status', 'start', 'stop', 'reset']) {
                const state = manual(role, action);
                states[state.entity_id] = state;
            }
        }
        window.calls = [];
        window.service = (...args) => {
            calls.push(args);
            return new Promise((resolve, reject) => calls[calls.length - 1].settle = {resolve, reject});
        };
        window.push = (language = 'en') => {
            card.hass = {...snapshot({...states}, language), connected: true, callService: service};
        };
        window.card = normalCard();
        card.setConfig(card.constructor.getStubConfig());
        push();
        document.querySelector('#area').append(card);
    }""", refill_seconds)
    tank = page.locator(f'[data-tank-id="{1:032x}"]')
    refill = tank.locator('[data-manual-role="refill"]')
    alarm = tank.locator('[data-manual-role="alarm"]')
    start = refill.locator('[data-action="start"]')
    stop = refill.locator('[data-action="stop"]')
    reset = tank.locator('[data-control-details="refill"] [data-action="reset"]')
    dialog = page.get_by_role("dialog")
    assert refill.get_by_role("button").count() == 2
    assert reset.is_hidden()
    details = tank.locator(".diagnostics")
    tank.locator(".diagnostics-toggle").click()
    refill_details = details.locator('[data-control-details="refill"]')
    assert refill_details.get_by_text(f"運轉上限：{refill_seconds} 秒", exact=True).is_visible()
    assert details.get_by_text("要求：關", exact=True).count() == 2
    assert page.locator(f'[data-tank-id="{2:032x}"]').get_by_role("button", name="開始", exact=True).is_disabled()
    start.click()
    assert not dialog.is_visible()
    assert page.evaluate("calls") == [["button", "press", {}, {"entity_id": "button.refill_start"}]]
    assert tank.get_by_text("補水輸出：關", exact=True).is_visible()
    assert start.is_disabled()
    page.evaluate("""() => {
        states['button.renamed_refill_start'] = {...states['button.refill_start'], entity_id: 'button.renamed_refill_start'};
        delete states['button.refill_start'];
        push();
    }""")
    assert start.is_disabled(), "renaming an entity cannot retire its unresolved logical Start"
    assert stop.is_enabled()
    before = stop.bounding_box()
    original_stop = stop.element_handle()
    stop.focus()
    page.evaluate("""() => {
        states['sensor.refill_status'] = manual('refill', 'status', {
            phase: 'starting', requested: 'on', pending_on: true, can_start: false});
        push();
    }""")
    assert stop.evaluate("b => b === b.getRootNode().activeElement")
    assert stop.evaluate("(node, old) => node === old", original_stop)
    assert stop.bounding_box() == before
    assert tank.get_by_text("啟動中", exact=True).is_visible()
    assert refill.get_by_text("待處理：開", exact=True).is_visible()
    assert details.get_by_text("要求：開", exact=True).is_visible()
    assert not dialog.is_visible()
    stop.click()
    assert page.evaluate("calls[1]") == ["button", "press", {}, {"entity_id": "button.refill_stop"}]
    assert stop.is_disabled()
    page.evaluate("""() => {
        states['sensor.refill_status'] = manual('refill', 'status', {
            phase: 'fault', fault: 'on_unconfirmed', can_start: false});
        calls[0].settle.reject(new Error('raw private error'));
        calls[1].settle.resolve();
        push();
    }""")
    assert not page.get_by_text("raw private error", exact=False).count()
    assert tank.locator('.manual-status-row').filter(has_text='狀態：故障').get_by_role('button', name='解除故障鎖定', exact=True).is_enabled()
    assert reset.evaluate("el => el.previousElementSibling.textContent === '狀態：故障'")
    reset.focus()
    reset.click()
    assert page.evaluate("calls[2]") == ["button", "press", {}, {"entity_id": "button.refill_reset"}]
    assert stop.evaluate("b => b === b.getRootNode().activeElement")
    assert tank.get_by_text("補水輸出：關", exact=True).is_visible()
    page.evaluate("""() => {
        calls[2].settle.resolve();
        states['sensor.refill_status'] = manual('refill', 'status', {
            phase: 'fault', fault: 'restart_required', can_start: false});
        push('zh-Hant');
    }""")
    assert refill.get_by_text("請重新啟動 Home Assistant", exact=False).is_visible()
    assert tank.get_by_role("button", name="解除故障鎖定", exact=True).is_disabled()
    assert start.is_disabled()
    assert refill.get_by_role("button", name="停止", exact=True).is_enabled()
    alarm_details = details.locator('[data-control-details="alarm"]')
    assert alarm_details.get_by_text("運轉上限：60 秒", exact=True).is_visible()
    page.evaluate("""() => {
        states['sensor.alarm_status'] = manual('alarm', 'status', {max_runtime_seconds: 301});
        push();
    }""")
    assert alarm_details.get_by_text("運轉上限：未知", exact=True).is_visible()
    assert details.get_by_text("運轉上限：301 秒", exact=True).count() == 0
    page.evaluate("""() => {
        states['sensor.alarm_status'] = {...states['sensor.alarm_status'], state: 'unavailable'};
        push();
    }""")
    assert tank.get_by_text("告警輸出：未知", exact=True).is_visible()
    assert page.evaluate("calls.length") == 3


def test_alarm_fault_reset_is_scoped_to_the_expanded_alarm_row(browser_page):
    page = browser_page
    page.evaluate("""() => {
        window.wire = (tank, action, phase = 'fault', overrides = {}, role = 'alarm') => {
            const state = action === 'status' ? phase : 'unknown';
            const entity_id = `${action === 'status' ? 'sensor' : 'button'}.probe_${tank}_${role}_${action}`;
            return {entity_id, state, attributes: {uninus_water_manual: {version: 1, tank_id: id(tank), role, action,
                ...(action === 'status' ? {phase, requested: 'off', actual: 'off', pending_on: false,
                    pending_off: false, fault: phase === 'fault' ? 'on_unconfirmed' : null,
                    max_runtime_seconds: 60, can_start: false} : {}), ...overrides}}};
        };
        window.states = {'sensor.p1': projection(1), 'sensor.p2': projection(2)};
        window.put = (entity) => { states[entity.entity_id] = entity; };
        for (const tank of [1, 2]) {
            put(wire(tank, 'status', tank === 1 ? 'fault' : 'idle'));
            for (const action of ['start', 'stop', 'reset']) put(wire(tank, action));
        }
        put(wire(1, 'reset', 'fault', {}, 'refill'));
        window.calls = [];
        const service = (...args) => {
            calls.push(args);
            return new Promise((resolve, reject) => { window.settle = {resolve, reject}; });
        };
        window.push = (extra = {}) => { card.hass = {...snapshot({...states}), connected: true,
            callService: service, user: {id: 'member', is_active: true, is_admin: false}, ...extra}; };
        window.card = normalCard();
        card.setConfig(card.constructor.getStubConfig());
        push();
        document.querySelector('#area').append(card);
    }""")
    first, second = (page.locator(f'.tank[data-tank-id="{n:032x}"]') for n in (1, 2))
    alarm = first.locator('[data-control-details="alarm"]')
    row = alarm.locator('.manual-status-row')
    reset = row.get_by_role('button', name='清除警報故障', exact=True)
    assert not reset.is_visible()
    first.locator('.diagnostics-toggle').click()
    second.locator('.diagnostics-toggle').click()
    assert row.get_by_text('狀態：故障', exact=True).is_visible()
    assert reset.is_visible(), 'alarm fault must offer its own reset beside the fault status'
    assert page.locator('.global-pill').inner_text() == '故障鎖定 1 桶'
    assert reset.is_enabled()
    assert reset.evaluate("el => el.previousElementSibling.textContent === '狀態：故障'")
    assert page.get_by_role('button', name='清除警報故障', exact=True).count() == 1
    assert alarm.get_by_role('button').count() == 1
    assert first.locator('[data-manual-role="alarm"]').get_by_role('button').count() == 0

    # The ordinary compact row stays inline; narrow layout wraps without overflow.
    for width, wrap in ((300, False), (190, True)):
        page.evaluate("width => { document.querySelector('#area').style.width = `${width}px`; }", width)
        assert reset.evaluate("""(el, wrap) => {
            const status = el.previousElementSibling.getBoundingClientRect(), button = el.getBoundingClientRect();
            const row = el.parentElement.getBoundingClientRect();
            return button.left >= row.left && button.right <= row.right &&
                (wrap ? button.top >= status.bottom : button.left >= status.right && button.top < status.bottom);
        }""", wrap)
    page.evaluate("() => { document.querySelector('#area').style.width = '300px'; }")

    page.evaluate("() => { put(wire(1, 'status', 'fault', {pending_off:true})); push(); }")
    assert reset.is_disabled()
    page.evaluate("() => { put(wire(1, 'status', 'fault', {actual:'unknown'})); push(); }")
    assert reset.is_disabled()
    page.evaluate("() => { put(wire(1, 'status')); card.preview = true; }")
    assert reset.is_disabled()
    reset.dispatch_event('click')
    page.evaluate("() => { card.preview = false; push({connected:false}); }")
    assert reset.is_disabled()
    page.evaluate("() => { push({user:{id:'member', is_active:false}}); }")
    assert reset.is_disabled()
    page.evaluate("() => { push(); }")
    assert reset.is_enabled()
    first.locator('.diagnostics-toggle').click()
    row.locator('[data-action="reset"]').dispatch_event('click')
    assert page.evaluate('calls') == []
    first.locator('.diagnostics-toggle').click()

    reset.click()
    assert page.evaluate('calls') == [['button', 'press', {}, {'entity_id': 'button.probe_1_alarm_reset'}]]
    assert reset.is_disabled()
    assert alarm.get_by_role('status').inner_text() == '正在送出警報故障清除請求…'
    reset.dispatch_event('click')
    assert page.evaluate('calls.length') == 1
    page.evaluate("() => { settle.reject(new Error('private failure')); }")
    playwright.expect(alarm.get_by_role('status')).to_have_text('未確認警報故障已清除。')
    assert page.get_by_text('private failure').count() == 0
    assert row.get_by_text('狀態：故障', exact=True).is_visible()

    reset.click()
    page.evaluate("""() => {
        put({...wire(1, 'reset'), entity_id:'button.renamed_alarm_reset'});
        delete states['button.probe_1_alarm_reset'];
        push();
    }""")
    assert reset.is_disabled(), 'a renamed target must retain its logical pending lock'
    page.evaluate("() => { settle.reject(new Error('retired target')); }")
    playwright.expect(reset).to_be_enabled()
    assert not alarm.get_by_text('未確認警報故障已清除。').is_visible()
    page.evaluate("() => { put(wire(1, 'reset')); push(); }")
    assert not reset.is_visible(), 'duplicate alarm bindings must fail closed'
    page.evaluate("() => { delete states['button.probe_1_alarm_reset']; push(); }")
    reset.click()
    assert page.evaluate('calls.at(-1)') == ['button', 'press', {}, {'entity_id': 'button.renamed_alarm_reset'}]
    page.evaluate("() => { settle.resolve(); }")
    playwright.expect(reset).to_be_enabled()
    assert row.get_by_text('狀態：故障', exact=True).is_visible(), 'transport success is not status readback'
    reset.focus()
    page.evaluate("() => { put(wire(1, 'status', 'idle')); push(); }")
    assert not reset.is_visible()
    assert first.locator('.diagnostics-toggle').evaluate("el => el === el.getRootNode().activeElement")
    page.evaluate("() => { put(wire(1, 'status', 'unknown', {actual:'unknown'})); push(); }")
    assert alarm.get_by_text('狀態：回報中斷', exact=True).is_visible()
    assert page.locator('.global-pill').inner_text() == '回報中斷 1 桶'
    assert not reset.is_visible()
    page.evaluate("() => { put(wire(1, 'status', 'idle')); push(); }")
    assert page.locator('.global-pill').inner_text() == '全部正常'
    page.evaluate("() => { put(wire(1, 'status', 'fault', {fault:'restart_required'})); push(); }")
    assert not reset.is_visible()
    assert page.evaluate('calls.length') == 3


def test_approved_console_has_two_truthful_action_slots(browser_page):
    page = browser_page
    page.evaluate("""() => {
        const entity_id = 'sensor.p1';
        const state = projection(1);
        state.entity_id = entity_id;
        state.state = '1.23';
        const {zone, tank} = state.attributes.uninus_water_dashboard;
        zone.name = '東區';
        tank.name = '東 1 桶';
        state.attributes.unit_of_measurement = 'm';
        state.attributes.uninus_water_display = {version: 1, scale_max_m: 2.5, refill: [0.5, 1.5]};
        window.card = normalCard();
        card.setConfig(card.constructor.getStubConfig());
        card.hass = {...snapshot({[entity_id]: state}, 'en-US'), user: {is_admin: true}};
        document.querySelector('#area').append(card);
    }""")
    assert page.locator(".zone-head").get_by_role("heading", name="東區", exact=True).is_visible()
    tank = page.locator(".tank")
    assert tank.get_by_role("button", name="開始", exact=True).is_disabled()
    toggle = tank.locator(".diagnostics-toggle")
    assert toggle.get_attribute("aria-expanded") == "false"
    assert toggle.evaluate("b => b.parentElement.tagName === 'HEADER'")
    initial_height = tank.bounding_box()["height"]
    toggle.click()
    assert toggle.get_attribute("aria-expanded") == "true"
    assert tank.locator(".diagnostics").get_by_text("補水輸出：未提供", exact=True).is_visible()
    assert tank.get_by_text("水位量程：0–2.5 m", exact=True).is_visible()
    assert tank.bounding_box()["height"] > initial_height
    toggle.click()
    assert tank.bounding_box()["height"] == initial_height
    tank.get_by_role("button", name="東 1 桶 · 1.23 m", exact=True).click()
    assert page.evaluate("activity.events") == [["hass-more-info", {"entityId": "sensor.p1"}]]
    old = tank.element_handle()
    assert page.get_by_text("東 1 桶", exact=True).last.is_visible()
    assert tank.evaluate("(node, old) => node === old", old)


def test_rejected_start_with_unchanged_feedback_leaves_a_guarded_stop_available(browser_page):
    page = browser_page
    page.evaluate("""() => {
        const metadata = {version: 1, tank_id: id(1), role: 'refill'};
        const status = {phase: 'idle', requested: 'off', actual: 'off', pending_on: false,
            pending_off: false, fault: null, max_runtime_seconds: 60, can_start: true};
        const wire = (entity_id, state, action, fields = {}) => ({entity_id, state,
            attributes: {uninus_water_manual: {...metadata, action, ...fields}}});
        const states = {'sensor.p1': projection(1),
            'sensor.refill_status': wire('sensor.refill_status', 'idle', 'status', status),
            'button.refill_start': wire('button.refill_start', 'unknown', 'start'),
            'button.refill_stop': wire('button.refill_stop', 'unknown', 'stop')};
        window.calls = [];
        window.card = normalCard();
        card.setConfig(card.constructor.getStubConfig());
        card.hass = {...snapshot(states), connected: true, callService: (...args) => {
            calls.push(args);
            if (calls.length === 1) return new Promise((resolve, reject) => { window.rejectStart = reject; });
        }};
        document.querySelector('#area').append(card);
    }""")
    start = page.get_by_role("button", name="開始", exact=True)
    stop = page.get_by_role("button", name="停止", exact=True)
    start.click()
    assert not page.get_by_role("dialog").is_visible()
    assert stop.is_enabled()
    page.evaluate("() => { rejectStart(new Error('transport interrupted')); }")
    assert page.get_by_text("未確認按鈕請求。", exact=True).is_visible()
    assert stop.is_visible() and stop.is_enabled()
    page.locator(".diagnostics-toggle").click()
    assert page.locator(".diagnostics").get_by_text("補水輸出：關", exact=True).is_visible()
    stop.click()
    assert page.evaluate("calls") == [
        ["button", "press", {}, {"entity_id": "button.refill_start"}],
        ["button", "press", {}, {"entity_id": "button.refill_stop"}],
    ]


@pytest.fixture
def remap_page(browser_page):
    page = browser_page
    page.evaluate("""() => {
        const idle = {phase: 'idle', requested: 'off', actual: 'off', pending_on: false,
            pending_off: false, fault: null, max_runtime_seconds: 60, can_start: true};
        const wire = (entity_id, action) => ({entity_id, state: action === 'status' ? 'idle' : 'unknown',
            attributes: {uninus_water_manual: {version: 1, tank_id: id(1), role: 'refill', action,
                ...(action === 'status' ? idle : {})}}});
        window.states = {'sensor.p1': projection(1),
            'sensor.refill_status': wire('sensor.refill_status', 'status'),
            'button.refill_start': wire('button.refill_start', 'start'),
            'button.refill_stop': wire('button.refill_stop', 'stop')};
        window.calls = [];
        window.replies = [];
        const service = (...args) => {
            calls.push(args);
            return new Promise((resolve, reject) => replies.push({resolve, reject}));
        };
        window.push = ({visible = states, connected = true, isAdmin = true} = {}) => {
            card.hass = {...snapshot({...visible}), connected, user: {id: 'fixture-user', is_admin: isAdmin},
                callService: service};
        };
        window.rename = (from, to) => {
            states[to] = {...states[from], entity_id: to};
            delete states[from];
            push();
        };
        window.publishStatus = (fields) => {
            const current = states['sensor.refill_status'];
            states[current.entity_id] = {...current, state: fields.phase ?? idle.phase,
                attributes: {uninus_water_manual: {...current.attributes.uninus_water_manual, ...idle, ...fields}}};
            push();
        };
        window.settle = async (index, reject = false) => {
            if (reject) replies[index].reject(new Error('private error from retired mapping'));
            else replies[index].resolve();
            await new Promise(requestAnimationFrame);
        };
        window.card = normalCard();
        card.setConfig(card.constructor.getStubConfig());
        push();
        document.querySelector('#area').append(card);
    }""")
    return page


def manual_target(entity):
    return ["button", "press", {}, {"entity_id": entity}]


def refill_actions(page):
    panel = page.locator('[data-manual-role="refill"]')
    return panel.locator('[data-action="start"]'), panel.locator('[data-action="stop"]')


def confirm_refill(page, start):
    start.click()
    assert not page.get_by_role("dialog").is_visible()


def test_start_rename_then_original_rejection_keeps_current_guarded_stop(remap_page):
    page = remap_page
    start, stop = refill_actions(page)
    confirm_refill(page, start)
    assert page.evaluate("calls") == [manual_target("button.refill_start")]
    assert stop.is_visible() and stop.is_enabled() and start.is_disabled()
    tank = page.locator(".tank").filter(has=stop)
    tank.locator(".diagnostics-toggle").click()
    retained = stop.element_handle()
    stop.focus()
    page.evaluate("rename('button.refill_start', 'button.renamed_start')")
    assert stop.is_visible() and stop.is_enabled() and start.is_disabled()
    page.evaluate("settle(0, true)")
    assert stop.is_visible() and stop.is_enabled(), "ambiguous Start must still present the current Stop"
    assert start.is_disabled()
    assert stop.evaluate("(b, old) => b === old && b === b.getRootNode().activeElement", retained)
    assert page.get_by_text("補水輸出：關", exact=True).is_visible()
    assert page.get_by_text("未確認按鈕請求。", exact=True).count() == 0
    assert page.get_by_text("private error", exact=False).count() == 0
    page.evaluate("rename('button.refill_stop', 'button.renamed_stop')")
    assert stop.evaluate("(b, old) => b === old && b === b.getRootNode().activeElement", retained)
    stop.click()
    assert stop.is_visible() and stop.is_disabled() and start.is_disabled()
    page.evaluate("settle(1, true)")
    assert stop.is_enabled() and start.is_disabled()
    stop.click()
    page.evaluate("settle(2)")
    assert start.is_visible() and start.is_enabled() and stop.is_disabled()
    assert page.locator(".level").evaluate("b => b === b.getRootNode().activeElement")
    assert page.get_by_text("補水輸出：關", exact=True).is_visible()
    confirm_refill(page, start)
    assert page.evaluate("calls") == [
        manual_target("button.refill_start"), manual_target("button.renamed_stop"),
        manual_target("button.renamed_stop"), manual_target("button.renamed_start"),
    ]
    page.evaluate("settle(3)")


@pytest.mark.parametrize("gap", ["detach", "offline", "permissions", "duplicate-status", "duplicate-stop"])
def test_uncertain_start_survives_lost_visibility_without_using_stale_routes(remap_page, gap):
    page = remap_page
    start, stop = refill_actions(page)
    confirm_refill(page, start)
    page.evaluate("""gap => {
        if (gap === 'detach') card.remove();
        if (gap === 'offline') push({connected: false});
        if (gap === 'permissions') push({visible: {}, isAdmin: false});
        if (gap.includes('duplicate')) {
            const key = gap === 'duplicate-status' ? 'sensor.refill_status' : 'button.refill_stop';
            const duplicate = key.replace('refill_', 'ambiguous_');
            push({visible: {...states, [duplicate]: {...states[key], entity_id: duplicate}}});
        }
    }""", gap)
    if gap in ("detach", "permissions"):
        assert start.count() == stop.count() == 0
    else:
        assert start.is_disabled() and stop.is_disabled()
    page.evaluate("settle(0, true)")
    assert page.evaluate("calls") == [manual_target("button.refill_start")]
    page.evaluate("""gap => {
        if (gap === 'detach') document.querySelector('#area').append(card);
        push({isAdmin: gap !== 'permissions'});
    }""", gap)
    assert start.is_disabled() and stop.is_visible() and stop.is_enabled()
    assert page.get_by_text("未確認按鈕請求。", exact=True).count() == 0
    stop.click()
    page.evaluate("settle(1)")
    assert start.is_visible() and start.is_enabled()
    assert page.evaluate("calls") == [manual_target("button.refill_start"), manual_target("button.refill_stop")]


def test_old_stop_reply_cannot_clear_uncertainty_after_stop_remap_or_before_start_settlement(remap_page):
    page = remap_page
    start, stop = refill_actions(page)
    confirm_refill(page, start)
    stop.click()
    page.evaluate("settle(1)")
    page.evaluate("settle(0, true)")
    assert start.is_disabled() and stop.is_visible() and stop.is_enabled()
    stop.click()
    page.evaluate("rename('button.refill_stop', 'button.renamed_stop')")
    assert stop.is_disabled(), "Stop remap cannot release the unresolved logical Stop"
    page.evaluate("settle(2)")
    assert start.is_disabled() and stop.is_visible() and stop.is_enabled()
    stop.click()
    page.evaluate("settle(3)")
    assert start.is_enabled() and stop.is_disabled()
    assert page.evaluate("calls") == [
        manual_target("button.refill_start"), manual_target("button.refill_stop"),
        manual_target("button.refill_stop"), manual_target("button.renamed_stop"),
    ]


def test_only_authoritative_output_cycle_retires_uncertainty_without_stop(remap_page):
    page = remap_page
    start, stop = refill_actions(page)
    confirm_refill(page, start)
    page.evaluate("settle(0, true)")
    page.evaluate("publishStatus({can_start: false})")
    page.evaluate("publishStatus({})")
    assert start.is_disabled() and stop.is_visible() and stop.is_enabled()
    page.evaluate("publishStatus({phase: 'starting', requested: 'on', pending_on: true, can_start: false})")
    assert start.is_disabled() and stop.is_visible() and stop.is_enabled()
    page.evaluate("publishStatus({phase: 'stopping', pending_off: true, can_start: false})")
    assert start.is_disabled() and stop.is_visible() and stop.is_enabled()
    page.evaluate("publishStatus({})")
    assert start.is_visible() and start.is_enabled() and stop.is_disabled()
    assert page.evaluate("calls") == [manual_target("button.refill_start")]


def test_display_mode_config_selects_thin_or_dense_rendering(browser_page):
    page = browser_page
    page.evaluate("""() => {
        window.states = Object.fromEntries([1, 2].map(n => [`sensor.p${n}`, projection(n)]));
        for (const [id, s] of Object.entries(states)) {
            s.entity_id = id;
            s.attributes.uninus_water_display = { version: 1, scale_max_m: 2.5, refill: [0.5, 1.5] };
        }
        window.card = normalCard();
        card.setConfig(card.constructor.getStubConfig());
        card.hass = snapshot(states);
        document.querySelector('#area').append(card);
    }""")
    assert page.evaluate("card.dataset.mode") == "thin"
    assert page.evaluate("getComputedStyle(card.shadowRoot.querySelector('.vessel')).display") != "none"
    page.evaluate("card.setConfig({type: 'custom:uninus-water-dashboard', display_mode: 'dense'})")
    assert page.evaluate("card.dataset.mode") == "dense"
    assert page.evaluate("getComputedStyle(card.shadowRoot.querySelector('.vessel')).display") == "none"
    assert page.locator(".marker-label:visible").count() == 0
    assert page.evaluate("getComputedStyle(card.shadowRoot.querySelector('.commands')).display") == "grid"
    page.evaluate("card.setConfig({type: 'custom:uninus-water-dashboard', display_mode: 'thin'})")
    assert page.evaluate("card.dataset.mode") == "thin"
    assert page.evaluate("getComputedStyle(card.shadowRoot.querySelector('.vessel')).display") != "none"
    # Invalid values fall back to thin, never to a broken default.
    page.evaluate("card.setConfig({type: 'custom:uninus-water-dashboard', display_mode: 'weird'})")
    assert page.evaluate("card.dataset.mode") == "thin"


def test_editor_display_mode_segmented_emits_card_config(browser_page):
    page = browser_page
    page.evaluate("""() => {
        window.editor = document.createElement('uninus-water-dashboard-editor');
        window.events = [];
        window.editor.addEventListener('config-changed', (e) => window.events.push(e.detail.config));
        document.body.appendChild(window.editor);
        window.editor.setConfig({type: 'custom:uninus-water-dashboard', display_mode: 'thin'});
    }""")
    page.evaluate("document.getElementById('area').remove(); editor.shadowRoot.querySelector('.segmented [data-value=\"dense\"]').click()")
    assert page.evaluate("events[0]") == {"type": "custom:uninus-water-dashboard", "entry_id": None,
        "display_mode": "dense",
        "show_details": False, "zone_ids": [], "tank_ids": [], "tank_order": []}
    # Re-selecting the current mode emits nothing.
    page.evaluate("editor.shadowRoot.querySelector('.segmented [data-value=\"dense\"]').click()")
    assert page.evaluate("events.length") == 1


def test_editor_has_no_nested_card_frames_but_keeps_scope_controls(browser_page):
    page = browser_page
    page.evaluate("""() => {
        // Model the extra outline an HA card wrapper adds in the native editor.
        customElements.define('ha-card', class extends HTMLElement {
            constructor() {
                super();
                this.attachShadow({mode: 'open'}).innerHTML =
                    '<style>:host{display:block;border:1px solid}</style><slot></slot>';
            }
        });
        const editor = document.createElement('uninus-water-dashboard-editor');
        editor.setConfig({type: 'custom:uninus-water-dashboard'});
        editor.hass = snapshot({'sensor.p1': projection(1), 'sensor.p2': projection(2)});
        document.querySelector('#area').append(editor);
    }""")
    editor = page.locator("uninus-water-dashboard-editor")
    assert editor.locator("ha-card").count() == 0
    assert editor.locator(".inv-tank").evaluate_all(
        "rows => rows.length === 2 && rows.every(row => getComputedStyle(row).borderTopWidth === '0px')"
    )
    editor.get_by_role("tab", name="顯示範圍", exact=True).click()
    # Target the zone accordion header structurally: the tank-order move buttons
    # also carry the zone name in their aria-label, so a name match is ambiguous.
    scope = editor.locator(".acc-head")
    scope.click()
    assert editor.get_by_role("checkbox", name="Water zone · Tank 1", exact=True).is_hidden()
    scope.click()
    selection = editor.get_by_role("checkbox", name="Water zone · Tank 1", exact=True)
    selection.check()
    assert page.evaluate("activity.events.at(-1)[1].config.tank_ids") == ["0" * 31 + "1"]
