// Admin "Optional modules" panel: one toggle per switchable module (GET /api/v1/features,
// PUT /api/v1/admin/features). Modules forced off by MM_DISABLED_FEATURES show a disabled toggle.
window.loadAdminFeatures = async function() {
    const container = document.getElementById('admin-features-list');
    if (!container) return;
    await window.loadFeatures();
    const info = window.featureInfo;
    if (!info || !info.catalog) {
        container.innerHTML = '<p class="muted">Module settings are not available.</p>';
        return;
    }
    const forced = info.forced_off || [];
    container.innerHTML = Object.keys(info.catalog).map(key => {
        const meta = info.catalog[key];
        const isForced = forced.includes(key);
        // A dependency that is switched off is not worth mentioning: hide it from the hint.
        const deps = (meta.depends || []).filter(d => window.featureEnabled(d)).map(d => (info.catalog[d] || {}).label || d);
        const checked = info.features[key] !== false;
        return `
            <label class="feature-row" style="display: flex; gap: 0.75rem; align-items: flex-start; padding: 0.6rem 0; border-top: 1px solid var(--border-color); flex-wrap: wrap;">
                <input type="checkbox" data-feature-key="${escapeHtml(key)}" ${checked ? 'checked' : ''} ${isForced ? 'disabled' : ''}>
                <span style="flex: 1; min-width: 12rem;">
                    <strong>${escapeHtml(meta.label)}</strong>
                    <span class="muted" style="display: block; font-size: 0.85rem;">${escapeHtml(meta.description)}</span>
                    ${deps.length ? `<span class="muted" style="display: block; font-size: 0.8rem;">Works best with: ${escapeHtml(deps.join(', '))}. It keeps working without it.</span>` : ''}
                    ${isForced ? '<span class="muted" style="display: block; font-size: 0.8rem;">Forced off by the MM_DISABLED_FEATURES environment variable. Remove it there and restart to change this.</span>' : ''}
                </span>
            </label>`;
    }).join('');
    container.querySelectorAll('input[data-feature-key]').forEach(box => {
        box.addEventListener('change', () => window.setFeature(box.dataset.featureKey, box.checked, box));
    });
};

window.setFeature = async function(key, enabled, box) {
    try {
        const res = await fetch('/api/v1/admin/features', {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ features: { [key]: enabled } })
        });
        const data = await parseApiJson(res);
        if (!res.ok) throw new Error(data.detail || 'Could not update the module.');
        window.features = data.features;
        window.featureInfo = data;
        showToast(enabled ? 'Module turned on.' : 'Module turned off.');
        if (typeof updateUserUI === 'function') updateUserUI();
    } catch (err) {
        if (box) box.checked = !enabled;
        showToast(err.message);
    }
};
