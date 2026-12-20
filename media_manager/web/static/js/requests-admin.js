// Requests approval queue (needs MANAGE_REQUESTS or admin; the API enforces it too).
let requestsAdminBusy = false;

function requestsAdminDetails(d) {
    d = d || {};
    const parts = [];
    if (d.root_folder_path) parts.push(`Folder: ${escapeHtml(d.root_folder_path)}`);
    if (d.quality_profile_name || d.quality_profile_id != null) parts.push(`Profile: ${escapeHtml(String(d.quality_profile_name || d.quality_profile_id))}`);
    if (d.season_monitor) parts.push(`Seasons: ${escapeHtml(String(d.season_monitor))}`);
    if (d.search_now === false) parts.push('No immediate search');
    return parts.join(' · ');
}

function requestsAdminStatusBadge(status) {
    const label = { pending: 'Pending', approving: 'Approving', approved: 'Approved', declined: 'Declined', available: 'Available' }[status] || status;
    const cls = { pending: 'badge-status-pending', approved: 'badge-status-approved', approving: 'badge-status-approved', declined: 'badge-status-declined', available: 'badge-status-available' }[status] || 'badge-sd';
    return `<span class="badge ${cls}">${escapeHtml(label)}</span>`;
}

function requestsAdminError(res, data) {
    const detail = (data && data.detail) ? (typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail)) : '';
    if (res.status === 409) return detail || 'Someone else already decided this request.';
    if (res.status === 429) return detail || 'Quota reached. Try again later.';
    if (res.status === 502) return detail || 'Radarr/Sonarr did not accept the request. It stays pending.';
    return detail || `Request failed (${res.status}).`;
}

window.loadRequestsAdmin = async function() {
    const container = document.getElementById('requests-admin-list');
    if (!container) return;
    const select = document.getElementById('requests-admin-status');
    if (select && !select.dataset.bound) {
        select.dataset.bound = '1';
        select.addEventListener('change', () => window.loadRequestsAdmin());
    }
    const status = select ? select.value : 'pending';
    container.innerHTML = '<div class="loading-spinner">Loading requests...</div>';
    try {
        const res = await fetch('/api/v1/requests' + (status ? `?status=${encodeURIComponent(status)}` : ''));
        const data = await parseApiJson(res);
        if (!res.ok) throw new Error(data.detail || 'Failed to load requests.');
        renderRequestsAdmin(data.requests || [], container);
        if (status === 'pending') setRequestsBadge((data.requests || []).length);
    } catch (err) {
        container.innerHTML = `<p class="error-msg">${escapeHtml(err.message)}</p>`;
    }
};

function renderRequestsAdmin(rows, container) {
    if (!rows.length) {
        container.innerHTML = '<p class="muted mt-3">No requests here.</p>';
        return;
    }
    // Pending first, then newest first (the API already sorts by date).
    const order = { pending: 0, approving: 1 };
    rows = rows.slice().sort((a, b) => (order[a.status] ?? 2) - (order[b.status] ?? 2));
    container.innerHTML = rows.map(r => {
        const when = r.requested_at ? new Date(r.requested_at).toLocaleString() : '';
        const details = requestsAdminDetails(r.details);
        const open = r.status === 'pending' || r.status === 'approving';
        const decided = r.status === 'declined' && r.decline_reason ? `<div class="request-admin-meta">Reason: ${escapeHtml(r.decline_reason)}</div>` : '';
        return `
            <div class="request-admin-card" data-request-id="${Number(r.id)}">
                <div class="request-admin-main">
                    <div><b>${escapeHtml(r.title)}</b>${r.year ? ` (${escapeHtml(String(r.year))})` : ''}
                        <span class="badge badge-sd">${r.media_type === 'tv' ? 'TV' : 'Movie'}</span>
                        ${requestsAdminStatusBadge(r.status)}</div>
                    <div class="request-admin-meta">Requested by ${escapeHtml(r.username || 'unknown')} · ${escapeHtml(when)}</div>
                    ${details ? `<div class="request-admin-meta">${details}</div>` : ''}
                    ${decided}
                </div>
                ${open ? `<div class="request-admin-actions">
                    <button class="btn btn-primary" data-act="approve">Approve</button>
                    <button class="btn btn-danger" data-act="decline">Decline</button>
                </div>` : ''}
            </div>`;
    }).join('');
    container.querySelectorAll('.request-admin-card').forEach(card => {
        const id = card.dataset.requestId;
        const title = (rows.find(r => String(r.id) === id) || {}).title || 'this request';
        const approve = card.querySelector('[data-act="approve"]');
        const decline = card.querySelector('[data-act="decline"]');
        if (approve) approve.onclick = () => approveRequest(id, approve);
        if (decline) decline.onclick = () => openDeclineDialog(id, title);
    });
}

async function approveRequest(id, btn) {
    if (requestsAdminBusy) return;
    requestsAdminBusy = true;
    if (btn) { btn.disabled = true; btn.textContent = 'Approving...'; }
    try {
        const res = await fetch(`/api/v1/requests/${encodeURIComponent(id)}/approve`, { method: 'POST' });
        const data = await parseApiJson(res);
        if (!res.ok) throw new Error(requestsAdminError(res, data));
        showToast('Request approved and added.', 'success');
    } catch (err) {
        showToast(err.message, 'error');
    } finally {
        requestsAdminBusy = false;
        window.loadRequestsAdmin();
    }
}

function openDeclineDialog(id, title) {
    const old = document.getElementById('decline-request-modal');
    if (old) old.remove();
    const modal = document.createElement('div');
    modal.id = 'decline-request-modal';
    modal.className = 'shelf-dialog';
    modal.innerHTML = `
        <div class="section-card" style="width: 100%; max-width: 420px; padding: 1.5rem; border: 1px solid var(--border-color); text-align: left; box-shadow: none; box-sizing: border-box;">
            <h3 style="margin-top: 0;">Decline request</h3>
            <p class="muted">Decline <b>${escapeHtml(title)}</b>? The requester sees the reason.</p>
            <form id="decline-request-form">
                <label for="decline-reason" style="font-size: 0.78rem; font-weight: 600; display: block; margin-bottom: 4px;">Reason (optional)</label>
                <textarea id="decline-reason" maxlength="500" rows="3" class="form-control" style="width: 100%; box-sizing: border-box;"></textarea>
                <div style="display: flex; gap: 12px; justify-content: flex-end; margin-top: 1rem;">
                    <button type="button" id="decline-cancel" class="btn btn-secondary" style="min-height: 44px;">Cancel</button>
                    <button type="submit" class="btn btn-danger" style="min-height: 44px;">Decline</button>
                </div>
            </form>
        </div>`;
    document.body.appendChild(modal);
    modal.querySelector('#decline-reason').focus();
    modal.querySelector('#decline-cancel').onclick = () => modal.remove();
    modal.querySelector('#decline-request-form').onsubmit = async (e) => {
        e.preventDefault();
        const reason = modal.querySelector('#decline-reason').value.trim();
        try {
            const res = await fetch(`/api/v1/requests/${encodeURIComponent(id)}/decline`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ reason: reason || null }),
            });
            const data = await parseApiJson(res);
            if (!res.ok) throw new Error(requestsAdminError(res, data));
            showToast('Request declined.', 'success');
        } catch (err) {
            showToast(err.message, 'error');
        }
        modal.remove();
        window.loadRequestsAdmin();
    };
}

function setRequestsBadge(n) {
    ['requests-admin-badge', 'requests-admin-badge-more', 'requests-admin-badge-tab', 'requests-admin-badge-chip'].forEach(id => {
        const el = document.getElementById(id);
        if (!el) return;
        el.textContent = n > 99 ? '99+' : String(n);
        el.hidden = !n;
    });
}

// Pending-count badge on the nav link; only polls for users who may see the queue.
window.refreshRequestsBadge = async function() {
    if (!(window.hasPermission && window.hasPermission(4))) { setRequestsBadge(0); return; }
    try {
        const res = await fetch('/api/v1/requests?status=pending&limit=1000');
        if (!res.ok) return;
        const data = await parseApiJson(res);
        setRequestsBadge((data.requests || []).length);
    } catch (err) {
        // The badge is a hint; ignore transient failures.
    }
};

setInterval(() => { if (!document.hidden) window.refreshRequestsBadge(); }, 60000);
