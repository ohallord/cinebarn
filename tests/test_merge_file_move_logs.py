import importlib.util
import os
import sqlite3
import tempfile
import unittest

_P = os.path.join(os.path.dirname(__file__), "..", "ops", "shared-db", "merge_file_move_logs.py")
# The ops/ script is homelab-only and not in the public snapshot; skip there.
HAVE_SCRIPT = os.path.exists(_P)
if HAVE_SCRIPT:
    _spec = importlib.util.spec_from_file_location("merge_file_move_logs", _P)
    mod = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(mod)

DDL = ("CREATE TABLE file_move_logs (id VARCHAR(36) PRIMARY KEY, source_path TEXT, destination_path TEXT, "
       "media_title TEXT, quality_before INT, quality_after INT, copy_verified BOOL, status TEXT, "
       "error_message TEXT, moved_at DATETIME)")


def _db(path, ids):
    con = sqlite3.connect(path)
    con.execute(DDL)
    con.executemany("INSERT INTO file_move_logs VALUES (?, 's', 'd', 't', 1, 2, 1, 'ok', NULL, '2026-01-01')",
                    [(i,) for i in ids])
    con.commit()
    con.close()


@unittest.skipUnless(HAVE_SCRIPT, "ops/shared-db is not published")
class TestMergeFileMoveLogs(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp(prefix="mm_merge_")
        self.src, self.dst = os.path.join(d, "src.db"), os.path.join(d, "dst.db")
        _db(self.src, ["a", "b", "c"])
        _db(self.dst, ["b", "z"])

    def _count(self, p):
        return sqlite3.connect(p).execute("SELECT COUNT(*) FROM file_move_logs").fetchone()[0]

    def test_dry_run_writes_nothing(self):
        self.assertEqual(mod.merge(self.src, self.dst), (3, 2, 2, 0))
        self.assertEqual(self._count(self.dst), 2)

    def test_apply_inserts_only_missing_and_is_idempotent(self):
        self.assertEqual(mod.merge(self.src, self.dst, apply=True), (3, 2, 2, 2))
        self.assertEqual(self._count(self.dst), 4)
        self.assertEqual(mod.merge(self.src, self.dst, apply=True)[2:], (0, 0))
        self.assertEqual(self._count(self.src), 3)

    def test_main_reports_mode(self):
        self.assertEqual(mod.main([self.src, self.dst]), 0)
        self.assertEqual(self._count(self.dst), 2)
        self.assertEqual(mod.main([self.src, self.dst, "--apply"]), 0)
        self.assertEqual(self._count(self.dst), 4)


if __name__ == "__main__":
    unittest.main()
