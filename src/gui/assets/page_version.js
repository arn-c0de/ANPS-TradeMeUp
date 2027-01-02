/**
 * Shows a bar with a reload button once the server runs other code than this page.
 * Counterpart: src/gui/utils/page_version.py
 */
(function() {
    const meta = document.querySelector('meta[name="app-version"]');
    if (!meta) return;

    function showBar() {
        if (document.getElementById('outdated-page')) return;
        const bar = document.createElement('div');
        bar.id = 'outdated-page';
        bar.setAttribute('role', 'alert');
        bar.append('The dashboard was updated. Buttons may not work until you reload this page.');
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'btn btn-primary btn-sm';
        button.textContent = 'Reload';
        button.addEventListener('click', () => window.location.reload());
        bar.append(button);
        document.body.append(bar);
    }

    const originalFetch = window.fetch;
    window.fetch = async function(...args) {
        const response = await originalFetch.apply(this, args);
        // Absent on responses of other servers
        const version = response.headers.get('X-App-Version');
        if (version && version !== meta.content) showBar();
        return response;
    };
})();
