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


if __name__ == "__main__":
    unittest.main()
