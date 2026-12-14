"""Own plant database: recognise *which of her plants* a new photo shows, learn from confirmations,
correct the species later, and move the database between devices (backup with photos)."""
import base64
import io
import json
import re

from PIL import Image, ImageEnhance, ImageOps
from playwright.sync_api import expect

from conftest import FIXTURES
from test_e2e import MODEL_TIMEOUT, add_plant, assert_clean, card, open_app


def variant(tmp_path, name, crop=0.75, mirror=True, bright=1.15):
    """A different-looking photo of the same plant: crop, mirror, brightness."""
    im = Image.open(FIXTURES / f"{name}.jpg").convert("RGB")
    w, h = im.size
    cw, ch = int(w * crop), int(h * crop)
    im = im.crop(((w - cw) // 2, (h - ch) // 3, (w - cw) // 2 + cw, (h - ch) // 3 + ch))
    if mirror:
        im = ImageOps.mirror(im)
    im = ImageEnhance.Brightness(im).enhance(bright)
    out = tmp_path / f"{name}-variant.jpg"
    im.save(out, quality=85)
    return out


def seed(page, *photos):
    for photo, species in photos:
        add_plant(page, photo=photo, species=species)


def test_find_my_plant_by_photo_and_learn(page, server, tmp_path):
    open_app(page, server)
    seed(page, ("IMG_8867", "pilea"), ("IMG_8879", "aloe"), ("IMG_8885", "ficus_elastica"))
    page.get_by_test_id("find-plant").click()
    expect(page.get_by_test_id("find-status")).to_contain_text("3 gespeicherten Pflanzen")
    page.get_by_test_id("find-photo-input").set_input_files(str(variant(tmp_path, "IMG_8879")))
    expect(page.get_by_test_id("find-candidate").first).to_be_visible(timeout=MODEL_TIMEOUT)
    expect(page.get_by_test_id("find-status")).to_have_text("Das ist deine „Aloe“.")
    expect(page.get_by_test_id("find-candidate").first.get_by_test_id("find-name")).to_have_text("Aloe")
    page.get_by_test_id("find-candidate").first.get_by_test_id("find-water").click()
    expect(card(page, "Aloe").get_by_test_id("plant-status")).to_have_text("in 28 Tagen gießen")
    # the confirmed photo was learned as an extra reference
    card(page, "Aloe").locator(".card-main").click()
    expect(page.get_by_test_id("detail-refs")).to_have_text("Vergleichsfotos: 2")
    assert_clean(page, server)


def test_add_flow_warns_about_existing_plant(page, server, tmp_path):
    open_app(page, server)
    seed(page, ("IMG_8867", "pilea"), ("IMG_8888", "calathea"))
    page.get_by_test_id("add-plant").click()
    page.get_by_test_id("photo-input").set_input_files(str(variant(tmp_path, "IMG_8867")))
    expect(page.get_by_test_id("own-match")).to_contain_text("Ufopflanze", timeout=MODEL_TIMEOUT)
    page.get_by_test_id("own-match-water").click()
    expect(page.get_by_test_id("plant-card")).to_have_count(2)  # no duplicate created
    assert_clean(page, server)


def test_unknown_photo_offers_new_plant(page, server):
    open_app(page, server)
    seed(page, ("IMG_8867", "pilea"))
    page.get_by_test_id("find-plant").click()
    page.get_by_test_id("find-photo-input").set_input_files(str(FIXTURES / "IMG_8870.jpg"))  # geranium, not saved
    expect(page.get_by_test_id("find-new")).to_be_visible(timeout=MODEL_TIMEOUT)
    expect(page.get_by_test_id("find-status")).not_to_contain_text("Das ist deine")
    page.get_by_test_id("find-new").click()
    expect(page.get_by_test_id("suggestion").first).to_be_visible(timeout=MODEL_TIMEOUT)  # photo handed over
    assert_clean(page, server)


def test_correct_species_later(page, server):
    open_app(page, server)
    add_plant(page, species="maranta", last="2026-12-14")  # recognised wrongly as Maranta
    card(page, "Pfeilwurz (Maranta)").locator(".card-main").click()
    page.get_by_test_id("detail-species").select_option("calathea")
    expect(page.get_by_test_id("detail-interval")).to_have_value("7")
    page.get_by_test_id("detail-save").click()
    c = card(page, "Korbmarante (Calathea)")
    expect(c).to_be_visible()  # default name follows the corrected species
    expect(c.get_by_test_id("plant-status")).to_have_text("in 7 Tagen gießen")
    assert_clean(page, server)


def exif_jpeg_b64():
    """A JPEG that carries an EXIF block with GPS – must be stripped on import."""
    im = Image.new("RGB", (32, 32), (40, 120, 60))
    exif = Image.Exif()
    exif[0x8825] = {2: (52.0, 31.0, 0.0), 1: "N"}  # GPS IFD
    buf = io.BytesIO()
    im.save(buf, "JPEG", exif=exif.tobytes())
    data = buf.getvalue()
    assert b"Exif" in data
    return base64.b64encode(data).decode()


def test_full_backup_roundtrip_and_hostile_photos(page, server, tmp_path):
    open_app(page, server)
    seed(page, ("IMG_8885", "ficus_elastica"))
    page.get_by_test_id("open-settings").click()
    with page.expect_download() as d:
        page.get_by_test_id("export-backup-full").click()
    data = json.loads(open(d.value.path(), encoding="utf-8").read())
    assert data["version"] == 2 and data["plants"][0]["photo"] and len(data["plants"][0]["embedding"]) == 512
    page.evaluate("async () => { for (const p of await window.__app.store.listPlants()) await window.__app.store.deletePlant(p.uid); }")
    f = tmp_path / "full.json"
    f.write_text(json.dumps(data))
    page.get_by_test_id("import-input").set_input_files(str(f))
    expect(card(page, "Gummibaum").locator("img")).to_have_count(1)  # photo restored
    restored = page.evaluate("async () => { const [p] = await window.__app.store.listPlants(); return [p.photo.type, p.embedding.length]; }")
    assert restored == ["image/jpeg", 512]

    # GPS metadata inside an imported photo is removed
    uid = "d" * 24
    f2 = tmp_path / "exif.json"
    f2.write_text(json.dumps({"format": "pflanzen-backup", "version": 2, "plants": [
        {"uid": uid, "name": "Exif", "lastWatered": "2026-12-01", "photo": exif_jpeg_b64()}]}))
    page.get_by_test_id("open-settings").click()
    page.get_by_test_id("import-input").set_input_files(str(f2))
    expect(card(page, "Exif")).to_be_visible()
    has_exif = page.evaluate("""async (uid) => {
        const p = await window.__app.store.getPlant(uid);
        const b = new Uint8Array(await p.photo.arrayBuffer());
        return new TextDecoder('latin1').decode(b).includes('Exif');
    }""", uid)
    assert has_exif is False

    # non-JPEG payloads and out-of-range vectors are rejected without side effects
    hostile = [
        {"uid": "e" * 24, "name": "Svg", "lastWatered": "2026-12-01", "photo": base64.b64encode(b"<svg onload=alert(1)>").decode()},
        {"uid": "f" * 24, "name": "Bad", "lastWatered": "2026-12-01", "photo": "@@not-base64@@"},
    ]
    for i, plant in enumerate(hostile):
        fh = tmp_path / f"h{i}.json"
        fh.write_text(json.dumps({"format": "pflanzen-backup", "version": 2, "plants": [plant]}))
        page.get_by_test_id("open-settings").click()
        page.get_by_test_id("import-input").set_input_files(str(fh))
        expect(page.locator("#toast")).to_contain_text(re.compile("Ungültiges Foto"))
        page.get_by_role("button", name="Zurück").click()
    expect(page.get_by_test_id("plant-card")).to_have_count(2)
    bogus = page.evaluate("""() => window.__app.store.validatePlant({uid: 'a'.repeat(24), name: 'x', lastWatered: '2026-12-01',
        embedding: Array(512).fill(5), refs: [Array(512).fill(0.01), Array(3).fill(0)]})""")
    assert bogus["embedding"] is None and len(bogus["refs"]) == 1
    assert_clean(page, server)


def test_detail_save_keeps_photo_learned_meanwhile(page, server):
    """Regression (Codex, high): learning a photo in the detail view and then pressing Save must not erase it."""
    open_app(page, server)
    add_plant(page, species="pilea", last="2026-12-14")  # plant without photo
    card(page, "Ufopflanze").locator(".card-main").click()
    page.get_by_test_id("detail-add-photo").set_input_files(str(FIXTURES / "IMG_8867.jpg"))
    expect(page.get_by_test_id("detail-refs")).to_contain_text("gespeichert", timeout=MODEL_TIMEOUT)
    page.get_by_test_id("detail-name").fill("Ufopflanze Fenster")
    page.get_by_test_id("detail-save").click()
    c = card(page, "Ufopflanze Fenster")
    expect(c.locator("img")).to_have_count(1)
    emb = page.evaluate("async () => (await window.__app.store.listPlants())[0].embedding?.length")
    assert emb == 512
    assert_clean(page, server)


def test_undo_does_not_overwrite_later_changes(page, server):
    open_app(page, server)
    add_plant(page, species="pilea", last="2026-12-01")
    card(page, "Ufopflanze").get_by_test_id("water").click()
    expect(page.get_by_role("button", name="Rückgängig")).to_be_visible()
    # meanwhile the plant gets renamed
    page.evaluate("async () => { const [p] = await window.__app.store.listPlants(); await window.__app.store.updatePlant(p.uid, d => { d.name = 'Ufo neu'; }); }")
    page.get_by_role("button", name="Rückgängig").click()
    expect(card(page, "Ufo neu").get_by_test_id("plant-status")).to_have_text("überfällig seit 1 Tag")
    assert_clean(page, server)
