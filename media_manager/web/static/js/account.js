// Account page (#account): profile, password, notifications, theme, security.
(function () {
    var $ = function (id) { return document.getElementById(id); };

    async function api(path, method, body) {
        var opts = { method: method || 'GET' };
        if (body) {
            opts.headers = { 'Content-Type': 'application/json' };
            opts.body = JSON.stringify(body);
        }
        var res = await fetch(path, opts);
        var data = await parseApiJson(res);
        if (!res.ok) throw new Error((data && data.detail) || 'Request failed');
        return data;
    }

    function show(id, on) { var el = $(id); if (el) el.hidden = !on; }

    function renderRecoveryCodes(codes) {
        var list = $('account-recovery-codes');
        if (!list) return;
        list.innerHTML = '';
        codes.forEach(function (c) {
            var li = document.createElement('li');
            li.textContent = c;            // codes are server-made, but never go through innerHTML
            list.appendChild(li);
        });
        show('account-recovery-list', true);
    }

    function resetForms() {
        ['account-totp-enrol', 'account-totp-disable', 'account-recovery-form'].forEach(function (id) {
            show(id, false);
            var f = $(id);
            if (f && f.reset) f.reset();
        });
    }

    async function refreshSecurity() {
        var st;
        try {
            st = await api('/api/v1/auth/totp/status');
        } catch (err) {
            if ($('account-totp-state')) $('account-totp-state').textContent = err.message;
            return;
        }
        var enabled = !!st.enabled;
        $('account-totp-state').textContent = enabled
            ? 'On. You will be asked for a code from your app when you sign in.'
            : 'Off. Sign in with a code from an app like Google Authenticator or 1Password instead of an emailed code.';
        show('account-totp-required', !!st.enrol_required);
        show('account-totp-start', !enabled && $('account-totp-enrol').hidden);
        show('account-totp-disable-open', enabled && $('account-totp-disable').hidden);
        show('account-recovery', enabled);
        $('account-recovery-state').textContent = enabled
            ? st.recovery_codes_remaining + ' of 10 recovery codes left.' : '';
        show('account-recovery-open', enabled && $('account-recovery-form').hidden);
        if (window.currentUser) {
            window.currentUser.totp_enabled = enabled;
            if (enabled) window.currentUser.totp_enrol_required = false;
        }
    }

    async function startEnrol() {
        try {
            var s = await api('/api/v1/auth/totp/setup', 'POST');
            $('account-totp-qr').src = s.qr;
            $('account-totp-secret').textContent = s.secret;
            show('account-totp-start', false);
            show('account-totp-enrol', true);
            $('account-totp-code').focus();
        } catch (err) {
            showToast(err.message);
        }
    }

    async function confirmEnrol(e) {
        if (e) e.preventDefault();
        var code = $('account-totp-code').value.trim();
        if (!code) return;
        try {
            var r = await api('/api/v1/auth/totp/enable', 'POST', { code: code });
            resetForms();
            $('account-totp-qr').removeAttribute('src');
            $('account-totp-secret').textContent = '';
            renderRecoveryCodes(r.recovery_codes);
            showToast('Authenticator app is on.');
            await refreshSecurity();
        } catch (err) {
            showToast(err.message);
            $('account-totp-code').value = '';
        }
    }

    async function disableTotp(e) {
        e.preventDefault();
        try {
            await api('/api/v1/auth/totp/disable', 'POST', {
                password: $('account-totp-disable-password').value,
                code: $('account-totp-disable-code').value.trim()
            });
            resetForms();
            show('account-recovery-list', false);
            showToast('Authenticator app is off.');
            await refreshSecurity();
        } catch (err) {
            showToast(err.message);
        }
    }

    async function regenerate(e) {
        e.preventDefault();
        try {
            var r = await api('/api/v1/auth/totp/recovery-codes', 'POST', { code: $('account-recovery-code').value.trim() });
            resetForms();
            renderRecoveryCodes(r.recovery_codes);
            await refreshSecurity();
        } catch (err) {
            showToast(err.message);
        }
    }

    async function loadPolicy() {
        var box = $('account-totp-policy');
        if (!box) return;
        if (!window.isAdminUser || !window.isAdminUser()) { box.hidden = true; return; }
        try {
            var p = await api('/api/v1/admin/users/auth-policy');
            $('account-require-totp').checked = !!p.require_totp_for_admins;
            $('account-plex-enabled').checked = !!p.plex_signin_enabled;
            $('account-plex-mode').value = p.plex_signin_mode === 'auto_create' ? 'auto_create' : 'link_only';
            MEDIA.forEach(function (pr) {
                $('account-' + pr + '-enabled').checked = !!p[pr + '_signin_enabled'];
                $('account-' + pr + '-mode').value = p[pr + '_signin_mode'] === 'auto_create' ? 'auto_create' : 'link_only';
            });
            $('account-oidc-enabled').checked = !!p.oidc_signin_enabled;
            $('account-oidc-mode').value = p.oidc_signin_mode === 'auto_create' ? 'auto_create' : 'link_only';
            $('account-require-totp-external').checked = !!p.require_totp_for_external;
            loadOidcSettings();
            box.hidden = false;
        } catch (err) {
            box.hidden = true;
        }
    }

    // Jellyfin and Emby: the person types their media-server login to link; nothing is kept.
    var MEDIA = ['jellyfin', 'emby'];
    function mediaLabel(pr) { return pr === 'emby' ? 'Emby' : 'Jellyfin'; }

    async function refreshMedia() {
        var u = window.currentUser;
        if (!u) return;
        var prov = {};
        try { prov = await api('/api/v1/auth/providers'); } catch (err) { prov = {}; }
        MEDIA.forEach(function (pr) {
            var box = $('account-' + pr);
            if (!box) return;
            var N = mediaLabel(pr);
            var linked = u.auth_provider === pr;
            var available = prov[pr] === true;
            box.hidden = !(available || linked);
            $('account-' + pr + '-state').textContent = linked
                ? 'Your ' + N + ' account is linked. You can sign in with the ' + N + ' button.'
                : 'Link your ' + N + ' account to sign in with your ' + N + ' username and password.';
            show('account-' + pr + '-link-open', available && !linked && $('account-' + pr + '-link').hidden);
            show('account-' + pr + '-unlink-open', linked && $('account-' + pr + '-unlink').hidden);
            if (linked && u.has_password === false) {
                show('account-' + pr + '-unlink-open', false);
                $('account-' + pr + '-state').textContent += ' This account has no password, so it cannot be unlinked here.';
            }
        });
    }

    async function linkMedia(pr, e) {
        e.preventDefault();
        var form = $('account-' + pr + '-link');
        try {
            await api('/api/v1/auth/' + pr + '/link', 'POST',
                { username: $('account-' + pr + '-link-username').value.trim(), password: $('account-' + pr + '-link-password').value,
                  portal_password: $('account-' + pr + '-link-portal-password').value });
            window.currentUser.auth_provider = pr;
            showToast(mediaLabel(pr) + ' account linked.');
        } catch (err) {
            showToast(err.message);
        }
        form.reset();
        show('account-' + pr + '-link', false);
        refreshMedia();
    }

    async function unlinkMedia(pr, e) {
        e.preventDefault();
        try {
            await api('/api/v1/auth/' + pr + '/link', 'DELETE', { password: $('account-' + pr + '-unlink-password').value });
            window.currentUser.auth_provider = null;
            $('account-' + pr + '-unlink').reset();
            show('account-' + pr + '-unlink', false);
            showToast(mediaLabel(pr) + ' account unlinked.');
            refreshMedia();
        } catch (err) {
            showToast(err.message);
        }
    }

    function bindMedia(pr) {
        $('account-' + pr + '-link-open').addEventListener('click', function () {
            show('account-' + pr + '-link', true);
            show('account-' + pr + '-link-open', false);
            $('account-' + pr + '-link-username').focus();
        });
        $('account-' + pr + '-link').addEventListener('submit', function (e) { linkMedia(pr, e); });
        $('account-' + pr + '-link-cancel').addEventListener('click', function () {
            $('account-' + pr + '-link').reset();
            show('account-' + pr + '-link', false);
            refreshMedia();
        });
        $('account-' + pr + '-unlink').addEventListener('submit', function (e) { unlinkMedia(pr, e); });
        $('account-' + pr + '-unlink-open').addEventListener('click', function () {
            show('account-' + pr + '-unlink', true);
            show('account-' + pr + '-unlink-open', false);
            $('account-' + pr + '-unlink-password').focus();
        });
        $('account-' + pr + '-unlink-cancel').addEventListener('click', function () {
            $('account-' + pr + '-unlink').reset();
            show('account-' + pr + '-unlink', false);
            refreshMedia();
        });
        $('account-' + pr + '-enabled').addEventListener('change', function () {
            var patch = {};
            patch[pr + '_signin_enabled'] = this.checked;
            savePolicy(patch, this, mediaLabel(pr) + ' sign-in is ' + (this.checked ? 'on.' : 'off.'));
        });
        $('account-' + pr + '-mode').addEventListener('change', function () {
            var patch = {};
            patch[pr + '_signin_mode'] = this.value;
            savePolicy(patch, this, 'Saved.');
        });
    }

    // OIDC: linking sends the browser to the provider and back; the password is checked first.
    async function loadOidcSettings() {
        try {
            var s = await api('/api/v1/admin/oidc');
            $('account-oidc-issuer').value = s.issuer || '';
            $('account-oidc-client-id').value = s.client_id || '';
            $('account-oidc-client-secret').value = '';
            $('account-oidc-client-secret').placeholder = s.has_secret ? 'Saved. Leave blank to keep it.' : '';
            $('account-oidc-display-name').value = s.display_name || '';
            $('account-oidc-redirect').value = s.redirect_uri || '';
        } catch (err) {
            showToast(err.message);
        }
    }

    async function saveOidcSettings(e) {
        e.preventDefault();
        try {
            await api('/api/v1/admin/oidc', 'PUT', {
                issuer: $('account-oidc-issuer').value.trim(),
                client_id: $('account-oidc-client-id').value.trim(),
                client_secret: $('account-oidc-client-secret').value,
                display_name: $('account-oidc-display-name').value.trim(),
                redirect_uri: $('account-oidc-redirect').value.trim()
            });
            showToast('OIDC provider saved.');
            loadOidcSettings();
        } catch (err) {
            showToast(err.message);
        }
    }

    async function refreshOidc() {
        var u = window.currentUser;
        var box = $('account-oidc');
        if (!box || !u) return;
        var linked = u.auth_provider === 'oidc';
        var prov = {};
        try { prov = await api('/api/v1/auth/providers'); } catch (err) { prov = {}; }
        var available = prov.oidc === true;
        var name = (typeof prov.oidc_name === 'string' && prov.oidc_name) ? prov.oidc_name : 'OIDC';
        box.hidden = !(available || linked);
        $('account-oidc-title').textContent = name + ' sign-in';
        $('account-oidc-state').textContent = linked
            ? 'Your ' + name + ' account is linked. You can sign in with the ' + name + ' button.'
            : 'Link your ' + name + ' account to sign in with it, without a password or emailed code.';
        show('account-oidc-link-open', available && !linked && $('account-oidc-link').hidden);
        show('account-oidc-unlink-open', linked && $('account-oidc-unlink').hidden);
        if (linked && u.has_password === false) {
            show('account-oidc-unlink-open', false);
            $('account-oidc-state').textContent += ' This account has no password, so it cannot be unlinked here.';
        }
    }

    async function startOidcLink(e) {
        e.preventDefault();
        try {
            var d = await api('/api/v1/auth/oidc/start', 'POST', { purpose: 'link', password: $('account-oidc-link-password').value });
            $('account-oidc-link').reset();
            if (typeof d.auth_url !== 'string' || d.auth_url.indexOf('https://') !== 0) throw new Error('The provider address is not usable.');
            window.location.assign(d.auth_url);
        } catch (err) {
            $('account-oidc-link').reset();
            showToast(err.message);
        }
    }

    async function unlinkOidc(e) {
        e.preventDefault();
        try {
            await api('/api/v1/auth/oidc/link', 'DELETE', { password: $('account-oidc-unlink-password').value });
            window.currentUser.auth_provider = null;
            $('account-oidc-unlink').reset();
            show('account-oidc-unlink', false);
            showToast('Account unlinked.');
            refreshOidc();
        } catch (err) {
            showToast(err.message);
        }
    }

    async function refreshPlex() {
        var u = window.currentUser;
        var box = $('account-plex');
        if (!box || !u) return;
        var linked = u.auth_provider === 'plex';
        var available = false;
        try { available = (await api('/api/v1/auth/providers')).plex === true; } catch (err) { available = false; }
        box.hidden = !(available || linked);
        $('account-plex-state').textContent = linked
            ? 'Your Plex account is linked. You can sign in with the Plex button.'
            : 'Link your Plex account to sign in with it, without a password or emailed code.';
        show('account-plex-link-open', available && !linked && $('account-plex-link-form').hidden);
        show('account-plex-unlink-open', linked && $('account-plex-unlink').hidden);
        if (linked && u.has_password === false) {
            show('account-plex-unlink-open', false);
            $('account-plex-state').textContent += ' This account has no password, so it cannot be unlinked here.';
        }
    }

    var plexTimer = null;
    async function pollPlexLink(pinId, popup, deadline) {
        if (Date.now() > deadline) { $('account-plex-link').disabled = false; showToast('The Plex link timed out.'); refreshPlex(); return; }
        try {
            var r = await api('/api/v1/auth/plex/pin/' + encodeURIComponent(pinId));
            if (r.status === 'pending') {
                plexTimer = setTimeout(function () { pollPlexLink(pinId, popup, deadline); }, 2000);
                return;
            }
            if (popup && !popup.closed) popup.close();
            window.currentUser.auth_provider = 'plex';
            $('account-plex-link').disabled = false;
            showToast('Plex account linked.');
            refreshPlex();
        } catch (err) {
            if (popup && !popup.closed) popup.close();
            $('account-plex-link').disabled = false;
            showToast(err.message);
            refreshPlex();
        }
    }

    async function startPlexLink(e) {
        e.preventDefault();
        var popup = window.open('', '_blank');
        if (popup) popup.opener = null;
        $('account-plex-link').disabled = true;
        try {
            var d = await api('/api/v1/auth/plex/pin', 'POST', { purpose: 'link', password: $('account-plex-link-password').value });
            $('account-plex-link-form').reset();
            show('account-plex-link-form', false);
            if (!popup) { $('account-plex-link').disabled = false; showToast('Allow pop-ups for this site to link Plex.'); return; }
            popup.location = d.auth_url;
            pollPlexLink(d.pin_id, popup, Date.now() + (d.expires_in || 900) * 1000);
        } catch (err) {
            if (popup) popup.close();
            $('account-plex-link').disabled = false;
            showToast(err.message);
        }
    }

    async function unlinkPlex(e) {
        e.preventDefault();
        try {
            await api('/api/v1/auth/plex/link', 'DELETE', { password: $('account-plex-unlink-password').value });
            window.currentUser.auth_provider = null;
            $('account-plex-unlink').reset();
            show('account-plex-unlink', false);
            showToast('Plex account unlinked.');
            refreshPlex();
        } catch (err) {
            showToast(err.message);
        }
    }

    async function savePolicy(patch, box, okMsg) {
        try {
            await api('/api/v1/admin/users/auth-policy', 'PUT', patch);
            showToast(okMsg);
        } catch (err) {
            if (box.type === 'checkbox') box.checked = !box.checked;
            showToast(err.message);
            loadPolicy();
        }
    }

    function bindSecurity() {
        var root = $('account-security');
        if (!root || root.dataset.bound) return;
        root.dataset.bound = '1';
        $('account-totp-start').addEventListener('click', startEnrol);
        $('account-totp-enrol').addEventListener('submit', confirmEnrol);
        // The code field is numeric: confirm as soon as the sixth digit lands.
        $('account-totp-code').addEventListener('input', function () {
            if (/^\d{6}$/.test(this.value.trim())) confirmEnrol();
        });
        $('account-totp-cancel').addEventListener('click', function () { resetForms(); refreshSecurity(); });
        $('account-totp-disable-open').addEventListener('click', function () {
            show('account-totp-disable', true);
            show('account-totp-disable-open', false);
            $('account-totp-disable-password').focus();
        });
        $('account-totp-disable').addEventListener('submit', disableTotp);
        $('account-totp-disable-cancel').addEventListener('click', function () { resetForms(); refreshSecurity(); });
        $('account-recovery-open').addEventListener('click', function () {
            show('account-recovery-form', true);
            show('account-recovery-open', false);
            $('account-recovery-code').focus();
        });
        $('account-recovery-form').addEventListener('submit', regenerate);
        $('account-recovery-cancel').addEventListener('click', function () { resetForms(); refreshSecurity(); });
        MEDIA.forEach(bindMedia);
        $('account-oidc-settings').addEventListener('submit', saveOidcSettings);
        $('account-oidc-link').addEventListener('submit', startOidcLink);
        $('account-oidc-link-open').addEventListener('click', function () {
            show('account-oidc-link', true);
            show('account-oidc-link-open', false);
            $('account-oidc-link-password').focus();
        });
        $('account-oidc-link-cancel').addEventListener('click', function () {
            $('account-oidc-link').reset();
            show('account-oidc-link', false);
            refreshOidc();
        });
        $('account-oidc-unlink').addEventListener('submit', unlinkOidc);
        $('account-oidc-unlink-open').addEventListener('click', function () {
            show('account-oidc-unlink', true);
            show('account-oidc-unlink-open', false);
            $('account-oidc-unlink-password').focus();
        });
        $('account-oidc-unlink-cancel').addEventListener('click', function () {
            $('account-oidc-unlink').reset();
            show('account-oidc-unlink', false);
            refreshOidc();
        });
        $('account-oidc-enabled').addEventListener('change', function () {
            savePolicy({ oidc_signin_enabled: this.checked }, this, this.checked ? 'OIDC sign-in is on.' : 'OIDC sign-in is off.');
        });
        $('account-oidc-mode').addEventListener('change', function () {
            savePolicy({ oidc_signin_mode: this.value }, this, 'Saved.');
        });
        $('account-plex-link-form').addEventListener('submit', startPlexLink);
        $('account-plex-link-open').addEventListener('click', function () {
            show('account-plex-link-form', true);
            show('account-plex-link-open', false);
            $('account-plex-link-password').focus();
        });
        $('account-plex-link-cancel').addEventListener('click', function () {
            $('account-plex-link-form').reset();
            show('account-plex-link-form', false);
            show('account-plex-link-open', true);
        });
        $('account-plex-unlink').addEventListener('submit', unlinkPlex);
        $('account-plex-unlink-open').addEventListener('click', function () {
            show('account-plex-unlink', true);
            show('account-plex-unlink-open', false);
            $('account-plex-unlink-password').focus();
        });
        $('account-plex-unlink-cancel').addEventListener('click', function () {
            $('account-plex-unlink').reset();
            show('account-plex-unlink', false);
            refreshPlex();
        });
        $('account-plex-enabled').addEventListener('change', function () {
            savePolicy({ plex_signin_enabled: this.checked }, this, this.checked ? 'Plex sign-in is on.' : 'Plex sign-in is off.');
        });
        $('account-plex-mode').addEventListener('change', function () {
            savePolicy({ plex_signin_mode: this.value }, this, 'Saved.');
        });
        $('account-require-totp-external').addEventListener('change', function () {
            savePolicy({ require_totp_for_external: this.checked }, this,
                this.checked ? 'External sign-in now asks for the authenticator app.' : 'External sign-in no longer asks for it.');
        });
        $('account-require-totp').addEventListener('change', async function () {
            var box = this;
            try {
                await api('/api/v1/admin/users/auth-policy', 'PUT', { require_totp_for_admins: box.checked });
                showToast(box.checked ? 'Admins now need an authenticator app.' : 'Authenticator app is optional for admins again.');
            } catch (err) {
                box.checked = !box.checked;
                showToast(err.message);
            }
        });
    }

    window.loadAccount = function () {
        var user = window.currentUser;
        var name = $('account-username');
        if (name) name.textContent = user ? user.username : '';

        var btn = $('account-change-password');
        if (btn && !btn.dataset.bound) {
            btn.dataset.bound = '1';
            btn.addEventListener('click', function () { window.openChangePasswordModal(); });
        }

        // Theme pills on this page share the .theme-btn-pill wiring in more.js; keep them in sync.
        var mode = localStorage.getItem('portal-theme') || 'system';
        document.querySelectorAll('#view-account .theme-btn-pill').forEach(function (pill) {
            pill.classList.toggle('active', pill.dataset.themeMode === mode);
        });

        if (user) {
            bindSecurity();
            refreshSecurity();
            refreshPlex();
            refreshMedia();
            refreshOidc();
            loadPolicy();
        }
    };
})();
