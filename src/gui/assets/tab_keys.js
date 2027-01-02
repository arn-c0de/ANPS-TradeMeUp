/* The component library takes every tab out of the keyboard order, the selected one
   included: put them back, and let Space open a tab as Enter does. */
(function () {
    'use strict';
    const TABS = '.nav-tabs .nav-link[role="tab"]:not(.disabled)';

    function update() {
        document.querySelectorAll(TABS).forEach(function (tab) {
            // Only real changes: the observer below also sees the classes
            if (tab.tabIndex !== 0) { tab.tabIndex = 0; }
            const selected = String(tab.classList.contains('active'));
            if (tab.getAttribute('aria-selected') !== selected) { tab.setAttribute('aria-selected', selected); }
        });
    }

    let waiting = false;
    new MutationObserver(function () {
        if (waiting) { return; }
        waiting = true;
        requestAnimationFrame(function () { waiting = false; update(); });
    }).observe(document.documentElement, {
        childList: true, subtree: true, attributes: true, attributeFilter: ['class'],
    });

    document.addEventListener('keydown', function (event) {
        if (event.key !== ' ' || event.repeat || !event.target.matches(TABS)) { return; }
        event.preventDefault();  // Space would scroll the page
        event.target.click();
    });
})();
