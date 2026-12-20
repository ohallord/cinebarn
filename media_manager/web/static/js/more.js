// Phone shell: More page wiring, tab-bar height variable, hide-on-scroll top bar.
// Also the desktop header menus (Account, Admin).
(function () {
    'use strict';

    var PHONE_QUERY = '(max-width: 700px)';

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

    // Desktop header menus: the Account menu and the Admin menu (grouped pages). Phones use
    // the More page and the chip rows instead.
    function initHeaderMenus() {
        var accBtn = document.getElementById('account-menu-btn');
        var accPanel = document.getElementById('account-menu-panel');
        var adminLink = document.getElementById('nav-admin');
        var adminNav = document.getElementById('admin-nav');

        function currentView() {
            return (location.hash || '').replace('#', '').split(/[/?]/)[0] || 'inventory';
        }
        // The Admin rail stays visible on admin pages, and on Approvals for anyone who can open it.
        function adminNavVisibleFor(view) {
            if ((window.ADMIN_ONLY_VIEWS || []).indexOf(view) !== -1) return true;
            return view === 'requests-admin' && !!(window.isAdminUser && window.isAdminUser());
        }
        function syncAdminNav() {
            if (!adminNav) return;
            adminNav.hidden = !(adminNavVisibleFor(currentView()) || adminNav.classList.contains('open'));
        }

        window.closeAccountMenu = function () {
            if (!accPanel) return;
            accPanel.hidden = true;
            if (accBtn) accBtn.setAttribute('aria-expanded', 'false');
        };
        function closeAdminMenu() {
            if (!adminNav || isPhone()) return;
            adminNav.classList.remove('open');
            if (adminLink) adminLink.setAttribute('aria-expanded', 'false');
            syncAdminNav();
        }

        if (accBtn && accPanel) {
            accBtn.addEventListener('click', function (e) {
                e.stopPropagation();
                var open = accPanel.hidden;
                closeAdminMenu();
                accPanel.hidden = !open;
                accBtn.setAttribute('aria-expanded', String(open));
            });
            // Tabbing out of the Account menu closes it.
            document.getElementById('account-menu').addEventListener('focusout', function (e) {
                var next = e.relatedTarget;
                if (next && !e.currentTarget.contains(next)) window.closeAccountMenu();
            });
            accPanel.addEventListener('click', function (e) {
                if (e.target.closest('a, #auth-action-btn')) window.closeAccountMenu();
            });
        }
        if (adminLink && adminNav) {
            adminLink.addEventListener('click', function (e) {
                if (isPhone()) return;
                e.preventDefault();
                e.stopPropagation();
                var open = !adminNav.classList.contains('open');
                window.closeAccountMenu();
                adminNav.hidden = !open && !adminNavVisibleFor(currentView());
                adminNav.classList.toggle('open', open);
                adminLink.setAttribute('aria-expanded', String(open));
            });
            adminNav.addEventListener('click', function (e) {
                if (e.target.closest('a')) closeAdminMenu();
            });
        }
        document.addEventListener('click', function (e) {
            if (!e.target.closest('#account-menu')) window.closeAccountMenu();
            if (!e.target.closest('#admin-nav')) closeAdminMenu();
        });
        document.addEventListener('keydown', function (e) {
            if (e.key !== 'Escape') return;
            var accOpen = accPanel && !accPanel.hidden;
            var adminOpen = adminNav && adminNav.classList.contains('open');
            window.closeAccountMenu();
            closeAdminMenu();
            // Hand focus back to the button that opened the menu.
            if (accOpen && accBtn) accBtn.focus();
            else if (adminOpen && adminLink) adminLink.focus();
        });
        // Resizing across the phone breakpoint must not leave the rail hidden on its page.
        if (window.matchMedia) {
            var mq = window.matchMedia(PHONE_QUERY);
            if (mq.addEventListener) mq.addEventListener('change', syncAdminNav);
        }
        window.addEventListener('hashchange', syncAdminNav);
    }

    document.addEventListener('DOMContentLoaded', function () {
        initHeaderMenus();
        initTabbar();
        initScrollHide();
        initMorePage();
    });
})();
