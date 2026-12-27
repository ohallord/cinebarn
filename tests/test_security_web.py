"""Response headers, hidden API docs, redirect credential stripping and build hardening."""
import asyncio
import unittest

import httpx
from fastapi.testclient import TestClient

from media_manager.web.app import app


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


class TestHeaders(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def test_security_headers(self):
        headers = self.client.get("/api/v1/version").headers
        self.assertEqual(headers["x-content-type-options"], "nosniff")
        self.assertEqual(headers["referrer-policy"], "same-origin")
        for directive in ("frame-ancestors 'none'", "object-src 'none'", "base-uri 'self'"):
            self.assertIn(directive, headers["content-security-policy"])
        self.assertNotIn("strict-transport-security", headers)

    def test_portal_asks_not_to_be_indexed(self):
        # A tunnelled portal is reachable from the internet; searches should
        # find the docs site, not someone's sign-in page.
        for path in ("/", "/api/v1/version"):
            self.assertEqual(self.client.get(path).headers["x-robots-tag"], "noindex, nofollow", path)

    def test_hsts_only_over_https(self):
        headers = self.client.get("/api/v1/version", headers={"X-Forwarded-Proto": "https"}).headers
        self.assertIn("max-age=", headers["strict-transport-security"])

    def test_api_docs_are_off(self):
        for path in ("/docs", "/redoc", "/openapi.json"):
            self.assertEqual(self.client.get(path).status_code, 404, path)


class TestRedirectCredentials(unittest.TestCase):
    def follow(self, location, start="http://arr.local/api"):
        from media_manager.integrations.base import CredentialSafeAsyncClient
        seen = []

        def handler(request):
            seen.append(request)
            if len(seen) == 1:
                return httpx.Response(302, headers={"Location": location})
            return httpx.Response(200)

        async def go():
            async with CredentialSafeAsyncClient(transport=httpx.MockTransport(handler),
                                                 follow_redirects=True) as client:
                await client.get(start, headers={
                    "X-Api-Key": "k", "X-Plex-Token": "p", "X-Emby-Token": "e"})
        asyncio.run(go())
        return [h for h in ("x-api-key", "x-plex-token", "x-emby-token") if h in seen[1].headers]

    def test_stripped_for_another_host(self):
        self.assertEqual(self.follow("http://evil.example/api"), [])

    def test_kept_for_the_same_host(self):
        self.assertEqual(len(self.follow("http://arr.local/other")), 3)
        self.assertEqual(len(self.follow("https://arr.local/api")), 3)

    def test_stripped_for_another_port_or_a_downgrade(self):
        self.assertEqual(self.follow("http://arr.local:9999/api"), [])
        self.assertEqual(self.follow("https://arr.local:9999/api"), [])
        self.assertEqual(self.follow("http://arr.local/api", start="https://arr.local/api"), [])

    def test_the_shared_client_uses_it(self):
        self.assertIn("CredentialSafeAsyncClient(", _read("media_manager/web/app.py"))


class TestBuildHardening(unittest.TestCase):
    def test_dockerignore_excludes_secrets_and_databases(self):
        lines = _read(".dockerignore").split()
        for pattern in ("**/*.db", "**/*.db-*", "**/.env", "**/.jwt_secret"):
            self.assertIn(pattern, lines)

    def test_helm_drops_privileges(self):
        text = _read("k8s/helm/templates/deployment.yaml")
        self.assertIn("allowPrivilegeEscalation: false", text)
        self.assertIn('drop: ["ALL"]', text)


if __name__ == "__main__":
    unittest.main()
