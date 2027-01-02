/* Reminders before an event, in every tab. The events come as JSON in #calendar-reminders
   (src/gui/tabs/calendar/reminders.py), how long before in the field #calendar-remind. */
(() => {
    const STORE = 'calendar-reminders-seen';
    const EVERY = 10000;
    const clock = new Intl.DateTimeFormat('en-GB', {hour: '2-digit', minute: '2-digit'});
    const shown = new Map();
    let box = null;

    function closed() {
        try { return JSON.parse(localStorage.getItem(STORE)) || {}; } catch { return {}; }
    }

    function remember(key, at) {
        const now = Date.now();
        const kept = Object.entries(closed()).filter(([, time]) => time > now);
        try { localStorage.setItem(STORE, JSON.stringify(Object.fromEntries([...kept, [key, at]]))); } catch { /* private window */ }
    }

    function add(tag, className, parent, text) {
        const node = document.createElement(tag);
        node.className = className;
        if (text) node.textContent = text;
        parent.append(node);
        return node;
    }

    function hide(key) {
        shown.get(key)?.node.remove();
        shown.delete(key);
    }

    function show(key, event) {
        if (!box) {
            box = add('div', 'reminders', document.body);
            box.setAttribute('role', 'status');
        }
        const node = add('div', 'reminder', box);
        const text = add('div', 'reminder-text', node);
        add('strong', '', text, event.title);
        const when = add('div', 'small', text);
        add('div', 'small text-muted', text, event.detail);
        const link = add('a', 'small', text, 'Open the calendar');
        link.href = '#calendar';
        const close = add('button', 'btn-close btn-close-white', node);
        close.type = 'button';
        close.setAttribute('aria-label', `Close the reminder: ${event.title}`);
        close.addEventListener('click', () => { remember(key, event.at); hide(key); });
        shown.set(key, {node, when});
    }

    function update() {
        const source = document.getElementById('calendar-reminders')?.textContent;
        const lead = Number(document.getElementById('calendar-remind')?.value || 0) * 60000;
        let events = [];
        try { events = JSON.parse(source || '[]'); } catch { return; }
        const now = Date.now(), seen = closed(), due = new Set();
        events.forEach(event => {
            const key = `${event.at}|${event.title}`, left = event.at - now;
            if (left <= 0 || left > lead || key in seen) return;
            due.add(key);
            if (!shown.has(key)) show(key, event);
            const text = `In ${Math.ceil(left / 60000)} min, at ${clock.format(event.at)}`;
            const when = shown.get(key).when;
            if (when.textContent !== text) when.textContent = text;
        });
        [...shown.keys()].filter(key => !due.has(key)).forEach(hide);
    }

    setInterval(update, EVERY);
    document.addEventListener('change', event => { if (event.target.id === 'calendar-remind') update(); });
})();
