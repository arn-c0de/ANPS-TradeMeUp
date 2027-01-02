/* Zoom of the Calendar tab between year, month, week and day.
 *
 * Wheel up zooms into the month, week or day under the pointer, wheel down zooms out. The wheel stays a scroll wheel
 * first where the calendar does not fit into the window: it zooms only once nothing under the pointer scrolls further, and not right after a scroll, or the momentum
 * at the end of a page would change the view. Ctrl or Cmd and the wheel, which is also the pinch of a touchpad,
 * always zoom. Over the list of the selected day the wheel only scrolls. Two fingers on a touch screen zoom as well.
 * The buttons and the keys + and - zoom at the selected day, which Shift and the arrow keys move.
 *
 * However the view changes, it grows out of its tile in the wider view, or shrinks into it.
 */
(() => {
    const LEVELS = ['year', 'month', 'week', 'day'];
    const TILES = {year: '.cal-year-month', month: '.cal-cell', week: '.cal-column'};  // what a click of the wheel opens
    const UNDER = {...TILES, month: '.cal-cell, .cal-week-number'};
    const LINE = 16, PAGE = 400;  // pixels of a wheel that counts in lines or pages
    const STEP = 60, PAUSE = 250, REST = 500, SCROLL_QUIET = 350, LONGEST_WAIT = 5000;
    const PINCH = 1.25;  // how much further apart two fingers have to be
    const MOVES = {ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7};
    const GAP = 12;
    const DURATION = 300, SMALLEST = 0.3, LARGEST = 2.5;
    const calm = window.matchMedia('(prefers-reduced-motion: reduce)');
    let watched = null, shown = null, tile = null;      // the view on screen, and where the next one comes from
    let waiting = 0, resting = 0, lastScroll = -Infinity, lastWheel = 0, sum = 0;
    let pinch = null, moved = null;  // fingers on the screen, and the day asked for with the keys

    const level = view => LEVELS.indexOf(view === 'list' ? 'month' : view);  // the list is about a month as well
    const dayOf = node => JSON.parse(node.id).day;
    const content = () => document.querySelector('#calendar-body .cal-content');

    /** Rectangle around some elements, or null. */
    function around(nodes) {
        const boxes = nodes.map(node => node.getBoundingClientRect()).filter(box => box.width);
        if (!boxes.length) return null;
        const left = Math.min(...boxes.map(box => box.left)), top = Math.min(...boxes.map(box => box.top));
        return {left, top, width: Math.max(...boxes.map(box => box.right)) - left,
                height: Math.max(...boxes.map(box => box.bottom)) - top};
    }

    /** Where a day is in a view, as the part that the narrower view `inner` shows. */
    function placeOf(root, view, inner, day) {
        const tiles = [...root.querySelectorAll(TILES[view] || ':not(*)')];
        if (view === 'year') return around(tiles.filter(node => dayOf(node).slice(0, 7) === day.slice(0, 7)));
        const at = tiles.findIndex(node => dayOf(node) === day);
        if (at < 0) return null;
        const week = at - at % 7;
        return around(view === 'month' && inner === 'week' ? tiles.slice(week, week + 7) : [tiles[at]]);
    }

    function zoom(direction, under) {
        const root = content(), now = performance.now();
        if (!root || now < waiting) return;
        const view = LEVELS[level(root.dataset.view) + direction];
        if (!view) return;
        waiting = now + LONGEST_WAIT;
        const day = under ? dayOf(under) : root.dataset.day;
        tile = direction > 0 ? placeOf(root, root.dataset.view, view, day) : null;
        const body = root.closest('#calendar-body');
        body.dataset.waiting = '';
        setTimeout(() => { if (performance.now() >= waiting) delete body.dataset.waiting; }, LONGEST_WAIT);
        show(view, day);
    }

    const show = (view, day) => window.dash_clientside.set_props('calendar-zoom', {data: {view, day, at: Date.now()}});

    /** Selects another day without changing the view; quick presses add up before the first one is shown. */
    function move(days) {
        const root = content(), now = performance.now();
        if (!root || now < waiting) return;
        const day = new Date(moved && now - moved.at < 1000 ? moved.day : root.dataset.day);  // midnight in UTC
        day.setUTCDate(day.getUTCDate() + days);
        moved = {day: day.toISOString().slice(0, 10), at: now};
        show(root.dataset.view, moved.day);
    }

    const apart = ([a, b]) => Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY);

    function startPinch(event) {
        pinch = null;
        const root = content();
        if (event.touches.length !== 2 || !root?.contains(event.target)) return;
        const [a, b] = event.touches;
        const under = document.elementFromPoint((a.clientX + b.clientX) / 2, (a.clientY + b.clientY) / 2);
        pinch = {distance: apart(event.touches), under: under?.closest(UNDER[root.dataset.view] || ':not(*)')};
    }

    function movePinch(event) {
        if (!pinch || event.touches.length !== 2) return;
        if (event.cancelable) event.preventDefault();
        const ratio = apart(event.touches) / pinch.distance;
        if (pinch.done || ratio < PINCH && ratio > 1 / PINCH) return;
        pinch.done = true;  // one step for each time that the fingers are put down
        zoom(ratio > 1 ? 1 : -1, ratio > 1 ? pinch.under : null);
    }

    /** On wide screens the view scrolls in its own area and the page stays still, see theme_dark.css. */
    const scrollsItself = root => getComputedStyle(root).overflowY === 'auto';
    const scrollBy = (root, top) => (scrollsItself(root) ? root : window).scrollBy({top, behavior: 'instant'});

    /** Where the visible part begins, below the bars that stay at the top of the page. */
    function edge(root) {
        if (scrollsItself(root)) return root.getBoundingClientRect().top;
        return [...document.querySelectorAll('.app-header, #tabs, .cal-toolbar')]
            // The tabs are a bar on phones only, and a column next to the page otherwise
            .filter(bar => getComputedStyle(bar).position === 'sticky' && bar.offsetWidth > bar.offsetHeight)
            .reduce((sum, bar) => sum + bar.offsetHeight, GAP);
    }

    /** The list of a month begins at the selected day, or the next one with events; the days before are above it. */
    function showInList(root) {
        const sections = [...root.querySelectorAll('.cal-section')];
        const at = sections.findIndex(section => section.dataset.day >= root.dataset.day);
        if (at < 0) return;
        const top = sections[at].getBoundingClientRect().top;
        // The first one only if it is above the window, so that the filters stay in view otherwise
        if (at > 0 || top < edge(root)) scrollBy(root, top - edge(root));
    }

    /** On a small screen the page would stay scrolled to a place that means nothing in the new view. */
    function bringIntoView(root, before) {
        const from = level(before.view), to = level(root.dataset.view);
        const part = to < from ? placeOf(root, root.dataset.view, before.view, before.day) : null;
        if (part) {
            const middle = part.top + part.height / 2;
            if (middle < edge(root) || middle > window.innerHeight) scrollBy(root, middle - window.innerHeight / 2);
        } else if (to !== from && root.getBoundingClientRect().top < edge(root)) {
            scrollBy(root, root.getBoundingClientRect().top - edge(root));
        }
    }

    /** Runs before the browser paints the new view. */
    function animate(root, before) {
        const from = level(before.view), to = level(root.dataset.view);
        if (calm.matches || from === to || !root.animate) return;
        const box = root.getBoundingClientRect();
        const part = to > from ? tile : placeOf(root, root.dataset.view, before.view, before.day);
        if (!box.width) return;
        // One scale for both directions, so that the text is not distorted
        const ratio = part ? part.width / box.width : 0.7;
        const scale = to > from ? Math.max(ratio, SMALLEST) : Math.min(1 / ratio, LARGEST);
        let start = `scale(${scale})`, origin = '50% 0';
        if (part && to > from) {
            origin = '0 0';
            start = `translate(${part.left + part.width / 2 - box.left - scale * box.width / 2}px, ${part.top - box.top}px) ${start}`;
        } else if (part) {
            origin = `${part.left + part.width / 2 - box.left}px ${part.top + part.height / 2 - box.top}px`;
        }
        const body = root.closest('#calendar-body');
        body.dataset.zooming = '';
        const motion = root.animate([{transformOrigin: origin, transform: start, opacity: 0.2},
                                     {transformOrigin: origin, transform: 'none', opacity: 1}],
                                    {duration: DURATION, easing: 'cubic-bezier(0.2, 0.7, 0.2, 1)'});
        motion.finished.catch(() => {}).finally(() => { delete body.dataset.zooming; });
    }

    function changed() {
        const root = content();
        if (!root) return;
        const before = shown;
        shown = {view: root.dataset.view, day: root.dataset.day};
        // The area is the same for all views and would stay where the last one was scrolled to
        if (before && (before.view !== shown.view || shown.view === 'day' && before.day !== shown.day)) root.scrollTop = 0;
        if (before && shown.view === 'list' && (before.view !== 'list' || before.day !== shown.day)) showInList(root);
        if (!before || before.view === shown.view) return;
        waiting = 0;
        delete watched.dataset.waiting;
        moved = null;
        resting = performance.now() + REST;
        if (shown.view !== 'list') bringIntoView(root, before);
        animate(root, before);
        tile = null;
    }

    /** Dash creates the tab later than this script, so it is watched from the first time that it is used. */
    function watch() {
        const body = document.getElementById('calendar-body');
        if (!body || body === watched) return;
        watched = body;
        changed();
        new MutationObserver(changed).observe(body, {childList: true, subtree: true, attributes: true,
                                                     attributeFilter: ['data-view', 'data-day']});
        body.addEventListener('touchstart', startPinch, {passive: true});
        body.addEventListener('touchmove', movePinch, {passive: false});
    }

    function scrolls(node, down) {
        for (; node; node = node.parentElement) {
            const overflow = getComputedStyle(node).overflowY;
            // The page scrolls unless it is told not to, everything else only if it is told to
            if (node === document.scrollingElement ? /hidden|clip/.test(overflow) : !/auto|scroll/.test(overflow)) continue;
            if (node.scrollHeight <= node.clientHeight + 1) continue;
            if (down ? node.scrollTop + node.clientHeight < node.scrollHeight - 1 : node.scrollTop > 0) return true;
        }
        return false;
    }

    for (const type of ['pointerdown', 'pointerover', 'keydown', 'click']) document.addEventListener(type, watch, {capture: true, passive: true});
    window.addEventListener('scroll', () => { lastScroll = performance.now(); }, {capture: true, passive: true});

    document.addEventListener('wheel', event => {
        const root = event.target.closest?.('#calendar-body') && content();
        if (!root || event.shiftKey || !event.deltaY || Math.abs(event.deltaX) > Math.abs(event.deltaY)) return;
        watch();
        const now = performance.now(), down = event.deltaY > 0, forced = event.ctrlKey || event.metaKey;
        if (!forced && event.target.closest('.cal-panel')) return;
        if (!forced && (now - lastScroll < SCROLL_QUIET || scrolls(event.target, down))) return;
        const under = down ? null : event.target.closest(UNDER[root.dataset.view] || ':not(*)');
        const possible = LEVELS[level(root.dataset.view) + (down ? -1 : 1)] && (down || under || forced);
        // With Ctrl the browser would zoom the page instead
        if (!possible && !forced) return;
        event.preventDefault();
        if (!possible || now < resting || now < waiting) return;
        // Small steps of a touchpad add up; a pause or the other direction starts again
        if (now - lastWheel > PAUSE || sum > 0 !== down) sum = 0;
        lastWheel = now;
        sum += event.deltaY * (event.deltaMode === 1 ? LINE : event.deltaMode === 2 ? PAGE : event.ctrlKey && Math.abs(event.deltaY) < 50 ? 8 : 1);
        if (Math.abs(sum) < STEP) return;
        sum = 0;
        zoom(down ? -1 : 1, under);
    }, {passive: false});

    // calendar_keys.js knows when a key is meant for the calendar
    document.addEventListener('calendar-move', event => move(MOVES[event.detail]));

    document.addEventListener('click', event => {
        const button = event.target.closest?.('#calendar-zoom-in, #calendar-zoom-out');
        if (button) return zoom(button.id === 'calendar-zoom-in' ? 1 : -1);
        // A month, week or day that is opened with a click grows out of its place as well
        const week = event.target.closest?.('.cal-week-number');
        if (week) tile = placeOf(content(), 'month', 'week', dayOf(week));
        const opened = event.target.closest?.('.cal-year-month, .cal-year-day, .cal-column');
        if (opened && content()?.contains(opened)) tile = around([event.target.closest('.cal-year-day') || opened]);
    }, {capture: true});
})();
