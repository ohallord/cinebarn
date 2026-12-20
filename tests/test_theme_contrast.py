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


def _css():
    with open(CSS, encoding="utf-8") as f:
        return f.read()


def rule_prop(selector, prop):
    """Value of `prop` in the last rule for exactly `selector` that sets it."""
    found = None
    for m in re.finditer(r"(?:^|[\s,}])" + re.escape(selector) + r"\s*\{([^}]*)\}", _css()):
        v = re.search(r"(?<![\w-])" + re.escape(prop) + r":\s*([^;]+);", m.group(1))
        if v:
            found = v.group(1).strip()
    return found


def resolve(value, theme):
    if value is None:
        return None
    m = re.fullmatch(r"var\((--[\w-]+)\)", value)
    return theme[m.group(1)] if m else value


# (selector, text property, fill token or None for the page backgrounds)
ACCENT_FILLED = (".shelf-subnav .nav-item.active", ".theme-btn.active", ".theme-btn-pill.active",
                 ".inv-pill.active", ".step-pill.active")
TEXT_ON_PAGE = (".btn-danger-quiet", ".src-tag-plex", ".src-tag-emby", ".src-tag-jellyfin",
                ".log-lvl-error", ".log-lvl-warning", ".log-lvl-info", ".link-action",
                ".step-pill")
FILLED_BADGES = ((".free-badge-ok", "--status-available"), (".free-badge-low", "--status-pending"),
                 (".free-badge-crit", "--status-declined"))


class TestTouchContrastPairs(unittest.TestCase):
    def test_active_pills_use_on_accent(self):
        for sel in ACCENT_FILLED:
            self.assertEqual(rule_prop(sel, "color"), "var(--on-accent)", sel)
            for name, t in themes().items():
                r = ratio(t["--on-accent"], t["--accent-color"])
                self.assertGreaterEqual(r, 4.5, f"{name}: {sel} = {r:.2f}")

    def test_danger_button_pair(self):
        self.assertEqual(rule_prop(".btn-danger", "background-color"), "var(--danger-bg)")
        self.assertEqual(rule_prop(".btn-danger", "color"), "var(--danger-on)")
        for name, t in themes().items():
            r = ratio(t["--danger-on"], t["--danger-bg"])
            self.assertGreaterEqual(r, 4.5, f"{name}: btn-danger = {r:.2f}")

    def test_text_pairs_on_page_backgrounds(self):
        for sel in TEXT_ON_PAGE:
            raw = rule_prop(sel, "color")
            self.assertIsNotNone(raw, f"{sel} has no colour rule")
            for name, t in themes().items():
                fg = resolve(raw, t)
                for bg in ("--bg-primary", "--bg-secondary"):
                    r = ratio(fg, t[bg])
                    self.assertGreaterEqual(r, 4.5, f"{name}: {sel} on {bg} = {r:.2f}")

    def test_free_space_badges(self):
        for sel, fill in FILLED_BADGES:
            self.assertEqual(rule_prop(sel, "background-color"), f"var({fill})", sel)
            for name, t in themes().items():
                r = ratio(resolve(rule_prop(sel, "color"), t), t[fill])
                self.assertGreaterEqual(r, 4.5, f"{name}: {sel} = {r:.2f}")

    def test_no_hardcoded_accent_text_colour(self):
        css = re.sub(r"/\*.*?\*/", "", _css(), flags=re.DOTALL)
        bad = []
        for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
            sel, body = m.group(1).strip(), m.group(2)
            if not re.search(r"background(?:-color)?:\s*var\(--accent-(?:color|light)\)", body):
                continue
            fg = re.search(r"(?<![\w-])color:\s*([^;]+);", body)
            if fg and not fg.group(1).strip().startswith("var("):
                bad.append(f"{sel}: {fg.group(1).strip()}")
        self.assertEqual(bad, [])

    def test_step_pill_checked_against_its_fill(self):
        fill = resolve(rule_prop(".step-pill.active", "background"), themes()["dark"])
        self.assertIsNotNone(fill)
        self.assertEqual(rule_prop(".step-pill.active", "background"), "var(--accent-color)")
        for name, t in themes().items():
            r = ratio(resolve(rule_prop(".step-pill", "color"), t), t["--bg-secondary"])
            self.assertGreaterEqual(r, 4.5, f"{name}: .step-pill = {r:.2f}")
            r = ratio(t["--on-accent"], t["--accent-color"])
            self.assertGreaterEqual(r, 4.5, f"{name}: .step-pill.active = {r:.2f}")


def _media_block(header_part):
    css = _css()
    for m in re.finditer(r"@media[^{]*\{", css):
        if header_part in m.group(0):
            depth, i = 1, m.end()
            while depth:
                depth += {"{": 1, "}": -1}.get(css[i], 0)
                i += 1
            return css[m.end():i - 1]
    raise AssertionError(header_part)


class TestTouchTargets(unittest.TestCase):
    SELECTORS = (".btn", ".btn-sm", ".shelf-subnav .nav-item", ".theme-btn-pill", ".theme-btn",
                 ".help-toc a", ".setup-checklist li", ".poster-tile-title")

    def test_touch_min_token(self):
        self.assertRegex(_css(), r":root\s*\{[^}]*--touch-min:\s*44px;")

    def test_phone_block_enforces_minimum(self):
        block = _media_block("max-width: 700px), (pointer: coarse")
        for sel in self.SELECTORS:
            m = re.search(r"(?:^|[\s,}])" + re.escape(sel) + r"\s*(?:,[^{]*)?\{([^}]*)\}", block)
            self.assertTrue(m, f"{sel} missing from the phone/touch block")
            self.assertRegex(m.group(1), r"min-height:\s*var\(--touch-min\)", sel)


if __name__ == "__main__":
    unittest.main()
