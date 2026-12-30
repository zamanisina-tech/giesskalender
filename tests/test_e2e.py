"""End-to-end tests: real app, real on-device model, iPhone viewport, Chromium + WebKit (Safari engine)."""
import datetime as dt
import json
import re
from zoneinfo import ZoneInfo

import pytest
from icalendar import Calendar
from playwright.sync_api import expect

from conftest import FIXTURES, LABELS, wait_js

BERLIN = ZoneInfo("Europe/Berlin")
NOW = dt.datetime(2026, 12, 14, 10, 0, tzinfo=BERLIN)  # winter → winter intervals
MODEL_TIMEOUT = 240_000

SHARE_STUB = """
window.__shared = null;
navigator.canShare = () => true;
navigator.share = async (data) => { window.__shared = await data.files[0].text(); };
"""


def open_app(page, server, now=NOW):
    page.clock.set_system_time(now)
    page.goto(server + "/app/")
    expect(page.get_by_test_id("summary")).to_be_visible()


def add_plant(page, *, photo=None, species=None, name=None, last=None, interval=None):
    page.get_by_test_id("add-plant").click()
    if photo:
        page.get_by_test_id("photo-input").set_input_files(str(FIXTURES / f"{photo}.jpg"))
        expect(page.get_by_test_id("suggestion").first).to_be_visible(timeout=MODEL_TIMEOUT)
    if species:
        page.get_by_test_id("species-select").select_option(species)
    if name is not None:
        page.get_by_test_id("name").fill(name)
    if interval is not None:
        page.get_by_test_id("interval").fill(str(interval))
    if last:
        page.get_by_test_id("last-watered").fill(last)
    page.get_by_test_id("save").click()
    expect(page.get_by_test_id("plant-list")).to_be_visible()


def card(page, name):
    return page.get_by_test_id("plant-card").filter(has=page.get_by_test_id("plant-name").get_by_text(name, exact=True))


def assert_clean(page, server):
    """No JS errors/alerts, no CSP violations, no request leaves the device's own origin."""
    assert page.errors == []
    assert page.evaluate("window.__cspViolations") == []
    assert "null" not in page.locator("#toast").inner_text() and "undefined" not in page.locator("#toast").inner_text()
    foreign = [u for u in page.requests if not (u.startswith(server) or u.startswith("blob:") or u.startswith("data:"))]
    assert foreign == []


def test_photo_recognition_creates_schedule(page, server):
    open_app(page, server)
    expect(page.get_by_test_id("summary")).to_have_text("Noch keine Pflanzen – füge deine erste hinzu.")
    page.get_by_test_id("add-plant").click()
    page.get_by_test_id("photo-input").set_input_files(str(FIXTURES / "IMG_8879.jpg"))  # big aloe
    expect(page.get_by_test_id("suggestion").first).to_contain_text("Aloe", timeout=MODEL_TIMEOUT)
    expect(page.get_by_test_id("name")).to_have_value("Aloe")
    expect(page.get_by_test_id("interval")).to_have_value("28")  # winter interval for aloe
    expect(page.get_by_test_id("care")).to_contain_text("Staunässe")
    page.get_by_test_id("save").click()
    c = card(page, "Aloe")
    expect(c).to_be_visible()
    expect(c.get_by_test_id("plant-status")).to_have_text("in 28 Tagen gießen")
    expect(c.locator("img")).to_have_count(1)  # photo stored locally and shown
    # the stored photo is a re-encoded JPEG without EXIF/GPS metadata
    exif = page.evaluate("""async () => {
        const [p] = await window.__app.store.listPlants();
        const b = new Uint8Array(await p.photo.arrayBuffer());
        let hasExif = false;
        for (let i = 0; i < Math.min(b.length, 65536) - 3; i++) if (b[i] === 0x45 && b[i+1] === 0x78 && b[i+2] === 0x69 && b[i+3] === 0x66) hasExif = true;
        return { type: p.photo.type, hasExif, emb: p.embedding && p.embedding.length };
    }""")
    assert exif == {"type": "image/jpeg", "hasExif": False, "emb": 512}
    assert_clean(page, server)


def test_due_water_and_undo(page, server):
    open_app(page, server)
    add_plant(page, species="pilea", last="2026-12-01")  # winter interval 12 → due 13.12. → overdue
    c = card(page, "Ufopflanze")
    expect(c.get_by_test_id("plant-status")).to_have_text("überfällig seit 1 Tag")
    expect(page.get_by_test_id("summary")).to_have_text("Heute zu gießen: 1")
    c.get_by_test_id("water").click()
    expect(c.get_by_test_id("plant-status")).to_have_text("in 12 Tagen gießen")
    expect(page.get_by_test_id("summary")).to_have_text("Alles gegossen 🌿")
    page.get_by_role("button", name="Rückgängig").click()
    expect(card(page, "Ufopflanze").get_by_test_id("plant-status")).to_have_text("überfällig seit 1 Tag")
    assert_clean(page, server)


def test_custom_interval_and_edit_and_delete(page, server):
    open_app(page, server)
    add_plant(page, species="calathea", name="Calathea Bad", interval=3, last="2026-12-14")
    expect(card(page, "Calathea Bad").get_by_test_id("plant-status")).to_have_text("in 3 Tagen gießen")
    card(page, "Calathea Bad").locator(".card-main").click()
    page.get_by_test_id("detail-interval").fill("5")
    page.get_by_test_id("detail-save").click()
    expect(card(page, "Calathea Bad").get_by_test_id("plant-status")).to_have_text("in 5 Tagen gießen")
    card(page, "Calathea Bad").locator(".card-main").click()
    page.get_by_test_id("delete").click()
    page.get_by_test_id("confirm-ok").click()
    expect(page.get_by_test_id("plant-card")).to_have_count(0)
    assert_clean(page, server)


def test_reminder_notification_fires_when_plant_becomes_due(page, server, browser):
    if browser.browser_type.name == "webkit":
        pytest.skip("iOS exposes the Notification API only to home-screen web apps; Playwright cannot emulate that mode")
    # Headless browsers report permission "denied" regardless of grants → simulate "granted" (as after the iOS prompt)
    page.add_init_script("Object.defineProperty(Notification, 'permission', { get: () => 'granted' });")
    page.clock.install(time=dt.datetime(2026, 12, 14, 8, 0, tzinfo=BERLIN))
    page.goto(server + "/app/")
    expect(page.get_by_test_id("summary")).to_be_visible()
    wait_js(page, "() => navigator.serviceWorker.controller || navigator.serviceWorker.ready")
    add_plant(page, species="coleus", last="2026-12-14")  # winter interval 6
    page.evaluate("window.__app.checkDue()")
    assert page.evaluate("window.__notifications") == []
    # 6 days later – the app's periodic check (every 30 min while open) must notify
    page.clock.fast_forward(144 * 3600 * 1000)
    page.clock.run_for(31 * 60 * 1000)
    wait_js(page, "() => window.__notifications.length > 0", timeout=10)
    n = page.evaluate("window.__notifications")
    assert n[0]["title"] == "Zeit, Buntnessel zu gießen 💧"
    # only once per day
    page.clock.run_for(31 * 60 * 1000)
    page.wait_for_timeout(300)
    assert len(page.evaluate("window.__notifications")) == 1
    assert_clean(page, server)


def test_calendar_alarm_export(page, server):
    page.add_init_script(SHARE_STUB)
    open_app(page, server)
    add_plant(page, species="pilea", last="2026-12-10")
    add_plant(page, species="aloe", name="Aloe, groß; Fenster", last="2026-12-14")
    page.get_by_test_id("open-settings").click()
    page.get_by_test_id("reminder-time").fill("07:30")
    page.get_by_test_id("reminder-time").dispatch_event("change")
    page.get_by_test_id("export-ics").click()
    wait_js(page, "() => window.__shared !== null")
    ics = page.evaluate("window.__shared")
    cal = Calendar.from_ical(ics)
    active = [e for e in cal.walk("VEVENT") if e.get("STATUS") != "CANCELLED"]
    by_summary = {}
    for e in sorted(active, key=lambda e: e.decoded("DTSTART")):  # several series per plant (summer/winter)
        by_summary.setdefault(str(e["SUMMARY"]), e)
    pilea = by_summary["💧 Ufopflanze gießen"]
    assert pilea.decoded("DTSTART") == dt.datetime(2026, 12, 22, 7, 30)  # 10.12. + 12 days, floating local time
    assert pilea["RRULE"]["INTERVAL"] == [12]
    alarm = [a for a in pilea.subcomponents if a.name == "VALARM"][0]
    assert alarm["ACTION"] == "DISPLAY"
    assert "💧 Aloe, groß; Fenster gießen" in by_summary  # special chars survive escaping
    assert by_summary["💧 Aloe, groß; Fenster gießen"].decoded("DTSTART") == dt.datetime(2027, 1, 11, 7, 30)
    assert_clean(page, server)


def test_xss_name_is_rendered_as_text(page, server):
    open_app(page, server)
    evil = '<img src=x onerror=alert(1)><script>alert(2)</script>'
    add_plant(page, species="monstera", name=evil)
    expect(page.get_by_test_id("plant-name")).to_have_text(evil)
    assert page.locator("img[src=x]").count() == 0
    assert page.locator("main script").count() == 0
    page.wait_for_timeout(300)
    assert_clean(page, server)


def test_backup_roundtrip_and_malicious_import(page, server, tmp_path):
    open_app(page, server)
    add_plant(page, species="ficus_elastica", name="Tineke", last="2026-12-05")
    page.get_by_test_id("open-settings").click()
    with page.expect_download() as d:
        page.get_by_test_id("export-backup").click()
    data = json.loads(open(d.value.path(), encoding="utf-8").read())
    assert data["format"] == "pflanzen-backup" and data["plants"][0]["name"] == "Tineke"
    assert "photo" not in data["plants"][0]
    # wipe and restore
    page.evaluate("async () => { for (const p of await window.__app.store.listPlants()) await window.__app.store.deletePlant(p.uid); }")
    good = tmp_path / "backup.json"
    good.write_text(json.dumps(data), encoding="utf-8")
    page.get_by_test_id("import-input").set_input_files(str(good))
    expect(card(page, "Tineke")).to_be_visible()

    # hostile files are rejected without side effects
    hostile = [
        {"format": "pflanzen-backup", "version": 1, "plants": [{"uid": "../../etc", "name": "x", "lastWatered": "2026-01-01"}]},
        {"format": "pflanzen-backup", "version": 1, "plants": [{"uid": "a" * 24, "name": "x", "lastWatered": "2026-01-01", "customInterval": 99999}]},
        {"format": "pflanzen-backup", "version": 1, "plants": [{"uid": "b" * 24, "name": "x", "lastWatered": "javascript:alert(1)"}]},
        {"format": "evil", "plants": []},
    ]
    for i, h in enumerate(hostile):
        page.get_by_test_id("open-settings").click()
        f = tmp_path / f"h{i}.json"
        f.write_text(json.dumps(h))
        page.get_by_test_id("import-input").set_input_files(str(f))
        expect(page.locator("#toast")).to_contain_text(re.compile("Ungültig|Intervall|Keine gültige"))
        page.get_by_role("button", name="Zurück").click()
    expect(page.get_by_test_id("plant-card")).to_have_count(1)
    # __proto__ in JSON must not pollute prototypes
    f = tmp_path / "proto.json"
    f.write_text('{"format":"pflanzen-backup","version":1,"plants":[{"uid":"' + "c" * 24 + '","name":"P","lastWatered":"2026-12-01","__proto__":{"polluted":true}}]}')
    page.get_by_test_id("open-settings").click()
    page.get_by_test_id("import-input").set_input_files(str(f))
    expect(card(page, "P")).to_be_visible()
    assert page.evaluate("({}).polluted === undefined")
    assert_clean(page, server)


def test_offline_after_install(page, server, context, browser):
    if browser.browser_type.name == "webkit":
        pytest.skip("Playwright WebKit cannot reload a service-worker page while emulating offline")
    open_app(page, server)
    wait_js(page, "() => navigator.serviceWorker.ready.then(() => true)")
    page.reload()  # now controlled by the service worker
    wait_js(page, "() => !!navigator.serviceWorker.controller")
    # load the model once while online (gets cached by the service worker)
    add_plant(page, photo="IMG_8867")
    context.set_offline(True)
    page.reload()
    expect(page.get_by_test_id("plant-card")).to_have_count(1)
    page.get_by_test_id("add-plant").click()
    page.get_by_test_id("photo-input").set_input_files(str(FIXTURES / "IMG_8885.jpg"))
    expect(page.get_by_test_id("suggestion").first).to_be_visible(timeout=MODEL_TIMEOUT)
    context.set_offline(False)


def test_recognition_accuracy_on_real_photos(page, server, browser):
    """All 22 photos of the real plants (cluttered scenes, several plants per photo).
    Measured baseline: top-1 14/22, top-3 19/22 – thresholds leave a little room for engine variance."""
    if browser.browser_type.name != "chromium":
        pytest.skip("same math in both engines – run once")
    open_app(page, server)
    res = page.evaluate("""async (names) => {
        const c = await import('/app/js/classifier.js');
        const out = {};
        for (const n of names) {
            const b = await (await fetch('/tests/fixtures/' + n + '.jpg')).blob();
            out[n] = (await c.classify(b)).slice(0, 3).map(r => r.id);
        }
        return out;
    }""", list(LABELS))
    top1 = sum(res[n][0] in ok for n, ok in LABELS.items())
    top3 = sum(any(i in ok for i in res[n]) for n, ok in LABELS.items())
    print(f"\nrecognition: top1 {top1}/22, top3 {top3}/22")
    for n, ok in LABELS.items():
        print(f"  {n} want={ok[0]} got={res[n]}")
    assert top3 >= 18
    assert top1 >= 13


def test_recognition_learns_from_confirmed_photos(page, server):
    """After she confirms one photo of a plant, another photo of the same plant is recognised."""
    open_app(page, server)
    add_plant(page, photo="IMG_8882", species="gasteria", name="Gasterie 1")  # user corrects/confirms
    page.get_by_test_id("add-plant").click()
    page.get_by_test_id("photo-input").set_input_files(str(FIXTURES / "IMG_8883.jpg"))
    expect(page.get_by_test_id("suggestion").first).to_contain_text("Gasterie", timeout=MODEL_TIMEOUT)
    assert_clean(page, server)
