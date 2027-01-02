/* Calendar tab on phones: swiping goes back and forward, and a tapped day of the month comes into view. */
(() => {
    const DISTANCE = 60, LONGEST = 700;
    const phone = window.matchMedia('(max-width: 767.98px)');
    let start = null;

    /** Inside something that scrolls sideways itself, such as the row of the next events. */
    function scrollsSideways(node, body) {
        for (; node && node !== body; node = node.parentElement) {
            if (node.scrollWidth > node.clientWidth + 1 && /auto|scroll/.test(getComputedStyle(node).overflowX)) return true;
        }
        return false;
    }

    document.addEventListener('touchstart', event => {
        const body = event.target.closest?.('#calendar-body');
        const touch = event.touches[0];
        start = body && event.touches.length === 1 && !scrollsSideways(event.target, body)
            ? {x: touch.clientX, y: touch.clientY, at: event.timeStamp} : null;
    }, {passive: true});

    document.addEventListener('touchend', event => {
        if (!start) return;
        const touch = event.changedTouches[0];
        const x = touch.clientX - start.x, y = touch.clientY - start.y, took = event.timeStamp - start.at;
        start = null;
        if (Math.abs(x) < DISTANCE || Math.abs(x) < 2 * Math.abs(y) || took > LONGEST) return;
        document.getElementById(x < 0 ? 'calendar-next' : 'calendar-previous')?.click();
    }, {passive: true});

    document.addEventListener('touchcancel', () => { start = null; }, {passive: true});

    document.addEventListener('click', event => {
        const body = phone.matches && event.target.closest?.('.cal-cell') && document.getElementById('calendar-body');
        if (!body) return;
        // The day is below the month; the server sends it a moment later
        const observer = new MutationObserver(() => {
            observer.disconnect();
            requestAnimationFrame(() => {
                const panel = body.querySelector('.cal-panel');
                if (panel && panel.getBoundingClientRect().top > window.innerHeight * 0.6) {
                    const calm = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
                    panel.scrollIntoView({behavior: calm ? 'auto' : 'smooth', block: 'start'});
                }
            });
        });
        observer.observe(body, {childList: true, subtree: true});
        setTimeout(() => observer.disconnect(), 5000);
    });
})();
