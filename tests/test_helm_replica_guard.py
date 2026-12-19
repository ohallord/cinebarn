import shutil
import subprocess
import unittest

CHART = "k8s/helm"


def _render(*sets, jwt=True):
    args = ["helm", "template", "t", CHART]
    if jwt:
        args += ["--set", "secrets.JWT_SECRET=x"]
    for s in sets:
        args += ["--set-string" if ("USE_POSTGRES" in s or "POSTGRES_URI" in s) else "--set", s]
    return subprocess.run(args, capture_output=True, text=True)


@unittest.skipUnless(shutil.which("helm"), "helm not installed - chart guard test skipped")
class TestReplicaGuard(unittest.TestCase):
    def test_default_is_one_replica(self):
        r = _render()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("replicas: 1", r.stdout)

    def test_two_replicas_on_sqlite_fail_to_render(self):
        r = _render("replicaCount=2")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("USE_POSTGRES", r.stderr)

    def test_two_replicas_on_postgres_render(self):
        r = _render("replicaCount=2", "env.USE_POSTGRES=true", "secrets.POSTGRES_URI=postgresql+asyncpg://x")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("replicas: 2", r.stdout)

    def test_app_truthy_spellings_are_accepted(self):
        for value in ("1", "yes", "TRUE"):
            r = _render("replicaCount=2", f"env.USE_POSTGRES={value}", "secrets.POSTGRES_URI=postgresql+asyncpg://x")
            self.assertEqual(r.returncode, 0, f"{value}: {r.stderr}")

    def test_non_truthy_values_are_refused(self):
        for value in ("false", "0", "no", "on"):
            r = _render("replicaCount=2", f"env.USE_POSTGRES={value}", "secrets.POSTGRES_URI=postgresql+asyncpg://x")
            self.assertNotEqual(r.returncode, 0, value)

    def test_replicas_need_jwt_secret_and_postgres_uri(self):
        r = _render("replicaCount=2", "env.USE_POSTGRES=true", "secrets.POSTGRES_URI=postgresql+asyncpg://x", jwt=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("JWT_SECRET", r.stderr)
        r = _render("replicaCount=2", "env.USE_POSTGRES=true")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("POSTGRES_URI", r.stderr)


if __name__ == "__main__":
    unittest.main()
