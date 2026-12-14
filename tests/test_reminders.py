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


def test_overdue_alarm_moves_to_tomorrow_when_time_passed(page, server):
    from icalendar import Calendar
    page.goto(server + "/app/")
    wait_js(page, "() => window.__app && window.__app.schedule")
    sp = {"summer": 7, "winter": 12, "de": "Ufopflanze", "latin": "P", "tip": "x"}
    ics_for = lambda h: page.evaluate(
        "([sp, h]) => window.__app.schedule.buildICS([{ plant: { uid: 'aa11', name: 'Ufo', lastWatered: '2026-12-01' }, species: sp }], { hour: h, minute: 0, now: new Date(2026, 11, 14, 10, 0) })",
        [sp, h])
    first = lambda ics: min(e.decoded("DTSTART") for e in Calendar.from_ical(ics).walk("VEVENT") if e.get("STATUS") != "CANCELLED")
    assert first(ics_for(18)).strftime("%Y-%m-%d %H:%M") == "2026-12-14 18:00"  # later today: still today
    assert first(ics_for(9)).strftime("%Y-%m-%d %H:%M") == "2026-12-15 09:00"   # already passed: tomorrow


def test_export_after_deleting_last_plant_cancels_events(page, server):
    from icalendar import Calendar
    page.add_init_script(SHARE_STUB)
    page.clock.set_system_time(dt.datetime(2026, 12, 14, 10, 0, tzinfo=BERLIN))
    page.goto(server + "/app/")
    add_plant(page, species="pilea", last="2026-12-10")
    card(page, "Ufopflanze").locator(".card-main").click()
    page.get_by_test_id("delete").click()
    expect(page.get_by_test_id("plant-card")).to_have_count(0)
    page.get_by_test_id("open-settings").click()
    page.get_by_test_id("export-ics").click()
    wait_js(page, "() => window.__shared !== null")
    events = list(Calendar.from_ical(page.evaluate("() => window.__shared")).walk("VEVENT"))
    assert events and all(e.get("STATUS") == "CANCELLED" for e in events)
    assert_clean(page, server)


def test_failed_notification_is_retried(page, server, chromium_only):
    page.add_init_script(GRANTED)
    page.goto(server + "/app/")
    add_plant(page, species="pilea", last="2026-12-01")
    # make showing fail once
    page.evaluate("""() => {
        window.__failOnce = true;
        const orig = ServiceWorkerRegistration.prototype.showNotification;
        ServiceWorkerRegistration.prototype.showNotification = function (...a) {
            if (window.__failOnce) { window.__failOnce = false; return Promise.reject(new Error('boom')); }
            return orig.apply(this, a);
        };
        const N = window.Notification;
        window.Notification = function (...a) { if (window.__failOnce) { window.__failOnce = false; throw new Error('boom'); } return new N(...a); };
        Object.defineProperty(window.Notification, 'permission', { get: () => 'granted' });
    }""")
    page.evaluate("() => window.__app.checkDue().catch(() => 'failed')")
    assert page.evaluate("() => window.__app.store.getKV('lastNotified')") is None
    page.evaluate("() => window.__app.checkDue()")
    wait_js(page, "() => window.__notifications.length >= 1")

