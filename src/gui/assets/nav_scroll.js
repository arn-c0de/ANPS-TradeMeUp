/* On phones the tabs are a scrolling row: keep the active one in view. */
document.addEventListener('DOMContentLoaded', () => {
    let shown = null;
    const reveal = () => {
        const nav = document.getElementById('tabs');
        const active = nav && nav.querySelector('.nav-link.active');
        if (!active || active === shown) return;
        shown = active;
        if (nav.scrollWidth <= nav.clientWidth) return;
        const row = nav.getBoundingClientRect(), tab = active.getBoundingClientRect();
        nav.scrollLeft += tab.left + tab.width / 2 - row.left - row.width / 2;
    };
    /* The links are replaced when Dash renders the page, so the document is watched until they exist */
    const waiting = new MutationObserver(() => {
        const nav = document.getElementById('tabs');
        if (!nav) return;
        waiting.disconnect();
        new MutationObserver(reveal).observe(nav, { subtree: true, childList: true, attributeFilter: ['class'] });
        reveal();
    });
    waiting.observe(document.body, { childList: true, subtree: true });
});
