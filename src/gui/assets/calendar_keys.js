/* Keys of the Calendar tab: arrows go back and forward, T to today, D W M Y L change the view. */
(() => {
    const VIEWS = {d: 'day', w: 'week', m: 'month', y: 'year', l: 'list'};
    const BUTTONS = {ArrowLeft: 'calendar-previous', ArrowRight: 'calendar-next', t: 'calendar-today'};

    document.addEventListener('keydown', event => {
        if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
        // Only while the tab is visible, and never while something is typed, chosen or shown in a dialog
        if (!document.getElementById('calendar-body')?.offsetParent) return;
        if (event.target.closest?.('input:not([type=radio]):not([type=checkbox]), textarea, select, [contenteditable], '
                + '.dash-dropdown, .dash-dropdown-content, .modal')) return;
        const radio = event.target.matches?.('input[type=radio]');
        if (radio && event.key.startsWith('Arrow')) return;  // the arrows already choose a button there
        const key = event.key.length === 1 ? event.key.toLowerCase() : event.key;
        const target = key in BUTTONS ? document.getElementById(BUTTONS[key])
            : key in VIEWS ? document.querySelector(`#calendar-view input[value="${VIEWS[key]}"]`) : null;
        if (!target) return;
        event.preventDefault();
        target.click();
    });
})();
