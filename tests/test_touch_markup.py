"""Static checks on view templates: no inline sizing on buttons, labelled H.265 inputs."""
import os
import re
import unittest

STATIC = os.path.join(os.path.dirname(__file__), "..", "media_manager", "web", "static")
FILES = ("index.html", "js/duplicates.js", "js/inventory.js", "js/admin_integrations.js")


def read(rel):
    with open(os.path.join(STATIC, rel), encoding="utf-8") as f:
        return f.read()


class TestTouchMarkup(unittest.TestCase):
    def test_no_inline_button_sizing(self):
        pat = re.compile(r"<button\b[^>]*style=\"[^\"]*(?:font-size|padding)\s*:", re.IGNORECASE)
        for rel in FILES:
            hits = pat.findall(read(rel))
            self.assertEqual(hits, [], f"{rel}: inline font-size/padding on a button")

    def test_no_inline_small_padding_override(self):
        for rel in FILES:
            self.assertNotRegex(read(rel), r"padding:\s*4px 10px;\s*font-size:\s*0\.75rem", rel)

    def test_no_inline_danger_outline(self):
        for rel in ("js/duplicates.js", "js/inventory.js", "js/media_detail.js"):
            self.assertNotIn("#f87171", read(rel), rel)

    def test_transcode_controls_are_labelled(self):
        src = read("js/transcode.js")
        tags = re.findall(r"<(?:input|select)\b[^>]*>", src)
        self.assertGreaterEqual(len(tags), 8)
        for tag in tags:
            self.assertIn("aria-label=", tag, tag)

    def test_index_inline_sizing_gone(self):
        self.assertNotRegex(read("index.html"), r"padding:\s*4px 10px;\s*font-size:\s*0\.75rem")

    def test_library_jump_to_letter_on_phones(self):
        html = read("index.html")
        self.assertRegex(html, r'<select id="inv-jump-letter"[^>]*aria-label="Jump to letter"')
        css = read("css/main.css")
        self.assertRegex(css, r"\.az-jump-strip \{ display: none !important; \}")
        self.assertNotIn("repeat(3, minmax(0, 1fr));\n        gap: 0.5rem", css)
        self.assertIn("document.getElementById('inv-jump-letter')", read("js/inventory.js"))


if __name__ == "__main__":
    unittest.main()
