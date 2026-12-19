// Phone shell: More page wiring, tab-bar height variable, hide-on-scroll top bar.
(function () {
    'use strict';

    var PHONE_QUERY = '(max-width: 768px)';

    function isPhone() {
        return !!(window.matchMedia && window.matchMedia(PHONE_QUERY).matches);
    }

    // Publish the real tab-bar height so content padding never under/over-shoots.
    function syncTabbarHeight() {
        var nav = document.querySelector('.shelf-nav');
        if (!nav || !isPhone()) return;
        var h = nav.offsetHeight;
        if (h > 0) document.documentElement.style.setProperty('--tabbar-h', h + 'px');
    }

    function initTabbar() {
        syncTabbarHeight();
        window.addEventListener('resize', syncTabbarHeight);
        var nav = document.querySelector('.shelf-nav');
        if (nav && typeof ResizeObserver !== 'undefined') {
            new ResizeObserver(syncTabbarHeight).observe(nav);
        }
    }

    // Hide the slim top bar when scrolling down, show it again on scroll up.
    function initScrollHide() {
        var lastY = window.scrollY || 0;
        var ticking = false;
        function update() {
            ticking = false;
            var y = window.scrollY || 0;
            if (!isPhone()) {
                document.body.classList.remove('shell-hidden');
            } else if (y > lastY && y > 60) {
                document.body.classList.add('shell-hidden');
            } else if (y < lastY) {
                document.body.classList.remove('shell-hidden');
            }
            lastY = y;
        }
        window.addEventListener('scroll', function () {
            if (!ticking) {
                ticking = true;
                window.requestAnimationFrame(update);
            }
        }, { passive: true });
    }

    function syncThemePills() {
        var mode = localStorage.getItem('portal-theme') || 'system';
        document.querySelectorAll('.theme-btn-pill').forEach(function (btn) {
            btn.classList.toggle('active', btn.dataset.themeMode === mode);
        });
    }

    function initMorePage() {
        // Reuse theme.js's setter so the logic lives in one place.
        document.querySelectorAll('.theme-btn-pill').forEach(function (btn) {
            btn.addEventListener('click', function () {
                if (typeof setTheme === 'function') setTheme(btn.dataset.themeMode);
                syncThemePills();
            });
        });
        syncThemePills();

        // Sign out goes through the same handler as the header button.
        var signout = document.getElementById('more-signout');
        if (signout) {
            signout.addEventListener('click', function () {
                var authBtn = document.getElementById('auth-action-btn');
                if (authBtn) authBtn.click();
            });
        }

        var more = document.getElementById('more-version');
        if (more) {
            fetch('/api/v1/version')
                .then(function (res) { return parseApiJson(res); })
                .then(function (data) { more.textContent = 'v' + data.version; })
                .catch(function () { more.textContent = ''; });
        }
    }

    document.addEventListener('DOMContentLoaded', function () {
        initTabbar();
        initScrollHide();
        initMorePage();
    });
})();
