import * as store from './store.js';
import * as schedule from './schedule.js';
import { status, nextDue, intervalFor, isWinter, parseDate } from './schedule.js';
import * as reminders from './reminders.js';
import { stripJpegMetadata } from './jpeg.js';
import { checkDue, updateBadge, exportCalendar, calendarBanner, requestNotifications, sendTestNotification, notificationState } from './reminders.js';

const $main = document.getElementById('main');
const $toast = document.getElementById('toast');
const MAX_UPLOAD = 40e6;

let species = [];
let speciesById = new Map();
let view = { name: 'list' };

// ---------- tiny safe DOM helper (never uses innerHTML) ----------
function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'value') el.value = v;
    else if (v === true) el.setAttribute(k, '');
    else el.setAttribute(k, String(v));
  }
  for (const c of kids.flat()) {
    if (c == null || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

let objectUrls = [];
function blobUrl(blob) {
  const u = URL.createObjectURL(blob);
  objectUrls.push(u);
  return u;
}
function releaseUrls() {
  objectUrls.forEach((u) => URL.revokeObjectURL(u));
  objectUrls = [];
}

let toastTimer;
function toast(msg, action) {
  const kids = [h('span', { class: 'toast-msg' }, msg)];
  if (action) kids.push(h('button', { type: 'button', class: 'link toast-action', onclick: () => { action.fn(); $toast.hidden = true; } }, action.label));
  $toast.replaceChildren(...kids);
  $toast.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $toast.hidden = true; }, 6000);
}

const today = () => store.toISODate(new Date());
const fmtDate = (s) => parseDate(s).toLocaleDateString('de-DE', { weekday: 'short', day: '2-digit', month: '2-digit' });

function go(next) {
  view = next;
  render().catch((e) => { console.error(e); toast('Fehler: ' + e.message); });
}

let renderGen = 0;

async function render() {
  const g = ++renderGen;
  releaseUrls();
  if (view.name === 'list') return renderList(g);
  if (view.name === 'add') return renderAdd(g);
  if (view.name === 'detail') return renderDetail(view.uid, g);
  if (view.name === 'settings') return renderSettings(g);
  if (view.name === 'find') return renderFind(g);
}

// ---------- list ----------
async function renderList(g) {
  const plants = await store.listPlants();
  const now = new Date();
  const rows = plants
    .map((p) => ({ p, s: status(p, speciesById.get(p.speciesId), now) }))
    .sort((a, b) => a.s.days - b.s.days || a.p.name.localeCompare(b.p.name, 'de'));
  const due = rows.filter((r) => r.s.days <= 0);
  updateBadge(due.length);

  const summaryClass = plants.length === 0 ? 'summary empty' : due.length === 0 ? 'summary ok' : 'summary due';

  if (g !== renderGen) return; // a newer view was opened meanwhile
  $main.replaceChildren(
    h('header', { class: 'top' },
      h('h1', {}, 'Meine Pflanzen'),
      h('button', { type: 'button', class: 'icon', 'aria-label': 'Einstellungen', 'data-testid': 'open-settings', onclick: () => go({ name: 'settings' }) }, '⚙︎')),
    h('p', { class: summaryClass, 'data-testid': 'summary' },
      plants.length === 0 ? 'Noch keine Pflanzen – füge deine erste hinzu.'
        : due.length === 0 ? 'Alles gegossen 🌿' : `Heute zu gießen: ${due.length}`),
    await calendarBanner(h),
    plants.length ? h('button', { type: 'button', class: 'btn find-btn', 'data-testid': 'find-plant', onclick: () => go({ name: 'find' }) }, '📷 Welche Pflanze ist das?') : null,
    ...(plants.length === 0
      ? [h('section', { class: 'empty-state' },
        h('div', { class: 'empty-icon', 'aria-hidden': 'true' }, '🪴'),
        h('h2', {}, 'Dein Gießkalender ist noch leer'),
        h('p', {}, 'Mach ein Foto deiner Pflanze – sie wird direkt auf deinem iPhone erkannt und erinnert dich rechtzeitig ans Gießen.'),
        h('button', { type: 'button', class: 'btn primary', onclick: () => go({ name: 'add' }) }, 'Erste Pflanze hinzufügen'))]
      : []),
    h('ul', { class: 'cards', 'data-testid': 'plant-list' }, rows.map(({ p, s }) => {
      const sp = speciesById.get(p.speciesId);
      return h('li', { class: `card ${s.level}`, 'data-testid': 'plant-card', 'data-uid': p.uid },
        h('button', { type: 'button', class: 'card-main', onclick: () => go({ name: 'detail', uid: p.uid }) },
          p.photo ? h('img', { src: blobUrl(p.photo), alt: '' }) : h('div', { class: 'ph', 'aria-hidden': 'true' }, '🪴'),
          h('div', { class: 'meta' },
            h('strong', { 'data-testid': 'plant-name' }, p.name),
            h('small', { class: 'species' }, sp ? (sp.de === p.name ? sp.latin : `${sp.de} · ${sp.latin}`) : 'Unbekannte Art'),
            h('span', { class: 'status', 'data-testid': 'plant-status' }, s.label))),
        h('div', { class: 'water-wrap' },
          h('button', { type: 'button', class: 'water', 'data-testid': 'water', 'aria-label': `${p.name} gegossen`, onclick: () => water(p.uid) }, '💧')));
    })),
    h('button', { type: 'button', class: 'fab', 'data-testid': 'add-plant', onclick: () => go({ name: 'add' }) }, '+ Pflanze'),
  );
}

const watering = new Set();
async function water(uid) {
  if (watering.has(uid)) return; // ignore double taps while the first one is being saved
  watering.add(uid);
  try { await waterOnce(uid); } finally { watering.delete(uid); }
}

async function waterOnce(uid) {
  const day = today();
  let prevLast = null;
  const p = await store.updatePlant(uid, (d) => {
    prevLast = d.lastWatered;
    d.lastWatered = day;
    d.history.push(day);
  });
  if (!p) return go(view); // deleted meanwhile
  await store.setKV('calendarStale', true);
  toast(`${p.name} gegossen ✓`, {
    label: 'Rückgängig',
    // undo only the watering it belongs to – never overwrite later changes
    fn: async () => {
      await store.updatePlant(uid, (d) => {
        if (d.lastWatered !== day || d.history[d.history.length - 1] !== day) return false;
        d.history.pop();
        d.lastWatered = prevLast;
      });
      go(view);
    },
  });
  go(view);
}

// ---------- add ----------
async function normalizePhoto(file) {
  if (!file || !/^image\//.test(file.type)) throw new Error('Bitte ein Foto auswählen');
  if (file.size > MAX_UPLOAD) throw new Error('Foto ist zu groß');
  const url = URL.createObjectURL(file);
  try {
    const img = new Image();
    img.src = url;
    await img.decode(); // browsers apply EXIF orientation for <img>
    const scale = Math.min(1, 1024 / Math.max(img.naturalWidth, img.naturalHeight));
    const c = document.createElement('canvas');
    c.width = Math.round(img.naturalWidth * scale);
    c.height = Math.round(img.naturalHeight * scale);
    c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
    // Re-encoding drops the original metadata (GPS location, device info) …
    const blob = await new Promise((res, rej) => c.toBlob((b) => (b ? res(b) : rej(new Error('Foto konnte nicht gelesen werden'))), 'image/jpeg', 0.85));
    // … and some engines (WebKit) add their own EXIF segment – strip every APP1–APP15/COM segment.
    return new Blob([stripJpegMetadata(new Uint8Array(await blob.arrayBuffer()))], { type: 'image/jpeg' });
  } finally {
    URL.revokeObjectURL(url);
  }
}

// ---------- species search (filters the native select; iOS ignores hidden <option>s, so options are rebuilt) ----------
const fold = (t) => String(t).normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();

export function matchSpecies(s, q) {
  const words = fold(q).split(/\s+/).filter(Boolean);
  const hay = fold([s.de, s.latin, ...(s.aliases || []), s.family || ''].join(' '));
  return words.every((w) => hay.includes(w));
}

function speciesSearch($select) {
  const all = [...species].sort((a, b) => a.de.localeCompare(b.de, 'de'));
  const fill = (q) => {
    const keep = $select.value;
    const hits = q ? all.filter((s) => matchSpecies(s, q)) : all;
    $select.replaceChildren(
      h('option', { value: '' }, q ? `${hits.length} Treffer – Art wählen …` : 'Art manuell wählen …'),
      ...hits.map((s) => h('option', { value: s.id }, `${s.de} – ${s.latin}`)));
    if (keep && !hits.some((s) => s.id === keep)) {
      const s = speciesById.get(keep); // never drop the current choice from the list
      if (s) $select.append(h('option', { value: s.id }, `${s.de} – ${s.latin}`));
    }
    $select.value = keep;
  };
  const $q = h('input', { type: 'search', class: 'species-search', 'data-testid': 'species-search', maxlength: 40,
    placeholder: `Art suchen (${species.length} Arten) – z. B. Kaktus, Farn, Calathea`, autocomplete: 'off', enterkeyhint: 'search',
    'aria-label': 'Pflanzenart suchen' });
  $q.addEventListener('input', () => fill($q.value.trim()));
  return $q;
}

async function renderAdd(g) {
  const state = { photo: null, embedding: null, speciesId: null, suggestions: [], selection: 0, pending: false, manual: false };
  const $preview = h('div', { class: 'preview' },
    h('label', { for: 'photo', class: 'ph big photo-drop' },
      h('span', { class: 'photo-drop-icon', 'aria-hidden': 'true' }, '📷'),
      h('span', { class: 'photo-drop-title' }, 'Pflanze fotografieren'),
      h('span', { class: 'photo-drop-sub' }, 'Erkennung direkt auf deinem iPhone')));
  const $photoBtn = h('label', { for: 'photo', class: 'btn photo-btn' }, '📷 Foto aufnehmen oder auswählen');
  const $status = h('p', { class: 'hint recognition-status', 'data-testid': 'recognition-status', 'aria-live': 'polite' });
  const $suggest = h('div', { class: 'suggest', 'data-testid': 'suggestions' });
  const $select = h('select', { 'data-testid': 'species-select', onchange: () => { state.manual = true; pick($select.value || null); } },
    h('option', { value: '' }, 'Art manuell wählen …'),
    [...species].sort((a, b) => a.de.localeCompare(b.de, 'de')).map((s) => h('option', { value: s.id }, `${s.de} – ${s.latin}`)));
  const $name = h('input', { type: 'text', maxlength: 60, required: true, 'data-testid': 'name', autocomplete: 'off', placeholder: 'z. B. Ufopflanze Wohnzimmer' });
  const $interval = h('input', { type: 'number', min: 1, max: 90, inputmode: 'numeric', 'data-testid': 'interval' });
  const $last = h('input', { type: 'date', value: today(), max: today(), 'data-testid': 'last-watered' });
  const $care = h('p', { class: 'care', 'data-testid': 'care' });
  let intervalTouched = false;
  $interval.addEventListener('input', () => { intervalTouched = true; });

  function pick(id) {
    state.speciesId = id;
    const sp = speciesById.get(id);
    $select.value = id || '';
    for (const b of $suggest.querySelectorAll('button')) b.classList.toggle('active', b.dataset.id === id);
    if (sp) {
      if (!$name.value || $name.dataset.auto === '1') { $name.value = sp.de; $name.dataset.auto = '1'; }
      if (!intervalTouched) $interval.value = isWinter(new Date()) ? sp.winter : sp.summer;
      $care.replaceChildren(
        h('strong', {}, `${sp.de} (${sp.latin})`), h('br'),
        `Gießen: alle ${sp.summer} Tage (Mär–Okt), alle ${sp.winter} Tage (Nov–Feb). Licht: ${sp.light}. `, sp.tip);
    }
  }
  $name.addEventListener('input', () => { $name.dataset.auto = '0'; });

  const $file = h('input', { type: 'file', accept: 'image/*', class: 'visually-hidden', id: 'photo', 'data-testid': 'photo-input' });
  const $own = h('div', { class: 'own-match', 'data-testid': 'own-match', hidden: true });
  $file.addEventListener('change', () => processFile($file.files[0]).finally(() => { state.pending = false; }));
  async function processFile(file) {
    if (!file) return;
    $own.hidden = true;
    // Each selection gets an id; results of an older selection are discarded (no mixed photo/species/embedding).
    const sel = ++state.selection;
    state.photo = null; state.embedding = null; state.suggestions = [];
    state.pending = true;
    $suggest.replaceChildren(); // stale suggestions of the previous photo
    let photo;
    try {
      photo = await normalizePhoto(file);
    } catch (e) { if (sel !== state.selection) return; $status.classList.remove('loading'); $status.textContent = e.message; return; }
    if (sel !== state.selection) return;
    state.photo = photo;
    $preview.replaceChildren(h('img', { src: blobUrl(state.photo), alt: 'Foto der Pflanze' }));
    $photoBtn.textContent = '📷 Anderes Foto wählen';
    $status.classList.add('loading');
    $status.textContent = 'Pflanze wird erkannt … (beim ersten Mal wird das Erkennungsmodell geladen, ca. 110 MB)';
    $suggest.replaceChildren();
    try {
      const { classify, embedImage } = await import('./classifier.js');
      const own = await store.listPlants();
      const refs = own.filter((p) => p.speciesId).flatMap((p) => store.plantRefs(p).map((vec) => ({ id: p.speciesId, vec })));
      const embedding = await embedImage(photo);
      const ranked = await classify(photo, refs, embedding);
      const match = await ownMatch(embedding, own);
      if (sel !== state.selection) return; // a newer photo was chosen meanwhile
      if (match.confident) {
        const best = own.find((p) => p.uid === match.ranked[0].uid);
        $own.replaceChildren(
          h('p', {}, h('strong', {}, `Sieht aus wie deine Pflanze „${best.name}“`), ` (${pct(match.ranked[0].score)} Übereinstimmung) – die ist schon gespeichert.`),
          h('div', { class: 'btn-row' },
            h('button', { type: 'button', class: 'btn primary', 'data-testid': 'own-match-water', onclick: async () => { if (await confirmOwn(best.uid, embedding, true)) go({ name: 'list' }); } }, '💧 Ja – gerade gegossen'),
            h('button', { type: 'button', class: 'btn', 'data-testid': 'own-match-open', onclick: async () => { if (await confirmOwn(best.uid, embedding, false)) go({ name: 'detail', uid: best.uid }); } }, 'Ja – öffnen')),
          h('p', { class: 'hint' }, 'Sonst unten als neue Pflanze speichern.'));
        $own.hidden = false;
      }
      state.embedding = embedding;
      state.suggestions = ranked.slice(0, 3);
      $status.classList.remove('loading');
      $status.textContent = state.suggestions[0].score < 0.25
        ? 'Nicht ganz sicher – bitte die passende Art antippen oder manuell wählen:'
        : 'Erkannt! Stimmt das? Sonst eine andere Art antippen:';
      $suggest.replaceChildren(...state.suggestions.map((r) => {
        const sp = speciesById.get(r.id);
        return h('button', { type: 'button', class: 'chip', 'data-id': r.id, 'data-testid': 'suggestion', onclick: () => pick(r.id) },
          h('span', { class: 'chip-name' }, sp.de),
          h('span', { class: 'chip-score' }, `${Math.round(r.score * 100)} %`));
      }));
      if (!state.manual) pick(state.suggestions[0].id); // never override a species the user chose
      else for (const b of $suggest.querySelectorAll('button')) b.classList.toggle('active', b.dataset.id === state.speciesId);
    } catch (e) {
      console.error(e);
      if (sel !== state.selection) return;
      $status.classList.remove('loading');
      $status.textContent = 'Automatische Erkennung nicht möglich – bitte die Art manuell wählen.';
    }
  }

  let saving = false;
  const save = async (ev) => {
    ev.preventDefault();
    if (state.pending) return toast('Foto wird noch erkannt – einen Moment …');
    if (saving) return; // no double submit → no duplicate plants
    saving = true;
    try {
      const sp = speciesById.get(state.speciesId);
      const iv = Number($interval.value);
      const seasonal = sp ? (isWinter(new Date()) ? sp.winter : sp.summer) : null;
      const plant = await store.putPlant({
        uid: store.newUid(),
        name: $name.value || sp?.de || 'Pflanze',
        speciesId: state.speciesId,
        customInterval: !sp || (intervalTouched && iv !== seasonal) ? (iv || 7) : null,
        lastWatered: $last.value || today(),
        history: [$last.value || today()],
        photo: state.photo,
        embedding: state.embedding ? Array.from(state.embedding) : null,
        createdAt: new Date().toISOString(),
      });
      await store.setKV('calendarStale', true);
      const s = status(plant, sp);
      toast(`${plant.name} gespeichert – ${s.label}`);
      go({ name: 'list' });
    } catch (e) { toast(e.message); } finally { saving = false; }
  };

  if (g !== renderGen) return; // a newer view was opened meanwhile
  $main.replaceChildren(
    h('header', { class: 'top' },
      h('button', { type: 'button', class: 'icon back', 'aria-label': 'Zurück', onclick: () => go({ name: 'list' }) }, '‹'),
      h('h1', {}, 'Neue Pflanze')),
    h('form', { class: 'form', onsubmit: save, 'data-testid': 'add-form' },
      $preview,
      $photoBtn,
      $file, $status, $own, $suggest,
      speciesSearch($select),
      h('div', { class: 'select-wrap' }, $select),
      $care,
      h('section', { class: 'panel form-panel' },
        h('label', {}, 'Name', $name),
        h('label', {}, 'Gießen alle … Tage', $interval),
        h('label', {}, 'Zuletzt gegossen', $last)),
      h('button', { type: 'submit', class: 'btn primary', 'data-testid': 'save' }, 'Speichern')),
  );
  if (view.file) processFile(view.file).finally(() => { state.pending = false; });
}

// ---------- own plant database: "which of my plants is this?" ----------
const pct = (score) => `${Math.max(0, Math.min(100, Math.round(score * 100)))} %`;

async function ownMatch(embedding, plants) {
  const { matchOwnPlants } = await import('./classifier.js');
  const db = plants.map((p) => ({ uid: p.uid, refs: store.plantRefs(p) })).filter((p) => p.refs.length);
  return matchOwnPlants(embedding, db);
}

/** User confirmed that a photo shows plant `uid`: keep it as an extra reference (learning) and optionally water. */
let confirming = false;
async function confirmOwn(uid, embedding, watered) {
  if (confirming) return false; // one confirmation at a time (double taps, several result buttons)
  confirming = true;
  try {
    const p = await store.updatePlant(uid, (d) => {
      d.refs = [...d.refs, Array.from(embedding)].slice(-store.MAX_REFS);
      if (watered) { d.lastWatered = today(); d.history.push(d.lastWatered); }
    });
    if (!p) { toast('Diese Pflanze gibt es nicht mehr.'); return false; }
    if (watered) {
      await store.setKV('calendarStale', true);
      toast(`${p.name} gegossen ✓`);
    }
    return true;
  } catch (e) {
    toast('Speichern fehlgeschlagen: ' + e.message);
    return false;
  } finally {
    confirming = false;
  }
}

async function renderFind(g) {
  const plants = await store.listPlants();
  const withRefs = plants.filter((p) => store.plantRefs(p).length);
  const $status = h('p', { class: 'hint recognition-status', 'data-testid': 'find-status', 'aria-live': 'polite' },
    withRefs.length ? `Vergleicht dein Foto mit ${withRefs.length} gespeicherten Pflanzen.` : 'Noch keine Pflanze mit Foto gespeichert – lege zuerst Pflanzen mit Foto an.');
  const $preview = h('div', { class: 'preview' },
    h('label', { for: 'find-photo', class: 'ph big photo-drop' },
      h('span', { class: 'photo-drop-icon', 'aria-hidden': 'true' }, '📷'),
      h('span', { class: 'photo-drop-title' }, 'Pflanze fotografieren'),
      h('span', { class: 'photo-drop-sub' }, 'Möglichst nur diese eine Pflanze im Bild')));
  const $results = h('div', { class: 'find-results', 'data-testid': 'find-results' });
  const $file = h('input', { type: 'file', accept: 'image/*', class: 'visually-hidden', id: 'find-photo', 'data-testid': 'find-photo-input' });
  let sel = 0;
  $file.addEventListener('change', async () => {
    const file = $file.files[0];
    if (!file) return;
    const mine = ++sel;
    $results.replaceChildren(); // old candidates must not act on the new photo
    let photo;
    try { photo = await normalizePhoto(file); } catch (e) { $status.textContent = e.message; return; }
    if (mine !== sel) return;
    $preview.replaceChildren(h('img', { src: blobUrl(photo), alt: 'Foto der Pflanze' }));
    $results.replaceChildren();
    $status.classList.add('loading');
    $status.textContent = 'Vergleiche mit deinen Pflanzen …';
    try {
      const { embedImage } = await import('./classifier.js');
      const embedding = await embedImage(photo);
      const match = await ownMatch(embedding, withRefs);
      if (mine !== sel) return;
      $status.classList.remove('loading');
      const byUid = new Map(plants.map((p) => [p.uid, p]));
      const top = match.ranked.slice(0, 3);
      $status.textContent = !top.length ? 'Keine gespeicherte Pflanze zum Vergleichen.'
        : match.confident ? `Das ist deine „${byUid.get(top[0].uid).name}“.`
          : 'Nicht ganz sicher – welche ist es?';
      $results.replaceChildren(...top.map((r, i) => {
        const p = byUid.get(r.uid);
        const sp = speciesById.get(p.speciesId);
        return h('div', { class: `card match ${i === 0 && match.confident ? 'best' : ''}`, 'data-testid': 'find-candidate', 'data-uid': p.uid },
          h('div', { class: 'card-main' },
            p.photo ? h('img', { src: blobUrl(p.photo), alt: '' }) : h('div', { class: 'ph', 'aria-hidden': 'true' }, '🪴'),
            h('div', { class: 'meta' },
              h('strong', { 'data-testid': 'find-name' }, p.name),
              h('small', { class: 'species' }, sp ? sp.de : 'Unbekannte Art'),
              h('span', { class: 'status' }, `Übereinstimmung ${pct(r.score)} · ${status(p, sp).label}`))),
          h('div', { class: 'btn-row' },
            h('button', { type: 'button', class: 'btn primary', 'data-testid': 'find-water', onclick: async () => { if (await confirmOwn(p.uid, embedding, true)) go({ name: 'list' }); } }, '💧 Gegossen'),
            h('button', { type: 'button', class: 'btn', 'data-testid': 'find-open', onclick: async () => { if (await confirmOwn(p.uid, embedding, false)) go({ name: 'detail', uid: p.uid }); } }, 'Öffnen')));
      }), h('button', { type: 'button', class: 'btn', 'data-testid': 'find-new', onclick: () => go({ name: 'add', file: photo }) }, 'Keine davon – als neue Pflanze anlegen'));
    } catch (e) {
      console.error(e);
      if (mine !== sel) return;
      $status.classList.remove('loading');
      $status.textContent = 'Vergleich nicht möglich: ' + e.message;
    }
  });
  if (g !== renderGen) return; // a newer view was opened meanwhile
  $main.replaceChildren(
    h('header', { class: 'top' },
      h('button', { type: 'button', class: 'icon back', 'aria-label': 'Zurück', onclick: () => go({ name: 'list' }) }, '‹'),
      h('h1', {}, 'Welche Pflanze ist das?')),
    $preview,
    h('label', { for: 'find-photo', class: 'btn photo-btn' }, '📷 Foto aufnehmen oder auswählen'),
    $file, $status, $results);
}

// ---------- detail ----------
async function renderDetail(uid, g) {
  const p = await store.getPlant(uid);
  if (!p) return go({ name: 'list' });
  const sp = speciesById.get(p.speciesId);
  const s = status(p, sp);
  const $interval = h('input', { type: 'number', min: 1, max: 90, value: intervalFor(p, sp, new Date()), 'data-testid': 'detail-interval' });
  const $name = h('input', { type: 'text', maxlength: 60, value: p.name, 'data-testid': 'detail-name' });
  const $last = h('input', { type: 'date', value: p.lastWatered, max: today() });
  // species can be corrected later (e.g. when the photo recognition was wrong)
  const $species = h('select', { 'data-testid': 'detail-species' },
    h('option', { value: '' }, 'Unbekannte Art'),
    [...species].sort((a, b) => a.de.localeCompare(b.de, 'de')).map((x) => h('option', { value: x.id }, `${x.de} – ${x.latin}`)));
  $species.value = p.speciesId || '';
  let intervalTouched = false;
  $interval.addEventListener('input', () => { intervalTouched = true; });
  $species.addEventListener('change', () => {
    const nsp = speciesById.get($species.value);
    if (nsp && !intervalTouched) $interval.value = isWinter(new Date()) ? nsp.winter : nsp.summer;
    if (nsp && sp && $name.value === sp.de) $name.value = nsp.de;
  });
  const $refFile = h('input', { type: 'file', accept: 'image/*', class: 'visually-hidden', id: 'ref-photo', 'data-testid': 'detail-add-photo' });
  const $refInfo = h('p', { class: 'hint', 'data-testid': 'detail-refs' }, `Vergleichsfotos: ${store.plantRefs(p).length}`);
  $refFile.addEventListener('change', async () => {
    const f = $refFile.files[0];
    if (!f) return;
    $refInfo.textContent = 'Foto wird gelernt …';
    try {
      const photo = await normalizePhoto(f);
      const { embedImage } = await import('./classifier.js');
      const emb = Array.from(await embedImage(photo));
      const hadPhoto = !!(await store.getPlant(uid))?.photo;
      const cur = await store.updatePlant(uid, (d) => {
        if (!hadPhoto && !d.embedding) d.embedding = emb; else d.refs = [...d.refs, emb].slice(-store.MAX_REFS);
      }, hadPhoto ? {} : { photo });
      if (!cur) throw new Error('Pflanze wurde gelöscht');
      $refInfo.textContent = `Vergleichsfotos: ${store.plantRefs(cur).length} – gespeichert ✓`;
    } catch (e) { $refInfo.textContent = 'Foto konnte nicht gelernt werden: ' + e.message; }
  });
  const save = async (ev) => {
    ev.preventDefault();
    const nsp = speciesById.get($species.value) || null;
    const iv = Number($interval.value);
    const seasonal = nsp ? (isWinter(new Date()) ? nsp.winter : nsp.summer) : null;
    try {
      // write only the form fields onto the CURRENT row (photos/references learned meanwhile stay)
      const saved = await store.updatePlant(uid, (d) => {
        d.name = $name.value;
        d.speciesId = nsp ? nsp.id : null;
        d.customInterval = iv === seasonal ? null : iv;
        d.lastWatered = $last.value || d.lastWatered;
      });
      if (!saved) throw new Error('Diese Pflanze gibt es nicht mehr.');
      await store.setKV('calendarStale', true);
      toast('Gespeichert');
      go({ name: 'list' });
    } catch (e) { toast(e.message); }
  };
  const del = async () => {
    if (!confirm(`„${p.name}“ wirklich löschen?`)) return;
    await store.deletePlant(uid);
    const removed = await store.getKV('removedUids', []);
    await store.setKV('removedUids', [...removed, uid].slice(-200));
    await store.setKV('calendarStale', true);
    toast('Gelöscht');
    go({ name: 'list' });
  };
  if (g !== renderGen) return; // a newer view was opened meanwhile
  $main.replaceChildren(
    h('header', { class: 'top' },
      h('button', { type: 'button', class: 'icon back', 'aria-label': 'Zurück', onclick: () => go({ name: 'list' }) }, '‹'),
      h('h1', {}, p.name)),
    ...(p.photo ? [h('img', { class: 'hero', src: blobUrl(p.photo), alt: '' })] : []),
    h('p', { class: `status-line ${s.level}`, 'data-testid': 'detail-status' }, `${s.label} · nächster Termin ${nextDue(p, sp).toLocaleDateString('de-DE')}`),
    ...(sp ? [h('p', { class: 'care' }, h('strong', {}, `${sp.de} (${sp.latin})`), h('br'), `Licht: ${sp.light}. ${sp.tip}`)] : []),
    h('form', { class: 'form', onsubmit: save },
      h('section', { class: 'panel form-panel' },
        h('label', {}, 'Name', $name),
        h('label', {}, 'Art', h('div', { class: 'select-wrap' }, $species)),
        h('label', {}, 'Gießen alle … Tage', $interval),
        h('label', {}, 'Zuletzt gegossen', $last)),
      h('button', { type: 'submit', class: 'btn primary', 'data-testid': 'detail-save' }, 'Speichern')),
    h('section', { class: 'panel' },
      h('h2', {}, '📷 Wiedererkennen'),
      h('p', { class: 'hint' }, 'Weitere Fotos dieser Pflanze (andere Seite, anderes Licht) helfen der App, sie bei „Welche Pflanze ist das?“ sicher zu erkennen.'),
      $refInfo,
      h('label', { for: 'ref-photo', class: 'btn' }, 'Weiteres Foto hinzufügen'), $refFile),
    h('section', { class: 'panel history-panel' },
      h('h2', {}, 'Verlauf'),
      h('ul', { class: 'history' }, [...p.history].reverse().slice(0, 15).map((d) => h('li', {}, fmtDate(d))))),
    h('button', { type: 'button', class: 'btn danger', 'data-testid': 'delete', onclick: del }, 'Pflanze löschen'),
  );
}

// ---------- settings ----------
async function renderSettings(g) {
  const time = await store.getKV('reminderTime', '09:00');
  const $time = h('input', { type: 'time', value: time, 'data-testid': 'reminder-time', onchange: async () => { await store.setKV('reminderTime', $time.value || '09:00'); await store.setKV('calendarStale', true); } });
  const notif = notificationState();
  const standalone = matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
  const $import = h('input', { type: 'file', accept: 'application/json,.json', class: 'visually-hidden', id: 'import', 'data-testid': 'import-input' });
  $import.addEventListener('change', async () => {
    const f = $import.files[0];
    if (!f) return;
    try {
      if (f.size > 60e6) throw new Error('Datei zu groß');
      const n = await store.importBackup(await f.text(), new Set(speciesById.keys()), { cleanJpeg: stripJpegMetadata });
      await store.setKV('calendarStale', true);
      toast(`${n} Pflanzen importiert`);
      go({ name: 'list' });
    } catch (e) { toast(e.message); }
  });
  if (g !== renderGen) return; // a newer view was opened meanwhile
  $main.replaceChildren(
    h('header', { class: 'top' },
      h('button', { type: 'button', class: 'icon back', 'aria-label': 'Zurück', onclick: () => go({ name: 'list' }) }, '‹'),
      h('h1', {}, 'Erinnerungen')),
    h('section', { class: 'panel' },
      h('h2', {}, '⏰ Alarm im iPhone-Kalender (empfohlen)'),
      h('p', {}, 'Legt für jede Pflanze einen Termin mit Alarm an („💧 Ufopflanze gießen“). Funktioniert auch, wenn die App geschlossen ist. Nach dem Hinzufügen oder Ändern von Pflanzen erneut exportieren – bestehende Termine werden dabei aktualisiert.'),
      h('label', { class: 'time-field' }, 'Uhrzeit der Erinnerung', $time),
      h('button', { type: 'button', class: 'btn primary', 'data-testid': 'export-ics', onclick: exportCalendar }, 'Kalender-Erinnerungen erstellen')),
    h('section', { class: 'panel' },
      h('h2', {}, '🔔 Mitteilungen der App'),
      h('p', {}, standalone
        ? 'Beim Öffnen der App gibt es eine Mitteilung und ein Badge am App-Symbol, wenn Pflanzen fällig sind.'
        : 'Tipp: Füge die App über „Teilen → Zum Home-Bildschirm“ hinzu, damit Mitteilungen und das App-Badge funktionieren.'),
      h('p', { class: `hint notif-state ${notif}`, 'data-testid': 'notif-state' }, `Status: ${{ granted: 'erlaubt', denied: 'abgelehnt', default: 'noch nicht gefragt', unsupported: 'nicht verfügbar' }[notif]}`),
      notif === 'default' ? h('button', { type: 'button', class: 'btn', 'data-testid': 'enable-notifications', onclick: async () => { await requestNotifications(); go({ name: 'settings' }); } }, 'Mitteilungen erlauben') : null,
      notif === 'granted' ? h('button', { type: 'button', class: 'btn', 'data-testid': 'test-notification', onclick: sendTestNotification }, 'Test-Mitteilung senden') : null),
    h('section', { class: 'panel' },
      h('h2', {}, '💾 Sicherung'),
      h('p', {}, 'Alle Daten bleiben ausschließlich auf diesem Gerät. Fotos werden nie hochgeladen.'),
      h('div', { class: 'btn-stack' },
        h('button', { type: 'button', class: 'btn', 'data-testid': 'export-backup', onclick: async () => download(new Blob([await store.exportBackup()], { type: 'application/json' }), 'pflanzen-backup.json') }, 'Backup exportieren'),
        h('button', { type: 'button', class: 'btn', 'data-testid': 'export-backup-full', onclick: async () => download(new Blob([await store.exportBackup({ full: true })], { type: 'application/json' }), 'pflanzen-backup-mit-fotos.json') }, 'Backup mit Fotos exportieren (für neues iPhone)'),
        h('label', { for: 'import', class: 'btn' }, 'Backup importieren')),
      $import),
  );
}

function download(blob, filename) {
  const a = h('a', { href: blobUrl(blob), download: filename });
  document.body.append(a);
  a.click();
  a.remove();
}

// ---------- boot ----------
async function boot() {
  // Clickjacking guard: GitHub Pages cannot send `frame-ancestors`/X-Frame-Options, so refuse to run framed.
  if (window.top !== window.self) { document.body.textContent = 'Diese App kann nicht eingebettet werden.'; return; }
  const res = await fetch('data/plants.json');
  species = await res.json();
  speciesById = new Map(species.map((s) => [s.id, s]));
  reminders.initReminders({ speciesById, toast, download });
  if ('serviceWorker' in navigator) navigator.serviceWorker.register('sw.js', { scope: './' }).catch((e) => console.warn('SW', e));
  navigator.storage?.persist?.().catch(() => {});
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') { checkDue().catch(() => {}); if (view.name === 'list') go(view); }
  });
  setInterval(() => checkDue().catch(() => {}), 30 * 60 * 1000);
  go({ name: 'list' });
  checkDue().catch(() => {});
  window.__app = { checkDue, store, schedule, reminders }; // test hook (no secrets exposed)
}

boot().catch((e) => { $main.textContent = 'App konnte nicht starten: ' + e.message; });
