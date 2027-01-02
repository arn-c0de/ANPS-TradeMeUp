// Loads more of an entity ranking on the Statistics tab once it is scrolled to its end
(function() {
    const LISTS = { 'top-positive-entities': 'positive', 'top-negative-entities': 'negative' };
    const loads = {};
    const waiting = {};

    document.addEventListener('scroll', event => {
        const list = event.target;
        const direction = LISTS[list.id];
        // The sentinel is only there while more entities are left
        if (!direction || !document.getElementById(`${direction}-entities-scroll-sentinel`)) return;
        if (list.scrollTop + list.clientHeight < list.scrollHeight - 100) return;
        const rows = list.querySelectorAll('.rank-item').length;
        const asked = waiting[direction];
        if (asked && asked.rows === rows && Date.now() - asked.at < 3000) return; // the answer is on its way
        waiting[direction] = { rows, at: Date.now() };
        loads[direction] = (loads[direction] || 0) + 1;
        window.dash_clientside.set_props(`${direction}-entities-scroll-trigger`, { value: String(loads[direction]) });
    }, { capture: true, passive: true });
})();
