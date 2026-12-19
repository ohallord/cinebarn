"""WCAG AA contrast for the design tokens in main.css, parsed from the file.

Text needs 4.5:1, UI components (badge fills, borders of controls) 3:1.
"""
import os
import re
import unittest

CSS = os.path.join(os.path.dirname(__file__), "..", "media_manager", "web", "static", "css", "main.css")


def _block(css, selector):
    m = re.search(re.escape(selector) + r"\s*\{(.*?)\n\}", css, re.DOTALL)
    assert m, selector
    return dict(re.findall(r"(--[\w-]+)\s*:\s*(#[0-9a-fA-F]{6})\s*;", m.group(1)))


def _lum(hex_color):
    rgb = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def ratio(a, b):
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def themes():
    with open(CSS, encoding="utf-8") as f:
        css = f.read()
    dark = _block(css, ":root")
    light = dict(dark)
    light.update(_block(css, '[data-theme="light"]'))
    return {"dark": dark, "light": light}


def badge_pairs():
    """(selector, background token, text colour or token) for every .badge-* rule."""
    with open(CSS, encoding="utf-8") as f:
        css = f.read()
    pairs = []
    for sel, body in re.findall(r"^(\.badge-[\w-]+)\s*\{([^}]*)\}", css, re.MULTILINE):
        bg = re.search(r"background-color:\s*var\((--[\w-]+)\)", body)
        fg = re.search(r"(?<![\w-])color:\s*(#[0-9a-fA-F]{3,6}|var\(--[\w-]+\))", body)
        if bg and fg:
            pairs.append((sel, bg.group(1), fg.group(1)))
    return pairs


STATUSES = ("pending", "approved", "declined", "available")


class TestThemeContrast(unittest.TestCase):
    def test_status_tokens_defined_in_both_themes(self):
        for name, t in themes().items():
            for s in STATUSES:
                self.assertIn(f"--status-{s}", t, f"{name}: --status-{s}")
            self.assertIn("--status-on", t, name)
            self.assertIn("--on-accent", t, name)

    def test_text_on_backgrounds(self):
        for name, t in themes().items():
            for bg in ("--bg-primary", "--bg-secondary"):
                for fg in ("--text-primary", "--text-secondary", "--accent-color"):
                    r = ratio(t[fg], t[bg])
                    self.assertGreaterEqual(r, 4.5, f"{name}: {fg} on {bg} = {r:.2f}")

    def test_text_on_accent(self):
        for name, t in themes().items():
            r = ratio(t["--on-accent"], t["--accent-color"])
            self.assertGreaterEqual(r, 4.5, f"{name}: on-accent = {r:.2f}")

    def test_status_badges(self):
        for name, t in themes().items():
            for s in STATUSES:
                fill = t[f"--status-{s}"]
                text = ratio(t["--status-on"], fill)
                self.assertGreaterEqual(text, 4.5, f"{name}: label on {s} = {text:.2f}")
                for bg in ("--bg-primary", "--bg-secondary"):
                    ui = ratio(fill, t[bg])
                    self.assertGreaterEqual(ui, 3.0, f"{name}: {s} fill on {bg} = {ui:.2f}")

    def test_every_badge_pair_reaches_aa(self):
        pairs = badge_pairs()
        self.assertGreaterEqual(len(pairs), 8)
        for name, t in themes().items():
            for sel, bg, fg in pairs:
                if fg.startswith("var("):
                    fg = t[fg[4:-1]]
                elif len(fg) == 4:
                    fg = "#" + "".join(c * 2 for c in fg[1:])
                r = ratio(fg, t[bg])
                self.assertGreaterEqual(r, 4.5, f"{name}: {sel} text on {bg} = {r:.2f}")

    def test_status_colours_are_distinct(self):
        for name, t in themes().items():
            fills = [t[f"--status-{s}"] for s in STATUSES]
            self.assertEqual(len(set(fills)), len(fills), name)


if __name__ == "__main__":
    unittest.main()
