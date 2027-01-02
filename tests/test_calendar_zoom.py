"""Calendar tab: what the mouse wheel, the keys and the buttons zoom to."""
import json
import shutil
import subprocess
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from src.gui.tabs.calendar import views

ASSETS = Path(__file__).resolve().parents[1] / "src/gui/assets"

# A page with one view, in which every tile of the calendar is a day
PAGE = """
const listeners = {}, sent = [];
let now = 1000, view, day;
const body = {dataset: {}, addEventListener() {}};
let page = 'visible', area = 'visible';
const root = {dataset: {}, scrollTop: 0, scrolled: [], scrollBy({top}) { this.scrolled.push(top); }, closest: () => body, contains: () => true, querySelectorAll: () => []};
global.performance = {now: () => now};
global.setTimeout = () => 0;
global.getComputedStyle = node => ({overflowY: node === root ? area : node === document.scrollingElement ? page : node.overflow || 'visible'});
global.MutationObserver = class { constructor(call) { global.render = call; } observe() {} };
global.window = {matchMedia: () => ({matches: true}), innerHeight: 900, scrollBy() {},
    addEventListener: (type, call) => { listeners['window ' + type] = call; },
    dash_clientside: {set_props: (_, {data}) => sent.push([data.view, data.day])}};
global.document = {scrollingElement: {}, querySelector: () => root, querySelectorAll: () => [], getElementById: () => body,
    addEventListener: (type, call) => { (listeners[type] ||= []).push(call); }};
root.getBoundingClientRect = () => ({top: 100, width: 0});
const fire = (type, event) => listeners[type].forEach(call => call(event));
const open = (name, selected = '2027-01-31') => {
    now += 10000; root.dataset = {view: name, day: selected}; fire('pointerdown', {}); render(); now += 10000; sent.length = 0;
};
const wheel = (deltaY, {tile, panel, ...more} = {}) => {
    const event = {deltaY, deltaX: 0, deltaMode: 0, prevented: false, preventDefault() { this.prevented = true; }, ...more};
    event.target = {parentElement: more.parent || null, closest: selector => selector === '#calendar-body' ? body
        : selector === '.cal-panel' ? panel : tile && {id: JSON.stringify({day: tile, type: 'x'})}};
    fire('wheel', event);
    return event.prevented;
};
const click = id => fire('click', {target: {closest: selector => selector.includes(id) ? {id} : null}});
const result = () => sent.splice(0);
"""


def _run(script: str):
    code = PAGE + (ASSETS / "calendar_zoom.js").read_text(encoding="utf-8") + script
    result = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


needs_node = pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")


@needs_node
def test_wheel_opens_what_is_under_the_pointer():
    assert _run("""
        const out = [];
        open('year'); wheel(-120, {tile: '2027-03-01'}); out.push(result());
        open('month'); wheel(-120, {tile: '2027-01-13'}); out.push(result());
        open('week'); wheel(-120, {tile: '2027-01-27'}); out.push(result());
        open('day'); wheel(120); out.push(result());
        open('list'); wheel(120); out.push(result());
        open('day'); wheel(-120); out.push(result());
        open('year'); wheel(120); out.push(result());
        open('month'); wheel(-120); out.push(result());  // next to the days
        console.log(JSON.stringify(out));""") == [
        [["month", "2027-03-01"]], [["week", "2027-01-13"]], [["day", "2027-01-27"]], [["week", "2027-01-31"]],
        [["year", "2027-01-31"]], [], [], []]


@needs_node
def test_wheel_scrolls_first():
    assert _run("""
        const out = [], long = {overflow: 'auto', scrollHeight: 900, clientHeight: 300, scrollTop: 600};
        open('month'); wheel(120, {parent: {...long, scrollTop: 100}}); out.push(result().length);
        wheel(120, {parent: long}); out.push(result().length);                     // at its end
        open('month'); listeners['window scroll'](); wheel(120); out.push(result().length);
        open('month'); wheel(120, {panel: {}}); out.push(result().length);         // list of the day
        out.push(wheel(120, {panel: {}, ctrlKey: true}), result().length);
        open('year'); out.push(wheel(120, {ctrlKey: true}), result().length);      // the browser must not zoom either
        console.log(JSON.stringify(out));""") == [0, 1, 0, 0, True, 1, True, 0]


@needs_node
def test_page_that_must_not_scroll_never_stops_the_zoom():
    assert _run("""
        const out = [];
        Object.assign(document.scrollingElement, {scrollHeight: 2000, clientHeight: 900, scrollTop: 100});
        open('month'); wheel(120, {parent: document.scrollingElement}); out.push(result().length);
        page = 'hidden';
        open('month'); wheel(120, {parent: document.scrollingElement}); out.push(result().length);
        console.log(JSON.stringify(out));""") == [0, 1]


@needs_node
def test_area_of_the_calendar_starts_at_its_top_in_a_new_view():
    assert _run("""
        const out = [];
        area = 'auto';
        open('day'); root.scrollTop = 300; render(); out.push(root.scrollTop);  // a refresh stays where it is
        open('day', '2027-02-01'); out.push(root.scrollTop);
        root.scrollTop = 300; open('week'); out.push(root.scrollTop);
        root.querySelectorAll = () => [30, 31].map(day => ({dataset: {day: `2027-01-${day}`},
                                                           getBoundingClientRect: () => ({top: day * 100})}));
        open('list'); out.push(...root.scrolled);
        console.log(JSON.stringify(out));""") == [300, 0, 0, 3000]


@needs_node
def test_small_steps_add_up_and_one_zoom_waits_for_the_view():
    assert _run("""
        const out = [];
        open('day'); wheel(30); out.push(result().length); now += 50; wheel(40); out.push(result().length);
        now += 50; wheel(120); click('calendar-zoom-out'); out.push(result().length);  // not shown yet
        open('day'); wheel(30); now += 400; wheel(40); out.push(result().length);      // a pause between them
        console.log(JSON.stringify(out));""") == [0, 1, 0, 0]


@needs_node
def test_buttons_and_keys_use_the_selected_day():
    assert _run("""
        const out = [];
        open('year'); click('calendar-zoom-in'); out.push(...result());
        open('month'); for (const key of ['ArrowRight', 'ArrowDown', 'ArrowLeft']) fire('calendar-move', {detail: key});
        out.push(...result());
        console.log(JSON.stringify(out));""") == [
        ["month", "2027-01-31"], ["month", "2027-02-01"], ["month", "2027-02-08"], ["month", "2027-02-07"]]


def test_script_knows_the_classes_and_views_of_the_page():
    source = (ASSETS / "calendar_zoom.js").read_text(encoding="utf-8")
    day, now = date(2027, 1, 2), datetime(2027, 1, 2, 12, tzinfo=UTC)
    for view, tile in (("year", "cal-year-month"), ("month", "cal-cell"), ("month", "cal-week-number"), ("week", "cal-column")):
        page = str(views.calendar_view(view, [], day, now, [], [], views.Outlook()))
        assert f".{tile}" in source and tile in page and f"'{view}'" in source


def test_week_numbers_open_the_week_at_the_selected_day():
    grid = views.month_grid([], date(2027, 1, 20), date(2027, 1, 2))
    numbers = [(part.children, part.id["day"]) for part in grid.children if part.className == "cal-week-number"]
    assert numbers == [("53", "2027-01-02"), ("1", "2027-01-04"), ("2", "2027-01-11"), ("3", "2027-01-20"), ("4", "2027-01-25")]
