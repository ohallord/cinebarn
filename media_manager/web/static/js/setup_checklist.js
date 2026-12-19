// First-run checklist (admins only): shows what is still to set up and links to the page that does it.
// Data comes from GET /api/v1/admin/setup-status, which reads local tables only.
(function () {
    const DISMISS_KEY = 'mm_setup_card_dismissed';
    let cached = null;

    // The dismissal stores the keys that were done at that moment; the card returns if any of them is no longer done.
    function doneKeys(s) {
        return items(s).filter(r => r.done).map(r => r.key);
    }

    function isDismissedFor(s) {
        let raw = null;
        try { raw = localStorage.getItem(DISMISS_KEY); } catch (e) { return false; }
        if (!raw) return false;
        let saved = [];
        try {
            const parsed = JSON.parse(raw);
            if (Array.isArray(parsed)) saved = parsed;
        } catch (e) { /* legacy value "1": nothing recorded */ }
        if (!s) return true;
        const now = doneKeys(s);
        return saved.every(k => now.includes(k));
    }

    window.isSetupCardDismissed = function () {
        return isDismissedFor(cached);
    };

    // Cached admin-only status; null for non-admins or when the request fails.
    window.getSetupStatus = async function (force) {
        if (!window.isAdminUser || !window.isAdminUser()) return null;
        if (cached && !force) return cached;
        try {
            const res = await fetch('/api/v1/admin/setup-status');
            if (!res.ok) return null;
            cached = await parseApiJson(res);
            window.setupStatus = cached;
            return cached;
        } catch (e) {
            return null;
        }
    };

    function items(s) {
        return [
            { key: 'radarr', label: 'Connect Radarr', done: !!s.radarr, href: '#admin', open: 'radarr', cta: 'Connect Radarr' },
            { key: 'sonarr', label: 'Connect Sonarr', done: !!s.sonarr, href: '#admin', open: 'sonarr', cta: 'Connect Sonarr' },
            { key: 'paths', label: 'Add a library path', done: s.library_paths > 0, href: '#paths', cta: 'Open Paths' },
            { key: 'users', label: 'Create a user', done: s.users > 1, href: '#users', cta: 'Open Users' },
            { key: 'policy', label: 'Set request policy', done: !!s.request_policy, href: '#users', cta: 'Open Users' },
        ];
    }

    window.openSetupItem = function (href, open) {
        if (open) {
            try { sessionStorage.setItem('mm_open_integration', open); } catch (e) { /* ignore */ }
        }
        if (location.hash === href && open && window.toggleIntegration) window.toggleIntegration(open);
        location.hash = href;
    };

    window.dismissSetupCard = function () {
        try { localStorage.setItem(DISMISS_KEY, JSON.stringify(cached ? doneKeys(cached) : [])); } catch (e) { /* ignore */ }
        document.querySelectorAll('.setup-checklist-host').forEach(el => { el.innerHTML = ''; });
    };

    window.renderFirstRunChecklist = async function (hostId) {
        const host = document.getElementById(hostId);
        if (!host) return;
        host.classList.add('setup-checklist-host');
        host.innerHTML = '';
        const s = await window.getSetupStatus(true);
        if (!s) return;
        if (isDismissedFor(s)) return;
        const rows = items(s);
        if (rows.every(r => r.done)) {
            host.innerHTML = `<div class="section-card mb-3 setup-checklist" style="display:flex;justify-content:space-between;align-items:center;gap:0.75rem;padding:0.75rem 1.25rem;">
                <span>&#10003; Setup complete</span>
                <button type="button" class="btn btn-secondary btn-sm touch-44" onclick="dismissSetupCard()">Dismiss</button>
            </div>`;
            return;
        }
        host.innerHTML = `<div class="section-card mb-3 setup-checklist" style="padding:1rem 1.25rem;">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:0.75rem;margin-bottom:0.5rem;">
                <h3 style="margin:0;">Get started</h3>
                <button type="button" class="btn btn-secondary btn-sm touch-44" onclick="dismissSetupCard()">Dismiss</button>
            </div>
            <ul style="list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:0.5rem;">
                ${rows.map(r => `<li style="display:flex;justify-content:space-between;align-items:center;gap:0.75rem;flex-wrap:wrap;">
                    <span>${r.done ? '&#10003;' : '&#9675;'} ${escapeHtml(r.label)}</span>
                    ${r.done ? '<span class="muted" style="font-size:0.8rem;">Done</span>'
                             : `<button type="button" class="btn btn-primary btn-sm touch-44" onclick="openSetupItem('${r.href}', '${r.open || ''}')">${escapeHtml(r.cta)}</button>`}
                </li>`).join('')}
            </ul>
        </div>`;
    };
})();
