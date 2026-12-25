"""Static checks for the grouped admin navigation, Modules page and feature-flag cleanup."""
import os
import re
import unittest

STATIC = os.path.join(os.path.dirname(__file__), "..", "media_manager", "web", "static")

GROUPS = {
    "People": ["users", "requests-admin"],
    "Library care": ["duplicates", "cleanup", "transcode"],
    "Connections": ["admin", "paths", "playback", "downloads"],
    "System": ["modules", "logs"],
}


def _read(*parts):
    with open(os.path.join(STATIC, *parts), encoding="utf-8") as fh:
        return fh.read()


def _media_blocks(css, query):
    """Bodies of every @media block whose query text is exactly `query`."""
    out = []
    for m in re.finditer(r"@media\s*\(" + re.escape(query) + r"\)\s*\{", css):
        depth, i = 1, m.end()
        while depth and i < len(css):
            depth += {"{": 1, "}": -1}.get(css[i], 0)
            i += 1
        out.append(css[m.end():i])
    return out


def _admin_nav(html):
    return re.search(r'<nav class="shelf-subnav"[^>]*id="admin-nav".*?</nav>', html, re.DOTALL).group(0)


class TestAdminGroups(unittest.TestCase):
    def setUp(self):
        self.html = _read("index.html")
        self.auth = _read("js", "auth.js")
        self.nav = _admin_nav(self.html)

    def _groups(self):
        found = {}
        for m in re.finditer(r'<div class="subnav-group"[^>]*data-group-label="([^"]+)"[^>]*>(.*?)</div>', self.nav, re.DOTALL):
            found[m.group(1)] = re.findall(r'href="#([a-z-]+)"', m.group(2))
        return found

    def test_four_named_groups_with_expected_pages(self):
        self.assertEqual(self._groups(), GROUPS)

    def test_every_admin_view_in_exactly_one_group(self):
        views = re.search(r"ADMIN_ONLY_VIEWS = \[([^\]]*)\]", self.auth).group(1)
        listed = re.findall(r"'([^']+)'", views)
        flat = [v for pages in self._groups().values() for v in pages]
        for view in listed:
            self.assertEqual(flat.count(view), 1, view)
        self.assertEqual(sorted(set(flat) - set(listed)), ["requests-admin"])
        self.assertEqual(len(flat), len(set(flat)))

    def test_feature_gated_links_keep_their_flag(self):
        for view, flag in (("playback", "playback"), ("downloads", "downloads"), ("duplicates", "cleanup"),
                           ("cleanup", "cleanup"), ("transcode", "transcode")):
            tag = re.search(r'<a [^>]*href="#%s"[^>]*>' % view, self.nav).group(0)
            self.assertIn('data-feature="%s"' % flag, tag)

    def test_header_has_one_admin_entry_and_account_menu(self):
        self.assertIn('id="nav-admin"', self.html)
        self.assertIn('id="account-menu-btn"', self.html)
        self.assertIn('id="account-menu-panel"', self.html)
        panel = self.html[self.html.index('id="account-menu-panel"'):]
        panel = panel[:panel.index("</header>")]
        for ident in ("theme-btn-light", "theme-btn-dark", "theme-btn-system", "auth-action-btn", "app-version"):
            self.assertIn(ident, panel)


class TestPhoneAdminNav(unittest.TestCase):
    def setUp(self):
        self.css = _read("css", "main.css")
        self.phone = "\n".join(_media_blocks(self.css, "max-width: 700px"))

    def test_phone_does_not_hide_admin_nav(self):
        for m in re.finditer(r"([^{}]*)\{([^}]*)\}", self.phone):
            if "#admin-nav" in m.group(1) and "subnav-group" not in m.group(1):
                self.assertNotRegex(m.group(2), r"display:\s*none", m.group(0))
        self.assertRegex(self.phone, r"#admin-nav:not\(\[hidden\]\)\s*\{[^}]*display:\s*flex")

    def test_phone_chips_scroll_horizontally(self):
        self.assertRegex(self.phone, r"\.subnav-group[^{]*\{[^}]*(overflow-x:\s*auto|flex-wrap:\s*nowrap)")

    def test_more_tab_and_approvals_chip_have_badges(self):
        html = _read("index.html")
        tab = re.search(r'<a [^>]*id="nav-more"[^>]*>.*?</a>', html, re.DOTALL).group(0)
        self.assertIn("requests-admin-badge-tab", tab)
        self.assertIn("requests-admin-badge-chip", _admin_nav(html))
        js = _read("js", "requests-admin.js")
        self.assertIn("requests-admin-badge-tab", js)
        self.assertIn("requests-admin-badge-chip", js)


class TestBreakpoint(unittest.TestCase):
    def test_phone_breakpoint_is_700_in_one_place(self):
        css = _read("css", "main.css")
        self.assertNotIn("max-width: 768px", css)
        shell = [m for m in re.finditer(r"@media\s*\(max-width:\s*700px\)\s*\{\s*\.main-content", css)]
        self.assertEqual(len(shell), 1)

    def test_js_matches_the_same_breakpoint(self):
        for name in os.listdir(os.path.join(STATIC, "js")):
            if name.endswith(".js"):
                self.assertNotIn("max-width: 768px", _read("js", name), name)


class TestModulesPage(unittest.TestCase):
    def setUp(self):
        self.html = _read("index.html")

    def test_modules_view_is_admin_only(self):
        self.assertIn('<section id="view-modules"', self.html)
        views = re.search(r"ADMIN_ONLY_VIEWS = \[([^\]]*)\]", _read("js", "auth.js")).group(1)
        self.assertIn("'modules'", views)
        self.assertRegex(self.html, r'<a [^>]*href="#modules"[^>]*id="nav-modules"[^>]*>Modules</a>')
        self.assertIn("viewId === 'modules'", self.html)
        self.assertIn("loadAdminFeatures", self.html[self.html.index("viewId === 'modules'"):][:200])

    def test_setup_no_longer_holds_modules_card(self):
        setup = self.html[self.html.index('<section id="view-admin"'):self.html.index('<section id="view-modules"')]
        self.assertNotIn("admin-features-list", setup)
        self.assertNotIn("Optional modules", setup)
        modules = self.html[self.html.index('<section id="view-modules"'):]
        self.assertIn("admin-features-list", modules[:modules.index("</section>")])

    def test_setup_leads_with_connections(self):
        setup = self.html[self.html.index('<section id="view-admin"'):self.html.index('<section id="view-modules"')]
        self.assertLess(setup.index("<h3>Connections</h3>"), setup.index("Host watcher"))


class TestFeatureFlagsDriveUi(unittest.TestCase):
    def test_library_play_badges_check_flag(self):
        inv = _read("js", "inventory.js")
        for m in re.finditer(r"renderPlaybackBadge\(", inv):
            self.assertIn("featureEnabled('playback')", inv[max(0, m.start() - 160):m.start()])

    def test_help_topics_are_gated(self):
        html = _read("index.html")
        help_view = html[html.index('<section id="view-help"'):html.index('<section id="view-logs"')]
        self.assertIn("data-feature=", re.search(r'<article id="help-redownload"[^>]*>', help_view).group(0))
        self.assertIn("data-feature=", re.search(r'<a [^>]*href="#help/redownload"[^>]*>', help_view).group(0))
        # Admin-only help (where the admin pages are, Duplicates, Downloads) is hidden from plain users.
        self.assertGreaterEqual(help_view.count("data-help-admin"), 3)
        self.assertRegex(help_view, r'data-help-admin[^>]*data-feature="cleanup"|data-feature="cleanup"[^>]*data-help-admin')
        self.assertIn("data-help-admin", _read("js", "auth.js"))

    def test_setup_hides_sabnzbd_when_downloads_off(self):
        js = _read("js", "admin_integrations.js")
        self.assertIn("featureEnabled('downloads')", js)

    def test_works_best_with_hides_disabled_deps(self):
        js = _read("js", "admin_features.js")
        self.assertIn("featureEnabled(d)", js)


class TestAdminRailFixed(unittest.TestCase):
    """Regression tests for the hidden Admin rail bug (fix-admin-rail-hidden)."""

    def setUp(self):
        self.html = _read("index.html")
        self.css = _read("css", "main.css")
        self.desktop = "\n".join(_media_blocks(self.css, "min-width: 701px"))

    def test_navigate_to_toggles_open_on_admin_pages(self):
        """navigateTo() must use classList.toggle('open', …) not classList.remove('open')."""
        # Must NOT unconditionally remove 'open'
        self.assertNotIn("adminNav.classList.remove('open')", self.html,
                         "navigateTo still calls classList.remove('open') unconditionally")
        # Must toggle 'open' from the same boolean used for hidden
        self.assertIn("classList.toggle('open'", self.html,
                      "navigateTo does not call classList.toggle('open', …)")

    def test_desktop_rail_does_not_overlay_content(self):
        """@media (min-width: 701px) must push .main-content right when the rail is open."""
        self.assertRegex(
            self.desktop,
            r"#admin-nav\.open\s*~\s*\.main-content\s*\{[^}]*margin-left\s*:\s*15rem",
            "@media (min-width: 701px) missing '#admin-nav.open ~ .main-content { margin-left: 15rem }'"
        )


if __name__ == "__main__":
    unittest.main()
