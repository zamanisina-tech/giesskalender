// Pure scheduling logic (no DOM, no storage) – unit-testable.

export const DAY_MS = 86400000;

/** Winter rest period for most houseplants: November – February. */
export function isWinter(date) {
  const m = date.getMonth();
  return m >= 10 || m <= 1;
}

export function startOfDay(d) {
  const x = new Date(d);
  x.setHours(0, 0, 0, 0);
  return x;
}

/** DST-safe calendar day arithmetic. */
export function addDays(d, n) {
  const x = new Date(d);
  x.setDate(x.getDate() + n);
  return x;
}

export function clampInterval(n) {
  const v = Math.round(Number(n));
  return Number.isFinite(v) ? Math.min(Math.max(v, 1), 90) : 7;
}

export function intervalFor(plant, species, date) {
  if (plant.customInterval) return clampInterval(plant.customInterval);
  if (!species) return 7;
  return clampInterval(isWinter(date) ? species.winter : species.summer);
}

/** Parse 'YYYY-MM-DD' as a LOCAL date (new Date('YYYY-MM-DD') would be UTC midnight). */
export function parseDate(s) {
  if (s instanceof Date) return startOfDay(s);
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(s));
  if (!m) return startOfDay(new Date(s));
  const date = new Date(0);
  date.setFullYear(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
  return startOfDay(date);
}

export function nextDue(plant, species) {
  const last = parseDate(plant.lastWatered);
  return startOfDay(addDays(last, intervalFor(plant, species, last)));
}

function calendarDay(value) {
  const date = new Date(value);
  const utc = new Date(0);
  utc.setUTCFullYear(date.getFullYear(), date.getMonth(), date.getDate());
  return utc.getTime() / DAY_MS;
}

export function daysUntil(date, now = new Date()) {
  return calendarDay(date) - calendarDay(now);
}

export function status(plant, species, now = new Date()) {
  const days = daysUntil(nextDue(plant, species), now);
  let label;
  if (days < 0) label = `überfällig seit ${-days} ${-days === 1 ? 'Tag' : 'Tagen'}`;
  else if (days === 0) label = 'heute gießen';
  else if (days === 1) label = 'morgen gießen';
  else label = `in ${days} Tagen gießen`;
  const level = days < 0 ? 'overdue' : days === 0 ? 'due' : days <= 2 ? 'soon' : 'ok';
  return { days, label, level };
}

/** Due dates from the next due date (or today, if overdue) up to `horizonDays` ahead. */
export function upcoming(plant, species, now = new Date(), horizonDays = 365, earliest = null) {
  const today = startOfDay(now);
  let d = nextDue(plant, species);
  const floor = earliest ? startOfDay(earliest) : today; // overdue plants are scheduled for this day
  if (d < floor) d = floor;
  const end = calendarDay(today) + horizonDays;
  const out = [];
  while (calendarDay(d) <= end && out.length < 400) {
    out.push(d);
    d = addDays(d, intervalFor(plant, species, d));
  }
  return out;
}

/** Split due dates into runs with a constant gap → one RRULE each. */
export function runs(dates) {
  const out = [];
  let i = 0;
  while (i < dates.length) {
    const start = dates[i];
    if (i + 1 >= dates.length) { out.push({ start, interval: 1, count: 1 }); break; }
    const gap = daysUntil(dates[i + 1], start);
    let count = 2;
    while (i + count < dates.length && daysUntil(dates[i + count], dates[i + count - 1]) === gap) count++;
    out.push({ start, interval: gap, count });
    i += count;
  }
  return out;
}

// ---------- iCalendar (RFC 5545) ----------

/** Escape TEXT values – prevents property injection via plant names (\n, ;, ,). */
export function icsEscape(s) {
  return String(s)
    .replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g, '')
    .replace(/\\/g, '\\\\')
    .replace(/\r\n|\r|\n/g, '\\n')
    .replace(/;/g, '\\;')
    .replace(/,/g, '\\,');
}

/** Fold lines to 75 octets (UTF-8 aware). */
export function icsFold(line) {
  const enc = new TextEncoder();
  if (enc.encode(line).length <= 75) return line;
  const parts = [];
  let cur = '';
  let curLen = 0;
  for (const ch of line) {
    const l = enc.encode(ch).length;
    const limit = parts.length === 0 ? 75 : 74; // continuation lines start with a space
    if (curLen + l > limit) { parts.push(cur); cur = ''; curLen = 0; }
    cur += ch; curLen += l;
  }
  parts.push(cur);
  return parts.join('\r\n ');
}

const pad = (n, w = 2) => String(n).padStart(w, '0');
const icsLocal = (d, hh, mm) => `${pad(d.getFullYear(), 4)}${pad(d.getMonth() + 1)}${pad(d.getDate())}T${pad(hh)}${pad(mm)}00`;
const icsUtc = (d) => d.toISOString().replace(/[-:]/g, '').replace(/\.\d{3}/, '');

const MAX_RUNS = 4; // per plant; unused slots are emitted as CANCELLED so re-imports clean up

/**
 * @param entries [{plant, species}]
 * @param removedUids plant uids deleted since last export (their events get cancelled)
 */
export function buildICS(entries, { hour = 9, minute = 0, now = new Date(), removedUids = [] } = {}) {
  const L = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//Pflanzen-Giesskalender//DE', 'CALSCALE:GREGORIAN', 'METHOD:PUBLISH',
    'X-WR-CALNAME:Pflanzen gießen'];
  const stamp = icsUtc(now);
  const seq = Math.floor(now.getTime() / 1000) % 2147483647;
  const uidSafe = (s) => String(s).replace(/[^A-Za-z0-9-]/g, '');
  const current = new Set(entries.map(({ plant }) => uidSafe(plant.uid)));
  // If today's reminder time has already passed, an overdue plant's first alarm goes to tomorrow –
  // an alarm in the past would never ring (the app itself reminds about it today).
  const passed = now.getHours() * 60 + now.getMinutes() >= hour * 60 + minute;
  const earliest = passed ? addDays(startOfDay(now), 1) : startOfDay(now);
  const cancelled = (uid) => {
    L.push('BEGIN:VEVENT', `UID:${uid}`, `DTSTAMP:${stamp}`, `SEQUENCE:${seq}`, 'STATUS:CANCELLED',
      `DTSTART:${icsLocal(startOfDay(now), hour, minute)}`, 'SUMMARY:Gießen (entfernt)', 'END:VEVENT');
  };
  for (const { plant, species } of entries) {
    const base = uidSafe(plant.uid);
    const r = runs(upcoming(plant, species, now, 365, earliest)).slice(0, MAX_RUNS);
    const care = species ? `${species.de} (${species.latin}). ${species.tip}` : '';
    r.forEach((run, i) => {
      L.push('BEGIN:VEVENT',
        `UID:${base}-${i}@pflanzen-giesskalender`,
        `DTSTAMP:${stamp}`,
        `SEQUENCE:${seq}`,
        `DTSTART:${icsLocal(run.start, hour, minute)}`,
        'DURATION:PT15M',
        ...(run.count > 1 ? [`RRULE:FREQ=DAILY;INTERVAL=${run.interval};COUNT=${run.count}`] : []),
        icsFold(`SUMMARY:${icsEscape(`💧 ${plant.name} gießen`)}`),
        icsFold(`DESCRIPTION:${icsEscape(`Zeit, ${plant.name} zu gießen. ${care}`)}`),
        'TRANSP:TRANSPARENT',
        'BEGIN:VALARM', 'ACTION:DISPLAY', icsFold(`DESCRIPTION:${icsEscape(`${plant.name} gießen`)}`), 'TRIGGER:PT0M', 'END:VALARM',
        'END:VEVENT');
    });
    for (let i = r.length; i < MAX_RUNS; i++) cancelled(`${base}-${i}@pflanzen-giesskalender`);
  }
  for (const base of new Set(removedUids.map(uidSafe))) {
    if (current.has(base)) continue;
    for (let i = 0; i < MAX_RUNS; i++) cancelled(`${base}-${i}@pflanzen-giesskalender`);
  }
  L.push('END:VCALENDAR');
  return L.join('\r\n') + '\r\n';
}
