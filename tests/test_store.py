"""Regression tests for validation, restore, and IndexedDB errors."""
import pytest


@pytest.fixture
def store(page, server):
    page.goto(server + "/app/index.html")
    page.get_by_test_id("summary").wait_for()
    return lambda fn: page.evaluate(f"""async () => {{
        const store = window.__app.store;
        const plant = {{ uid: 'a'.repeat(24), name: 'Farn', lastWatered: '2024-02-29' }};
        const backup = (...plants) => JSON.stringify({{ format: 'pflanzen-backup', version: 1, plants }});
        return ({fn})(store, plant, backup);
    }}""")


def test_validate_real_calendar_dates_and_field_types(store):
    result = store("""(store, plant) => {
        const invalid = [
            { uid: [plant.uid] },
            { speciesId: ['monstera'] },
            { customInterval: [7] },
            { lastWatered: ['2024-02-29'] },
            { lastWatered: '2026-02-29' },
            { lastWatered: '2026-04-31' },
        ];
        const rejected = invalid.map(patch => {
            try { store.validatePlant({ ...plant, ...patch }); return false; }
            catch { return true; }
        });
        const { history } = store.validatePlant({
            ...plant, history: ['2024-02-29', '2026-04-31', ['2024-02-28']],
        });
        return { rejected, history };
    }""")
    assert all(result["rejected"])
    assert result["history"] == ["2024-02-29"]


def test_import_updates_metadata_and_keeps_local_media(store):
    result = store("""async (store, plant, backup) => {
        await store.putPlant({
            ...plant, speciesId: 'monstera',
            photo: new Blob(['local image bytes'], { type: 'image/jpeg' }),
            embedding: Array(512).fill(0.25),
        });
        const n = await store.importBackup(backup({
            ...plant, name: 'Umbenannt', speciesId: 'monstera',
        }), new Set(['monstera']));
        const same = await store.getPlant(plant.uid);
        await store.importBackup(backup({ ...plant, speciesId: 'unbekannt' }), new Set());
        const changed = await store.getPlant(plant.uid);
        return [n, same.name, same.photo.type, await same.photo.text(), same.embedding.length,
                changed.speciesId, changed.embedding, await changed.photo.text()];
    }""")
    assert result == [1, "Umbenannt", "image/jpeg", "local image bytes", 512, None, None, "local image bytes"]


def test_import_rejects_duplicate_ids_before_writing(store):
    result = store("""async (store, plant, backup) => {
        try {
            await store.importBackup(backup(plant, { ...plant, name: 'Doppelt' }), new Set());
            return null;
        } catch (error) {
            return [error.message, (await store.listPlants()).length];
        }
    }""")
    assert result == ["Doppelte Pflanzen-ID", 0]


def test_import_rolls_back_first_write_when_transaction_aborts(store):
    result = store("""async (store, plant, backup) => {
        await store.putPlant(plant);
        const original = IDBObjectStore.prototype.put;
        const secondUid = 'b'.repeat(24);
        await store.putPlant({ ...plant, uid: secondUid, name: 'Aloe' });
        IDBObjectStore.prototype.put = function (row) {
            return row.uid === secondUid ? this.add(row) : original.call(this, row);
        };
        let error;
        try {
            await store.importBackup(backup(
                { ...plant, name: 'Umbenannt' },
                { ...plant, uid: secondUid },
            ), new Set());
        } catch (e) { error = e.message; }
        finally { IDBObjectStore.prototype.put = original; }
        return [error, (await store.getPlant(plant.uid))?.name,
                (await store.getPlant(secondUid))?.name];
    }""")
    assert result[0]
    assert result[1:] == ["Farn", "Aloe"]


def test_request_failure_rejects_once_and_database_stays_usable(store, page):
    result = store("""async (store) => {
        await store.setKV('test', 'original');
        const put = IDBObjectStore.prototype.put;
        IDBObjectStore.prototype.put = IDBObjectStore.prototype.add;
        let error;
        try { await store.setKV('test', 'overwrite'); }
        catch (e) { error = e.name; }
        finally { IDBObjectStore.prototype.put = put; }
        return [error, await store.getKV('test')];
    }""")
    assert result == ["ConstraintError", "original"]
    assert page.errors == []


def test_database_open_can_retry(store):
    result = store("""async () => {
        const isolated = await import('/app/js/store.js?open-retry');
        const open = indexedDB.open;
        let firstError;
        indexedDB.open = () => { throw new Error('Open failed'); };
        try { await isolated.listPlants(); }
        catch (e) { firstError = e.message; }
        finally { indexedDB.open = open; }
        return [firstError, await isolated.listPlants()];
    }""")
    assert result == ["Open failed", []]
