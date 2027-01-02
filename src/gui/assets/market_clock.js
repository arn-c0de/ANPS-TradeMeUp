/**
 * Clock and exchange status in the top bar.
 * The schedule comes as JSON in #market-schedule (src/services/market_hours.py), the
 * index levels in #market-quotes (src/services/market_indices.py);
 * everything that changes with time is computed here, in the time zone of the browser.
 */
(function() {
    const LABELS = { open: 'Open', pre: 'Pre-market', post: 'After-hours', break: 'Lunch break', closed: 'Closed', idle: 'No trading' };
    const OFFLINE_AFTER = 20; // seconds without an answer of the server

    const format = options => new Intl.DateTimeFormat('en-GB', options);
    const clockFormat = format({ hour: '2-digit', minute: '2-digit', second: '2-digit' });
    const timeFormat = format({ hour: '2-digit', minute: '2-digit' });
    const dayFormat = format({ weekday: 'short' });
    const dateFormat = format({ weekday: 'long', day: 'numeric', month: 'short', year: 'numeric' });

    // An index that has not moved this long after the opening: a holiday missing in the schedule
    const IDLE_AFTER = 45 * 60000;
    const eventFormat = format({ weekday: 'short', day: 'numeric', month: 'short', timeZone: 'UTC' });
    const priceFormat = new Intl.NumberFormat('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });

    let source = null;
    let quoteSource = null;
    let quotes = {};
    let markets = [];
    let lastAnswer = null;
    let silentTicks = 0;

    function element(tag, className, parent) {
        const node = document.createElement(tag);
        node.className = className;
        if (parent) parent.append(node);
        return node;
    }

    function setText(node, text) {
        if (node && node.textContent !== text) node.textContent = text;
    }

    function setState(node, state) {
        if (node.dataset.state !== state) node.dataset.state = state;
    }

    /** "2d 4h", "3h 05m", "12m" without line breaks; rounded up, so that it never shows 0m. */
    function duration(ms) {
        const minutes = Math.ceil(ms / 60000);
        const hours = Math.floor(minutes / 60);
        if (hours >= 24) return `${Math.floor(hours / 24)}d\u00a0${hours % 24}h`;
        return hours ? `${hours}h\u00a0${String(minutes % 60).padStart(2, '0')}m` : `${minutes}m`;
    }

    function buildEvents(events) {
        const list = document.getElementById('market-events');
        list.replaceChildren();
        events.forEach(event => {
            const row = element('li', 'market-event', list);
            element('span', 'market-time', row).textContent = eventFormat.format(Date.parse(event.date));
            element('span', 'market-city', row).textContent = event.cities;
            element('span', '', row).textContent = event.text;
        });
    }

    function showChange(node, quote) {
        setText(node, quote ? `${quote.change > 0 ? '+' : ''}${quote.change.toFixed(2)}%` : '');
        setState(node, !quote || Math.abs(quote.change) < 0.005 ? 'flat' : quote.change > 0 ? 'up' : 'down');
    }

    function build(schedule) {
        const strip = document.getElementById('market-strip');
        const list = document.getElementById('market-list');
        strip.replaceChildren();
        list.replaceChildren();
        markets = schedule.map(market => {
            const entry = {
                ...market,
                time: format({ hour: '2-digit', minute: '2-digit', timeZone: market.tz }),
                day: format({ weekday: 'short', timeZone: market.tz }),
                // Swedish dates are written like ISO dates, the keys of the holidays
                isoDate: new Intl.DateTimeFormat('sv-SE', { timeZone: market.tz }),
            };
            if (market.pinned) {
                entry.chip = element('span', 'market-chip', strip);
                element('span', 'market-dot', entry.chip);
                element('span', 'market-code', entry.chip).textContent = market.code;
                entry.chipTime = element('span', 'market-time', entry.chip);
                entry.chipChange = element('span', 'market-change', entry.chip);
            }
            const row = entry.row = element('li', 'market-row', list);
            element('span', 'market-dot', row);
            const place = element('div', 'market-place', row);
            element('div', 'market-city', place).textContent = market.city;
            element('div', 'market-sub', place).textContent = market.name;
            const local = element('div', 'market-local', row);
            entry.rowTime = element('div', 'market-time', local);
            element('div', 'market-sub', local).textContent = market.hours;
            const index = element('button', 'market-index', row);
            index.type = 'button';
            index.title = `Open ${market.index} in Live Charts`;
            index.addEventListener('click', () => {
                document.getElementById('market-menu').open = false;
                // The time makes a second click on the same index a change
                window.dash_clientside.set_props('market-chart-request', { data: { code: market.code, at: Date.now() } });
            });
            element('div', 'market-sub', index).textContent = market.index;
            const level = element('div', 'market-level', index);
            entry.price = element('span', 'market-time', level);
            entry.change = element('span', 'market-change', level);
            const status = element('div', 'market-status', row);
            entry.badge = element('span', 'market-badge', status);
            entry.next = element('div', 'market-sub', status);
            entry.progress = element('div', 'market-progress', status);
            if (market.note) row.title = market.note;
            return entry;
        });
    }

    function update(market, now) {
        const phase = market.phases.find(([, start, end]) => start <= now && now < end);
        const quote = quotes[market.code];
        // Sessions of the running day; a lunch break separates two of them
        const day = phase ? market.isoDate.format(now) : '';
        const sessions = market.phases.filter(([kind, start]) => kind === 'open' && market.isoDate.format(start) === day);
        const idle = phase && ['open', 'break'].includes(phase[0]) && quote && quote.time
            && quote.fetched * 1000 - sessions[0][1] > IDLE_AFTER && quote.time * 1000 < sessions[0][1];
        const state = idle ? 'idle' : phase ? phase[0] : 'closed';
        const holiday = market.holidays[market.isoDate.format(now)];
        const label = state === 'closed' && holiday ? `Closed: ${holiday}` : LABELS[state];

        let next = '';
        let change = null; // the next opening or closing, for the headline of the list
        if (state === 'open') {
            next = `closes ${timeFormat.format(phase[2])}, in\u00a0${duration(phase[2] - now)}`;
            change = phase[2];
        } else {
            const opening = market.phases.find(([kind, start]) => kind === 'open' && start > now
                && !(idle && market.isoDate.format(start) === day));
            if (opening) {
                change = opening[1];
                const sameDay = new Date(opening[1]).toDateString() === new Date(now).toDateString();
                const weekday = sameDay ? '' : `${dayFormat.format(opening[1])} `;
                next = `opens ${weekday}${timeFormat.format(opening[1])}, in\u00a0${duration(opening[1] - now)}`;
            }
        }

        const time = market.time.format(now);
        setState(market.row, state);
        setText(market.rowTime, `${market.day.format(now)} ${time}`);
        setText(market.badge, label);
        setText(market.next, next);
        setText(market.price, quote ? priceFormat.format(quote.price) : '');
        showChange(market.change, quote);
        const begin = sessions.length ? sessions[0][1] : 0;
        const end = sessions.length ? sessions[sessions.length - 1][2] : 0;
        const trading = state === 'open' || state === 'break';
        market.progress.style.setProperty('--done', trading ? `${((now - begin) / (end - begin) * 100).toFixed(1)}%` : '0%');
        market.progress.hidden = !trading;
        if (market.chip) {
            showChange(market.chipChange, quote);
            setState(market.chip, state);
            setText(market.chipTime, time);
            const title = `${market.city}: ${label}${next ? `, ${next}` : ''}`
                + (quote ? `\n${market.index} ${market.price.textContent} (${market.change.textContent})` : '');
            if (market.chip.title !== title) market.chip.title = title;
        }
        return { open: state === 'open', change, text: `${market.city} ${next}` };
    }

    /** The server renews the "Live" pill every 5 seconds; say so when it stops. */
    function checkServer() {
        const pill = document.querySelector('#live-status [data-answer]');
        if (!pill) return;
        silentTicks = pill.dataset.answer === lastAnswer ? silentTicks + 1 : 0;
        lastAnswer = pill.dataset.answer;
        document.getElementById('live-status').classList.toggle('offline', silentTicks > OFFLINE_AFTER);
    }

    function tick() {
        setTimeout(tick, 1000 - Date.now() % 1000);
        const data = document.getElementById('market-schedule');
        if (!data) return; // Dash has not rendered the page yet
        if (data.textContent && data.textContent !== source) {
            source = data.textContent;
            const schedule = JSON.parse(source);
            build(schedule.markets);
            buildEvents(schedule.events);
        }
        const quoteData = document.getElementById('market-quotes').textContent;
        if (quoteData && quoteData !== quoteSource) {
            quoteSource = quoteData;
            quotes = JSON.parse(quoteData);
        }
        const now = Date.now();
        setText(document.getElementById('clock-time'), clockFormat.format(now));
        setText(document.getElementById('clock-date'), dateFormat.format(now));
        const states = markets.map(market => update(market, now));
        const open = states.filter(state => state.open).length;
        const upcoming = states.filter(state => state.change).sort((a, b) => a.change - b.change)[0];
        setText(document.getElementById('market-next'), upcoming ? `Next: ${upcoming.text}` : '');
        setText(document.getElementById('market-count'), `${open} of ${markets.length} markets open`);
        checkServer();
    }

    const menu = () => document.querySelector('#market-menu[open]');
    document.addEventListener('click', event => {
        const open = menu();
        if (open && !open.contains(event.target)) open.open = false;
    });
    document.addEventListener('keydown', event => {
        const open = event.key === 'Escape' && menu();
        if (!open) return;
        open.open = false;
        open.querySelector('summary').focus();
    });

    tick();
})();
