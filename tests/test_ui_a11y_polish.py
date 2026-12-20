"""Static checks for batch 7 of the UI review: focus, skip link, alt text, help links, URL state."""
import os
import re
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")
STATIC = os.path.join(ROOT, "media_manager", "web", "static")


def _read(*parts):
    with open(os.path.join(STATIC, *parts)) as fh:
        return fh.read()


class TestFocusStyles(unittest.TestCase):
    def setUp(self):
        self.css = _read("css", "main.css")

    def test_global_focus_visible_ring_uses_accent(self):
        m = re.search(r"(?m)^:focus-visible\s*\{([^}]*)\}", self.css)
        self.assertIsNotNone(m, "no global :focus-visible rule")
        self.assertIn("var(--accent-color)", m.group(1))
        self.assertIn("outline", m.group(1))

    def test_search_inputs_keep_a_visible_focus_style(self):
        for selector in (r"\.modern-search-field", r"\.filter-bar \.search-input:focus"):
            for body in re.findall(selector + r"\s*\{([^}]*)\}", self.css):
                self.assertNotRegex(body, r"outline:\s*none", selector)

    def test_auth_button_is_themed(self):
        self.assertRegex(self.css, r"(?m)^#auth-action-btn\s*\{[^}]*var\(--")

    def test_dead_user_display_name_rules_removed(self):
        self.assertNotIn("#user-display-name .btn", self.css)
        self.assertNotIn("#user-display-name > span", self.css)

    def test_skip_link_style_shows_on_focus(self):
        self.assertIn(".skip-link:focus", self.css)


class TestSkipLink(unittest.TestCase):
    def test_skip_link_first_focusable_targets_main(self):
        html = _read("index.html")
        body = html[html.index("<body>"):]
        first = re.search(r"<(a|button|input|select|textarea)\b[^>]*>", body)
        self.assertIn('class="skip-link"', first.group(0))
        target = re.search(r'href="#([^"]+)"', first.group(0)).group(1)
        self.assertRegex(html, r'<main[^>]*id="%s"' % re.escape(target))


class TestImageAlt(unittest.TestCase):
    FILES = ("inventory.js", "media_detail.js", "my_requests.js", "calendar.js",
             "media_calendar_grid.js", "media_search.js", "utils.js")

    def test_every_img_template_has_alt(self):
        for name in self.FILES:
            js = _read("js", name)
            for m in re.finditer(r"<img\b", js):
                end = js.index(">", m.start())
                # skip over ${...} expressions that contain '>' (e.g. arrows) conservatively
                tag = js[m.start():end + 1]
                depth_tag = js[m.start():m.start() + 600]
                self.assertIn("alt=", depth_tag.split("\n")[0], f"{name}: {tag[:80]}")


class TestHelpLinks(unittest.TestCase):
    def test_help_links_use_location_origin(self):
        html = _read("index.html")
        help_view = html.split('id="view-help"')[1].split("</section>")[0]
        self.assertNotRegex(help_view, r"https?://[a-z0-9.-]+/#help")
        self.assertIn("data-origin-link", html)
        self.assertIn("location.origin", _read("js", "help.js"))


class TestHashState(unittest.TestCase):
    def test_hash_helpers_exist_and_router_uses_them(self):
        help_js = _read("js", "help.js")
        inv = _read("js", "inventory.js")
        html = _read("index.html")
        self.assertIn("window.parseHashQuery", help_js)
        self.assertIn("window.normaliseAppHash", help_js)
        self.assertIn("window.writeInventoryHash", inv)
        self.assertIn("window.restoreInventoryState", inv)
        self.assertIn("normaliseAppHash", html)
        self.assertIn("restoreInventoryState", html)

    def test_parse_app_hash_strips_query(self):
        help_js = _read("js", "help.js")
        self.assertRegex(help_js, r"indexOf\(\"\?\"\)|indexOf\('\?'\)")


class TestEscapeRestoresFocus(unittest.TestCase):
    def test_escape_returns_focus_to_opener(self):
        js = _read("js", "more.js")
        m = re.search(r"e\.key !== 'Escape'.*?\n\s*\}\);", js, re.S)
        self.assertIsNotNone(m)
        self.assertIn("focus()", m.group(0))

    def test_tab_out_closes_account_panel(self):
        self.assertIn("focusout", _read("js", "more.js"))

    def test_admin_nav_view_aware(self):
        self.assertIn("adminNavVisibleFor", _read("js", "more.js"))


if __name__ == "__main__":
    unittest.main()
