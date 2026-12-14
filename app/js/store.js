// Local persistence (IndexedDB). All data stays on the device.
import { stripJpegMetadata } from './jpeg.js';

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

function txStores(stores, mode, fn) {
  return db().then((d) => new Promise((resolve, reject) => {
    const t = d.transaction(stores, mode);
    let request;
    let error;
    t.oncomplete = () => resolve(request?.result);
    t.onabort = () => reject(error || t.error || new Error('Datenbanktransaktion abgebrochen'));
    try {
      request = fn(t);
    } catch (e) {
      error = e;
      t.abort();
    }
  }));
}

async function tx(store, mode, fn) {
  return txStores(store, mode, (t) => fn(t.objectStore(store)));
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
  await withPlantWriteLock(() => tx('plants', 'readwrite', (s) => s.put(row)));
  return v;
};
export const deletePlant = (uid) => withPlantWriteLock(() => tx('plants', 'readwrite', (s) => s.delete(uid)));

/**
 * Read-modify-write of ONE plant inside a single readwrite transaction, so concurrent actions
 * (water, undo, learn a photo, save the detail form) never overwrite each other with stale copies.
 * `mutate(draft)` edits plain fields (not the photo) and may return false to skip.
 * `photo` (Blob) replaces the photo. Returns the saved plant (with Blob photo) or null if the
 * plant no longer exists (deleted meanwhile) or the mutation was skipped.
 */
export async function updatePlant(uid, mutate, { photo } = {}) {
  const photoRow = photo ? { type: photo.type, bytes: await photo.arrayBuffer() } : undefined;
  let saved = null;
  let failure = null;
  try {
    await withPlantWriteLock(() => tx('plants', 'readwrite', (s) => {
      const get = s.get(uid);
      get.onsuccess = () => {
        try {
          const raw = get.result;
          if (!raw) return;
          const draft = { ...raw, history: [...(raw.history || [])], refs: [...(raw.refs || [])] };
          delete draft.photo;
          if (mutate(draft) === false) return;
          const v = validatePlant(
            { ...draft, uid: raw.uid, photo: null },
            { allowFutureFertilized: draft.lastFertilized === raw.lastFertilized },
          );
          const row = { ...v, photo: photoRow !== undefined ? photoRow : raw.photo ?? null };
          s.put(row);
          saved = hydrate(row);
        } catch (e) {
          failure = e;
          s.transaction.abort();
        }
      };
      return get;
    }));
  } catch (e) {
    throw failure || e;
  }
  return saved;
}
export const getKV = (k, def = null) => tx('kv', 'readonly', (s) => s.get(k)).then((v) => (v === undefined ? def : v));
export const setKV = (k, v) => tx('kv', 'readwrite', (s) => s.put(v, k));

export function newUid() {
  const b = crypto.getRandomValues(new Uint8Array(12));
  return Array.from(b, (x) => x.toString(16).padStart(2, '0')).join('');
}

const UID_RE = /^[a-f0-9]{24}$/;
const SPECIES_RE = /^[a-z_]{2,40}$/;
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

export const MAX_REFS = 12;

function validVector(v) {
  if (!(Array.isArray(v) || ArrayBuffer.isView(v)) || v.length !== 512) return null;
  const arr = Array.from(v);
  if (!arr.every((x) => typeof x === 'number' && Number.isFinite(x) && Math.abs(x) <= 1)) return null;
  const norm = Math.hypot(...arr);
  if (norm < Number.EPSILON) return null;
  // Preserve unit CLIP vectors as stored. Legacy non-unit vectors also feed species kNN.
  return Math.abs(norm - 1) <= 1e-6 ? arr : arr.map((x) => x / norm);
}

/** All reference embeddings of a plant (main photo first). */
export function plantRefs(p) {
  return [p.embedding, ...(p.refs || [])].filter(Boolean);
}

function validDate(value) {
  if (typeof value !== 'string' || !DATE_RE.test(value) || value.startsWith('0000-')) return false;
  const date = new Date(value);
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value;
}

/** Strict schema check – used for every write and for backup imports (untrusted input). */
export function validatePlant(p, { allowFutureFertilized = false } = {}) {
  if (!p || typeof p !== 'object') throw new Error('Ungültige Pflanze');
  const name = typeof p.name === 'string' ? p.name.replace(/[\u0000-\u001f\u007f]/g, '').trim().slice(0, 60) : '';
  if (!name) throw new Error('Name fehlt');
  if (typeof p.uid !== 'string' || !UID_RE.test(p.uid)) throw new Error('Ungültige ID');
  if (p.speciesId != null && (typeof p.speciesId !== 'string' || !SPECIES_RE.test(p.speciesId))) throw new Error('Ungültige Art');
  if (!validDate(p.lastWatered)) throw new Error('Ungültiges Datum');
  if (p.customInterval != null && (typeof p.customInterval !== 'number' || !Number.isFinite(p.customInterval))) throw new Error('Intervall muss eine Zahl sein');
  const ci = p.customInterval == null ? null : Math.round(p.customInterval);
  if (ci !== null && !(ci >= 1 && ci <= 90)) throw new Error('Intervall muss zwischen 1 und 90 Tagen liegen');
  if (p.room != null && typeof p.room !== 'string') throw new Error('Ungültiger Standort');
  const room = typeof p.room === 'string' ? (p.room.replace(/[\u0000-\u001f\u007f]/g, '').trim().slice(0, 40) || null) : null;
  if (p.notes != null && typeof p.notes !== 'string') throw new Error('Ungültige Notiz');
  const notes = typeof p.notes === 'string'
    ? p.notes.replace(/\r\n?/g, '\n').replace(/[\u0000-\u0009\u000b-\u001f\u007f]/g, '').trim().slice(0, 500)
    : '';
  if (p.snoozeUntil != null && !validDate(p.snoozeUntil)) throw new Error('Ungültiges Verschiebedatum');
  const snoozeUntil = p.snoozeUntil ?? null;
  if (p.fertilizeInterval != null && (typeof p.fertilizeInterval !== 'number' || !Number.isInteger(p.fertilizeInterval))) {
    throw new Error('Dünge-Intervall muss eine ganze Zahl sein');
  }
  const fi = p.fertilizeInterval == null ? null : p.fertilizeInterval;
  if (fi !== null && !(fi >= 7 && fi <= 180)) throw new Error('Dünge-Intervall muss zwischen 7 und 180 Tagen liegen');
  if (p.lastFertilized != null && (!validDate(p.lastFertilized) || (!allowFutureFertilized && p.lastFertilized > toISODate(new Date())))) {
    throw new Error('Ungültiges Düngedatum');
  }
  const lastFertilized = p.lastFertilized ?? null;
  const history = Array.isArray(p.history) ? p.history.filter(validDate).slice(-100) : [];
  const embedding = validVector(p.embedding);
  // extra reference embeddings of the same plant (confirmed photos) – newest last, capped
  const refs = [];
  if (Array.isArray(p.refs)) {
    for (let i = p.refs.length - 1; i >= 0 && refs.length < MAX_REFS; i--) {
      const ref = validVector(p.refs[i]);
      if (ref) refs.push(ref);
    }
    refs.reverse();
  }
  const photo = p.photo instanceof Blob && /^image\/(jpeg|png|webp)$/.test(p.photo.type) && p.photo.size < 5e6 ? p.photo : null;
  return {
    uid: p.uid, name, speciesId: p.speciesId ?? null, customInterval: ci, lastWatered: p.lastWatered,
    room, notes, snoozeUntil, fertilizeInterval: fi, lastFertilized,
    history, embedding, refs, photo, createdAt: typeof p.createdAt === 'string' ? p.createdAt.slice(0, 30) : new Date().toISOString(),
  };
}

export function toISODate(d) {
  const x = new Date(d);
  return `${String(x.getFullYear()).padStart(4, '0')}-${String(x.getMonth() + 1).padStart(2, '0')}-${String(x.getDate()).padStart(2, '0')}`;
}

function toBase64(bytes) {
  let bin = '';
  for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(bin);
}

/**
 * Backup export. Default: plan only (small). `full`: also photos + reference embeddings, so the
 * plant database (photo matching) can be moved to another device.
 */
export async function exportBackup({ full = false } = {}) {
  const plants = await listPlants();
  if (!full) {
    const slim = plants.map(({ photo, embedding, refs, ...rest }) => rest);
    return JSON.stringify({ format: 'pflanzen-backup', version: 1, plants: slim }, null, 2);
  }
  const rows = [];
  for (const { photo, ...rest } of plants) {
    rows.push({ ...rest, photo: photo ? toBase64(new Uint8Array(await photo.arrayBuffer())) : null });
  }
  return JSON.stringify({ format: 'pflanzen-backup', version: 2, plants: rows });
}

const MAX_PHOTO_BYTES = 3e6;

/** Decode, sanitize and verify one untrusted JPEG before opening the write transaction. */
async function decodePhoto(b64) {
  if (typeof b64 !== 'string' || b64.length > 4 * Math.ceil(MAX_PHOTO_BYTES / 3) ||
      !/^[A-Za-z0-9+/]+={0,2}$/.test(b64)) throw new Error('Ungültiges Foto');
  let bin;
  try { bin = atob(b64); } catch { throw new Error('Ungültiges Foto'); }
  if (bin.length > MAX_PHOTO_BYTES) throw new Error('Ungültiges Foto');
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  const clean = stripJpegMetadata(bytes);
  const type = 'image/jpeg';
  const url = URL.createObjectURL(new Blob([clean], { type }));
  try {
    const img = new Image();
    img.src = url;
    await img.decode();
  } catch {
    throw new Error('Ungültiges Foto');
  } finally {
    URL.revokeObjectURL(url);
  }
  return { type, bytes: clean.buffer };
}

function exceedsUtf8Limit(text, limit) {
  if (text.length > limit) return true;
  const encoder = new TextEncoder();
  const buffer = new Uint8Array(4096);
  let bytes = 0;
  for (let i = 0; i < text.length && bytes <= limit;) {
    let end = i + buffer.length;
    const tail = text.charCodeAt(end - 1);
    if (tail >= 0xd800 && tail <= 0xdbff) end--;
    const { read, written } = encoder.encodeInto(text.slice(i, end), buffer);
    i += read;
    bytes += written;
  }
  return bytes > limit;
}

/** Backup import – treats the file as untrusted input. Serialized to prevent overlapping imports. */
let importChain = Promise.resolve();
let activeImports = 0;
const IMPORT_LOCK = 'giesskalender-import';
const IMPORT_LEASE_KEY = 'importLease';
const IMPORT_LEASE_TTL = 30_000;

function waitForLeaseRelease() {
  return new Promise((resolve) => {
    let settled = false;
    let bc = null;
    const done = () => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      try { bc?.close(); } catch { /* ignore */ }
      resolve();
    };
    if (typeof BroadcastChannel === 'function') {
      try {
        bc = new BroadcastChannel(IMPORT_LOCK);
        bc.onmessage = (ev) => { if (ev.data === 'done') done(); };
      } catch { bc = null; }
    }
    const timer = setTimeout(done, 50);
  });
}

async function waitCrossTabLease() {
  const deadline = Date.now() + IMPORT_LEASE_TTL;
  while (Date.now() < deadline) {
    const lease = await getKV(IMPORT_LEASE_KEY).catch(() => null);
    if (!lease || typeof lease.ts !== 'number' || Date.now() - lease.ts >= IMPORT_LEASE_TTL) return;
    await waitForLeaseRelease();
  }
}

async function tryAcquireLease(id) {
  let acquired = false;
  await tx('kv', 'readwrite', (s) => {
    const get = s.get(IMPORT_LEASE_KEY);
    get.onsuccess = () => {
      const cur = get.result;
      const now = Date.now();
      if (!cur || typeof cur.ts !== 'number' || now - cur.ts >= IMPORT_LEASE_TTL) {
        s.put({ id, ts: now }, IMPORT_LEASE_KEY);
        acquired = true;
      }
    };
    return get;
  });
  return acquired;
}

async function acquireCrossTabLease(id) {
  const deadline = Date.now() + IMPORT_LEASE_TTL * 2;
  while (Date.now() < deadline) {
    if (await tryAcquireLease(id)) return true;
    await waitForLeaseRelease();
  }
  return tryAcquireLease(id);
}

async function renewCrossTabLease(id) {
  await tx('kv', 'readwrite', (s) => {
    const get = s.get(IMPORT_LEASE_KEY);
    get.onsuccess = () => {
      const cur = get.result;
      const now = Date.now();
      if (cur && cur.id === id && typeof cur.ts === 'number' && now - cur.ts < IMPORT_LEASE_TTL) {
        s.put({ id, ts: now }, IMPORT_LEASE_KEY);
      }
    };
    return get;
  }).catch(() => {});
}

async function releaseCrossTabLease(id) {
  await tx('kv', 'readwrite', (s) => {
    const get = s.get(IMPORT_LEASE_KEY);
    get.onsuccess = () => {
      if (get.result?.id === id) s.delete(IMPORT_LEASE_KEY);
    };
    return get;
  }).catch(() => {});
}

function broadcastLeaseDone() {
  if (typeof BroadcastChannel !== 'function') return;
  try {
    const bc = new BroadcastChannel(IMPORT_LOCK);
    bc.postMessage('done');
    bc.close();
  } catch { /* ignore */ }
}

function withPlantWriteLock(fn) {
  const run = async () => {
    if (navigator.locks) return navigator.locks.request(IMPORT_LOCK, { mode: 'shared' }, fn);
    await waitCrossTabLease();
    return fn();
  };
  return activeImports > 0 ? importChain.then(run, run) : run();
}

export function importBackup(text, knownSpecies) {
  activeImports++;
  const run = async () => {
    if (navigator.locks) return navigator.locks.request(IMPORT_LOCK, () => importBackupOnce(text, knownSpecies));
    const id = newUid();
    if (!(await acquireCrossTabLease(id))) throw new Error('Anderer Import läuft noch – bitte erneut versuchen');
    const heartbeat = setInterval(() => { renewCrossTabLease(id); }, Math.floor(IMPORT_LEASE_TTL / 3));
    try {
      return await importBackupOnce(text, knownSpecies, id);
    } finally {
      clearInterval(heartbeat);
      await releaseCrossTabLease(id);
      broadcastLeaseDone();
    }
  };
  const next = importChain.then(run, run);
  importChain = next.catch(() => {}).finally(() => { activeImports--; });
  return next;
}

const OPTIONAL_V1_FIELDS = ['room', 'notes', 'snoozeUntil', 'fertilizeInterval', 'lastFertilized'];

async function importBackupOnce(text, knownSpecies, leaseId = null) {
  if (typeof text !== 'string' || text.length > 60e6) throw new Error('Datei zu groß');
  let data;
  try { data = JSON.parse(text); } catch { throw new Error('Keine gültige Backup-Datei'); }
  if (!data || data.format !== 'pflanzen-backup' || ![1, 2].includes(data.version) || !Array.isArray(data.plants)) {
    throw new Error('Keine gültige Backup-Datei');
  }
  // The text length check is cheap and precedes parsing. Count UTF-8 bytes for non-ASCII input
  // as well, without allocating an encoded copy of the entire backup.
  const full = data.version === 2;
  if (exceedsUtf8Limit(text, full ? 60e6 : 2e6)) throw new Error('Datei zu groß');
  if (data.plants.length > 500) throw new Error('Zu viele Einträge');
  const seen = new Set();
  const valid = data.plants.map((p) => {
    if (!p || typeof p !== 'object') throw new Error('Ungültige Pflanze');
    const v = validatePlant({
      uid: p.uid, name: p.name, speciesId: p.speciesId, customInterval: p.customInterval,
      lastWatered: p.lastWatered, history: p.history, createdAt: p.createdAt,
      room: p.room, notes: p.notes, snoozeUntil: p.snoozeUntil,
      fertilizeInterval: p.fertilizeInterval, lastFertilized: p.lastFertilized,
      embedding: full ? p.embedding : null, refs: full ? p.refs : [],
    });
    if (seen.has(v.uid)) throw new Error('Doppelte Pflanzen-ID');
    seen.add(v.uid);
    if (v.speciesId && !knownSpecies.has(v.speciesId)) v.speciesId = null;
    return v;
  });
  // Decode sequentially to bound peak image memory. All awaits precede the write transaction.
  for (let i = 0; full && i < valid.length; i++) {
    const { photo } = data.plants[i];
    if (photo != null) valid[i].photo = await decodePhoto(photo);
  }
  const writePlants = (s) => {
    for (let i = 0; i < valid.length; i++) {
      const p = valid[i];
      if (full) {
        s.put(p);
        continue;
      }
      const raw = data.plants[i];
      const get = s.get(p.uid);
      get.onsuccess = () => {
        const existing = get.result;
        const sameSpecies = existing && existing.speciesId === p.speciesId;
        const merged = {
          ...p,
          photo: existing?.photo ?? null,
          embedding: sameSpecies ? existing.embedding ?? null : null,
          refs: sameSpecies ? existing.refs ?? [] : [],
        };
        if (existing) {
          for (const key of OPTIONAL_V1_FIELDS) {
            if (!Object.prototype.hasOwnProperty.call(raw, key) && existing[key] !== undefined) {
              merged[key] = existing[key];
            }
          }
        }
        s.put(merged);
      };
    }
  };
  if (valid.length) {
    if (leaseId) {
      let leaseLost = null;
      try {
        await txStores(['kv', 'plants'], 'readwrite', (t) => {
          const kv = t.objectStore('kv');
          const plants = t.objectStore('plants');
          const check = kv.get(IMPORT_LEASE_KEY);
          check.onsuccess = () => {
            const cur = check.result;
            const now = Date.now();
            if (!cur || cur.id !== leaseId || typeof cur.ts !== 'number' || now - cur.ts >= IMPORT_LEASE_TTL) {
              leaseLost = new Error('Import unterbrochen – bitte erneut versuchen');
              t.abort();
              return;
            }
            writePlants(plants);
          };
          return check;
        });
      } catch (e) {
        throw leaseLost || e;
      }
    } else {
      await tx('plants', 'readwrite', writePlants);
    }
  }
  return valid.length;
}
