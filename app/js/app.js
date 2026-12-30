import * as store from './store.js';
import * as schedule from './schedule.js';
import { status, nextDue, intervalFor, isWinter, parseDate, snoozeTarget, fertilizeStatus, buildVacationPlan } from './schedule.js';
import * as reminders from './reminders.js';
import { stripJpegMetadata } from './jpeg.js';
import { checkDue, updateBadge, exportCalendar, calendarBanner, backupBanner, requestNotifications, sendTestNotification, notificationState } from './reminders.js';

const $main = document.getElementById('main');
const $toast = document.getElementById('toast');
const MAX_UPLOAD = 40e6;
const MAX_IMAGE_DIM = 16384;
const MAX_IMAGE_PIXELS = 100_000_000;
const DEFAULT_ROOMS = ['Wohnzimmer', 'Küche', 'Schlafzimmer', 'Bad', 'Arbeitszimmer', 'Flur', 'Balkon'];

const NO_ROOM = Symbol('no-room');

let species = [];
let speciesById = new Map();
let view = { name: 'list' };
let activeRoom = null; // null = all, NO_ROOM = no room, string = room name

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
const slotUrls = new Map();
function blobUrl(blob, slot = null) {
  const u = URL.createObjectURL(blob);
  if (slot) {
    const key = `${renderGen}:${slot}`;
    const prev = slotUrls.get(key);
    if (prev) URL.revokeObjectURL(prev);
    slotUrls.set(key, u);
  } else {
    objectUrls.push(u);
  }
  return u;
}
function releaseUrls() {
  objectUrls.forEach((u) => URL.revokeObjectURL(u));
  objectUrls = [];
  slotUrls.forEach((u) => URL.revokeObjectURL(u));
  slotUrls.clear();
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
let activeDetailSync = null;

// ---------- putting a view on screen ----------
const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
let mounted = null; // { name, uid } of the view currently on screen
let listScroll = 0;

/** Replaces the page content. A new view slides in and never blocks input; re-rendering the same view does not. */
function mount(...kids) {
  const same = mounted && mounted.name === view.name && mounted.uid === view.uid;
  if (mounted?.name === 'list' && !same) listScroll = window.scrollY;
  const before = same && view.name === 'list' ? cardPositions() : null;
  if (!mounted || same) delete $main.dataset.enter;
  else $main.dataset.enter = view.name === 'list' ? 'back' : 'forward';
  // replaceChildren() would print null as text, so absent sections are dropped first
  $main.replaceChildren(...kids.filter(Boolean));
  if (mounted && !same) window.scrollTo(0, view.name === 'list' ? listScroll : 0);
  mounted = { name: view.name, uid: view.uid };
  if (before) glideCards(before);
}

const cardPositions = () => new Map([...$main.querySelectorAll('.cards > .card')].map((c) => [c.dataset.uid, c.getBoundingClientRect().top]));

/** Lets cards glide to their new place when the order changed, so it stays clear where they went. */
function glideCards(before) {
  if (reducedMotion.matches) return;
  for (const c of $main.querySelectorAll('.cards > .card')) {
    const dy = before.get(c.dataset.uid) - c.getBoundingClientRect().top;
    if (!dy || Math.abs(dy) > window.innerHeight) continue; // unchanged, new or too far to follow
    c.animate([{ transform: `translateY(${dy}px)` }, { transform: 'none' }], { duration: 320, easing: 'cubic-bezier(0.22, 1, 0.36, 1)' });
  }
}

/** In-app replacement for window.confirm(); resolves to true only when the action was chosen. */
function askConfirm({ title, text, action }) {
  return new Promise((resolve) => {
    let ok = false;
    const $d = h('dialog', { class: 'sheet', 'aria-labelledby': 'sheet-title', 'aria-describedby': 'sheet-text', 'data-testid': 'confirm' },
      h('div', { class: 'sheet-body' },
        h('h2', { id: 'sheet-title' }, title),
        h('p', { id: 'sheet-text' }, text),
        h('div', { class: 'btn-stack' },
          h('button', { type: 'button', class: 'btn danger', 'data-testid': 'confirm-ok', onclick: () => { ok = true; $d.close(); } }, action),
          h('button', { type: 'button', class: 'btn', autofocus: true, 'data-testid': 'confirm-cancel', onclick: () => $d.close() }, 'Abbrechen'))));
    $d.addEventListener('click', (e) => { if (e.target === $d) $d.close(); }); // tap next to the sheet
    $d.addEventListener('close', () => { $d.remove(); resolve(ok); });
    document.body.append($d);
    $d.showModal();
  });
}

async function render() {
  const g = ++renderGen;
  activeDetailSync = null;
  releaseUrls();
  if (view.name === 'list') return renderList(g);
  if (view.name === 'add') return renderAdd(g);
  if (view.name === 'detail') return renderDetail(view.uid, g);
  if (view.name === 'settings') return renderSettings(g);
  if (view.name === 'find') return renderFind(g);
  if (view.name === 'vacation') return renderVacation(g);
}

function roomDatalist(plants, id = 'room-suggestions') {
  const rooms = new Set(DEFAULT_ROOMS);
  for (const p of plants) if (p.room) rooms.add(p.room);
  return h('datalist', { id }, [...rooms].sort((a, b) => a.localeCompare(b, 'de')).map((r) => h('option', { value: r })));
}

// ---------- list ----------
async function renderList(g) {
  const plants = await store.listPlants();
  const now = new Date();
  const allRows = plants
    .map((p) => ({ p, s: status(p, speciesById.get(p.speciesId), now), f: fertilizeStatus(p, now) }))
    .sort((a, b) => a.s.days - b.s.days || a.p.name.localeCompare(b.p.name, 'de'));
  const due = allRows.filter((r) => r.s.days <= 0);
  updateBadge(due.length);

  const rooms = [...new Set(plants.map((p) => p.room).filter(Boolean))].sort((a, b) => a.localeCompare(b, 'de'));
  const hasNoRoom = plants.some((p) => !p.room);
  if (activeRoom === NO_ROOM && !hasNoRoom) activeRoom = null;
  else if (activeRoom && activeRoom !== NO_ROOM && !rooms.includes(activeRoom)) activeRoom = null;

  const rows = activeRoom === null ? allRows
    : activeRoom === NO_ROOM ? allRows.filter((r) => !r.p.room)
      : allRows.filter((r) => r.p.room === activeRoom);

  const summaryClass = plants.length === 0 ? 'summary empty' : due.length === 0 ? 'summary ok' : 'summary due';
  const [calBanner, bkpBanner] = await Promise.all([
    calendarBanner(h),
    backupBanner(h, { onOpen: () => go({ name: 'settings' }), onDismiss: () => go({ name: 'list' }) }),
  ]);

  if (g !== renderGen) return; // a newer view was opened meanwhile
  mount(
    h('header', { class: 'top' },
      h('h1', {}, 'Meine Pflanzen'),
      plants.length ? h('button', { type: 'button', class: 'icon', 'aria-label': 'Urlaubsplan', title: 'Urlaubsplan (14 Tage)', 'data-testid': 'open-vacation', onclick: () => go({ name: 'vacation' }) }, '🏖️') : null,
      h('button', { type: 'button', class: 'icon', 'aria-label': 'Einstellungen', 'data-testid': 'open-settings', onclick: () => go({ name: 'settings' }) }, '⚙︎')),
    h('p', { class: summaryClass, 'data-testid': 'summary' },
      plants.length === 0 ? 'Noch keine Pflanzen – füge deine erste hinzu.'
        : due.length === 0 ? 'Alles gegossen 🌿' : `Heute zu gießen: ${due.length}`),
    calBanner,
    bkpBanner,
    plants.length ? h('button', { type: 'button', class: 'btn find-btn', 'data-testid': 'find-plant', onclick: () => go({ name: 'find' }) }, '📷 Welche Pflanze ist das?') : null,
    rooms.length ? h('div', { class: 'room-filters', role: 'group', 'aria-label': 'Nach Standort filtern', 'data-testid': 'room-filters' },
      h('button', { type: 'button', class: `chip ${activeRoom === null ? 'active' : ''}`, 'aria-pressed': String(activeRoom === null), 'data-testid': 'room-filter', onclick: () => { activeRoom = null; go({ name: 'list' }); } }, `Alle (${plants.length})`),
      ...rooms.map((r) => h('button', { type: 'button', class: `chip ${activeRoom === r ? 'active' : ''}`, 'aria-pressed': String(activeRoom === r), 'data-testid': 'room-filter', onclick: () => { activeRoom = r; go({ name: 'list' }); } }, r)),
      hasNoRoom ? h('button', { type: 'button', class: `chip ${activeRoom === NO_ROOM ? 'active' : ''}`, 'aria-pressed': String(activeRoom === NO_ROOM), 'data-testid': 'room-filter', onclick: () => { activeRoom = NO_ROOM; go({ name: 'list' }); } }, 'Ohne Standort') : null) : null,
    ...(plants.length === 0
      ? [h('section', { class: 'empty-state' },
        h('div', { class: 'empty-icon', 'aria-hidden': 'true' }, '🪴'),
        h('h2', {}, 'Dein Gießkalender ist noch leer'),
        h('p', {}, 'Mach ein Foto deiner Pflanze – sie wird direkt auf deinem iPhone erkannt und erinnert dich rechtzeitig ans Gießen.'),
        h('button', { type: 'button', class: 'btn primary', onclick: () => go({ name: 'add' }) }, 'Erste Pflanze hinzufügen'))]
      : []),
    h('ul', { class: 'cards', 'data-testid': 'plant-list' }, rows.map(({ p, s, f }) => {
      const sp = speciesById.get(p.speciesId);
      const spText = sp ? (sp.de === p.name ? sp.latin : `${sp.de} · ${sp.latin}`) : 'Unbekannte Art';
      const done = ticked.has(p.uid);
      return h('li', { class: `card ${s.level}${done ? ' watered' : ''}`, 'data-testid': 'plant-card', 'data-uid': p.uid },
        h('button', { type: 'button', class: 'card-main', onclick: () => go({ name: 'detail', uid: p.uid }) },
          p.photo ? h('img', { src: blobUrl(p.photo), alt: '' }) : h('div', { class: 'ph', 'aria-hidden': 'true' }, '🪴'),
          h('div', { class: 'meta' },
            h('strong', { 'data-testid': 'plant-name' }, p.name),
            h('small', { class: 'species' }, p.room ? `📍 ${p.room} · ${spText}` : spText),
            h('div', { class: 'status-row' },
              h('span', { class: 'status', 'data-testid': 'plant-status' }, s.label),
              f && f.days <= 0 ? h('span', { class: 'status fert-pill', 'data-testid': 'fert-status' }, `🌱 ${f.label}`) : null))),
        h('div', { class: 'water-wrap' },
          s.days <= 0 ? h('button', { type: 'button', class: 'snooze', 'data-testid': 'snooze', 'aria-label': `${p.name} um 2 Tage verschieben`, title: 'Erde noch feucht (+2 Tage)', onclick: () => snooze(p.uid) }, '+2T') : null,
          h('button', { type: 'button', class: 'water', 'data-testid': 'water', 'aria-label': `${p.name} gegossen`, onclick: () => water(p.uid) }, done ? '✓' : '💧')));
    })),
    h('button', { type: 'button', class: 'fab', 'data-testid': 'add-plant', onclick: () => go({ name: 'add' }) }, '+ Pflanze'),
  );
}

const WATERED_HOLD = 600; // ms the tick stays on the card before the list is sorted again
const ticked = new Set();

/** Shows the tick right where the user tapped; the list keeps still while more plants are being watered. */
function showWatered(uid) {
  ticked.add(uid);
  const card = [...$main.querySelectorAll('.cards > .card')].find((c) => c.dataset.uid === uid);
  if (card) {
    card.classList.add('watered');
    card.querySelector('.water').textContent = '✓';
  }
  setTimeout(() => {
    if (ticked.delete(uid) && ticked.size === 0 && view.name === 'list') go(view);
  }, WATERED_HOLD);
}

const watering = new Set();
async function water(uid) {
  if (watering.has(uid) || ticked.has(uid)) return; // ignore double taps while the first one is being saved
  watering.add(uid);
  try { await waterOnce(uid); } finally { watering.delete(uid); }
}

async function waterOnce(uid) {
  const day = today();
  let prevLast = null;
  let prevSnooze = null;
  let prevHistory = null;
  const p = await store.updatePlant(uid, (d) => {
    prevLast = d.lastWatered;
    prevSnooze = d.snoozeUntil ?? null;
    prevHistory = [...d.history];
    d.lastWatered = day;
    d.snoozeUntil = null;
    d.history.push(day);
  });
  if (!p) return go(view); // deleted meanwhile
  const nextHistory = [...p.history]; // persisted (capped at 100 entries)
  await store.setKV('calendarStale', true);
  toast(`${p.name} gegossen ✓`, {
    label: 'Rückgängig',
    // undo only the watering it belongs to – never overwrite later changes (including same-day waterings)
    fn: async () => {
      const reverted = await store.updatePlant(uid, (d) => {
        if (d.lastWatered !== day ||
            d.history.length !== nextHistory.length ||
            !d.history.every((x, i) => x === nextHistory[i])) return false;
        d.history = prevHistory;
        d.lastWatered = prevLast;
        if ((d.snoozeUntil ?? null) === null) d.snoozeUntil = prevSnooze;
      });
      if (reverted) await store.setKV('calendarStale', true);
      ticked.delete(uid);
      go(view);
    },
  });
  showWatered(uid);
}

function refreshPlantView(uid, plant) {
  if (plant && activeDetailSync && activeDetailSync.uid === uid) {
    activeDetailSync.sync(plant);
  } else {
    go(view);
  }
}

const snoozing = new Set();
async function snooze(uid, extraDays = 2) {
  if (snoozing.has(uid)) return;
  snoozing.add(uid);
  try {
    let prevSnooze = null;
    let target = null;
    const p = await store.updatePlant(uid, (d) => {
      prevSnooze = d.snoozeUntil ?? null;
      target = store.toISODate(snoozeTarget(d, speciesById.get(d.speciesId), new Date(), extraDays));
      d.snoozeUntil = target;
    });
    if (!p) return go(view);
    await store.setKV('calendarStale', true);
    toast(`${p.name} um ${extraDays} Tage verschoben`, {
      label: 'Rückgängig',
      fn: async () => {
        const reverted = await store.updatePlant(uid, (d) => {
          if (d.snoozeUntil !== target) return false;
          d.snoozeUntil = prevSnooze;
        });
        if (reverted) await store.setKV('calendarStale', true);
        refreshPlantView(uid, reverted);
      },
    });
    refreshPlantView(uid, p);
  } finally { snoozing.delete(uid); }
}

const fertilizing = new Set();
async function fertilize(uid) {
  if (fertilizing.has(uid)) return;
  fertilizing.add(uid);
  try {
    const day = today();
    let prevFert = null;
    const p = await store.updatePlant(uid, (d) => {
      prevFert = d.lastFertilized ?? null;
      d.lastFertilized = day;
    });
    if (!p) return go(view);
    toast(`${p.name} gedüngt 🌱`, {
      label: 'Rückgängig',
      fn: async () => {
        const reverted = await store.updatePlant(uid, (d) => {
          if (d.lastFertilized !== day) return false;
          d.lastFertilized = prevFert;
        });
        refreshPlantView(uid, reverted);
      },
    });
    refreshPlantView(uid, p);
  } finally { fertilizing.delete(uid); }
}

// ---------- add ----------
async function normalizePhoto(file) {
  if (!file || !/^image\//.test(file.type)) throw new Error('Bitte ein Foto auswählen');
  if (file.size > MAX_UPLOAD) throw new Error('Foto ist zu groß');
  const url = URL.createObjectURL(file);
  const img = new Image();
  const c = document.createElement('canvas');
  try {
    img.src = url;
    await img.decode(); // browsers apply EXIF orientation for <img>
    if (!img.naturalWidth || !img.naturalHeight ||
        img.naturalWidth > MAX_IMAGE_DIM || img.naturalHeight > MAX_IMAGE_DIM ||
        img.naturalWidth * img.naturalHeight > MAX_IMAGE_PIXELS) {
      throw new Error('Foto-Auflösung ist zu groß');
    }
    const scale = Math.min(1, 1024 / Math.max(img.naturalWidth, img.naturalHeight));
    c.width = Math.max(1, Math.round(img.naturalWidth * scale));
    c.height = Math.max(1, Math.round(img.naturalHeight * scale));
    c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
    // Re-encoding drops the original metadata (GPS location, device info) …
    const blob = await new Promise((res, rej) => c.toBlob((b) => (b ? res(b) : rej(new Error('Foto konnte nicht gelesen werden'))), 'image/jpeg', 0.85));
    // … and some engines (WebKit) add their own EXIF segment – strip every APP1–APP15/COM segment.
    return new Blob([stripJpegMetadata(new Uint8Array(await blob.arrayBuffer()))], { type: 'image/jpeg' });
  } finally {
    c.width = 0;
    c.height = 0;
    img.src = '';
    URL.revokeObjectURL(url);
  }
}

// ---------- species search (filters the native select; iOS ignores hidden <option>s, so options are rebuilt) ----------
const fold = (t) => String(t).normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();

// Fallback group mapping for the original 50 curated species (whose JSON keeps original fields untouched)
const FALLBACK_GROUP = {
  pilea: 'trop_moderate', pilosocereus: 'cactus', euphorbia_trigona: 'succulent', pelargonium: 'balcony',
  schlumbergera: 'epi_cactus', gymnocalycium: 'cactus', echinopsis: 'cactus', cleistocactus: 'cactus',
  gasteria: 'succ_shade', aloe: 'succulent', coleus: 'trop_moist', epipremnum: 'trop_moderate',
  narcissus: 'flowering', ficus_elastica: 'trop_moderate', peperomia: 'trop_dry', ctenanthe: 'trop_moist',
  calathea: 'trop_moist', monstera: 'trop_moderate', sansevieria: 'succ_shade', zamioculcas: 'trop_dry',
  spathiphyllum: 'trop_moist', phalaenopsis: 'orchid', ficus_benjamina: 'trop_moderate', ficus_lyrata: 'trop_moderate',
  philodendron: 'trop_moderate', dracaena: 'trop_dry', yucca: 'trop_dry', chlorophytum: 'trop_moderate',
  strelitzia: 'trop_moderate', maranta: 'trop_moist', anthurium: 'flowering', hoya: 'trop_dry',
  crassula: 'succulent', echeveria: 'succulent', haworthia: 'succ_shade', alocasia: 'trop_moist',
  tradescantia: 'trop_moderate', begonia: 'trop_moist', kentia: 'palm', dypsis: 'palm',
  hedera: 'trop_moderate', nephrolepis: 'fern', poinsettia: 'flowering', hippeastrum: 'flowering',
  kalanchoe: 'succulent', basil: 'herb', rosmarinus: 'herb', senecio: 'succulent',
  cactus_generic: 'cactus', succulent_generic: 'succulent',
};

const GROUP_KEYWORDS = {
  trop_dry: 'zimmerpflanze zimmerpflanzen grünpflanze blattpflanze',
  trop_moderate: 'zimmerpflanze zimmerpflanzen grünpflanze blattpflanze',
  trop_moist: 'zimmerpflanze zimmerpflanzen grünpflanze blattpflanze',
  palm: 'palme palmen zimmerpflanze zimmerpflanzen',
  bromeliad: 'bromelie bromelien zimmerpflanze zimmerpflanzen',
  balcony: 'balkon balkonpflanze balkonpflanzen terrasse blumenkasten draußen',
  container: 'kübel kübelpflanze kübelpflanzen terrasse balkon draußen',
  herb: 'kräuter kraut küchenkräuter gewürz balkon',
  edible: 'gemüse obst nutzpflanze beeren naschbalkon balkon essbar',
  succulent: 'sukkulente sukkulenten dickblatt zimmerpflanze',
  succ_shade: 'sukkulente sukkulenten dickblatt zimmerpflanze',
  cactus: 'kaktus kakteen sukkulente sukkulenten',
  epi_cactus: 'kaktus kakteen sukkulente sukkulenten',
  flowering: 'blühend blühpflanze blühpflanzen blume blumen zwiebelblume zimmerpflanze',
  orchid: 'orchidee orchideen blühpflanze zimmerpflanze',
  fern: 'farn farne zimmerpflanze',
  bog: 'fleischfressend karnivore sumpfpflanze moorpflanze zimmerpflanze',
};

export const SPECIES_CATEGORIES = [
  { id: 'all', label: 'Alle', groups: null },
  { id: 'indoor', label: 'Zimmerpflanzen', groups: new Set(['trop_dry', 'trop_moderate', 'trop_moist', 'palm', 'bromeliad']) },
  { id: 'balcony', label: 'Balkon & Kübel', groups: new Set(['balcony', 'container']) },
  { id: 'herb', label: 'Kräuter, Obst & Gemüse', groups: new Set(['herb', 'edible']) },
  { id: 'succulent', label: 'Sukkulenten & Kakteen', groups: new Set(['succulent', 'succ_shade', 'cactus', 'epi_cactus']) },
  { id: 'flowering', label: 'Blühpflanzen', groups: new Set(['flowering']) },
  { id: 'special', label: 'Orchideen, Farne & Karnivoren', groups: new Set(['orchid', 'fern', 'bog']) },
];

export function speciesGroup(s) {
  if (s.group) return s.group;
  if (FALLBACK_GROUP[s.id]) return FALLBACK_GROUP[s.id];
  const fam = (s.family || '').toLowerCase();
  if (fam === 'cactaceae') return 'cactus';
  if (fam === 'orchidaceae') return 'orchid';
  if (fam === 'arecaceae') return 'palm';
  if (fam === 'crassulaceae') return 'succulent';
  return 'trop_moderate';
}

export function matchSpecies(s, q, category = 'all') {
  const grp = speciesGroup(s);
  if (category && category !== 'all') {
    const cat = SPECIES_CATEGORIES.find((c) => c.id === category);
    if (cat && cat.groups && !cat.groups.has(grp)) return false;
  }
  const words = fold(q || '').split(/\s+/).filter(Boolean);
  if (!words.length) return true;
  const hay = fold([s.de, s.latin, ...(s.aliases || []), s.family || '', GROUP_KEYWORDS[grp] || ''].join(' '));
  return words.every((w) => hay.includes(w));
}

function speciesSearch($select, { testId = 'species-search', emptyLabel = 'Art manuell wählen …' } = {}) {
  const all = [...species].sort((a, b) => a.de.localeCompare(b.de, 'de'));
  const catPrefix = testId.replace(/-search$/, '');
  let activeCat = 'all';
  const $q = h('input', { type: 'search', class: 'species-search', 'data-testid': testId, maxlength: 40,
    placeholder: `Art suchen (${species.length} Arten) – z. B. Balkon, Kräuter, Kaktus`, autocomplete: 'off', enterkeyhint: 'search',
    'aria-label': 'Pflanzenart suchen' });
  const fill = (selectedId = $select.value) => {
    const keep = selectedId || '';
    const q = $q.value.trim();
    const filtered = Boolean(q || activeCat !== 'all');
    const hits = filtered ? all.filter((s) => matchSpecies(s, q, activeCat)) : all;
    $select.replaceChildren(
      h('option', { value: '' }, filtered ? `${hits.length} Treffer – Art wählen …` : emptyLabel),
      ...hits.map((s) => h('option', { value: s.id }, `${s.de} – ${s.latin}`)));
    if (keep && !hits.some((s) => s.id === keep)) {
      const s = speciesById.get(keep); // never drop the current choice from the list
      if (s) $select.append(h('option', { value: s.id }, `${s.de} – ${s.latin}`));
    }
    $select.value = keep;
  };
  const $chips = h('div', {
    class: 'species-categories',
    role: 'group',
    'aria-label': 'Pflanzenkategorie filtern',
    'data-testid': `${catPrefix}-categories`,
  });
  const chipBtns = SPECIES_CATEGORIES.map((cat) => {
    const btn = h('button', {
      type: 'button',
      class: `chip${cat.id === activeCat ? ' active' : ''}`,
      'aria-pressed': cat.id === activeCat ? 'true' : 'false',
      'data-testid': `${catPrefix}-cat-${cat.id}`,
      onclick: (e) => {
        e.preventDefault();
        activeCat = cat.id;
        for (const { id, el } of chipBtns) {
          const isAct = id === activeCat;
          el.classList.toggle('active', isAct);
          el.setAttribute('aria-pressed', isAct ? 'true' : 'false');
        }
        fill();
      },
    }, cat.label);
    $chips.append(btn);
    return { id: cat.id, el: btn };
  });
  $q.addEventListener('input', () => fill());
  const $wrap = h('div', { class: 'species-search-wrap' }, $q, $chips);
  $wrap.sync = (selectedId) => fill(selectedId);
  return $wrap;
}

async function renderAdd(g) {
  const existingPlants = await store.listPlants();
  const state = { photo: null, embedding: null, speciesId: null, suggestions: [], selection: 0, pending: false, manual: false };
  const $preview = h('div', { class: 'preview' },
    h('label', { for: 'photo', class: 'ph big photo-drop' },
      h('span', { class: 'photo-drop-icon', 'aria-hidden': 'true' }, '📷'),
      h('span', { class: 'photo-drop-title' }, 'Pflanze fotografieren'),
      h('span', { class: 'photo-drop-sub' }, 'Erkennung direkt auf deinem iPhone')));
  const $photoBtn = h('label', { for: 'photo', class: 'btn photo-btn' }, '📷 Foto aufnehmen oder auswählen');
  const $status = h('p', { class: 'hint recognition-status', 'data-testid': 'recognition-status', 'aria-live': 'polite' });
  const $suggest = h('div', { class: 'suggest', 'data-testid': 'suggestions' });
  const $select = h('select', { 'data-testid': 'species-select', 'aria-label': 'Pflanzenart', onchange: () => { state.manual = true; pick($select.value || null); } },
    h('option', { value: '' }, 'Art manuell wählen …'),
    [...species].sort((a, b) => a.de.localeCompare(b.de, 'de')).map((s) => h('option', { value: s.id }, `${s.de} – ${s.latin}`)));
  const $speciesSearch = speciesSearch($select);
  const $name = h('input', { type: 'text', maxlength: 60, required: true, 'data-testid': 'name', autocomplete: 'off', placeholder: 'z. B. Ufopflanze Wohnzimmer' });
  const $room = h('input', { type: 'text', maxlength: 40, list: 'room-suggestions', 'data-testid': 'room', autocomplete: 'off', placeholder: 'z. B. Wohnzimmer, Küche (optional)' });
  const $interval = h('input', { type: 'number', min: 1, max: 90, inputmode: 'numeric', 'data-testid': 'interval' });
  const $last = h('input', { type: 'date', value: today(), max: today(), 'data-testid': 'last-watered' });
  const $notes = h('textarea', { rows: 2, maxlength: 500, 'data-testid': 'notes', placeholder: 'z. B. nur von unten gießen, keine direkte Sonne' });
  const $fertInterval = h('input', { type: 'number', min: 7, max: 180, inputmode: 'numeric', 'data-testid': 'fertilize-interval', placeholder: 'optional, z. B. 28' });
  const $care = h('p', { class: 'care', 'data-testid': 'care' });
  let intervalTouched = false;
  $interval.addEventListener('input', () => { intervalTouched = true; });

  function pick(id) {
    state.speciesId = id;
    const sp = speciesById.get(id);
    $speciesSearch.sync(id || '');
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
    $preview.replaceChildren(h('img', { src: blobUrl(state.photo, 'add-preview'), alt: 'Foto der Pflanze' }));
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
      const fi = $fertInterval.value.trim() ? Number($fertInterval.value) : null;
      const plant = await store.putPlant({
        uid: store.newUid(),
        name: $name.value || sp?.de || 'Pflanze',
        speciesId: state.speciesId,
        room: $room.value.trim() || null,
        notes: $notes.value,
        customInterval: !sp || (intervalTouched && iv !== seasonal) ? (iv || 7) : null,
        fertilizeInterval: fi,
        lastFertilized: null,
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
  mount(
    h('header', { class: 'top' },
      h('button', { type: 'button', class: 'icon back', 'aria-label': 'Zurück', onclick: () => go({ name: 'list' }) }, '‹'),
      h('h1', {}, 'Neue Pflanze')),
    h('form', { class: 'form', onsubmit: save, 'data-testid': 'add-form' },
      $file,
      $preview,
      $photoBtn,
      $status, $own, $suggest,
      $speciesSearch,
      h('div', { class: 'select-wrap' }, $select),
      $care,
      h('section', { class: 'panel form-panel' },
        h('label', {}, 'Name', $name),
        h('label', {}, 'Standort / Zimmer', $room),
        roomDatalist(existingPlants),
        h('label', {}, 'Gießen alle … Tage', $interval),
        h('label', {}, 'Zuletzt gegossen', $last),
        h('details', { class: 'more-fields' },
          h('summary', {}, 'Notizen & Düngen (optional)'),
          h('div', { class: 'more-fields-body' },
            h('label', {}, 'Notizen', $notes),
            h('label', {}, 'Düngen alle … Tage', $fertInterval)))),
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
      if (watered) { d.lastWatered = today(); d.snoozeUntil = null; d.history.push(d.lastWatered); }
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
    $preview.replaceChildren(h('img', { src: blobUrl(photo, 'find-preview'), alt: 'Foto der Pflanze' }));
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
  mount(
    h('header', { class: 'top' },
      h('button', { type: 'button', class: 'icon back', 'aria-label': 'Zurück', onclick: () => go({ name: 'list' }) }, '‹'),
      h('h1', {}, 'Welche Pflanze ist das?')),
    $preview,
    $file,
    h('label', { for: 'find-photo', class: 'btn photo-btn' }, '📷 Foto aufnehmen oder auswählen'),
    $status, $results);
}

// ---------- detail ----------
async function renderDetail(uid, g) {
  const [p, allPlants] = await Promise.all([store.getPlant(uid), store.listPlants()]);
  if (!p) return go({ name: 'list' });
  const sp = speciesById.get(p.speciesId);
  const s = status(p, sp);
  const f = fertilizeStatus(p);
  const origName = p.name;
  const origSpeciesId = p.speciesId || null;
  const origRoom = p.room || null;
  const origNotes = p.notes || '';
  const origLast = p.lastWatered;
  const origInterval = String(intervalFor(p, sp, new Date()));
  const origFertInterval = p.fertilizeInterval ?? null;
  let origLastFert = p.lastFertilized || null;
  const $interval = h('input', { type: 'number', min: 1, max: 90, value: origInterval, 'data-testid': 'detail-interval' });
  const $name = h('input', { type: 'text', maxlength: 60, value: p.name, 'data-testid': 'detail-name' });
  const $room = h('input', { type: 'text', maxlength: 40, list: 'detail-room-suggestions', value: p.room || '', 'data-testid': 'detail-room', autocomplete: 'off', placeholder: 'z. B. Wohnzimmer, Küche' });
  const $last = h('input', {
    type: 'date',
    value: p.lastWatered,
    max: p.lastWatered > today() ? null : today(),
    'data-testid': 'detail-last-watered',
  });
  $last.addEventListener('input', () => { $last.max = today(); });
  const $notes = h('textarea', { rows: 3, maxlength: 500, 'data-testid': 'detail-notes', placeholder: 'z. B. nur von unten gießen, keine direkte Sonne' }, p.notes || '');
  $notes.value = p.notes || '';
  const $fertInterval = h('input', { type: 'number', min: 7, max: 180, inputmode: 'numeric', value: p.fertilizeInterval ?? '', 'data-testid': 'detail-fertilize-interval', placeholder: 'optional, z. B. 28' });
  const $lastFert = h('input', {
    type: 'date',
    value: p.lastFertilized || '',
    max: p.lastFertilized && p.lastFertilized > today() ? null : today(),
    'data-testid': 'detail-last-fertilized',
  });
  $lastFert.addEventListener('input', () => { $lastFert.max = today(); });
  // species can be corrected later (e.g. when the photo recognition was wrong)
  const $species = h('select', { id: 'detail-species-select', 'data-testid': 'detail-species', 'aria-label': 'Pflanzenart' },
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

  const $heroWrap = h('div', { class: 'hero-wrap' },
    ...(p.photo ? [h('img', { class: 'hero', src: blobUrl(p.photo, 'detail-hero'), alt: '' })] : []));
  const $changeFile = h('input', { type: 'file', accept: 'image/*', class: 'visually-hidden', id: 'change-photo', 'data-testid': 'detail-change-photo' });
  const $refFile = h('input', { type: 'file', accept: 'image/*', class: 'visually-hidden', id: 'ref-photo', 'data-testid': 'detail-add-photo' });
  const $refInfo = h('p', { class: 'hint', 'data-testid': 'detail-refs' }, `Vergleichsfotos: ${store.plantRefs(p).length}`);
  const $clearRefsBtn = h('button', {
    type: 'button',
    class: 'btn subtle',
    'data-testid': 'detail-clear-refs',
    hidden: !(p.refs && p.refs.length),
    onclick: async () => {
      if (!await askConfirm({ title: 'Vergleichsfotos entfernen?', text: 'Das Titelbild bleibt erhalten.', action: 'Entfernen' })) return;
      const cur = await store.updatePlant(uid, (d) => { d.refs = []; });
      if (!cur) return go({ name: 'list' });
      if (g !== renderGen) return;
      $refInfo.textContent = `Vergleichsfotos: ${store.plantRefs(cur).length}`;
      $clearRefsBtn.hidden = true;
      toast('Zusätzliche Vergleichsfotos entfernt');
    },
  }, 'Zusätzliche Vergleichsfotos zurücksetzen');

  let photoBusy = false;
  $changeFile.addEventListener('change', async () => {
    const f0 = $changeFile.files[0];
    if (!f0 || photoBusy) return;
    photoBusy = true;
    $refInfo.textContent = 'Titelbild wird gespeichert …';
    try {
      const photo = await normalizePhoto(f0);
      let emb = null;
      try {
        const { embedImage } = await import('./classifier.js');
        emb = Array.from(await embedImage(photo));
      } catch { /* photo still gets updated; old main embedding moves to refs and main vector clears */ }
      const cur = await store.updatePlant(uid, (d) => {
        if (d.embedding) d.refs = [...d.refs, d.embedding].slice(-store.MAX_REFS);
        d.embedding = emb;
      }, { photo });
      if (!cur) throw new Error('Pflanze wurde gelöscht');
      if (g !== renderGen) return;
      $heroWrap.replaceChildren(h('img', { class: 'hero', src: blobUrl(cur.photo, 'detail-hero'), alt: '' }));
      $refInfo.textContent = `Vergleichsfotos: ${store.plantRefs(cur).length} – Titelbild aktualisiert ✓`;
      $clearRefsBtn.hidden = !(cur.refs && cur.refs.length);
      toast('Titelbild aktualisiert ✓');
    } catch (e) { if (g === renderGen) $refInfo.textContent = 'Titelbild konnte nicht gespeichert werden: ' + e.message; }
    finally { photoBusy = false; $changeFile.value = ''; }
  });

  $refFile.addEventListener('change', async () => {
    const f0 = $refFile.files[0];
    if (!f0 || photoBusy) return;
    photoBusy = true;
    $refInfo.textContent = 'Foto wird gelernt …';
    try {
      const photo = await normalizePhoto(f0);
      const { embedImage } = await import('./classifier.js');
      const emb = Array.from(await embedImage(photo));
      const hadPhoto = !!(await store.getPlant(uid))?.photo;
      const cur = await store.updatePlant(uid, (d) => {
        if (!hadPhoto && !d.embedding) d.embedding = emb; else d.refs = [...d.refs, emb].slice(-store.MAX_REFS);
      }, hadPhoto ? {} : { photo });
      if (!cur) throw new Error('Pflanze wurde gelöscht');
      if (g !== renderGen) return;
      if (!hadPhoto && cur.photo) {
        $heroWrap.replaceChildren(h('img', { class: 'hero', src: blobUrl(cur.photo, 'detail-hero'), alt: '' }));
      }
      $refInfo.textContent = `Vergleichsfotos: ${store.plantRefs(cur).length} – gespeichert ✓`;
      $clearRefsBtn.hidden = !(cur.refs && cur.refs.length);
    } catch (e) { if (g === renderGen) $refInfo.textContent = 'Foto konnte nicht gelernt werden: ' + e.message; }
    finally { photoBusy = false; $refFile.value = ''; }
  });

  const removeHistoryAt = async (idx, dateStr) => {
    let prevHistory = null;
    let prevLast = null;
    let prevSnooze = null;
    let nextHistory = null;
    let nextLast = null;
    let nextSnooze = null;
    const updated = await store.updatePlant(uid, (d) => {
      if (d.history[idx] !== dateStr) return false;
      prevHistory = [...d.history];
      prevLast = d.lastWatered;
      prevSnooze = d.snoozeUntil ?? null;
      const wasNewest = idx === d.history.length - 1;
      d.history.splice(idx, 1);
      if (wasNewest && d.history.length > 0) {
        d.lastWatered = d.history[d.history.length - 1];
        d.snoozeUntil = null;
      }
      nextHistory = [...d.history];
      nextLast = d.lastWatered;
      nextSnooze = d.snoozeUntil ?? null;
    });
    if (!updated) return go(view);
    await store.setKV('calendarStale', true);
    toast(updated.history.length ? 'Gießeintrag entfernt' : 'Verlauf geleert – letztes Gießdatum oben anpassbar', {
      label: 'Rückgängig',
      fn: async () => {
        const reverted = await store.updatePlant(uid, (d) => {
          if (d.history.length !== nextHistory.length ||
              !d.history.every((x, i) => x === nextHistory[i]) ||
              d.lastWatered !== nextLast) return false;
          d.history = prevHistory;
          d.lastWatered = prevLast;
          if ((d.snoozeUntil ?? null) === nextSnooze) d.snoozeUntil = prevSnooze;
        });
        if (reverted) await store.setKV('calendarStale', true);
        go(view);
      },
    });
    go(view);
  };

  const save = async (ev) => {
    ev.preventDefault();
    const nsp = speciesById.get($species.value) || null;
    const nextSpeciesId = nsp ? nsp.id : null;
    const iv = Number($interval.value);
    const seasonal = nsp ? (isWinter(new Date()) ? nsp.winter : nsp.summer) : null;
    const nextRoom = $room.value.trim() || null;
    const fi = $fertInterval.value.trim() ? Number($fertInterval.value) : null;
    const lf = $lastFert.value.trim() || null;
    try {
      // write only fields actually changed in this form (concurrent watering/photos/refs stay intact)
      const saved = await store.updatePlant(uid, (d) => {
        if ($name.value !== origName) d.name = $name.value;
        if (nextSpeciesId !== origSpeciesId) d.speciesId = nextSpeciesId;
        if (nextRoom !== origRoom) d.room = nextRoom;
        if ($notes.value !== origNotes) d.notes = $notes.value;
        if ($interval.value !== origInterval || nextSpeciesId !== origSpeciesId) d.customInterval = iv === seasonal ? null : iv;
        if (fi !== origFertInterval) d.fertilizeInterval = fi;
        if (lf !== origLastFert) d.lastFertilized = lf;
        if ($last.value && $last.value !== origLast) {
          d.lastWatered = $last.value;
          d.snoozeUntil = null;
        }
      });
      if (!saved) throw new Error('Diese Pflanze gibt es nicht mehr.');
      await store.setKV('calendarStale', true);
      toast('Gespeichert');
      go({ name: 'list' });
    } catch (e) { toast(e.message); }
  };
  const del = async () => {
    if (!await askConfirm({ title: `„${p.name}“ löschen?`, text: 'Foto, Notizen und Gießverlauf werden dauerhaft entfernt.', action: 'Pflanze löschen' })) return;
    await store.deletePlant(uid);
    const removed = await store.getKV('removedUids', []);
    await store.setKV('removedUids', [...removed, uid].slice(-200));
    await store.setKV('calendarStale', true);
    toast('Gelöscht');
    go({ name: 'list' });
  };

  const $statusLine = h('p', { class: `status-line ${s.level}`, 'data-testid': 'detail-status' }, `${s.label} · nächster Termin ${nextDue(p, sp).toLocaleDateString('de-DE')}`);
  const $fertLine = f ? h('p', { class: `status-line fert-line ${f.level}`, 'data-testid': 'detail-fert-status' }, `🌱 ${f.label} · nächstes Düngen ${f.due.toLocaleDateString('de-DE')}`) : null;
  const $snoozeBtn = h('button', { type: 'button', class: 'btn', 'data-testid': 'detail-snooze', hidden: s.days > 0, onclick: () => snooze(p.uid) }, '🕒 Erde noch feucht (+2 Tage)');
  const $fertBtn = p.fertilizeInterval ? h('button', { type: 'button', class: 'btn', 'data-testid': 'detail-fertilize', onclick: () => fertilize(p.uid) }, '🌱 Heute gedüngt') : null;
  const $quickActions = h('div', { class: 'btn-row quick-actions', hidden: s.days > 0 && !$fertBtn }, $snoozeBtn, $fertBtn);
  const syncDetailStatus = (cur) => {
    if (g !== renderGen) return;
    const csp = speciesById.get(cur.speciesId);
    const ns = status(cur, csp);
    $statusLine.className = `status-line ${ns.level}`;
    $statusLine.textContent = `${ns.label} · nächster Termin ${nextDue(cur, csp).toLocaleDateString('de-DE')}`;
    $snoozeBtn.hidden = ns.days > 0;
    $quickActions.hidden = $snoozeBtn.hidden && !$fertBtn;
    if ($fertLine) {
      const nf = fertilizeStatus(cur);
      if (nf) {
        $fertLine.className = `status-line fert-line ${nf.level}`;
        $fertLine.textContent = `🌱 ${nf.label} · nächstes Düngen ${nf.due.toLocaleDateString('de-DE')}`;
      }
      if (($lastFert.value.trim() || null) === origLastFert) {
        $lastFert.value = cur.lastFertilized || '';
        origLastFert = cur.lastFertilized || null;
      }
    }
  };
  const historyItems = p.history.map((d, idx) => ({ d, idx })).reverse().slice(0, 15);

  if (g !== renderGen) return; // a newer view was opened meanwhile
  activeDetailSync = { uid, sync: syncDetailStatus };
  mount(
    h('header', { class: 'top' },
      h('button', { type: 'button', class: 'icon back', 'aria-label': 'Zurück', onclick: () => go({ name: 'list' }) }, '‹'),
      h('h1', {}, p.name)),
    $heroWrap,
    $statusLine,
    ...($fertLine ? [$fertLine] : []),
    $quickActions,
    ...(sp ? [h('p', { class: 'care' }, h('strong', {}, `${sp.de} (${sp.latin})`), h('br'), `Licht: ${sp.light}. ${sp.tip}`)] : []),
    h('form', { class: 'form', onsubmit: save },
      h('section', { class: 'panel form-panel' },
        h('label', {}, 'Name', $name),
        h('div', { class: 'field' },
          h('label', { class: 'field-label', for: 'detail-species-select' }, 'Art'),
          speciesSearch($species, { testId: 'detail-species-search', emptyLabel: 'Unbekannte Art' }),
          h('div', { class: 'select-wrap' }, $species)),
        h('label', {}, 'Standort / Zimmer', $room),
        roomDatalist(allPlants, 'detail-room-suggestions'),
        h('label', {}, 'Gießen alle … Tage', $interval),
        h('label', {}, 'Zuletzt gegossen', $last),
        h('label', {}, 'Notizen', $notes),
        h('label', {}, 'Düngen alle … Tage (optional)', $fertInterval),
        h('label', {}, 'Zuletzt gedüngt', $lastFert)),
      h('button', { type: 'submit', class: 'btn primary', 'data-testid': 'detail-save' }, 'Speichern')),
    h('section', { class: 'panel photo-panel' },
      h('h2', {}, '📷 Fotos & Wiedererkennen'),
      h('p', { class: 'hint' }, 'Weitere Fotos dieser Pflanze (andere Seite, anderes Licht) helfen der App, sie bei „Welche Pflanze ist das?“ sicher zu erkennen.'),
      $refInfo,
      h('div', { class: 'btn-stack' },
        $changeFile,
        h('label', { for: 'change-photo', class: 'btn' }, p.photo ? 'Titelbild ändern' : 'Titelbild hinzufügen'),
        $refFile,
        h('label', { for: 'ref-photo', class: 'btn' }, 'Weiteres Foto hinzufügen'),
        $clearRefsBtn)),
    h('section', { class: 'panel history-panel' },
      h('h2', {}, 'Verlauf'),
      historyItems.length
        ? h('ul', { class: 'history', 'data-testid': 'history-list' }, historyItems.map(({ d, idx }) =>
          h('li', {},
            h('span', {}, fmtDate(d)),
            h('button', {
              type: 'button',
              class: 'history-del',
              'data-testid': 'history-remove',
              'aria-label': `Gießeintrag vom ${fmtDate(d)} entfernen`,
              onclick: () => removeHistoryAt(idx, d),
            }, '×'))))
        : h('p', { class: 'hint' }, 'Noch keine Gießeinträge.')),
    h('button', { type: 'button', class: 'btn danger', 'data-testid': 'delete', onclick: del }, 'Pflanze löschen'),
  );
}

// ---------- vacation / sitter plan ----------
async function renderVacation(g) {
  const plants = await store.listPlants();
  let horizon = view.days || 14;
  const entries = plants.map((p) => ({ plant: p, species: speciesById.get(p.speciesId) }));
  const $planView = h('div', { class: 'vacation-plan', 'data-testid': 'vacation-plan' });
  const $textBox = h('pre', { class: 'vacation-text', 'data-testid': 'vacation-text' });
  let currentText = '';

  const fillPlan = () => {
    const plan = buildVacationPlan(entries, { days: horizon, now: new Date() });
    currentText = plan.text;
    $textBox.textContent = plan.text;
    const todayIso = today();
    if (!plan.days.length) {
      $planView.replaceChildren(h('section', { class: 'panel' },
        h('p', {}, `In den nächsten ${horizon} Tagen muss keine Pflanze gegossen werden.`)));
      return;
    }
    $planView.replaceChildren(...plan.days.map((day) => h('section', { class: 'panel vacation-day' },
      h('h2', {}, `${fmtDate(day.iso)}${day.iso === todayIso ? ' (heute)' : ''}`),
      h('ul', { class: 'vacation-list' }, day.entries.map(({ plant, overdue }) => h('li', {},
        h('strong', {}, plant.name),
        plant.room ? h('span', { class: 'room-inline' }, ` · ${plant.room}`) : null,
        overdue ? h('span', { class: 'overdue-inline' }, ' · überfällig') : null,
        plant.notes ? h('small', { class: 'note-inline' }, plant.notes) : null))))));
  };
  fillPlan();

  const copyPlan = async () => {
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(currentText);
        return toast('Gießplan kopiert ✓');
      }
    } catch { /* fall back to download */ }
    download(new Blob([currentText], { type: 'text/plain;charset=utf-8' }), `giessplan-${horizon}-tage.txt`);
    toast('Gießplan als Textdatei geladen');
  };

  const sharePlan = async () => {
    if (navigator.share) {
      try {
        await navigator.share({ title: `Gießplan (${horizon} Tage)`, text: currentText });
        return;
      } catch (e) {
        if (e?.name === 'AbortError') return;
      }
    }
    await copyPlan();
  };

  if (g !== renderGen) return;
  mount(
    h('header', { class: 'top' },
      h('button', { type: 'button', class: 'icon back', 'aria-label': 'Zurück', onclick: () => go({ name: 'list' }) }, '‹'),
      h('h1', {}, 'Urlaubsplan')),
    h('p', { class: 'hint vacation-intro' }, 'Übersicht zum Teilen mit Nachbarn oder Freunden, wenn jemand anderes gießt.'),
    h('div', { class: 'room-filters', role: 'group', 'aria-label': 'Zeitraum wählen' },
      ...[7, 14, 21, 30].map((d) => h('button', {
        type: 'button',
        class: `chip ${horizon === d ? 'active' : ''}`,
        'data-testid': `vacation-days-${d}`,
        onclick: () => { view = { name: 'vacation', days: d }; go(view); },
      }, `${d} Tage`))),
    h('div', { class: 'btn-row vacation-actions' },
      h('button', { type: 'button', class: 'btn primary', 'data-testid': 'vacation-share', onclick: sharePlan }, '📤 Plan teilen'),
      h('button', { type: 'button', class: 'btn', 'data-testid': 'vacation-copy', onclick: copyPlan }, '📋 Text kopieren')),
    $planView,
    h('details', { class: 'panel vacation-raw' },
      h('summary', {}, 'Textvorschau zum Kopieren'),
      $textBox),
  );
}

// ---------- settings ----------
let importing = false;

async function renderSettings(g) {
  const [time, lastBackup] = await Promise.all([
    store.getKV('reminderTime', '09:00'),
    store.getKV('lastBackup'),
  ]);
  const $time = h('input', { type: 'time', value: time, 'data-testid': 'reminder-time', onchange: async () => { await store.setKV('reminderTime', $time.value || '09:00'); await store.setKV('calendarStale', true); } });
  const notif = notificationState();
  const standalone = matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
  const $import = h('input', { type: 'file', accept: 'application/json,.json', class: 'visually-hidden', id: 'import', 'data-testid': 'import-input' });
  $import.addEventListener('change', async () => {
    const f = $import.files[0];
    if (!f) return;
    if (importing) return toast('Import läuft bereits …');
    importing = true;
    try {
      if (f.size > 60e6) throw new Error('Datei zu groß');
      const n = await store.importBackup(await f.text(), new Set(speciesById.keys()));
      if (n > 0) {
        await store.setKV('calendarStale', true);
        await store.setKV('lastBackup', today());
      }
      toast(`${n} Pflanzen importiert`);
      go({ name: 'list' });
    } catch (e) { toast(e.message); }
    finally { importing = false; $import.value = ''; }
  });
  const $lastBackupInfo = h('p', { class: 'hint', 'data-testid': 'last-backup-info' }, lastBackup ? `Letztes Backup: ${fmtDate(lastBackup)}` : 'Noch kein Backup erstellt.');
  const doExport = async (full) => {
    const json = await store.exportBackup({ full });
    const d = today();
    await store.setKV('lastBackup', d);
    $lastBackupInfo.textContent = `Letztes Backup: ${fmtDate(d)}`;
    download(new Blob([json], { type: 'application/json' }), full ? 'pflanzen-backup-mit-fotos.json' : 'pflanzen-backup.json');
  };
  if (g !== renderGen) return; // a newer view was opened meanwhile
  mount(
    h('header', { class: 'top' },
      h('button', { type: 'button', class: 'icon back', 'aria-label': 'Zurück', onclick: () => go({ name: 'list' }) }, '‹'),
      h('h1', {}, 'Erinnerungen')),
    h('section', { class: 'panel' },
      h('h2', {}, '⏰ Alarm im iPhone-Kalender (empfohlen)'),
      h('p', {}, 'Legt für jede Pflanze einen Termin mit Alarm an („💧 Ufopflanze gießen“). Funktioniert auch, wenn die App geschlossen ist. Nach dem Hinzufügen oder Ändern von Pflanzen erneut exportieren – bestehende Termine werden dabei aktualisiert.'),
      h('label', { class: 'time-field' }, 'Uhrzeit der Erinnerung', $time),
      h('button', { type: 'button', class: 'btn primary', 'data-testid': 'export-ics', onclick: exportCalendar }, 'Kalender-Erinnerungen erstellen')),
    h('section', { class: 'panel' },
      h('h2', {}, '🏖️ Urlaubs- & Gießvertretungs-Plan'),
      h('p', {}, 'Erstellt eine kompakte Übersicht aller Gießtermine der nächsten 14 Tage zum Teilen per Nachricht oder Ausdruck.'),
      h('button', { type: 'button', class: 'btn', 'data-testid': 'settings-vacation', onclick: () => go({ name: 'vacation' }) }, 'Urlaubsplan öffnen')),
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
      $lastBackupInfo,
      h('div', { class: 'btn-stack' },
        h('button', { type: 'button', class: 'btn', 'data-testid': 'export-backup', onclick: () => doExport(false) }, 'Backup exportieren'),
        h('button', { type: 'button', class: 'btn', 'data-testid': 'export-backup-full', onclick: () => doExport(true) }, 'Backup mit Fotos exportieren (für neues iPhone)'),
        $import,
        h('label', { for: 'import', class: 'btn' }, 'Backup importieren'))),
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
