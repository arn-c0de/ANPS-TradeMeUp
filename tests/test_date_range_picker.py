"""The shared field for a range of dates."""
import json
import shutil
import subprocess
from datetime import date, timedelta
from pathlib import Path

import pytest

from src.gui.utils.date_filter import date_range_picker


def test_a_range_of_the_last_days_ends_today():
    picker = date_range_picker("x", days=7, presets=True)
    today = date.today()
    assert (picker.start_date, picker.end_date) == (today - timedelta(days=7), today)
    assert picker.max_date_allowed == today and picker.minimum_nights == 0
    assert picker.className == "date-presets" and not hasattr(picker, "initial_visible_month")


def test_an_empty_range_opens_at_the_last_month():
    picker = date_range_picker("x", clearable=False)
    first = date.fromisoformat(picker.initial_visible_month)
    assert first.day == 1 and (first + timedelta(days=31)).replace(day=1) == date.today().replace(day=1)
    assert picker.start_date is None and picker.clearable is False and not hasattr(picker, "className")


def test_all_tabs_use_the_shared_field():
    found = [str(path) for path in Path("src/gui").rglob("*.py")
             if "DatePickerRange(" in path.read_text(encoding="utf-8") and path.name != "date_filter.py"]
    assert found == []


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
def test_a_quick_choice_moves_along_with_the_days():
    script = """
    const store = {}, Real = Date;
    let now;
    global.Date = class extends Real { constructor(...a) { a.length ? super(...a) : super(now); } };
    global.localStorage = {getItem: k => store[k] ?? null, setItem: (k, v) => { store[k] = v; },
                           removeItem: k => { delete store[k]; }};
    global.document = {addEventListener() {}};
    const load = day => { now = day + 'T12:00:00'; global.window = {}; SOURCE; return window.tradeMeUpKeepPreset; };
    const out = [];
    let keep = load('2027-01-02');
    out.push(keep('f', '2026-12-26', '2027-01-02'), Object.keys(store).length);  // the default is no choice
    out.push(keep('f', '2026-12-03', '2027-01-02'));                             // 30 days
    keep = load('2027-01-05');
    out.push(keep('f', '2026-12-29', '2027-01-05'));                             // loaded with the default again
    out.push(keep('f', '2026-12-06', '2027-01-05'));
    now = '2027-01-06T00:10:00';
    out.push(keep('f', '2026-12-06', '2027-01-06'));                             // open over midnight
    out.push(keep('f', '2026-12-01', '2026-12-24'), Object.keys(store).length);  // picked by hand
    keep = load('2027-01-07');
    out.push(keep('f', '2026-12-31', '2027-01-07'));
    keep('f', null, null);                                                       // All
    keep = load('2027-01-08');
    out.push(keep('f', '2027-01-01', '2027-01-08'));
    console.log(JSON.stringify(out));
    """.replace("SOURCE", Path("src/gui/assets/date_fields.js").read_text(encoding="utf-8"))
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True, timeout=30)
    assert json.loads(result.stdout) == [
        None, 0, None, ["2026-12-06", "2027-01-05"], None, ["2026-12-07", "2027-01-06"], None, 0, None, [None, None]]


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
def test_typed_dates_are_read_day_first():
    today = date.today()
    tomorrow = today + timedelta(days=1)
    expected = {
        "2026-12-5": "2026-12-05", "05.11.2026": "2026-11-05", " 24.12.2026 ": "2026-12-24", "1.2.26": "2026-02-01",
        "31.02.2026": None, "24.13.2026": None, "12/24/2026": None, "nonsense": None,
        f"{today:%d.%m.}": today.isoformat(),
    }
    if (tomorrow.month, tomorrow.day) != (2, 29):
        # A day that is still to come this year means the one of last year
        year = today.year - 1 if tomorrow.year == today.year else today.year
        expected[f"{tomorrow:%d.%m.}"] = (
            tomorrow.replace(year=year).isoformat() if tomorrow.year == today.year else f"{today.year}-01-01")
    script = f"""
    global.window = {{}};
    global.document = {{addEventListener() {{}}}};
    {Path("src/gui/assets/date_fields.js").read_text(encoding="utf-8")}
    console.log(JSON.stringify({json.dumps(list(expected))}.map(window.tradeMeUpParseDay)));
    """
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True, timeout=30)
    assert dict(zip(expected, json.loads(result.stdout), strict=True)) == expected
