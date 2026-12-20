"""Static checks for the sign-in card, the 2FA step, the Account page and the forced password change."""
import json
import os
import re
import unittest

from fastapi.testclient import TestClient

from media_manager.web.app import app

STATIC = os.path.join(os.path.dirname(__file__), "..", "media_manager", "web", "static")


def _read(*parts):
    with open(os.path.join(STATIC, *parts), encoding="utf-8") as fh:
        return fh.read()


def _login_card(html):
    start = html.index('id="auth-modal"')
    return html[start:html.index("<script", start)]


class TestSignInCard(unittest.TestCase):
    def setUp(self):
        self.html = _read("index.html")
        self.card = _login_card(self.html)
        self.auth = _read("js", "auth.js")

    def test_no_prompt_or_console_log_in_auth_js(self):
        self.assertNotIn("window.prompt(", self.auth)
        self.assertNotIn("console.log(", self.auth)

    def test_sign_in_inputs_have_label_name_autocomplete(self):
        for input_id, auto in (("login-username", "username"), ("login-password", "current-password")):
            tag = re.search(r'<input [^>]*id="%s"[^>]*>' % input_id, self.card).group(0)
            self.assertIn('name="', tag)
            self.assertIn('autocomplete="%s"' % auto, tag)
            self.assertRegex(self.card, r'<label [^>]*for="%s"' % input_id)

    def test_card_is_a_dialog_with_wordmark(self):
        self.assertRegex(self.card, r'role="dialog"')
        self.assertIn('aria-modal="true"', self.card)
        self.assertIn("Reelhouse", self.card)
        self.assertIn("/static/img/logo.svg", self.card)

    def test_toggle_and_forgot_are_accessible(self):
        toggle = re.search(r'<button [^>]*login-password[^>]*>', self.card).group(0)
        self.assertIn("aria-label=", toggle)
        self.assertIn("auth-eye-btn", toggle)
        self.assertRegex(self.card, r'id="forgot-password-link"[^>]*class="[^"]*auth-link')

    def test_second_step_markup(self):
        self.assertIn('id="login-2fa-step"', self.card)
        tag = re.search(r'<input [^>]*id="login-2fa-code"[^>]*>', self.card).group(0)
        for needle in ('inputmode="numeric"', 'autocomplete="one-time-code"', 'maxlength="6"'):
            self.assertIn(needle, tag)
        self.assertIn('id="login-2fa-back"', self.card)
        self.assertIn('id="login-2fa-error"', self.card)

    def test_login_uses_parse_api_json(self):
        self.assertNotRegex(self.auth, r"await (res|verifyRes)\.json\(\)")

    def test_username_is_escaped(self):
        self.assertNotIn("${window.currentUser.username}", self.auth)
        self.assertIn("escapeHtml(window.currentUser.username)", self.auth)


class TestForcedPasswordChange(unittest.TestCase):
    def setUp(self):
        self.auth = _read("js", "auth.js")

    def test_confirm_field_and_autocomplete(self):
        self.assertIn('id="fpc-confirm"', self.auth)
        self.assertEqual(self.auth.count('autocomplete="new-password"'), 2)
        self.assertIn('id="fpc-hint"', self.auth)

    def test_data_loads_deferred_until_change(self):
        self.assertIn("mm:session-ready", self.auth)

    def test_no_view_loads_before_the_change(self):
        # updateUserUI must not navigate or fetch while must_change_password is set.
        ui = self.auth[self.auth.index("function updateUserUI()"):self.auth.index("function openAuthModal")]
        self.assertIn("must_change_password", ui)
        hold = ui.index("must_change_password")
        for call in ("navigateTo(", "refreshRequestsBadge()"):
            for m in re.finditer(re.escape(call), ui):
                self.assertGreater(m.start(), hold, call)
        self.assertRegex(ui, r"if \(holdNav\)\s*return;|holdNav")
        # finishLogin does not load the admin view on its own.
        fin = self.auth[self.auth.index("async function finishLogin"):self.auth.index("if (step) {")]
        self.assertNotIn("loadAdminView", fin)
        # The change handler navigates once, then announces the session.
        done = self.auth[self.auth.index("must_change_password = false"):]
        self.assertLess(done.index("updateUserUI()"), done.index("announceSessionReady()"))

    def test_hint_matches_server_minimum(self):
        m = re.search(r"MIN_PASSWORD_LENGTH\s*=\s*(\d+)", self.auth)
        self.assertIsNotNone(m)
        client = TestClient(app)
        # The server rule is "at least N characters"; read it from its error text.
        src = open(os.path.join(os.path.dirname(__file__), "..", "media_manager", "web", "api", "auth.py")).read()
        self.assertIn("< %s:" % m.group(1), src)
        self.assertIn("at least %s characters" % m.group(1), src)
        self.assertIsNotNone(client)


class TestAccountPage(unittest.TestCase):
    def setUp(self):
        self.html = _read("index.html")

    def test_view_nav_and_script(self):
        self.assertIn('<section id="view-account"', self.html)
        self.assertIn('href="#account"', self.html)
        self.assertRegex(self.html, r'<script src="/static/js/account\.js\?v=[^"]+"></script>')
        self.assertTrue(os.path.exists(os.path.join(STATIC, "js", "account.js")))
        self.assertIn("window.loadAccount", self.html)

    def test_security_section_has_authenticator_app(self):
        sec = self.html[self.html.index('id="account-security"'):]
        sec = sec[:sec.index("</section>")]
        self.assertNotIn("later release", sec)
        for needle in ("Authenticator app", "Recovery codes", 'autocomplete="one-time-code"', 'inputmode="numeric"'):
            self.assertIn(needle, sec)

    def test_account_not_admin_only(self):
        section = self.html[self.html.index('<section id="view-account"'):]
        section = section[:section.index("</section>")]
        self.assertNotIn("admin-only", section)
        self.assertNotIn("account", _read("js", "auth.js").split("ADMIN_ONLY_VIEWS = [")[1].split("]")[0])


class TestInstall(unittest.TestCase):
    def test_manifest_has_id(self):
        data = json.loads(_read("manifest.webmanifest"))
        self.assertTrue(data.get("id"))

    def test_help_has_install_tip(self):
        html = _read("index.html")
        self.assertIn("Install Reelhouse", html)
        self.assertIn("Add to Home Screen", html)
        self.assertIn("Install app", html)
