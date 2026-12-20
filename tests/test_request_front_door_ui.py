"""Plain users see request wording and no host data (static checks; no JS runtime in CI)."""
import os
import re
import unittest

STATIC = os.path.join(os.path.dirname(__file__), "..", "media_manager", "web", "static")


def _read(*parts):
    with open(os.path.join(STATIC, *parts), encoding="utf-8") as fh:
        return fh.read()


class TestLibraryCardsAdminGate(unittest.TestCase):
    def setUp(self):
        self.js = _read("js", "inventory.js")

    def test_delete_and_path_are_inside_admin_branch(self):
        for needle in ("deleteSingleDuplicateItem(this.dataset.id", "<b>Path:</b>", "Delete File", "Score:"):
            self.assertIn(needle, self.js)
            idx = self.js.index(needle)
            before = self.js[:idx]
            # the nearest template gate before the needle must be an admin check
            self.assertRegex(before[-1500:], r"isAdmin\s*\?\s*`[^`]*$", needle)

    def test_admin_flag_comes_from_isadminuser(self):
        self.assertRegex(self.js, r"const isAdmin = [^;]*isAdminUser\(\)")


class TestRequestFlowPlainUserCopy(unittest.TestCase):
    def setUp(self):
        self.js = _read("js", "media_search.js")
        m = re.search(r"// admin-copy:start(.*?)// admin-copy:end", self.js, re.S)
        self.assertIsNotNone(m, "admin-only copy must sit in a marked block")
        self.outside = self.js.replace(m.group(0), "")

    def test_no_admin_wording_outside_admin_block(self):
        for word in ("Radarr", "Sonarr", "Grab now", "confirm(", "Add another", "Quality profile"):
            self.assertNotIn(word, self.outside, word)

    def test_request_wording_and_view_link(self):
        self.assertIn("Request", self.outside)
        self.assertIn("#my-requests", self.outside)

    def test_search_again_needs_manage_requests(self):
        self.assertRegex(self.js, r"hasPermission\(4\)")

    def test_index_type_toggle_has_no_arr_names(self):
        html = _read("index.html")
        tag = re.search(r'id="search-tab-movie".*?id="search-tab-tv".*?</button>', html, re.S).group(0)
        self.assertNotIn("Radarr", tag)
        self.assertNotIn("Sonarr", tag)
