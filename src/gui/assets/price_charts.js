/*
 * Live charts in the browser: fits the price axis to the visible bars, shows the
 * values under the crosshair, remembers the position and handles wheel and keys.
 * The figures come from src/gui/tabs/charts/price_figure.py.
 */
(() => {
    'use strict';

    const PADDING = 0.06; // same as Y_PADDING in price_figure.py
    const TOP_MARGIN = 32; // the same there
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

    /** Ranges of the value axes that show all bars of a part of the time axis. */
    function fittedRanges(gd, range) {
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
        return changes;
    }

    /** Keeps some bars in view: there is nothing to see beyond the first and the last one. */
    function insideRange(gd, left, right) {
        const total = barsOf(gd).x.length;
        const span = Math.min(right - left, Math.max(total * 1.2, 10));
        const room = span * 0.25;
        const start = span < right - left ? (left + right - span) / 2 : left;
        const inside = Math.max(-0.5 - room, Math.min(start, total - 0.5 + room - span));
        return [inside, inside + span];
    }

    /** Moves all axes at once: every further relayout would draw the whole chart again. */
    function moveTo(gd, left, right) {
        const range = insideRange(gd, left, right);
        window.Plotly.relayout(gd, { 'xaxis.range': range, ...fittedRanges(gd, range) });
    }

    /** The same after Plotly moved the time axis itself, by dragging or with the wheel. */
    function followMove(gd) {
        const range = insideRange(gd, ...gd._fullLayout.xaxis.range);
        const changes = Object.entries({ 'xaxis.range': range, ...fittedRanges(gd, range) }).filter(([key, wanted]) => {
            const shown = gd._fullLayout[key.split('.')[0]].range;
            const tolerance = Math.abs(wanted[1] - wanted[0]) * 1e-6;
            return wanted.some((value, i) => Math.abs(value - shown[i]) > tolerance);
        });
        if (changes.length) window.Plotly.relayout(gd, Object.fromEntries(changes));
    }

    const goHome = gd => meta(gd).home && moveTo(gd, ...meta(gd).home);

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
            // The labels are local times: 10:00 in New York is not 10:00 in Frankfurt
            const sameClock = (meta(other).utcOffset ?? null) === (meta(gd).utcOffset ?? null);
            const index = label === null || !sameClock ? -1 : barsOf(other).x.indexOf(label);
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

    /** Whether a quote is from the time of the last bar; a later one belongs to a bar yet to come. */
    function inLastBar(gd, { market_time: time }) {
        const [start, end] = meta(gd).lastBar || [];
        return isNumber(time) && time >= start && time < end;
    }

    /** Moves the last bar to a quote from its own time. Returns the opening price of a moved candle. */
    function moveLastBar(gd, quote) {
        if (!inLastBar(gd, quote)) return undefined;
        const { price } = quote;
        const bars = gd.data[0];
        const last = barsOf(gd).x.length - 1;
        // New arrays: Plotly redraws them together with the price line
        const put = (key, value) => { bars[key] = Object.assign(Array.from(traces(gd)[0][key]), { [last]: value }); };
        if (traces(gd)[0].type !== 'candlestick') {
            put('y', price);
            return undefined;
        }
        const { open, high, low } = traces(gd)[0];
        put('high', Math.max(high[last], price));
        put('low', Math.min(low[last], price));
        put('close', price);
        return open[last];
    }

    function applyQuote(gd) {
        const { symbol, base } = meta(gd);
        const price = quotes[symbol] && quotes[symbol].price;
        if (!isNumber(price) || price <= 0) return;
        const panel = gd.closest('.chart-panel');
        if (panel) {
            setText(panel.querySelector('.chart-price'), `${meta(gd).prefix || ''}${format(price)}`);
            const changed = panel.querySelector('.chart-change');
            if (changed && isNumber(base) && base) {
                const change = price - base;
                const digits = price < 1 ? 4 : 2;
                setText(changed, `${change >= 0 ? '+' : '-'}${Math.abs(change).toLocaleString('en-US', {
                    minimumFractionDigits: digits, maximumFractionDigits: digits,
                })} (${format((price / base - 1) * 100, '%')})`);
                changed.classList.toggle('text-success', change >= 0);
                changed.classList.toggle('text-danger', change < 0);
            }
            if (inLastBar(gd, quotes[symbol])) {
                for (const [key, better] of [['high', Math.max], ['low', Math.min]]) {
                    const fact = panel.querySelector(`[data-${key}]`);
                    if (!fact) continue;
                    fact.dataset[key] = better(Number(fact.dataset[key]), price);
                    setText(fact, `${meta(gd).prefix || ''}${format(Number(fact.dataset[key]))}`);
                }
            }
            panel.querySelectorAll('.level-chip [data-price]').forEach(distance => {
                const share = (Number(distance.dataset.price) / price - 1) * 100;
                setText(distance, `${share >= 0 ? '+' : ''}${share.toFixed(1)}%`);
            });
        }
        const guide = traces(gd).findIndex(trace => trace.meta === 'guide');
        // Dash draws the same figure again after every move: nothing to do then
        if (guide < 0 || traces(gd)[guide].y[0] === price) return;
        const opened = moveLastBar(gd, quotes[symbol]);
        const height = isLog(gd) ? Math.log10(price) : price;
        const layout = { 'annotations[0].y': height, 'annotations[0].text': format(price) };
        const style = { y: [[price, price]] };
        if (isNumber(opened)) {
            const { increasing, decreasing } = traces(gd)[0];
            const color = (price >= opened ? increasing : decreasing).line.color;
            layout['annotations[0].bgcolor'] = color;
            style['line.color'] = color;
        }
        const { xaxis, yaxis: { range: [low, high] } } = gd._fullLayout;
        const visible = xaxis.range[1] >= barsOf(gd).x.length - 1;
        // Part of the same update: a relayout would count as a move and load older bars
        if (visible && (height < low || height > high)) {
            const pad = (high - low) * PADDING;
            layout['yaxis.range'] = [Math.min(low, height - pad), Math.max(high, height + pad)];
        }
        window.Plotly.update(gd, style, layout, [guide]);
        if (!gd.matches(':hover')) showReadout(gd, -1);
    }

    /** A message that stays until it is closed: the price may cross while nobody is looking. */
    function showMessage(message, rising) {
        const area = document.getElementById('chart-alerts');
        if (!area) return;
        const alert = document.createElement('div');
        alert.className = `chart-alert ${rising ? 'up' : 'down'}`;
        const text = document.createElement('span');
        const time = new Date().toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
        text.textContent = `${time}  ${message}`;
        const close = document.createElement('button');
        close.type = 'button';
        close.className = 'btn-close btn-close-sm';
        close.setAttribute('aria-label', 'Close');
        close.addEventListener('click', () => alert.remove());
        alert.append(text, close);
        area.prepend(alert);
        while (area.children.length > MAX_ALERTS) area.lastChild.remove();
    }

    const onNotice = notice => { if (notice) showMessage(notice.text, false); };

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
                    const rising = to > from;
                    const prefix = now[tab.symbol].prefix || '';
                    const name = line.name || (group === 'brackets' ? 'bracket' : 'break');
                    showMessage(`${tab.symbol} ${rising ? 'rose above' : 'fell below'} ${name} ${prefix}${format(level)}, now ${prefix}${format(to)}`, rising);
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
        const changes = {};
        if (axis.nticks !== count) changes['xaxis.nticks'] = count;
        // The values above the plot need several rows in a narrow chart with many indicators
        const box = gd.querySelector(':scope > .chart-readout');
        const shown = gd._fullLayout.margin.t;
        const top = box && box.offsetHeight ? Math.max(TOP_MARGIN, box.offsetTop + box.offsetHeight + 6) : shown;
        // Their width changes under the pointer; the plot must not jump back and forth then
        if (top > shown || (top < shown && !gd.matches(':hover'))) changes['margin.t'] = top;
        if (Object.keys(changes).length) window.Plotly.relayout(gd, changes);
    }

    /** Names the lines of a comparison at their last visible value, without overlapping. */
    function nameLines(gd) {
        gd.querySelectorAll(':scope > .chart-line-name').forEach(label => label.remove());
        if (!meta(gd).unit) return;
        const { xaxis, yaxis } = gd._fullLayout;
        const last = Math.min(Math.floor(xaxis.range[1]), barsOf(gd).x.length - 1);
        const height = 17;
        const names = traces(gd).filter(trace => isNumber(trace.y[last]))
            .map(trace => ({ trace, top: yaxis.l2p(trace.y[last]) - height / 2 }))
            .sort((a, b) => a.top - b.top);
        names.forEach((name, i) => { name.top = Math.max(name.top, i ? names[i - 1].top + height : 0); });
        names.reduceRight((limit, name) => (name.top = Math.min(name.top, limit)) - height, yaxis._length - height);
        for (const { trace, top } of names) {
            const label = document.createElement('span');
            label.className = 'chart-line-name';
            label.textContent = trace.name;
            label.title = trace.name;
            label.style.cssText = `left: ${xaxis._offset + xaxis._length + 2}px; top: ${yaxis._offset + top}px;`;
            label.style.backgroundColor = trace.line.color;
            gd.appendChild(label);
        }
    }

    function attach(gd) {
        if (gd._priceChart || typeof gd.on !== 'function' || !gd._fullLayout) return;
        gd._priceChart = true;
        gd.on('plotly_relayout', changes => {
            if (Object.keys(changes).some(key => key.startsWith('xaxis.range'))) followMove(gd);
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
        gd.on('plotly_react', () => { showReadout(gd, -1); applyQuote(gd); });
        gd.on('plotly_afterplot', () => { fitLabels(gd); drawMeasure(gd); updateLatestButton(gd); nameLines(gd); });
        gd.on('plotly_relayouting', () => drawMeasure(gd));
        gd.addEventListener('mousedown', event => startMeasure(gd, event), true);
        gd.addEventListener('wheel', event => onWheel(event, gd), { passive: false, capture: true });
        showReadout(gd, -1);
        fitLabels(gd);
        updateLatestButton(gd);
        nameLines(gd);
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
        showActiveTab();
    }

    /* ----- Called by Dash after every pan and zoom (callbacks/scroll.py) ----- */

    function onRelayout(_changes, views, loaded) {
        const { no_update: same, callback_context: context } = window.dash_clientside;
        const trigger = context.triggered[0];
        const changes = trigger && trigger.value;
        const keys = Object.keys(changes || {});
        const moved = keys.some(key => /^shapes\[\d+\]\.y[01]$/.test(key));
        // followMove() follows every drag, and its change of the y axis may be the one that arrives here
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

    window.dash_clientside = Object.assign({}, window.dash_clientside, { charts: { onRelayout, onQuotes, onNotice, onTabOrder, onSymbolChosen, onTabClick, onTabClose, onSetting, onTabsStored, onPanelButton } });

    /** Enables "Add Chart" and moves the focus there, so that Enter adds the chosen symbol. */
    function onSymbolChosen(symbol) {
        // After Dash has enabled the button and the list has given the focus back
        if (symbol) setTimeout(() => document.getElementById('new-tab-add-btn')?.focus(), 150);
        return !symbol;
    }

    /* ----- Clicks that change the list of charts. Here and not on the server: of two quick
       clicks, the later answer would undo the other one ----- */

    let newest = null; // list of charts including clicks that Dash has yet to store
    let unstored = []; // the results of those clicks, as JSON

    function commit(state) {
        newest = state;
        unstored.push(JSON.stringify(state));
        return state;
    }

    /** Called after every change of the store, whoever made it. */
    function onTabsStored(store) {
        const own = unstored.indexOf(JSON.stringify(store));
        unstored = own < 0 ? [] : unstored.slice(own + 1);
        if (!unstored.length) newest = store;
    }

    const handled = new Map(); // button -> number of clicks when it was last handled

    /**
     * Ids of the buttons that were really clicked. Buttons that were just drawn trigger as well,
     * without a number of clicks, and so do the unchanged ones next to them, with their old number.
     */
    function freshClicks({ triggered, inputs }) {
        for (const [button, clicks] of Object.entries(inputs || {})) {
            if (!clicks) handled.delete(button); // drawn again: it counts from the start
        }
        const fresh = triggered.filter(({ prop_id: button, value }) => value && handled.get(button) !== value);
        fresh.forEach(({ prop_id: button, value }) => handled.set(button, value));
        return fresh.map(({ prop_id: button }) => JSON.parse(button.slice(0, button.lastIndexOf('.'))));
    }
    window.tradeMeUpFreshClicks = freshClicks; // for relationship_graph.js

    /** Passes a click on a button of a chart on to the server. */
    function onPanelButton() {
        const { no_update: same, callback_context: context } = window.dash_clientside;
        const id = freshClicks(context).pop();
        return id ? { ...id, at: Date.now() } : same;
    }

    /**
     * Applies every click to the newest state; ``change`` returns the new one, or nothing.
     * The state that Dash passes along lacks a click from a moment ago.
     */
    function applyClicks(store, change) {
        const { no_update: same, callback_context: context } = window.dash_clientside;
        const now = newest || store;
        if (!now || !now.tabs) return same;
        const next = freshClicks(context).reduce((state, id) => change(state, id) || state, now);
        return next === now ? same : commit(next);
    }

    function markActiveTab(id) {
        document.querySelectorAll('#chart-tab-buttons .chart-tab-button').forEach(button => {
            button.classList.toggle('active', JSON.parse(button.id).index === id);
        });
    }

    function onTabClick(_clicks, store) {
        return applyClicks(store, (state, { index }) => {
            if (index === state.active_tab || !state.tabs.some(tab => tab.id === index)) return null;
            markActiveTab(index); // the server redraws the bar later, and the next key starts here
            return { ...state, active_tab: index };
        });
    }

    const MAX_CLOSED = 10;
    const OFFER_TIME = 8000;
    const closed = []; // the last closed charts with their place in the bar
    let offerTimer = null;

    function hideOffer() {
        clearTimeout(offerTimer);
        document.querySelector('.chart-undo')?.remove();
    }

    function offerReopen(tab, position) {
        closed.push({ tab, position });
        if (closed.length > MAX_CLOSED) closed.shift();
        hideOffer();
        const offer = document.createElement('div');
        offer.className = 'chart-undo';
        offer.setAttribute('role', 'status');
        const button = document.createElement('button');
        button.type = 'button';
        button.textContent = 'Undo';
        button.title = 'Open it again with its settings (key U)';
        button.addEventListener('click', reopenTab);
        offer.append(`${tab.symbol} closed`, button);
        document.body.appendChild(offer);
        offerTimer = setTimeout(hideOffer, OFFER_TIME);
    }

    /** Brings back the chart closed last, with its settings, in its old place. */
    function reopenTab() {
        hideOffer();
        if (!closed.length || !newest || !newest.tabs) return;
        const { tab, position } = closed.pop();
        if (newest.tabs.some(other => other.id === tab.id)) return;
        const tabs = [...newest.tabs];
        tabs.splice(position, 0, tab);
        window.dash_clientside.set_props('chart-tabs-store', { data: commit({ ...newest, tabs, active_tab: tab.id }) });
    }

    function onTabClose(_clicks, store) {
        return applyClicks(store, (state, { index }) => {
            const position = state.tabs.findIndex(tab => tab.id === index);
            if (position < 0 || state.tabs.length < 2) return null; // the last chart stays
            const tabs = state.tabs.filter(tab => tab.id !== index);
            offerReopen(state.tabs[position], position);
            const active = state.active_tab === index ? tabs[Math.max(0, position - 1)].id : state.active_tab;
            return { ...state, tabs, active_tab: active };
        });
    }

    function onSetting(_clicks, store, defaults) {
        return applyClicks(store, (state, { key, value }) => {
            const active = state.tabs.find(tab => tab.id === state.active_tab) || state.tabs[0];
            if (!active || active[key] === value) return null;
            const name = key === 'toggle' ? `show_${value}` : key;
            const setting = key === 'toggle' ? !(active[name] ?? defaults[value]) : value;
            return { ...state, tabs: state.tabs.map(tab => (tab === active ? { ...tab, [name]: setting } : tab)) };
        });
    }

    /* ----- Tab bar with more charts than fit ----- */

    const tabBar = () => document.getElementById('chart-tab-buttons');
    let shownTab = null;

    /** Fades the sides on which more tabs follow. */
    function markHiddenTabs() {
        const bar = tabBar();
        if (!bar) return;
        bar.classList.toggle('more-left', bar.scrollLeft > 1);
        bar.classList.toggle('more-right', bar.scrollLeft + bar.clientWidth < bar.scrollWidth - 1);
    }

    /** Scrolls to the active tab when it changes, but leaves the bar alone otherwise. */
    function showActiveTab() {
        const bar = tabBar();
        const active = bar && bar.querySelector('.chart-tab-button.active');
        if (active && bar.clientWidth && active.id !== shownTab) {
            shownTab = active.id;
            const box = active.closest('.chart-tab-group').getBoundingClientRect();
            const view = bar.getBoundingClientRect();
            const margin = 40; // wider than the fade
            if (box.left < view.left + margin) bar.scrollLeft += box.left - view.left - margin;
            else if (box.right > view.right - margin) bar.scrollLeft += box.right - view.right + margin;
        }
        markHiddenTabs();
    }

    document.addEventListener('scroll', event => { if (event.target === tabBar()) markHiddenTabs(); }, true);
    window.addEventListener('resize', markHiddenTabs);
    document.addEventListener('wheel', event => {
        const bar = event.target.closest && event.target.closest('#chart-tab-buttons');
        if (!bar || event.ctrlKey || bar.scrollWidth <= bar.clientWidth || Math.abs(event.deltaX) > Math.abs(event.deltaY)) return;
        event.preventDefault();
        bar.scrollLeft += event.deltaMode ? event.deltaY * 40 : event.deltaY;
    }, { passive: false });

    // Enter in the form of a new level does the same as its button
    document.addEventListener('keydown', event => {
        const field = event.key === 'Enter' && event.target.closest && event.target.closest('input[id*="overlay-add-"]');
        if (!field) return;
        const { group, tab } = JSON.parse(field.id);
        // After Dash has taken over the typed value
        setTimeout(() => document.getElementById(JSON.stringify({ group, tab, type: 'overlay-add-btn' }))?.click(), 150);
    });

    /* ----- Dragging a chart tab to another place ----- */

    const TAB_GROUP = '#chart-tab-buttons .chart-tab-group';
    const tabId = group => JSON.parse(group.querySelector('.chart-tab-button').id).index;

    function onTabOrder(order, store) {
        const { no_update: same } = window.dash_clientside;
        const now = newest || store;
        if (!order || !now || !now.tabs) return same;
        const place = tab => (order.includes(tab.id) ? order.indexOf(tab.id) : order.length);
        return commit({ ...now, tabs: [...now.tabs].sort((a, b) => place(a) - place(b)) });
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
            const view = tabBar().getBoundingClientRect();
            if (next.clientX > view.right - 30) tabBar().scrollLeft += 15;
            else if (next.clientX < view.left + 30) tabBar().scrollLeft -= 15;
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
        markActiveTab(JSON.parse(next.id).index);
        next.click();
    }

    const KEYS = {
        f: () => click('#toggle-fullscreen-btn'),
        m: () => (measuring ? cancelMeasure() : setMeasuring(true)),
        n: () => click('#add-chart-tab-btn'),
        j: () => switchTab(1),
        k: () => switchTab(-1),
        u: reopenTab,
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
