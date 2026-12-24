// Admin User Management Panel JS
window.loadAdminUsers = async function() {
    const container = document.getElementById('admin-users-list');
    if (!container) return;

    // Adjust card visibilities based on role
    const isMainAdmin = window.currentUser && window.currentUser.role === 'admin';
    
    const integrationsCard = document.getElementById('admin-integrations-list') ? document.getElementById('admin-integrations-list').closest('.section-card') : null;
    const directoriesCard = document.getElementById('admin-directories-list') ? document.getElementById('admin-directories-list').closest('.section-card') : null;
    const createUserBtn = document.getElementById('create-user-modal-btn');

    if (integrationsCard) integrationsCard.style.display = isMainAdmin ? 'block' : 'none';
    if (directoriesCard) directoriesCard.style.display = isMainAdmin ? 'block' : 'none';
    if (createUserBtn) createUserBtn.style.display = isMainAdmin ? 'inline-block' : 'none';

    try {
        const res = await fetch('/api/v1/admin/users');
        if (!res.ok) throw new Error('Failed to load user information.');
        const data = await res.json();

        window.loadedUsers = data.users;
        renderAdminUsers(data.users, container);
        loadRequestPolicyPanel();
    } catch (err) {
        container.innerHTML = `<p class="error-msg">${escapeHtml(err.message)}</p>`;
    }
};

function formatLastLogin(u) {
    return u.last_login_at ? new Date(u.last_login_at).toLocaleString() : 'Never';
}

function mustResetBadge(u) {
    return u.must_change_password
        ? `<span class="badge" style="background: rgba(245, 158, 11, 0.15); color: #f59e0b; border: 1px solid #f59e0b;" title="User must set a new password on next login">⚠️ Reset Pending</span>`
        : '';
}

function renderAdminUsers(users, container) {
    if (!users || users.length === 0) {
        container.innerHTML = '<p class="muted">No user accounts found.</p>';
        return;
    }
    const search = users.length > 10
        ? `<label for="admin-users-search" class="muted" style="font-size: 0.78rem; display: block; margin-top: 0.75rem;">Search users</label>
           <input type="search" id="admin-users-search" class="form-control admin-users-search" placeholder="Name, username or email" autocomplete="off">`
        : '';
    container.innerHTML = `${search}<div id="admin-users-rows"></div>`;
    const rows = container.querySelector('#admin-users-rows');
    renderAdminUserRows(users, rows);
    const box = container.querySelector('#admin-users-search');
    if (box) {
        box.addEventListener('input', () => {
            const q = box.value.trim().toLowerCase();
            const hits = users.filter(u => !q || [u.username, u.first_name, u.last_name, u.email]
                .some(v => (v || '').toLowerCase().includes(q)));
            renderAdminUserRows(hits, rows);
        });
    }
}

function renderAdminUserRows(users, container) {
    if (!users.length) {
        container.innerHTML = '<p class="muted" style="margin-top: 1rem;">No users match that search.</p>';
        return;
    }
    const isCallerAdmin = window.currentUser && window.currentUser.role === 'admin';
    const nameOf = (u) => [u.first_name || '', u.last_name || ''].join(' ').trim();
    const idAttrs = (u) => `data-id="${escapeHtml(u.id)}" data-username="${escapeHtml(u.username)}"`;

    container.innerHTML = `
        <div class="responsive-table-wrapper admin-users-table-desktop">
            <table style="width: 100%; border-collapse: collapse; margin-top: 1rem;">
                <thead>
                    <tr style="border-bottom: 1px solid var(--border-color); text-align: left; font-size: 0.85rem;" class="muted">
                        <th style="padding: 0.5rem;">User</th>
                        <th style="padding: 0.5rem;">Role</th>
                        <th style="padding: 0.5rem;">Last seen</th>
                        <th style="padding: 0.5rem;">Actions</th>
                    </tr>
                </thead>
                <tbody>
                    ${users.map(u => `
                        <tr style="border-bottom: 1px solid var(--border-color); font-size: 0.9rem;">
                            <td style="padding: 0.5rem;"><b>${escapeHtml(u.username)}</b>
                                ${nameOf(u) ? `<span class="muted" style="font-size: 0.8rem;"> ${escapeHtml(nameOf(u))}</span>` : ''}</td>
                            <td style="padding: 0.5rem;"><span class="badge ${u.role === 'admin' ? 'badge-4k' : 'badge-sd'}">${escapeHtml(u.role)}</span></td>
                            <td style="padding: 0.5rem; font-size: 0.78rem; color: var(--text-secondary);">
                                ${formatLastLogin(u)}
                                ${mustResetBadge(u) ? `<div style="margin-top: 4px;">${mustResetBadge(u)}</div>` : ''}
                            </td>
                            <td style="padding: 0.5rem; display: flex; gap: 0.4rem; flex-wrap: wrap;">
                                <button class="btn btn-secondary btn-sm" data-id="${escapeHtml(u.id)}" onclick="editUser(this.dataset.id)">✏️ Edit</button>
                                ${isCallerAdmin && u.role !== 'admin' ? `<button class="btn btn-secondary btn-sm" data-id="${escapeHtml(u.id)}" onclick="toggleUserRole(this.dataset.id, 'admin')">Make Admin</button>` : ''}
                                ${isCallerAdmin ? `<button class="btn btn-secondary btn-sm" ${idAttrs(u)} onclick="adminResetPassword(this.dataset.id, this.dataset.username)">🔑 Reset Password</button>` : ''}
                                <button class="btn btn-danger-quiet btn-sm" ${idAttrs(u)} onclick="deleteUser(this.dataset.id, this.dataset.username)">🗑️ Delete</button>
                            </td>
                        </tr>
                    `).join('')}
                </tbody>
            </table>
        </div>

        <div class="admin-user-cards-mobile">
            ${users.map(u => `
                <div class="admin-user-card">
                    <div class="admin-user-card-header">
                        <span style="font-weight: 700; font-size: 1rem; color: var(--text-primary);">${escapeHtml(u.username)}</span>
                        <span class="badge ${u.role === 'admin' ? 'badge-4k' : 'badge-sd'}">${escapeHtml(u.role)}</span>
                    </div>
                    <div class="admin-user-card-body">
                        <div><b>Last seen:</b> ${formatLastLogin(u)}</div>
                        ${mustResetBadge(u) ? `<div>${mustResetBadge(u)}</div>` : ''}
                    </div>
                    <div class="admin-user-card-actions" style="display: flex; gap: 0.5rem; flex-wrap: wrap; margin-top: 0.5rem;">
                        <button class="btn btn-secondary btn-sm" data-id="${escapeHtml(u.id)}" onclick="editUser(this.dataset.id)" style="justify-content: center;">✏️ Edit</button>
                        <details class="user-overflow"><summary class="btn btn-secondary btn-sm touch-44" aria-label="More actions for ${escapeHtml(u.username)}">⋯</summary><div class="user-overflow-menu" role="menu">
                            ${isCallerAdmin && u.role !== 'admin' ? `<button type="button" role="menuitem" data-id="${escapeHtml(u.id)}" onclick="this.closest('details').open=false; toggleUserRole(this.dataset.id, 'admin')">Make Admin</button>` : ''}
                            ${isCallerAdmin ? `<button type="button" role="menuitem" ${idAttrs(u)} onclick="this.closest('details').open=false; adminResetPassword(this.dataset.id, this.dataset.username)">Reset Password</button>` : ''}
                            <button type="button" role="menuitem" class="user-overflow-danger" ${idAttrs(u)} onclick="this.closest('details').open=false; deleteUser(this.dataset.id, this.dataset.username)">Delete user…</button>
                        </div></details>
                    </div>
                </div>
            `).join('')}
        </div>
    `;
}

async function toggleUserRole(userId, newRole) {
    try {
        const res = await fetch(`/api/v1/admin/users/${userId}/role`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ role: newRole })
        });
        if (!res.ok) {
            const data = await res.json();
            throw new Error(data.detail || 'Failed to update role');
        }
        window.loadAdminUsers();
    } catch (err) {
        showToast(err.message);
    }
}

async function adminResetPassword(userId, username) {
    const modal = document.createElement('div');
    modal.id = 'admin-reset-pwd-modal';
    modal.className = 'shelf-dialog';
    
    modal.innerHTML = `
        <div class="section-card" style="width: 100%; max-width: 400px; padding: 2rem; border: 1px solid var(--border-color); text-align: left; box-shadow: none;">
            <h3 style="margin-top: 0; margin-bottom: 1.25rem; font-size: 1.3rem; display: flex; align-items: center; gap: 8px;">🔑 Reset User Password</h3>
            
            <form id="admin-reset-pwd-form">
                ${window.currentUser && window.currentUser.id === userId && window.currentUser.has_password !== false ? `<div style="margin-bottom: 1.25rem;">
                    <label for="arp-current-password" style="font-size: 0.78rem; font-weight: 600; color: var(--text-secondary); display: block; margin-bottom: 6px;">Current password</label>
                    <input type="password" id="arp-current-password" required autocomplete="current-password" class="search-input" style="width: 100%; padding: 8px 12px; font-size: 0.88rem; border: 1px solid var(--border-color); color: var(--text-primary);">
                </div>` : ''}
                <div style="margin-bottom: 1.25rem;">
                    <label style="font-size: 0.78rem; font-weight: 600; color: var(--text-secondary); display: block; margin-bottom: 6px;">New Password for <b>${escapeHtml(username)}</b></label>
                    <div style="position: relative; display: flex; align-items: center;">
                        <input type="password" id="arp-password" required minlength="10" class="search-input" placeholder="At least 10 characters" style="width: 100%; padding: 8px 12px; padding-right: 2.5rem; font-size: 0.88rem; border: 1px solid var(--border-color); color: var(--text-primary);">
                        <button type="button" aria-label="Show or hide password" onclick="window.togglePasswordVisibility('arp-password', this)" style="position: absolute; right: 8px; background: none; border: none; color: var(--text-secondary); cursor: pointer; padding: 4px; font-size: 1rem; line-height: 1; display: flex; align-items: center; outline: none;">👁️</button>
                    </div>
                </div>
                <div style="display: flex; gap: 12px; justify-content: flex-end;">
                    <button type="button" id="arp-close-btn" class="btn btn-secondary" style="padding: 8px 18px; font-size: 0.85rem;">Cancel</button>
                    <button type="submit" class="btn btn-primary" style="padding: 8px 22px; font-size: 0.85rem;">Reset Password</button>
                </div>
            </form>
        </div>
    `;

    document.body.appendChild(modal);

    modal.querySelector('#arp-close-btn').onclick = () => modal.remove();
    
    modal.querySelector('#admin-reset-pwd-form').onsubmit = async (e) => {
        e.preventDefault();
        const newPassword = modal.querySelector('#arp-password').value;
        if (!newPassword || !newPassword.trim()) return;

        try {
            const res = await fetch(`/api/v1/admin/users/${userId}/password`, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    new_password: newPassword.trim(),
                    current_password: modal.querySelector('#arp-current-password')?.value || null
                })
            });
            if (!res.ok) {
                const data = await res.json();
                throw new Error(data.detail || 'Failed to reset password');
            }
            showToast(`Password for user '${username}' reset successfully! They'll be required to set a new password on their next login.`);
            modal.remove();
            window.loadAdminUsers();
        } catch (err) {
            showToast(err.message);
        }
    };
}

// Interactive Modern Create User Modal
document.addEventListener('DOMContentLoaded', () => {
    const createBtn = document.getElementById('create-user-modal-btn');
    if (createBtn) {
        createBtn.addEventListener('click', () => {
            // Build the modal form element
            const modal = document.createElement('div');
            modal.id = 'create-user-modal';
            modal.className = 'shelf-dialog';
            
            modal.innerHTML = `
                <div class="section-card" style="width: 100%; max-width: 500px; padding: 2rem; border: 1px solid var(--border-color); text-align: left; box-shadow: none;">
                    <h3 style="margin-top: 0; margin-bottom: 1.25rem; font-size: 1.3rem; display: flex; align-items: center; gap: 8px;">👤 Add New User Account</h3>
                    
                    <form id="create-user-form">
                        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-bottom: 12px;">
                            <div>
                                <label for="cu-firstname" style="font-size: 0.78rem; font-weight: 600; color: var(--text-secondary); display: block; margin-bottom: 4px;">First Name *</label>
                                <input type="text" id="cu-firstname" required class="form-control" placeholder="e.g. John" style="width: 100%; padding: 8px 12px; font-size: 0.88rem; border: 1px solid var(--border-color); color: var(--text-primary);">
                            </div>
                            <div>
                                <label for="cu-lastname" style="font-size: 0.78rem; font-weight: 600; color: var(--text-secondary); display: block; margin-bottom: 4px;">Last Name *</label>
                                <input type="text" id="cu-lastname" required class="form-control" placeholder="e.g. Doe" style="width: 100%; padding: 8px 12px; font-size: 0.88rem; border: 1px solid var(--border-color); color: var(--text-primary);">
                            </div>
                        </div>

                        <div style="margin-bottom: 12px;">
                            <label style="font-size: 0.78rem; font-weight: 600; color: var(--text-secondary); display: block; margin-bottom: 4px;">Username *</label>
                            <input type="text" id="cu-username" required class="form-control" placeholder="e.g. jdoe" style="width: 100%; padding: 8px 12px; font-size: 0.88rem; border: 1px solid var(--border-color); color: var(--text-primary);">
                        </div>

                        <div style="margin-bottom: 12px;">
                            <label style="font-size: 0.78rem; font-weight: 600; color: var(--text-secondary); display: block; margin-bottom: 4px;">Password *</label>
                            <div style="position: relative; display: flex; align-items: center;">
                                <input type="password" id="cu-password" required minlength="10" class="form-control" placeholder="At least 10 characters" style="width: 100%; padding: 8px 12px; padding-right: 2.5rem; font-size: 0.88rem; border: 1px solid var(--border-color); color: var(--text-primary);">
                                <button type="button" aria-label="Show or hide password" onclick="window.togglePasswordVisibility('cu-password', this)" style="position: absolute; right: 8px; background: none; border: none; color: var(--text-secondary); cursor: pointer; padding: 4px; font-size: 1rem; line-height: 1; display: flex; align-items: center; outline: none;">👁️</button>
                            </div>
                        </div>

                        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-bottom: 12px;">
                            <div>
                                <label for="cu-email" style="font-size: 0.78rem; font-weight: 600; color: var(--text-secondary); display: block; margin-bottom: 4px;">Email</label>
                                <input type="email" id="cu-email" class="form-control" placeholder="jdoe@example.com" style="width: 100%; padding: 8px 12px; font-size: 0.88rem; border: 1px solid var(--border-color); color: var(--text-primary);">
                            </div>
                            <div>
                                <label for="cu-phone" style="font-size: 0.78rem; font-weight: 600; color: var(--text-secondary); display: block; margin-bottom: 4px;">Phone Number</label>
                                <input type="tel" id="cu-phone" class="form-control" placeholder="+15550199" style="width: 100%; padding: 8px 12px; font-size: 0.88rem; border: 1px solid var(--border-color); color: var(--text-primary);">
                            </div>
                        </div>

                        <p style="font-size: 0.72rem; color: var(--text-secondary); margin-top: -4px; margin-bottom: 12px;"><i>* Note: Either Email or Phone is required to allow notification routing.</i></p>

                        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-bottom: 16px;">
                            <div>
                                <label style="font-size: 0.78rem; font-weight: 600; color: var(--text-secondary); display: block; margin-bottom: 4px;">Role</label>
                                <select id="cu-role" class="form-control" style="width: 100%; padding: 8px 12px; font-size: 0.88rem; border: 1px solid var(--border-color); color: var(--text-primary);">
                                    <option value="user">User</option>
                                    <option value="admin">Admin</option>
                                </select>
                            </div>
                            <div>
                                <label for="cu-2fa" style="font-size: 0.78rem; font-weight: 600; color: var(--text-secondary); display: block; margin-bottom: 4px;">Two-Factor Verification</label>
                                <select id="cu-2fa" class="form-control" style="width: 100%; padding: 8px 12px; font-size: 0.88rem; border: 1px solid var(--border-color); color: var(--text-primary);">
                                    <option value="none">None</option>
                                    <option value="email">Email</option>
                                    <option value="phone">SMS / Phone</option>
                                </select>
                            </div>
                        </div>

                        <div style="display: flex; gap: 12px; justify-content: flex-end; margin-top: 1.5rem;">
                            <button type="button" id="cu-cancel-btn" class="btn btn-secondary" style="padding: 8px 18px; font-size: 0.85rem;">Cancel</button>
                            <button type="submit" class="btn btn-primary" style="padding: 8px 22px; font-size: 0.85rem;">Create Account</button>
                        </div>
                    </form>
                </div>
            `;

            document.body.appendChild(modal);

            modal.querySelector('#cu-cancel-btn').onclick = () => modal.remove();
            
            modal.querySelector('#create-user-form').onsubmit = async (e) => {
                e.preventDefault();
                
                const payload = {
                    username: modal.querySelector('#cu-username').value.trim(),
                    password: modal.querySelector('#cu-password').value,
                    first_name: modal.querySelector('#cu-firstname').value.trim(),
                    last_name: modal.querySelector('#cu-lastname').value.trim(),
                    email: modal.querySelector('#cu-email').value.trim() || null,
                    phone: modal.querySelector('#cu-phone').value.trim() || null,
                    role: modal.querySelector('#cu-role').value,
                    two_factor_method: modal.querySelector('#cu-2fa').value
                };

                try {
                    const res = await fetch('/api/v1/admin/users', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify(payload)
                    });
                    
                    if (!res.ok) {
                        const data = await res.json();
                        throw new Error(data.detail || 'Failed to create user');
                    }
                    
                    showToast(`User '${payload.username}' created successfully! They'll be required to set a new password on their first login. Hardware Passkey credential setup can be finalized on their first login profile screen.`);
                    modal.remove();
                    window.loadAdminUsers();
                } catch (err) {
                    showToast(`Error creating user: ${err.message}`);
                }
            };
        });
    }
});

// ---- Permissions (the backend stays the authority; these mirror its rules to disable controls) ----
function permEditDisabledReason(u) {
    const me = window.currentUser || {};
    if (u.id === me.id) return 'You cannot change your own permissions.';
    if (u.role === 'admin' && me.role !== 'admin') return 'Only an admin can change an admin account.';
    if (!window.hasPermission(32)) return 'You need the Manage users permission.';
    return '';
}

function permEditDisabled(u) {
    return !!permEditDisabledReason(u);
}

// Preset that exactly matches the user's bits, else 'custom'.
function permissionPresetFor(u) {
    if (u.role === 'admin') return 'admin';
    const bits = (u.permissions | 0) & ~64;
    const hit = Object.keys(window.PERMISSION_PRESETS).find(n => n !== 'admin' && window.permissionPresetBits(n) === bits);
    return hit || 'custom';
}

// Bits to submit for the permissions call. ADMIN is only ever sent when Account type is Admin.
function submittedPermissionBits(role, presetName, checkedBits) {
    let bits = presetName !== 'custom' ? window.permissionPresetBits(presetName) : checkedBits;
    if (role !== 'admin') bits &= ~64;
    return bits;
}

function permissionPresetOptions(u) {
    const me = window.currentUser || {};
    const meAdmin = me.role === 'admin';
    // Same rule the server enforces: a non-admin may only flip bits they hold, never ADMIN or MANAGE_USERS.
    const grantable = meAdmin ? 127 : ((me.permissions | 0) & ~(32 | 64));
    const cur = permissionPresetFor(u);
    const have = u.role === 'admin' ? 127 : (u.permissions | 0);
    const opts = Object.keys(window.PERMISSION_PRESETS).map(name => {
        const changed = (window.permissionPresetBits(name) ^ have) & 127;
        const disabled = name !== cur && (changed & ~grantable) !== 0;
        return `<option value="${name}" ${cur === name ? 'selected' : ''} ${disabled ? 'disabled' : ''}>${escapeHtml(window.PERMISSION_PRESET_LABELS[name])}</option>`;
    });
    opts.push(`<option value="custom" ${cur === 'custom' ? 'selected' : ''}>Custom</option>`);
    return opts.join('');
}

function permissionCheckboxes(u) {
    const me = window.currentUser || {};
    const meAdmin = me.role === 'admin';
    const bits = u.permissions | 0;
    const locked = permEditDisabled(u) || u.role === 'admin';
    return window.PERMISSION_DEFS.map(def => {
        const held = meAdmin || ((me.permissions | 0) & def.bit);
        const disabled = locked || (def.adminOnly && !meAdmin) || !held;
        const checked = u.role === 'admin' || (bits & def.bit);
        return `<label class="${disabled ? 'perm-disabled' : ''}"><input type="checkbox" data-bit="${def.bit}" ${checked ? 'checked' : ''} ${disabled ? 'disabled' : ''}> ${escapeHtml(def.label)}</label>`;
    }).join('');
}

// ---- New-user defaults and quotas (GET: manage users; PUT: admin only) ----
async function loadRequestPolicyPanel() {
    const panel = document.getElementById('request-policy-panel');
    const card = document.getElementById('request-policy-card');
    if (!panel) return;
    if (card) card.style.display = window.hasPermission(32) ? '' : 'none';
    if (!window.hasPermission(32)) return;
    const isAdmin = window.currentUser && window.currentUser.role === 'admin';
    try {
        const res = await fetch('/api/v1/admin/users/request-policy');
        const pol = await parseApiJson(res);
        if (!res.ok) throw new Error(pol.detail || 'Failed to load request policy.');
        const boxes = window.PERMISSION_DEFS.filter(d => d.bit !== 64).map(def => {
            const checked = (pol.default_permissions | 0) & def.bit;
            return `<label class="${isAdmin ? '' : 'perm-disabled'}"><input type="checkbox" data-bit="${def.bit}" ${checked ? 'checked' : ''} ${isAdmin ? '' : 'disabled'}> ${escapeHtml(def.label)}</label>`;
        }).join('');
        const num = (id, label, val) => `<label style="font-size: 0.78rem;">${label}<input type="number" min="0" id="${id}" value="${Number(val) || 0}" ${isAdmin ? '' : 'disabled'}></label>`;
        panel.innerHTML = `
            <p class="muted" style="font-size: 0.8rem;">Applies to accounts created from now on. Existing users keep their permissions.</p>
            <div class="perm-grid">${boxes}</div>
            <div class="quota-grid">
                ${num('rp-quota-movie', 'Movie requests per window (0 = unlimited)', pol.quota_movie_limit)}
                ${num('rp-quota-tv', 'TV requests per window (0 = unlimited)', pol.quota_tv_limit)}
                ${num('rp-quota-days', 'Window in days (0 = all time)', pol.quota_days)}
            </div>
            ${isAdmin ? '<button type="button" class="btn btn-primary mt-3" id="rp-save" style="min-height: 44px;">Save defaults</button>' : '<p class="muted">Only an admin can change these.</p>'}`;
        const save = document.getElementById('rp-save');
        if (save) save.onclick = async () => {
            let bits = 0;
            panel.querySelectorAll('input[data-bit]').forEach(cb => { if (cb.checked) bits |= parseInt(cb.dataset.bit, 10); });
            const val = (id) => Math.max(0, parseInt(document.getElementById(id).value, 10) || 0);
            try {
                const r = await fetch('/api/v1/admin/users/request-policy', {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ default_permissions: bits, quota_movie_limit: val('rp-quota-movie'), quota_tv_limit: val('rp-quota-tv'), quota_days: val('rp-quota-days') })
                });
                const d = await parseApiJson(r);
                if (!r.ok) throw new Error(d.detail || 'Failed to save defaults');
                showToast('New-user defaults saved.', 'success');
            } catch (err) {
                showToast(err.message, 'error');
            }
        };
    } catch (err) {
        panel.innerHTML = `<p class="error-msg">${escapeHtml(err.message)}</p>`;
    }
}

window.editUser = function(userId) {
    if (!window.loadedUsers) return;
    const u = window.loadedUsers.find(user => user.id === userId);
    if (!u) return;

    const modal = document.createElement('div');
    modal.id = 'edit-user-modal';
    modal.className = 'shelf-dialog';

    const isAdmin = window.currentUser && window.currentUser.role === 'admin';
    const roleSelectHTML = isAdmin ? `
        <div style="margin-bottom: 16px;">
            <label for="eu-role" style="font-size: 0.78rem; font-weight: 600; color: var(--text-secondary); display: block; margin-bottom: 4px;">Account type</label>
            <select id="eu-role" class="form-control" style="width: 100%; padding: 8px 12px; font-size: 0.88rem; border: 1px solid var(--border-color); color: var(--text-primary); outline: none;">
                <option value="user" ${u.role === 'user' ? 'selected' : ''}>User</option>
                <option value="admin" ${u.role === 'admin' ? 'selected' : ''}>Admin</option>
            </select>
        </div>
    ` : '';

    modal.innerHTML = `
        <div class="section-card edit-user-card" style="width: 100%; max-width: 500px; border: 1px solid var(--border-color); text-align: left; box-shadow: none;">
            <h3 style="margin-top: 0; margin-bottom: 1.25rem; font-size: 1.3rem; display: flex; align-items: center; gap: 8px;">✏️ Edit User Information</h3>
            
            <form id="edit-user-form">
                <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-bottom: 12px;">
                    <div>
                        <label for="eu-firstname" style="font-size: 0.78rem; font-weight: 600; color: var(--text-secondary); display: block; margin-bottom: 4px;">First Name *</label>
                        <input type="text" id="eu-firstname" required value="${escapeHtml(u.first_name || '')}" class="form-control" placeholder="e.g. John" style="width: 100%; padding: 8px 12px; font-size: 0.88rem; border: 1px solid var(--border-color); color: var(--text-primary); outline: none;">
                    </div>
                    <div>
                        <label for="eu-lastname" style="font-size: 0.78rem; font-weight: 600; color: var(--text-secondary); display: block; margin-bottom: 4px;">Last Name *</label>
                        <input type="text" id="eu-lastname" required value="${escapeHtml(u.last_name || '')}" class="form-control" placeholder="e.g. Doe" style="width: 100%; padding: 8px 12px; font-size: 0.88rem; border: 1px solid var(--border-color); color: var(--text-primary); outline: none;">
                    </div>
                </div>

                <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-bottom: 12px;">
                    <div>
                        <label for="eu-email" style="font-size: 0.78rem; font-weight: 600; color: var(--text-secondary); display: block; margin-bottom: 4px;">Email</label>
                        <input type="email" id="eu-email" value="${escapeHtml(u.email || '')}" class="form-control" placeholder="jdoe@example.com" style="width: 100%; padding: 8px 12px; font-size: 0.88rem; border: 1px solid var(--border-color); color: var(--text-primary); outline: none;">
                    </div>
                    <div>
                        <label for="eu-phone" style="font-size: 0.78rem; font-weight: 600; color: var(--text-secondary); display: block; margin-bottom: 4px;">Phone Number</label>
                        <input type="tel" id="eu-phone" value="${escapeHtml(u.phone || '')}" class="form-control" placeholder="+15550199" style="width: 100%; padding: 8px 12px; font-size: 0.88rem; border: 1px solid var(--border-color); color: var(--text-primary); outline: none;">
                    </div>
                </div>

                <p style="font-size: 0.72rem; color: var(--text-secondary); margin-top: -4px; margin-bottom: 12px;"><i>* Note: Either Email or Phone is required to allow notification routing.</i></p>

                <div style="margin-bottom: 16px;">
                    <label for="eu-2fa" style="font-size: 0.78rem; font-weight: 600; color: var(--text-secondary); display: block; margin-bottom: 4px;">Two-Factor Verification</label>
                    <select id="eu-2fa" class="form-control" style="width: 100%; padding: 8px 12px; font-size: 0.88rem; border: 1px solid var(--border-color); color: var(--text-primary); outline: none;">
                        <option value="none" ${u.two_factor_method === 'none' ? 'selected' : ''}>None</option>
                        <option value="email" ${u.two_factor_method === 'email' ? 'selected' : ''}>Email</option>
                        <option value="phone" ${u.two_factor_method === 'phone' ? 'selected' : ''}>SMS / Phone</option>
                    </select>
                </div>

                ${isAdmin && u.totp_enabled ? `<div style="margin-bottom: 16px;">
                    <span style="font-size: 0.78rem; font-weight: 600; color: var(--text-secondary); display: block; margin-bottom: 4px;">Authenticator app</span>
                    <button type="button" id="eu-reset-totp" class="btn btn-secondary" style="padding: 8px 18px; font-size: 0.85rem;">Reset authenticator app</button>
                    <p class="muted" style="font-size: 0.72rem; margin: 6px 0 0;">Removes their app and recovery codes (for a lost phone). Logged.</p>
                </div>` : ''}

                ${window.currentUser && window.currentUser.id === userId && window.currentUser.has_password !== false ? `<div style="margin-bottom: 16px;">
                    <label for="eu-current-password" style="font-size: 0.78rem; font-weight: 600; color: var(--text-secondary); display: block; margin-bottom: 4px;">Current password</label>
                    <input type="password" id="eu-current-password" class="form-control" autocomplete="current-password" style="width: 100%; padding: 8px 12px; font-size: 0.88rem; border: 1px solid var(--border-color); color: var(--text-primary);">
                    <p class="muted" style="font-size: 0.72rem; margin: 6px 0 0;">Needed only to change your email, phone or two-factor method.</p>
                </div>` : ''}

                ${roleSelectHTML}

                <fieldset id="eu-perms" style="border: 1px solid var(--border-color); border-radius: 6px; margin: 0 0 16px; padding: 8px 12px;">
                    <legend style="font-size: 0.78rem; font-weight: 600; color: var(--text-secondary);">Permissions</legend>
                    <label for="eu-preset" style="font-size: 0.78rem; font-weight: 600; color: var(--text-secondary); display: block; margin-bottom: 4px;">Role</label>
                    <select id="eu-preset" class="form-control" style="width: 100%; padding: 8px 12px; font-size: 0.88rem; border: 1px solid var(--border-color); color: var(--text-primary);" ${permEditDisabled(u) || u.role === 'admin' ? 'disabled' : ''}>${permissionPresetOptions(u)}</select>
                    <div class="perm-grid" id="eu-custom-perms" style="margin-top: 8px;" ${permissionPresetFor(u) === 'custom' ? '' : 'hidden'}>${permissionCheckboxes(u)}</div>
                    <div class="quota-grid">
                        <label for="eu-quota-movie" style="font-size: 0.78rem;">Movie quota override<input type="number" min="0" id="eu-quota-movie" aria-label="Movie quota override" placeholder="Global default" value="${u.quota_movie == null ? '' : Number(u.quota_movie)}" ${permEditDisabled(u) ? 'disabled' : ''}></label>
                        <label for="eu-quota-tv" style="font-size: 0.78rem;">TV quota override<input type="number" min="0" id="eu-quota-tv" aria-label="TV quota override" placeholder="Global default" value="${u.quota_tv == null ? '' : Number(u.quota_tv)}" ${permEditDisabled(u) ? 'disabled' : ''}></label>
                    </div>
                    <p class="muted" style="font-size: 0.72rem; margin: 6px 0 0;">Quota: blank uses the global limit, 0 is unlimited. ${permEditDisabled(u) ? escapeHtml(permEditDisabledReason(u)) : ''}</p>
                </fieldset>

                <div class="modal-footer-sticky">
                    <button type="button" id="eu-cancel-btn" class="btn btn-secondary" style="padding: 8px 18px; font-size: 0.85rem;">Cancel</button>
                    <button type="submit" class="btn btn-primary" style="padding: 8px 22px; font-size: 0.85rem;">Save Changes</button>
                </div>
            </form>
        </div>
    `;

    document.body.appendChild(modal);

    modal.querySelector('#eu-cancel-btn').onclick = () => modal.remove();

    const presetSel = modal.querySelector('#eu-preset');
    const customBox = modal.querySelector('#eu-custom-perms');
    const roleSel = modal.querySelector('#eu-role');
    presetSel.onchange = () => {
        const v = presetSel.value;
        customBox.hidden = v !== 'custom';
        if (v !== 'custom') {
            const bits = window.permissionPresetBits(v);
            customBox.querySelectorAll('input[data-bit]').forEach(cb => { cb.checked = !!(bits & parseInt(cb.dataset.bit, 10)); });
            if (roleSel) roleSel.value = v === 'admin' ? 'admin' : 'user';
        }
    };

    if (roleSel) {
        roleSel.onchange = () => {
            if (roleSel.value === 'admin') {
                if (presetSel.value !== 'admin') { presetSel.value = 'admin'; presetSel.onchange(); }
            } else if (presetSel.value === 'admin') {
                // Account type back to User: drop the admin preset to the next one down (no ADMIN bit).
                presetSel.value = 'moderator';
                presetSel.onchange();
                roleSel.value = 'user';
            }
        };
    }

    const resetTotpBtn = modal.querySelector('#eu-reset-totp');
    if (resetTotpBtn) {
        resetTotpBtn.onclick = async () => {
            if (!confirm(`Remove the authenticator app for ${u.username}? They will sign in without it until they set it up again.`)) return;
            try {
                const res = await fetch(`/api/v1/admin/users/${userId}/totp/reset`, { method: 'POST' });
                const data = await parseApiJson(res);
                if (!res.ok) throw new Error(data.detail || 'Could not reset the authenticator app');
                resetTotpBtn.disabled = true;
                showToast('Authenticator app removed.');
            } catch (err) {
                showToast(err.message);
            }
        };
    }

    modal.querySelector('#edit-user-form').onsubmit = async (e) => {
        e.preventDefault();

        const payload = {
            first_name: modal.querySelector('#eu-firstname').value.trim(),
            last_name: modal.querySelector('#eu-lastname').value.trim(),
            email: modal.querySelector('#eu-email').value.trim() || null,
            phone: modal.querySelector('#eu-phone').value.trim() || null,
            two_factor_method: modal.querySelector('#eu-2fa').value
        };
        const currentPasswordInput = modal.querySelector('#eu-current-password');
        if (currentPasswordInput && currentPasswordInput.value) {
            payload.current_password = currentPasswordInput.value;
        }

        if (isAdmin) {
            payload.role = modal.querySelector('#eu-role').value;
        }

        try {
            const res = await fetch(`/api/v1/admin/users/${userId}`, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });

            if (!res.ok) {
                const data = await res.json();
                throw new Error(data.detail || 'Failed to update user information');
            }
            if (!permEditDisabled(u)) {
                const quota = (id) => { const v = modal.querySelector(id).value.trim(); return v === '' ? null : parseInt(v, 10); };
                const permBody = { quota_movie: quota('#eu-quota-movie'), quota_tv: quota('#eu-quota-tv') };
                if (u.role !== 'admin' && payload.role !== 'admin') {
                    let bits = 0;
                    modal.querySelectorAll('#eu-perms input[data-bit]').forEach(cb => { if (cb.checked) bits |= parseInt(cb.dataset.bit, 10); });
                    permBody.permissions = submittedPermissionBits(payload.role, presetSel.value, bits);
                    permBody.role = payload.role;
                }
                const pres = await fetch(`/api/v1/admin/users/${userId}/permissions`, {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(permBody)
                });
                if (!pres.ok) {
                    const pdata = await parseApiJson(pres);
                    throw new Error(pdata.detail || 'Failed to update permissions');
                }
            }

            showToast('User information updated successfully.');
            modal.remove();
            window.loadAdminUsers();
        } catch (err) {
            showToast(`Error editing user: ${err.message}`);
        }
    };
};

window.deleteUser = function(userId, username) {
    const modal = document.createElement('div');
    modal.id = 'delete-user-modal';
    modal.className = 'shelf-dialog';

    modal.innerHTML = `
        <div class="section-card" style="width: 100%; max-width: 450px; padding: 2rem; border: 1px solid var(--border-color); text-align: left; box-shadow: none;">
            <h3 style="margin-top: 0; margin-bottom: 0.75rem; font-size: 1.3rem; display: flex; align-items: center; gap: 8px; color: #ef4444;">⚠️ Delete User Account</h3>
            <p style="font-size: 0.88rem; color: var(--text-secondary); margin-bottom: 1.25rem;">
                Are you absolutely sure you want to delete the account <b>${escapeHtml(username)}</b>?
                This action is permanent and cannot be undone. All settings and credentials for this user will be removed.
            </p>
            
            <div style="margin-bottom: 1.25rem;">
                <label style="font-size: 0.78rem; font-weight: 600; color: var(--text-secondary); display: block; margin-bottom: 6px;">
                    Please type <b>${escapeHtml(username)}</b> or the user's ID below to confirm:
                </label>
                <input type="text" id="du-confirm-input" class="search-input" placeholder="Type username or ID" style="width: 100%; padding: 8px 12px; font-size: 0.88rem; border: 1px solid var(--border-color); color: var(--text-primary); outline: none;">
            </div>

            <div style="display: flex; gap: 12px; justify-content: flex-end;">
                <button type="button" id="du-cancel-btn" class="btn btn-secondary" style="padding: 8px 18px; font-size: 0.85rem;">Cancel</button>
                <button type="button" id="du-confirm-btn" class="btn btn-danger" disabled style="padding: 8px 22px; font-size: 0.85rem; opacity: 0.5; cursor: not-allowed;">Confirm Delete</button>
            </div>
        </div>
    `;

    document.body.appendChild(modal);

    const confirmInput = modal.querySelector('#du-confirm-input');
    const confirmBtn = modal.querySelector('#du-confirm-btn');
    const cancelBtn = modal.querySelector('#du-cancel-btn');

    confirmInput.oninput = () => {
        const val = confirmInput.value.trim();
        if (val === username || val === userId) {
            confirmBtn.disabled = false;
            confirmBtn.style.opacity = '1';
            confirmBtn.style.cursor = 'pointer';
        } else {
            confirmBtn.disabled = true;
            confirmBtn.style.opacity = '0.5';
            confirmBtn.style.cursor = 'not-allowed';
        }
    };

    cancelBtn.onclick = () => modal.remove();

    confirmBtn.onclick = async () => {
        try {
            const res = await fetch(`/api/v1/admin/users/${userId}`, {
                method: 'DELETE'
            });

            if (!res.ok) {
                const data = await res.json();
                throw new Error(data.detail || 'Failed to delete user');
            }

            showToast(`User '${username}' has been successfully deleted.`);
            modal.remove();

            // If the deleted user is the currently logged in user, logout and refresh
            if (window.currentUser && window.currentUser.id === userId) {
                await fetch('/api/v1/auth/logout', { method: 'POST' });
                window.location.reload();
            } else {
                window.loadAdminUsers();
            }
        } catch (err) {
            showToast(`Error deleting user: ${err.message}`);
        }
    };
};


// Close any open card overflow menu when tapping elsewhere.
document.addEventListener('click', (e) => {
    document.querySelectorAll('details.user-overflow[open]').forEach(d => {
        if (!d.contains(e.target)) d.open = false;
    });
});
