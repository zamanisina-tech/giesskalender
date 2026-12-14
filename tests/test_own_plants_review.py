"""Regression coverage and an optional private-fixture own-plant benchmark."""

import base64
import io
import json
import random
from collections import Counter
from pathlib import Path

import pytest
from PIL import Image, ImageChops, ImageEnhance, ImageOps, ImageStat

from conftest import FIXTURES, LABELS, wait_js
from test_e2e import MODEL_TIMEOUT, assert_clean, open_app

STARTER_DB = Path.home() / "Downloads" / "giesskalender-meine-pflanzen.json"


def thumbnail(image):
    return image.convert("RGB").resize((32, 32))


def fixture_names(backup):
    # Establish ground truth from the original photos, independently of CLIP and
    # of backup/IndexedDB ordering. The backup uses a slightly different JPEG quality.
    originals = {}
    for plant in backup["plants"]:
        with Image.open(io.BytesIO(base64.b64decode(plant["photo"]))) as image:
            originals[plant["name"]] = thumbnail(image)
    names = {}
    for stem in LABELS:
        with Image.open(FIXTURES / f"{stem}.jpg") as image:
            fixture = thumbnail(image)
        distances = sorted(
            (sum(ImageStat.Stat(ImageChops.difference(fixture, photo)).mean), name)
            for name, photo in originals.items()
        )
        assert distances[0][0] < 2 and distances[1][0] > 20
        names[stem] = distances[0][1]
    assert len(set(names.values())) == len(originals) == 22
    return names


def center_crop(image, fraction):
    width, height = image.size
    x, y = round(width * (1 - fraction) / 2), round(height * (1 - fraction) / 2)
    return image.crop((x, y, width - x, height - y))


def variants(image, crop, angle, brightness):
    yield "crop", center_crop(image, crop)
    # Drop the blank corners introduced by rotation.
    yield "rotation", center_crop(image.rotate(angle, Image.Resampling.BICUBIC), 0.72)
    yield "mirror", ImageOps.mirror(image)
    yield "brightness", ImageEnhance.Brightness(image).enhance(brightness)


@pytest.mark.skipif(not STARTER_DB.is_file(), reason="Private starter backup is unavailable")
@pytest.mark.parametrize("start,stop", [(0, 4), (4, 8), (8, 12), (12, 16), (16, 20), (20, 22)])
def test_private_own_plant_benchmark(page, server, tmp_path, start, stop):
    # Independent browser contexts bound the resources retained by the Find
    # view and the model. This measures accuracy rather than session endurance.
    if any(not (FIXTURES / f"{stem}.jpg").is_file() for stem in LABELS):
        pytest.skip("Private fixture photos are unavailable")
    names = fixture_names(json.loads(STARTER_DB.read_text(encoding="utf-8")))
    rng = random.Random(42)
    transforms = [(rng.uniform(0.60, 0.85), rng.choice((-15, 15)), rng.uniform(0.7, 1.3)) for _ in names]
    open_app(page, server)
    page.get_by_test_id("open-settings").click()
    page.get_by_test_id("import-input").set_input_files(str(STARTER_DB))
    page.get_by_test_id("find-plant").click()
    file = page.get_by_test_id("find-photo-input")
    candidates = page.get_by_test_id("find-name")
    counts = Counter()
    for (stem, expected), params in zip(list(names.items())[start:stop], transforms[start:stop]):
        if counts["total"]:
            page.get_by_role("button", name="Zurück").click()
            page.get_by_test_id("find-plant").click()
        with Image.open(FIXTURES / f"{stem}.jpg") as original:
            for kind, variant in variants(original.convert("RGB"), *params):
                path = tmp_path / f"{stem}-{kind}.jpg"
                variant.save(path, quality=85)
                previous = page.evaluate("document.querySelector('.preview img')?.src ?? null")
                file.set_input_files(str(path))
                wait_js(page, f"""() =>
                    document.querySelector('.preview img')?.src !== {json.dumps(previous)}
                    && document.querySelectorAll('[data-testid=find-candidate]').length === 3
                """, timeout=MODEL_TIMEOUT / 1000)
                top = candidates.all_text_contents()
                confident = page.get_by_test_id("find-candidate").first.evaluate(
                    "(card) => card.classList.contains('best')"
                )
                counts["total"] += 1
                counts["top1"] += top[0] == expected
                counts["top3"] += expected in top
                counts["confident"] += confident
                counts["correct_confident"] += confident and top[0] == expected
    print(f"{page.context.browser.browser_type.name} own-plant benchmark [{start}:{stop}]: {dict(counts)}")
    assert counts["total"] == 4 * (stop - start)
    assert_clean(page, server)


def as_base64(data):
    return base64.b64encode(data).decode("ascii")


def jpeg(*, progressive=False):
    output = io.BytesIO()
    Image.new("RGB", (32, 32), (40, 100, 150)).save(output, "JPEG", progressive=progressive)
    return output.getvalue()


def test_v2_validates_jpeg_and_sanitizes_later_scans(page, server):
    open_app(page, server)
    original = jpeg(progressive=True)
    second_scan = original.index(b"\xff\xda", original.index(b"\xff\xda") + 2)
    comment = b"between scans"
    segment = b"\xff\xfe" + (len(comment) + 2).to_bytes(2, "big") + comment
    later_metadata = original[:second_scan] + segment + original[second_scan:] + b"trailing metadata"
    oversized = bytearray(original)
    frame = original.index(b"\xff\xc2")
    oversized[frame + 7:frame + 9] = (8192).to_bytes(2, "big")
    invalid = [b"\xff\xd8\xff\xd9", original[:-2], bytes(oversized)]
    result = page.evaluate("""async ({ valid, invalid }) => {
        const { store } = window.__app;
        const row = { uid: 'a'.repeat(24), name: 'Farn', lastWatered: '2026-12-01' };
        const backup = (...plants) => JSON.stringify({ format: 'pflanzen-backup', version: 2, plants });
        await store.importBackup(backup({ ...row, photo: valid }), new Set());
        const rejected = [];
        for (const photo of [...invalid, 'a', 'AAAA====']) {
            try {
                await store.importBackup(backup(
                    { ...row, name: 'Umbenannt' },
                    { ...row, uid: 'b'.repeat(24), photo },
                ), new Set());
                rejected.push(false);
            } catch (e) {
                rejected.push(e.message === 'Ungültiges Foto');
            }
        }
        const rows = await store.listPlants();
        return [rejected, rows.map(p => p.name), JSON.parse(await store.exportBackup({full: true})).plants[0].photo];
    }""", {"valid": as_base64(later_metadata), "invalid": [as_base64(b) for b in invalid]})
    assert result == [[True] * 5, ["Farn"], as_base64(original)]
    assert_clean(page, server)


def test_v2_roundtrip_restores_refs_without_photo_and_caps_learning(page, server):
    open_app(page, server)
    result = page.evaluate("""async () => {
        const { store } = window.__app;
        const plant = { uid: 'a'.repeat(24), name: 'Farn', lastWatered: '2026-12-01' };
        const vector = (index) => Array.from({ length: 512 }, (_, i) => Number(i === index));
        const refs = [...Array.from({ length: 20 }, (_, i) => vector(i)), Array(512).fill(0), ['bad']];
        const backup = (entry) => JSON.stringify({ format: 'pflanzen-backup', version: 2, plants: [entry] });
        const supplied = JSON.parse('{"__proto__":{"polluted":true}}');
        await store.importBackup(backup({ ...supplied, ...plant, refs, embedding: Array(512).fill(0) }), new Set());
        const original = JSON.parse(await store.exportBackup({ full: true }));
        await store.putPlant({ ...plant, embedding: vector(100), refs: [vector(101)] });
        await store.importBackup(JSON.stringify(original), new Set());
        const restored = await store.getPlant(plant.uid);
        const indices = store.plantRefs(restored).map(ref => ref.indexOf(1));
        await store.importBackup(backup({ ...plant, embedding: null, refs: [] }), new Set());
        const empty = await store.getPlant(plant.uid);
        const normalized = await store.putPlant({ ...plant, embedding: Array(512).fill(0.25) });
        return [indices, restored.photo, restored.embedding, Object.hasOwn(restored, '__proto__'),
                Object.prototype.polluted === undefined, empty.refs, Math.hypot(...normalized.embedding)];
    }""")
    assert result == [list(range(8, 20)), None, None, False, True, [], pytest.approx(1)]
    assert_clean(page, server)


def test_rank_own_plants_normalizes_before_centering_and_uses_plant_margin(page, server):
    open_app(page, server)
    result = page.evaluate("""async () => {
        const { rankOwnPlants } = await import('/app/js/classifier.js');
        const center = [0.2, 0];
        const query = [0, 1];
        const original = { uid: 'same', refs: [[0, 0.1], [0, 1]] };
        const empty = { uid: 'empty', refs: [] };
        const invalid = { uid: 'invalid', refs: [[0, 0], [1]] };
        const tie = { uid: 'tie', refs: [[0, 1]] };
        return [
            rankOwnPlants(query, [original, empty, invalid], center),
            rankOwnPlants(query, [original, tie], center),
            rankOwnPlants([0, 0], [original], center),
            rankOwnPlants([1, 0], [{ uid: 'opposite', refs: [[-1, 0]] }], [0, 0]),
        ];
    }""")
    best, tie, empty, opposite = result
    assert best["confident"] and [entry["uid"] for entry in best["ranked"]] == ["same"]
    assert best["ranked"][0]["score"] == pytest.approx(1)
    assert not tie["confident"] and len(tie["ranked"]) == 2
    assert empty == {"ranked": [], "confident": False}
    assert opposite == {"ranked": [{"uid": "opposite", "score": -1}], "confident": False}
    assert_clean(page, server)


def test_match_center_retries_and_suppresses_uncalibrated_confidence(page, server):
    open_app(page, server)
    fallback, retried = page.evaluate("""async () => {
        const { matchOwnPlants } = await import('/app/js/classifier.js');
        const vec = [1, ...Array(511).fill(0)];
        const db = [{ uid: 'same', refs: [vec] }];
        const fetch = window.fetch;
        let fallback;
        try {
            window.fetch = (url, ...args) => String(url).endsWith('/data/match-center.json')
                ? Promise.resolve(new Response(null, { status: 503 })) : fetch(url, ...args);
            fallback = await matchOwnPlants(vec, db);
        } finally {
            window.fetch = fetch;
        }
        return [fallback, await matchOwnPlants(vec, db)];
    }""")
    assert fallback["ranked"][0]["uid"] == "same"
    assert not fallback["confident"]
    assert retried["confident"]
    assert_clean(page, server)


def test_plan_backup_uses_utf8_size_limit(page, server):
    open_app(page, server)
    rejected = page.evaluate("""async () => {
        const { store } = window.__app;
        const text = JSON.stringify({ format: 'pflanzen-backup', version: 1, plants: [],
                                      padding: '🌱'.repeat(500001) });
        try { await store.importBackup(text, new Set()); }
        catch (e) { return e.message; }
    }""")
    assert rejected == "Datei zu groß"
    assert_clean(page, server)
