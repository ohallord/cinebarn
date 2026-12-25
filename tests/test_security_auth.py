"""Sign-in throttling, password rules, self-service contact changes, reset caps and SMTP."""
import asyncio
import ssl
import unittest
import uuid
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from click.testing import CliRunner
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update

import main as cli_main
from media_manager.database import AsyncSessionLocal
from media_manager.models import AuthChallengeIssue, User
from media_manager.web.api import auth as auth_module
from media_manager.web.app import app
from media_manager.web.services import auth_challenges, email as email_service
from media_manager.web.services.auth import hash_password

GOOD = "correct-horse-battery"


def run(coro):
    return asyncio.run(coro)


class _Base(unittest.TestCase):
    def setUp(self):
        auth_module.reset_rate_limiters()
        self.name = f"sec_{uuid.uuid4().hex[:10]}"
        self.client = TestClient(app)
        self.addCleanup(lambda: run(self._cleanup()))

    async def _cleanup(self):
        async with AsyncSessionLocal() as db:
            await db.execute(delete(User).where(User.username.like(f"{self.name}%")))
            await db.execute(delete(AuthChallengeIssue))
            await db.commit()

    def make_user(self, **kw):
        values = dict(username=self.name, password_hash=hash_password(GOOD), role="user", is_active=True,
                      first_name="A", last_name="B", email="a@example.com", two_factor_method="none",
                      two_factor_enabled=False, must_change_password=False)
        values.update(kw)

        async def go():
            async with AsyncSessionLocal() as db:
                user = User(**values)
                db.add(user)
                await db.commit()
                return user
        return run(go())

    def login(self, password, username=None):
        return self.client.post("/api/v1/auth/login",
                                json={"username": username or self.name, "password": password})

    def fetch(self, user_id):
        async def go():
            async with AsyncSessionLocal() as db:
                return (await db.execute(select(User).where(User.id == user_id))).scalar_one()
        return run(go())


class TestLoginLimits(_Base):
    def test_failures_lock_the_username_even_for_the_right_password(self):
        self.make_user()
        for _ in range(auth_challenges.MAX_LOGIN_FAILURES):
            self.assertEqual(self.login("nope").status_code, 401)
        self.assertEqual(self.login(GOOD).status_code, 429)

    def test_successful_logins_do_not_count(self):
        self.make_user()
        for _ in range(auth_challenges.MAX_LOGIN_FAILURES + 2):
            self.assertEqual(self.login(GOOD).status_code, 200)

    def test_unknown_user_is_limited_and_verifies_a_dummy_hash(self):
        with patch.object(auth_module, "verify_password", return_value=False) as verify:
            self.assertEqual(self.login("nope").status_code, 401)
        self.assertTrue(verify.call_args.args[0].startswith("$argon2"))
        for _ in range(auth_challenges.MAX_LOGIN_FAILURES - 1):
            self.login("nope")
        self.assertEqual(self.login("nope").status_code, 429)

    def test_ip_limit(self):
        with patch.object(auth_module._login_ip_limiter, "max_events", 2):
            codes = [self.login("x", f"{self.name}{i}").status_code for i in range(3)]
        self.assertEqual(codes, [401, 401, 429])

    def test_change_password_failures_are_limited(self):
        self.make_user()
        token = self.login(GOOD).json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        def change(current):
            return self.client.post("/api/v1/auth/change-password", headers=headers,
                                    json={"current_password": current, "new_password": "a-new-password-1"})
        for _ in range(auth_challenges.MAX_LOGIN_FAILURES):
            self.assertEqual(change("nope").status_code, 400)
        self.assertEqual(change(GOOD).status_code, 429)


class TestForgotPassword(_Base):
    def forgot(self):
        res = self.client.post("/api/v1/auth/forgot-password", json={"username": self.name})
        self.assertEqual(res.status_code, 200)
        return res.json()["temp_token"]

    def test_account_without_a_password_gets_a_decoy(self):
        self.make_user(password_hash=None)
        with patch.object(auth_challenges, "issue", wraps=auth_challenges.issue) as issue:
            self.assertEqual(len(self.forgot()), 48)
        issue.assert_not_called()

    def test_reset_clears_the_login_lockout(self):
        self.make_user()
        for _ in range(auth_challenges.MAX_LOGIN_FAILURES):
            self.login("nope")
        self.assertEqual(self.login(GOOD).status_code, 429)
        with patch.object(auth_challenges, "new_code", return_value="123456"), \
             patch.object(email_service, "send_email_notification", AsyncMock()):
            token = self.forgot()
        res = self.client.post("/api/v1/auth/reset-password", json={
            "temp_token": token, "code": "123456", "new_password": "a-new-password-1"})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(self.login("a-new-password-1").status_code, 200)


class TestAdminOwnPasswordReset(_Base):
    def setUp(self):
        super().setUp()
        self.admin = self.make_user(role="admin")
        self.headers = {"Authorization": f"Bearer {self.login(GOOD).json()['access_token']}"}

    def reset(self, user_id, **extra):
        return self.client.put(f"/api/v1/admin/users/{user_id}/password", headers=self.headers,
                               json={"new_password": "a-new-password-1", **extra})

    def test_own_password_needs_the_current_one(self):
        self.assertEqual(self.reset(self.admin.id).status_code, 400)
        self.assertEqual(self.reset(self.admin.id, current_password="nope").status_code, 400)
        self.assertEqual(self.reset(self.admin.id, current_password=GOOD).status_code, 200)

    def test_another_users_password_does_not(self):
        other = self.make_user(username=f"{self.name}_other")
        self.assertEqual(self.reset(other.id).status_code, 200)

    def test_reset_form_sends_it(self):
        with open("media_manager/web/static/js/admin_users.js", encoding="utf-8") as f:
            self.assertIn("arp-current-password", f.read())


class TestMinimumPasswordLength(_Base):
    def test_change_password(self):
        self.make_user()
        token = self.login(GOOD).json()["access_token"]
        res = self.client.post("/api/v1/auth/change-password", headers={"Authorization": f"Bearer {token}"},
                               json={"current_password": GOOD, "new_password": "ninechars"})
        self.assertEqual(res.status_code, 400)

    def test_existing_short_password_still_signs_in(self):
        self.make_user(password_hash=hash_password("abcd"))
        self.assertEqual(self.login("abcd").status_code, 200)

    def test_admin_create_and_reset(self):
        admin = self.make_user(username=f"{self.name}_adm", role="admin")
        token = self.login(GOOD, admin.username).json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        res = self.client.post("/api/v1/admin/users", headers=headers, json={
            "username": f"{self.name}_new", "password": "ninechars", "first_name": "A", "last_name": "B",
            "email": "n@example.com"})
        self.assertEqual(res.status_code, 400)
        res = self.client.put(f"/api/v1/admin/users/{admin.id}/password", headers=headers,
                              json={"new_password": "ninechars"})
        self.assertEqual(res.status_code, 400)

    def test_frontend_hint_matches(self):
        with open("media_manager/web/static/js/auth.js", encoding="utf-8") as f:
            self.assertIn("MIN_PASSWORD_LENGTH = 10;", f.read())


class TestSelfContactChangeNeedsPassword(_Base):
    def setUp(self):
        super().setUp()
        self.user = self.make_user()
        token = self.login(GOOD).json()["access_token"]
        self.headers = {"Authorization": f"Bearer {token}"}

    def edit(self, **kw):
        body = {"first_name": "A", "last_name": "B", "email": "a@example.com", "two_factor_method": "none"}
        body.update(kw)
        return self.client.put(f"/api/v1/admin/users/{self.user.id}", headers=self.headers, json=body)

    def test_email_phone_and_method_changes_need_the_password(self):
        for change in ({"email": "evil@example.com"}, {"phone": "5550100"}, {"two_factor_method": "email"}):
            self.assertEqual(self.edit(**change).status_code, 400, change)
            self.assertEqual(self.edit(current_password="nope", **change).status_code, 400, change)
        self.assertEqual(self.fetch(self.user.id).email, "a@example.com")
        self.assertEqual(self.edit(email="new@example.com", current_password=GOOD).status_code, 200)

    def test_name_change_does_not_need_it(self):
        self.assertEqual(self.edit(first_name="Z").status_code, 200)

    def test_edit_form_sends_it(self):
        with open("media_manager/web/static/js/admin_users.js", encoding="utf-8") as f:
            self.assertIn("current_password", f.read())


class TestCliReset(_Base):
    def test_reset_password_revokes_sessions(self):
        user = self.make_user()
        result = CliRunner().invoke(cli_main.cli, ["reset-password", "--username", self.name,
                                                   "--password", "a-new-password-1"])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.fetch(user.id).token_version, (user.token_version or 0) + 1)

    def test_reset_password_rejects_short(self):
        result = CliRunner().invoke(cli_main.cli, ["reset-password", "--username", self.name,
                                                   "--password", "short"])
        self.assertNotEqual(result.exit_code, 0)


class TestResetCodeDailyCap(_Base):
    def test_capped_per_day_across_windows(self):
        self.assertEqual(auth_challenges.MAX_RESET_CODES_PER_DAY, 20)
        async def go():
            allowed = 0
            async with AsyncSessionLocal() as db:
                for _ in range(auth_challenges.MAX_RESET_CODES_PER_DAY + 3):
                    allowed += await auth_challenges.issue_allowed(db, "reset", self.name)
                    # age past the 10 minute window, then purge
                    await db.execute(update(AuthChallengeIssue).where(AuthChallengeIssue.flow == "reset")
                                     .values(issued_at=datetime.utcnow() - timedelta(minutes=11)))
                    await db.commit()
                    await auth_challenges.purge_expired(db, force=True)
            return allowed
        self.assertEqual(run(go()), auth_challenges.MAX_RESET_CODES_PER_DAY)


class TestSmtp(unittest.TestCase):
    def cfg(self, host, tls):
        return email_service.SmtpConfig(host, 25, "a@example.com", tls)

    def test_starttls_verifies_certificates(self):
        with patch.object(email_service.smtplib, "SMTP") as smtp:
            email_service.smtp_connect(self.cfg("mail.example.com", True))
        context = smtp.return_value.starttls.call_args.kwargs["context"]
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)

    def test_no_cleartext_login_except_loopback(self):
        for host, tls, sent in (("mail.example.com", False, False), ("localhost", False, True),
                                ("127.0.0.1", False, True), ("::1", False, True),
                                ("mail.example.com", True, True)):
            server = MagicMock()
            self.assertEqual(email_service.smtp_login(server, self.cfg(host, tls), "pw"), sent, host)
            self.assertEqual(server.login.called, sent, host)


if __name__ == "__main__":
    unittest.main()
