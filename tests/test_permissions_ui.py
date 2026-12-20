"""Wiring checks for the requests-approval and permissions UI (no JS runtime in CI)."""
import os
import re
import unittest

STATIC = os.path.join(os.path.dirname(__file__), "..", "media_manager", "web", "static")


def _read(*parts):
    with open(os.path.join(STATIC, *parts)) as fh:
        return fh.read()


class TestRequestsAdminWiring(unittest.TestCase):
    def setUp(self):
        self.html = _read("index.html")
        self.auth = _read("js", "auth.js")

    def test_script_and_view_are_wired(self):
        self.assertRegex(self.html, r'<script src="/static/js/requests-admin\.js\?v=[^"]+"></script>')
        self.assertIn('<section id="view-requests-admin"', self.html)
        self.assertTrue(os.path.exists(os.path.join(STATIC, "js", "requests-admin.js")))
        self.assertIn("window.loadRequestsAdmin", self.html)

    def test_nav_is_permission_gated_not_admin_only(self):
        tag = re.search(r'<a [^>]*id="nav-requests-admin"[^>]*>', self.html).group(0)
        self.assertIn('data-perm="4"', tag)
        self.assertNotIn("admin-only", tag)
        self.assertIn('id="requests-admin-badge"', self.html)

    def test_admin_only_views_unchanged(self):
        views = re.search(r"ADMIN_ONLY_VIEWS = \[([^\]]*)\]", self.auth).group(1)
        listed = re.findall(r"'([^']+)'", views)
        self.assertEqual(listed, ["admin", "paths", "users", "playback", "cleanup", "transcode", "downloads", "duplicates", "modules", "logs"])
        self.assertNotIn("requests-admin", listed)
        self.assertIn("PERMISSION_VIEWS = { 'requests-admin': 4 }", self.auth)
        self.assertIn("querySelectorAll('[data-perm]')", self.auth)
        self.assertIn("PERMISSION_VIEWS || {})[viewId]", self.html)

    def test_policy_panel_and_permission_editor_present(self):
        self.assertIn('id="request-policy-panel"', self.html)
        users_js = _read("js", "admin_users.js")
        self.assertIn("/api/v1/admin/users/request-policy", users_js)
        self.assertIn("/permissions`", users_js)
        utils = _read("js", "utils.js")
        for bit in (1, 2, 4, 8, 16, 32, 64):
            self.assertIn(f"bit: {bit},", utils)

    def test_add_flow_handles_pending(self):
        self.assertIn("status === 'pending'", _read("js", "utils.js"))
        self.assertIn("Request sent for approval", _read("js", "media_search.js"))
        mine = _read("js", "my_requests.js")
        self.assertIn("Pending approval", mine)
        self.assertIn("decline_reason", mine)

    def test_mobile_rules(self):
        css = _read("css", "main.css")
        self.assertIn("#nav-requests-admin", css)
        self.assertRegex(css, r"\.request-admin-actions \.btn \{[^}]*min-height: 44px")


if __name__ == "__main__":
    unittest.main()
