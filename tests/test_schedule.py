"""Unit tests for app/js/schedule.js (runs the real ES module in the browser)."""
import pytest
from icalendar import Calendar

from conftest import wait_js


@pytest.fixture
def mod(page, server):
    page.goto(server + "/app/index.html")
    page.wait_for_selector("[data-testid=summary]")
    wait_js(page, "() => window.__app && window.__app.schedule")
    # Playwright evaluates via the devtools protocol, which is not subject to the page's CSP (no eval needed)
    return lambda js, arg=None: page.evaluate(f"(arg) => ({js})(window.__app.schedule, arg)", arg)


SPECIES = {"summer": 7, "winter": 14, "de": "Test", "latin": "T", "tip": "x"}


def test_season_and_interval(mod):
    r = mod("""(m, sp) => [
        m.isWinter(new Date(2026, 11, 14)), m.isWinter(new Date(2026, 6, 1)), m.isWinter(new Date(2026, 1, 28)), m.isWinter(new Date(2026, 2, 1)),
        m.intervalFor({}, sp, new Date(2026, 6, 1)), m.intervalFor({}, sp, new Date(2026, 0, 1)),
        m.intervalFor({customInterval: 3}, sp, new Date(2026, 0, 1)), m.intervalFor({customInterval: 999}, sp, new Date()),
        m.intervalFor({}, null, new Date())]""", SPECIES)
    assert r == [True, False, True, False, 7, 14, 3, 90, 7]


def test_next_due_and_status(mod):
    r = mod("""(m, sp) => {
        const p = { lastWatered: '2026-07-01' };
        const now = new Date(2026, 6, 8, 20, 0);
        return [m.nextDue(p, sp).toDateString(), m.status(p, sp, now), m.status(p, sp, new Date(2026, 6, 10)).label,
                m.status(p, sp, new Date(2026, 6, 6)).label, m.status(p, sp, new Date(2026, 6, 2)).level];
    }""", SPECIES)
    assert r[0] == "Wed Jul 08 2026"
    assert r[1] == {"days": 0, "label": "heute gießen", "level": "due"}
    assert r[2] == "überfällig seit 2 Tagen"
    assert r[3] == "in 2 Tagen gießen"
    assert r[4] == "ok"


def test_dst_and_local_dates(mod):
    # 2026-03-29 is the DST switch in Europe/Berlin – a day must still be a day
    r = mod("(m) => [m.addDays(new Date(2026, 2, 28), 1).getDate(), m.addDays(new Date(2026, 2, 28), 2).getDate(), m.parseDate('2026-03-29').getDate()]")
    assert r == [29, 30, 29]


def test_upcoming_switches_interval_with_season(mod):
    r = mod("""(m, sp) => m.upcoming({ lastWatered: '2026-10-20' }, sp, new Date(2026, 9, 20), 60).map(d => d.getMonth()+1 + '/' + d.getDate())""", SPECIES)
    # summer interval 7 until end of October, then winter interval 14
    assert r[:4] == ["10/27", "11/3", "11/17", "12/1"]


def test_runs(mod):
    r = mod("""(m) => m.runs([new Date(2026,0,1), new Date(2026,0,8), new Date(2026,0,15), new Date(2026,0,29), new Date(2026,1,12)])
               .map(x => [x.start.getDate(), x.interval, x.count])""")
    assert r == [[1, 7, 3], [29, 14, 2]]


def test_ics_valid_escaped_and_folded(mod):
    ics = mod("""(m, sp) => m.buildICS([{ plant: { uid: 'abc123', name: 'Evil;Name,\\nBEGIN:VEVENT\\nSUMMARY:pwn', lastWatered: '2026-12-10' }, species: sp }],
                  { hour: 8, minute: 30, now: new Date(2026, 11, 14, 10), removedUids: ['dead01'] })""", SPECIES)
    assert "\r\n" in ics
    for line in ics.split("\r\n"):
        assert len(line.encode()) <= 75
        assert not line.startswith("SUMMARY:pwn")  # injection neutralised
    cal = Calendar.from_ical(ics)
    events = [c for c in cal.walk("VEVENT")]
    active = [e for e in events if e.get("STATUS") != "CANCELLED"]
    assert len(active) >= 1
    ev = active[0]
    assert str(ev["SUMMARY"]) == "💧 Evil;Name,\nBEGIN:VEVENT\nSUMMARY:pwn gießen"
    assert ev.decoded("DTSTART").strftime("%Y-%m-%d %H:%M") == "2026-12-24 08:30"  # 10 Dec + 14 (winter)
    assert ev["RRULE"]["FREQ"] == ["DAILY"] and ev["RRULE"]["INTERVAL"] == [14]
    assert any(a.name == "VALARM" for a in ev.subcomponents)
    cancelled = {str(e["UID"]) for e in events if e.get("STATUS") == "CANCELLED"}
    assert "dead01-0@pflanzen-giesskalender" in cancelled
