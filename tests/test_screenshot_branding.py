"""Doc-site screenshots must come from a capture run that showed the current name.

The screenshot capture script records the header brand and a hash of every
PNG it writes, so a hand-copied or pre-rename image fails here.
"""
import hashlib
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHOTS = ROOT / "docs" / "screenshots"


class TestScreenshotBranding(unittest.TestCase):
    def test_screenshots_show_the_current_app_name(self):
        name = re.search(r"^site_name: (.+)$", (ROOT / "mkdocs.yml").read_text(), re.M).group(1)
        manifest = json.loads((SHOTS / "manifest.json").read_text())
        self.assertEqual(manifest["brand"], name)
        actual = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in SHOTS.glob("*.png")}
        self.assertEqual(manifest["files"], actual)
