// Account page (#account): profile, password, notifications, theme, security placeholder.
window.loadAccount = function () {
    var user = window.currentUser;
    var name = document.getElementById('account-username');
    if (name) name.textContent = user ? user.username : '';

    var btn = document.getElementById('account-change-password');
    if (btn && !btn.dataset.bound) {
        btn.dataset.bound = '1';
        btn.addEventListener('click', function () { window.openChangePasswordModal(); });
    }

    // Theme pills on this page share the .theme-btn-pill wiring in more.js; keep them in sync.
    var mode = localStorage.getItem('portal-theme') || 'system';
    document.querySelectorAll('#view-account .theme-btn-pill').forEach(function (pill) {
        pill.classList.toggle('active', pill.dataset.themeMode === mode);
    });
};
