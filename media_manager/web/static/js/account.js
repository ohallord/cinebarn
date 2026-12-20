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
            box.hidden = false;
        } catch (err) {
            box.hidden = true;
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
            loadPolicy();
        }
    };
})();
