import os
import re
import unittest

from media_manager.web.app import STATIC_DIR


def _read(*parts):
    with open(os.path.join(STATIC_DIR, *parts), encoding="utf-8") as fh:
        return fh.read()


def _mobile_block(css):
    """Return the body of the first @media (max-width: 768px) block."""
    m = re.search(r"@media\s*\(max-width:\s*768px\)\s*\{", css)
    assert m, "no 768px media block"
    depth, i = 1, m.end()
    while depth and i < len(css):
        depth += {"{": 1, "}": -1}.get(css[i], 0)
        i += 1
    return css[m.end():i]


class TestDetailSheetHistory(unittest.TestCase):
    def setUp(self):
        self.js = _read("js", "media_detail.js")

    def test_handles_popstate_and_escape(self):
        self.assertIn("popstate", self.js)
        self.assertIn("'Escape'", self.js)
        self.assertIn("history.pushState", self.js)
        self.assertIn("window.closeMediaDetail", self.js)

    def test_locks_background_scroll(self):
        self.assertIn("documentElement.style.overflow", self.js)

    def test_navigate_to_closes_sheet(self):
        html = _read("index.html")
        body = html[html.index("function navigateTo("):]
        self.assertIn("closeMediaDetail", body[:600])


class TestMyRequestsCss(unittest.TestCase):
    def test_no_flex_on_my_request_card(self):
        css = _read("css", "main.css")
        for m in re.finditer(r"[^{}]*\.my-request-card\b[^{}]*\{([^}]*)\}", css):
            self.assertNotRegex(m.group(1), r"display:\s*flex", m.group(0))


class TestPlaybackTable(unittest.TestCase):
    def test_rows_set_data_label(self):
        self.assertIn("data-label", _read("js", "admin_playback.js"))

    def test_no_anywhere_wrap_in_playback_scroll(self):
        css = _read("css", "main.css")
        for m in re.finditer(r"[^{}]*\.playback-scroll[^{}]*\{([^}]*)\}", css):
            self.assertNotIn("overflow-wrap: anywhere", m.group(1).replace("overflow-wrap:anywhere", "overflow-wrap: anywhere"))
            self.assertNotIn("table-layout: fixed", m.group(1).replace("table-layout:fixed", "table-layout: fixed"))


class TestIosInputZoom(unittest.TestCase):
    def test_mobile_block_sets_16px_inputs(self):
        block = _mobile_block(_read("css", "main.css"))
        for sel in ("select", "textarea", ".search-input", ".select-input", ".modern-search-field"):
            self.assertRegex(block, re.escape(sel) + r"[^{}]*\{[^}]*font-size:\s*16px", sel)

    def test_viewport_does_not_block_zoom(self):
        html = _read("index.html")
        meta = re.search(r'<meta name="viewport"[^>]*>', html).group(0)
        self.assertNotIn("maximum-scale", meta)
        self.assertNotIn("user-scalable", meta)


class TestPhoneShell(unittest.TestCase):
    def setUp(self):
        self.html = _read("index.html")
        self.css = _read("css", "main.css")
        self.block = _mobile_block(self.css)
        self.js = _read("js", "more.js")

    def test_more_view_and_tab(self):
        self.assertIn('<section id="view-more"', self.html)
        self.assertRegex(self.html, r'<a href="#more" class="nav-item mobile-only" id="nav-more">')
        self.assertIn("/static/js/more.js", self.html)

    def test_more_page_content(self):
        for needle in ("theme-btn-pill", "openChangePasswordModal", "href=\"#help\"", "more-signout",
                       'href="#transcode"', 'href="#logs"', "more-version"):
            self.assertIn(needle, self.html, needle)

    def test_more_tab_hidden_on_desktop_shown_on_phone(self):
        self.assertRegex(self.css, r"\.mobile-only\s*\{\s*display:\s*none")
        self.assertRegex(self.block, r"\.mobile-only[^{}]*\{[^}]*display:\s*flex")

    def test_more_tab_hidden_on_desktop_beats_nav_item_display(self):
        # .nav-item sets display:inline-flex later in the file; the desktop hide must win.
        self.assertRegex(self.css, r"\.nav-item\.mobile-only\s*\{\s*display:\s*none")

    def test_phone_main_content_does_not_break_sticky_top_bar(self):
        # overflow-x:hidden makes .main-content a scroll container, so position:sticky never sticks.
        m = re.search(r"\.main-content\s*\{([^}]*)\}", self.block)
        self.assertIsNotNone(m)
        self.assertNotIn("overflow-x: hidden", m.group(1))

    def test_admin_group_stacks_vertically(self):
        # auth.js sets inline display:flex on .admin-only, which would lay the group out as a row.
        self.assertRegex(self.css, r"\.more-group\s*\{[^}]*flex-direction:\s*column")

    def test_more_js_uses_parse_api_json(self):
        self.assertNotIn("res.json()", self.js)
        self.assertIn("parseApiJson", self.js)

    def test_phone_hides_extras(self):
        for sel in ("#nav-help", "#nav-admin", ".shelf-tools", "#top-search", "#admin-nav", ".shelf-brand"):
            self.assertRegex(self.block, re.escape(sel) + r"[^{}]*\{[^}]*display:\s*none", sel)

    def test_tabbar_height_variable(self):
        self.assertRegex(self.css, r":root\s*\{[^}]*--tabbar-h:\s*56px")
        self.assertRegex(self.block, r"\.main-content\s*\{[^}]*padding[^;]*var\(--tabbar-h\)")
        self.assertNotIn("7rem", self.block)
        self.assertNotIn("3.5rem", self.block)
        self.assertNotIn(":has(.shelf-subnav", self.css)

    def test_subnav_not_fixed_on_phone(self):
        m = re.search(r"\.shelf-subnav\s*\{([^}]*)\}", self.block)
        self.assertTrue(m)
        self.assertNotIn("fixed", m.group(1))

    def test_top_header_sticky_and_hides(self):
        self.assertRegex(self.block, r"\.top-header\s*\{[^}]*position:\s*sticky")
        self.assertRegex(self.block, r"body\.shell-hidden\s+\.top-header[^{}]*\{[^}]*translateY\(-100%\)")
        self.assertIn("prefers-reduced-motion", self.css)

    def test_more_js_scroll_and_tabbar(self):
        self.assertIn("shell-hidden", self.js)
        self.assertIn("classList.add('shell-hidden')", self.js.replace('"', "'"))
        self.assertIn("classList.remove('shell-hidden')", self.js.replace('"', "'"))
        self.assertIn("requestAnimationFrame", self.js)
        self.assertIn("passive", self.js)
        self.assertIn("max-width: 768px", self.js)
        self.assertIn("--tabbar-h", self.js)
        self.assertIn("ResizeObserver", self.js)
        self.assertIn("setTheme", self.js)

    def test_router_handles_more(self):
        body = self.html[self.html.index("function navigateTo("):]
        self.assertIn("more: 'More'", body)
        self.assertIn("nav-more", body)

    def test_dead_sidebar_rules_removed(self):
        for name in ("sidebar", "mobile-menu-toggle"):
            self.assertNotIn(name, self.html)
        self.assertNotRegex(self.css, r"\.(sidebar|sidebar-overlay|mobile-menu-toggle)\b(?!-)")

    def test_assets_cache_busted(self):
        self.assertNotIn("main.css?v=shelf11", self.html)


if __name__ == "__main__":
    unittest.main()
