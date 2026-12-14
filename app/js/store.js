// Local persistence (IndexedDB). All data stays on the device.

const DB_NAME = 'pflanzen';
const DB_VERSION = 1;
let dbp;

function db() {
  if (!dbp) {
    const opening = new Promise((resolve, reject) => {
      const req = indexedDB.open(DB_NAME, DB_VERSION);
      req.onupgradeneeded = () => {
        const d = req.result;
        if (!d.objectStoreNames.contains('plants')) d.createObjectStore('plants', { keyPath: 'uid' });
        if (!d.objectStoreNames.contains('kv')) d.createObjectStore('kv');
      };
      req.onsuccess = () => {
        const d = req.result;
        d.onversionchange = () => {
          d.close();
          if (dbp === opening) dbp = undefined;
        };
        resolve(d);
      };
      req.onerror = () => reject(req.error);
    });
    dbp = opening;
    opening.catch(() => { if (dbp === opening) dbp = undefined; });
  }
  return dbp;
}

async function tx(store, mode, fn) {
  const d = await db();
  return new Promise((resolve, reject) => {
    const t = d.transaction(store, mode);
    let request;
    let error;
    t.oncomplete = () => resolve(request?.result);
    t.onabort = () => reject(error || t.error || new Error('Datenbanktransaktion abgebrochen'));
    try {
      request = fn(t.objectStore(store));
    } catch (e) {
      error = e;
      t.abort();
    }
  });
}

// Photos are stored as {type, bytes: ArrayBuffer}: Safari cannot store Blobs in IndexedDB in
// private/ephemeral sessions. The rest of the app only ever sees Blobs.
const hydrate = (p) => (p && p.photo && !(p.photo instanceof Blob) && p.photo.bytes
  ? { ...p, photo: new Blob([p.photo.bytes], { type: p.photo.type }) } : p);

export const listPlants = () => tx('plants', 'readonly', (s) => s.getAll()).then((a) => a.map(hydrate));
export const getPlant = (uid) => tx('plants', 'readonly', (s) => s.get(uid)).then(hydrate);
export const putPlant = async (p) => {
  const v = validatePlant(p); // throws before the transaction starts
  const row = v.photo ? { ...v, photo: { type: v.photo.type, bytes: await v.photo.arrayBuffer() } } : v;
  await tx('plants', 'readwrite', (s) => s.put(row));
  return v;
};
export const deletePlant = (uid) => tx('plants', 'readwrite', (s) => s.delete(uid));
export const getKV = (k, def = null) => tx('kv', 'readonly', (s) => s.get(k)).then((v) => (v === undefined ? def : v));
export const setKV = (k, v) => tx('kv', 'readwrite', (s) => s.put(v, k));

export function newUid() {
  const b = crypto.getRandomValues(new Uint8Array(12));
  return Array.from(b, (x) => x.toString(16).padStart(2, '0')).join('');
}

const UID_RE = /^[a-f0-9]{24}$/;
const SPECIES_RE = /^[a-z_]{2,40}$/;
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

function validDate(value) {
  if (typeof value !== 'string' || !DATE_RE.test(value) || value.startsWith('0000-')) return false;
  const date = new Date(value);
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value;
}

/** Strict schema check – used for every write and for backup imports (untrusted input). */
export function validatePlant(p) {
  if (!p || typeof p !== 'object') throw new Error('Ungültige Pflanze');
  const name = typeof p.name === 'string' ? p.name.replace(/[\u0000-\u001f\u007f]/g, '').trim().slice(0, 60) : '';
  if (!name) throw new Error('Name fehlt');
  if (typeof p.uid !== 'string' || !UID_RE.test(p.uid)) throw new Error('Ungültige ID');
  if (p.speciesId != null && (typeof p.speciesId !== 'string' || !SPECIES_RE.test(p.speciesId))) throw new Error('Ungültige Art');
  if (!validDate(p.lastWatered)) throw new Error('Ungültiges Datum');
  if (p.customInterval != null && typeof p.customInterval !== 'number') throw new Error('Intervall muss eine Zahl sein');
  const ci = p.customInterval == null ? null : Math.round(p.customInterval);
  if (ci !== null && !(ci >= 1 && ci <= 90)) throw new Error('Intervall muss zwischen 1 und 90 Tagen liegen');
  const history = Array.isArray(p.history) ? p.history.filter(validDate).slice(-100) : [];
  let embedding = null;
  if ((Array.isArray(p.embedding) || ArrayBuffer.isView(p.embedding)) && p.embedding.length === 512) {
    const arr = Array.from(p.embedding);
    if (arr.every(Number.isFinite)) embedding = arr;
  }
  const photo = p.photo instanceof Blob && /^image\/(jpeg|png|webp)$/.test(p.photo.type) && p.photo.size < 5e6 ? p.photo : null;
  return {
    uid: p.uid, name, speciesId: p.speciesId ?? null, customInterval: ci, lastWatered: p.lastWatered,
    history, embedding, photo, createdAt: typeof p.createdAt === 'string' ? p.createdAt.slice(0, 30) : new Date().toISOString(),
  };
}

export function toISODate(d) {
  const x = new Date(d);
  return `${String(x.getFullYear()).padStart(4, '0')}-${String(x.getMonth() + 1).padStart(2, '0')}-${String(x.getDate()).padStart(2, '0')}`;
}

/** Backup export (without photos/embeddings to keep it small and private). */
export async function exportBackup() {
  const plants = (await listPlants()).map(({ photo, embedding, ...rest }) => rest);
  return JSON.stringify({ format: 'pflanzen-backup', version: 1, plants }, null, 2);
}

/** Backup import – treats the file as untrusted input. Returns number of imported plants. */
export async function importBackup(text, knownSpecies) {
  if (typeof text !== 'string' || text.length > 2e6 || new TextEncoder().encode(text).length > 2e6) throw new Error('Datei zu groß');
  let data;
  try { data = JSON.parse(text); } catch { throw new Error('Keine gültige Backup-Datei'); }
  if (!data || data.format !== 'pflanzen-backup' || data.version !== 1 || !Array.isArray(data.plants)) {
    throw new Error('Keine gültige Backup-Datei');
  }
  if (data.plants.length > 500) throw new Error('Zu viele Einträge');
  const seen = new Set();
  const valid = data.plants.map((p) => {
    const v = validatePlant({ ...p, photo: null, embedding: null });
    if (seen.has(v.uid)) throw new Error('Doppelte Pflanzen-ID');
    seen.add(v.uid);
    if (v.speciesId && !knownSpecies.has(v.speciesId)) v.speciesId = null;
    return v;
  });
  if (valid.length) await tx('plants', 'readwrite', (s) => {
    for (const p of valid) {
      const get = s.get(p.uid);
      get.onsuccess = () => {
        const existing = get.result;
        s.put({
          ...p,
          photo: existing?.photo ?? null,
          embedding: existing && existing.speciesId === p.speciesId ? existing.embedding ?? null : null,
        });
      };
    }
  });
  return valid.length;
}
