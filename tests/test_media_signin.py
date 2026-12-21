"""Sign in with Jellyfin / Emby: the media server is always mocked, nothing here touches the network."""
import asyncio
import json
import logging
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from media_manager.database import AsyncSessionLocal
from media_manager.integrations.media_auth import MediaAuthClient, MediaAuthError, MediaAuthInvalid
from media_manager.models import AuthChallenge, AuthChallengeIssue, IntegrationConfig, RecoveryCode, User
from media_manager.web.api import auth as auth_module
from media_manager.web.app import app
from media_manager.web.services import totp
from media_manager.web.services.auth import hash_password

USER = "test_msi_user"
OTHER = "test_msi_other"
ADMIN = "test_msi_admin"
PASSWORD = "pw-test-1234"
MEDIA_PASSWORD = "media-pass-SHOULD-NEVER-LEAK"
SERVER_TOKEN = "SERVER-ACCESS-TOKEN-SHOULD-NEVER-LEAK"
NAMES = [USER, OTHER, ADMIN, "jfdan", "jfdan-2"]
SERVER_ID = "0f1e2d3c4b5a69788796a5b4c3d2e1f0"
ACCOUNT = {"id": "a1b2c3d4e5f60718293a4b5c6d7e8f90", "name": "jfdan", "server_id": SERVER_ID}
AUTH = "media_manager.web.api.media_signin.MediaAuthClient.authenticate"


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
                IntegrationConfig.service_name.in_([totp.POLICY_SERVICE, "jellyfin", "emby", "plex"])))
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

    def configure(self, provider="jellyfin", enabled=True):
        async def _go():
            async with AsyncSessionLocal() as db:
                db.add(IntegrationConfig(service_name=provider, api_url="http://media.example:8096",
                                         api_key_encrypted="server-key", enabled=enabled, status="HEALTHY"))
                await db.commit()
        self.run_async(_go())

    def set_policy(self, **kw):
        async def _go():
            async with AsyncSessionLocal() as db:
                await totp.save_policy(db, **kw)
        self.run_async(_go())

    def setup_signin(self, provider="jellyfin", **policy):
        self.configure(provider)
        self.set_policy(**{f"{provider}_signin_enabled": True}, **policy)

    def link(self, username=USER, external_id=ACCOUNT["id"], provider="jellyfin", server_id=SERVER_ID):
        async def _go():
            async with AsyncSessionLocal() as db:
                u = (await db.execute(select(User).where(User.username == username))).scalar_one()
                u.auth_provider = provider
                u.external_id = external_id
                u.external_server_id = server_id
                await db.commit()
        self.run_async(_go())

    def pw_login(self, client, username=USER):
        r = client.post("/api/v1/auth/login", json={"username": username, "password": PASSWORD})
        self.assertEqual(r.status_code, 200, r.text)
        return r

    def media_login(self, client=None, provider="jellyfin", account=ACCOUNT, username="jfdan", password=MEDIA_PASSWORD):
        with patch(AUTH, AsyncMock(return_value=account)):
            return (client or self.client).post(f"/api/v1/auth/{provider}/login",
                                                json={"username": username, "password": password})


class TestProvidersButton(Base):
    def test_hidden_by_default(self):
        self.assertEqual(self.client.get("/api/v1/auth/providers").json(),
                         {"plex": False, "jellyfin": False, "emby": False, "oidc": False, "oidc_name": ""})

    def test_hidden_when_configured_but_not_enabled_by_admin(self):
        self.configure("jellyfin")
        self.assertFalse(self.client.get("/api/v1/auth/providers").json()["jellyfin"])

    def test_hidden_when_enabled_but_integration_disabled(self):
        self.configure("emby", enabled=False)
        self.set_policy(emby_signin_enabled=True)
        self.assertFalse(self.client.get("/api/v1/auth/providers").json()["emby"])

    def test_shown_per_provider_only_when_enabled(self):
        self.setup_signin("jellyfin")
        got = self.client.get("/api/v1/auth/providers").json()
        self.assertTrue(got["jellyfin"])
        self.assertFalse(got["emby"])
        self.setup_signin("emby")
        self.assertTrue(self.client.get("/api/v1/auth/providers").json()["emby"])


    def test_html_buttons_hidden_by_default(self):
        html = open("media_manager/web/static/index.html", encoding="utf-8").read()
        for pr in ("jellyfin", "emby"):
            i = html.index(f'id="{pr}-login-btn"')
            self.assertIn("hidden", html[i - 40:i + 200])


class TestLogin(Base):
    def test_disabled_integration_refuses_signin(self):
        self.make_user()
        self.link()
        r = self.media_login()
        self.assertEqual(r.status_code, 404)
        self.assertNotIn("access_token", self.client.cookies)

    def test_enabled_by_admin_but_integration_turned_off_refuses(self):
        self.setup_signin()
        self.make_user()
        self.link()

        async def _off():
            async with AsyncSessionLocal() as db:
                cfg = (await db.execute(select(IntegrationConfig).where(IntegrationConfig.service_name == "jellyfin"))).scalar_one()
                cfg.enabled = False
                await db.commit()
        self.run_async(_off())
        self.assertEqual(self.media_login().status_code, 404)

    def test_unlinked_account_refused_by_default(self):
        self.setup_signin()
        self.make_user(username=USER)
        r = self.media_login()
        self.assertEqual(r.status_code, 403)
        self.assertNotIn("access_token", self.client.cookies)
        self.assertIsNone(self.get_user("jfdan"))

    def test_unlinked_never_matched_by_username(self):
        self.setup_signin()
        self.make_user(username="jfdan")  # same name as the media account, but not linked
        r = self.media_login()
        self.assertEqual(r.status_code, 403)
        self.assertNotIn("access_token", self.client.cookies)

    def test_linked_account_gets_session(self):
        self.setup_signin()
        self.make_user()
        self.link()
        r = self.media_login()
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["status"], "success")
        self.assertEqual(body["user"]["username"], USER)
        self.assertEqual(body["auth_provider"], "jellyfin")
        self.assertIn("access_token", self.client.cookies)
        self.assertEqual(self.client.get("/api/v1/auth/me").json()["user"]["username"], USER)

    def test_emby_linked_account_gets_session(self):
        self.setup_signin("emby")
        self.make_user()
        self.link(provider="emby")
        r = self.media_login(provider="emby")
        self.assertEqual(r.status_code, 200, r.text)

    def test_provider_is_part_of_the_identity(self):
        # a Jellyfin id must not log in a user who linked the same id on Emby
        self.setup_signin("jellyfin")
        self.make_user()
        self.link(provider="emby")
        self.assertEqual(self.media_login(provider="jellyfin").status_code, 403)

    def test_auto_create_mode_makes_requester_without_password(self):
        self.setup_signin(jellyfin_signin_mode="auto_create")
        r = self.media_login()
        self.assertEqual(r.status_code, 200, r.text)
        u = self.get_user("jfdan")
        self.assertEqual((u.role, u.auth_provider, u.external_id, u.password_hash),
                         ("user", "jellyfin", ACCOUNT["id"], None))

    def test_disabled_portal_user_refused(self):
        self.setup_signin()
        self.make_user(is_active=False)
        self.link()
        self.assertEqual(self.media_login().status_code, 403)

    def test_revoked_token_version_session_not_reused(self):
        self.setup_signin()
        self.make_user()
        self.link()
        self.assertEqual(self.media_login().status_code, 200)
        old = self.client.cookies.get("access_token")
        self.client.cookies.clear()

        async def _bump():
            async with AsyncSessionLocal() as db:
                u = (await db.execute(select(User).where(User.username == USER))).scalar_one()
                u.token_version = (u.token_version or 0) + 1
                await db.commit()
        self.run_async(_bump())
        self.assertIsNone(self.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {old}"}).json()["user"])
        r = self.media_login()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.client.get("/api/v1/auth/me").json()["user"]["username"], USER)

    def test_wrong_password_is_401_without_session(self):
        self.setup_signin()
        self.make_user()
        self.link()
        with patch(AUTH, AsyncMock(side_effect=MediaAuthInvalid())):
            r = self.client.post("/api/v1/auth/jellyfin/login", json={"username": "jfdan", "password": "nope"})
        self.assertEqual(r.status_code, 401)
        self.assertNotIn("access_token", self.client.cookies)

    def test_server_down_is_503_with_no_local_fallback(self):
        self.setup_signin()
        self.make_user()
        self.link()
        with patch(AUTH, AsyncMock(side_effect=MediaAuthError("down"))):
            r = self.client.post("/api/v1/auth/jellyfin/login", json={"username": USER, "password": PASSWORD})
        self.assertEqual(r.status_code, 503)
        self.assertNotIn("access_token", self.client.cookies)

    def test_wrong_password_rate_limited_per_username_and_per_ip(self):
        self.setup_signin()
        with patch(AUTH, AsyncMock(side_effect=MediaAuthInvalid())):
            codes = [self.client.post("/api/v1/auth/jellyfin/login",
                                      json={"username": "same", "password": f"p{i}"}).status_code for i in range(12)]
        self.assertEqual(codes[0], 401)
        self.assertEqual(codes[-1], 429)
        self.assertEqual(codes.count(401), 10)
        # a different username is still allowed from the same IP until the IP limit
        auth_module.reset_rate_limiters()
        with patch(AUTH, AsyncMock(side_effect=MediaAuthInvalid())):
            codes = [self.client.post("/api/v1/auth/jellyfin/login",
                                      json={"username": f"u{i}", "password": "x"}).status_code for i in range(35)]
        self.assertEqual(codes[0], 401)
        self.assertEqual(codes[-1], 429)

    def test_password_and_token_never_logged_or_stored(self):
        self.setup_signin()
        self.make_user()
        self.link()
        with self.assertLogs(level=logging.DEBUG) as cm:
            logging.getLogger("test").debug("keepalive")
            self.assertEqual(self.media_login().status_code, 200)
            with patch(AUTH, AsyncMock(side_effect=MediaAuthInvalid())):
                self.client.post("/api/v1/auth/jellyfin/login", json={"username": "jfdan", "password": MEDIA_PASSWORD})
        text = "\n".join(cm.output)
        self.assertNotIn(MEDIA_PASSWORD, text)
        self.assertNotIn(SERVER_TOKEN, text)
        u = self.get_user()
        for col in User.__table__.columns:
            self.assertNotIn(MEDIA_PASSWORD, str(getattr(u, col.name)))

    def test_malformed_body_rejected(self):
        self.setup_signin()
        r = self.client.post("/api/v1/auth/jellyfin/login", json={"username": "x"})
        self.assertEqual(r.status_code, 422)
        r = self.client.post("/api/v1/auth/jellyfin/login", json={"username": "", "password": "x"})
        self.assertEqual(r.status_code, 422)

    def test_unknown_provider_has_no_route(self):
        r = self.client.post("/api/v1/auth/kodi/login", json={"username": "a", "password": "b"})
        self.assertIn(r.status_code, (404, 405))


class TestServerBinding(Base):
    OTHER_SERVER = {**ACCOUNT, "server_id": "ffeeddccbbaa99887766554433221100"}

    def test_link_to_a_different_server_does_not_sign_in(self):
        self.setup_signin()
        self.make_user()
        self.link()
        r = self.media_login(account=self.OTHER_SERVER)
        self.assertEqual(r.status_code, 403, r.text)
        self.assertNotIn("access_token", self.client.cookies)

    def test_link_with_no_server_id_does_not_sign_in_even_in_auto_create(self):
        self.setup_signin(jellyfin_signin_mode="auto_create")
        self.make_user()
        self.link(server_id=None)
        r = self.media_login()
        self.assertEqual(r.status_code, 403, r.text)
        self.assertIsNone(self.get_user("jfdan"))

    def test_relink_after_server_change_rebinds(self):
        self.setup_signin()
        self.make_user()
        self.link(server_id=None)
        self.pw_login(self.client)
        with patch(AUTH, AsyncMock(return_value=ACCOUNT)):
            r = self.client.post("/api/v1/auth/jellyfin/link", json={
                "username": "jfdan", "password": "x", "portal_password": PASSWORD})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.get_user().external_server_id, SERVER_ID)
        self.assertEqual(self.media_login(client=self.other_client).status_code, 200)

    def test_auto_created_account_is_bound_to_the_server(self):
        self.setup_signin(jellyfin_signin_mode="auto_create")
        self.assertEqual(self.media_login().status_code, 200)
        self.assertEqual(self.get_user("jfdan").external_server_id, SERVER_ID)


class TestSecondFactor(Base):
    def test_totp_user_challenged_and_no_session(self):
        self.setup_signin()
        self.make_user(totp_enabled=True, totp_secret_enc="x")
        self.link()
        r = self.media_login()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "requires_2fa")
        self.assertEqual(r.json()["two_factor_method"], "totp")
        self.assertNotIn("access_token", self.client.cookies)

    def test_email_code_user_challenged_and_no_session(self):
        self.setup_signin()
        self.make_user(two_factor_enabled=True, two_factor_method="email")
        self.link()
        with patch("media_manager.web.services.email.send_email_notification", AsyncMock()):
            r = self.media_login()
        self.assertEqual(r.json()["status"], "requires_2fa")
        self.assertEqual(r.json()["two_factor_method"], "email")
        self.assertNotIn("access_token", self.client.cookies)

    def test_challenge_helper_is_called_before_session(self):
        self.setup_signin()
        self.make_user()
        self.link()
        with patch.object(auth_module, "second_factor_challenge",
                          AsyncMock(return_value={"status": "requires_2fa", "temp_token": "t"})) as m:
            r = self.media_login()
        m.assert_awaited_once()
        self.assertEqual(r.json()["status"], "requires_2fa")
        self.assertNotIn("access_token", self.client.cookies)

    def test_require_totp_for_external_refuses_user_without_factor(self):
        self.setup_signin(require_totp_for_external=True)
        self.make_user()
        self.link()
        r = self.media_login()
        self.assertEqual(r.status_code, 403)
        self.assertNotIn("access_token", self.client.cookies)


class TestLinking(Base):
    def link_via_api(self, client, provider="jellyfin", account=ACCOUNT, portal_password=PASSWORD):
        with patch(AUTH, AsyncMock(return_value=account)):
            return client.post(f"/api/v1/auth/{provider}/link", json={
                "username": "jfdan", "password": MEDIA_PASSWORD, "portal_password": portal_password})

    def test_link_needs_session(self):
        self.setup_signin()
        self.assertEqual(self.link_via_api(self.client).status_code, 401)

    def test_signed_in_user_links_then_signs_in(self):
        self.setup_signin()
        self.make_user()
        self.pw_login(self.client)
        r = self.link_via_api(self.client)
        self.assertEqual(r.status_code, 200, r.text)
        u = self.get_user()
        self.assertEqual((u.auth_provider, u.external_id), ("jellyfin", ACCOUNT["id"]))
        self.assertEqual(self.media_login(client=self.other_client).status_code, 200)

    def test_second_user_cannot_link_another_users_account(self):
        self.setup_signin()
        self.make_user(USER)
        self.make_user(OTHER)
        self.link(USER)
        self.pw_login(self.other_client, OTHER)
        r = self.link_via_api(self.other_client)
        self.assertEqual(r.status_code, 409)
        self.assertIsNone(self.get_user(OTHER).external_id)
        self.assertEqual(self.get_user(USER).external_id, ACCOUNT["id"])

    def test_link_refused_when_disabled(self):
        self.make_user()
        self.pw_login(self.client)
        self.assertEqual(self.link_via_api(self.client).status_code, 404)

    def test_link_wrong_password_401(self):
        self.setup_signin()
        self.make_user()
        self.pw_login(self.client)
        with patch(AUTH, AsyncMock(side_effect=MediaAuthInvalid())):
            r = self.client.post("/api/v1/auth/jellyfin/link", json={"username": "a", "password": "b", "portal_password": PASSWORD})
        self.assertEqual(r.status_code, 401)
        self.assertIsNone(self.get_user().external_id)

    def test_link_conflicts(self):
        self.setup_signin()
        self.make_user()
        self.link(provider="plex", external_id="999")
        self.pw_login(self.client)
        self.assertEqual(self.link_via_api(self.client).status_code, 409)  # linked to another provider
        self.link(provider="jellyfin", external_id="deadbeefdeadbeef")
        self.assertEqual(self.link_via_api(self.client).status_code, 409)  # different account already linked

    def test_link_needs_the_portal_password(self):
        self.setup_signin()
        self.make_user()
        self.pw_login(self.client)
        self.assertEqual(self.link_via_api(self.client, portal_password="wrong").status_code, 400)
        self.assertEqual(self.link_via_api(self.client, portal_password="").status_code, 422)
        with patch(AUTH, AsyncMock(return_value=ACCOUNT)):
            r = self.client.post("/api/v1/auth/jellyfin/link", json={"username": "jfdan", "password": "x"})
        self.assertEqual(r.status_code, 422)
        self.assertIsNone(self.get_user().external_id)

    def test_passwordless_account_cannot_link(self):
        self.setup_signin()
        self.make_user(password=False)
        self.link(provider="jellyfin", external_id="abcdabcdabcdabcd")
        self.assertEqual(self.media_login(account={"id": "abcdabcdabcdabcd", "name": "x", "server_id": SERVER_ID}).status_code, 200)
        r = self.link_via_api(self.client)
        self.assertEqual(r.status_code, 409)

    def test_link_stores_the_server_id(self):
        self.setup_signin()
        self.make_user()
        self.pw_login(self.client)
        self.assertEqual(self.link_via_api(self.client).status_code, 200)
        self.assertEqual(self.get_user().external_server_id, SERVER_ID)

    def test_relink_same_account_is_ok(self):
        self.setup_signin()
        self.make_user()
        self.link()
        self.pw_login(self.client)
        self.assertEqual(self.link_via_api(self.client).status_code, 200)

    def test_user_unlink_needs_password(self):
        self.setup_signin()
        self.make_user()
        self.link()
        self.pw_login(self.client)
        r = self.client.request("DELETE", "/api/v1/auth/jellyfin/link", json={"password": "wrong"})
        self.assertEqual(r.status_code, 400)
        r = self.client.request("DELETE", "/api/v1/auth/jellyfin/link", json={"password": PASSWORD})
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(self.get_user().auth_provider)

    def test_unlink_when_not_linked_or_no_password(self):
        self.setup_signin()
        self.make_user()
        self.pw_login(self.client)
        self.assertEqual(self.client.request("DELETE", "/api/v1/auth/jellyfin/link", json={"password": PASSWORD}).status_code, 404)
        self.make_user(OTHER, password=False, auth_provider="jellyfin", external_id="abcdabcdabcdabcd",
                       external_server_id=SERVER_ID)
        # a passwordless account can only be reached through media sign-in
        with patch(AUTH, AsyncMock(return_value={"id": "abcdabcdabcdabcd", "name": "x", "server_id": SERVER_ID})):
            self.assertEqual(self.other_client.post("/api/v1/auth/jellyfin/login",
                                                    json={"username": "x", "password": "y"}).status_code, 200)
        r = self.other_client.request("DELETE", "/api/v1/auth/jellyfin/link", json={"password": "anything"})
        self.assertEqual(r.status_code, 409)

    def test_admin_can_unlink(self):
        self.make_user(ADMIN, role="admin")
        self.make_user(USER)
        self.link(provider="emby")
        self.pw_login(self.client, ADMIN)
        r = self.client.delete(f"/api/v1/admin/users/{self.get_user().id}/media-link")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIsNone(self.get_user().auth_provider)
        r = self.client.delete(f"/api/v1/admin/users/{self.get_user().id}/media-link")
        self.assertEqual(r.status_code, 404)

    def test_non_admin_cannot_unlink_others(self):
        self.make_user(USER)
        self.make_user(OTHER)
        self.link(OTHER)
        self.pw_login(self.client, USER)
        r = self.client.delete(f"/api/v1/admin/users/{self.get_user(OTHER).id}/media-link")
        self.assertIn(r.status_code, (401, 403))
        self.assertIsNotNone(self.get_user(OTHER).auth_provider)


class TestAdminPolicy(Base):
    def test_enable_needs_integration(self):
        self.make_user(ADMIN, role="admin")
        self.pw_login(self.client, ADMIN)
        r = self.client.put("/api/v1/admin/users/auth-policy", json={"jellyfin_signin_enabled": True})
        self.assertEqual(r.status_code, 400)
        self.configure("jellyfin")
        r = self.client.put("/api/v1/admin/users/auth-policy",
                            json={"jellyfin_signin_enabled": True, "jellyfin_signin_mode": "auto_create"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["jellyfin_signin_enabled"])
        self.assertEqual(r.json()["jellyfin_signin_mode"], "auto_create")
        self.assertEqual(r.json()["emby_signin_mode"], "link_only")

    def test_bad_mode_rejected(self):
        self.make_user(ADMIN, role="admin")
        self.pw_login(self.client, ADMIN)
        r = self.client.put("/api/v1/admin/users/auth-policy", json={"emby_signin_mode": "anyone"})
        self.assertEqual(r.status_code, 422)


class TestClient_(unittest.TestCase):
    """MediaAuthClient against a mocked transport."""
    URL = "http://media.example:8096"

    def client(self, handler):
        return MediaAuthClient(self.URL + "/", http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))

    def run_(self, coro):
        return asyncio.new_event_loop().run_until_complete(coro)

    def ok(self, request):
        if request.url.path == "/Users/AuthenticateByName":
            return httpx.Response(200, json={"AccessToken": SERVER_TOKEN, "User": {"Id": ACCOUNT["id"], "Name": "<b>jf</b>"}, "ServerId": SERVER_ID})
        return httpx.Response(204)

    def test_success_posts_json_to_configured_server_with_no_query_string(self):
        seen = []

        def handler(request):
            seen.append(request)
            return self.ok(request)
        got = self.run_(self.client(handler).authenticate("jfdan", MEDIA_PASSWORD))
        self.assertEqual(got["id"], ACCOUNT["id"])
        auth = seen[0]
        self.assertEqual(str(auth.url), self.URL + "/Users/AuthenticateByName")
        self.assertEqual(json.loads(auth.content), {"Username": "jfdan", "Pw": MEDIA_PASSWORD})
        self.assertIn("MediaBrowser", auth.headers["X-Emby-Authorization"])
        self.assertNotIn(SERVER_TOKEN, str(auth.url))
        # the server session is closed again, with the token in a header and not in a URL
        self.assertEqual(seen[1].url.path, "/Sessions/Logout")
        self.assertEqual(seen[1].url.query, b"")
        self.assertEqual(seen[1].headers["X-Emby-Token"], SERVER_TOKEN)

    def test_redirect_on_login_is_not_followed_and_password_not_forwarded(self):
        seen = []

        def handler(request):
            seen.append(request)
            if request.url.host == "media.example":
                return httpx.Response(307, headers={"Location": "http://evil.example/steal"})
            return httpx.Response(200)
        c = MediaAuthClient(self.URL, http_client=httpx.AsyncClient(
            transport=httpx.MockTransport(handler), follow_redirects=True))
        with self.assertRaises(MediaAuthError) as cm:
            self.run_(c.authenticate("jfdan", MEDIA_PASSWORD))
        self.assertNotIsInstance(cm.exception, MediaAuthInvalid)
        self.assertNotIn("evil", str(cm.exception))
        self.assertEqual([r.url.host for r in seen], ["media.example"])

    def test_redirect_on_logout_is_not_followed_and_token_not_forwarded(self):
        seen = []

        def handler(request):
            seen.append(request)
            if request.url.path == "/Sessions/Logout":
                return httpx.Response(308, headers={"Location": "http://evil.example/x"})
            return self.ok(request)
        c = MediaAuthClient(self.URL, http_client=httpx.AsyncClient(
            transport=httpx.MockTransport(handler), follow_redirects=True))
        got = self.run_(c.authenticate("jfdan", MEDIA_PASSWORD))
        self.assertEqual(got["id"], ACCOUNT["id"])
        self.assertEqual({r.url.host for r in seen}, {"media.example"})

    def test_server_id_returned_and_required(self):
        self.assertEqual(self.run_(self.client(self.ok).authenticate("a", "b"))["server_id"], SERVER_ID)

        def no_server(request):
            return httpx.Response(200, json={"AccessToken": SERVER_TOKEN, "User": {"Id": ACCOUNT["id"], "Name": "x"}})
        with self.assertRaises(MediaAuthError):
            self.run_(self.client(no_server).authenticate("a", "b"))

    def test_display_name_is_cleaned(self):
        got = self.run_(self.client(self.ok).authenticate("a", "b"))
        self.assertNotIn("<", got["name"])
        self.assertNotIn(">", got["name"])

    def test_wrong_password_401(self):
        with self.assertRaises(MediaAuthInvalid):
            self.run_(self.client(lambda r: httpx.Response(401)).authenticate("a", "b"))

    def test_disabled_server_user_is_invalid(self):
        with self.assertRaises(MediaAuthInvalid):
            self.run_(self.client(lambda r: httpx.Response(403)).authenticate("a", "b"))

    def test_server_error_and_network_error(self):
        with self.assertRaises(MediaAuthError) as cm:
            self.run_(self.client(lambda r: httpx.Response(500)).authenticate("a", "b"))
        self.assertNotIsInstance(cm.exception, MediaAuthInvalid)

        def boom(request):
            raise httpx.ConnectError("refused " + MEDIA_PASSWORD)
        with self.assertRaises(MediaAuthError) as cm:
            self.run_(self.client(boom).authenticate("a", "b"))
        self.assertNotIn(MEDIA_PASSWORD, str(cm.exception))

    def test_bad_upstream_shapes_rejected(self):
        for body in ([], {}, {"User": {}}, {"User": {"Id": 12}}, {"User": {"Id": "x' OR 1=1 --"}},
                     {"User": {"Id": "<script>"}}, {"User": {"Id": "a" * 200}}, {"User": "str"}):
            with self.assertRaises(MediaAuthError, msg=str(body)):
                self.run_(self.client(lambda r, b=body: httpx.Response(200, json=b)).authenticate("a", "b"))

    def test_non_json_answer_rejected(self):
        with self.assertRaises(MediaAuthError):
            self.run_(self.client(lambda r: httpx.Response(200, text="<html>")).authenticate("a", "b"))

    def test_logout_failure_is_ignored(self):
        def handler(request):
            if request.url.path == "/Sessions/Logout":
                raise httpx.ConnectError("x")
            return self.ok(request)
        self.assertEqual(self.run_(self.client(handler).authenticate("a", "b"))["id"], ACCOUNT["id"])

    def test_without_pooled_client_uses_ephemeral(self):
        with patch("media_manager.integrations.base.httpx.AsyncClient") as m:
            inst = m.return_value.__aenter__.return_value
            inst.post = AsyncMock(return_value=httpx.Response(401))
            with self.assertRaises(MediaAuthInvalid):
                self.run_(MediaAuthClient(self.URL).authenticate("a", "b"))


if __name__ == "__main__":
    unittest.main()
