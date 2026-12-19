"""The product is called Reelhouse. Guards the user-visible name and brand assets."""
import json
import os
import re
import struct
import unittest
import xml.etree.ElementTree as ET

from media_manager.models import User
from media_manager.web.services.request_notify import build_email

ROOT = os.path.join(os.path.dirname(__file__), "..")
STATIC = os.path.join(ROOT, "media_manager", "web", "static")
PKG = os.path.join(ROOT, "media_manager")
OLD_NAME = re.compile(r"media\s+manager", re.IGNORECASE)

# Relative paths (under media_manager/) allowed to say "Media Manager".
# Keep this empty unless a file really needs the historical name.
OLD_NAME_ALLOWED = set()


def _read(*parts):
    with open(os.path.join(*parts), encoding="utf-8") as f:
        return f.read()


def _png_size(path):
    with open(path, "rb") as f:
        head = f.read(24)
    assert head[:8] == b"\x89PNG\r\n\x1a\n", path
    return struct.unpack(">II", head[16:24])


class TestReelhouseName(unittest.TestCase):
    def setUp(self):
        self.html = _read(STATIC, "index.html")

    def test_index_title_header_and_apple_title(self):
        self.assertRegex(self.html, r"<title>Reelhouse")
        self.assertRegex(self.html, r"<span>Reelhouse</span>")
        self.assertIn('<meta name="apple-mobile-web-app-title" content="Reelhouse">', self.html)
        self.assertIn("' · Reelhouse'", self.html)

    def test_manifest_names(self):
        m = json.loads(_read(STATIC, "manifest.webmanifest"))
        self.assertEqual(m["name"], "Reelhouse")
        self.assertEqual(m["short_name"], "Reelhouse")

    def test_no_old_name_in_user_visible_files(self):
        hits = []
        for base, _dirs, files in os.walk(STATIC):
            for fn in files:
                if not fn.endswith((".html", ".js", ".css", ".webmanifest", ".svg")):
                    continue
                path = os.path.join(base, fn)
                rel = os.path.relpath(path, PKG)
                if rel in OLD_NAME_ALLOWED:
                    continue
                for n, line in enumerate(_read(path).splitlines(), 1):
                    if OLD_NAME.search(line):
                        hits.append(f"{rel}:{n}")
        self.assertEqual(hits, [])

    def test_no_old_name_in_python_strings(self):
        hits = []
        for base, _dirs, files in os.walk(PKG):
            for fn in files:
                if not fn.endswith(".py"):
                    continue
                path = os.path.join(base, fn)
                rel = os.path.relpath(path, PKG)
                if rel in OLD_NAME_ALLOWED:
                    continue
                for n, line in enumerate(_read(path).splitlines(), 1):
                    if OLD_NAME.search(line):
                        hits.append(f"{rel}:{n}")
        self.assertEqual(hits, [])

    def test_request_email_uses_new_name(self):
        user = User(username="sam", first_name="Sam")
        subject, body = build_email({"title": "Heat", "media_type": "movie"}, user)
        self.assertIn("Reelhouse", body)
        self.assertNotRegex(subject + body, OLD_NAME)


class TestBrandAssets(unittest.TestCase):
    def test_png_icons_have_right_sizes(self):
        want = {
            "icon-192.png": (192, 192),
            "icon-512.png": (512, 512),
            "icon-maskable-512.png": (512, 512),
            "apple-touch-icon.png": (180, 180),
        }
        for name, size in want.items():
            self.assertEqual(_png_size(os.path.join(STATIC, "img", name)), size, name)

    @unittest.skipUnless(
        os.path.isdir(os.path.join(ROOT, ".publish", "overlay")),
        "brand overlay assets are not part of the snapshot the publish gate tests",
    )
    def test_header_images_are_960_wide(self):
        for name in ("header-light.png", "header-dark.png"):
            w, _h = _png_size(os.path.join(ROOT, ".publish", "overlay", "docs", "brand", name))
            self.assertEqual(w, 960, name)

    def test_logo_svg_parses_and_is_labelled(self):
        root = ET.parse(os.path.join(STATIC, "img", "logo.svg")).getroot()
        self.assertEqual(root.get("aria-label"), "Reelhouse")
        self.assertEqual(root.get("role"), "img")

    def test_wordmark_svg_parses_and_is_labelled(self):
        root = ET.parse(os.path.join(STATIC, "img", "logo-wordmark.svg")).getroot()
        self.assertEqual(root.get("aria-label"), "Reelhouse")
        self.assertEqual(root.get("role"), "img")


if __name__ == "__main__":
    unittest.main()
