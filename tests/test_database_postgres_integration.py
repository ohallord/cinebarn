"""Two portal pods starting at once against one real Postgres (throwaway local instance)."""
import os
import subprocess
import sys
import unittest

from tests.pg_fixture import LocalPostgres, requires_postgres

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INIT = "from media_manager.database import init_db_schema_sync; init_db_schema_sync()"
CHECK = (
    "import asyncio\n"
    "from sqlalchemy import inspect\n"
    "from media_manager.database import sync_engine, init_db_schema\n"
    "asyncio.run(init_db_schema())\n"
    "i = inspect(sync_engine)\n"
    "assert 'auth_challenges' in i.get_table_names()\n"
    "cols = {c['name'] for c in i.get_columns('users')}\n"
    "assert {'two_factor_enabled', 'token_version', 'permissions', 'last_login_at'} <= cols, cols\n"
    "print('ok')\n"
)


@requires_postgres
class TestConcurrentSchemaInit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pg = LocalPostgres()

    @classmethod
    def tearDownClass(cls):
        cls.pg.stop()

    def _env(self):
        return dict(os.environ, USE_POSTGRES="true", POSTGRES_URI=self.pg.uri, SYNC_POSTGRES_URI=self.pg.sync_uri,
                    JWT_SECRET="x" * 32, WATCHER_HEARTBEAT_HTTP="0", PYTHONPATH=ROOT)

    def _spawn(self, code):
        return subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, env=self._env(),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def test_four_pods_initialise_together_then_again(self):
        procs = [self._spawn(INIT) for _ in range(4)]
        for p in procs:
            out, err = p.communicate(timeout=120)
            self.assertEqual(p.returncode, 0, err[-800:])
        # A later start against the migrated database is a no-op, via the async startup path too.
        p = self._spawn(CHECK)
        out, err = p.communicate(timeout=120)
        self.assertEqual(p.returncode, 0, err[-800:])
        self.assertIn("ok", out)

    def test_old_database_missing_late_columns_is_upgraded(self):
        p = self._spawn(INIT)
        p.communicate(timeout=120)
        drop = ("from sqlalchemy import text\nfrom media_manager.database import sync_engine\n"
                "with sync_engine.begin() as c:\n"
                "    c.execute(text('ALTER TABLE users DROP COLUMN token_version'))\n"
                "    c.execute(text('ALTER TABLE users DROP COLUMN last_login_at'))\n")
        d = self._spawn(drop)
        _, err = d.communicate(timeout=60)
        self.assertEqual(d.returncode, 0, err[-800:])
        procs = [self._spawn(INIT), self._spawn(CHECK)]
        for p in procs:
            _, err = p.communicate(timeout=120)
            self.assertEqual(p.returncode, 0, err[-800:])


if __name__ == "__main__":
    unittest.main()
