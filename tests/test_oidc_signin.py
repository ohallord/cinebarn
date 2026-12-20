"""Sign in with OIDC: the provider is always mocked (httpx.MockTransport) and keys are generated
here. Nothing touches the network."""
import asyncio
import json
import logging
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, quote, urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from media_manager.database import AsyncSessionLocal
from media_manager.integrations import oidc as oidc_lib
from media_manager.models import AuthChallenge, AuthChallengeIssue, IntegrationConfig, RecoveryCode, User
from media_manager.web.api import auth as auth_module, integrations as integrations_module
from media_manager.web.app import app
from media_manager.web.services import oidc_signin as svc, totp
from media_manager.web.services.auth import hash_password

USER = "test_oidc_user"
OTHER = "test_oidc_other"
ADMIN = "test_oidc_admin"
PASSWORD = "pw-test-1234"
CLIENT_SECRET = "CLIENT-SECRET-SHOULD-NEVER-LEAK"
CLIENT_ID = "reelhouse-client"
ISSUER = "https://idp.example.test"
REDIRECT_URI = "https://portal.example.test/api/v1/auth/oidc/callback"
SUB = "subject-1234"
NAMES = [USER, OTHER, ADMIN, "oidcdan", "oidcdan-2"]

RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
EC_KEY = ec.generate_private_key(ec.SECP256R1())


def jwk_of(key, kid, alg):
    d = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()) if alg == "RS256"
                   else jwt.algorithms.ECAlgorithm.to_jwk(key.public_key()))
    d.update({"kid": kid, "use": "sig", "alg": alg})
    return d


class Idp:
    """A fake provider. `handler` serves discovery, the JWKS and the token endpoint."""

    def __init__(self):
        self.calls = []
        self.redirect_on = None  # "discovery" | "token" | "jwks"
        self.id_token = None
        self.jwks = {"keys": [jwk_of(RSA_KEY, "k1", "RS256"), jwk_of(EC_KEY, "k2", "ES256")]}
        self.discovery = {"issuer": ISSUER, "authorization_endpoint": ISSUER + "/authorize",
                          "token_endpoint": ISSUER + "/token", "jwks_uri": ISSUER + "/jwks"}

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        path = request.url.path
        for name, p in (("discovery", "/.well-known/openid-configuration"), ("token", "/token"), ("jwks", "/jwks")):
            if path == p and self.redirect_on == name:
                return httpx.Response(302, headers={"location": "https://internal.example.test/steal"})
        if path == "/.well-known/openid-configuration":
            return httpx.Response(200, json=self.discovery)
        if path == "/jwks":
            return httpx.Response(200, json=self.jwks)
        if path == "/token":
            return httpx.Response(200, json={"id_token": self.id_token, "access_token": "ACCESS-TOKEN-SHOULD-NEVER-LEAK"})
        return httpx.Response(404)


def make_token(nonce, key=RSA_KEY, alg="RS256", kid="k1", **over):
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": CLIENT_ID, "sub": SUB, "exp": now + 300, "iat": now, "nonce": nonce,
              "preferred_username": "oidcdan"}
    claims.update(over)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm=alg, headers={"kid": kid})


class Base(unittest.TestCase):
    def setUp(self):
        auth_module.reset_rate_limiters()
        oidc_lib.clear_cache()
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.run_async(self._clean())
        self.idp = Idp()
        shared = httpx.AsyncClient(transport=httpx.MockTransport(self.idp.handler), follow_redirects=True)
        p = patch.object(integrations_module, "SHARED_HTTP_CLIENT", shared)
        p.start()
        self.addCleanup(p.stop)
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
                IntegrationConfig.service_name.in_([totp.POLICY_SERVICE, "oidc"])))
            await db.commit()

    def make_user(self, username=USER, role="user", password=True, **kw):
        async def _go():
            async with AsyncSessionLocal() as db:
                fields = dict(is_active=True, must_change_password=False, email=f"{username}@example.com")
                fields.update(kw)
                u = User(username=username, password_hash=hash_password(PASSWORD) if password else None, role=role, **fields)
                db.add(u)
                await db.commit()
                return u.id
        return self.run_async(_go())

    def get_user(self, username=USER):
        async def _go():
            async with AsyncSessionLocal() as db:
                return (await db.execute(select(User).where(User.username == username))).scalar_one_or_none()
        return self.run_async(_go())

    def configure(self, issuer=ISSUER, name="Authentik", enabled=True, redirect_uri=REDIRECT_URI):
        async def _go():
            async with AsyncSessionLocal() as db:
                db.add(IntegrationConfig(
                    service_name="oidc", api_url=issuer, api_key_encrypted=svc.encrypt_secret(CLIENT_SECRET),
                    enabled=enabled, status="HEALTHY",
                    extra_json=json.dumps({"client_id": CLIENT_ID, "display_name": name,
                                           **({"redirect_uri": redirect_uri} if redirect_uri else {})})))
                await db.commit()
        self.run_async(_go())

    def set_policy(self, **kw):
        async def _go():
            async with AsyncSessionLocal() as db:
                await totp.save_policy(db, **kw)
        self.run_async(_go())

    def setup_signin(self, **policy):
        self.configure()
        self.set_policy(oidc_signin_enabled=True, **policy)

    def link(self, username=USER, sub=SUB, iss=ISSUER):
        async def _go():
            async with AsyncSessionLocal() as db:
                u = (await db.execute(select(User).where(User.username == username))).scalar_one()
                u.auth_provider = "oidc"
                u.external_id = sub
                u.external_server_id = svc.issuer_hash(iss) if iss else None
                await db.commit()
        self.run_async(_go())

    def pw_login(self, client, username=USER):
        r = client.post("/api/v1/auth/login", json={"username": username, "password": PASSWORD})
        self.assertEqual(r.status_code, 200, r.text)
        return r

    def start(self, client=None, **body):
        r = (client or self.client).post("/api/v1/auth/oidc/start", json=body or {"purpose": "login"})
        self.assertEqual(r.status_code, 200, r.text)
        q = parse_qs(urlsplit(r.json()["auth_url"]).query)
        return {k: v[0] for k, v in q.items()}

    def callback(self, params, token=None, client=None, state=None, **extra):
        self.idp.id_token = token if token is not None else make_token(params["nonce"])
        q = {"code": "auth-code", "state": state or params["state"], **extra}
        return (client or self.client).get("/api/v1/auth/oidc/callback", params=q, follow_redirects=False)

    def complete(self, client=None):
        return (client or self.client).post("/api/v1/auth/oidc/complete")

    def full_login(self, client=None, token_kw=None):
        c = client or self.client
        params = self.start(c)
        token = make_token(params["nonce"], **(token_kw or {}))
        r = self.callback(params, token=token, client=c)
        self.assertEqual(r.headers["location"], "/#oidc-done", r.text)
        return self.complete(c)


class TestProvidersButton(Base):
    def test_hidden_by_default(self):
        got = self.client.get("/api/v1/auth/providers").json()
        self.assertFalse(got["oidc"])
        self.assertEqual(got["oidc_name"], "")

    def test_hidden_when_configured_but_not_enabled_by_admin(self):
        self.configure()
        self.assertFalse(self.client.get("/api/v1/auth/providers").json()["oidc"])

    def test_hidden_when_enabled_but_integration_disabled(self):
        self.configure(enabled=False)
        self.set_policy(oidc_signin_enabled=True)
        self.assertFalse(self.client.get("/api/v1/auth/providers").json()["oidc"])

    def test_hidden_when_issuer_is_not_https(self):
        self.configure(issuer="http://idp.example.test")
        self.set_policy(oidc_signin_enabled=True)
        self.assertFalse(self.client.get("/api/v1/auth/providers").json()["oidc"])

    def test_shown_with_provider_name_only_when_enabled(self):
        self.setup_signin()
        got = self.client.get("/api/v1/auth/providers").json()
        self.assertTrue(got["oidc"])
        self.assertEqual(got["oidc_name"], "Authentik")

    def test_html_button_hidden_by_default(self):
        html = self.client.get("/").text
        self.assertIn('id="oidc-login-btn"', html)
        self.assertRegex(html, r'id="oidc-login-btn"[^>]*\bhidden\b')

    def test_start_404_when_off(self):
        self.assertEqual(self.client.post("/api/v1/auth/oidc/start", json={"purpose": "login"}).status_code, 404)


class TestRedirectUriPinned(Base):
    def test_spoofed_host_and_proto_never_reach_the_redirect_uri(self):
        self.setup_signin()
        r = self.client.post("/api/v1/auth/oidc/start", json={"purpose": "login"},
                             headers={"Host": "evil.example", "X-Forwarded-Proto": "http", "X-Forwarded-Host": "evil.example"})
        self.assertEqual(r.status_code, 200, r.text)
        q = parse_qs(urlsplit(r.json()["auth_url"]).query)
        self.assertEqual(q["redirect_uri"], [REDIRECT_URI])
        self.assertNotIn("evil.example", r.json()["auth_url"])

    def test_start_refused_when_redirect_uri_not_configured(self):
        self.configure(redirect_uri=None)
        self.set_policy(oidc_signin_enabled=True)
        r = self.client.post("/api/v1/auth/oidc/start", json={"purpose": "login"})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn("redirect", r.json()["detail"].lower())
        self.assertNotIn("set-cookie", r.headers)

    def test_button_hidden_without_redirect_uri(self):
        self.configure(redirect_uri=None)
        self.set_policy(oidc_signin_enabled=True)
        self.assertFalse(self.client.get("/api/v1/auth/providers").json()["oidc"])

    def test_callback_rejects_a_flow_for_a_different_redirect_uri(self):
        self.setup_signin()
        p = self.start()
        async def _go():
            async with AsyncSessionLocal() as db:
                cfg = await svc.config_row(db)
                cfg.extra_json = json.dumps({"client_id": CLIENT_ID, "display_name": "Authentik",
                                             "redirect_uri": "https://other.example.test" + svc.CALLBACK_PATH})
                await db.commit()
        self.run_async(_go())
        self.assertEqual(self.callback(p).headers["location"], "/#oidc-state")

    def test_token_exchange_uses_the_configured_uri(self):
        self.setup_signin()
        p = self.start()
        self.callback(p)
        tok = [c for c in self.idp.calls if str(c.url).endswith("/token")]
        self.assertTrue(tok)
        self.assertIn(b"redirect_uri=" + quote(REDIRECT_URI, safe="").encode(), tok[-1].content)

    def test_admin_save_validates_redirect_uri(self):
        self.make_user(ADMIN, role="admin")
        admin = TestClient(app)
        self.pw_login(admin, ADMIN)
        body = {"issuer": ISSUER, "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET, "display_name": "A"}
        for bad in ("", "http://portal.example.test" + svc.CALLBACK_PATH, "https://portal.example.test/other",
                    "https://portal.example.test" + svc.CALLBACK_PATH + "?x=1", "https://u:p@portal.example.test" + svc.CALLBACK_PATH,
                    "https://portal.example.test" + svc.CALLBACK_PATH + "#f", "ftp://x" + svc.CALLBACK_PATH):
            self.assertEqual(admin.put("/api/v1/admin/oidc", json={**body, "redirect_uri": bad}).status_code, 400, bad)
        for good in (REDIRECT_URI, "http://localhost:8000" + svc.CALLBACK_PATH, "http://127.0.0.1:8000" + svc.CALLBACK_PATH):
            r = admin.put("/api/v1/admin/oidc", json={**body, "redirect_uri": good})
            self.assertEqual(r.status_code, 200, good)
            self.assertEqual(r.json()["redirect_uri"], good)

    def test_settings_view_shows_configured_value_not_the_host(self):
        self.make_user(ADMIN, role="admin")
        admin = TestClient(app)
        self.pw_login(admin, ADMIN)
        self.configure()
        r = admin.get("/api/v1/admin/oidc", headers={"Host": "evil.example"})
        self.assertEqual(r.json()["redirect_uri"], REDIRECT_URI)

    def test_settings_view_blank_when_unset(self):
        self.make_user(ADMIN, role="admin")
        admin = TestClient(app)
        self.pw_login(admin, ADMIN)
        self.configure(redirect_uri=None)
        self.assertEqual(admin.get("/api/v1/admin/oidc").json()["redirect_uri"], "")


class TestFrontend(unittest.TestCase):
    def test_provider_text_never_reaches_innerhtml(self):
        import os
        root = os.path.join(os.path.dirname(__file__), "..", "media_manager", "web", "static", "js")
        for name in ("auth.js", "account.js"):
            src = open(os.path.join(root, name)).read()
            for line in src.splitlines():
                if "oidc" in line.lower():
                    self.assertNotIn("innerHTML", line, line)
                    self.assertNotIn("alert(", line, line)
        self.assertIn("indexOf('https://')", open(os.path.join(root, "auth.js")).read())


class TestStart(Base):
    def test_authorization_request_has_pkce_state_nonce(self):
        self.setup_signin()
        p = self.start()
        self.assertEqual(p["response_type"], "code")
        self.assertEqual(p["client_id"], CLIENT_ID)
        self.assertEqual(p["code_challenge_method"], "S256")
        self.assertTrue(p["code_challenge"] and p["state"] and p["nonce"])
        self.assertNotEqual(p["state"], p["nonce"])
        self.assertEqual(p["redirect_uri"], REDIRECT_URI)
        self.assertNotIn(CLIENT_SECRET, json.dumps(p))

    def test_each_start_uses_fresh_values(self):
        self.setup_signin()
        a, b = self.start(), self.start()
        self.assertNotEqual(a["state"], b["state"])
        self.assertNotEqual(a["nonce"], b["nonce"])

    def test_flow_cookie_is_httponly_and_scoped(self):
        self.setup_signin()
        r = self.client.post("/api/v1/auth/oidc/start", json={"purpose": "login"})
        sc = r.headers["set-cookie"].lower()
        self.assertIn("oidc_flow=", sc)
        self.assertIn("httponly", sc)
        self.assertIn("path=/api/v1/auth/oidc", sc)

    def test_discovery_unreachable_is_503(self):
        self.setup_signin()
        self.idp.discovery = None
        with patch.object(self.idp, "handler", lambda r: httpx.Response(500)):
            integrations_module.SHARED_HTTP_CLIENT = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
            r = self.client.post("/api/v1/auth/oidc/start", json={"purpose": "login"})
        self.assertEqual(r.status_code, 503)

    def test_link_start_needs_session_and_password(self):
        self.setup_signin()
        self.make_user()
        self.assertEqual(self.client.post("/api/v1/auth/oidc/start", json={"purpose": "link", "password": PASSWORD}).status_code, 401)
        self.pw_login(self.client)
        self.assertEqual(self.client.post("/api/v1/auth/oidc/start", json={"purpose": "link"}).status_code, 400)
        self.assertEqual(self.client.post("/api/v1/auth/oidc/start", json={"purpose": "link", "password": "wrong"}).status_code, 400)
        self.assertEqual(self.client.post("/api/v1/auth/oidc/start", json={"purpose": "link", "password": PASSWORD}).status_code, 200)

    def test_link_start_refused_for_account_without_password(self):
        self.setup_signin()
        self.make_user()
        self.pw_login(self.client)
        async def _go():
            async with AsyncSessionLocal() as db:
                u = (await db.execute(select(User).where(User.username == USER))).scalar_one()
                u.password_hash = None
                await db.commit()
        self.run_async(_go())
        self.assertEqual(self.client.post("/api/v1/auth/oidc/start", json={"purpose": "link", "password": "x"}).status_code, 409)

    def test_link_start_rate_limited(self):
        self.setup_signin()
        self.make_user()
        self.pw_login(self.client)
        codes = [self.client.post("/api/v1/auth/oidc/start", json={"purpose": "link", "password": "bad"}).status_code for _ in range(7)]
        self.assertEqual(codes[:5], [400] * 5)
        self.assertEqual(codes[-1], 429)


class TestCallback(Base):
    def setUp(self):
        super().setUp()
        self.setup_signin()

    def test_state_mismatch_refused(self):
        p = self.start()
        r = self.callback(p, state="not-the-state")
        self.assertEqual(r.status_code, 303)
        self.assertEqual(r.headers["location"], "/#oidc-state")
        self.assertEqual([c for c in self.idp.calls if c.url.path == "/token"], [])  # no code trade

    def test_no_flow_cookie_refused(self):
        p = self.start()
        r = self.callback(p, client=self.other_client)  # another browser
        self.assertEqual(r.headers["location"], "/#oidc-state")

    def test_flow_is_single_use(self):
        p = self.start()
        self.assertEqual(self.callback(p).headers["location"], "/#oidc-done")
        self.assertEqual(self.callback(p).headers["location"], "/#oidc-state")

    def test_tampered_or_expired_flow_cookie_refused(self):
        p = self.start()
        self.client.cookies.set("oidc_flow", "garbage", path="/api/v1/auth/oidc")
        self.assertEqual(self.callback(p).headers["location"], "/#oidc-state")
        cookie = svc.make_flow_cookie(p["state"], p["nonce"], "v", "https://x/cb", "login", None, ISSUER)
        with patch("media_manager.web.services.oidc_signin.time.time", return_value=time.time() + 3600):
            self.assertIsNone(svc.read_flow_cookie(cookie))

    def test_provider_error_is_denied(self):
        p = self.start()
        r = self.client.get("/api/v1/auth/oidc/callback", params={"error": "access_denied", "state": p["state"]}, follow_redirects=False)
        self.assertEqual(r.headers["location"], "/#oidc-denied")

    def test_missing_nonce_refused(self):
        p = self.start()
        r = self.callback(p, token=make_token(None))
        self.assertEqual(r.headers["location"], "/#oidc-token")

    def test_wrong_nonce_refused(self):
        p = self.start()
        r = self.callback(p, token=make_token("some-other-nonce"))
        self.assertEqual(r.headers["location"], "/#oidc-token")

    def test_wrong_signature_refused(self):
        p = self.start()
        r = self.callback(p, token=make_token(p["nonce"], key=OTHER_RSA_KEY))
        self.assertEqual(r.headers["location"], "/#oidc-token")

    def test_alg_none_refused(self):
        p = self.start()
        t = jwt.encode({"iss": ISSUER, "aud": CLIENT_ID, "sub": SUB, "exp": int(time.time()) + 300, "nonce": p["nonce"]},
                       None, algorithm="none", headers={"kid": "k1"})
        self.assertEqual(self.callback(p, token=t).headers["location"], "/#oidc-token")

    def test_hmac_with_public_key_confusion_refused(self):
        p = self.start()
        t = jwt.encode({"iss": ISSUER, "aud": CLIENT_ID, "sub": SUB, "exp": int(time.time()) + 300, "nonce": p["nonce"]},
                       "any-shared-secret", algorithm="HS256", headers={"kid": "k1"})
        self.assertEqual(self.callback(p, token=t).headers["location"], "/#oidc-token")

    def test_wrong_audience_refused(self):
        p = self.start()
        self.assertEqual(self.callback(p, token=make_token(p["nonce"], aud="someone-else")).headers["location"], "/#oidc-token")

    def test_multi_audience_needs_matching_azp(self):
        p = self.start()
        t = make_token(p["nonce"], aud=[CLIENT_ID, "other"])
        self.assertEqual(self.callback(p, token=t).headers["location"], "/#oidc-token")
        p = self.start()
        t = make_token(p["nonce"], aud=[CLIENT_ID, "other"], azp=CLIENT_ID)
        self.assertEqual(self.callback(p, token=t).headers["location"], "/#oidc-done")

    def test_wrong_issuer_refused(self):
        p = self.start()
        self.assertEqual(self.callback(p, token=make_token(p["nonce"], iss="https://evil.example.test")).headers["location"], "/#oidc-token")

    def test_expired_token_refused(self):
        p = self.start()
        self.assertEqual(self.callback(p, token=make_token(p["nonce"], exp=int(time.time()) - 3600)).headers["location"], "/#oidc-token")

    def test_missing_exp_or_sub_refused(self):
        p = self.start()
        self.assertEqual(self.callback(p, token=make_token(p["nonce"], exp=None)).headers["location"], "/#oidc-token")
        p = self.start()
        self.assertEqual(self.callback(p, token=make_token(p["nonce"], sub=None)).headers["location"], "/#oidc-token")
        p = self.start()
        self.assertEqual(self.callback(p, token=make_token(p["nonce"], sub="x" * 200)).headers["location"], "/#oidc-token")

    def test_unknown_key_id_refused(self):
        p = self.start()
        self.assertEqual(self.callback(p, token=make_token(p["nonce"], kid="nope")).headers["location"], "/#oidc-token")

    def test_garbage_token_refused(self):
        p = self.start()
        self.assertEqual(self.callback(p, token="not.a.jwt").headers["location"], "/#oidc-token")

    def test_es256_token_accepted(self):
        p = self.start()
        t = make_token(p["nonce"], key=EC_KEY, alg="ES256", kid="k2")
        self.assertEqual(self.callback(p, token=t).headers["location"], "/#oidc-done")

    def test_key_with_wrong_type_for_alg_not_used(self):
        self.idp.jwks = {"keys": [jwk_of(EC_KEY, "k1", "ES256")]}
        p = self.start()
        self.assertEqual(self.callback(p, token=make_token(p["nonce"])).headers["location"], "/#oidc-token")

    def test_rotated_key_triggers_one_refetch(self):
        p = self.start()
        self.assertEqual(self.callback(p).headers["location"], "/#oidc-done")  # caches the JWKS
        self.idp.jwks = {"keys": [jwk_of(OTHER_RSA_KEY, "k9", "RS256")]}
        for k, v in list(oidc_lib._cache.items()):  # pretend the cached copy is old enough to refetch
            oidc_lib._cache[k] = (v[0] - 3600, v[1]) if k.startswith("jwks:") else v
        p = self.start()
        t = make_token(p["nonce"], key=OTHER_RSA_KEY, kid="k9")
        self.assertEqual(self.callback(p, token=t).headers["location"], "/#oidc-done")

    def test_unknown_key_does_not_refetch_every_time(self):
        p = self.start()
        self.callback(p)
        before = len([c for c in self.idp.calls if c.url.path == "/jwks"])
        p = self.start()
        self.callback(p, token=make_token(p["nonce"], kid="nope"))
        after = len([c for c in self.idp.calls if c.url.path == "/jwks"])
        self.assertEqual(before, after)

    def test_token_request_carries_pkce_verifier_and_secret_in_body_only(self):
        p = self.start()
        self.callback(p)
        req = [c for c in self.idp.calls if c.url.path == "/token"][0]
        body = parse_qs(req.content.decode())
        self.assertEqual(body["grant_type"], ["authorization_code"])
        self.assertEqual(body["code"], ["auth-code"])
        self.assertTrue(body["code_verifier"][0])
        self.assertEqual(body["client_secret"], [CLIENT_SECRET])
        self.assertNotIn(CLIENT_SECRET, str(req.url))

    def test_client_secret_basic_when_provider_only_supports_it(self):
        self.idp.discovery["token_endpoint_auth_methods_supported"] = ["client_secret_basic"]
        p = self.start()
        self.callback(p)
        req = [c for c in self.idp.calls if c.url.path == "/token"][0]
        self.assertTrue(req.headers["authorization"].startswith("Basic "))
        self.assertNotIn("client_secret", req.content.decode())

    def test_redirect_from_token_endpoint_refused(self):
        p = self.start()
        self.idp.redirect_on = "token"
        r = self.callback(p)
        self.assertEqual(r.headers["location"], "/#oidc-unavailable")
        self.assertEqual([c for c in self.idp.calls if "internal.example.test" in str(c.url)], [])

    def test_redirect_from_jwks_refused(self):
        p = self.start()
        self.idp.redirect_on = "jwks"
        self.assertEqual(self.callback(p).headers["location"], "/#oidc-unavailable")
        self.assertEqual([c for c in self.idp.calls if "internal.example.test" in str(c.url)], [])

    def test_missing_id_token_is_unavailable(self):
        p = self.start()
        self.idp.id_token = None
        r = self.client.get("/api/v1/auth/oidc/callback", params={"code": "c", "state": p["state"]}, follow_redirects=False)
        self.assertEqual(r.headers["location"], "/#oidc-unavailable")

    def test_issuer_changed_mid_flow_refused(self):
        p = self.start()
        async def _go():
            async with AsyncSessionLocal() as db:
                cfg = await svc.config_row(db)
                cfg.api_url = "https://other-idp.example.test"
                await db.commit()
        self.run_async(_go())
        self.assertEqual(self.callback(p).headers["location"], "/#oidc-state")

    def test_off_after_start_is_unavailable(self):
        p = self.start()
        self.set_policy(oidc_signin_enabled=False)
        self.assertEqual(self.callback(p).headers["location"], "/#oidc-unavailable")

    def test_callback_rate_limited(self):
        codes = [self.client.get("/api/v1/auth/oidc/callback", follow_redirects=False).status_code for _ in range(62)]
        self.assertEqual(codes[-1], 429)


class TestLogin(Base):
    def setUp(self):
        super().setUp()
        self.setup_signin()

    def test_unlinked_subject_refused_under_default_policy(self):
        r = self.full_login()
        self.assertEqual(r.status_code, 403)
        self.assertIn("No portal account is linked", r.json()["detail"])
        self.assertIsNone(self.get_user("oidcdan"))

    def test_never_matched_by_email_or_username(self):
        self.make_user("oidcdan", email="oidcdan@example.com")  # same name as preferred_username
        r = self.full_login(token_kw={"email": "oidcdan@example.com", "email_verified": True})
        self.assertEqual(r.status_code, 403)
        self.assertIsNone(self.get_user("oidcdan").auth_provider)

    def test_linked_subject_signs_in(self):
        self.make_user()
        self.link()
        r = self.full_login()
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["status"], "success")
        self.assertEqual(body["user"]["username"], USER)
        self.assertEqual(self.client.get("/api/v1/auth/me").json()["user"]["username"], USER)
        self.assertNotIn(CLIENT_SECRET, r.text)
        self.assertNotIn("ACCESS-TOKEN", r.text)

    def test_result_cookie_is_single_use(self):
        self.make_user()
        self.link()
        self.assertEqual(self.full_login().status_code, 200)
        self.assertEqual(self.complete().status_code, 400)

    def test_complete_without_callback_refused(self):
        self.assertEqual(self.complete().status_code, 400)

    def test_complete_when_provider_turned_off(self):
        self.make_user()
        self.link()
        params = self.start()
        self.callback(params)
        self.set_policy(oidc_signin_enabled=False)
        self.assertEqual(self.complete().status_code, 404)

    def test_link_from_one_issuer_does_not_sign_in_under_another(self):
        self.make_user()
        self.link(iss="https://old-idp.example.test")
        r = self.full_login()
        self.assertEqual(r.status_code, 403)
        self.assertIn("different provider", r.json()["detail"])
        self.assertIsNone(self.client.get("/api/v1/auth/me").json()["user"])

    def test_link_without_recorded_issuer_does_not_sign_in(self):
        self.make_user()
        self.link(iss=None)
        self.assertEqual(self.full_login().status_code, 403)

    def test_issuer_mismatch_never_auto_creates(self):
        self.set_policy(oidc_signin_mode="auto_create")
        self.make_user()
        self.link(iss="https://old-idp.example.test")
        self.assertEqual(self.full_login().status_code, 403)
        self.assertIsNone(self.get_user("oidcdan"))

    def test_disabled_account_refused(self):
        self.make_user(is_active=False)
        self.link()
        self.assertEqual(self.full_login().status_code, 403)

    def test_auto_create_makes_a_requester_without_email(self):
        self.set_policy(oidc_signin_mode="auto_create")
        r = self.full_login(token_kw={"email": "someone@example.com", "email_verified": True})
        self.assertEqual(r.status_code, 200, r.text)
        u = self.get_user("oidcdan")
        self.assertEqual((u.role, u.auth_provider, u.external_id), ("user", "oidc", SUB))
        self.assertEqual(u.external_server_id, svc.issuer_hash(ISSUER))
        self.assertIsNone(u.email)
        self.assertIsNone(u.password_hash)

    def test_auto_create_never_reuses_a_taken_username(self):
        self.set_policy(oidc_signin_mode="auto_create")
        self.make_user("oidcdan")
        self.assertEqual(self.full_login().status_code, 200)
        self.assertEqual(self.get_user("oidcdan-2").external_id, SUB)
        self.assertIsNone(self.get_user("oidcdan").auth_provider)

    def test_totp_user_is_challenged(self):
        self.make_user(totp_enabled=True, totp_secret_enc=totp.encrypt_secret("JBSWY3DPEHPK3PXP"))
        self.link()
        r = self.full_login()
        self.assertEqual(r.json()["status"], "requires_2fa")
        self.assertEqual(r.json()["two_factor_method"], "totp")
        self.assertIsNone(self.client.get("/api/v1/auth/me").json()["user"])
        self.assertNotIn("access_token", r.json())

    def test_email_2fa_user_is_challenged_even_without_external_setting(self):
        self.make_user(two_factor_enabled=True, two_factor_method="email")
        self.link()
        with patch("media_manager.web.services.email.send_email_notification"):
            r = self.full_login()
        self.assertEqual(r.json()["status"], "requires_2fa")
        self.assertIsNone(self.client.get("/api/v1/auth/me").json()["user"])

    def test_second_factor_challenge_is_the_gate(self):
        self.make_user()
        self.link()
        with patch.object(auth_module, "second_factor_challenge", return_value={"status": "requires_2fa", "temp_token": "t"}) as m:
            r = self.full_login()
        m.assert_called_once()
        self.assertEqual(r.json()["status"], "requires_2fa")

    def test_require_totp_for_external_refuses_users_with_no_second_factor(self):
        self.set_policy(require_totp_for_external=True)
        self.make_user()
        self.link()
        r = self.full_login()
        self.assertEqual(r.status_code, 403)
        self.assertIsNone(self.client.get("/api/v1/auth/me").json()["user"])


class TestLink(Base):
    def setUp(self):
        super().setUp()
        self.setup_signin()
        self.make_user()
        self.make_user(OTHER)
        self.pw_login(self.client)

    def do_link(self, client=None, sub=SUB, **kw):
        c = client or self.client
        params = self.start(c, purpose="link", password=PASSWORD)
        self.callback(params, token=make_token(params["nonce"], sub=sub), client=c)
        return self.complete(c)

    def test_link_then_sign_in(self):
        r = self.do_link()
        self.assertEqual(r.json(), {"status": "linked", "auth_provider": "oidc"})
        u = self.get_user()
        self.assertEqual((u.auth_provider, u.external_id, u.external_server_id), ("oidc", SUB, svc.issuer_hash(ISSUER)))
        fresh = TestClient(app)
        self.assertEqual(self.full_login(client=fresh).status_code, 200)

    def test_second_user_cannot_link_another_users_subject(self):
        self.assertEqual(self.do_link().status_code, 200)
        c2 = TestClient(app)
        self.pw_login(c2, OTHER)
        r = self.do_link(client=c2)
        self.assertEqual(r.status_code, 409)
        self.assertIsNone(self.get_user(OTHER).auth_provider)

    def test_cannot_swap_to_a_different_subject_without_unlinking(self):
        self.assertEqual(self.do_link().status_code, 200)
        self.assertEqual(self.do_link(sub="another-subject").status_code, 409)
        self.assertEqual(self.get_user().external_id, SUB)

    def test_link_commit_race_is_a_409(self):
        from fastapi import HTTPException
        from sqlalchemy.ext.asyncio import AsyncSession
        from media_manager.web.api import oidc_signin as api

        async def go():
            async with AsyncSessionLocal() as db:
                u = (await db.execute(select(User).where(User.username == USER))).scalar_one()
                with patch.object(AsyncSession, "commit", side_effect=RuntimeError("unique violation")):
                    with self.assertRaises(HTTPException) as cm:
                        await api._link(db, u, {"sub": SUB, "iss": svc.issuer_hash(ISSUER)})
                self.assertEqual(cm.exception.status_code, 409)
        self.run_async(go())

    def test_cannot_link_over_another_provider(self):
        async def _go():
            async with AsyncSessionLocal() as db:
                u = (await db.execute(select(User).where(User.username == USER))).scalar_one()
                u.auth_provider, u.external_id = "plex", "42"
                await db.commit()
        self.run_async(_go())
        self.assertEqual(self.do_link().status_code, 409)

    def test_link_completed_by_a_different_session_refused(self):
        params = self.start(self.client, purpose="link", password=PASSWORD)
        self.callback(params, token=make_token(params["nonce"]))
        stolen = self.client.cookies.get("oidc_result", path="/api/v1/auth/oidc")
        c2 = TestClient(app)
        self.pw_login(c2, OTHER)
        c2.cookies.set("oidc_result", stolen, path="/api/v1/auth/oidc")
        self.assertEqual(self.complete(c2).status_code, 403)
        self.assertIsNone(self.get_user(OTHER).auth_provider)

    def test_link_needs_a_session_at_completion(self):
        params = self.start(self.client, purpose="link", password=PASSWORD)
        self.callback(params, token=make_token(params["nonce"]))
        anon = TestClient(app)
        anon.cookies.set("oidc_result", self.client.cookies.get("oidc_result", path="/api/v1/auth/oidc"), path="/api/v1/auth/oidc")
        self.assertEqual(self.complete(anon).status_code, 403)

    def test_unlink_needs_password(self):
        self.do_link()
        self.assertEqual(self.client.request("DELETE", "/api/v1/auth/oidc/link", json={"password": "wrong"}).status_code, 400)
        r = self.client.request("DELETE", "/api/v1/auth/oidc/link", json={"password": PASSWORD})
        self.assertEqual(r.json(), {"status": "unlinked"})
        u = self.get_user()
        self.assertEqual((u.auth_provider, u.external_id, u.external_server_id), (None, None, None))

    def test_unlink_when_not_linked_is_404(self):
        self.assertEqual(self.client.request("DELETE", "/api/v1/auth/oidc/link", json={"password": PASSWORD}).status_code, 404)

    def test_unlink_refused_without_a_password(self):
        async def _go():
            async with AsyncSessionLocal() as db:
                u = (await db.execute(select(User).where(User.username == USER))).scalar_one()
                u.auth_provider, u.external_id, u.password_hash = "oidc", SUB, None
                await db.commit()
        self.run_async(_go())
        r = self.client.request("DELETE", "/api/v1/auth/oidc/link", json={"password": "x"})
        self.assertEqual(r.status_code, 409)

    def test_unlink_rate_limited(self):
        codes = [self.client.request("DELETE", "/api/v1/auth/oidc/link", json={"password": "x"}).status_code for _ in range(7)]
        self.assertEqual(codes[-1], 429)

    def test_admin_can_unlink(self):
        self.do_link()
        self.make_user(ADMIN, role="admin")
        admin = TestClient(app)
        self.pw_login(admin, ADMIN)
        uid = self.get_user().id
        self.assertEqual(admin.delete(f"/api/v1/admin/users/{uid}/oidc-link").status_code, 200)
        self.assertIsNone(self.get_user().auth_provider)
        self.assertEqual(admin.delete(f"/api/v1/admin/users/{uid}/oidc-link").status_code, 404)


class TestAdminSettings(Base):
    def setUp(self):
        super().setUp()
        self.make_user(ADMIN, role="admin")
        self.make_user()
        self.admin = TestClient(app)
        self.pw_login(self.admin, ADMIN)
        self.body = {"issuer": ISSUER, "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET, "display_name": "Authentik",
                     "redirect_uri": REDIRECT_URI}

    def row(self):
        async def _go():
            async with AsyncSessionLocal() as db:
                return await svc.config_row(db)
        return self.run_async(_go())

    def test_admin_only(self):
        self.pw_login(self.client)
        self.assertEqual(self.client.get("/api/v1/admin/oidc").status_code, 403)
        self.assertEqual(self.client.put("/api/v1/admin/oidc", json=self.body).status_code, 403)
        self.assertEqual(TestClient(app).get("/api/v1/admin/oidc").status_code, 401)

    def test_save_encrypts_secret_and_never_returns_it(self):
        r = self.admin.put("/api/v1/admin/oidc", json=self.body)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotIn(CLIENT_SECRET, r.text)
        self.assertTrue(r.json()["has_secret"])
        self.assertEqual(r.json()["redirect_uri"], REDIRECT_URI)
        row = self.row()
        self.assertNotIn(CLIENT_SECRET, row.api_key_encrypted)
        self.assertEqual(svc.decrypt_secret(row.api_key_encrypted), CLIENT_SECRET)
        got = self.admin.get("/api/v1/admin/oidc")
        self.assertNotIn(CLIENT_SECRET, got.text)
        self.assertEqual(got.json()["issuer"], ISSUER)

    def test_secret_not_in_integrations_listing(self):
        self.admin.put("/api/v1/admin/oidc", json=self.body)
        r = self.admin.get("/api/v1/integrations/config")
        self.assertNotIn(CLIENT_SECRET, r.text)
        self.assertNotIn("oidc", [c["service_name"] for c in r.json()["configs"]])

    def test_blank_secret_keeps_stored_one(self):
        self.admin.put("/api/v1/admin/oidc", json=self.body)
        before = self.row().api_key_encrypted
        r = self.admin.put("/api/v1/admin/oidc", json={**self.body, "client_secret": "", "display_name": "Other"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.row().api_key_encrypted, before)

    def test_blank_secret_on_first_save_refused(self):
        self.assertEqual(self.admin.put("/api/v1/admin/oidc", json={**self.body, "client_secret": ""}).status_code, 400)

    def test_http_issuer_refused(self):
        self.assertEqual(self.admin.put("/api/v1/admin/oidc", json={**self.body, "issuer": "http://idp.example.test"}).status_code, 400)
        self.assertEqual(self.admin.put("/api/v1/admin/oidc", json={**self.body, "issuer": "https://idp.example.test?x=1"}).status_code, 400)

    def test_discovery_redirect_refused(self):
        self.idp.redirect_on = "discovery"
        r = self.admin.put("/api/v1/admin/oidc", json=self.body)
        self.assertEqual(r.status_code, 400)
        self.assertIsNone(self.row())
        self.assertEqual([c for c in self.idp.calls if "internal.example.test" in str(c.url)], [])

    def test_discovery_for_another_issuer_refused(self):
        self.idp.discovery["issuer"] = "https://evil.example.test"
        self.assertEqual(self.admin.put("/api/v1/admin/oidc", json=self.body).status_code, 400)

    def test_discovery_with_http_endpoint_refused(self):
        self.idp.discovery["token_endpoint"] = "http://idp.example.test/token"
        self.assertEqual(self.admin.put("/api/v1/admin/oidc", json=self.body).status_code, 400)

    def test_cannot_enable_before_configured(self):
        self.assertEqual(self.admin.put("/api/v1/admin/users/auth-policy", json={"oidc_signin_enabled": True}).status_code, 400)
        self.admin.put("/api/v1/admin/oidc", json=self.body)
        r = self.admin.put("/api/v1/admin/users/auth-policy", json={"oidc_signin_enabled": True, "oidc_signin_mode": "auto_create"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(self.client.get("/api/v1/auth/providers").json()["oidc"])

    def test_secret_never_logged(self):
        with self.assertLogs(level=logging.DEBUG) as logs:
            self.admin.put("/api/v1/admin/oidc", json=self.body)
            self.setup_signin_row()
            p = self.start()
            self.callback(p)
            logging.getLogger("test").info("sentinel")
        self.assertNotIn(CLIENT_SECRET, "\n".join(logs.output))
        self.assertNotIn("ACCESS-TOKEN", "\n".join(logs.output))

    def setup_signin_row(self):
        self.set_policy(oidc_signin_enabled=True)

    def test_display_name_is_sanitised(self):
        self.admin.put("/api/v1/admin/oidc", json={**self.body, "display_name": "<img src=x onerror=1>"})
        self.assertNotIn("<", self.admin.get("/api/v1/admin/oidc").json()["display_name"])
        self.admin.put("/api/v1/admin/oidc", json={**self.body, "display_name": ""})
        self.assertEqual(self.admin.get("/api/v1/admin/oidc").json()["display_name"], "OIDC")

    def test_unusable_secret_means_not_configured(self):
        async def _go():
            async with AsyncSessionLocal() as db:
                db.add(IntegrationConfig(service_name="oidc", api_url=ISSUER, api_key_encrypted="not-fernet",
                                         enabled=True, status="HEALTHY", extra_json=json.dumps({"client_id": CLIENT_ID})))
                await db.commit()
        self.run_async(_go())
        self.set_policy(oidc_signin_enabled=True)
        self.assertFalse(self.client.get("/api/v1/auth/providers").json()["oidc"])


class TestHelpers(unittest.TestCase):
    def test_https_url_checks(self):
        for bad in ("http://a.test", "ftp://a.test", "https://", "https://u:p@a.test", "https://a.test/#x", None, 5):
            self.assertFalse(oidc_lib.is_https_url(bad), bad)
        self.assertTrue(oidc_lib.is_https_url("https://a.test/path"))

    def test_bad_cookie_values(self):
        self.assertIsNone(svc.read_flow_cookie(None))
        self.assertIsNone(svc.read_result_cookie("junk"))
        # a result cookie is not accepted as a flow cookie and vice versa
        self.assertIsNone(svc.read_flow_cookie(svc.make_result_cookie("login", None, "s", ISSUER, "n")))
        self.assertIsNone(svc.read_result_cookie(svc.make_flow_cookie("s", "n", "v", "u", "login", None, ISSUER)))

    def test_https_url_with_bad_port_is_refused(self):
        self.assertFalse(oidc_lib.is_https_url("https://[::1"))

    def test_extra_json_garbage_is_tolerated(self):
        cfg = IntegrationConfig(service_name="oidc", extra_json="{not json")
        self.assertEqual(svc._extra(cfg), {})
        cfg.extra_json = "[1]"
        self.assertEqual(svc._extra(cfg), {})


class TestClientEdges(unittest.TestCase):
    def setUp(self):
        oidc_lib.clear_cache()

    def client(self, handler):
        return oidc_lib.OIDCClient(ISSUER, CLIENT_ID, CLIENT_SECRET,
                                   http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))

    def run_(self, coro):
        return asyncio.new_event_loop().run_until_complete(coro)

    def test_bad_answers_are_errors(self):
        for resp in (httpx.Response(500), httpx.Response(200, content=b"not json"), httpx.Response(200, json=[1]),
                     httpx.Response(200, content=b"{" + b" " * (300 * 1024) + b"}")):
            oidc_lib.clear_cache()
            with self.assertRaises(oidc_lib.OIDCError):
                self.run_(self.client(lambda r, resp=resp: resp).discovery())

    def test_transport_error_is_an_error_without_details(self):
        def boom(request):
            raise httpx.ConnectError("secret detail " + CLIENT_SECRET)
        with self.assertRaises(oidc_lib.OIDCError) as cm:
            self.run_(self.client(boom).discovery())
        self.assertNotIn(CLIENT_SECRET, str(cm.exception))

    def test_non_https_endpoint_never_requested(self):
        called = []
        c = self.client(lambda r: called.append(r) or httpx.Response(200, json={}))
        with self.assertRaises(oidc_lib.OIDCError):
            self.run_(c._request("GET", "http://idp.example.test/x"))
        self.assertEqual(called, [])

    def test_jwks_without_keys_refused(self):
        idp = Idp()
        idp.jwks = {"nokeys": []}
        c = self.client(idp.handler)
        with self.assertRaises(oidc_lib.OIDCError):
            self.run_(c.verify_id_token(make_token("n"), "n"))

    def test_token_without_kid_needs_a_single_key(self):
        idp = Idp()
        c = self.client(idp.handler)
        t = jwt.encode({"iss": ISSUER, "aud": CLIENT_ID, "sub": "s", "exp": int(time.time()) + 60, "nonce": "n"}, RSA_KEY, algorithm="RS256")
        with self.assertRaises(oidc_lib.OIDCTokenInvalid):
            self.run_(c.verify_id_token(t, "n"))  # two keys published, no kid to choose
        oidc_lib.clear_cache()
        idp.jwks = {"keys": [jwk_of(RSA_KEY, "only", "RS256")]}
        self.assertEqual(self.run_(self.client(idp.handler).verify_id_token(t, "n"))["sub"], "s")

    def test_signing_use_and_alg_filters(self):
        k = jwk_of(RSA_KEY, "k1", "RS256")
        self.assertIsNone(oidc_lib.OIDCClient._pick_key({"keys": [dict(k, use="enc")]}, "k1", "RS256"))
        self.assertIsNone(oidc_lib.OIDCClient._pick_key({"keys": [dict(k, alg="RS512")]}, "k1", "RS256"))
        self.assertIsNone(oidc_lib.OIDCClient._pick_key({"keys": [dict(k, n="!!")]}, "k1", "RS256"))

    def test_no_shared_client_uses_a_fresh_one(self):
        # without a pooled client the base class builds its own; it must still refuse a non-https URL
        c = oidc_lib.OIDCClient(ISSUER, CLIENT_ID, CLIENT_SECRET)
        with self.assertRaises(oidc_lib.OIDCError):
            self.run_(c._request("GET", "http://x.test"))
