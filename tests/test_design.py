"""View changes, feedback after watering, the confirmation sheet and large text sizes."""
import pytest
from playwright.sync_api import expect

from test_e2e import assert_clean, card, open_app
from test_ux_improvements import detail, plant, seed, stored

ROWS = [plant(uid=f"{i:024x}", name=f"Pflanze {i:02d}", lastWatered=f"2025-01-{i:02d}")
        for i in range(1, 10)]


def names(page):
    return page.get_by_test_id("plant-name").all_inner_texts()


def test_views_slide_in_but_rerenders_do_not(page, server):
    open_app(page, server)
    main = page.locator("main")
    seed(page, *ROWS)
    assert main.get_attribute("data-enter") is None  # nothing moves on launch
    detail(page, "Pflanze 01")
    expect(main).to_have_attribute("data-enter", "forward")
    page.get_by_role("button", name="Zurück", exact=True).click()
    expect(main).to_have_attribute("data-enter", "back")
    card(page, "Pflanze 01").get_by_test_id("snooze").click()
    expect(main).not_to_have_attribute("data-enter", "back")
    assert_clean(page, server)


def test_detail_opens_at_top_and_list_keeps_its_scroll_position(page, server):
    open_app(page, server)
    seed(page, *ROWS)
    card(page, "Pflanze 09").scroll_into_view_if_needed()
    y = page.evaluate("scrollY")
    assert y > 100
    detail(page, "Pflanze 09")
    assert page.evaluate("scrollY") == 0
    page.get_by_role("button", name="Zurück", exact=True).click()
    expect(card(page, "Pflanze 09")).to_be_in_viewport()
    assert abs(page.evaluate("scrollY") - y) <= 1


def test_watering_shows_tick_in_place_and_sorts_after_the_last_one(page, server):
    open_app(page, server)
    seed(page, *ROWS[:4])
    before = names(page)
    for name in before[:2]:
        card(page, name).get_by_test_id("water").click()
        expect(card(page, name)).to_have_class("card overdue watered")
        expect(card(page, name).get_by_test_id("water")).to_have_text("✓")
        assert names(page) == before  # the next plant does not move away under the finger
    expect(page.locator(".card.watered")).to_have_count(0)
    assert names(page) == before[2:] + before[:2]
    assert_clean(page, server)


def test_second_tap_on_the_tick_does_not_water_twice(page, server):
    open_app(page, server)
    seed(page, plant())
    button = card(page, "Farn").get_by_test_id("water")
    button.click()
    expect(button).to_have_text("✓")
    button.click()
    expect(page.locator(".card.watered")).to_have_count(0)
    assert len([d for d in stored(page)["history"] if d != "2026-12-07"]) == 1


def test_undo_while_the_tick_is_shown(page, server):
    open_app(page, server)
    seed(page, plant(lastWatered="2025-01-01"))
    card(page, "Farn").get_by_test_id("water").click()
    page.get_by_role("button", name="Rückgängig").click()
    expect(card(page, "Farn")).to_have_class("card overdue")
    expect(card(page, "Farn").get_by_test_id("water")).to_have_text("💧")
    assert stored(page)["lastWatered"] == "2025-01-01"


@pytest.mark.parametrize("dismiss", ["button", "escape", "outside"])
def test_delete_sheet_can_be_cancelled(page, server, dismiss):
    open_app(page, server)
    seed(page, plant())
    detail(page)
    page.get_by_test_id("delete").click()
    sheet = page.get_by_test_id("confirm")
    expect(sheet).to_contain_text("„Farn“ löschen?")
    expect(page.get_by_test_id("confirm-cancel")).to_be_focused()  # Enter must never delete by accident
    if dismiss == "button":
        page.get_by_test_id("confirm-cancel").click()
    elif dismiss == "escape":
        page.keyboard.press("Escape")
    else:
        page.mouse.click(100, 40)
    expect(sheet).to_have_count(0)
    assert stored(page)["name"] == "Farn"
    expect(page.get_by_test_id("delete")).to_be_visible()
    assert_clean(page, server)


def test_reduced_motion_is_respected(page, server):
    page.emulate_media(reduced_motion="reduce")
    open_app(page, server)
    seed(page, *ROWS[:3])
    card(page, "Pflanze 01").get_by_test_id("water").click()
    expect(page.locator(".card.watered")).to_have_count(0)
    assert page.evaluate("document.getAnimations().filter(a => a.effect.getTiming().duration > 1).length") == 0


@pytest.mark.parametrize("size", [14, 17, 23, 28, 40, 53])  # iOS text sizes from the smallest to the largest
@pytest.mark.parametrize("width", [320, 390])
def test_every_text_size_fits_the_screen(page, server, size, width):
    page.set_viewport_size({"width": width, "height": 700})
    open_app(page, server)
    seed(page, plant(name="Grünlilie im Arbeitszimmer", room="Arbeitszimmer", lastWatered="2025-01-01"), ROWS[0])

    def fits(where):
        page.wait_for_timeout(350)
        over = page.evaluate("""() => [...document.querySelectorAll('main *, dialog *, #toast *')].filter(e => {
          const r = e.getBoundingClientRect();
          return r.width && !e.closest('.room-filters, .species-categories, .visually-hidden') && (r.right > innerWidth + 1 || r.left < -1);
        }).map(e => `${e.tagName}.${e.className} ${Math.round(e.getBoundingClientRect().right)}`)""")
        assert over == [], where

    page.evaluate("px => { document.documentElement.style.fontSize = px + 'px'; }", size)
    assert page.evaluate("parseFloat(getComputedStyle(document.body).fontSize)") == size
    fits("list")
    card(page, "Pflanze 01").get_by_test_id("water").click()
    fits("toast")
    detail(page, "Grünlilie im Arbeitszimmer")
    assert page.get_by_test_id("detail-name").evaluate("e => parseFloat(getComputedStyle(e).fontSize)") >= 16  # no iOS zoom
    fits("detail")
    page.get_by_test_id("delete").click()
    fits("sheet")
    expect(page.get_by_test_id("confirm-ok")).to_be_in_viewport()
    page.get_by_test_id("confirm-cancel").click()
    page.get_by_role("button", name="Zurück", exact=True).click()
    page.get_by_test_id("open-settings").click()
    fits("settings")


def test_clearing_extra_refs_asks_in_the_same_sheet(page, server):
    open_app(page, server)
    main_ref, extra = [1] + [0] * 511, [0, 1] + [0] * 510
    seed(page, plant(embedding=main_ref, refs=[extra]))
    detail(page)
    page.get_by_test_id("detail-clear-refs").click()
    page.get_by_test_id("confirm-cancel").click()
    assert stored(page)["refs"] == [extra]
    page.get_by_test_id("detail-clear-refs").click()
    page.get_by_test_id("confirm-ok").click()
    expect(page.get_by_test_id("detail-refs")).to_have_text("Vergleichsfotos: 1")
    assert (stored(page)["refs"], stored(page)["embedding"]) == ([], main_ref)
    assert_clean(page, server)
