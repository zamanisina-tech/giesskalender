"""Reminder behaviour: re-notification for newly due plants, calendar-staleness banner, test notification."""
import datetime as dt

import pytest
from playwright.sync_api import expect

from conftest import wait_js
from test_e2e import BERLIN, SHARE_STUB, add_plant, assert_clean, card

GRANTED = "Object.defineProperty(Notification, 'permission', { get: () => 'granted' });"


@pytest.fixture
def chromium_only(browser):
    if browser.browser_type.name != "chromium":
        pytest.skip("iOS exposes the Notification API only to home-screen web apps; Playwright cannot emulate that mode")


def notifications(page):
    return page.evaluate("() => window.__notifications")


def test_renotifies_same_day_only_for_newly_due_plants(page, server, chromium_only):
    page.add_init_script(GRANTED)
    page.clock.install(time=dt.datetime(2026, 12, 14, 8, 0, tzinfo=BERLIN))
    page.goto(server + "/app/")
    expect(page.get_by_test_id("summary")).to_be_visible()
    add_plant(page, species="pilea", last="2026-12-01")  # overdue
    page.evaluate("() => window.__app.checkDue()")
    wait_js(page, "() => window.__notifications.length === 1")
    assert notifications(page)[0]["title"] == "Zeit, Ufopflanze zu gießen 💧"
    # same plant still due → no second notification
    page.evaluate("() => window.__app.checkDue()")
    page.wait_for_timeout(200)
    assert len(notifications(page)) == 1
    # another plant becomes due the same day → notify again, listing both
    add_plant(page, species="aloe", last="2026-11-16")  # 28 days → due today
    page.evaluate("() => window.__app.checkDue()")
    wait_js(page, "() => window.__notifications.length === 2")
    assert notifications(page)[1]["title"] == "2 Pflanzen brauchen Wasser 💧"
    assert "Ufopflanze" in notifications(page)[1]["body"] and "Aloe" in notifications(page)[1]["body"]
    assert_clean(page, server)


def test_badge_counts_due_plants(page, server, chromium_only):
    page.add_init_script("window.__badge = []; navigator.setAppBadge = async n => window.__badge.push(n); navigator.clearAppBadge = async () => window.__badge.push(0);")
    page.clock.set_system_time(dt.datetime(2026, 12, 14, 10, 0, tzinfo=BERLIN))
    page.goto(server + "/app/")
    add_plant(page, species="pilea", last="2026-12-01")
    add_plant(page, species="coleus", last="2026-12-01")
    page.evaluate("() => window.__app.checkDue()")
    assert page.evaluate("() => window.__badge.at(-1)") == 2
    card(page, "Ufopflanze").get_by_test_id("water").click()
    expect(card(page, "Ufopflanze").get_by_test_id("plant-status")).to_have_text("in 12 Tagen gießen")
    page.evaluate("() => window.__app.checkDue()")
    assert page.evaluate("() => window.__badge.at(-1)") == 1


def test_calendar_banner_lifecycle(page, server):
    page.add_init_script(SHARE_STUB)
    page.clock.set_system_time(dt.datetime(2026, 12, 14, 10, 0, tzinfo=BERLIN))
    page.goto(server + "/app/")
    expect(page.get_by_test_id("summary")).to_be_visible()
    expect(page.get_by_test_id("calendar-banner")).to_have_count(0)  # no plants yet
    add_plant(page, species="pilea", last="2026-12-10")
    banner = page.get_by_test_id("calendar-banner")
    expect(banner).to_contain_text("Kalender-Alarme einrichten")
    page.get_by_test_id("banner-export").click()
    wait_js(page, "() => window.__shared !== null")
    page.get_by_test_id("open-settings").click()
    page.get_by_role("button", name="Zurück").click()
    expect(page.get_by_test_id("calendar-banner")).to_have_count(0)  # up to date
    # watering changes the plan → banner asks to update the alarms
    card(page, "Ufopflanze").get_by_test_id("water").click()
    expect(page.get_by_test_id("calendar-banner")).to_contain_text("aktualisieren")
    assert "Ufopflanze" in page.evaluate("() => window.__shared")
    assert_clean(page, server)


def test_test_notification_button(page, server, chromium_only):
    page.add_init_script(GRANTED)
    page.goto(server + "/app/")
    page.get_by_test_id("open-settings").click()
    expect(page.get_by_test_id("notif-state")).to_contain_text("erlaubt")
    page.get_by_test_id("test-notification").click()
    wait_js(page, "() => window.__notifications.length === 1")
    assert notifications(page)[0]["title"].startswith("Test:")
    assert_clean(page, server)
