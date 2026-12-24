"""TOTP (RFC 6238) authenticator app sign-in: service maths, enrol, login, recovery, admin."""
import asyncio
import base64
import os
import time
import unittest
from datetime import datetime
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from media_manager.database import AsyncSessionLocal
from media_manager.models import AuthChallenge, AuthChallengeIssue, IntegrationConfig, RecoveryCode, User
from media_manager.web.api import auth as auth_module
from media_manager.web.app import app
from media_manager.web.services import totp
from media_manager.web.services.auth import hash_password

RFC_SECRET = b"12345678901234567890"
# RFC 6238 appendix B, SHA-1, 8 digits.
RFC_VECTORS = [
    (59, "94287082"),
    (1111111109, "07081804"),
    (1111111111, "14050471"),
    (1234567890, "89005924"),
    (2000000000, "69279037"),
    (20000000000, "65353130"),
]
USER = "test_totp_user"
ADMIN = "test_totp_admin"
OTHER = "test_totp_other"
PASSWORD = "pw-test-1234"
NAMES = [USER, ADMIN, OTHER]


class TestTotpMaths(unittest.TestCase):
    def test_rfc6238_vectors(self):
        for t, expected in RFC_VECTORS:
            self.assertEqual(totp.totp_at(RFC_SECRET, t, digits=8), expected, t)

    def test_default_is_six_digits(self):
        self.assertEqual(totp.totp_at(RFC_SECRET, 59), "287082")

    def test_secret_is_160_bit_base32(self):
        s = totp.generate_secret()
        self.assertEqual(len(base64.b32decode(s)), 20)
        self.assertNotEqual(s, totp.generate_secret())

    def test_window_accepts_plus_minus_one_step_only(self):
        t = 1_700_000_000
        for off, ok in ((-60, False), (-30, True), (0, True), (30, True), (60, False)):
            code = totp.totp_at(RFC_SECRET, t + off)
            got = totp.match_step(base64.b32encode(RFC_SECRET).decode(), code, now=t)
            self.assertEqual(got is not None, ok, off)

    def test_garbage_codes_do_not_match(self):
        s = base64.b32encode(RFC_SECRET).decode()
        for bad in ("", "abcdef", "12345", "1234567", None):
            self.assertIsNone(totp.match_step(s, bad, now=1_700_000_000))

    def test_encryption_roundtrip_and_not_plaintext(self):
        s = totp.generate_secret()
        enc = totp.encrypt_secret(s)
        self.assertNotIn(s, enc)
        self.assertEqual(totp.decrypt_secret(enc), s)

    def test_otpauth_uri(self):
        uri = totp.otpauth_uri("ABC", "da n@x", "Cinebarn")
        self.assertTrue(uri.startswith("otpauth://totp/Cinebarn:da%20n%40x?"))
        self.assertIn("secret=ABC", uri)
        self.assertIn("issuer=Cinebarn", uri)

    def test_qr_is_an_svg_data_uri(self):
        self.assertTrue(totp.qr_data_uri("otpauth://totp/x?secret=ABC").startswith("data:image/svg+xml"))

    def test_recovery_codes_shape(self):
        codes = totp.new_recovery_codes()
        self.assertEqual(len(codes), 10)
        self.assertEqual(len(set(codes)), 10)
        self.assertEqual(totp.hash_recovery_code(codes[0].upper()), totp.hash_recovery_code(codes[0]))
        self.assertNotIn(codes[0], totp.hash_recovery_code(codes[0]))


class Base(unittest.TestCase):
    def setUp(self):
        auth_module.reset_rate_limiters()
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.run_async(self._clean())
        self.client = TestClient(app)
        self.other_client = TestClient(app)
        p = patch.object(totp, "PAD_SECONDS", 0)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(lambda: self.run_async(self._clean()))

    def run_async(self, coro):
        return self.loop.run_until_complete(coro)

    async def _clean(self):
        async with AsyncSessionLocal() as db:
            ids = [u for u in (await db.execute(select(User.id).where(User.username.in_(NAMES)))).scalars()]
            if ids:
                await db.execute(delete(RecoveryCode).where(RecoveryCode.user_id.in_(ids)))
            await db.execute(delete(User).where(User.username.in_(NAMES)))
            await db.execute(delete(AuthChallenge))
            await db.execute(delete(AuthChallengeIssue))
            await db.execute(delete(IntegrationConfig).where(IntegrationConfig.service_name == totp.POLICY_SERVICE))
            await db.commit()

    def make_user(self, username=USER, role="user", **kw):
        async def _go():
            async with AsyncSessionLocal() as db:
                u = User(username=username, password_hash=hash_password(PASSWORD), role=role,
                         is_active=True, must_change_password=False, email=f"{username}@example.com", **kw)
                db.add(u)
                await db.commit()
                return u.id
        return self.run_async(_go())

    def get_user(self, username=USER):
        async def _go():
            async with AsyncSessionLocal() as db:
                return (await db.execute(select(User).where(User.username == username))).scalar_one()
        return self.run_async(_go())

    def login(self, client=None, username=USER):
        c = client or self.client
        r = c.post("/api/v1/auth/login", json={"username": username, "password": PASSWORD})
        self.assertEqual(r.status_code, 200, r.text)
        return r

    def enrol(self, client=None, username=USER):
        """Full enrolment; returns (secret, recovery_codes)."""
        c = client or self.client
        self.login(c, username)
        s = c.post("/api/v1/auth/totp/setup").json()
        r = c.post("/api/v1/auth/totp/enable", json={"code": totp.totp_at(base64.b32decode(s["secret"]), time.time())})
        self.assertEqual(r.status_code, 200, r.text)
        return s["secret"], r.json()["recovery_codes"]

    def code_for(self, secret, offset=0):
        return totp.totp_at(base64.b32decode(secret), time.time() + offset)

    def recovery_rows(self, username=USER):
        async def _go():
            async with AsyncSessionLocal() as db:
                uid = (await db.execute(select(User.id).where(User.username == username))).scalar_one()
                return (await db.execute(select(RecoveryCode).where(RecoveryCode.user_id == uid))).scalars().all()
        return self.run_async(_go())


class TestEnrol(Base):
    def test_setup_requires_login(self):
        self.assertEqual(self.client.post("/api/v1/auth/totp/setup").status_code, 401)

    def test_enrol_requires_valid_code_and_enables_only_after(self):
        self.make_user()
        self.login()
        s = self.client.post("/api/v1/auth/totp/setup").json()
        self.assertIn("otpauth://", s["otpauth_uri"])
        self.assertTrue(s["qr"].startswith("data:image/svg+xml"))
        self.assertFalse(self.get_user().totp_enabled)
        bad = self.client.post("/api/v1/auth/totp/enable", json={"code": "000000"})
        self.assertEqual(bad.status_code, 400)
        self.assertFalse(self.get_user().totp_enabled)
        ok = self.client.post("/api/v1/auth/totp/enable", json={"code": self.code_for(s["secret"])})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(len(ok.json()["recovery_codes"]), 10)
        self.assertTrue(self.get_user().totp_enabled)
        self.assertEqual(len(self.recovery_rows()), 10)

    def test_secret_not_stored_in_plaintext(self):
        self.make_user()
        secret, codes = self.enrol()
        u = self.get_user()
        self.assertTrue(u.totp_secret_enc)
        self.assertNotIn(secret, u.totp_secret_enc)
        self.assertEqual(totp.decrypt_secret(u.totp_secret_enc), secret)
        for row in self.recovery_rows():
            for c in codes:
                self.assertNotIn(c, row.code_hash)

    def test_setup_refused_when_already_enabled(self):
        self.make_user()
        self.enrol()
        self.assertEqual(self.client.post("/api/v1/auth/totp/setup").status_code, 409)

    def test_status_and_me_report_state(self):
        self.make_user()
        self.login()
        self.assertFalse(self.client.get("/api/v1/auth/me").json()["user"]["totp_enabled"])
        self.enrol()
        self.assertTrue(self.client.get("/api/v1/auth/me").json()["user"]["totp_enabled"])
        st = self.client.get("/api/v1/auth/totp/status").json()
        self.assertEqual((st["enabled"], st["recovery_codes_remaining"]), (True, 10))

    def test_plain_user_cannot_read_another_users_totp_state(self):
        self.make_user(USER)
        self.make_user(OTHER)
        self.enrol(self.other_client, OTHER)
        self.login(self.client, USER)
        self.assertFalse(self.client.get("/api/v1/auth/totp/status").json()["enabled"])
        self.assertEqual(self.client.get(f"/api/v1/admin/users/{self.get_user(OTHER).id}/totp").status_code, 403)
        listing = self.client.get("/api/v1/admin/users").json()["users"]
        self.assertEqual([u["username"] for u in listing], [USER])


class TestLogin(Base):
    def test_login_without_totp_keeps_email_flow(self):
        self.make_user(two_factor_enabled=True, two_factor_method="email")
        with patch("media_manager.web.services.email.send_email_notification") as send:
            r = self.login()
        self.assertEqual(r.json()["two_factor_method"], "email")
        self.assertTrue(send.called)

    def test_totp_user_login_asks_for_app_code_and_sends_no_email(self):
        self.make_user()
        secret, _ = self.enrol()
        self.set_email_2fa()
        self.client.post("/api/v1/auth/logout")
        self.client.cookies.clear()
        with patch("media_manager.web.services.email.send_email_notification") as send:
            r = self.login()
        self.assertEqual(r.json()["status"], "requires_2fa")
        self.assertEqual(r.json()["two_factor_method"], "totp")
        self.assertNotIn("access_token", r.json())
        send.assert_not_called()
        v = self.client.post("/api/v1/auth/verify-2fa", json={
            "temp_token": r.json()["temp_token"], "method": "totp", "code": self.code_for(secret, 30)})
        self.assertEqual(v.status_code, 200, v.text)
        self.assertEqual(v.json()["status"], "success")

    def set_email_2fa(self):
        async def _go():
            from sqlalchemy import update
            async with AsyncSessionLocal() as db:
                await db.execute(update(User).where(User.username == USER).values(
                    two_factor_enabled=True, two_factor_method="email"))
                await db.commit()
        self.run_async(_go())

    def _fresh_challenge(self, secret_user_client=None):
        c = TestClient(app)
        return c, self.login(c).json()["temp_token"]

    def test_replayed_code_rejected(self):
        self.make_user()
        secret, _ = self.enrol()
        # enrolment consumed this step; the same code must not log in
        code = self.code_for(secret)
        c, tok = self._fresh_challenge()
        r = c.post("/api/v1/auth/verify-2fa", json={"temp_token": tok, "method": "totp", "code": code})
        self.assertEqual(r.status_code, 400)
        # a later step works once, then replays fail
        later = self.code_for(secret, 30)
        c, tok = self._fresh_challenge()
        self.assertEqual(c.post("/api/v1/auth/verify-2fa", json={"temp_token": tok, "method": "totp", "code": later}).status_code, 200)
        c, tok = self._fresh_challenge()
        self.assertEqual(c.post("/api/v1/auth/verify-2fa", json={"temp_token": tok, "method": "totp", "code": later}).status_code, 400)

    def test_code_outside_window_rejected(self):
        self.make_user()
        secret, _ = self.enrol()
        c, tok = self._fresh_challenge()
        r = c.post("/api/v1/auth/verify-2fa", json={"temp_token": tok, "method": "totp", "code": self.code_for(secret, 90)})
        self.assertEqual(r.status_code, 400)

    def test_recovery_code_works_once_then_gone(self):
        self.make_user()
        _, codes = self.enrol()
        c, tok = self._fresh_challenge()
        r = c.post("/api/v1/auth/verify-2fa", json={"temp_token": tok, "method": "recovery", "code": codes[0]})
        self.assertEqual(r.status_code, 200, r.text)
        c, tok = self._fresh_challenge()
        r = c.post("/api/v1/auth/verify-2fa", json={"temp_token": tok, "method": "recovery", "code": codes[0]})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(len([x for x in self.recovery_rows() if x.used_at is None]), 9)

    def test_failure_lockout_after_repeated_failures(self):
        self.make_user()
        secret, _ = self.enrol()
        uid = self.get_user().id
        for _ in range(totp.MAX_FAILURES - 1):
            c, tok = self._fresh_challenge()
            r = c.post("/api/v1/auth/verify-2fa", json={"temp_token": tok, "method": "totp", "code": "000000"})
            self.assertEqual(r.status_code, 400)

        async def _count():
            async with AsyncSessionLocal() as db:
                return await totp._recent_failures(db, uid)
        self.assertEqual(self.run_async(_count()), totp.MAX_FAILURES - 1)
        # one more failure reaches the limit
        c, tok = self._fresh_challenge()
        self.assertEqual(c.post("/api/v1/auth/verify-2fa", json={"temp_token": tok, "method": "totp", "code": "000000"}).status_code, 400)
        self.assertEqual(self.run_async(_count()), totp.MAX_FAILURES)
        # the right code is now refused, on a challenge that is still valid
        self.run_async(self._clear_issues())
        c, tok = self._fresh_challenge()
        r = c.post("/api/v1/auth/verify-2fa", json={"temp_token": tok, "method": "totp", "code": self.code_for(secret, 30)})
        self.assertEqual(r.status_code, 429)
        self.login()
        r = self.client.post("/api/v1/auth/totp/recovery-codes", json={"code": self.code_for(secret, 30)})
        self.assertEqual(r.status_code, 429)

    async def _clear_issues(self):
        """Forget the per-window code-issue rows only (not the failure rows)."""
        async with AsyncSessionLocal() as db:
            await db.execute(delete(AuthChallengeIssue).where(AuthChallengeIssue.flow == "totp"))
            await db.commit()

    def test_email_method_cannot_use_totp_challenge(self):
        self.make_user()
        self.enrol()
        c, tok = self._fresh_challenge()
        r = c.post("/api/v1/auth/verify-2fa", json={"temp_token": tok, "code": "123456"})
        self.assertEqual(r.status_code, 400)

    def test_padding_applied_to_totp_verify(self):
        self.make_user()
        self.enrol()
        c, tok = self._fresh_challenge()
        with patch("media_manager.web.api.auth.pad_to_floor") as pad:
            c.post("/api/v1/auth/verify-2fa", json={"temp_token": tok, "method": "totp", "code": "000000"})
        self.assertTrue(pad.called)


class TestDisableAndRecoveryCodes(Base):
    def test_disable_needs_password_and_code(self):
        self.make_user()
        secret, _ = self.enrol()
        r = self.client.post("/api/v1/auth/totp/disable", json={"password": "wrong", "code": self.code_for(secret, 30)})
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/api/v1/auth/totp/disable", json={"password": PASSWORD, "code": "000000"})
        self.assertEqual(r.status_code, 400)
        self.assertTrue(self.get_user().totp_enabled)
        r = self.client.post("/api/v1/auth/totp/disable", json={"password": PASSWORD, "code": self.code_for(secret, 30)})
        self.assertEqual(r.status_code, 200, r.text)
        u = self.get_user()
        self.assertFalse(u.totp_enabled)
        self.assertIsNone(u.totp_secret_enc)
        self.assertEqual(self.recovery_rows(), [])

    def test_wrong_password_on_disable_is_limited_and_locks_out(self):
        self.make_user()
        secret, _ = self.enrol()
        for _ in range(totp.MAX_FAILURES):
            r = self.client.post("/api/v1/auth/totp/disable", json={"password": "wrong", "code": "000000"})
            self.assertEqual(r.status_code, 400)
        # the password guesses used up the same lockout a wrong code does
        r = self.client.post("/api/v1/auth/totp/disable", json={"password": PASSWORD, "code": self.code_for(secret, 30)})
        self.assertEqual(r.status_code, 429, r.text)
        self.assertTrue(self.get_user().totp_enabled)

    def test_wrong_password_on_disable_hits_the_per_user_limiter(self):
        self.make_user()
        self.enrol()
        with patch.object(auth_module, "_totp_user_limiter", auth_module.SlidingWindowLimiter(2, 60)):
            codes = [self.client.post("/api/v1/auth/totp/disable",
                                      json={"password": "wrong", "code": "000000"}).status_code for _ in range(4)]
        self.assertIn(429, codes)
        self.assertEqual(codes[0], 400)

    def test_regenerate_replaces_codes(self):
        self.make_user()
        secret, old = self.enrol()
        r = self.client.post("/api/v1/auth/totp/recovery-codes", json={"code": self.code_for(secret, 30)})
        self.assertEqual(r.status_code, 200, r.text)
        new = r.json()["recovery_codes"]
        self.assertEqual(len(new), 10)
        self.assertFalse(set(new) & set(old))
        self.assertEqual(len(self.recovery_rows()), 10)


class TestAdmin(Base):
    def test_admin_reset_clears_totp_and_logs(self):
        self.make_user(ADMIN, role="admin")
        self.make_user(USER)
        self.enrol(self.other_client, USER)
        self.login(self.client, ADMIN)
        uid = self.get_user(USER).id
        with self.assertLogs("media_manager.web.api.admin_users", level="WARNING") as cm:
            r = self.client.post(f"/api/v1/admin/users/{uid}/totp/reset")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(any("[TOTP_RESET]" in m and USER in m and ADMIN in m for m in cm.output))
        u = self.get_user(USER)
        self.assertFalse(u.totp_enabled)
        self.assertIsNone(u.totp_secret_enc)
        self.assertEqual(self.recovery_rows(), [])

    def test_non_admin_cannot_reset(self):
        self.make_user(USER)
        self.make_user(OTHER)
        self.login(self.client, USER)
        r = self.client.post(f"/api/v1/admin/users/{self.get_user(OTHER).id}/totp/reset")
        self.assertEqual(r.status_code, 403)

    def test_require_totp_for_admins_sends_admin_to_enrol(self):
        self.make_user(ADMIN, role="admin")
        self.assertFalse(self.login(self.client, ADMIN).json()["totp_enrol_required"])
        self.assertFalse(self.client.get("/api/v1/auth/me").json()["user"]["totp_enrol_required"])
        r = self.client.put("/api/v1/admin/users/auth-policy", json={"require_totp_for_admins": True})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["require_totp_for_admins"])
        self.assertTrue(self.login(TestClient(app), ADMIN).json()["totp_enrol_required"])
        self.assertTrue(self.client.get("/api/v1/auth/me").json()["user"]["totp_enrol_required"])
        # a plain user is never asked
        self.make_user(USER)
        self.assertFalse(self.login(TestClient(app), USER).json()["totp_enrol_required"])

    def test_policy_default_off_and_admin_only(self):
        self.make_user(USER)
        self.login(self.client, USER)
        self.assertEqual(self.client.put("/api/v1/admin/users/auth-policy", json={"require_totp_for_admins": True}).status_code, 403)
        self.make_user(ADMIN, role="admin")
        self.login(self.other_client, ADMIN)
        self.assertFalse(self.other_client.get("/api/v1/admin/users/auth-policy").json()["require_totp_for_admins"])


class TestEnrolRevokesOldSessions(Base):
    def test_token_issued_before_enrol_is_rejected_and_current_browser_stays_in(self):
        self.make_user()
        stolen = self.login(self.other_client).json()["access_token"]
        self.assertEqual(self.other_client.get("/api/v1/auth/totp/status").status_code, 200)
        self.enrol()
        # the pre-enrolment token (a stolen cookie) no longer passes, with no second factor
        thief = TestClient(app)
        r = thief.get("/api/v1/auth/totp/status", headers={"Authorization": f"Bearer {stolen}"})
        self.assertEqual(r.status_code, 401)
        self.assertEqual(self.other_client.get("/api/v1/auth/totp/status").status_code, 401)
        # the browser that enrolled got a fresh cookie and is still signed in
        self.assertEqual(self.client.get("/api/v1/auth/totp/status").status_code, 200)
        self.assertTrue(self.client.get("/api/v1/auth/me").json()["user"]["totp_enabled"])


class TestAdminPolicyServerSide(Base):
    def set_policy(self, on):
        async def _go():
            async with AsyncSessionLocal() as db:
                await totp.save_policy(db, on)
        self.run_async(_go())

    def test_admin_without_totp_blocked_on_admin_routes_when_policy_on(self):
        self.make_user(ADMIN, role="admin")
        self.login(self.client, ADMIN)
        self.set_policy(True)
        r = self.client.get("/api/v1/admin/users/auth-policy")
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["detail"], "totp_enrol_required")
        # the routes needed to enrol and sign out still work
        self.assertEqual(self.client.get("/api/v1/auth/me").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/auth/totp/status").status_code, 200)
        s = self.client.post("/api/v1/auth/totp/setup")
        self.assertEqual(s.status_code, 200)
        e = self.client.post("/api/v1/auth/totp/enable", json={"code": self.code_for(s.json()["secret"])})
        self.assertEqual(e.status_code, 200, e.text)
        # once enrolled the admin is let through
        self.assertEqual(self.client.get("/api/v1/admin/users/auth-policy").status_code, 200)

    def _admin_calls(self, target_id):
        c = self.client
        base = "/api/v1/admin/users"
        return {
            "list users": lambda: c.get(base),
            "put permissions": lambda: c.put(f"{base}/{target_id}/permissions", json={"permissions": 1}),
            "put user role": lambda: c.put(f"{base}/{target_id}", json={
                "first_name": "A", "last_name": "B", "email": "o@example.com", "role": "admin"}),
            "delete user": lambda: c.delete(f"{base}/{target_id}"),
            "require_permission route": lambda: c.get("/api/v1/requests"),
        }

    def test_every_admin_power_route_enforces_policy(self):
        target = self.make_user(OTHER)
        self.make_user(ADMIN, role="admin")
        self.login(self.client, ADMIN)
        # policy off: the safe calls succeed (the mutating ones are exercised once enrolled)
        calls = self._admin_calls(target)
        for name in ("list users", "put permissions", "require_permission route"):
            self.assertEqual(calls[name]().status_code, 200, name)
        # policy on, no authenticator: every one is refused before any change
        self.set_policy(True)
        for name, call in self._admin_calls(target).items():
            r = call()
            self.assertEqual(r.status_code, 403, name)
            self.assertEqual(r.json()["detail"], "totp_enrol_required", name)
        self.assertEqual(self.get_user(OTHER).role, "user")
        # enrolment endpoints stay open
        self.assertEqual(self.client.get("/api/v1/auth/me").status_code, 200)
        s = self.client.post("/api/v1/auth/totp/setup")
        self.assertEqual(s.status_code, 200)
        e = self.client.post("/api/v1/auth/totp/enable", json={"code": self.code_for(s.json()["secret"])})
        self.assertEqual(e.status_code, 200, e.text)
        # enrolled: let through
        self.assertEqual(self._admin_calls(target)["list users"]().status_code, 200)
        self.assertEqual(self._admin_calls(target)["require_permission route"]().status_code, 200)
        self.assertEqual(self._admin_calls(target)["put permissions"]().status_code, 200)
        self.assertEqual(self._admin_calls(target)["put user role"]().status_code, 200)
        self.assertEqual(self._admin_calls(target)["delete user"]().status_code, 200)

    def test_policy_gates_admin_reads_of_permissions_and_request_policy(self):
        target = self.make_user(OTHER)
        self.make_user(ADMIN, role="admin")
        self.login(self.client, ADMIN)
        self.set_policy(True)
        for url in (f"/api/v1/admin/users/{target}/permissions", "/api/v1/admin/users/request-policy"):
            r = self.client.get(url)
            self.assertEqual((r.status_code, r.json()["detail"]), (403, "totp_enrol_required"), url)

    def test_policy_off_changes_nothing(self):
        self.make_user(ADMIN, role="admin")
        self.login(self.client, ADMIN)
        self.assertEqual(self.client.get("/api/v1/admin/users/auth-policy").status_code, 200)

    def test_plain_user_unaffected_by_policy(self):
        self.make_user(USER)
        self.login(self.client, USER)
        self.set_policy(True)
        self.assertEqual(self.client.get("/api/v1/admin/users/auth-policy").status_code, 403)
        self.assertNotEqual(self.client.get("/api/v1/admin/users/auth-policy").json()["detail"], "totp_enrol_required")


class TestKeyLoss(Base):
    def test_enrol_refused_when_key_is_not_persistent(self):
        self.make_user()
        self.login()
        with patch("media_manager.config.JWT_SECRET_PERSISTENT", False):
            r = self.client.post("/api/v1/auth/totp/setup")
            self.assertEqual(r.status_code, 409)
            self.assertIn("Set JWT_SECRET to a persistent value before enabling authenticator apps", r.json()["detail"])
        s = self.client.post("/api/v1/auth/totp/setup").json()
        with patch("media_manager.config.JWT_SECRET_PERSISTENT", False):
            r = self.client.post("/api/v1/auth/totp/enable", json={"code": self.code_for(s["secret"])})
            self.assertEqual(r.status_code, 409)
        self.assertFalse(self.get_user().totp_enabled)

    def test_login_fails_closed_without_counting_failures(self):
        self.make_user()
        secret, codes = self.enrol()
        uid = self.get_user().id
        c = TestClient(app)
        tok = c.post("/api/v1/auth/login", json={"username": USER, "password": PASSWORD}).json()["temp_token"]
        with patch("media_manager.config.JWT_SECRET_PERSISTENT", False):
            for method, code in (("totp", self.code_for(secret, 30)), ("recovery", codes[0]), ("totp", "000000")):
                r = c.post("/api/v1/auth/verify-2fa", json={"temp_token": tok, "method": method, "code": code})
                self.assertEqual(r.status_code, 503, r.text)
            self.client.post("/api/v1/auth/login", json={"username": USER, "password": PASSWORD})
        async def _count():
            async with AsyncSessionLocal() as db:
                return await totp._recent_failures(db, uid)
        self.assertEqual(self.run_async(_count()), 0)
        # nothing was consumed: with a persistent key the same challenge and code still work
        r = c.post("/api/v1/auth/verify-2fa", json={"temp_token": tok, "method": "totp", "code": self.code_for(secret, 30)})
        self.assertEqual(r.status_code, 200, r.text)

    def test_signed_in_code_checks_fail_closed_and_do_not_count(self):
        self.make_user()
        secret, _ = self.enrol()
        uid = self.get_user().id
        with patch("media_manager.config.JWT_SECRET_PERSISTENT", False):
            r = self.client.post("/api/v1/auth/totp/recovery-codes", json={"code": self.code_for(secret)})
            self.assertEqual(r.status_code, 503)
        async def _count():
            async with AsyncSessionLocal() as db:
                return await totp._recent_failures(db, uid)
        self.assertEqual(self.run_async(_count()), 0)

    def test_undecryptable_secret_fails_closed_without_counting(self):
        self.make_user()
        secret, _ = self.enrol()
        uid = self.get_user().id
        c = TestClient(app)
        tok = c.post("/api/v1/auth/login", json={"username": USER, "password": PASSWORD}).json()["temp_token"]
        with patch.object(totp, "decrypt_secret", side_effect=ValueError("rotated")):
            r = c.post("/api/v1/auth/verify-2fa", json={"temp_token": tok, "method": "totp", "code": self.code_for(secret, 30)})
        self.assertEqual(r.status_code, 503)
        async def _count():
            async with AsyncSessionLocal() as db:
                return await totp._recent_failures(db, uid)
        self.assertEqual(self.run_async(_count()), 0)

    def test_resolve_jwt_secret_reports_persistence(self):
        import tempfile
        from media_manager import config
        self.assertTrue(config._resolve_jwt_secret_ex("x" * 40, None)[1])
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, ".jwt")
            first = config._resolve_jwt_secret_ex(None, f)
            self.assertTrue(first[1])
            self.assertEqual(config._resolve_jwt_secret_ex(None, f), first)
        secret, persistent = config._resolve_jwt_secret_ex(None, "/nonexistent-dir/x/.jwt")
        self.assertFalse(persistent)
        self.assertEqual(config._resolve_jwt_secret(None, None) != secret, True)


class TestTotpResetCli(Base):
    def run_cli(self, *args):
        from click.testing import CliRunner
        import main
        return CliRunner().invoke(main.cli, ["totp-reset", *args])

    def test_dry_run_is_default_and_changes_nothing(self):
        self.make_user()
        self.enrol()
        r = self.run_cli(USER)
        self.assertEqual(r.exit_code, 0, r.output)
        self.assertIn("Dry run", r.output)
        self.assertTrue(self.get_user().totp_enabled)
        self.assertEqual(len(self.recovery_rows()), 10)

    def test_yes_clears_totp_logs_and_signs_out(self):
        self.make_user()
        self.enrol()
        before = self.get_user().token_version or 0
        with self.assertLogs(level="WARNING") as cm:
            r = self.run_cli(USER, "--yes")
        self.assertEqual(r.exit_code, 0, r.output)
        self.assertTrue(any("[TOTP_RESET]" in m and USER in m and "cli" in m for m in cm.output))
        u = self.get_user()
        self.assertFalse(u.totp_enabled)
        self.assertIsNone(u.totp_secret_enc)
        self.assertEqual(u.totp_last_step, 0)
        self.assertEqual(self.recovery_rows(), [])
        self.assertEqual(u.token_version, before + 1)

    def test_unknown_user_is_an_error(self):
        r = self.run_cli("no_such_totp_user", "--yes")
        self.assertNotEqual(r.exit_code, 0)
        self.assertIn("No such user", r.output)


class TestAtomicLockoutAndEnable(Base):
    def test_concurrent_attempts_cannot_exceed_the_limit(self):
        self.make_user()
        uid = self.get_user().id

        async def attempt():
            async with AsyncSessionLocal() as db:
                try:
                    await totp.begin_attempt(db, uid)
                    return "ok"
                except Exception as e:
                    return getattr(e, "status_code", repr(e))

        async def _go():
            return await asyncio.gather(*[attempt() for _ in range(totp.MAX_FAILURES * 3)])
        res = self.run_async(_go())
        self.assertEqual(res.count("ok"), totp.MAX_FAILURES, res)
        self.assertEqual(res.count(429), totp.MAX_FAILURES * 2, res)

    def test_successful_attempt_is_refunded(self):
        self.make_user()
        secret, _ = self.enrol()
        uid = self.get_user().id

        async def _count():
            async with AsyncSessionLocal() as db:
                return await totp._recent_failures(db, uid)
        self.assertEqual(self.run_async(_count()), 0)

    def test_second_enable_loses_the_race_with_409_and_gets_no_codes(self):
        self.make_user()
        self.login()
        s = self.client.post("/api/v1/auth/totp/setup").json()
        real = auth_module.check_code_for_user
        uid = self.get_user().id

        async def racing(db, user, code, allow_recovery=False):
            await real(db, user, code, allow_recovery)
            # a parallel /enable finishes between this request's check and its write
            async with AsyncSessionLocal() as other:
                u = (await other.execute(select(User).where(User.id == uid))).scalar_one()
                u.totp_enabled = True
                await other.commit()
        with patch("media_manager.web.api.totp.check_code_for_user", racing):
            r = self.client.post("/api/v1/auth/totp/enable", json={"code": self.code_for(s["secret"])})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertNotIn("recovery_codes", r.json())
        self.assertEqual(self.recovery_rows(), [])


class TestTotpUi(unittest.TestCase):
    ROOT = os.path.join(os.path.dirname(__file__), "..")

    def read(self, *parts):
        with open(os.path.join(self.ROOT, *parts)) as fh:
            return fh.read()

    def test_login_step_supports_app_and_recovery_codes(self):
        html = self.read("media_manager", "web", "static", "index.html")
        step = html[html.index('id="login-2fa-step"'):]
        step = step[:step.index("</form>")]
        self.assertIn('autocomplete="one-time-code"', step)
        self.assertIn('inputmode="numeric"', step)
        self.assertIn('id="login-2fa-recovery"', step)
        js = self.read("media_manager", "web", "static", "js", "auth.js")
        self.assertIn("method: pendingMethod", js)
        self.assertIn("\\d{6}", js)  # auto-submit on the sixth digit

    def test_account_js_is_safe(self):
        js = self.read("media_manager", "web", "static", "js", "account.js")
        self.assertIn("parseApiJson", js)
        self.assertNotIn("res.json()", js)
        self.assertNotIn("alert(", js)
        self.assertNotIn("innerHTML =", js.replace("list.innerHTML = '';", ""))

    def test_no_cdn_and_dependencies_declared(self):
        html = self.read("media_manager", "web", "static", "index.html")
        self.assertNotIn("cdn", html.lower().replace("cdn-cgi", ""))
        req = self.read("requirements.txt")
        self.assertIn("segno", req)
        self.assertIn("cryptography", req)


class TestPolicyRedactsAdminReads(Base):
    """An admin without an authenticator (policy on) is treated as a non-admin by
    read handlers that serve every role: redacted, not 403."""
    PATH = "/media/Movies/_TotpRedact_Movie_ (2021)/_TotpRedact_Movie_ (2021).mkv"

    def setUp(self):
        super().setUp()
        from media_manager.models import MediaItem
        self.MediaItem = MediaItem
        self.run_async(self._rm_item())
        async def _add():
            async with AsyncSessionLocal() as db:
                db.add(MediaItem(path=self.PATH, title="_TotpRedact_Movie_", media_type="movie",
                                 resolution="1080p", video_codec="hevc", audio_codec="eac3", quality_score=77,
                                 storage_volume="vol1", size_bytes=1, height=1080, width=1920,
                                 audio_channels=6, bitrate=1, file_created_at=datetime.utcnow()))
                await db.commit()
        self.run_async(_add())
        self.addCleanup(lambda: self.run_async(self._rm_item()))
        self.make_user(ADMIN, role="admin")
        self.login(self.client, ADMIN)

    async def _rm_item(self):
        async with AsyncSessionLocal() as db:
            await db.execute(delete(self.MediaItem).where(self.MediaItem.path == self.PATH))
            await db.commit()

    def set_policy(self, on):
        async def _go():
            async with AsyncSessionLocal() as db:
                await totp.save_policy(db, on)
        self.run_async(_go())

    def items(self, q="_TotpRedact_"):
        r = self.client.get("/api/v1/inventory/items", params={"q": q})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["items"]

    def test_inventory_redacted_for_unenrolled_admin_when_policy_on(self):
        self.set_policy(True)
        rows = self.items()
        self.assertEqual(len(rows), 1)
        for f in ("path", "storage_volume", "video_codec", "audio_codec", "quality_score"):
            self.assertNotIn(f, rows[0])
        # path/codec matching is an admin-only search: no hit by codec
        self.assertEqual(self.items(q="hevc"), [])

    def test_inventory_full_for_admin_when_policy_off(self):
        rows = self.items()
        self.assertEqual(rows[0]["path"], self.PATH)
        self.assertEqual(rows[0]["quality_score"], 77)
        self.assertEqual(len(self.items(q="hevc")) >= 1, True)

    def test_inventory_full_for_enrolled_admin_when_policy_on(self):
        self.set_policy(True)
        s = self.client.post("/api/v1/auth/totp/setup").json()
        e = self.client.post("/api/v1/auth/totp/enable", json={"code": self.code_for(s["secret"])})
        self.assertEqual(e.status_code, 200, e.text)
        rows = self.items()
        self.assertEqual(rows[0]["path"], self.PATH)
        self.assertEqual(rows[0]["video_codec"], "hevc")

    def _search_requester(self):
        """requested_by on a remote result that someone else asked for."""
        from unittest.mock import AsyncMock
        from media_manager.web.api import integrations as core
        item = {"title": "zzqq", "requested_by": "someone-else"}
        with patch.object(core, "_get_request_user_mappings", AsyncMock(return_value=({1: "someone-else"}, {}, {}))), \
             patch.object(core, "_get_radarr_tmdb_ids", AsyncMock(return_value=set())), \
             patch.object(core, "_get_sonarr_tvdb_ids", AsyncMock(return_value=set())):
            asyncio.run(self._redact([item]))
        return item["requested_by"]

    async def _redact(self, items):
        from media_manager.web.api.integrations import redact_requesters
        async with AsyncSessionLocal() as db:
            me = (await db.execute(select(User).where(User.username == ADMIN))).scalar_one()
            await redact_requesters(db, me, items)

    def test_search_requesters_hidden_from_unenrolled_admin_when_policy_on(self):
        self.set_policy(True)
        self.assertIsNone(self._search_requester())

    def test_search_requesters_loaded_for_admin_when_policy_off(self):
        self.assertEqual(self._search_requester(), "someone-else")


if __name__ == "__main__":
    unittest.main()
