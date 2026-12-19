"""Mobile phase 4: the app is installable (web app manifest, theme-color, safe areas)."""
import json
import os
import re
import struct
import unittest

from fastapi.testclient import TestClient

from media_manager.web.app import STATIC_DIR, app


def _read(*parts):
    with open(os.path.join(STATIC_DIR, *parts), encoding="utf-8") as fh:
        return fh.read()


def _png_size(path):
    with open(path, "rb") as fh:
        head = fh.read(24)
    assert head[:8] == b"\x89PNG\r\n\x1a\n", f"{path} is not a PNG"
    return struct.unpack(">II", head[16:24])


class TestManifestRoute(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.res = self.client.get("/manifest.webmanifest")

    def test_served_at_root_with_manifest_type(self):
        self.assertEqual(self.res.status_code, 200)
        self.assertTrue(self.res.headers["content-type"].startswith("application/manifest+json"))

    def test_opens_standalone_from_root(self):
        m = self.res.json()
        self.assertEqual(m["display"], "standalone")
        self.assertEqual(m["start_url"], "/")
        self.assertEqual(m["scope"], "/")
        self.assertEqual(m["name"], "Media Manager")
        self.assertTrue(m["short_name"])

    def test_colors_match_dark_palette(self):
        m = self.res.json()
        self.assertEqual(m["background_color"].lower(), "#1a1714")
        self.assertEqual(m["theme_color"].lower(), "#1a1714")

    def test_icons_exist_with_declared_sizes(self):
        icons = self.res.json()["icons"]
        purposes = set()
        for icon in icons:
            self.assertTrue(icon["src"].startswith("/static/img/"), icon)
            path = os.path.join(STATIC_DIR, icon["src"][len("/static/"):])
            w, h = _png_size(path)
            self.assertEqual(icon["sizes"], f"{w}x{h}")
            self.assertEqual(icon["type"], "image/png")
            purposes.add(icon.get("purpose", "any"))
            # The icon itself is fetchable.
            self.assertEqual(self.client.get(icon["src"]).status_code, 200)
        sizes = {i["sizes"] for i in icons}
        self.assertIn("192x192", sizes)
        self.assertIn("512x512", sizes)
        self.assertIn("maskable", purposes)

    def test_manifest_file_is_valid_json(self):
        json.loads(_read("manifest.webmanifest"))


class TestIndexHead(unittest.TestCase):
    def setUp(self):
        self.html = _read("index.html")
        self.head = self.html.split("</head>")[0]

    def test_links_manifest(self):
        self.assertIn('<link rel="manifest" href="/manifest.webmanifest">', self.head)

    def test_theme_color_for_light_and_dark(self):
        metas = re.findall(r'<meta name="theme-color"[^>]*>', self.head)
        self.assertEqual(len(metas), 2)
        joined = " ".join(metas)
        self.assertIn('media="(prefers-color-scheme: light)"', joined)
        self.assertIn('content="#f3ecdf"', joined)
        self.assertIn('media="(prefers-color-scheme: dark)"', joined)
        self.assertIn('content="#1a1714"', joined)

    def test_ios_standalone_metas(self):
        self.assertIn('<meta name="apple-mobile-web-app-capable" content="yes">', self.head)
        self.assertIn('<meta name="mobile-web-app-capable" content="yes">', self.head)
        self.assertIn(
            '<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">', self.head
        )
        self.assertIn('<meta name="apple-mobile-web-app-title" content="Media Manager">', self.head)

    def test_viewport_covers_notch(self):
        self.assertIn("viewport-fit=cover", self.head)


class TestThemeColorFollowsPicker(unittest.TestCase):
    def test_set_theme_updates_theme_color(self):
        js = _read("js", "theme.js")
        self.assertIn('meta[name="theme-color"]', js)
        self.assertIn("#f3ecdf", js)
        self.assertIn("#1a1714", js)
        body = js.split("function setTheme", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("syncThemeColor(", body)


class TestStandaloneSafeAreas(unittest.TestCase):
    def setUp(self):
        self.css = _read("css", "main.css")

    def test_status_bar_backdrop(self):
        # black-translucent puts content under the status bar; a fixed backdrop
        # the height of the top inset keeps the clock readable when the top bar hides.
        m = re.search(r"body::before\s*\{([^}]*)\}", self.css)
        self.assertTrue(m, "no body::before status-bar backdrop")
        rule = m.group(1)
        self.assertIn("position: fixed", rule)
        self.assertIn("env(safe-area-inset-top", rule)
        self.assertIn("var(--bg-primary)", rule)

    def test_desktop_bar_pads_top_and_sides(self):
        m = re.search(r"\n\.shelf-bar\s*\{([^}]*)\}", self.css)
        rule = m.group(1)
        self.assertIn("env(safe-area-inset-top", rule)
        self.assertIn("env(safe-area-inset-left", rule)
        self.assertIn("env(safe-area-inset-right", rule)

    def test_phone_tab_bar_pads_sides(self):
        from tests.test_mobile_shell import _all_mobile_blocks

        phone = _all_mobile_blocks(self.css)
        m = re.search(r"\.shelf-nav\s*\{([^}]*position:\s*fixed[^}]*)\}", phone)
        self.assertTrue(m)
        self.assertIn("env(safe-area-inset-left", m.group(1))
        self.assertIn("env(safe-area-inset-right", m.group(1))


if __name__ == "__main__":
    unittest.main()
