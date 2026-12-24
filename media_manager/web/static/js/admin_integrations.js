// Admin Integrations Setup JS (Radarr, Sonarr, SABnzbd with Test Connection)
window.loadAdminIntegrations = async function() {
    const container = document.getElementById('admin-integrations-list');
    if (!container) return;

    try {
        const res = await fetch('/api/v1/integrations/config');
        if (res.status === 401 || res.status === 403) {
            container.innerHTML = `
                <div style="background-color: var(--bg-primary); padding: 1.5rem; border-radius: var(--radius-md); text-align: center;">
                    <h4>🔒 Admin Authentication Required</h4>
                    <p class="muted" style="margin: 0.5rem 0;">Please log in with an Admin account to manage service integrations and API keys.</p>
                    <button class="btn btn-primary btn-sm" onclick="window.openAuthModal()">Sign In as Admin</button>
                </div>
            `;
            return;
        }
        if (!res.ok) throw new Error('Failed to load integration configurations.');
        const data = await res.json();

        renderAdminIntegrations(data.configs, container);
        window.loadAdminPlaybackSources();
        let openName = null;
        try { openName = sessionStorage.getItem('mm_open_integration'); sessionStorage.removeItem('mm_open_integration'); } catch (e) { /* ignore */ }
        if (openName && document.getElementById('integration-form-' + openName)) window.toggleIntegration(openName);
        if (typeof window.refreshWatcherHeartbeat === 'function') window.refreshWatcherHeartbeat();
    } catch (err) {
        container.innerHTML = `<p class="error-msg">${escapeHtml(err.message)}</p>`;
    }
};

// Raw status enums become plain words; the enum itself is never shown.
const STATUS_LABELS = {
    NOT_CONFIGURED: 'Not connected',
    UNKNOWN: 'Not checked yet',
    HEALTHY: 'Connected',
    UNREACHABLE: "Can't reach it",
    ERROR: 'Error',
};
function statusLabel(status) {
    return STATUS_LABELS[status] || String(status || '').replace(/_/g, ' ').toLowerCase();
}

// Turn a raw OS error from the directory check into a sentence for people.
function friendlyDirError(raw) {
    const text = String(raw || '');
    if (/Errno 2|No such file/i.test(text)) return "This folder doesn't exist on the server";
    if (/Errno 13|Permission denied/i.test(text)) return "The server isn't allowed to read this folder";
    if (/Errno 20|Not a directory/i.test(text)) return 'This path is not a folder';
    return "Can't read this folder";
}

// Shown in place of a saved key the server can no longer decrypt (JWT_SECRET changed).
const KEY_UNREADABLE = "Saved key can't be read. Enter it again";

function renderAdminIntegrations(configs, container) {
    const services = [
        { name: 'radarr', title: 'Radarr', defaultUrl: 'http://localhost:7878', keyHelp: 'Radarr Settings -> General -> API Key' },
        { name: 'sonarr', title: 'Sonarr', defaultUrl: 'http://localhost:8989', keyHelp: 'Sonarr Settings -> General -> API Key' },
        { name: 'sabnzbd', title: 'SABnzbd', defaultUrl: 'http://localhost:8080', keyHelp: 'SABnzbd General Settings -> API Key' },
        { name: 'fanart', title: 'Fanart.tv', defaultUrl: 'https://webservice.fanart.tv/v3', keyHelp: 'Project API Key from fanart.tv/get-an-api-key/' },
        { name: 'tmdb', title: 'TMDb', defaultUrl: 'https://api.themoviedb.org/3', keyHelp: 'API Key (v3) or Read Access Token (v4) from themoviedb.org/settings/api' },
        { name: 'email', title: 'Email', defaultUrl: 'smtp.example.com:587:you@example.com:true', keyHelp: 'Google App Password or SMTP Authentication Password' },
        { name: 'syncthing', title: 'Syncthing', defaultUrl: 'http://127.0.0.1:8384', keyHelp: 'Syncthing API Key (Actions -> Settings -> GUI -> API Key)' }
    ];
    // SABnzbd belongs to the Downloads module; hide it while that is off.
    const visible = services.filter(srv => srv.name !== 'sabnzbd' || window.featureEnabled('downloads'));
    const configMap = {};
    (configs || []).forEach(c => configMap[c.service_name] = c);

    container.innerHTML = visible.map(srv => {
        const conf = configMap[srv.name] || { api_url: srv.defaultUrl, api_key: '', enabled: false, status: 'NOT_CONFIGURED' };
        const statusBadgeClass = conf.status === 'HEALTHY' ? 'badge-4k' : (conf.status === 'UNREACHABLE' ? 'badge-sd' : 'badge-sd');
        const displayUrl = conf.api_url || srv.defaultUrl;

        if (srv.name === 'email') {
            let smtpHost = 'smtp.example.com';
            let smtpPort = '587';
            let smtpSender = 'you@example.com';
            let smtpUseTls = 'true';
            
            if (conf.api_url && conf.api_url.includes(':')) {
                const parts = conf.api_url.split(':');
                if (parts.length >= 4) {
                    smtpHost = parts[0];
                    smtpPort = parts[1];
                    smtpSender = parts[2];
                    smtpUseTls = parts[3];
                }
            }

            return integrationRow(srv, statusBadgeClass, conf.status, `
                    <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 10px;">
                            <div>
                                <label style="font-size: 0.85rem; color: var(--text-secondary); display: block; margin-bottom: 0.25rem;">SMTP Server Host</label>
                                <input type="text" id="cfg-email-host" placeholder="smtp.example.com" value="${escapeHtml(smtpHost)}" required class="search-input" style="width: 100%;">
                            </div>
                            <div>
                                <label style="font-size: 0.85rem; color: var(--text-secondary); display: block; margin-bottom: 0.25rem;">Port</label>
                                <input type="number" id="cfg-email-port" placeholder="587" value="${escapeHtml(smtpPort)}" required class="search-input" style="width: 100%;">
                            </div>
                        </div>
                        <div>
                            <label style="font-size: 0.85rem; color: var(--text-secondary); display: block; margin-bottom: 0.25rem;">Sender Email Address</label>
                            <input type="email" id="cfg-email-sender" placeholder="you@example.com" value="${escapeHtml(smtpSender)}" required class="search-input" style="width: 100%;">
                        </div>
                        <div>
                            <label style="font-size: 0.85rem; color: var(--text-secondary); display: block; margin-bottom: 0.25rem;">SMTP Password / Google App Password</label>
                            <input type="password" id="cfg-email-password" placeholder="${conf.key_unreadable ? escapeHtml(KEY_UNREADABLE) : 'Enter Password'}" value="${escapeHtml(conf.api_key || '')}" class="search-input" style="width: 100%;">
                        </div>
                        <div style="display: flex; align-items: center; gap: 0.5rem;">
                            <input type="checkbox" id="cfg-email-tls" ${smtpUseTls === 'true' ? 'checked' : ''} style="cursor: pointer;">
                            <label for="cfg-email-tls" style="font-size: 0.85rem; color: var(--text-secondary); cursor: pointer; user-select: none;">Use TLS Security (Recommended for Port 587)</label>
                        </div>
                        <div style="display: flex; align-items: center; gap: 0.5rem;">
                            <input type="checkbox" id="cfg-email-enabled" ${conf.enabled ? 'checked' : ''} style="cursor: pointer;">
                            <label for="cfg-email-enabled" style="font-size: 0.85rem; color: var(--text-secondary); cursor: pointer; user-select: none;">Enable Email Notifications (2FA codes & password resets)</label>
                        </div>

                        <div id="extra-options-${srv.name}" class="mt-2"></div>

                        <div style="display: flex; gap: 0.75rem; margin-top: 0.5rem; flex-wrap: wrap;">
                            <button type="submit" class="btn btn-primary btn-sm">Save</button>
                            <button type="button" class="btn btn-secondary btn-sm" onclick="testIntegrationConnection('${srv.name}')">Test</button>
                        </div>
            `);
        }

        return integrationRow(srv, statusBadgeClass, conf.status, `
                    <div>
                        <label style="font-size: 0.85rem; color: var(--text-secondary); display: block; margin-bottom: 0.25rem;">Server URL / API Endpoint</label>
                        <input type="text" id="cfg-url-${srv.name}" placeholder="${srv.defaultUrl}" value="${escapeHtml(displayUrl)}" required class="search-input" style="width: 100%;">
                    </div>
                    <div>
                        <label style="font-size: 0.85rem; color: var(--text-secondary); display: block; margin-bottom: 0.25rem;">API Key (${srv.keyHelp})</label>
                        <input type="password" id="cfg-key-${srv.name}" placeholder="${conf.key_unreadable ? escapeHtml(KEY_UNREADABLE) : 'Enter API Key'}" value="${escapeHtml(conf.api_key || '')}" required class="search-input" style="width: 100%;">
                    </div>

                    <div id="extra-options-${srv.name}" class="mt-2"></div>

                    <div style="display: flex; gap: 0.75rem; margin-top: 0.5rem; flex-wrap: wrap;">
                        <button type="submit" class="btn btn-primary btn-sm">Save</button>
                        <button type="button" class="btn btn-secondary btn-sm" onclick="testIntegrationConnection('${srv.name}')">Test</button>
                    </div>
        `);
    }).join('');
}

function integrationRow(srv, statusClass, status, fields, onsubmit) {
    const submit = onsubmit || `saveIntegrationConfig(event, '${srv.name}')`;
    return `
        <div class="section-card mb-3" id="integration-card-${srv.name}">
            <button type="button" class="integration-row" onclick="window.toggleIntegration('${srv.name}')">
                <span>${srv.title}</span>
                <span class="badge ${statusClass}" id="badge-${srv.name}">${statusLabel(status)}</span>
            </button>
            ${status === 'NOT_CONFIGURED' ? `<button type="button" class="btn btn-primary btn-sm touch-44" style="margin-top: 0.5rem;" onclick="window.toggleIntegration('${srv.name}')">Connect ${srv.title}</button>` : ''}
            <form id="integration-form-${srv.name}" class="integration-form" hidden onsubmit="${submit}">
                ${fields}
            </form>
        </div>`;
}

window.toggleIntegration = function(name) {
    const target = document.getElementById('integration-form-' + name);
    const willOpen = target && target.hidden;
    document.querySelectorAll('.integration-form').forEach(el => { el.hidden = true; });
    if (target && willOpen) target.hidden = false;
};

// --- Media servers (Plex/Emby/Jellyfin playback sources) ---------------------

const PLAYBACK_SOURCE_SERVICES = [
    { name: 'plex', title: 'Plex', defaultUrl: 'http://localhost:32400', keyHelp: 'Plex token (X-Plex-Token)' },
    { name: 'emby', title: 'Emby', defaultUrl: 'http://localhost:8096', keyHelp: 'Dashboard -> Advanced -> API Keys' },
    { name: 'jellyfin', title: 'Jellyfin', defaultUrl: 'http://localhost:8096', keyHelp: 'Dashboard -> Advanced -> API Keys' }
];

// "source_prefix => local_prefix" per line -> [{source_prefix, local_prefix}].
// Blank and malformed lines are dropped.
function parsePathMappings(text) {
    return String(text || '').split('\n').map(line => {
        const idx = line.indexOf('=>');
        if (idx < 0) return null;
        const source = line.slice(0, idx).trim();
        const local = line.slice(idx + 2).trim();
        return source && local ? { source_prefix: source, local_prefix: local } : null;
    }).filter(Boolean);
}

function formatPathMappings(mappings) {
    return (mappings || []).map(m => `${m.source_prefix} => ${m.local_prefix}`).join('\n');
}

window.loadAdminPlaybackSources = async function() {
    const container = document.getElementById('admin-playback-sources-list');
    if (!container) return;
    if (window.featureEnabled && !window.featureEnabled('playback')) return;
    try {
        const res = await fetch('/api/v1/playback/config');
        if (res.status === 401 || res.status === 403) {
            container.innerHTML = '<p class="muted">Sign in as an admin to manage media servers.</p>';
            return;
        }
        if (!res.ok) throw new Error('Failed to load media server configurations.');
        const data = await parseApiJson(res);
        renderAdminPlaybackSources(data.configs, container);
    } catch (err) {
        container.innerHTML = `<p class="error-msg">${escapeHtml(err.message)}</p>`;
    }
};

function renderAdminPlaybackSources(configs, container) {
    const configMap = {};
    (configs || []).forEach(c => configMap[c.service_name] = c);

    container.innerHTML = PLAYBACK_SOURCE_SERVICES.map(srv => {
        const pb = configMap[srv.name] || { api_url: '', api_key: '', enabled: true, status: 'NOT_CONFIGURED', path_mappings: [] };
        const tokenHint = escapeHtml(pb.key_unreadable ? KEY_UNREADABLE : 'Enter token');
        const badgeClass = pb.status === 'HEALTHY' ? 'badge-4k' : 'badge-sd';
        const row = { name: `pb-${srv.name}`, title: srv.title };
        const label = 'font-size: 0.85rem; color: var(--text-secondary); display: block; margin-bottom: 0.25rem;';
        return integrationRow(row, badgeClass, escapeHtml(pb.status || 'UNKNOWN'), `
                    <div>
                        <label style="${label}">Server URL</label>
                        <input type="text" id="pb-url-${srv.name}" placeholder="${srv.defaultUrl}" value="${escapeHtml(pb.api_url || srv.defaultUrl)}" required class="search-input" style="width: 100%;">
                    </div>
                    <div>
                        <label style="${label}">Token / API key (${srv.keyHelp})</label>
                        <input type="password" id="pb-key-${srv.name}" placeholder="${tokenHint}" value="${escapeHtml(pb.api_key || '')}" required class="search-input" style="width: 100%;">
                    </div>
                    <div>
                        <label style="${label}">Path mappings (optional, one per line: <code>/server/path =&gt; /local/path</code>)</label>
                        <textarea id="pb-maps-${srv.name}" rows="2" class="search-input" style="width: 100%; font-family: monospace;" placeholder="/data => /mnt">${escapeHtml(formatPathMappings(pb.path_mappings))}</textarea>
                    </div>
                    <div style="display: flex; align-items: center; gap: 0.5rem;">
                        <input type="checkbox" id="pb-enabled-${srv.name}" ${pb.enabled ? 'checked' : ''} style="cursor: pointer;">
                        <label for="pb-enabled-${srv.name}" style="font-size: 0.85rem; color: var(--text-secondary); cursor: pointer;">Include in playback sync</label>
                    </div>
                    <div id="extra-options-pb-${srv.name}" class="mt-2"></div>
                    <div style="display: flex; gap: 0.75rem; margin-top: 0.5rem; flex-wrap: wrap;">
                        <button type="submit" class="btn btn-primary btn-sm">Save</button>
                        <button type="button" class="btn btn-secondary btn-sm" onclick="testPlaybackSource('${srv.name}')">Test</button>
                    </div>
        `, `savePlaybackSource(event, '${srv.name}')`);
    }).join('');
}

function readPlaybackSourceForm(svc) {
    return {
        api_url: document.getElementById(`pb-url-${svc}`).value.trim(),
        api_key: document.getElementById(`pb-key-${svc}`).value.trim(),
        enabled: document.getElementById(`pb-enabled-${svc}`).checked,
        // Always sent: the PUT replaces stored mappings, so omitting them would wipe them.
        path_mappings: parsePathMappings(document.getElementById(`pb-maps-${svc}`).value)
    };
}

async function savePlaybackSource(event, svc) {
    event.preventDefault();
    try {
        const res = await fetch(`/api/v1/playback/config/${svc}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(readPlaybackSourceForm(svc))
        });
        if (!res.ok) throw new Error('Failed to save media server settings');
        showToast(`${svc} settings saved.`);
        window.loadAdminPlaybackSources();
    } catch (err) {
        showToast(err.message);
    }
}

async function testPlaybackSource(svc) {
    const badge = document.getElementById(`badge-pb-${svc}`);
    const extra = document.getElementById(`extra-options-pb-${svc}`);
    const body = readPlaybackSourceForm(svc);
    if (!body.api_url || !body.api_key) {
        showToast('Enter a URL and token before testing.');
        return;
    }
    if (badge) badge.textContent = 'Testing...';
    try {
        const res = await fetch(`/api/v1/playback/test/${svc}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body)
        });
        if (!res.ok) throw new Error('Test failed');
        const data = await parseApiJson(res);
        if (badge) {
            badge.textContent = data.healthy ? 'HEALTHY' : 'UNREACHABLE';
            badge.className = `badge ${data.healthy ? 'badge-4k' : 'badge-sd'}`;
        }
        if (extra) {
            extra.innerHTML = data.healthy
                ? '<div style="font-size: 0.85rem; color: var(--success); margin-top: 0.5rem; font-weight: 600;">✅ Connection successful</div>'
                : '<div style="font-size: 0.85rem; color: var(--danger); margin-top: 0.5rem;">❌ Connection failed</div>';
        }
    } catch (err) {
        if (badge) badge.textContent = 'ERROR';
        showToast(`Connection test error: ${err.message}`);
    }
}

window.triggerPlaybackSync = async function() {
    try {
        const res = await fetch('/api/v1/playback/sync', { method: 'POST' });
        if (!res.ok) throw new Error('Failed to start playback sync');
        showToast('Playback sync started.');
    } catch (err) {
        showToast(err.message);
    }
};

async function testIntegrationConnection(serviceName) {
    let apiUrl = '';
    let apiKey = '';
    let enabled = true;

    if (serviceName === 'email') {
        const host = document.getElementById('cfg-email-host').value.trim();
        const port = document.getElementById('cfg-email-port').value.trim();
        const sender = document.getElementById('cfg-email-sender').value.trim();
        const tls = document.getElementById('cfg-email-tls').checked ? 'true' : 'false';
        apiUrl = `${host}:${port}:${sender}:${tls}`;
        apiKey = document.getElementById('cfg-email-password').value;
        enabled = document.getElementById('cfg-email-enabled').checked;
    } else {
        apiUrl = document.getElementById(`cfg-url-${serviceName}`).value.trim();
        apiKey = document.getElementById(`cfg-key-${serviceName}`).value.trim();
    }

    const badge = document.getElementById(`badge-${serviceName}`);
    const extraContainer = document.getElementById(`extra-options-${serviceName}`);

    if (!apiUrl) {
        showToast('Please enter SMTP/API configuration details before testing.');
        return;
    }

    if (badge) badge.textContent = 'Testing...';

    try {
        const res = await fetch(`/api/v1/integrations/test/${serviceName}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ api_url: apiUrl, api_key: apiKey, enabled: enabled })
        });

        if (!res.ok) throw new Error('Test failed');
        const data = await res.json();

        if (data.healthy) {
            if (badge) {
                badge.textContent = 'HEALTHY';
                badge.className = 'badge badge-4k';
            }
            let detailsHtml = '<div style="font-size: 0.85rem; color: var(--success); margin-top: 0.5rem; font-weight: 600;">✅ Connection Successful!</div>';
            
            if (data.profiles && data.profiles.length > 0) {
                detailsHtml += `
                    <div style="font-size: 0.8rem; margin-top: 0.5rem; color: var(--text-secondary);">
                        <b>Available Quality Profiles:</b> ${data.profiles.map(p => escapeHtml(p.name)).join(', ')}
                    </div>
                `;
            }
            if (data.root_folders && data.root_folders.length > 0) {
                detailsHtml += `
                    <div style="font-size: 0.8rem; margin-top: 0.25rem; color: var(--text-secondary);">
                        <b>Available Root Storage Folders:</b> ${data.root_folders.map(f => escapeHtml(f.path)).join(', ')}
                    </div>
                `;
            }

            if (extraContainer) extraContainer.innerHTML = detailsHtml;
        } else {
            if (badge) {
                badge.textContent = 'UNREACHABLE';
                badge.className = 'badge badge-sd';
            }
            const errMsg = data.error ? `: ${escapeHtml(data.error)}` : '.';
            if (extraContainer) extraContainer.innerHTML = `<div style="font-size: 0.85rem; color: var(--danger); margin-top: 0.5rem;">❌ Connection Failed${errMsg}</div>`;
        }
    } catch (err) {
        if (badge) badge.textContent = 'ERROR';
        showToast(`Connection test error: ${err.message}`);
    }
}

async function saveIntegrationConfig(event, serviceName) {
    event.preventDefault();
    let apiUrl = '';
    let apiKey = '';
    let enabled = true;

    if (serviceName === 'email') {
        const host = document.getElementById('cfg-email-host').value.trim();
        const port = document.getElementById('cfg-email-port').value.trim();
        const sender = document.getElementById('cfg-email-sender').value.trim();
        const tls = document.getElementById('cfg-email-tls').checked ? 'true' : 'false';
        apiUrl = `${host}:${port}:${sender}:${tls}`;
        apiKey = document.getElementById('cfg-email-password').value;
        enabled = document.getElementById('cfg-email-enabled').checked;
    } else {
        apiUrl = document.getElementById(`cfg-url-${serviceName}`).value.trim();
        apiKey = document.getElementById(`cfg-key-${serviceName}`).value.trim();
    }

    try {
        const res = await fetch(`/api/v1/integrations/config/${serviceName}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ api_url: apiUrl, api_key: apiKey, enabled: enabled })
        });
        if (!res.ok) throw new Error('Failed to save configuration');
        showToast(`${serviceName.toUpperCase()} integration settings saved successfully!`);
        window.loadAdminIntegrations();
    } catch (err) {
        showToast(err.message);
    }
}

window.loadAdminDirectories = async function() {
    const listContainer = document.getElementById('admin-directories-list');
    if (!listContainer) return;

    try {
        const res = await fetch('/api/v1/integrations/directories');
        if (!res.ok) throw new Error('Failed to load directories');
        const data = await res.json();

        renderDirectoriesList(data, listContainer);
    } catch (err) {
        listContainer.innerHTML = `<p class="error-msg">${escapeHtml(err.message)}</p>`;
    }
};

// formatBytes is defined in utils.js (loaded first)

function renderDirectoriesList(directories, container) {
    if (!directories || directories.length === 0) {
        container.innerHTML = `<p class="muted">No library paths yet. Add the folder your movies or shows live in, for example /media/movies.</p>`;
        return;
    }

    container.innerHTML = `
        <div style="display: flex; flex-direction: column; gap: 0.6rem;">
            ${directories.map(d => {
                const ds = d.disk_space || {};
                let pillHtml = '';
                let progressHtml = '';
                let pillCls = 'free-badge-ok';
                let barColor = 'var(--status-available)';

                if (ds.error) {
                    pillHtml = `<span style="font-size: 0.75rem; color: var(--status-declined); font-weight: 500;">⚠️ ${escapeHtml(friendlyDirError(ds.error))}</span>`;
                } else if (ds.total) {
                    const freePct = ds.free_percent;
                    const usedPct = (100 - freePct).toFixed(1);
                    if (freePct <= 10.0) {
                        pillCls = 'free-badge-crit';
                        barColor = 'var(--status-declined)';
                    } else if (freePct <= 15.0) {
                        pillCls = 'free-badge-low';
                        barColor = 'var(--status-pending)';
                    }
                    const freeStr = formatBytes(ds.free);
                    const usedStr = formatBytes(ds.used);
                    const totalStr = formatBytes(ds.total);
                    
                    pillHtml = `
                        <span class="free-badge ${pillCls}" title="Total: ${totalStr} | Free: ${freeStr}">
                            ${freePct}% free
                        </span>
                    `;

                    progressHtml = `
                        <div style="display: flex; flex-direction: column; gap: 0.2rem; flex: 1; max-width: 250px; min-width: 120px;">
                            <div style="background: rgba(255,255,255,0.06); height: 6px; border-radius: 999px; overflow: hidden;">
                                <div style="width: ${usedPct}%; height: 100%; background: ${barColor}; border-radius: 999px;"></div>
                            </div>
                            <div style="display: flex; justify-content: space-between; font-size: 0.68rem; color: var(--text-secondary); font-weight: 500;">
                                <span>${usedStr} used</span>
                                <span>${freeStr} free</span>
                            </div>
                        </div>
                    `;
                } else {
                    pillHtml = `<span style="font-size: 0.75rem; color: var(--text-secondary);">No space data</span>`;
                }

                return `
                    <div style="display: flex; justify-content: space-between; align-items: center; background: rgba(255,255,255,0.02); border: 1px solid var(--border-color); padding: 0.8rem 1.2rem; border-radius: var(--radius-md); gap: 1.5rem; flex-wrap: wrap;">
                        <div style="display: flex; align-items: center; gap: 0.5rem; flex: 1; min-width: 200px;">
                            <span style="font-size: 1.1rem;">📁</span>
                            <span style="font-family: monospace; font-size: 0.92rem; font-weight: 500; word-break: break-all; color: var(--text-primary);">${escapeHtml(d.path)}</span>
                        </div>
                        ${progressHtml}
                        <div style="display: flex; align-items: center; gap: 0.8rem; justify-content: flex-end; min-width: 180px;">
                            ${pillHtml}
                            ${d.id === 'default' ? 
                              `<span class="badge badge-sd" style="font-size: 0.65rem; padding: 4px 8px; border-radius: 4px;">Config Default</span>` : 
                              `<button class="btn btn-secondary btn-sm btn-danger-quiet touch-44" onclick="removeMonitoredDirectory('${d.id}')" style="font-weight: 600;">🗑️ Remove</button>`
                            }
                        </div>
                    </div>
                `;
            }).join('')}
        </div>
    `;
}

window.removeMonitoredDirectory = async function(dirId) {
    if (!confirm('Are you sure you want to remove this directory from the monitoring list?')) return;

    try {
        const res = await fetch(`/api/v1/integrations/directories/${dirId}`, { method: 'DELETE' });
        if (!res.ok) {
            const err = await res.json();
            throw new Error(err.detail || 'Failed to remove directory');
        }
        showToast('Directory removed successfully.');
        window.loadAdminDirectories();
    } catch (err) {
        showToast(err.message);
    }
};

// Setup forms and hooks on load
document.addEventListener('DOMContentLoaded', () => {
    const addDirForm = document.getElementById('admin-add-directory-form');
    if (addDirForm) {
        addDirForm.addEventListener('submit', async (e) => {
            e.preventDefault();
            const pathInput = document.getElementById('admin-new-directory-path');
            const path = pathInput.value.trim();
            if (!path) return;

            try {
                const res = await fetch('/api/v1/integrations/directories', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ path })
                });
                if (!res.ok) {
                    const err = await res.json();
                    throw new Error(err.detail || 'Failed to add directory');
                }
                showToast('Directory added successfully.');
                pathInput.value = '';
                window.loadAdminDirectories();
            } catch (err) {
                showToast(err.message);
            }
        });
    }
});
