/*
 * Live charts in the browser: fits the price axis to the visible bars, shows the
 * values under the crosshair, remembers the position and handles wheel and keys.
 * The figures come from src/gui/tabs/charts/price_figure.py.
 */
(() => {
    'use strict';

    const PADDING = 0.06; // same as Y_PADDING in price_figure.py
    const AREA = '#chart-display-area';
    const meta = gd => (gd.layout && gd.layout.meta) || {};
    const isNumber = value => typeof value === 'number' && Number.isFinite(value);

    // Plotly stores numeric arrays from Python as typed arrays, so read the full data
    const traces = gd => gd._fullData || [];
    const isHelper = trace => trace.meta === 'guide' || trace.meta === 'marker';
    const barsOf = gd => traces(gd)[0] || { x: [] };

    const isLog = gd => gd._fullLayout.yaxis.type === 'log';
    const graphs = () => [...document.querySelectorAll(`${AREA} .js-plotly-plot`)].filter(gd => gd._priceChart);

    function barNumber(gd, label) {
        const labels = barsOf(gd).x;
        if (!gd._bars || gd._bars.labels !== labels) {
            gd._bars = { labels, numbers: new Map(labels.map((name, i) => [name, i])) };
        }
        return gd._bars.numbers.get(label) ?? -1;
    }

    /** Smallest and largest visible value; a logarithmic axis cannot show values up to ``above``. */
    function visibleExtent(gd, axis, first, last, above = -Infinity) {
        let low = Infinity;
        let high = -Infinity;
        for (const trace of traces(gd)) {
            if ((trace.yaxis || 'y') !== axis || trace.meta === 'guide') continue;
            if (trace.meta === 'marker') { // only on some bars
                trace.y.forEach((value, i) => {
                    const bar = barNumber(gd, trace.x[i]);
                    if (bar < first || bar > last || !isNumber(value) || value <= above) return;
                    low = Math.min(low, value);
                    high = Math.max(high, value);
                });
                continue;
            }
            const lows = trace.type === 'candlestick' ? trace.low : trace.y;
            const highs = trace.type === 'candlestick' ? trace.high : trace.y;
            for (let i = first; i <= Math.min(last, lows.length - 1); i++) {
                if (isNumber(lows[i]) && lows[i] > above) low = Math.min(low, lows[i]);
                if (isNumber(highs[i])) high = Math.max(high, highs[i]);
            }
        }
        return low <= high ? [low, high] : null;
    }

    function fitAxes(gd) {
        const range = gd._fullLayout.xaxis.range;
        const first = Math.max(0, Math.ceil(range[0]));
        const last = Math.floor(range[1]);
        const changes = {};
        const log = isLog(gd);
        const price = visibleExtent(gd, 'y', first, last, log ? 0 : -Infinity);
        if (price) {
            if (log) price.forEach((value, i) => { price[i] = Math.log10(value); });
            const pad = (price[1] - price[0]) * PADDING || Math.abs(price[1]) * 0.01 || 1;
            changes['yaxis.range'] = [price[0] - pad, price[1] + pad];
        }
        const volumeAxis = meta(gd).volumeAxis;
        const volume = volumeAxis && visibleExtent(gd, volumeAxis.replace('axis', ''), first, last);
        if (volume && volume[1] > 0) changes[`${volumeAxis}.range`] = [0, volume[1] * (1 + PADDING)];
        const macdAxis = meta(gd).macdAxis;
        const macd = macdAxis && visibleExtent(gd, macdAxis.replace('axis', ''), first, last);
        if (macd) {
            const pad = (macd[1] - macd[0]) * PADDING || 1;
            changes[`${macdAxis}.range`] = [macd[0] - pad, macd[1] + pad];
        }
        if (Object.keys(changes).length) window.Plotly.relayout(gd, changes);
    }

    const goHome = gd => meta(gd).home && window.Plotly.relayout(gd, { 'xaxis.range': [...meta(gd).home] });

    /* ----- Values under the crosshair ----- */

    function format(value, unit) {
        if (!isNumber(value)) return '-';
        if (unit) return `${value >= 0 ? '+' : ''}${value.toFixed(2)}${unit}`;
        const digits = Math.abs(value) < 1 ? 4 : 2;
        return value.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits });
    }

    const compact = value => isNumber(value)
        ? value.toLocaleString('en-US', { notation: 'compact', maximumFractionDigits: 2 }) : '-';

    function readoutEntries(gd, index) {
        const entries = [];
        for (const trace of traces(gd)) {
            if (isHelper(trace)) continue;
            if (trace.type === 'candlestick') {
                for (const key of ['open', 'high', 'low', 'close']) {
                    entries.push({ name: key[0].toUpperCase(), value: format(trace[key][index]) });
                }
                const before = trace.close[index - 1];
                if (isNumber(before) && before) {
                    const change = (trace.close[index] / before - 1) * 100;
                    entries.push({ value: format(change, '%'), className: change >= 0 ? 'text-success' : 'text-danger' });
                }
            } else if (trace.type === 'bar') {
                if (trace.name !== 'Volume') continue; // the gap between MACD and its signal line
                entries.push({ name: 'Vol', value: compact(trace.y[index]) });
            } else {
                entries.push({ name: trace.name, value: format(trace.y[index], meta(gd).unit), color: trace.line.color });
            }
        }
        return entries;
    }

    function showReadout(gd, index) {
        const labels = barsOf(gd).x;
        if (!labels.length) return;
        let box = gd.querySelector(':scope > .chart-readout');
        if (!box) {
            box = document.createElement('div');
            box.className = 'chart-readout';
            gd.appendChild(box);
        }
        const bar = index >= 0 && index < labels.length ? index : labels.length - 1;
        const date = document.createElement('b');
        date.textContent = `${meta(gd).weekly ? 'Week of ' : ''}${labels[bar]}`;
        box.replaceChildren(date, ...readoutEntries(gd, bar).map(entry => {
            const item = document.createElement('span');
            if (entry.color) {
                const key = document.createElement('i');
                key.style.backgroundColor = entry.color;
                item.append(key);
            }
            if (entry.name) item.append(`${entry.name} `);
            const value = document.createElement('b');
            value.textContent = entry.value;
            if (entry.className) value.className = entry.className;
            item.append(value);
            return item;
        }));
    }

    /* ----- Price at the cursor, clicks on markers and Shift+click for a new line ----- */

    function priceAt(gd, event) {
        const axis = gd._fullLayout.yaxis;
        const y = event.clientY - gd.getBoundingClientRect().top - axis._offset;
        return y >= 0 && y <= axis._length ? axis.p2d(y) : null;
    }

    function showPriceTag(gd, event) {
        let tag = gd.querySelector(':scope > .chart-price-tag');
        if (!tag) {
            tag = document.createElement('div');
            tag.className = 'chart-price-tag';
            gd.appendChild(tag);
        }
        const price = event && priceAt(gd, event);
        tag.hidden = !isNumber(price);
        if (tag.hidden) return;
        const size = gd._fullLayout._size;
        tag.textContent = format(price, meta(gd).unit);
        tag.style.left = `${size.l + size.w}px`;
        tag.style.top = `${event.clientY - gd.getBoundingClientRect().top}px`;
    }

    // Hovering reports every trace on a bar, so check that the marker itself was hit
    function hitMarker(gd, click) {
        const box = gd.getBoundingClientRect();
        const { xaxis, yaxis } = gd._fullLayout;
        return click.points.find(point => point.fullData.meta === 'marker' && point.customdata && Math.hypot(
            click.event.clientX - box.left - xaxis._offset - xaxis.d2p(point.x),
            click.event.clientY - box.top - yaxis._offset - yaxis.d2p(point.y)) <= 12);
    }

    function onClick(gd, click) {
        const element = gd.closest('[id*="chart-graph"]');
        if (!element) return;
        const send = (store, data) => window.dash_clientside.set_props(store, { data: { ...data, at: Date.now() } });
        if (click.event.shiftKey) {
            const price = priceAt(gd, click.event);
            if (meta(gd).history && isNumber(price)) send('chart-clicked-level', { tab: JSON.parse(element.id).index, price });
            return;
        }
        const marker = hitMarker(gd, click);
        if (marker) send('chart-clicked-prediction', { id: marker.customdata });
    }

    /* ----- Same bar in the other charts ----- */

    function linkOthers(gd, label) {
        for (const other of graphs()) {
            if (other === gd) continue;
            let line = other.querySelector(':scope > .chart-linked-line');
            const index = label === null ? -1 : barsOf(other).x.indexOf(label);
            const { xaxis, _size: size } = other._fullLayout;
            const x = index < 0 ? -1 : xaxis.l2p(index);
            if (!line) {
                if (index < 0) continue;
                line = document.createElement('div');
                line.className = 'chart-linked-line';
                other.appendChild(line);
            }
            line.hidden = x < 0 || x > xaxis._length;
            line.style.left = `${xaxis._offset + x}px`;
            line.style.top = `${size.t}px`;
            line.style.height = `${size.h}px`;
            showReadout(other, index);
        }
    }

    /* ----- Measuring: the next drag spans a box that stays on its bars and prices ----- */

    let measuring = false;

    function setMeasuring(on) {
        measuring = on;
        const button = document.getElementById('chart-measure-btn');
        if (button) button.classList.toggle('active', on);
        const area = document.querySelector(AREA);
        if (area) area.classList.toggle('measuring', on);
    }

    function pointAt(gd, event) {
        const { xaxis, yaxis } = gd._fullLayout;
        const box = gd.getBoundingClientRect();
        const clamp = (value, end) => Math.min(Math.max(value, 0), end);
        const labels = barsOf(gd).x;
        const bar = Math.round(xaxis.p2l(clamp(event.clientX - box.left - xaxis._offset, xaxis._length)));
        return {
            label: labels[clamp(bar, labels.length - 1)],
            price: yaxis.p2d(clamp(event.clientY - box.top - yaxis._offset, yaxis._length)),
        };
    }

    function drawMeasure(gd) {
        let box = gd.querySelector(':scope > .chart-measure');
        const labels = barsOf(gd).x;
        const [start, end] = gd._measure || [];
        const from = start ? labels.indexOf(start.label) : -1;
        const to = end ? labels.indexOf(end.label) : -1;
        if (from < 0 || to < 0) {
            if (box) box.remove();
            return;
        }
        if (!box) {
            box = document.createElement('div');
            box.className = 'chart-measure';
            box.append(document.createElement('div'), document.createElement('span'));
            gd.appendChild(box);
        }
        const { xaxis, yaxis } = gd._fullLayout;
        const inside = (value, length) => Math.min(Math.max(value, 0), length);
        const xs = [from, to].map(bar => inside(xaxis.l2p(bar), xaxis._length)).sort((a, b) => a - b);
        const ys = [start, end].map(point => inside(yaxis.d2p(point.price), yaxis._length)).sort((a, b) => a - b);
        const rising = end.price >= start.price;
        const area = box.firstChild;
        box.className = `chart-measure ${rising ? 'up' : 'down'}`;
        box.style.left = `${xaxis._offset}px`;
        box.style.top = `${yaxis._offset}px`;
        box.style.width = `${xaxis._length}px`;
        box.style.height = `${yaxis._length}px`;
        Object.assign(area.style, {
            left: `${xs[0]}px`, top: `${ys[0]}px`, width: `${xs[1] - xs[0]}px`, height: `${ys[1] - ys[0]}px`,
        });
        const { unit } = meta(gd);
        const difference = end.price - start.price;
        const sign = difference >= 0 ? '+' : '-';
        const change = unit ? `${format(difference, '')} points`
            : `${sign}${format(Math.abs(difference))} (${format((end.price / start.price - 1) * 100, '%')})`;
        const bars = Math.abs(to - from);
        const text = box.lastChild;
        text.textContent = `${change} · ${bars} ${meta(gd).weekly ? 'week' : 'bar'}${bars === 1 ? '' : 's'}`;
        // Above the box, or inside it when there is no room
        text.style.left = `${inside((xs[0] + xs[1]) / 2, xaxis._length)}px`;
        text.style.top = `${ys[0] >= 24 ? ys[0] - 22 : ys[0] + 4}px`;
    }

    function startMeasure(gd, event) {
        if (!measuring || event.button !== 0 || event.target.closest('button, .modebar')) return;
        event.preventDefault();
        event.stopPropagation();
        graphs().forEach(other => { other._measure = null; drawMeasure(other); });
        const start = pointAt(gd, event);
        const move = next => { gd._measure = [start, pointAt(gd, next)]; drawMeasure(gd); };
        const stop = () => {
            window.removeEventListener('mousemove', move, true);
            window.removeEventListener('mouseup', stop, true);
            // A click without a drag keeps waiting for one
            if (gd._measure) setMeasuring(false);
        };
        window.addEventListener('mousemove', move, true);
        window.addEventListener('mouseup', stop, true);
    }

    /** Whether there was something to cancel. */
    function cancelMeasure() {
        const measured = graphs().filter(gd => gd._measure);
        if (!measuring && !measured.length) return false;
        setMeasuring(false);
        measured.forEach(gd => { gd._measure = null; drawMeasure(gd); });
        return true;
    }

    /* ----- Newest quotes, between two updates from the server ----- */

    const MAX_ALERTS = 5;
    let quotes = {};

    function setText(element, text) {
        if (element && element.textContent !== text) element.textContent = text;
    }

    function applyQuote(gd) {
        const { symbol, base } = meta(gd);
        const price = quotes[symbol] && quotes[symbol].price;
        if (!isNumber(price) || price <= 0) return;
        const panel = gd.closest('.chart-panel');
        if (panel) {
            setText(panel.querySelector('.chart-price'), `$${format(price)}`);
            const changed = panel.querySelector('.chart-change');
            if (changed && isNumber(base) && base) {
                const change = price - base;
                setText(changed, `${change >= 0 ? '+' : '-'}${Math.abs(change).toLocaleString('en-US', {
                    minimumFractionDigits: 2, maximumFractionDigits: 2,
                })} (${format((price / base - 1) * 100, '%')})`);
                changed.classList.toggle('text-success', change >= 0);
                changed.classList.toggle('text-danger', change < 0);
            }
            panel.querySelectorAll('.level-chip [data-price]').forEach(distance => {
                const share = (Number(distance.dataset.price) / price - 1) * 100;
                setText(distance, `${share >= 0 ? '+' : ''}${share.toFixed(1)}%`);
            });
        }
        const guide = traces(gd).findIndex(trace => trace.meta === 'guide');
        if (guide < 0 || gd._quote === price) return;
        gd._quote = price;
        window.Plotly.update(gd, { y: [[price, price]] }, {
            'annotations[0].y': isLog(gd) ? Math.log10(price) : price, 'annotations[0].text': format(price),
        }, [guide]);
    }

    /** A message that stays until it is closed: the price may cross while nobody is looking. */
    function showAlert(symbol, name, level, price, rising) {
        const area = document.getElementById('chart-alerts');
        if (!area) return;
        const alert = document.createElement('div');
        alert.className = `chart-alert ${rising ? 'up' : 'down'}`;
        const text = document.createElement('span');
        const time = new Date().toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
        text.textContent = `${time}  ${symbol} ${rising ? 'rose above' : 'fell below'} ${name} $${format(level)}, now $${format(price)}`;
        const close = document.createElement('button');
        close.type = 'button';
        close.className = 'btn-close btn-close-sm';
        close.setAttribute('aria-label', 'Close');
        close.addEventListener('click', () => alert.remove());
        alert.append(text, close);
        area.prepend(alert);
        while (area.children.length > MAX_ALERTS) area.lastChild.remove();
    }

    function checkLevels(before, now, overlays, tabs) {
        const checked = new Set();
        for (const tab of (tabs && tabs.tabs) || []) {
            const from = before[tab.symbol] && before[tab.symbol].price;
            const to = now[tab.symbol] && now[tab.symbol].price;
            const lines = overlays && overlays.tabs && overlays.tabs[tab.id];
            if (checked.has(tab.symbol) || !lines || !(from > 0) || !(to > 0)) continue;
            checked.add(tab.symbol);
            for (const group of ['brackets', 'breaks']) {
                for (const line of lines[group] || []) {
                    const level = Number(line.price);
                    if (line.visible === false || (from < level) === (to < level)) continue;
                    showAlert(tab.symbol, line.name || (group === 'brackets' ? 'bracket' : 'break'), level, to, to > from);
                }
            }
        }
    }

    function onQuotes(latest, overlays, tabs) {
        checkLevels(quotes, latest || {}, overlays, tabs);
        // A symbol whose quote is missing once keeps its last one
        quotes = { ...quotes, ...latest };
        graphs().forEach(applyQuote);
    }

    /* ----- Moving with buttons and keys ----- */

    function moveTo(gd, left, right) {
        window.Plotly.relayout(gd, { 'xaxis.range': [left, right] });
    }

    const pan = (gd, share) => {
        const [left, right] = gd._fullLayout.xaxis.range;
        moveTo(gd, left + share * (right - left), right + share * (right - left));
    };

    /** Keeps the newest bar in place while it is visible, otherwise the center. */
    function zoom(gd, factor) {
        const [left, right] = gd._fullLayout.xaxis.range;
        const total = barsOf(gd).x.length;
        const span = Math.min(Math.max((right - left) * factor, 5), Math.max(total * 1.1, right - left));
        const fixed = right >= total - 1 ? 1 : 0.5;
        const anchor = left + fixed * (right - left);
        moveTo(gd, anchor - fixed * span, anchor + (1 - fixed) * span);
    }

    function showLatest(gd) {
        const [left, right] = gd._fullLayout.xaxis.range;
        const end = meta(gd).home ? meta(gd).home[1] : barsOf(gd).x.length - 0.5;
        moveTo(gd, end - (right - left), end);
    }

    /** Button that leads back to the newest bar after moving into the past. */
    function updateLatestButton(gd) {
        let button = gd.querySelector(':scope > .chart-latest');
        const away = gd._fullLayout.xaxis.range[1] < barsOf(gd).x.length - 1;
        if (!button) {
            if (!away) return;
            button = document.createElement('button');
            button.type = 'button';
            button.className = 'chart-latest';
            button.textContent = 'Latest \u203a';
            button.title = 'Back to the newest bar';
            button.addEventListener('click', event => { event.stopPropagation(); showLatest(gd); });
            gd.appendChild(button);
        }
        button.hidden = !away;
        const { _size: size, yaxis } = gd._fullLayout;
        button.style.right = `${size.r + 8}px`;
        button.style.top = `${yaxis._offset + yaxis._length - 32}px`;
    }

    /* ----- Mouse wheel: plain wheel zooms (Plotly), Shift or a sideways wheel moves ----- */

    function onWheel(event, gd) {
        const sideways = Math.abs(event.deltaX) > Math.abs(event.deltaY);
        if (!event.shiftKey && !sideways) return;
        event.preventDefault();
        event.stopPropagation();
        gd._wheelDelta = (gd._wheelDelta || 0) + (sideways ? event.deltaX : event.deltaY);
        if (gd._wheelFrame) return;
        gd._wheelFrame = requestAnimationFrame(() => {
            const [left, right] = gd._fullLayout.xaxis.range;
            const shift = gd._wheelDelta * (right - left) * 0.0008;
            gd._wheelDelta = 0;
            gd._wheelFrame = null;
            window.Plotly.relayout(gd, { 'xaxis.range': [left + shift, right + shift] });
        });
    }

    // Category axes do not thin out their labels, so their number has to follow the width
    function fitLabels(gd) {
        const axis = gd._fullLayout.xaxis;
        const labels = barsOf(gd).x;
        if (!axis || !labels.length) return;
        const width = String(labels[labels.length - 1]).length * 6.5 + 24;
        const count = Math.max(2, Math.min(8, Math.floor(axis._length / width)));
        if (axis.nticks !== count) window.Plotly.relayout(gd, { 'xaxis.nticks': count });
    }

    function attach(gd) {
        if (gd._priceChart || typeof gd.on !== 'function' || !gd._fullLayout) return;
        gd._priceChart = true;
        gd.on('plotly_relayout', changes => {
            if (Object.keys(changes).some(key => key.startsWith('xaxis.range'))) fitAxes(gd);
        });
        gd.on('plotly_hover', event => {
            const point = event.points.find(candidate => !isHelper(candidate.fullData));
            if (!point) return;
            showReadout(gd, point.pointNumber);
            linkOthers(gd, barsOf(gd).x[point.pointNumber]);
        });
        gd.on('plotly_unhover', () => { showReadout(gd, -1); linkOthers(gd, null); });
        gd.on('plotly_click', click => onClick(gd, click));
        gd.addEventListener('mousemove', event => showPriceTag(gd, event));
        gd.addEventListener('mouseleave', () => showPriceTag(gd, null));
        gd.on('plotly_doubleclick', () => goHome(gd));
        gd.on('plotly_react', () => { gd._quote = null; showReadout(gd, -1); applyQuote(gd); });
        gd.on('plotly_afterplot', () => { fitLabels(gd); drawMeasure(gd); updateLatestButton(gd); });
        gd.on('plotly_relayouting', () => drawMeasure(gd));
        gd.addEventListener('mousedown', event => startMeasure(gd, event), true);
        gd.addEventListener('wheel', event => onWheel(event, gd), { passive: false, capture: true });
        showReadout(gd, -1);
        fitLabels(gd);
        updateLatestButton(gd);
        applyQuote(gd);
    }

    // These do something once; all other buttons of the toolbar are on or off
    const ACTIONS = ['refresh-all-panels-btn', 'toggle-fullscreen-btn', 'chart-csv-btn', 'chart-help-btn'];

    // The color alone does not tell a screen reader which buttons are on
    function markPressed() {
        document.querySelectorAll('.chart-toolbar .btn, .chart-view-tools .btn').forEach(button => {
            if (ACTIONS.includes(button.id)) return;
            const pressed = String(button.classList.contains('active'));
            if (button.getAttribute('aria-pressed') !== pressed) button.setAttribute('aria-pressed', pressed);
        });
    }

    // "New" is always followed by a search, so open it right away
    function openSymbolSearch() {
        const field = document.getElementById('new-tab-symbol-input');
        if (!field) return;
        // Dash opens the list without moving the focus into its search field
        const search = field.closest('.modal').querySelector('.dash-dropdown-search');
        if (search && !search._focused) {
            search._focused = true;
            search.focus();
        }
        if (field._opened) return;
        field._opened = true;
        setTimeout(() => field.isConnected && field.dataset.state === 'closed' && field.click(), 350); // after the fade
    }

    function scan() {
        document.querySelectorAll(`${AREA} .js-plotly-plot`).forEach(attach);
        markPressed();
        openSymbolSearch();
    }

    /* ----- Called by Dash after every pan and zoom (callbacks/scroll.py) ----- */

    function onRelayout(_changes, views, loaded) {
        const { no_update: same, callback_context: context } = window.dash_clientside;
        const trigger = context.triggered[0];
        const changes = trigger && trigger.value;
        const keys = Object.keys(changes || {});
        const moved = keys.some(key => /^shapes\[\d+\]\.y[01]$/.test(key));
        // fitAxes() follows every move, and its change of the y axis may be the one that arrives here
        if (!moved && !keys.some(key => /^[xy]axis\.range/.test(key))) return [same, same, same];

        const propId = trigger.prop_id;
        const id = JSON.parse(propId.slice(0, propId.lastIndexOf('.')));
        if (moved) return [same, same, { tab: id.index, changes, at: Date.now() }];
        const element = document.getElementById(JSON.stringify(id, Object.keys(id).sort()));
        const gd = element && element.querySelector('.js-plotly-plot');
        if (!gd || !gd._fullLayout) return [same, same, same];

        const [left, right] = gd._fullLayout.xaxis.range;
        const labels = barsOf(gd).x;
        const { home, timeframe, history } = meta(gd);
        const tabs = { ...((views && views.tabs) || {}) };
        if (home && Math.abs(left - home[0]) < 1e-6 && Math.abs(right - home[1]) < 1e-6) {
            delete tabs[id.index];
        } else {
            const end = labels.length - 1;
            const bar = Math.min(Math.max(Math.round(left), 0), end);
            tabs[id.index] = {
                timeframe, bar: labels[bar], offset: left - bar, span: right - left,
                follow: right >= end && left < end, right_gap: right - end, // keep up with new bars
            };
        }

        const state = ((loaded && loaded.tabs) || {})[id.index] || {};
        const complete = state.complete && state.timeframe === timeframe;
        const needsOlder = history && !complete && left < Math.min(right - left, 200) * 0.25;
        return [{ ...views, tabs }, needsOlder ? { tab: id.index, at: Date.now() } : same, same];
    }

    window.dash_clientside = Object.assign({}, window.dash_clientside, { charts: { onRelayout, onQuotes, onTabOrder } });

    /* ----- Dragging a chart tab to another place ----- */

    const TAB_GROUP = '#chart-tab-buttons .chart-tab-group';
    const tabId = group => JSON.parse(group.querySelector('.chart-tab-button').id).index;

    function onTabOrder(order, store) {
        const { no_update: same } = window.dash_clientside;
        if (!order || !store || !store.tabs) return same;
        const place = tab => (order.includes(tab.id) ? order.indexOf(tab.id) : order.length);
        return { ...store, tabs: [...store.tabs].sort((a, b) => place(a) - place(b)) };
    }

    document.addEventListener('mousedown', event => {
        const dragged = event.button === 0 && event.target.closest('.chart-tab-button') && event.target.closest(TAB_GROUP);
        if (!dragged) return;
        const startX = event.clientX;
        const id = tabId(dragged);
        let before; // id of the tab behind the new place, null for the end; undefined until it moved

        const mark = () => document.querySelectorAll(TAB_GROUP).forEach((group, i, all) => {
            const moving = before !== undefined;
            group.classList.toggle('dragged', moving && tabId(group) === id);
            group.classList.toggle('drop-before', moving && tabId(group) === before);
            group.classList.toggle('drop-after', moving && before === null && i === all.length - 1);
        });
        const move = next => {
            if (before === undefined && Math.abs(next.clientX - startX) < 8) return;
            next.preventDefault();
            const behind = [...document.querySelectorAll(TAB_GROUP)].find(group => {
                const box = group.getBoundingClientRect();
                return next.clientX < box.left + box.width / 2;
            });
            before = behind ? tabId(behind) : null;
            mark();
        };
        const finish = commit => {
            window.removeEventListener('mousemove', move);
            window.removeEventListener('mouseup', drop);
            window.removeEventListener('keydown', cancel, true);
            if (before === undefined) return;
            const target = before;
            before = undefined;
            mark();
            // Releasing the button is no click on the tab
            const swallow = click => { click.stopPropagation(); click.preventDefault(); };
            window.addEventListener('click', swallow, { capture: true, once: true });
            setTimeout(() => window.removeEventListener('click', swallow, true));
            if (!commit || target === id) return;
            const order = [...document.querySelectorAll(TAB_GROUP)].map(tabId);
            const rest = order.filter(other => other !== id);
            rest.splice(target === null ? rest.length : rest.indexOf(target), 0, id);
            if (rest.join() !== order.join()) window.dash_clientside.set_props('chart-tab-order', { data: rest });
        };
        const drop = () => finish(true);
        const cancel = key => {
            if (key.key !== 'Escape' || before === undefined) return;
            key.stopImmediatePropagation();
            finish(false);
        };
        window.addEventListener('mousemove', move);
        window.addEventListener('mouseup', drop);
        window.addEventListener('keydown', cancel, true);
    });

    /* ----- Keys and clicks; the list for users is SHORTCUTS in layout.py ----- */

    const click = selector => {
        const element = document.querySelector(selector);
        if (element) element.click();
    };

    /** Chart under the pointer, otherwise the selected one. */
    const currentGraph = () => document.querySelector(`${AREA} .js-plotly-plot:hover`)
        || document.querySelector(`${AREA} .chart-panel.selected .js-plotly-plot`)
        || document.querySelector(`${AREA} .js-plotly-plot`);

    function switchTab(step) {
        const tabs = [...document.querySelectorAll('#chart-tab-buttons .chart-tab-button')];
        const next = tabs[tabs.findIndex(tab => tab.classList.contains('active')) + step];
        if (!next) return;
        next.click();
        next.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    }

    const KEYS = {
        f: () => click('#toggle-fullscreen-btn'),
        m: () => (measuring ? cancelMeasure() : setMeasuring(true)),
        n: () => click('#add-chart-tab-btn'),
        j: () => switchTab(1),
        k: () => switchTab(-1),
    };
    const GRAPH_KEYS = {
        ArrowLeft: gd => pan(gd, -0.15),
        ArrowRight: gd => pan(gd, 0.15),
        '+': gd => zoom(gd, 0.8),
        '-': gd => zoom(gd, 1.25),
        0: goHome,
    };

    document.addEventListener('keydown', event => {
        const workspace = document.getElementById('chart-workspace');
        if (!workspace || workspace.offsetParent === null && !workspace.classList.contains('chart-container-fullscreen')) return;
        if (event.ctrlKey || event.metaKey || event.altKey) return;
        if (event.target.closest('input, textarea, select, [contenteditable="true"], [role="combobox"], [role="listbox"]')) return;
        if (document.querySelector('.modal.show')) return;
        const key = event.key.length === 1 ? event.key.toLowerCase() : event.key;
        if (Object.hasOwn(GRAPH_KEYS, key)) { // may repeat while the key is held
            const gd = currentGraph();
            if (!gd || !gd._priceChart) return;
            event.preventDefault();
            GRAPH_KEYS[key](gd);
        } else if (event.repeat) {
            return;
        } else if (Object.hasOwn(KEYS, key)) {
            event.preventDefault(); // N would be typed into the search that it opens
            KEYS[key]();
        } else if (/^[1-8]$/.test(key)) {
            const button = workspace.querySelectorAll('.chart-timeframes button')[Number(key) - 1];
            if (button) button.click();
        }
    });

    // On the window, so that Escape removes a measurement before it can leave fullscreen
    window.addEventListener('keydown', event => {
        if (event.key !== 'Escape' || document.querySelector('.modal.show') || !cancelMeasure()) return;
        event.preventDefault();
        event.stopImmediatePropagation();
    }, true);

    document.addEventListener('click', event => {
        if (event.target.closest('#chart-measure-btn')) KEYS.m();
    });

    // Middle click closes a chart, like the tabs of a browser
    const closeButton = event => {
        const group = event.button === 1 && event.target.closest('.chart-tab-group');
        return group && group.querySelector('.chart-tab-close');
    };
    document.addEventListener('mousedown', event => closeButton(event) && event.preventDefault()); // no autoscroll
    document.addEventListener('auxclick', event => {
        const button = closeButton(event);
        if (button) button.click();
    });

    function start() {
        scan();
        let frame = null;
        new MutationObserver(() => {
            if (frame) return;
            frame = requestAnimationFrame(() => { frame = null; scan(); });
        }).observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['class'] });
    }

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
    else start();
})();
