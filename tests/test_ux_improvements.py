"""Module and browser regressions for plant care, vacation plans and backups."""

import base64
import datetime as dt
import io
import json
import re

import pytest
from icalendar import Calendar
from PIL import Image
from playwright.sync_api import expect

from conftest import wait_js
from test_catalog import PLANTS
from test_e2e import MODEL_TIMEOUT, NOW, assert_clean, card, open_app


UID = "a" * 24
TODAY = "2026-12-14"
NEW_FIELDS = {
    "room": "Küche",
    "notes": "Nur von unten gießen.\nUntersetzer leeren.",
    "snoozeUntil": "2026-12-16",
    "fertilizeInterval": 28,
    "lastFertilized": "2026-12-01",
}
DEFAULT_FIELDS = dict.fromkeys(NEW_FIELDS)
DEFAULT_FIELDS["notes"] = ""


def plant(**fields):
    return {
        "uid": UID, "name": "Farn", "lastWatered": "2026-12-07",
        "customInterval": 7, **fields,
    }


def backup_file(version, *rows):
    return {
        "name": "backup.json",
        "mimeType": "application/json",
        "buffer": json.dumps({"format": "pflanzen-backup", "version": version, "plants": rows}).encode(),
    }


def seed(page, *rows):
    page.evaluate("rows => Promise.all(rows.map(row => window.__app.store.putPlant(row)))", rows)
    page.reload()
    expect(page.get_by_test_id("plant-card")).to_have_count(len(rows))


def stored(page, uid=UID):
    return page.evaluate("uid => window.__app.store.getPlant(uid)", uid)


def detail(page, name="Farn"):
    card(page, name).locator(".card-main").click()
    expect(page.get_by_test_id("detail-name")).to_have_value(name)


def back(page):
    page.get_by_role("button", name="Zurück", exact=True).click()
    expect(page.get_by_test_id("plant-list")).to_be_visible()


def active_events(ics):
    return [event for event in Calendar.from_ical(ics).walk("VEVENT") if event.get("STATUS") != "CANCELLED"]


@pytest.mark.parametrize("watered,initial,where", [
    ("2026-12-01", "überfällig seit 6 Tagen", "list"),
    ("2026-12-07", "heute gießen", "detail"),
])
def test_snooze_undo_water_and_calendar(page, server, watered, initial, where):
    open_app(page, server)
    seed(page, plant(lastWatered=watered, history=[watered]))
    expect(card(page, "Farn").get_by_test_id("plant-status")).to_have_text(initial)

    def snooze():
        if where == "detail":
            detail(page)
            page.get_by_test_id("detail-snooze").click()
            expect(page.get_by_test_id("detail-status")).to_contain_text("in 2 Tagen gießen (verschoben)")
            back(page)
        else:
            card(page, "Farn").get_by_test_id("snooze").click()
        expect(card(page, "Farn").get_by_test_id("plant-status")).to_have_text("in 2 Tagen gießen (verschoben)")

    snooze()
    assert stored(page)["snoozeUntil"] == "2026-12-16"
    expect(page.get_by_test_id("summary")).to_have_text("Alles gegossen 🌿")
    ics = page.evaluate("""async () => {
        const { store, schedule } = window.__app;
        return schedule.buildICS((await store.listPlants()).map(plant => ({ plant })));
    }""")
    assert active_events(ics)[0].decoded("DTSTART").date() == dt.date(2026, 12, 16)
    page.get_by_role("button", name="Rückgängig").click()
    expect(card(page, "Farn").get_by_test_id("plant-status")).to_have_text(initial)
    assert stored(page)["snoozeUntil"] is None

    snooze()
    card(page, "Farn").get_by_test_id("water").click()
    expect(card(page, "Farn").get_by_test_id("plant-status")).to_have_text("in 7 Tagen gießen")
    assert stored(page)["snoozeUntil"] is None
    assert stored(page)["history"] == [watered, TODAY]
    page.get_by_role("button", name="Rückgängig").click()
    expect(card(page, "Farn").get_by_test_id("plant-status")).to_have_text("in 2 Tagen gießen (verschoben)")
    assert stored(page)["snoozeUntil"] == "2026-12-16"
    assert_clean(page, server)


def test_rooms_added_filtered_and_reset_after_edit(page, server):
    open_app(page, server)
    seed(page, plant(), plant(uid="b" * 24, name="Palme", room="Bad"))
    page.get_by_test_id("add-plant").click()
    page.get_by_test_id("name").fill("Aloe")
    room = page.get_by_test_id("room")
    expect(room).to_have_attribute("list", "room-suggestions")
    expect(page.locator("#room-suggestions option[value=Bad]")).to_have_count(1)
    room.fill(" Wintergarten ")
    page.get_by_text("Notizen & Düngen (optional)", exact=True).click()
    page.get_by_test_id("notes").fill("Abends gießen")
    page.get_by_test_id("fertilize-interval").fill("28")
    page.get_by_test_id("save").click()

    chips = page.get_by_test_id("room-filter")
    wintergarten = chips.get_by_text("Wintergarten", exact=True)
    badge = chips.get_by_text("Alle (3)", exact=True)
    none = chips.get_by_text("Ohne Standort", exact=True)
    expect(badge).to_have_attribute("aria-pressed", "true")
    none.click()
    expect(page.get_by_test_id("plant-name")).to_have_text(["Farn"])
    chips.get_by_text("Bad", exact=True).click()
    expect(page.get_by_test_id("plant-name")).to_have_text(["Palme"])
    wintergarten.click()
    expect(page.get_by_test_id("plant-name")).to_have_text(["Aloe"])
    detail(page, "Aloe")
    expect(page.get_by_test_id("detail-notes")).to_have_value("Abends gießen")
    expect(page.get_by_test_id("detail-fertilize-interval")).to_have_value("28")
    back(page)
    expect(wintergarten).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_test_id("plant-name")).to_have_text(["Aloe"])

    page.reload()
    expect(badge).to_have_attribute("aria-pressed", "true")
    wintergarten.click()
    detail(page, "Aloe")
    expect(page.get_by_test_id("detail-room")).to_have_value("Wintergarten")
    page.get_by_test_id("detail-room").fill(" ")
    page.get_by_test_id("detail-save").click()
    expect(wintergarten).to_have_count(0)
    expect(badge).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_test_id("plant-name")).to_have_count(3)
    none.click()
    expect(page.get_by_test_id("plant-name")).to_have_text(["Farn", "Aloe"])
    assert_clean(page, server)


def test_room_and_notes_remain_text_in_dom_and_ics(page, server):
    open_app(page, server)
    room = "<b>Zimmer</b>; , \\"
    notes = "<i>Hinweis</i>\nX-TEST-MARKER: harmless; , \\ " + "🌿ä" * 28
    page.get_by_test_id("open-settings").click()
    page.get_by_test_id("import-input").set_input_files(backup_file(1, plant(room=room, notes=notes)))
    c = card(page, "Farn")
    expect(c).to_contain_text(room)
    expect(c.locator("b")).to_have_count(0)
    expect(page.get_by_test_id("room-filter").get_by_text(room, exact=True)).to_be_visible()
    detail(page)
    expect(page.get_by_test_id("detail-room")).to_have_value(room)
    expect(page.get_by_test_id("detail-notes")).to_have_value(notes)
    back(page)
    page.get_by_test_id("open-vacation").click()
    plan = page.get_by_test_id("vacation-plan")
    expect(plan.locator(".room-inline").first).to_contain_text(room)
    expect(plan.locator(".note-inline").first).to_contain_text(notes)
    expect(plan.locator("b, i")).to_have_count(0)
    expect(page.get_by_test_id("vacation-text").locator("b, i")).to_have_count(0)
    back(page)

    # Verify a real settings export, including physical line lengths and parsed properties.
    page.evaluate("Object.defineProperty(navigator, 'canShare', { value: () => false })")
    page.get_by_test_id("open-settings").click()
    with page.expect_download() as downloaded:
        page.get_by_test_id("export-ics").click()
    ics = downloaded.value.path().read_bytes()
    assert max(map(len, ics.split(b"\r\n"))) <= 75
    assert b"\r\n " in ics
    assert b"\\;" in ics and b"\\," in ics and b"\\\\" in ics
    assert b"\r\nX-TEST-MARKER:" not in ics
    events = active_events(ics)
    assert len(events) == 1
    assert events[0].get("X-TEST-MARKER") is None
    description = str(events[0]["DESCRIPTION"])
    assert room in description
    assert notes.replace("\n", " ") in description
    assert_clean(page, server)


def test_fertilize_due_pill_action_and_undo(page, server):
    open_app(page, server)
    seed(page, plant(fertilizeInterval=7), plant(uid="b" * 24, name="Palme"))
    expect(card(page, "Farn").get_by_test_id("fert-status")).to_have_text("🌱 heute düngen")
    expect(card(page, "Palme").get_by_test_id("fert-status")).to_have_count(0)
    detail(page)
    expect(page.get_by_test_id("detail-fert-status")).to_contain_text("heute düngen")
    page.get_by_test_id("detail-fertilize").click()
    expect(page.get_by_test_id("detail-fert-status")).to_contain_text("in 7 Tagen düngen")
    assert stored(page)["lastFertilized"] == TODAY
    back(page)
    expect(card(page, "Farn").get_by_test_id("fert-status")).to_have_count(0)
    page.get_by_role("button", name="Rückgängig").click()
    expect(card(page, "Farn").get_by_test_id("fert-status")).to_have_text("🌱 heute düngen")
    assert stored(page)["lastFertilized"] is None
    detail(page)
    field = page.get_by_test_id("detail-fertilize-interval")
    for invalid in ("6", "181", "7.5"):
        field.fill(invalid)
        assert not field.evaluate("(input) => input.validity.valid")
    field.fill("180")
    page.get_by_test_id("detail-last-fertilized").fill("2026-12-13")
    page.get_by_test_id("detail-save").click()
    expect(card(page, "Farn").get_by_test_id("fert-status")).to_have_count(0)
    expect(page.get_by_test_id("plant-list")).to_be_visible()
    assert stored(page)["fertilizeInterval"] == 180
    assert stored(page)["lastFertilized"] == "2026-12-13"
    assert_clean(page, server)


def test_schedule_module_snooze_fertilize_and_vacation(page, server):
    open_app(page, server)
    result = page.evaluate("""({ early, today, later }) => {
        const { schedule: s, store } = window.__app;
        const now = new Date();
        const iso = store.toISODate;
        const plan = s.buildVacationPlan([early, today, later].map(plant => ({ plant })), { days: 7, now });
        const empty = s.buildVacationPlan([{ plant: later }], { days: 1, now });
        return {
            base: iso(s.baseDue(later)), due: iso(s.nextDue(later)),
            moved: iso(s.snoozeTarget(later, null, now)),
            ignored: s.isSnoozed({ ...later, snoozeUntil: '2026-12-03' }),
            fertilize: [s.fertilizeStatus(early, now).days, s.fertilizeStatus(today, now).days,
                        s.fertilizeStatus(later, now)],
            days: plan.days.map(d => [d.iso, d.entries.map(e => [e.plant.name, e.overdue])]),
            text: plan.text, empty: [empty.days.length, empty.text],
        };
    }""", {
        "early": plant(name="Efeu", room="Wohnzimmer", notes="Von unten.\nGut abtropfen.",
                       lastWatered="2026-12-06", fertilizeInterval=7, lastFertilized="2026-12-06"),
        "today": plant(name="Farn", room="Bad", fertilizeInterval=28),
        "later": plant(name="Aloe", snoozeUntil="2026-12-16"),
    })
    assert (result["base"], result["due"], result["moved"], result["ignored"]) == (
        TODAY, "2026-12-16", "2026-12-18", False,
    )
    assert result["fertilize"] == [-1, 0, None]
    assert result["days"] == [
        [TODAY, [["Farn", False], ["Efeu", True]]],
        ["2026-12-16", [["Aloe", False]]],
        ["2026-12-21", [["Farn", False], ["Efeu", False]]],
    ]
    assert "Efeu [Wohnzimmer] (überfällig) – Von unten. Gut abtropfen." in result["text"]
    assert result["text"].count("(überfällig)") == 1
    assert result["empty"][0] == 0 and "keine Pflanze gegossen" in result["empty"][1]


def test_vacation_horizons_and_share_copy_download(page, server):
    open_app(page, server)
    seed(page, *[
        plant(uid=str(index) * 24, name=f"Pflanze {days}",
              customInterval=days if days else 3, lastWatered="2026-12-13" if days else "2026-12-01")
        for index, days in enumerate((0, 9, 16, 23, 31))
    ])
    page.evaluate("""() => {
        window.vacation = { shared: [], copied: [], mode: 'share' };
        Object.defineProperty(navigator, 'share', { value: async (data) => {
            window.vacation.shared.push(data);
            if (window.vacation.mode === 'cancel') throw new DOMException('Cancel', 'AbortError');
            if (window.vacation.mode === 'fallback') throw new Error('Share unavailable');
        } });
        Object.defineProperty(navigator, 'clipboard', { value: { writeText: async (text) => {
            if (window.vacation.mode === 'fallback') throw new Error('Clipboard unavailable');
            window.vacation.copied.push(text);
        } } });
    }""")
    page.get_by_test_id("open-vacation").click()
    expect(page.get_by_test_id("vacation-days-14")).to_have_class("chip active")
    plan = page.get_by_test_id("vacation-plan")
    for horizon, count in [(7, 1), (14, 2), (21, 3), (30, 5)]:
        page.get_by_test_id(f"vacation-days-{horizon}").click()
        expect(page.get_by_test_id(f"vacation-days-{horizon}")).to_have_class("chip active")
        assert len(set(plan.locator("strong").all_text_contents())) == count
        expect(plan.locator(".overdue-inline")).to_have_count(1)

    preview = page.get_by_test_id("vacation-text").text_content()
    page.get_by_test_id("vacation-share").click()
    assert page.evaluate("window.vacation.shared") == [{"title": "Gießplan (30 Tage)", "text": preview}]
    page.get_by_test_id("vacation-copy").click()
    expect(page.locator("#toast")).to_contain_text("kopiert")
    page.evaluate("window.vacation.mode = 'cancel'")
    page.get_by_test_id("vacation-share").click()
    assert page.evaluate("window.vacation.copied") == [preview]
    page.evaluate("window.vacation.mode = 'fallback'")
    with page.expect_download() as downloaded:
        page.get_by_test_id("vacation-share").click()
    assert downloaded.value.suggested_filename == "giessplan-30-tage.txt"
    assert downloaded.value.path().read_text(encoding="utf-8") == preview
    assert_clean(page, server)


def test_detail_search_keeps_current_species_and_filters_catalog(page, server):
    count = len(PLANTS)
    assert count >= 350
    open_app(page, server)
    seed(page, plant(speciesId="pilea"))
    detail(page)
    search = page.get_by_test_id("detail-species-search")
    select = page.get_by_test_id("detail-species")
    expect(search).to_have_attribute("placeholder", re.compile(rf"\b{count} Arten\b"))
    expect(select.locator("option")).to_have_count(count + 1)
    search.fill("kein passender suchbegriff")
    expect(select.locator("option").first).to_contain_text("0 Treffer")
    expect(select.locator("option")).to_have_count(2)
    expect(select).to_have_value("pilea")
    search.fill("aloe")
    expect(select.locator("option[value=aloe]")).to_contain_text("Aloe")
    assert 2 < select.locator("option").count() < count + 1
    select.select_option("aloe")
    search.fill("")
    expect(select.locator("option")).to_have_count(count + 1)
    page.get_by_test_id("detail-save").click()
    expect(card(page, "Farn")).to_contain_text("Aloe")
    assert stored(page)["speciesId"] == "aloe"
    assert_clean(page, server)


def jpeg(width, height, color):
    output = io.BytesIO()
    Image.new("RGB", (width, height), color).save(output, "JPEG")
    return output.getvalue()


def test_replace_main_photo_and_clear_only_extra_refs(page, server):
    open_app(page, server)
    old_embedding = [1] + [0] * 511
    older_ref = [0, 1] + [0] * 510
    page.evaluate("""async ({ row, bytes, oldEmbedding, olderRef }) => {
        await window.__app.store.putPlant({
            ...row, photo: new Blob([new Uint8Array(bytes)], { type: 'image/jpeg' }),
            embedding: oldEmbedding, refs: [olderRef],
        });
    }""", {"row": plant(), "bytes": list(jpeg(32, 24, "red")),
           "oldEmbedding": old_embedding, "olderRef": older_ref})
    page.reload()
    detail(page)
    refs = page.get_by_test_id("detail-refs")
    expect(refs).to_have_text("Vergleichsfotos: 2")
    hero = page.locator(".hero")
    wait_js(page, "() => document.querySelector('.hero')?.naturalWidth === 32")
    page.get_by_test_id("detail-change-photo").set_input_files({
        "name": "new-plant.jpg", "mimeType": "image/jpeg", "buffer": jpeg(48, 36, "green"),
    })
    expect(refs).to_have_text("Vergleichsfotos: 3 – Titelbild aktualisiert ✓", timeout=MODEL_TIMEOUT)
    wait_js(page, "() => document.querySelector('.hero')?.naturalWidth === 48")
    before_clear = stored(page)
    assert len(before_clear["embedding"]) == 512 and before_clear["embedding"] != old_embedding
    assert before_clear["refs"] == [older_ref, old_embedding]
    page.get_by_test_id("detail-clear-refs").click()
    page.get_by_test_id("confirm-ok").click()
    expect(refs).to_have_text("Vergleichsfotos: 1")
    expect(page.get_by_test_id("detail-clear-refs")).to_be_hidden()
    after_clear = stored(page)
    assert after_clear["refs"] == []
    assert after_clear["embedding"] == before_clear["embedding"]
    expect(hero).to_be_visible()
    back(page)
    detail(page)
    wait_js(page, "() => document.querySelector('.hero')?.naturalWidth === 48")
    expect(refs).to_have_text("Vergleichsfotos: 1")
    assert_clean(page, server)


def test_remove_old_and_newest_history_entries_and_undo(page, server):
    open_app(page, server)
    history = ["2026-11-23", "2026-11-30", "2026-12-07"]
    seed(page, plant(history=history, snoozeUntil="2026-12-16"))
    detail(page)
    remove = page.get_by_test_id("history-remove")
    remove.last.click()
    expect(remove).to_have_count(2)
    assert stored(page)["history"] == history[1:]
    assert stored(page)["lastWatered"] == history[-1]
    page.get_by_role("button", name="Rückgängig").click()
    expect(remove).to_have_count(3)

    remove.first.click()
    expect(remove).to_have_count(2)
    expect(page.get_by_test_id("detail-last-watered")).to_have_value(history[-2])
    assert stored(page)["snoozeUntil"] is None
    page.get_by_role("button", name="Rückgängig").click()
    expect(remove).to_have_count(3)
    expect(page.get_by_test_id("detail-last-watered")).to_have_value(history[-1])
    assert stored(page)["history"] == history
    assert stored(page)["snoozeUntil"] == "2026-12-16"
    assert_clean(page, server)


def test_backup_banner_age_dismissal_and_export_import_reset(page, server):
    open_app(page, server)
    banner = page.get_by_test_id("backup-banner")
    expect(banner).to_have_count(0)
    seed(page, plant(createdAt="2026-12-01T10:00:00+01:00"))
    expect(banner).to_have_count(0)

    def at(days):
        page.clock.set_system_time(NOW + dt.timedelta(days=days))
        page.reload()
        expect(page.get_by_test_id("plant-list")).to_be_visible()

    at(1)
    expect(banner).to_contain_text("1 Pflanzen")
    page.get_by_test_id("backup-banner-dismiss").click()
    expect(banner).to_have_count(0)
    at(14)
    expect(banner).to_have_count(0)
    at(15)
    expect(banner).to_be_visible()
    page.get_by_test_id("backup-banner-open").click()
    expect(page.get_by_test_id("last-backup-info")).to_contain_text("Noch kein")
    with page.expect_download() as downloaded:
        page.get_by_test_id("export-backup").click()
    assert downloaded.value.suggested_filename == "pflanzen-backup.json"
    assert json.loads(downloaded.value.path().read_bytes())["version"] == 1
    expect(page.get_by_test_id("last-backup-info")).to_contain_text("Letztes Backup")
    back(page)
    expect(banner).to_have_count(0)
    at(15 + 59)
    expect(banner).to_have_count(0)
    at(15 + 60)
    expect(banner).to_be_visible()
    page.get_by_test_id("backup-banner-open").click()
    page.get_by_test_id("import-input").set_input_files(backup_file(2, plant(**NEW_FIELDS)))
    expect(page.get_by_test_id("plant-list")).to_be_visible()
    expect(banner).to_have_count(0)
    assert stored(page)["room"] == "Küche"
    assert page.evaluate("window.__app.store.getKV('lastBackup')") == (NOW + dt.timedelta(days=75)).date().isoformat()
    assert_clean(page, server)


@pytest.mark.parametrize("version", [1, 2])
def test_backup_roundtrip_new_fields_and_legacy_defaults(page, server, version):
    open_app(page, server)
    result = page.evaluate("""async ({ modern, legacy, version, defaults }) => {
        const { store } = window.__app;
        const pack = (...plants) => JSON.stringify({ format: 'pflanzen-backup', version, plants });
        const keys = Object.keys(defaults);
        const pick = (row) => Object.fromEntries(keys.map(key => [key, row[key]]));
        const counts = [await store.importBackup(pack(modern, legacy), new Set())];
        const exported = await store.exportBackup({ full: version === 2 });
        await Promise.all([store.deletePlant(modern.uid), store.deletePlant(legacy.uid)]);
        counts.push(await store.importBackup(exported, new Set()));
        return { counts, version: JSON.parse(exported).version,
                 exported: JSON.parse(exported).plants.map(pick),
                 restored: (await store.listPlants()).map(pick) };
    }""", {"modern": plant(**NEW_FIELDS), "legacy": plant(uid="b" * 24, name="Palme"),
           "version": version, "defaults": DEFAULT_FIELDS})
    assert result == {
        "counts": [2, 2], "version": version,
        "exported": [NEW_FIELDS, DEFAULT_FIELDS], "restored": [NEW_FIELDS, DEFAULT_FIELDS],
    }


def test_backup_field_validation_and_atomic_rejection(page, server):
    open_app(page, server)
    bad_values = [
        ["room", ["Bad"]], ["room", {"text": "Bad"}], ["notes", 7], ["notes", True],
        ["snoozeUntil", "2026-02-29"], ["snoozeUntil", "2026-12-16T00:00:00Z"], ["snoozeUntil", 1],
        ["fertilizeInterval", "28"], ["fertilizeInterval", True], ["fertilizeInterval", {}],
        ["fertilizeInterval", 6], ["fertilizeInterval", 181],
        ["fertilizeInterval", 6.9], ["fertilizeInterval", 180.4], ["fertilizeInterval", 7.5],
        ["lastFertilized", []], ["lastFertilized", "0000-01-01"], ["lastFertilized", "2026-11-31"],
        ["lastFertilized", "2026-12-15"],
    ]
    result = page.evaluate("""async ({ row, badValues }) => {
        const { store } = window.__app;
        const pack = (version, ...plants) => JSON.stringify({ format: 'pflanzen-backup', version, plants });
        const attempt = async (version, key, value) => {
            try {
                await store.importBackup(pack(version, { ...row, name: 'Must not write' },
                    { ...row, uid: 'b'.repeat(24), [key]: value }), new Set());
                return false;
            } catch {
                return (await store.listPlants()).map(p => p.name).join() === row.name;
            }
        };
        await store.putPlant(row);
        const rejected = [];
        for (const version of [1, 2]) {
            for (const [key, value] of badValues) rejected.push(await attempt(version, key, value));
        }
        const nonfinite = [NaN, Infinity, -Infinity].map(fertilizeInterval => {
            try { store.validatePlant({ ...row, fertilizeInterval }); return false; }
            catch { return true; }
        });
        const sanitized = store.validatePlant({ ...row, room: ' \\u0000' + 'x'.repeat(41) + ' ',
            notes: ' \\r\\nabc\\rdef\\u0000\\t' + 'n'.repeat(501), fertilizeInterval: 180 });
        return { rejected, nonfinite, room: sanitized.room, notes: sanitized.notes,
                 bounds: [store.validatePlant({ ...row, fertilizeInterval: 7 }).fertilizeInterval,
                          sanitized.fertilizeInterval] };
    }""", {"row": plant(), "badValues": bad_values})
    assert result == {
        "rejected": [True] * (2 * len(bad_values)), "nonfinite": [True] * 3,
        "room": "x" * 40, "notes": "abc\ndef" + "n" * 493, "bounds": [7, 180],
    }


@pytest.mark.parametrize("use_web_locks", [True, False], ids=["web-lock", "promise-only"])
def test_overlapping_imports_queue_behind_decode_and_recover_after_rejection(page, server, use_web_locks):
    open_app(page, server)
    if not use_web_locks:
        page.evaluate("Object.defineProperty(navigator, 'locks', { value: undefined })")
    result = page.evaluate("""async ({ row, photo }) => {
        const { store } = window.__app;
        const originalDecode = HTMLImageElement.prototype.decode;
        let resume;
        let start;
        const entered = new Promise(resolve => { start = resolve; });
        const gate = new Promise(resolve => { resume = resolve; });
        HTMLImageElement.prototype.decode = async function () {
            start();
            await gate;
            return originalDecode.call(this);
        };
        const pack = (version, fields) => JSON.stringify({
            format: 'pflanzen-backup', version, plants: [{ ...row, ...fields }],
        });
        const order = [];
        try {
            const first = store.importBackup(pack(2, { name: 'First', photo }), new Set())
                .then(() => order.push('first'));
            await entered;
            const invalid = store.importBackup(pack(1, { room: [] }), new Set())
                .catch(() => order.push('invalid'));
            const last = store.importBackup(pack(1, { name: 'Last', room: 'Küche' }), new Set())
                .then(() => order.push('last'));
            const whileDecoding = await store.listPlants();
            resume();
            await Promise.all([first, invalid, last]);
            const saved = await store.getPlant(row.uid);
            return { order, whileDecoding, name: saved.name, room: saved.room, photo: saved.photo.type };
        } finally {
            resume();
            HTMLImageElement.prototype.decode = originalDecode;
        }
    }""", {"row": plant(), "photo": base64.b64encode(jpeg(32, 32, "green")).decode()})
    assert result == {
        "order": ["first", "invalid", "last"], "whileDecoding": [],
        "name": "Last", "room": "Küche", "photo": "image/jpeg",
    }


def test_import_waits_for_another_tabs_web_lock(page, server):
    open_app(page, server)
    other = page.context.new_page()
    open_app(other, server)
    assert other.evaluate("""async () => {
        let acquired;
        const held = new Promise(resolve => { acquired = resolve; });
        window.heldImportLock = navigator.locks.request('giesskalender-import', () => {
            acquired();
            return new Promise(resolve => { window.releaseImportLock = resolve; });
        });
        await held;
        return true;
    }""")
    try:
        page.evaluate("""(row) => {
            const text = JSON.stringify({ format: 'pflanzen-backup', version: 1, plants: [row] });
            window.pendingImport = window.__app.store.importBackup(text, new Set());
        }""", plant(**NEW_FIELDS))
        wait_js(page, """async () => (await navigator.locks.query()).pending
            .some(lock => lock.name === 'giesskalender-import')""", timeout=5)
        assert stored(page) is None
    finally:
        other.evaluate("async () => { window.releaseImportLock(); await window.heldImportLock; }")
    assert page.evaluate("window.pendingImport") == 1
    assert stored(page)["room"] == "Küche"


def test_real_room_named_like_internal_empty_filter(page, server):
    open_app(page, server)
    seed(page, plant(room="__none__"), plant(uid="b" * 24, name="Palme"))
    page.get_by_test_id("room-filter").get_by_text("__none__", exact=True).click()
    expect(page.get_by_test_id("plant-name")).to_have_text(["Farn"], timeout=2000)


def test_history_undo_preserves_later_snooze_from_other_tab(page, server):
    open_app(page, server)
    seed(page, plant(history=["2026-11-30", "2026-12-07"]))
    detail(page)
    other = page.context.new_page()
    open_app(other, server)
    page.get_by_test_id("history-remove").first.click()
    expect(page.get_by_test_id("detail-last-watered")).to_have_value("2026-11-30")
    other.reload()
    card(other, "Farn").get_by_test_id("snooze").click()
    expect(card(other, "Farn").get_by_test_id("plant-status")).to_contain_text("verschoben")
    assert stored(page)["snoozeUntil"] == "2026-12-16"
    page.get_by_role("button", name="Rückgängig").click()
    wait_js(page, "async () => (await window.__app.store.listPlants())[0].history.length === 2", timeout=3)
    assert stored(page)["snoozeUntil"] == "2026-12-16"


def test_stale_detail_save_preserves_other_tabs_watering_and_fertilizing(page, server):
    open_app(page, server)
    seed(page, plant(fertilizeInterval=7, history=["2026-12-07"]))
    detail(page)
    page.get_by_test_id("detail-notes").fill("Neue Notiz")
    other = page.context.new_page()
    open_app(other, server)
    card(other, "Farn").get_by_test_id("water").click()
    expect(card(other, "Farn").get_by_test_id("plant-status")).to_have_text("in 7 Tagen gießen")
    detail(other)
    other.get_by_test_id("detail-fertilize").click()
    expect(other.get_by_test_id("detail-last-fertilized")).to_have_value(TODAY)

    page.get_by_test_id("detail-save").click()
    expect(page.get_by_test_id("plant-list")).to_be_visible()
    saved = stored(page)
    assert saved["notes"] == "Neue Notiz"
    assert saved["lastWatered"] == saved["lastFertilized"] == TODAY
    assert saved["history"] == ["2026-12-07", TODAY]


def test_reverted_interval_edit_preserves_other_tabs_saved_interval(page, server):
    open_app(page, server)
    seed(page, plant())
    detail(page)
    interval = page.get_by_test_id("detail-interval")
    expect(interval).to_have_value("7")
    interval.fill("8")
    interval.fill("7")

    other = page.context.new_page()
    open_app(other, server)
    detail(other)
    other.get_by_test_id("detail-interval").fill("10")
    other.get_by_test_id("detail-save").click()
    expect(other.get_by_test_id("plant-list")).to_be_visible()
    assert stored(page)["customInterval"] == 10

    page.get_by_test_id("detail-notes").fill("Nur eine Notiz")
    page.get_by_test_id("detail-save").click()
    expect(page.get_by_test_id("plant-list")).to_be_visible()
    saved = stored(page)
    assert saved["notes"] == "Nur eine Notiz"
    assert saved["customInterval"] == 10


@pytest.mark.parametrize("action", ["water", "edit-notes"])
def test_legacy_future_fertilize_date_allows_unrelated_changes(page, server, action):
    open_app(page, server)
    seed(page, plant(fertilizeInterval=7, history=["2026-12-07"]))
    future = "2099-12-31"
    # Write the value the pre-upgrade import accepted, bypassing current import validation.
    page.evaluate("""({ uid, future }) => new Promise((resolve, reject) => {
        const request = indexedDB.open('pflanzen');
        request.onerror = () => reject(request.error);
        request.onsuccess = () => {
            const db = request.result;
            const tx = db.transaction('plants', 'readwrite');
            const plants = tx.objectStore('plants');
            const get = plants.get(uid);
            get.onsuccess = () => plants.put({ ...get.result, lastFertilized: future });
            tx.oncomplete = () => { db.close(); resolve(); };
            tx.onabort = () => { db.close(); reject(tx.error); };
        };
    })""", {"uid": UID, "future": future})
    page.reload()
    if action == "water":
        card(page, "Farn").get_by_test_id("water").click()
        expect(card(page, "Farn").get_by_test_id("plant-status")).to_have_text("in 7 Tagen gießen")
        assert stored(page)["history"] == ["2026-12-07", TODAY]
        assert stored(page)["lastWatered"] == TODAY
    else:
        detail(page)
        page.get_by_test_id("detail-notes").fill("Neue Notiz")
        page.get_by_test_id("detail-save").click()
        expect(page.get_by_test_id("plant-list")).to_be_visible(timeout=2000)
        assert stored(page)["notes"] == "Neue Notiz"
        detail(page)
        fert_date = page.get_by_test_id("detail-last-fertilized")
        fert_date.fill("2099-12-30")
        expect(fert_date).to_have_attribute("max", TODAY)
        assert fert_date.evaluate("input => input.validity.rangeOverflow")
    assert stored(page)["lastFertilized"] == future
    assert page.evaluate("""async uid => {
        try {
            await window.__app.store.updatePlant(uid, row => { row.lastFertilized = '2099-12-30'; });
            return false;
        } catch { return true; }
    }""", UID)
    assert stored(page)["lastFertilized"] == future


def test_detail_actions_and_undo_preserve_unsaved_fields(page, server):
    open_app(page, server)
    seed(page, plant(fertilizeInterval=7))
    detail(page)
    notes = page.get_by_test_id("detail-notes")
    notes.fill("Ungespeicherte Notiz")
    fert_date = page.get_by_test_id("detail-last-fertilized")
    fert_date.fill("2026-12-10")
    snooze = page.get_by_test_id("detail-snooze")
    undo = page.get_by_role("button", name="Rückgängig")
    snooze.click()
    expect(page.get_by_test_id("detail-status")).to_contain_text("verschoben")
    expect(snooze).to_be_hidden()
    expect(notes).to_have_value("Ungespeicherte Notiz")
    undo.click()
    expect(snooze).to_be_visible()
    expect(notes).to_have_value("Ungespeicherte Notiz")
    page.get_by_test_id("detail-fertilize").click()
    expect(page.get_by_test_id("detail-fert-status")).to_contain_text("in 7 Tagen")
    expect(notes).to_have_value("Ungespeicherte Notiz")
    expect(fert_date).to_have_value("2026-12-10")
    undo.click()
    expect(page.get_by_test_id("detail-fert-status")).to_contain_text("heute düngen")
    expect(fert_date).to_have_value("2026-12-10")
    page.get_by_test_id("detail-save").click()
    expect(page.get_by_test_id("plant-list")).to_be_visible()
    assert stored(page)["lastFertilized"] == "2026-12-10"
    assert stored(page)["notes"] == "Ungespeicherte Notiz"


@pytest.mark.parametrize("action,status_id,changed,restored,key", [
    ("detail-snooze", "detail-status", "verschoben", "heute gießen", "snoozeUntil"),
    ("detail-fertilize", "detail-fert-status", "in 7 Tagen", "heute düngen", "lastFertilized"),
])
def test_quick_action_undo_refreshes_reopened_detail(page, server, action, status_id, changed, restored, key):
    open_app(page, server)
    seed(page, plant(fertilizeInterval=7))
    detail(page)
    page.get_by_test_id(action).click()
    expect(page.get_by_test_id(status_id)).to_contain_text(changed)
    back(page)
    detail(page)
    page.get_by_test_id("detail-notes").fill("Notiz nach erneutem Öffnen")
    expect(page.get_by_test_id(status_id)).to_contain_text(changed)
    page.get_by_role("button", name="Rückgängig").click()
    wait_js(page, f"async () => (await window.__app.store.getPlant('{UID}')).{key} === null", timeout=3)
    expect(page.get_by_test_id(status_id)).to_contain_text(restored, timeout=2000)
    expect(page.get_by_test_id("detail-notes")).to_have_value("Notiz nach erneutem Öffnen")
    if action == "detail-snooze":
        expect(page.get_by_test_id(action)).to_be_visible()


def test_watering_undo_preserves_later_watering_on_same_date(page, server):
    open_app(page, server)
    seed(page, plant(history=["2026-12-07"]))
    other = page.context.new_page()
    open_app(other, server)
    for tab in (page, other):
        card(tab, "Farn").get_by_test_id("water").click()
        expect(tab.get_by_role("button", name="Rückgängig")).to_be_visible()
    before = stored(page)
    assert before["history"] == ["2026-12-07", TODAY, TODAY]

    page.evaluate("window.preUndoPlantList = document.querySelector('[data-testid=plant-list]')")
    page.get_by_role("button", name="Rückgängig").click()
    # The next list render happens once the undo attempt finishes.
    wait_js(page, "() => !document.contains(window.preUndoPlantList)", timeout=3)
    saved = stored(page)
    assert saved["lastWatered"] == TODAY
    assert saved["history"] in (before["history"], ["2026-12-07", TODAY])


def test_watering_undo_restores_history_at_storage_limit(page, server):
    open_app(page, server)
    history = [(NOW.date() - dt.timedelta(days=days)).isoformat() for days in range(106, 6, -1)]
    seed(page, plant(history=history))
    status = card(page, "Farn").get_by_test_id("plant-status")
    card(page, "Farn").get_by_test_id("water").click()
    expect(status).to_have_text("in 7 Tagen gießen")
    assert stored(page)["history"] == [*history[1:], TODAY]
    page.get_by_role("button", name="Rückgängig").click()
    expect(status).to_have_text("heute gießen", timeout=2000)
    assert stored(page)["history"] == history


@pytest.mark.parametrize("action", ["water", "snooze", "history-remove"])
def test_successful_undo_invalidates_newer_calendar_export(page, server, action):
    open_app(page, server)
    seed(page, plant(history=["2026-11-30", "2026-12-07"]))
    other = page.context.new_page()
    open_app(other, server)
    other.evaluate("Object.defineProperty(navigator, 'canShare', { value: () => false })")
    if action == "history-remove":
        detail(page)
        page.get_by_test_id(action).first.click()
    else:
        card(page, "Farn").get_by_test_id(action).click()
    undo = page.get_by_role("button", name="Rückgängig")
    expect(undo).to_be_visible()
    other.evaluate("window.__app.reminders.exportCalendar()")
    assert page.evaluate("window.__app.store.getKV('calendarStale')") is False
    undo.click()
    wait_js(page, "() => window.__app.store.getKV('calendarStale')", timeout=3)
    saved = stored(page)
    assert saved["history"] == ["2026-11-30", "2026-12-07"]
    assert saved["lastWatered"] == "2026-12-07" and saved["snoozeUntil"] is None


def test_history_undo_rejects_replaced_history_of_same_length(page, server):
    open_app(page, server)
    seed(page, plant(history=["2026-11-23", "2026-11-30", "2026-12-07"]))
    detail(page)
    page.get_by_test_id("history-remove").last.click()
    expect(page.get_by_test_id("history-remove")).to_have_count(2)
    page.evaluate("""async uid => {
        const { store } = window.__app;
        await store.updatePlant(uid, row => { row.history[0] = '2026-11-29'; });
        await store.setKV('calendarStale', false);
    }""", UID)
    page.get_by_role("button", name="Rückgängig").click()
    # The rerender after the attempted undo reads the other write from IndexedDB.
    expect(page.get_by_test_id("history-remove").last).to_have_attribute("aria-label", re.compile(r"29\.11\."))
    assert stored(page)["history"] == ["2026-11-29", "2026-12-07"]
    assert page.evaluate("window.__app.store.getKV('calendarStale')") is False


def test_removing_last_history_entry_explains_editable_schedule_date(page, server):
    open_app(page, server)
    seed(page, plant(history=["2026-12-07"]))
    detail(page)
    page.get_by_test_id("history-remove").click()
    expect(page.get_by_text("Noch keine Gießeinträge.")).to_be_visible()
    expect(page.locator("#toast")).to_contain_text("letztes Gießdatum oben anpassbar")
    field = page.get_by_test_id("detail-last-watered")
    expect(field).to_have_value("2026-12-07")
    field.fill("2026-12-09")
    page.get_by_test_id("detail-save").click()
    expect(card(page, "Farn").get_by_test_id("plant-status")).to_have_text("in 2 Tagen gießen")
    assert stored(page)["history"] == []


@pytest.mark.parametrize("mode", ["cross-tab-lock", "same-tab-fallback", "cross-tab-fallback"])
def test_plant_writes_wait_for_import_to_finish_decoding(page, server, mode):
    open_app(page, server)
    seeded = plant()
    to_replace = plant(uid="b" * 24)
    to_delete = plant(uid="c" * 24)
    seed(page, seeded, to_replace, to_delete)
    writer = page
    if mode.startswith("cross-tab"):
        writer = page.context.new_page()
        open_app(writer, server)
    if mode != "cross-tab-lock":
        page.evaluate("Object.defineProperty(navigator, 'locks', { value: undefined })")
        if writer != page:
            writer.evaluate("Object.defineProperty(navigator, 'locks', { value: undefined })")

    page.evaluate("""({ rows, photo }) => {
        const originalDecode = HTMLImageElement.prototype.decode;
        HTMLImageElement.prototype.decode = async function () {
            await new Promise(resolve => { window.releaseDecode = resolve; });
            return originalDecode.call(this);
        };
        const backup = JSON.stringify({ format: 'pflanzen-backup', version: 2,
            plants: [{ ...rows[0], photo, room: 'Importiert' }, ...rows.slice(1)] });
        window.pendingImport = window.__app.store.importBackup(backup, new Set())
            .finally(() => { HTMLImageElement.prototype.decode = originalDecode; });
    }""", {"rows": [seeded, to_replace, to_delete], "photo": base64.b64encode(jpeg(32, 32, "green")).decode()})
    try:
        wait_js(page, "() => typeof window.releaseDecode === 'function'", timeout=5)
        writer.evaluate("""({ uid, replacement, deleteUid, today }) => {
            const { store } = window.__app;
            window.pendingWrites = Promise.all([
                store.updatePlant(uid, row => { row.lastWatered = today; row.history.push(today); }),
                store.putPlant({ ...replacement, name: 'Neue Pflanze' }),
                store.deletePlant(deleteUid),
            ]).then(() => true);
        }""", {"uid": UID, "replacement": to_replace, "deleteUid": to_delete["uid"], "today": TODAY})
        if mode == "cross-tab-lock":
            wait_js(writer, """async () => (await navigator.locks.query()).pending
                .filter(lock => lock.name === 'giesskalender-import' && lock.mode === 'shared').length === 3""",
                    timeout=5)
        elif mode == "cross-tab-fallback":
            assert writer.evaluate("window.__app.store.getKV('importLease')")["id"]
        assert stored(page)["lastWatered"] == "2026-12-07"
        assert stored(page, to_replace["uid"])["name"] == "Farn"
        assert stored(page, to_delete["uid"]) is not None
    finally:
        page.evaluate("window.releaseDecode?.()")
    assert page.evaluate("window.pendingImport") == 3
    assert writer.evaluate("window.pendingWrites") is True
    assert stored(page)["lastWatered"] == TODAY and stored(page)["room"] == "Importiert"
    assert stored(page)["history"] == [TODAY]
    assert stored(page, to_replace["uid"])["name"] == "Neue Pflanze"
    assert stored(page, to_delete["uid"]) is None
    if mode == "cross-tab-fallback":
        assert writer.evaluate("window.__app.store.getKV('importLease')") is None


def start_paused_fallback_import(page, name, *, hold_first_lease_read=False):
    page.evaluate("""({ row, photo, holdFirstLeaseRead }) => {
        Object.defineProperty(navigator, 'locks', { value: undefined });
        if (holdFirstLeaseRead) {
            const get = IDBObjectStore.prototype.get;
            window.leaseReads = 0;
            IDBObjectStore.prototype.get = function (key) {
                if (this.name === 'kv' && key === 'importLease' && ++window.leaseReads === 1) {
                    // Let IndexedDB finish the first transaction, but delay the caller's reply.
                    const tx = this.transaction;
                    const complete = tx.oncomplete;
                    tx.oncomplete = event => {
                        window.releaseLeaseRead = () => complete.call(tx, event);
                    };
                }
                return get.call(this, key);
            };
        }
        const decode = HTMLImageElement.prototype.decode;
        HTMLImageElement.prototype.decode = async function () {
            HTMLImageElement.prototype.decode = decode;
            await new Promise(resolve => { window.releaseDecode = resolve; });
            return decode.call(this);
        };
        const text = JSON.stringify({ format: 'pflanzen-backup', version: 2, plants: [{ ...row, photo }] });
        window.pendingImport = window.__app.store.importBackup(text, new Set()).then(
            count => ({ count }), error => ({ error: error.message }),
        );
    }""", {"row": plant(name=name), "photo": base64.b64encode(jpeg(32, 32, "green")).decode(),
           "holdFirstLeaseRead": hold_first_lease_read})


def test_fallback_imports_serialize_when_tabs_contend_for_the_lease(page, server):
    open_app(page, server)
    other = page.context.new_page()
    open_app(other, server)
    start_paused_fallback_import(page, "Erster Import", hold_first_lease_read=True)
    wait_js(page, "() => typeof window.releaseLeaseRead === 'function'", timeout=5)
    start_paused_fallback_import(other, "Zweiter Import", hold_first_lease_read=True)
    wait_js(other, "() => typeof window.releaseLeaseRead === 'function'", timeout=5)

    page.evaluate("window.releaseLeaseRead()")
    wait_js(page, "() => typeof window.releaseDecode === 'function'", timeout=5)
    other.evaluate("window.releaseLeaseRead()")
    try:
        # A second acquisition attempt proves the second tab saw the first tab's lease.
        wait_js(other, "() => window.leaseReads >= 2 || typeof window.releaseDecode === 'function'", timeout=5)
        assert other.evaluate("typeof window.releaseDecode") == "undefined"
        assert stored(page) is None
    finally:
        page.evaluate("window.releaseDecode()")
    assert page.evaluate("window.pendingImport") == {"count": 1}
    wait_js(other, "() => typeof window.releaseDecode === 'function'", timeout=5)
    assert stored(other)["name"] == "Erster Import"
    other.evaluate("window.releaseDecode()")
    assert other.evaluate("window.pendingImport") == {"count": 1}
    assert stored(page)["name"] == "Zweiter Import"
    assert page.evaluate("window.__app.store.getKV('importLease')") is None


def test_expired_fallback_import_leaves_other_tabs_watering_intact(page, server):
    open_app(page, server)
    seed(page, plant(history=["2026-12-07"]))
    writer = page.context.new_page()
    open_app(writer, server)
    writer.evaluate("Object.defineProperty(navigator, 'locks', { value: undefined })")
    start_paused_fallback_import(page, "Veralteter Import")
    wait_js(page, "() => typeof window.releaseDecode === 'function'", timeout=5)
    # set_system_time jumps the wall clock without firing the heartbeat timer.
    for tab in (page, writer):
        tab.clock.set_system_time(NOW + dt.timedelta(seconds=31))
    try:
        card(writer, "Farn").get_by_test_id("water").click()
        expect(card(writer, "Farn").get_by_test_id("plant-status")).to_have_text("in 7 Tagen gießen")
    finally:
        page.evaluate("window.releaseDecode()")
    result = page.evaluate("window.pendingImport")
    assert "Import unterbrochen" in result["error"]
    saved = stored(page)
    assert saved["name"] == "Farn"
    assert saved["lastWatered"] == TODAY
    assert saved["history"] == ["2026-12-07", TODAY]
    assert page.evaluate("window.__app.store.getKV('importLease')") is None


def test_legacy_reimport_keeps_omitted_fields_and_applies_explicit_nulls(page, server):
    open_app(page, server)
    seed(page, plant(**NEW_FIELDS))
    for fields, expected in [({}, NEW_FIELDS), (dict.fromkeys(NEW_FIELDS), DEFAULT_FIELDS)]:
        page.get_by_test_id("open-settings").click()
        page.get_by_test_id("import-input").set_input_files(backup_file(1, plant(name="Farn aus Backup", **fields)))
        expect(card(page, "Farn aus Backup")).to_be_visible()
        saved = stored(page)
        assert {key: saved[key] for key in NEW_FIELDS} == expected


def test_empty_import_keeps_backup_and_calendar_flags(page, server):
    open_app(page, server)
    seed(page, plant())
    page.evaluate("""async () => {
        const { store } = window.__app;
        await store.setKV('lastBackup', '2026-10-15');
        await store.setKV('calendarStale', false);
    }""")
    page.get_by_test_id("open-settings").click()
    page.get_by_test_id("import-input").set_input_files(backup_file(2))
    expect(page.locator("#toast")).to_contain_text("0 Pflanzen importiert")
    expect(card(page, "Farn")).to_be_visible()
    assert page.evaluate("""() => Promise.all([
        window.__app.store.getKV('lastBackup'), window.__app.store.getKV('calendarStale'),
    ])""") == ["2026-10-15", False]


@pytest.mark.parametrize("navigate", [False, True], ids=["model-unavailable", "stale-render"])
def test_replace_photo_without_model_preserves_old_vector_and_current_hero(page, server, navigate):
    open_app(page, server)
    old_embedding = [1] + [0] * 511
    older_ref = [0, 1] + [0] * 510
    page.evaluate("""async ({ rows, bytes, oldEmbedding, olderRef }) => {
        const photo = new Blob([new Uint8Array(bytes)], { type: 'image/jpeg' });
        for (const row of rows) {
            await window.__app.store.putPlant({ ...row, photo, embedding: oldEmbedding, refs: [olderRef] });
        }
    }""", {"rows": [plant(), plant(uid="b" * 24, name="Palme")],
           "bytes": list(jpeg(32, 24, "red")), "oldEmbedding": old_embedding, "olderRef": older_ref})
    page.reload()
    detail(page)
    page.evaluate("""(navigate) => {
        const fetch = window.fetch;
        window.fetch = (url, ...args) => String(url).endsWith('/data/text-embeddings.json')
            ? Promise.resolve(new Response(null, { status: 503 })) : fetch(url, ...args);
        if (navigate) {
            const decode = HTMLImageElement.prototype.decode;
            HTMLImageElement.prototype.decode = async function () {
                HTMLImageElement.prototype.decode = decode;
                await new Promise(resolve => { window.resumePhoto = resolve; });
                return decode.call(this);
            };
        }
    }""", navigate)
    page.get_by_test_id("detail-change-photo").set_input_files({
        "name": "new-plant.jpg", "mimeType": "image/jpeg", "buffer": jpeg(48, 36, "green"),
    })
    if navigate:
        wait_js(page, "() => typeof window.resumePhoto === 'function'", timeout=5)
        back(page)
        detail(page, "Palme")
        wait_js(page, "() => document.querySelector('.hero')?.naturalWidth === 32")
        page.evaluate("window.resumePhoto()")
    else:
        expect(page.get_by_test_id("detail-refs")).to_have_text("Vergleichsfotos: 2 – Titelbild aktualisiert ✓")
        wait_js(page, "() => document.querySelector('.hero')?.naturalWidth === 48")

    wait_js(page, f"async () => (await window.__app.store.getPlant('{UID}')).embedding === null", timeout=5)
    assert stored(page)["refs"] == [older_ref, old_embedding]
    if navigate:
        assert page.locator(".hero").evaluate("async img => (await fetch(img.src)).ok")
        expect(page.locator("#toast")).not_to_contain_text("Titelbild aktualisiert")
        back(page)
        detail(page)
        wait_js(page, "() => document.querySelector('.hero')?.naturalWidth === 48")


def list_view_text_nodes(page):
    """Bare text placed directly in <main>; the views only ever add elements there."""
    return page.locator("main").evaluate(
        "el => [...el.childNodes].filter(n => n.nodeType === Node.TEXT_NODE).map(n => n.data).filter(t => t.trim())")


@pytest.mark.parametrize("rows", [(), (plant(),), (plant(room="Küche"),)], ids=["empty", "plant", "room"])
def test_list_view_omits_absent_sections_instead_of_printing_null(page, server, rows):
    open_app(page, server)
    if rows:
        seed(page, *rows)
    assert list_view_text_nodes(page) == []
    expect(page.locator("main")).not_to_contain_text("null")
    assert_clean(page, server)
