/* Date fields: quick choices inside the calendar of a date range, and single dates that
   open their calendar on a click anywhere in the field. Ranges are built by
   date_range_picker() in src/gui/utils/date_filter.py. */
(function () {
    'use strict';
    // Days before today; 0 is today alone, null is no limit
    const PRESETS = [['Today', 0], ['7 days', 7], ['30 days', 30], ['90 days', 90], ['1 year', 365], ['All', null]];

    function isoDay(daysBack) {
        const now = new Date();
        const day = new Date(now.getFullYear(), now.getMonth(), now.getDate() - daysBack);
        return [day.getFullYear(), day.getMonth() + 1, day.getDate()].map(n => String(n).padStart(2, '0')).join('-');
    }

    function rangeOf(days) {
        return days === null ? ['', ''] : [isoDay(days), isoDay(0)];
    }

    /* A quick choice stays "the last 30 days": it is remembered without its dates and moves
       along with the days. Called by keep_preset() in date_filter.py when the page is loaded
       and after every change; returns the new range, or null if it stays. */
    const loaded = new Set();

    function keepPreset(id, start, end) {
        const key = 'date-preset:' + id;
        const is = range => (start || '').slice(0, 10) === range[0] && (end || '').slice(0, 10) === range[1];
        try {
            const kept = JSON.parse(localStorage.getItem(key));
            const known = kept && PRESETS.some(preset => preset[1] === kept.days);
            const first = !loaded.has(id);
            loaded.add(id);
            // After midnight follow_today() has moved only the end
            const moved = known && kept.days !== null && kept.range[1] < isoDay(0)
                && is([kept.range[0], isoDay(0)]);
            const chosen = known && (first || moved) ? kept.days : (PRESETS.find(([, days]) => is(rangeOf(days))) || [])[1];
            if (chosen === undefined) {
                if (!first) { localStorage.removeItem(key); }
                return null;
            }
            const range = rangeOf(chosen);
            // What a page shows by itself is not a choice
            if (known || !first) { localStorage.setItem(key, JSON.stringify({days: chosen, range: range})); }
            return is(range) ? null : range.map(day => day || null);
        } catch (error) {
            return null;  // no storage in this browser
        }
    }
    window.tradeMeUpKeepPreset = keepPreset;

    function addPresets(content, field) {
        const id = field.querySelector('.dash-datepicker-start-date').id;
        const inputs = ['start', 'end'].map(side => field.querySelector(`.dash-datepicker-${side}-date`));
        const row = document.createElement('div');
        row.className = 'date-preset-row';
        row.setAttribute('role', 'group');
        row.setAttribute('aria-label', 'Quick choices');
        PRESETS.forEach(function ([label, days]) {
            const [start, end] = rangeOf(days);
            const button = document.createElement('button');
            button.type = 'button';
            button.textContent = label;
            button.setAttribute('aria-pressed', String(inputs[0].value === start && inputs[1].value === end));
            button.addEventListener('click', function () {
                window.dash_clientside.set_props(id, {start_date: start || null, end_date: end || null});
                // The choice is complete, so close the calendar
                content.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
            });
            row.appendChild(button);
        });
        content.appendChild(row);  // at the end: React does not know this element
    }

    // The server allows days up to the one on which the page was loaded
    let lastDay = isoDay(0);
    const moved = new Set();

    function followToday(field) {
        const today = isoDay(0);
        if (today !== lastDay) { lastDay = today; moved.clear(); moved.add(''); }
        const id = field.querySelector('.dash-datepicker-start-date').id;
        if (!moved.size || moved.has(id)) { return; }
        moved.add(id);
        window.dash_clientside.set_props(id, {max_date_allowed: today});
    }

    function update() {
        document.querySelectorAll('.dash-datepicker-input-wrapper[aria-expanded="true"]').forEach(followToday);
        document.querySelectorAll('.date-presets[aria-controls][aria-expanded="true"]').forEach(function (field) {
            const content = document.getElementById(field.getAttribute('aria-controls'));
            if (content && !content.querySelector('.date-preset-row')) { addPresets(content, field); }
        });
    }

    // Calendars open as children of the body
    function start() {
        new MutationObserver(() => requestAnimationFrame(update)).observe(document.body, {childList: true});
    }
    if (document.body) { start(); } else { document.addEventListener('DOMContentLoaded', start); }

    /* Typed dates. The component reads 05.11.2026 as the 11th of May and shows an empty
       field for 24.12.2026, while the old range still applies. */
    function parseDay(text) {
        const found = text.trim().match(/^(\d{4})-(\d{1,2})-(\d{1,2})$/);
        const dotted = text.trim().match(/^(\d{1,2})\.\s*(\d{1,2})\.?\s*(\d{4}|\d{2})?$/);
        if (!found && !dotted) { return null; }
        let [year, month, day] = (found ? found.slice(1) : [dotted[3], dotted[2], dotted[1]]).map(Number);
        const format = () => `${year}-${String(month).padStart(2, '0')}-${String(day).padStart(2, '0')}`;
        if (!found && !dotted[3]) {  // without a year: the last time this day occurred
            year = new Date().getFullYear();
            if (format() > isoDay(0)) { year -= 1; }
        } else if (year < 100) {
            year += 2000;
        }
        const date = new Date(year, month - 1, day);
        return date.getMonth() === month - 1 && date.getDate() === day ? format() : null;
    }
    window.tradeMeUpParseDay = parseDay;  // for the tests

    const RANGE_INPUT = 'input.dash-datepicker-input';
    const before = new WeakMap();

    function tidy(input) {
        if (!input.value.trim()) { return; }
        const value = parseDay(input.value) || before.get(input) || '';
        if (value === input.value) { return; }
        // Past React's own setter, or it would not notice the change
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, value);
        input.dispatchEvent(new Event('input', {bubbles: true}));
    }

    document.addEventListener('focusin', function (event) {
        if (event.target.matches(RANGE_INPUT)) { before.set(event.target, event.target.value); }
    });
    // Before the component reads the field
    document.addEventListener('keydown', function (event) {
        if ((event.key === 'Enter' || event.key === 'Tab') && event.target.matches(RANGE_INPUT)) { tidy(event.target); }
    }, true);
    document.addEventListener('focusout', function (event) {
        const input = event.target;
        if (!input.matches(RANGE_INPUT) || input.value === before.get(input)) { return; }
        tidy(input);
        // The component takes over what was typed only on a key, not when the field is left
        // with the mouse. Later, so that it knows the tidied text.
        setTimeout(() => input.dispatchEvent(new KeyboardEvent('keydown', {key: 'Tab', bubbles: true})), 0);
    }, true);

    document.addEventListener('click', function (event) {
        if (!event.target.matches('input[type="date"]:not(:disabled):not([readonly])')) { return; }
        if (event.target.id.includes('portfolio-')) { event.target.max = isoDay(0); }  // a trade is never in the future
        try { event.target.showPicker(); } catch (error) { /* not supported: the icon still opens it */ }
    });
})();
