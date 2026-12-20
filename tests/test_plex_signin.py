"""Sign in with Plex (PIN flow): plex.tv is always mocked, nothing here touches the network."""
import asyncio
import base64
import json
import logging
import time
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from media_manager.database import AsyncSessionLocal
from media_manager.integrations.plex import PlexClient
from media_manager.integrations.plextv import PlexTvClient, PlexTvError, PlexPinExpired
from media_manager.models import AuthChallenge, AuthChallengeIssue, IntegrationConfig, RecoveryCode, User
from media_manager.web.api import auth as auth_module
from media_manager.web.api import plex_signin as api
from media_manager.web.app import app
from media_manager.web.services import auth_challenges, plex_signin as plex_service, totp
from media_manager.web.services.auth import hash_password

USER = "test_plex_user"
OTHER = "test_plex_other"
ADMIN = "test_plex_admin"
PASSWORD = "pw-test-1234"
NAMES = [USER, OTHER, ADMIN, "plexdan", "plexdan-2"]
MACHINE = "machine-abc"
SECRET_TOKEN = "PLEX-USER-TOKEN-SHOULD-NEVER-LEAK"
ACCOUNT = {"id": "4242", "username": "plexdan", "email": "plexdan@example.com"}


def run_pin_flow(client, purpose="login", account=ACCOUNT, servers=(MACHINE,), token=SECRET_TOKEN, poll_token="auto",
                 password=PASSWORD):
    """Start a pin and poll it once with plex.tv mocked. Returns (start_response, poll_response)."""
    with patch.object(PlexTvClient, "create_pin", AsyncMock(return_value={"id": 77, "code": "ABCD1234"})):
        body = {"purpose": purpose}
        if purpose == "link" and password is not None:
            body["password"] = password
        start = client.post("/api/v1/auth/plex/pin", json=body)
    if start.status_code != 200:
        return start, None
    got = token if poll_token == "auto" else poll_token
    with patch.object(PlexTvClient, "get_pin_token", AsyncMock(return_value=got)), \
            patch.object(PlexTvClient, "get_account", AsyncMock(return_value=account)), \
            patch.object(PlexTvClient, "get_server_ids", AsyncMock(return_value=set(servers))), \
            patch.object(PlexTvClient, "delete_pin", AsyncMock(return_value=None)), \
            patch.object(PlexClient, "get_machine_identifier", AsyncMock(return_value=MACHINE)):
        poll = client.get("/api/v1/auth/plex/pin/77")
    return start, poll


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
            await db.execute(delete(IntegrationConfig).where(
                IntegrationConfig.service_name.in_([totp.POLICY_SERVICE, "plex"])))
            await db.commit()

    def make_user(self, username=USER, role="user", password=True, **kw):
        async def _go():
            async with AsyncSessionLocal() as db:
                fields = dict(is_active=True, must_change_password=False, email=f"{username}@example.com")
                fields.update(kw)
                u = User(username=username, password_hash=hash_password(PASSWORD) if password else None,
                         role=role, **fields)
                db.add(u)
                await db.commit()
                return u.id
        return self.run_async(_go())

    def get_user(self, username=USER):
        async def _go():
            async with AsyncSessionLocal() as db:
                return (await db.execute(select(User).where(User.username == username))).scalar_one_or_none()
        return self.run_async(_go())

    def configure_plex(self, enabled=True):
        async def _go():
            async with AsyncSessionLocal() as db:
                db.add(IntegrationConfig(service_name="plex", api_url="http://plex:32400",
                                         api_key_encrypted="server-token", enabled=enabled, status="HEALTHY"))
                await db.commit()
        self.run_async(_go())

    def set_policy(self, **kw):
        async def _go():
            async with AsyncSessionLocal() as db:
                await totp.save_policy(db, **kw)
        self.run_async(_go())

    def login(self, client, username=USER):
        r = client.post("/api/v1/auth/login", json={"username": username, "password": PASSWORD})
        self.assertEqual(r.status_code, 200, r.text)
        return r

    def setup_signin(self, **policy):
        self.configure_plex()
        self.set_policy(plex_signin_enabled=True, **policy)

    def link(self, username=USER, external_id=ACCOUNT["id"]):
        async def _go():
            async with AsyncSessionLocal() as db:
                u = (await db.execute(select(User).where(User.username == username))).scalar_one()
                u.auth_provider = "plex"
                u.external_id = external_id
                await db.commit()
        self.run_async(_go())


class TestProvidersButton(Base):
    def test_hidden_when_plex_not_configured(self):
        r = self.client.get("/api/v1/auth/providers")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"plex": False, "jellyfin": False, "emby": False, "oidc": False, "oidc_name": ""})

    def test_hidden_when_configured_but_not_enabled_by_admin(self):
        self.configure_plex()
        self.assertEqual(self.client.get("/api/v1/auth/providers").json(), {"plex": False, "jellyfin": False, "emby": False, "oidc": False, "oidc_name": ""})

    def test_hidden_when_enabled_but_plex_integration_disabled(self):
        self.configure_plex(enabled=False)
        self.set_policy(plex_signin_enabled=True)
        self.assertEqual(self.client.get("/api/v1/auth/providers").json(), {"plex": False, "jellyfin": False, "emby": False, "oidc": False, "oidc_name": ""})

    def test_shown_when_configured_and_enabled(self):
        self.setup_signin()
        self.assertEqual(self.client.get("/api/v1/auth/providers").json(), {"plex": True, "jellyfin": False, "emby": False, "oidc": False, "oidc_name": ""})

    def test_html_has_button_hidden_by_default(self):
        html = open("media_manager/web/static/index.html", encoding="utf-8").read()
        self.assertIn('id="plex-login-btn"', html)
        tag = html[html.index('id="plex-login-btn"') - 40: html.index('id="plex-login-btn"') + 200]
        self.assertIn("hidden", tag)


class TestPinEndpoints(Base):
    def test_start_requires_no_auth_and_returns_auth_url_without_token(self):
        self.setup_signin()
        start, _ = run_pin_flow(self.client)
        self.assertEqual(start.status_code, 200, start.text)
        body = start.json()
        self.assertEqual(body["pin_id"], 77)
        self.assertTrue(body["auth_url"].startswith("https://app.plex.tv/auth"))
        self.assertIn("ABCD1234", body["auth_url"])
        self.assertNotIn(SECRET_TOKEN, start.text)

    def test_start_refused_when_signin_disabled(self):
        self.configure_plex()
        r = self.client.post("/api/v1/auth/plex/pin", json={})
        self.assertEqual(r.status_code, 404)

    def test_start_is_rate_limited(self):
        self.setup_signin()
        with patch.object(api, "_pin_start_ip_limiter", auth_module.SlidingWindowLimiter(2, 60)), \
                patch.object(PlexTvClient, "create_pin", AsyncMock(return_value={"id": 1, "code": "AAAA"})):
            codes = [self.client.post("/api/v1/auth/plex/pin", json={}).status_code for _ in range(4)]
        self.assertEqual(codes[:2], [200, 200])
        self.assertIn(429, codes)

    def test_poll_is_rate_limited(self):
        self.setup_signin()
        with patch.object(api, "_pin_poll_ip_limiter", auth_module.SlidingWindowLimiter(2, 60)):
            codes = [self.client.get("/api/v1/auth/plex/pin/77").status_code for _ in range(4)]
        self.assertIn(429, codes)

    def test_poll_without_the_cookie_that_started_the_pin_is_refused(self):
        self.setup_signin()
        self.link_account_user()
        start, _ = run_pin_flow(self.client, poll_token=None)
        self.assertEqual(start.status_code, 200)
        with patch.object(PlexTvClient, "get_pin_token", AsyncMock(return_value=SECRET_TOKEN)) as m:
            r = self.other_client.get("/api/v1/auth/plex/pin/77")
        self.assertEqual(r.status_code, 400)
        m.assert_not_awaited()
        self.assertNotIn("access_token", r.text)

    def test_poll_with_wrong_pin_id_in_path_is_refused(self):
        self.setup_signin()
        start, _ = run_pin_flow(self.client, poll_token=None)
        r = self.client.get("/api/v1/auth/plex/pin/78")
        self.assertEqual(r.status_code, 400)

    def test_tampered_cookie_is_refused(self):
        self.setup_signin()
        run_pin_flow(self.client, poll_token=None)
        self.client.cookies.set("plex_pin", "gAAAA" + "0" * 64,
                                path="/api/v1/auth/plex")
        self.assertEqual(self.client.get("/api/v1/auth/plex/pin/77").status_code, 400)

    def test_pending_pin(self):
        self.setup_signin()
        _, poll = run_pin_flow(self.client, poll_token=None)
        self.assertEqual(poll.status_code, 200)
        self.assertEqual(poll.json(), {"status": "pending"})

    def test_expired_pin_is_410(self):
        self.setup_signin()
        run_pin_flow(self.client, poll_token=None)
        with patch.object(PlexTvClient, "get_pin_token", AsyncMock(side_effect=PlexPinExpired())):
            r = self.client.get("/api/v1/auth/plex/pin/77")
        self.assertEqual(r.status_code, 410)

    def test_plextv_down_is_503(self):
        self.setup_signin()
        with patch.object(PlexTvClient, "create_pin", AsyncMock(side_effect=PlexTvError("down"))):
            r = self.client.post("/api/v1/auth/plex/pin", json={})
        self.assertEqual(r.status_code, 503)

    def link_account_user(self):
        self.make_user()
        self.link()


class TestSignIn(Base):
    def test_linked_account_gets_a_normal_session(self):
        self.setup_signin()
        self.make_user()
        self.link()
        _, poll = run_pin_flow(self.client)
        self.assertEqual(poll.status_code, 200, poll.text)
        body = poll.json()
        self.assertEqual(body["status"], "success")
        self.assertEqual(body["user"]["username"], USER)
        self.assertIn("access_token", self.client.cookies)
        me = self.client.get("/api/v1/auth/me").json()["user"]
        self.assertEqual(me["username"], USER)
        self.assertEqual(me["auth_provider"], "plex")
        self.assertIsNotNone(self.get_user().last_login_at)

    def test_session_carries_the_users_token_version(self):
        self.setup_signin()
        self.make_user(token_version=5)
        self.link()
        _, poll = run_pin_flow(self.client)
        from media_manager.web.services.auth import decode_access_token
        self.assertEqual(decode_access_token(poll.json()["access_token"])["tv"], 5)

    def test_token_from_before_a_password_change_stays_revoked(self):
        self.setup_signin()
        self.make_user()
        self.link()
        _, poll = run_pin_flow(self.client)
        old = poll.json()["access_token"]
        self.run_async(self._bump())
        self.assertIsNone(self.other_client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {old}"}).json()["user"])

    async def _bump(self):
        async with AsyncSessionLocal() as db:
            u = (await db.execute(select(User).where(User.username == USER))).scalar_one()
            u.token_version = 9
            await db.commit()

    def test_unlinked_account_in_link_only_mode_is_refused(self):
        self.setup_signin()
        _, poll = run_pin_flow(self.client)
        self.assertEqual(poll.status_code, 403)
        self.assertNotIn("access_token", self.client.cookies)
        self.assertIsNone(self.get_user("plexdan"))

    def test_account_without_access_to_the_server_is_refused(self):
        self.setup_signin()
        self.make_user()
        self.link()
        _, poll = run_pin_flow(self.client, servers=("some-other-server",))
        self.assertEqual(poll.status_code, 403)
        self.assertNotIn("access_token", self.client.cookies)

    def test_disabled_local_user_is_refused(self):
        self.setup_signin()
        self.make_user(is_active=False)
        self.link()
        _, poll = run_pin_flow(self.client)
        self.assertEqual(poll.status_code, 403)

    def test_username_match_alone_does_not_link(self):
        """A local user named like the Plex account is not that account."""
        self.setup_signin()
        self.make_user("plexdan")
        _, poll = run_pin_flow(self.client)
        self.assertEqual(poll.status_code, 403)

    def test_auto_create_makes_a_requester_with_default_permissions(self):
        self.setup_signin(plex_signin_mode="auto_create")
        _, poll = run_pin_flow(self.client)
        self.assertEqual(poll.status_code, 200, poll.text)
        u = self.get_user("plexdan")
        self.assertEqual((u.role, u.auth_provider, u.external_id), ("user", "plex", "4242"))
        self.assertIsNone(u.password_hash)
        from media_manager.web.services import request_policy
        async def _perm():
            async with AsyncSessionLocal() as db:
                return (await request_policy.get_policy(db))["default_permissions"]
        self.assertEqual(u.permissions, self.run_async(_perm()))

    def test_auto_create_never_picks_an_existing_username(self):
        self.setup_signin(plex_signin_mode="auto_create")
        self.make_user("plexdan", role="admin")
        _, poll = run_pin_flow(self.client)
        self.assertEqual(poll.status_code, 200, poll.text)
        self.assertEqual(self.get_user("plexdan").role, "admin")
        self.assertIsNone(self.get_user("plexdan").external_id)
        self.assertEqual(self.get_user("plexdan-2").external_id, "4242")

    def test_account_without_stable_id_is_refused(self):
        self.setup_signin(plex_signin_mode="auto_create")
        _, poll = run_pin_flow(self.client, account={"id": "", "username": "plexdan"})
        self.assertEqual(poll.status_code, 502)

    def test_signin_while_disabled_is_refused_at_poll(self):
        self.setup_signin()
        self.make_user()
        self.link()
        run_pin_flow(self.client, poll_token=None)
        self.set_policy(plex_signin_enabled=False)
        r = self.client.get("/api/v1/auth/plex/pin/77")
        self.assertEqual(r.status_code, 404)

    def test_secret_token_never_in_responses_or_logs(self):
        self.setup_signin()
        self.make_user()
        self.link()
        with self.assertLogs(level="DEBUG") as cm:
            logging.getLogger("probe").debug("start")
            start, poll = run_pin_flow(self.client)
        self.assertNotIn(SECRET_TOKEN, start.text + poll.text)
        self.assertNotIn(SECRET_TOKEN, json.dumps(dict(poll.headers)))
        self.assertNotIn(SECRET_TOKEN, "\n".join(cm.output))
        self.assertNotIn(SECRET_TOKEN, json.dumps(dict(self.client.cookies.items())))

    def test_pin_cookie_is_cleared_after_success(self):
        self.setup_signin()
        self.make_user()
        self.link()
        _, poll = run_pin_flow(self.client)
        self.assertIn("plex_pin=", poll.headers.get("set-cookie", "") + " ".join(poll.headers.get_list("set-cookie")))
        self.assertEqual(self.client.get("/api/v1/auth/plex/pin/77").status_code, 400)


class TestExternalSecondFactor(Base):
    def enrol_totp(self):
        self.login(self.other_client)
        s = self.other_client.post("/api/v1/auth/totp/setup").json()
        r = self.other_client.post("/api/v1/auth/totp/enable",
                                   json={"code": totp.totp_at(base64.b32decode(s["secret"]), time.time())})
        self.assertEqual(r.status_code, 200, r.text)
        return s["secret"]

    def test_setting_off_still_challenges_email_2fa_user(self):
        self.setup_signin()
        self.make_user(two_factor_enabled=True, two_factor_method="email")
        self.link()
        _, poll = run_pin_flow(self.client)
        body = poll.json()
        self.assertEqual((body["status"], body["two_factor_method"]), ("requires_2fa", "email"))
        self.assertNotIn("access_token", body)
        self.assertNotIn("access_token", self.client.cookies)

    def test_setting_off_still_challenges_totp_user_then_issues_session(self):
        self.setup_signin()
        self.make_user()
        secret = self.enrol_totp()
        self.link()
        _, poll = run_pin_flow(self.client)
        body = poll.json()
        self.assertEqual((body["status"], body["two_factor_method"]), ("requires_2fa", "totp"))
        self.assertNotIn("access_token", body)
        self.assertNotIn("access_token", self.client.cookies)
        code = totp.totp_at(base64.b32decode(secret), time.time() + 30)
        r = self.client.post("/api/v1/auth/verify-2fa",
                             json={"temp_token": body["temp_token"], "code": code, "method": "totp"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("access_token", self.client.cookies)

    def test_setting_off_user_without_second_factor_signs_in(self):
        self.setup_signin()
        self.make_user()
        self.link()
        _, poll = run_pin_flow(self.client)
        self.assertEqual(poll.json()["status"], "success")

    def test_required_asks_for_totp_and_withholds_the_session(self):
        self.setup_signin(require_totp_for_external=True)
        self.make_user()
        secret = self.enrol_totp()
        self.link()
        _, poll = run_pin_flow(self.client)
        self.assertEqual(poll.status_code, 200, poll.text)
        body = poll.json()
        self.assertEqual((body["status"], body["two_factor_method"]), ("requires_2fa", "totp"))
        self.assertNotIn("access_token", body)
        self.assertNotIn("access_token", self.client.cookies)
        # the normal second step finishes it
        code = totp.totp_at(base64.b32decode(secret), time.time() + 30)
        r = self.client.post("/api/v1/auth/verify-2fa",
                             json={"temp_token": body["temp_token"], "code": code, "method": "totp"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["user"]["username"], USER)

    def test_required_refuses_user_without_totp(self):
        self.setup_signin(require_totp_for_external=True)
        self.make_user()
        self.link()
        _, poll = run_pin_flow(self.client)
        self.assertEqual(poll.status_code, 403)
        self.assertIn("authenticator", poll.json()["detail"].lower())
        self.assertNotIn("access_token", self.client.cookies)

    def test_wrong_code_after_plex_does_not_sign_in(self):
        self.setup_signin(require_totp_for_external=True)
        self.make_user()
        self.enrol_totp()
        self.link()
        _, poll = run_pin_flow(self.client)
        r = self.client.post("/api/v1/auth/verify-2fa",
                             json={"temp_token": poll.json()["temp_token"], "code": "000000", "method": "totp"})
        self.assertEqual(r.status_code, 400)


class TestLinkAndUnlink(Base):
    def test_user_links_their_own_plex_account(self):
        self.setup_signin()
        self.make_user()
        self.login(self.client)
        _, poll = run_pin_flow(self.client, purpose="link")
        self.assertEqual(poll.status_code, 200, poll.text)
        self.assertEqual(poll.json()["status"], "linked")
        u = self.get_user()
        self.assertEqual((u.auth_provider, u.external_id), ("plex", "4242"))
        self.assertEqual(self.client.get("/api/v1/auth/me").json()["user"]["auth_provider"], "plex")

    def test_link_needs_the_portal_password(self):
        self.setup_signin()
        self.make_user()
        self.login(self.client)
        for pw in (None, "wrong"):
            start, _ = run_pin_flow(self.client, purpose="link", password=pw)
            self.assertIn(start.status_code, (400, 422), start.text)
        self.assertIsNone(self.get_user().external_id)

    def test_link_needs_a_session(self):
        self.setup_signin()
        start, _ = run_pin_flow(self.client, purpose="link")
        self.assertEqual(start.status_code, 401)

    def test_link_cookie_cannot_be_used_by_another_user(self):
        self.setup_signin()
        self.make_user()
        self.make_user(OTHER)
        self.login(self.client)
        run_pin_flow(self.client, purpose="link", poll_token=None)
        stolen = self.client.cookies.get("plex_pin")
        self.login(self.other_client, OTHER)
        self.other_client.cookies.set("plex_pin", stolen, path="/api/v1/auth/plex")
        with patch.object(PlexTvClient, "get_pin_token", AsyncMock(return_value=SECRET_TOKEN)), \
                patch.object(PlexTvClient, "get_account", AsyncMock(return_value=ACCOUNT)), \
                patch.object(PlexTvClient, "get_server_ids", AsyncMock(return_value={MACHINE})), \
                patch.object(PlexTvClient, "delete_pin", AsyncMock(return_value=None)), \
                patch.object(PlexClient, "get_machine_identifier", AsyncMock(return_value=MACHINE)):
            r = self.other_client.get("/api/v1/auth/plex/pin/77")
        self.assertEqual(r.status_code, 403)
        self.assertIsNone(self.get_user(OTHER).external_id)

    def test_cannot_link_an_identity_already_linked_to_someone_else(self):
        self.setup_signin()
        self.make_user()
        self.link()
        self.make_user(OTHER)
        self.login(self.other_client, OTHER)
        _, poll = run_pin_flow(self.other_client, purpose="link")
        self.assertEqual(poll.status_code, 409)
        self.assertIsNone(self.get_user(OTHER).external_id)
        self.assertEqual(self.get_user().external_id, "4242")

    def test_link_needs_server_access(self):
        self.setup_signin()
        self.make_user()
        self.login(self.client)
        _, poll = run_pin_flow(self.client, purpose="link", servers=())
        self.assertEqual(poll.status_code, 403)
        self.assertIsNone(self.get_user().external_id)

    def test_unlink_needs_the_password(self):
        self.setup_signin()
        self.make_user()
        self.link()
        self.login(self.client)
        r = self.client.request("DELETE", "/api/v1/auth/plex/link", json={"password": "wrong"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.get_user().external_id, "4242")
        r = self.client.request("DELETE", "/api/v1/auth/plex/link", json={"password": PASSWORD})
        self.assertEqual(r.status_code, 200, r.text)
        u = self.get_user()
        self.assertIsNone(u.auth_provider)
        self.assertIsNone(u.external_id)
        # the user stays signed in here, and the unlinked account can no longer sign in
        self.assertEqual(self.client.get("/api/v1/auth/me").status_code, 200)
        self.assertIsNotNone(self.client.get("/api/v1/auth/me").json()["user"])
        _, poll = run_pin_flow(TestClient(app))
        self.assertEqual(poll.status_code, 403)

    def test_unlink_refused_without_a_password_to_fall_back_on(self):
        self.setup_signin(plex_signin_mode="auto_create")
        _, poll = run_pin_flow(self.client)
        self.assertEqual(poll.status_code, 200)
        r = self.client.request("DELETE", "/api/v1/auth/plex/link", json={"password": "x"})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.get_user("plexdan").external_id, "4242")

    def test_unlink_needs_a_session_and_a_link(self):
        self.make_user()
        self.assertEqual(self.client.request("DELETE", "/api/v1/auth/plex/link", json={"password": PASSWORD}).status_code, 401)
        self.login(self.client)
        self.assertEqual(self.client.request("DELETE", "/api/v1/auth/plex/link", json={"password": PASSWORD}).status_code, 404)

    def test_unlink_revokes_other_sessions(self):
        self.setup_signin()
        self.make_user()
        self.link()
        old = self.login(self.other_client).json()["access_token"]
        self.login(self.client)
        self.client.request("DELETE", "/api/v1/auth/plex/link", json={"password": PASSWORD})
        self.assertIsNone(TestClient(app).get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {old}"}).json()["user"])

    def test_admin_can_unlink_a_user_and_it_is_logged(self):
        self.make_user(ADMIN, role="admin")
        self.make_user()
        self.link()
        self.login(self.client, ADMIN)
        uid = self.get_user().id
        with self.assertLogs("media_manager.web.api.admin_users", level="WARNING") as cm:
            r = self.client.delete(f"/api/v1/admin/users/{uid}/plex-link")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(any("[PLEX_UNLINK]" in m and USER in m and ADMIN in m for m in cm.output))
        self.assertIsNone(self.get_user().external_id)

    def test_plain_user_cannot_unlink_someone_else(self):
        self.make_user()
        self.make_user(OTHER)
        self.link(OTHER)
        self.login(self.client)
        r = self.client.delete(f"/api/v1/admin/users/{self.get_user(OTHER).id}/plex-link")
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.get_user(OTHER).external_id, "4242")


class TestFailurePaths(Base):
    def poll_with(self, **patches):
        run_pin_flow(self.client, poll_token=None)
        base = dict(get_pin_token=AsyncMock(return_value=SECRET_TOKEN), get_account=AsyncMock(return_value=ACCOUNT),
                    get_server_ids=AsyncMock(return_value={MACHINE}), delete_pin=AsyncMock(return_value=None))
        base.update(patches)
        ctx = [patch.object(PlexTvClient, k, v) for k, v in base.items()]
        mid = patches.pop("machine", AsyncMock(return_value=MACHINE))
        ctx.append(patch.object(PlexClient, "get_machine_identifier", mid))
        for c in ctx:
            c.start()
            self.addCleanup(c.stop)
        return self.client.get("/api/v1/auth/plex/pin/77")

    def test_plextv_down_while_polling_is_503(self):
        self.setup_signin()
        r = self.poll_with(get_pin_token=AsyncMock(side_effect=PlexTvError("x")))
        self.assertEqual(r.status_code, 503)

    def test_plextv_down_while_reading_the_account_is_503(self):
        self.setup_signin()
        r = self.poll_with(get_account=AsyncMock(side_effect=PlexTvError("x")))
        self.assertEqual(r.status_code, 503)

    def test_unreachable_plex_server_is_503(self):
        self.setup_signin()
        run_pin_flow(self.client, poll_token=None)
        with patch.object(PlexTvClient, "get_pin_token", AsyncMock(return_value=SECRET_TOKEN)), \
                patch.object(PlexTvClient, "get_account", AsyncMock(return_value=ACCOUNT)), \
                patch.object(PlexTvClient, "get_server_ids", AsyncMock(return_value={MACHINE})), \
                patch.object(PlexTvClient, "delete_pin", AsyncMock(return_value=None)), \
                patch.object(PlexClient, "get_machine_identifier", AsyncMock(return_value=None)):
            r = self.client.get("/api/v1/auth/plex/pin/77")
        self.assertEqual(r.status_code, 503)

    def test_link_conflicts(self):
        self.setup_signin()
        self.make_user()
        self.link(external_id="999")
        self.login(self.client)
        _, poll = run_pin_flow(self.client, purpose="link")
        self.assertEqual(poll.status_code, 409)
        self.assertEqual(self.get_user().external_id, "999")

    def test_link_refused_for_account_on_another_provider(self):
        self.setup_signin()
        self.make_user(auth_provider="jellyfin", external_id="j1")
        self.login(self.client)
        _, poll = run_pin_flow(self.client, purpose="link")
        self.assertEqual(poll.status_code, 409)

    def test_totp_required_but_challenges_rate_limited_is_429(self):
        self.setup_signin(require_totp_for_external=True)
        self.make_user()
        self.login(self.other_client)
        s = self.other_client.post("/api/v1/auth/totp/setup").json()
        self.other_client.post("/api/v1/auth/totp/enable",
                               json={"code": totp.totp_at(base64.b32decode(s["secret"]), time.time())})
        self.link()
        with patch.object(auth_challenges, "issue_allowed", AsyncMock(return_value=False)):
            _, poll = run_pin_flow(self.client)
        self.assertEqual(poll.status_code, 429)

    def test_inactive_auto_created_race_returns_existing_user(self):
        self.setup_signin(plex_signin_mode="auto_create")
        self.make_user()
        self.link()
        async def go():
            async with AsyncSessionLocal() as db:
                return await plex_service.create_requester(db, ACCOUNT["id"], "plexdan", "")
        # the account is already linked: a racing creator ends up with that row, not a duplicate
        orig = plex_service.find_linked_user
        calls = []
        async def fake_find(db, ext):
            calls.append(1)
            return None if len(calls) == 1 else await orig(db, ext)
        with patch.object(plex_service, "find_linked_user", fake_find):
            u = self.run_async(go())
        self.assertEqual(u.username, USER)

    def test_pin_cookie_rejects_garbage_and_expired(self):
        self.assertIsNone(plex_service.read_pin_cookie(None))
        self.assertIsNone(plex_service.read_pin_cookie("a:b:c"))
        good = plex_service.make_pin_cookie(5, "CODE", "login", None)
        self.assertEqual(plex_service.read_pin_cookie(good), (5, "CODE", "login", None))
        with patch.object(plex_service.time, "time", return_value=time.time() + 10_000):
            self.assertIsNone(plex_service.read_pin_cookie(good))
        self.assertNotIn("CODE", good)  # encrypted, not just signed
        self.assertIsNone(plex_service.read_pin_cookie(good[:-4] + "AAAA"))
        bad = plex_service._fernet().encrypt(b"x:CODE:login:-:9999999999").decode()
        self.assertIsNone(plex_service.read_pin_cookie(bad))
        short = plex_service._fernet().encrypt(b"1:CODE:login").decode()
        self.assertIsNone(plex_service.read_pin_cookie(short))

    def test_username_base_fallback(self):
        self.assertEqual(plex_service._username_base("", "12"), "plex12")
        self.assertEqual(plex_service._username_base("a b<c>", "12"), "abc")

    def test_provider_check_without_plex_does_not_crash(self):
        self.assertIsNone(self.run_async(self._machine()))

    async def _machine(self):
        async with AsyncSessionLocal() as db:
            return await plex_service.server_machine_id(db)


class TestFrontend(unittest.TestCase):
    def test_plex_js_follows_the_repo_rules(self):
        for path in ("media_manager/web/static/js/auth.js", "media_manager/web/static/js/account.js"):
            src = open(path, encoding="utf-8").read()
            self.assertNotIn("alert(", src.replace("showToast", ""))
            self.assertNotIn("res.json()", src)
        auth = open("media_manager/web/static/js/auth.js", encoding="utf-8").read()
        self.assertIn("/api/v1/auth/plex/pin", auth)
        self.assertIn("popup.opener = null", auth)


class TestPolicy(Base):
    def test_defaults(self):
        self.make_user(ADMIN, role="admin")
        self.login(self.client, ADMIN)
        p = self.client.get("/api/v1/admin/users/auth-policy").json()
        self.assertEqual((p["plex_signin_enabled"], p["plex_signin_mode"], p["require_totp_for_external"],
                          p["require_totp_for_admins"]), (False, "link_only", False, False))

    def test_admin_updates_keep_other_keys(self):
        self.make_user(ADMIN, role="admin")
        self.configure_plex()
        self.login(self.client, ADMIN)
        r = self.client.put("/api/v1/admin/users/auth-policy",
                            json={"plex_signin_enabled": True, "plex_signin_mode": "auto_create"})
        self.assertEqual(r.status_code, 200, r.text)
        r = self.client.put("/api/v1/admin/users/auth-policy", json={"require_totp_for_admins": True})
        self.assertEqual(r.status_code, 200, r.text)
        p = r.json()
        self.assertTrue(p["require_totp_for_admins"])
        self.assertTrue(p["plex_signin_enabled"])
        self.assertEqual(p["plex_signin_mode"], "auto_create")

    def test_cannot_enable_without_plex_configured(self):
        self.make_user(ADMIN, role="admin")
        self.login(self.client, ADMIN)
        r = self.client.put("/api/v1/admin/users/auth-policy", json={"plex_signin_enabled": True})
        self.assertEqual(r.status_code, 400)

    def test_bad_mode_is_rejected(self):
        self.make_user(ADMIN, role="admin")
        self.login(self.client, ADMIN)
        r = self.client.put("/api/v1/admin/users/auth-policy", json={"plex_signin_mode": "everyone"})
        self.assertEqual(r.status_code, 422)

    def test_plain_user_cannot_change_policy(self):
        self.make_user()
        self.login(self.client)
        r = self.client.put("/api/v1/admin/users/auth-policy", json={"plex_signin_mode": "auto_create"})
        self.assertEqual(r.status_code, 403)


class TestPlexTvClient(unittest.IsolatedAsyncioTestCase):
    """The real client against a mocked transport: right URLs, token only in a header."""

    def make(self, handler):
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(http.aclose)
        return PlexTvClient("client-id-1", http_client=http)

    async def test_create_pin(self):
        seen = {}

        def handler(req):
            seen["req"] = req
            return httpx.Response(201, json={"id": 9, "code": "XYZ"})
        pin = await self.make(handler).create_pin()
        self.assertEqual(pin, {"id": 9, "code": "XYZ"})
        r = seen["req"]
        self.assertEqual(r.method, "POST")
        self.assertEqual(r.url.host, "plex.tv")
        self.assertEqual(r.url.params["strong"], "true")
        self.assertEqual(r.headers["X-Plex-Client-Identifier"], "client-id-1")

    async def test_pin_poll_leaves_neither_code_nor_pin_id_in_logs(self):
        """httpx logs request URLs at INFO; after setup_logging that line must never be emitted."""
        from media_manager import logger as logger_mod
        root = logging.getLogger()
        saved = {n: logging.getLogger(n).level for n in ("httpx", "httpcore")}
        self.addCleanup(lambda: [logging.getLogger(n).setLevel(v) for n, v in saved.items()])
        for n in saved:
            logging.getLogger(n).setLevel(logging.NOTSET)
        with patch.object(root, "handlers", [object()]):  # setup_logging returns early, levels still apply
            logger_mod.setup_logging(logging.INFO)
        self.assertEqual(logging.getLogger("httpx").level, logging.WARNING)
        self.assertEqual(logging.getLogger("httpcore").level, logging.WARNING)
        c = self.make(lambda req: httpx.Response(200, json={"id": 9, "authToken": None}))
        with self.assertLogs(level=logging.DEBUG) as cm:
            logging.getLogger("media_manager.test").info("sentinel")
            await c.get_pin_token(918273, "SECRETPINCODE")
        text = "\n".join(cm.output)
        self.assertNotIn("SECRETPINCODE", text)
        self.assertNotIn("918273", text)

    async def test_auth_url_has_code_and_client(self):
        url = PlexTvClient("client-id-1").auth_url("XYZ")
        self.assertTrue(url.startswith("https://app.plex.tv/auth#?"))
        self.assertIn("code=XYZ", url)
        self.assertIn("clientID=client-id-1", url)

    async def test_get_pin_token_pending_and_done_and_expired(self):
        replies = iter([httpx.Response(200, json={"id": 9, "authToken": None}),
                        httpx.Response(200, json={"id": 9, "authToken": "tok"}),
                        httpx.Response(404, json={})])
        c = self.make(lambda req: next(replies))
        self.assertIsNone(await c.get_pin_token(9, "XYZ"))
        self.assertEqual(await c.get_pin_token(9, "XYZ"), "tok")
        with self.assertRaises(PlexPinExpired):
            await c.get_pin_token(9, "XYZ")

    async def test_user_token_goes_in_a_header_never_the_url(self):
        seen = []

        def handler(req):
            seen.append(req)
            if req.url.path.endswith("/user"):
                return httpx.Response(200, json={"id": 4242, "username": "viewer", "email": "v@example.com"})
            return httpx.Response(200, json=[{"clientIdentifier": "m1", "provides": "server,player"},
                                             {"clientIdentifier": "p1", "provides": "player"}])
        c = self.make(handler)
        acct = await c.get_account("SECRET")
        servers = await c.get_server_ids("SECRET")
        self.assertEqual(acct["id"], "4242")
        self.assertEqual(servers, {"m1"})
        for r in seen:
            self.assertNotIn("SECRET", str(r.url))
            self.assertEqual(r.headers["X-Plex-Token"], "SECRET")

    async def test_http_error_and_network_error_raise_without_the_token(self):
        def boom(req):
            raise httpx.ConnectError("no route", request=req)
        for h in (boom, lambda req: httpx.Response(500)):
            with self.assertRaises(PlexTvError) as cm:
                await self.make(h).get_account("SECRET")
            self.assertNotIn("SECRET", str(cm.exception))

    async def test_calls_have_timeouts(self):
        import inspect
        src = inspect.getsource(PlexTvClient)
        self.assertIn("timeout=", src)

    async def test_delete_pin_is_best_effort(self):
        await self.make(lambda req: httpx.Response(500)).delete_pin(9)
        def boom(req):
            raise httpx.ConnectError("x", request=req)
        await self.make(boom).delete_pin(9)


class TestMachineIdentifier(unittest.IsolatedAsyncioTestCase):
    async def test_reads_machine_identifier(self):
        http = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda req: httpx.Response(200, json={"MediaContainer": {"machineIdentifier": "mid"}})))
        self.addAsyncCleanup(http.aclose)
        self.assertEqual(await PlexClient("http://plex", "t", http_client=http).get_machine_identifier(), "mid")

    async def test_none_when_unreachable(self):
        http = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(500)))
        self.addAsyncCleanup(http.aclose)
        self.assertIsNone(await PlexClient("http://plex", "t", http_client=http).get_machine_identifier())


class TestSchema(unittest.TestCase):
    def test_columns_in_both_init_paths_and_unique_index(self):
        from media_manager import database
        cols = {c for c, _ in database._USERS_COLUMNS}
        self.assertTrue({"auth_provider", "external_id"} <= cols)
        self.assertIn("uq_users_provider_external", {i.name for i in User.__table__.indexes})

    def test_same_external_id_twice_is_rejected(self):
        from sqlalchemy.exc import IntegrityError
        async def go():
            async with AsyncSessionLocal() as db:
                db.add(User(username=USER, auth_provider="plex", external_id="1"))
                db.add(User(username=OTHER, auth_provider="plex", external_id="1"))
                await db.commit()
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            with self.assertRaises(IntegrityError):
                loop.run_until_complete(go())
        finally:
            async def clean():
                async with AsyncSessionLocal() as db:
                    await db.rollback()
                    await db.execute(delete(User).where(User.username.in_([USER, OTHER])))
                    await db.commit()
            loop.run_until_complete(clean())
            loop.close()


if __name__ == "__main__":
    unittest.main()
