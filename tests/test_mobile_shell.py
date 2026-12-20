import os
import re
import unittest

from media_manager.web.app import STATIC_DIR


def _read(*parts):
    with open(os.path.join(STATIC_DIR, *parts), encoding="utf-8") as fh:
        return fh.read()


def _mobile_block(css):
    """Return the body of the first @media (max-width: 700px) block."""
    m = re.search(r"@media\s*\(max-width:\s*700px\)\s*\{", css)
    assert m, "no 700px media block"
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
        for sel in ("#nav-help", "#nav-admin", ".shelf-tools", "#top-search", ".shelf-brand"):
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
        self.assertIn("max-width: 700px", self.js)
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


def _all_mobile_blocks(css):
    """Concatenate the bodies of every @media (max-width: 700px) block."""
    out = []
    for m in re.finditer(r"@media\s*\(max-width:\s*700px\)\s*\{", css):
        depth, i = 1, m.end()
        while depth and i < len(css):
            depth += {"{": 1, "}": -1}.get(css[i], 0)
            i += 1
        out.append(css[m.end():i])
    return "\n".join(out)


def _desktop_css(css):
    """CSS with every @media block removed: what a >700px browser applies."""
    out, i = [], 0
    for m in re.finditer(r"@media[^{]*\{", css):
        if m.start() < i:
            continue
        out.append(css[i:m.start()])
        depth, j = 1, m.end()
        while depth and j < len(css):
            depth += {"{": 1, "}": -1}.get(css[j], 0)
            j += 1
        i = j
    out.append(css[i:])
    return "".join(out)


class TestLibraryPhoneGrid(unittest.TestCase):
    def setUp(self):
        self.css = _read("css", "main.css")
        self.phone = _all_mobile_blocks(self.css)

    def test_two_column_grid_on_phones(self):
        self.assertRegex(self.phone, r"\.inventory-grid[^{}]*\{[^}]*grid-template-columns:\s*repeat\(2,")
        self.assertNotRegex(self.phone, r"\.inventory-grid[^{}]*\{[^}]*grid-template-columns:\s*repeat\(3,")
        small = re.search(r"@media\s*\(max-width:\s*420px\)\s*\{(.*?)\n\}", self.css, re.S).group(1)
        m = re.search(r"\.inventory-grid[^{}]*\{([^}]*)\}", small)
        if m and "grid-template-columns" in m.group(1):
            self.assertIn("repeat(2,", m.group(1))

    def test_desktop_grid_unchanged(self):
        desk = _desktop_css(self.css)
        self.assertNotIn("inv-filter-sheet", desk.replace(".inv-filter-sheet[hidden]", ""))


class TestLibraryFilterSheet(unittest.TestCase):
    def setUp(self):
        self.html = _read("index.html")
        self.js = _read("js", "inventory.js")
        self.css = _read("css", "main.css")
        self.phone = _all_mobile_blocks(self.css)
        start = self.html.index('<section id="view-inventory"')
        self.view = self.html[start:self.html.index("</section>", start)]

    def test_chip_and_sheet_markup(self):
        self.assertIn('id="inv-filter-chip"', self.view)
        self.assertRegex(self.view, r'id="inv-filter-chip"[^>]*class="[^"]*mobile-only')
        self.assertIn('id="inv-filter-sheet"', self.view)
        self.assertRegex(self.view, r'id="inv-filter-sheet"[^>]*role="dialog"')
        self.assertRegex(self.view, r'id="inv-filter-sheet"[^>]*hidden')
        for needle in ('data-inv-res=""', 'data-inv-res="4K"', 'data-inv-res="1080p"', 'data-inv-res="720p"',
                       'data-inv-res="SD"', 'data-inv-sort="title"', 'data-inv-sort="added"',
                       'data-inv-sort="size"', 'data-inv-sort="quality"', 'id="inv-sheet-guide"'):
            self.assertIn(needle, self.view, needle)

    def test_chip_hidden_on_desktop(self):
        # mobile-only is display:none outside the phone block.
        self.assertRegex(_desktop_css(self.css), r"\.mobile-only\s*\{\s*display:\s*none")

    def test_phone_hides_inline_filters(self):
        for sel in ("#filter-resolution", "#scoring-guide-inv", ".az-jump-strip-horizontal"):
            self.assertRegex(self.phone, re.escape(sel) + r"[^{}]*\{[^}]*display:\s*none", sel)

    def test_chip_label_shows_active_filters(self):
        self.assertIn("updateFilterChip", self.js)
        self.assertIn("Filter \u00b7 ", self.js)

    def test_sort_sent_to_api(self):
        self.assertIn("selectedSort", self.js)
        self.assertIn("&sort=", self.js)

    def test_sheet_closes_like_detail_sheet(self):
        for needle in ("history.pushState", "popstate", "'Escape'", "closeInvFilterSheet",
                       "documentElement.style.overflow"):
            self.assertIn(needle, self.js, needle)

    def test_sheet_is_bottom_sheet_on_phone(self):
        self.assertRegex(self.phone, r"\.inv-filter-sheet[^{}]*\{[^}]*position:\s*fixed")
        self.assertRegex(self.phone, r"\.inv-filter-sheet[^{}]*\{[^}]*bottom:\s*0")

    def test_close_on_route_change(self):
        body = self.html[self.html.index("function navigateTo("):]
        self.assertIn("closeInvFilterSheet", body[:900])


class TestLibraryEdgeIndex(unittest.TestCase):
    def setUp(self):
        self.css = _read("css", "main.css")
        self.phone = _all_mobile_blocks(self.css)
        self.js = _read("js", "inventory.js")

    def test_edge_strip_hidden_on_phone_in_favour_of_jump_select(self):
        body = " ".join(re.findall(r"(?<![-\w])\.az-jump-strip\s*\{([^}]*)\}", self.phone))
        self.assertRegex(body, r"display:\s*none\s*!important")
        self.assertIn("inv-jump-letter", _read("index.html"))

    def test_jump_select_uses_the_letter_filter(self):
        m = re.search(r"getElementById\('inv-jump-letter'\)\?*\.addEventListener\('change',(.*?)\n    \}\);",
                      self.js, re.DOTALL)
        self.assertTrue(m, "no change handler on #inv-jump-letter")
        body = m.group(1)
        self.assertIn("dataset.letter", body)
        self.assertIn("az-letter-btn", body)
        self.assertRegex(body, r"\.click\(\)")
        self.assertRegex(self.js, r"selectedLetter\s*=")
        self.assertNotIn("touchmove", self.js)


class TestInventorySortApi(unittest.TestCase):
    def test_sort_param_is_validated(self):
        src = open(os.path.join(os.path.dirname(STATIC_DIR), "api", "inventory.py"), encoding="utf-8").read()
        self.assertIn("sort:", src)
        for key in ('"title"', '"added"', '"size"', '"quality"'):
            self.assertIn(key, src, key)


class TestHeroCollapse(unittest.TestCase):
    def setUp(self):
        self.phone = _all_mobile_blocks(_read("css", "main.css"))
        self.search_js = _read("js", "media_search.js")

    def test_hero_text_hidden_on_phone(self):
        for sel in ("#view-upcoming .search-hero-badge", "#view-arr-search .search-hero-subtitle",
                    "#view-upcoming .search-hero-title"):
            self.assertIn(sel, self.phone, sel)

    def test_upcoming_controls_one_row(self):
        self.assertRegex(self.phone, r"#view-upcoming \.search-hero-card[^{}]*\{[^}]*flex-wrap:\s*nowrap")
        self.assertRegex(self.phone, r"#view-upcoming \.search-hero-card[^{}]*\{[^}]*overflow-x:\s*auto")

    def test_search_controls_one_row(self):
        self.assertRegex(self.phone, r"#view-arr-search \.search-hero-card[^{}]*\{[^}]*flex-wrap:\s*nowrap")

    def test_results_scroll_into_view_on_phone(self):
        self.assertIn("scrollIntoView", self.search_js)
        self.assertIn("max-width: 700px", self.search_js)
        self.assertIn("prefers-reduced-motion", self.search_js)


class TestUserOverflowMenu(unittest.TestCase):
    def setUp(self):
        self.js = _read("js", "admin_users.js")
        cards = self.js.index("admin-user-cards-mobile")
        self.cards = self.js[cards:]
        self.table = self.js[:cards]

    def test_card_delete_in_overflow_menu(self):
        self.assertIn("user-overflow", self.cards)
        self.assertIn('aria-label="More actions', self.cards)
        menu = self.cards[self.cards.index("user-overflow"):]
        self.assertLess(menu.index("deleteUser("), menu.index("</details>"))
        # no full-size red Delete button on the card itself
        self.assertNotIn("btn btn-danger btn-sm", self.cards)

    def test_desktop_table_keeps_delete_button(self):
        # in-row destructive action uses the shared quiet danger style
        self.assertIn("btn btn-danger-quiet btn-sm", self.table)

    def test_delete_still_confirms(self):
        self.assertIn("du-confirm-btn", self.js)


class TestTouchTargets(unittest.TestCase):
    def setUp(self):
        self.phone = _all_mobile_blocks(_read("css", "main.css"))

    def test_touch_target_class(self):
        self.assertRegex(self.phone, r"\.touch-44[^{}]*\{[^}]*min-height:\s*44px")

    def test_buttons_tagged(self):
        self.assertIn("touch-44", _read("js", "trending.js"))
        self.assertRegex(_read("js", "admin_integrations.js"), r"removeMonitoredDirectory[^\n]*|touch-44")
        self.assertIn("touch-44", _read("js", "admin_integrations.js"))
        html = _read("index.html")
        self.assertRegex(html, r'class="btn btn-secondary touch-44" onclick="loadAdminDirectories\(\)"')
        self.assertRegex(html, r'class="btn btn-secondary touch-44" onclick="loadAdminPlayback\(\)"')
        self.assertIn('id="transcode-refresh-report" class="touch-44 link-action"', _read("js", "transcode.js"))

    def test_checkboxes_have_44px_label_target(self):
        self.assertRegex(self.phone, r'input\[type="checkbox"\][^{}]*\{[^}]*width:\s*24px\s*!important')
        self.assertRegex(self.phone, r'label:has\(input\[type="checkbox"\]\)[^{}]*\{[^}]*min-height:\s*44px')


class TestFindSearchPhoneWidth(unittest.TestCase):
    def setUp(self):
        self.phone = _all_mobile_blocks(_read("css", "main.css"))

    def test_submit_button_not_full_width_in_find(self):
        m = re.search(r"#view-arr-search \.search-submit-btn\s*\{([^}]*)\}", self.phone)
        self.assertTrue(m)
        self.assertIn("width: auto", m.group(1))
        self.assertIn("flex: none", m.group(1))

    def test_search_field_can_shrink(self):
        m = re.search(r"#view-arr-search \.modern-search-field\s*\{([^}]*)\}", self.phone)
        self.assertTrue(m)
        self.assertIn("min-width: 0", m.group(1))


if __name__ == "__main__":
    unittest.main()


class TestMobilePolish(unittest.TestCase):
    def setUp(self):
        self.css = _read("css", "main.css")
        self.phone = _all_mobile_blocks(self.css)
        self.detail_js = _read("js", "media_detail.js")

    def test_library_card_playback_line_hidden_despite_inline_style(self):
        # renderPlaybackBadge sets inline display:flex, so the phone rule must be !important
        m = re.search(r"\.inventory-grid \.media-card \.playback-badge[^{]*\{\s*display:\s*none\s*!important", self.phone)
        self.assertIsNotNone(m)

    def test_filter_bar_has_no_edge_index_padding(self):
        body = " ".join(re.findall(r"(?<![-\w])\.filter-bar\s*\{([^}]*)\}", self.phone))
        self.assertNotRegex(body, r"padding-right:\s*2[4-9]px")

    def test_coming_soon_pills_have_no_bottom_margin(self):
        body = " ".join(re.findall(r"#view-upcoming \.search-hero-card \.search-tabs-pills\s*\{([^}]*)\}", self.phone))
        self.assertRegex(body, r"margin:\s*0")

    def test_detail_sheet_has_delete_file_with_confirm(self):
        self.assertIn("deleteSingleDuplicateItem", self.detail_js)
        self.assertIn("media-detail-delete-file", self.detail_js)
        self.assertIn("data-id", self.detail_js)
