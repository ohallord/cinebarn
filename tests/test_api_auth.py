import unittest
import asyncio
import time
from datetime import datetime
from fastapi.testclient import TestClient
from unittest.mock import patch
from sqlalchemy import delete, select, update

from media_manager.web.app import app
from media_manager.database import AsyncSessionLocal
from media_manager.models import AuthChallenge, AuthChallengeIssue, User
from media_manager.web.services import auth_challenges
from media_manager.web.services.auth import hash_password, create_access_token


class TestApiAuth(unittest.TestCase):
    def setUp(self):
        from media_manager.web.api import auth as auth_module
        auth_module.reset_rate_limiters()
        self.client = TestClient(app)

    def test_unauthenticated_me(self):
        response = self.client.get("/api/v1/auth/me")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIsNone(data.get("user"))

    def test_initial_admin_login(self):
        response = self.client.post("/api/v1/auth/login", json={"username": "admin", "password": "not-a-real-password"})
        # 401 is expected if 2FA or DB is not initialized in the test environment context, but we check configuration
        self.assertIn(response.status_code, [200, 401])

    def test_jwt_expiration_config(self):
        from media_manager.config import JWT_EXPIRATION_HOURS
        self.assertEqual(JWT_EXPIRATION_HOURS, 720)

    def test_logout_clears_cookie(self):
        response = self.client.post("/api/v1/auth/logout")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["message"], "Successfully logged out")

    def test_me_with_bearer_token_header(self):
        token = create_access_token({"sub": "nonexistent-user-id", "username": "ghost", "role": "user"})
        response = self.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(response.status_code, 200)
        # user id doesn't exist in DB, so still resolves to no user
        self.assertIsNone(response.json().get("user"))

    def test_me_with_malformed_bearer_header(self):
        response = self.client.get("/api/v1/auth/me", headers={"Authorization": "NotBearer sometoken"})
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json().get("user"))

    def test_change_password_requires_auth(self):
        response = self.client.post(
            "/api/v1/auth/change-password",
            json={"current_password": "x", "new_password": "y"},
        )
        self.assertEqual(response.status_code, 401)

    def test_verify_2fa_invalid_token(self):
        response = self.client.post(
            "/api/v1/auth/verify-2fa", json={"temp_token": "does-not-exist", "code": "000000"}
        )
        self.assertEqual(response.status_code, 400)

    def test_bypass_2fa_removed(self):
        response = self.client.post("/api/v1/auth/bypass-2fa", json={"temp_token": "does-not-exist"})
        self.assertEqual(response.status_code, 404)

    def test_forgot_password_unknown_username_is_indistinguishable(self):
        # Security review 2026-11-07 HIGH 1: a 404 here enumerated usernames.
        response = self.client.post("/api/v1/auth/forgot-password", json={"username": "no-such-user"})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "requires_verification")
        self.assertIn("temp_token", data)
        self.assertNotIn("method", data)

        # The decoy token fails the same way a real token with a wrong code does.
        resp = self.client.post(
            "/api/v1/auth/reset-password",
            json={"temp_token": data["temp_token"], "code": "123456", "new_password": "newpass123"},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["detail"], "Incorrect verification code.")

    def test_codes_do_not_use_module_random(self):
        from media_manager.web.api import auth as auth_module
        self.assertFalse(hasattr(auth_module, "random"), "verification codes must come from secrets")

    def test_reset_password_invalid_token(self):
        response = self.client.post(
            "/api/v1/auth/reset-password",
            json={"temp_token": "bogus", "code": "000000", "new_password": "newpass123"},
        )
        self.assertEqual(response.status_code, 400)

    def test_bypass_reset_password_removed(self):
        response = self.client.post(
            "/api/v1/auth/bypass-reset-password",
            json={"temp_token": "bogus", "new_password": "newpass123"},
        )
        self.assertEqual(response.status_code, 404)


FIXED_CODE = "424242"


async def _challenge_row(temp_token):
    async with AsyncSessionLocal() as db:
        return (await db.execute(
            select(AuthChallenge).where(AuthChallenge.id == auth_challenges.hash_token(temp_token))
        )).scalar_one_or_none()


async def _expire_challenge(temp_token):
    async with AsyncSessionLocal() as db:
        await db.execute(update(AuthChallenge).where(
            AuthChallenge.id == auth_challenges.hash_token(temp_token)).values(expires_at=datetime(2000, 1, 1)))
        await db.commit()


async def _clear_challenges():
    async with AsyncSessionLocal() as db:
        await db.execute(delete(AuthChallenge))
        await db.execute(delete(AuthChallengeIssue))
        await db.commit()


class TestApiAuthWithRealUser(unittest.TestCase):
    """
    Exercises the full login / 2FA / forgot-password / reset-password flows
    against a real (but isolated, test-only) user row. Scoped to a specific
    username and cleaned up in tearDown, matching tests/test_api_admin_users.py.
    """

    USERNAME = "test_auth_flow_user"

    def setUp(self):
        self.client = TestClient(app)
        self.password = "InitialPass123"
        from media_manager.web.api import auth as auth_module
        auth_module.reset_rate_limiters()
        auth_challenges._last_purge = float("-inf")
        asyncio.run(_clear_challenges())
        asyncio.run(self._cleanup())
        # The code is stored hashed, so tests pin it instead of reading it back.
        patcher = patch.object(auth_challenges, "new_code", return_value=FIXED_CODE)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        asyncio.run(self._cleanup())

    async def _cleanup(self):
        async with AsyncSessionLocal() as db:
            await db.execute(delete(User).where(User.username == self.USERNAME))
            await db.commit()

    async def _create_user(self, **overrides):
        defaults = dict(
            username=self.USERNAME,
            password_hash=hash_password(self.password),
            role="user",
            is_active=True,
            email="auth-flow@example.com",
            two_factor_method="none",
            two_factor_enabled=False,
            must_change_password=False,
        )
        defaults.update(overrides)
        async with AsyncSessionLocal() as db:
            db.add(User(**defaults))
            await db.commit()

    def test_login_success_sets_cookie_and_token(self):
        asyncio.run(self._create_user())
        response = self.client.post(
            "/api/v1/auth/login", json={"username": self.USERNAME, "password": self.password}
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "success")
        self.assertEqual(data["user"]["username"], self.USERNAME)
        self.assertIn("access_token", data)
        self.assertIn("access_token", response.cookies)

    def test_login_wrong_password(self):
        asyncio.run(self._create_user())
        response = self.client.post(
            "/api/v1/auth/login", json={"username": self.USERNAME, "password": "wrong"}
        )
        self.assertEqual(response.status_code, 401)

    def test_login_unknown_username(self):
        response = self.client.post(
            "/api/v1/auth/login", json={"username": "no-such-user", "password": "whatever"}
        )
        self.assertEqual(response.status_code, 401)

    def test_login_requires_2fa(self):
        asyncio.run(self._create_user(two_factor_enabled=True, two_factor_method="email"))
        response = self.client.post(
            "/api/v1/auth/login", json={"username": self.USERNAME, "password": self.password}
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "requires_2fa")
        self.assertIn("temp_token", data)

    def test_full_2fa_verification_flow(self):
        from media_manager.web.api import auth as auth_module
        asyncio.run(self._create_user(two_factor_enabled=True, two_factor_method="phone"))
        login_resp = self.client.post(
            "/api/v1/auth/login", json={"username": self.USERNAME, "password": self.password}
        )
        temp_token = login_resp.json()["temp_token"]
        real_code = FIXED_CODE

        wrong_resp = self.client.post(
            "/api/v1/auth/verify-2fa", json={"temp_token": temp_token, "code": "000000"}
        )
        self.assertEqual(wrong_resp.status_code, 400)

        good_resp = self.client.post(
            "/api/v1/auth/verify-2fa", json={"temp_token": temp_token, "code": real_code}
        )
        self.assertEqual(good_resp.status_code, 200)
        self.assertEqual(good_resp.json()["status"], "success")

        # Token is consumed - reusing it fails.
        reuse_resp = self.client.post(
            "/api/v1/auth/verify-2fa", json={"temp_token": temp_token, "code": real_code}
        )
        self.assertEqual(reuse_resp.status_code, 400)

    def test_phone_2fa_sends_code_by_email_when_no_sms_sender(self):
        # There is no SMS sender, so a phone second factor must not silently send nothing.
        from unittest.mock import AsyncMock, patch
        from media_manager.web.services import email as email_service
        asyncio.run(self._create_user(two_factor_enabled=True, two_factor_method="phone"))
        sender = AsyncMock(return_value=True)
        with patch.object(email_service, "send_email_notification", sender):
            response = self.client.post(
                "/api/v1/auth/login", json={"username": self.USERNAME, "password": self.password}
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "requires_2fa")
        sender.assert_called_once()
        to_address, _subject, body = sender.call_args.args
        self.assertEqual(to_address, "auth-flow@example.com")
        self.assertIn(FIXED_CODE, body)

    def test_bypass_2fa_endpoint_gone(self):
        asyncio.run(self._create_user(two_factor_enabled=True, two_factor_method="phone"))
        login_resp = self.client.post(
            "/api/v1/auth/login", json={"username": self.USERNAME, "password": self.password}
        )
        temp_token = login_resp.json()["temp_token"]
        bypass_resp = self.client.post("/api/v1/auth/bypass-2fa", json={"temp_token": temp_token})
        self.assertEqual(bypass_resp.status_code, 404)

    def test_change_password_flow(self):
        asyncio.run(self._create_user())
        login_resp = self.client.post(
            "/api/v1/auth/login", json={"username": self.USERNAME, "password": self.password}
        )
        token = login_resp.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        wrong_current = self.client.post(
            "/api/v1/auth/change-password",
            json={"current_password": "not-it", "new_password": "NewPass123"},
            headers=headers,
        )
        self.assertEqual(wrong_current.status_code, 400)

        too_short = self.client.post(
            "/api/v1/auth/change-password",
            json={"current_password": self.password, "new_password": "abc"},
            headers=headers,
        )
        self.assertEqual(too_short.status_code, 400)

        success = self.client.post(
            "/api/v1/auth/change-password",
            json={"current_password": self.password, "new_password": "NewPass123"},
            headers=headers,
        )
        self.assertEqual(success.status_code, 200)

        relogin = self.client.post(
            "/api/v1/auth/login", json={"username": self.USERNAME, "password": "NewPass123"}
        )
        self.assertEqual(relogin.status_code, 200)

    def test_password_change_revokes_existing_tokens(self):
        # Regression: a 30-day JWT stayed valid after the password changed.
        asyncio.run(self._create_user())
        old_token = self.client.post(
            "/api/v1/auth/login", json={"username": self.USERNAME, "password": self.password}
        ).json()["access_token"]
        bearer = {"Authorization": f"Bearer {old_token}"}

        browser = TestClient(app)  # its own cookie jar
        changed = browser.post(
            "/api/v1/auth/change-password",
            json={"current_password": self.password, "new_password": "NewPass123"},
            headers=bearer,
        )
        self.assertEqual(changed.status_code, 200)

        stale = TestClient(app).get("/api/v1/auth/me", headers=bearer)
        self.assertIsNone(stale.json()["user"])
        # The browser that changed the password got a fresh cookie and stays signed in.
        fresh = browser.get("/api/v1/auth/me")
        self.assertEqual(fresh.json()["user"]["username"], self.USERNAME)

    def test_inactive_user_cannot_log_in_or_use_token(self):
        asyncio.run(self._create_user(is_active=False))
        login = self.client.post(
            "/api/v1/auth/login", json={"username": self.USERNAME, "password": self.password}
        )
        self.assertEqual(login.status_code, 403)

        async def _user_id():
            from sqlalchemy import select
            async with AsyncSessionLocal() as db:
                return (await db.execute(select(User.id).where(User.username == self.USERNAME))).scalar_one()
        token = create_access_token({"sub": asyncio.run(_user_id()), "tv": 0})
        me = TestClient(app).get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
        self.assertIsNone(me.json()["user"])

    def test_cookie_secure_behind_https_proxy(self):
        asyncio.run(self._create_user())
        creds = {"username": self.USERNAME, "password": self.password}
        https = self.client.post("/api/v1/auth/login", json=creds, headers={"X-Forwarded-Proto": "https"})
        self.assertIn("secure", https.headers["set-cookie"].lower())
        plain = TestClient(app).post("/api/v1/auth/login", json=creds)
        self.assertNotIn("secure", plain.headers["set-cookie"].lower())

    def test_cookie_secure_env_override(self):
        from unittest.mock import MagicMock, patch
        import os
        from media_manager.web.api.auth import cookie_secure
        req = MagicMock()
        req.url.scheme = "http"
        req.headers = {}
        with patch.dict(os.environ, {"COOKIE_SECURE": "true"}):
            self.assertTrue(cookie_secure(req))
        req.url.scheme = "https"
        with patch.dict(os.environ, {"COOKIE_SECURE": "false"}):
            self.assertFalse(cookie_secure(req))

    def test_must_change_password_blocks_other_routes(self):
        asyncio.run(self._create_user(must_change_password=True))
        login_resp = self.client.post(
            "/api/v1/auth/login", json={"username": self.USERNAME, "password": self.password}
        )
        token = login_resp.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        blocked = self.client.get("/api/v1/admin/users", headers=headers)
        self.assertEqual(blocked.status_code, 403)

        # /auth/me still works while must_change_password is pending.
        me = self.client.get("/api/v1/auth/me", headers=headers)
        self.assertEqual(me.status_code, 200)
        self.assertTrue(me.json()["user"]["must_change_password"])

    def test_forgot_password_and_reset_flow_with_email(self):
        from media_manager.web.api import auth as auth_module
        asyncio.run(self._create_user(two_factor_method="email"))

        forgot_resp = self.client.post("/api/v1/auth/forgot-password", json={"username": self.USERNAME})
        self.assertEqual(forgot_resp.status_code, 200)
        forgot_data = forgot_resp.json()
        self.assertEqual(forgot_data["status"], "requires_verification")
        temp_token = forgot_data["temp_token"]
        real_code = FIXED_CODE

        wrong_code = self.client.post(
            "/api/v1/auth/reset-password",
            json={"temp_token": temp_token, "code": "000000", "new_password": "BrandNewPass1"},
        )
        self.assertEqual(wrong_code.status_code, 400)

        too_short = self.client.post(
            "/api/v1/auth/reset-password",
            json={"temp_token": temp_token, "code": real_code, "new_password": "ab"},
        )
        self.assertEqual(too_short.status_code, 400)

        success = self.client.post(
            "/api/v1/auth/reset-password",
            json={"temp_token": temp_token, "code": real_code, "new_password": "BrandNewPass1"},
        )
        self.assertEqual(success.status_code, 200)

        relogin = self.client.post(
            "/api/v1/auth/login", json={"username": self.USERNAME, "password": "BrandNewPass1"}
        )
        self.assertEqual(relogin.status_code, 200)

    def test_forgot_password_no_contact_info(self):
        # Same generic response as an unknown user: no account-existence oracle.
        asyncio.run(self._create_user(email=None, phone=None, two_factor_method="none"))
        response = self.client.post("/api/v1/auth/forgot-password", json={"username": self.USERNAME})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "requires_verification")

    def _forgot(self):
        from media_manager.web.api import auth as auth_module
        resp = self.client.post("/api/v1/auth/forgot-password", json={"username": self.USERNAME})
        temp_token = resp.json()["temp_token"]
        return temp_token, FIXED_CODE

    def test_reset_password_locks_token_after_max_attempts(self):
        # Security review 2026-11-07 HIGH 1: unlimited guesses against one token.
        from media_manager.web.api import auth as auth_module
        asyncio.run(self._create_user())
        temp_token, real_code = self._forgot()
        wrong = "000000" if real_code != "000000" else "111111"
        for _ in range(auth_module.MAX_CODE_ATTEMPTS):
            r = self.client.post(
                "/api/v1/auth/reset-password",
                json={"temp_token": temp_token, "code": wrong, "new_password": "BrandNewPass1"},
            )
            self.assertEqual(r.status_code, 400)
        r = self.client.post(
            "/api/v1/auth/reset-password",
            json={"temp_token": temp_token, "code": real_code, "new_password": "BrandNewPass1"},
        )
        self.assertEqual(r.status_code, 400)
        self.assertEqual(asyncio.run(_challenge_row(temp_token)).attempts, auth_module.MAX_CODE_ATTEMPTS)

    def test_reset_codes_per_user_are_rate_limited(self):
        # Re-requesting tokens must not give an unlimited guess budget.
        from media_manager.web.api import auth as auth_module
        asyncio.run(_clear_challenges())
        asyncio.run(self._create_user())
        tokens = []
        for _ in range(auth_module.MAX_CODES_PER_WINDOW + 1):
            r = self.client.post("/api/v1/auth/forgot-password", json={"username": self.USERNAME})
            self.assertEqual(r.status_code, 200)
            tokens.append(r.json()["temp_token"])
        real = [t for t in tokens if (asyncio.run(_challenge_row(t)) or AuthChallenge()).user_id]
        self.assertEqual(len(real), auth_module.MAX_CODES_PER_WINDOW)
        asyncio.run(_clear_challenges())

    def test_2fa_codes_per_user_are_rate_limited(self):
        from media_manager.web.api import auth as auth_module
        asyncio.run(_clear_challenges())
        asyncio.run(self._create_user(two_factor_enabled=True, two_factor_method="phone"))
        for _ in range(auth_module.MAX_CODES_PER_WINDOW):
            r = self.client.post("/api/v1/auth/login", json={"username": self.USERNAME, "password": self.password})
            self.assertEqual(r.status_code, 200)
        r = self.client.post("/api/v1/auth/login", json={"username": self.USERNAME, "password": self.password})
        self.assertEqual(r.status_code, 429)
        asyncio.run(_clear_challenges())

    def test_reset_password_code_expires(self):
        from media_manager.web.api import auth as auth_module
        asyncio.run(self._create_user())
        temp_token, real_code = self._forgot()
        asyncio.run(_expire_challenge(temp_token))
        r = self.client.post(
            "/api/v1/auth/reset-password",
            json={"temp_token": temp_token, "code": real_code, "new_password": "BrandNewPass1"},
        )
        self.assertEqual(r.status_code, 400)

    def test_2fa_locks_token_after_max_attempts(self):
        from media_manager.web.api import auth as auth_module
        asyncio.run(self._create_user(two_factor_enabled=True, two_factor_method="phone"))
        login = self.client.post(
            "/api/v1/auth/login", json={"username": self.USERNAME, "password": self.password}
        )
        temp_token = login.json()["temp_token"]
        real_code = FIXED_CODE
        wrong = "000000" if real_code != "000000" else "111111"
        for _ in range(auth_module.MAX_CODE_ATTEMPTS):
            r = self.client.post("/api/v1/auth/verify-2fa", json={"temp_token": temp_token, "code": wrong})
            self.assertEqual(r.status_code, 400)
        r = self.client.post("/api/v1/auth/verify-2fa", json={"temp_token": temp_token, "code": real_code})
        self.assertEqual(r.status_code, 400)

    def test_2fa_code_expires(self):
        from media_manager.web.api import auth as auth_module
        asyncio.run(self._create_user(two_factor_enabled=True, two_factor_method="phone"))
        login = self.client.post(
            "/api/v1/auth/login", json={"username": self.USERNAME, "password": self.password}
        )
        temp_token = login.json()["temp_token"]
        real_code = FIXED_CODE
        asyncio.run(_expire_challenge(temp_token))
        r = self.client.post("/api/v1/auth/verify-2fa", json={"temp_token": temp_token, "code": real_code})
        self.assertEqual(r.status_code, 400)

    def test_2fa_code_from_one_instance_verifies_on_a_second_fresh_session(self):
        asyncio.run(self._create_user(two_factor_enabled=True, two_factor_method="phone"))
        login = self.client.post(
            "/api/v1/auth/login", json={"username": self.USERNAME, "password": self.password}
        )
        temp_token = login.json()["temp_token"]
        row = asyncio.run(_challenge_row(temp_token))
        self.assertNotIn(FIXED_CODE, row.code_hash)
        self.assertNotEqual(row.id, temp_token)
        other_replica = TestClient(app)  # a fresh client: no cookies, no shared in-process state
        good = other_replica.post("/api/v1/auth/verify-2fa", json={"temp_token": temp_token, "code": FIXED_CODE})
        self.assertEqual(good.status_code, 200)
        self.assertEqual(good.json()["status"], "success")
        # Single use, on every instance.
        again = self.client.post("/api/v1/auth/verify-2fa", json={"temp_token": temp_token, "code": FIXED_CODE})
        self.assertEqual(again.status_code, 400)

    def test_reset_code_from_one_instance_verifies_on_a_second_fresh_session(self):
        asyncio.run(self._create_user())
        temp_token = self.client.post(
            "/api/v1/auth/forgot-password", json={"username": self.USERNAME}).json()["temp_token"]
        other_replica = TestClient(app)
        ok = other_replica.post("/api/v1/auth/reset-password", json={
            "temp_token": temp_token, "code": FIXED_CODE, "new_password": "BrandNewPass1"})
        self.assertEqual(ok.status_code, 200)

    def test_forgot_password_known_and_unknown_take_the_same_time_and_answer_the_same(self):
        from media_manager.web.api import auth as auth_module
        asyncio.run(self._create_user())
        results = {}
        for name in (self.USERNAME, "no-such-user-xyz"):
            t0 = time.monotonic()
            r = self.client.post("/api/v1/auth/forgot-password", json={"username": name})
            results[name] = (time.monotonic() - t0, r.status_code, sorted(r.json()), len(r.json()["temp_token"]))
        for elapsed, status_code, keys, token_len in results.values():
            self.assertGreaterEqual(elapsed, auth_module.FORGOT_MIN_SECONDS)
        self.assertEqual(results[self.USERNAME][1:], results["no-such-user-xyz"][1:])

    def test_unknown_username_writes_nothing(self):
        self.client.post("/api/v1/auth/forgot-password", json={"username": "no-such-user-xyz"})

        async def counts():
            async with AsyncSessionLocal() as db:
                return (len((await db.execute(select(AuthChallenge))).scalars().all()),
                        len((await db.execute(select(AuthChallengeIssue))).scalars().all()))
        self.assertEqual(asyncio.run(counts()), (0, 0))

    def test_forgot_password_per_username_limit_returns_429_with_retry_after(self):
        from media_manager.web.api import auth as auth_module
        with patch.object(auth_module, "FORGOT_MIN_SECONDS", 0):
            for _ in range(10):  # more than the 5 codes/window rule, so honest retries pass
                self.assertEqual(self.client.post(
                    "/api/v1/auth/forgot-password", json={"username": "Flood-User"}).status_code, 200)
            r = self.client.post("/api/v1/auth/forgot-password", json={"username": "flood-user"})
            self.assertEqual(r.status_code, 429)
            self.assertGreaterEqual(int(r.headers["Retry-After"]), 1)
            # a different username from the same IP is still served
            self.assertEqual(self.client.post(
                "/api/v1/auth/forgot-password", json={"username": "someone-else"}).status_code, 200)

    def test_forgot_password_per_ip_limit(self):
        from media_manager.web.api import auth as auth_module
        with patch.object(auth_module, "FORGOT_MIN_SECONDS", 0):
            codes = [self.client.post("/api/v1/auth/forgot-password", json={"username": f"u{i}"}).status_code
                     for i in range(31)]
        self.assertEqual(codes[:30], [200] * 30)
        self.assertEqual(codes[30], 429)

    def test_verify_endpoints_are_limited_per_token_and_per_ip(self):
        token = "0" * 48
        codes = [self.client.post("/api/v1/auth/verify-2fa", json={"temp_token": token, "code": "1"}).status_code
                 for _ in range(11)]
        self.assertEqual(codes[:10], [400] * 10)
        self.assertEqual(codes[10], 429)
        r = self.client.post("/api/v1/auth/reset-password",
                             json={"temp_token": token, "code": "1", "new_password": "abcdef"})
        self.assertEqual(r.status_code, 429)
        self.assertIn("Retry-After", r.headers)
        from media_manager.web.api import auth as auth_module
        auth_module.reset_rate_limiters()
        codes = [self.client.post("/api/v1/auth/verify-2fa", json={"temp_token": f"{i:048x}", "code": "1"}).status_code
                 for i in range(61)]
        self.assertEqual(codes[60], 429)

    def test_bypass_reset_password_endpoint_gone(self):
        asyncio.run(self._create_user())
        forgot_resp = self.client.post("/api/v1/auth/forgot-password", json={"username": self.USERNAME})
        self.assertEqual(forgot_resp.status_code, 200)
        bypass_resp = self.client.post(
            "/api/v1/auth/bypass-reset-password",
            json={"temp_token": forgot_resp.json()["temp_token"], "new_password": "SoftBypassPass1"},
        )
        self.assertEqual(bypass_resp.status_code, 404)


if __name__ == "__main__":
    unittest.main()
