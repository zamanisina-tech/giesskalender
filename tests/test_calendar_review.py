"""Calendar export regressions using the app's scheduling module."""
from icalendar import Calendar

from test_schedule import mod  # noqa: F401


def test_horizon_includes_last_day_after_midnight_clock_change(browser, server):
    with browser.new_context(timezone_id="America/Santiago") as ctx:
        page = ctx.new_page()
        page.goto(server + "/app/index.html")
        result = page.evaluate("""async () => {
            const m = await import('/app/js/schedule.js');
            const due = m.upcoming({ lastWatered: '2019-09-07', customInterval: 1 },
                                   null, new Date(2019, 8, 7), 2);
            return due.map(d => [d.getDate(), d.getHours()]);
        }""")
    assert [day for day, _ in result] == [8, 9]
    assert result[0][1] == 1  # Santiago advanced the clocks at midnight on September 8.


def test_parse_date_preserves_years_below_100(mod):
    assert mod("(m) => m.parseDate('0099-02-28').getFullYear()") == 99


def test_ics_does_not_cancel_restored_plants_or_repeat_deleted_uids(mod):
    ics = mod("""(m) => m.buildICS([{
        plant: { uid: 'restored', name: 'Farn', lastWatered: '2026-07-01' },
        species: null,
    }], { now: new Date(2026, 6, 1), removedUids: ['restored', 'deleted', 'deleted'] })""")
    events = Calendar.from_ical(ics).walk("VEVENT")
    ids = [str(event["UID"]) for event in events]
    assert len(ids) == len(set(ids)) == 8
    active = [event for event in events if event.get("STATUS") != "CANCELLED"]
    assert [str(event["UID"]) for event in active] == ["restored-0@pflanzen-giesskalender"]


def test_ics_preserves_crlf_and_cr_only_line_breaks(mod):
    ics = mod(r"""(m) => m.buildICS([{
        plant: { uid: 'fern', name: 'Farn\r\nFlur\rFenster', lastWatered: '2026-07-01' },
        species: null,
    }], { now: new Date(2026, 6, 1) })""")
    event = Calendar.from_ical(ics).walk("VEVENT")[0]
    assert str(event["SUMMARY"]) == "💧 Farn\nFlur\nFenster gießen"
