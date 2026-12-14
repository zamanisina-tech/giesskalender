// Reminders: app notifications + app badge while the app runs, and calendar alarms (.ics) for
// when it is closed. iOS gives web apps no scheduled local notifications without a push server,
// so the calendar alarm is the reliable channel; this module keeps both in sync.
import * as store from './store.js';
import { status, buildICS, daysUntil, parseDate } from './schedule.js';

let ctx = { speciesById: new Map(), toast: () => {}, download: () => {} };

/** Called once from boot() with app-level helpers. */
export function initReminders(c) { ctx = { ...ctx, ...c }; }

const todayKey = () => store.toISODate(new Date());

export function notificationsSupported() {
  return 'Notification' in window;
}

export function notificationState() {
  return notificationsSupported() ? Notification.permission : 'unsupported';
}

export function updateBadge(n) {
  if ('setAppBadge' in navigator) (n ? navigator.setAppBadge(n) : navigator.clearAppBadge()).catch(() => {});
}

export function duePlants(plants, now = new Date()) {
  return plants.filter((p) => status(p, ctx.speciesById.get(p.speciesId), now).days <= 0);
}

async function show(title, options) {
  // getRegistration() resolves immediately (unlike .ready, which waits forever without an active SW)
  const reg = await navigator.serviceWorker?.getRegistration().catch(() => null);
  const opts = { icon: 'icons/icon-192.png', badge: 'icons/icon-192.png', ...options };
  if (reg?.active) await reg.showNotification(title, opts);
  else new Notification(title, opts);
}

/**
 * Update the badge and notify about due plants. Notifies once per day – and again the same
 * day only if additional plants became due since the last notification.
 */
let inFlight = null;

export function checkDue(force = false) {
  // single-flight within the tab, Web Lock across tabs/windows → no duplicate notifications
  if (inFlight) return inFlight;
  const run = () => checkDueOnce(force);
  inFlight = (navigator.locks ? navigator.locks.request('giesskalender-checkDue', run) : run())
    .finally(() => { inFlight = null; });
  return inFlight;
}

async function checkDueOnce(force) {
  const plants = await store.listPlants();
  const due = duePlants(plants);
  updateBadge(due.length);
  if (!due.length || notificationState() !== 'granted') return due;

  const last = await store.getKV('lastNotified');
  const notifiedToday = last && last.date === todayKey() ? new Set(last.uids) : new Set();
  const fresh = due.filter((p) => !notifiedToday.has(p.uid));
  if (!force && fresh.length === 0) return due;

  const title = due.length === 1 ? `Zeit, ${due[0].name} zu gießen 💧` : `${due.length} Pflanzen brauchen Wasser 💧`;
  const body = due.length === 1 ? 'Tippe hier, um es abzuhaken.' : due.map((p) => p.name).join(', ');
  await show(title, { body, tag: 'due', renotify: true, data: { url: './' } });
  // record only after the notification was actually shown, so a failure is retried next check
  await store.setKV('lastNotified', { date: todayKey(), uids: due.map((p) => p.uid) });
  return due;
}

export async function requestNotifications() {
  if (!notificationsSupported()) {
    ctx.toast('Mitteilungen gibt es nur, wenn die App über „Teilen → Zum Home-Bildschirm“ installiert ist.');
    return 'unsupported';
  }
  const res = await Notification.requestPermission();
  if (res === 'granted') await checkDue(true);
  else if (res === 'denied') ctx.toast('Mitteilungen abgelehnt – in den iPhone-Einstellungen änderbar.');
  return res;
}

export async function sendTestNotification() {
  if (notificationState() !== 'granted') return ctx.toast('Mitteilungen sind nicht erlaubt.');
  await show('Test: So sieht deine Gieß-Erinnerung aus 💧', { body: 'Mitteilungen funktionieren.', tag: 'test' });
}

/** Builds the .ics with one alarm series per plant and hands it to the iOS share sheet / download. */
export async function exportCalendar() {
  const [hh, mm] = String(await store.getKV('reminderTime', '09:00')).split(':').map(Number);
  const [plants, removedUids] = await Promise.all([store.listPlants(), store.getKV('removedUids', [])]);
  // after deleting the last plant, the export still has to cancel its calendar events
  if (!plants.length && !removedUids.length) return ctx.toast('Noch keine Pflanzen angelegt');
  const ics = buildICS(plants.map((p) => ({ plant: p, species: ctx.speciesById.get(p.speciesId) })), {
    hour: hh || 0, minute: mm || 0, removedUids,
  });
  const file = new File([ics], 'pflanzen-giessen.ics', { type: 'text/calendar' });
  await store.setKV('calendarStale', false);
  await store.setKV('calendarExported', todayKey());
  if (navigator.canShare && navigator.canShare({ files: [file] }) && /iPhone|iPad/.test(navigator.userAgent)) {
    try { await navigator.share({ files: [file], title: 'Pflanzen gießen' }); return; } catch { /* fall back to download */ }
  }
  ctx.download(file, 'pflanzen-giessen.ics');
  ctx.toast('Kalenderdatei erstellt – öffnen und „Alle hinzufügen“ tippen');
}

/**
 * Banner for the plant list: shown when calendar alarms were exported before but the plan has
 * changed since (watered off-schedule, new plant, edited interval …). Returns null otherwise.
 */
export async function calendarBanner(h) {
  const [exported, stale, plants] = await Promise.all([
    store.getKV('calendarExported'), store.getKV('calendarStale', false), store.listPlants(),
  ]);
  if (!plants.length) return null;
  if (exported && !stale) return null;
  const text = exported
    ? 'Dein Gießplan hat sich geändert – Kalender-Alarme aktualisieren.'
    : 'Tipp: Kalender-Alarme einrichten, damit du auch bei geschlossener App erinnert wirst.';
  return h('div', { class: 'banner', role: 'status', 'data-testid': 'calendar-banner' },
    h('span', {}, text),
    h('button', { class: 'btn small', 'data-testid': 'banner-export', onclick: exportCalendar }, exported ? 'Aktualisieren' : 'Einrichten'));
}

const BACKUP_REMIND_DAYS = 60;
const FIRST_BACKUP_REMIND_DAYS = 14;
const BACKUP_DISMISS_DAYS = 14;
const ISO_PREFIX = /^(\d{4}-\d{2}-\d{2})/;

/**
 * Gentle backup reminder shown when the user has plants and hasn't backed up in 60+ days
 * (or 14+ days since adding their first plant with no backup yet). Dismissible for 14 days.
 */
export async function backupBanner(h, { onOpen, onDismiss } = {}) {
  const [plants, lastBackup, dismissed] = await Promise.all([
    store.listPlants(),
    store.getKV('lastBackup'),
    store.getKV('backupBannerDismissed'),
  ]);
  if (!plants.length) return null;
  const now = new Date();
  if (dismissed && ISO_PREFIX.test(dismissed)) {
    const elapsed = daysUntil(now, parseDate(dismissed.slice(0, 10)));
    if (elapsed >= 0 && elapsed < BACKUP_DISMISS_DAYS) return null;
  }
  let due = false;
  if (lastBackup && ISO_PREFIX.test(lastBackup)) {
    due = daysUntil(now, parseDate(lastBackup.slice(0, 10))) >= BACKUP_REMIND_DAYS;
  } else {
    const createdDates = plants
      .map((p) => (typeof p.createdAt === 'string' && ISO_PREFIX.test(p.createdAt) ? p.createdAt.slice(0, 10) : null))
      .filter(Boolean)
      .sort();
    if (createdDates.length) {
      due = daysUntil(now, parseDate(createdDates[0])) >= FIRST_BACKUP_REMIND_DAYS;
    }
  }
  if (!due) return null;
  return h('div', { class: 'banner backup-banner', role: 'status', 'data-testid': 'backup-banner' },
    h('span', {}, `Tipp: Sichere deine ${plants.length} Pflanzen ab und zu als Backup.`),
    h('div', { class: 'banner-actions' },
      h('button', { type: 'button', class: 'btn small', 'data-testid': 'backup-banner-open', onclick: () => onOpen?.() }, 'Sichern'),
      h('button', {
        type: 'button',
        class: 'btn small subtle',
        'data-testid': 'backup-banner-dismiss',
        onclick: async () => {
          await store.setKV('backupBannerDismissed', todayKey());
          onDismiss?.();
        },
      }, 'Später')));
}
