"""setup.sh and the getting-started guide `source` .env, so .env.example must survive it."""
import json
import os
import subprocess
import unittest

EXAMPLE = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".env.example"))


class TestEnvExampleSourcing(unittest.TestCase):
    def test_source_directories_is_valid_json_after_source(self):
        res = subprocess.run(
            ["bash", "-c", 'set -a; source "$1"; set +a; printf %s "$SOURCE_DIRECTORIES"', "_", EXAMPLE],
            env={"PATH": os.environ["PATH"]}, capture_output=True, text=True,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        entries = json.loads(res.stdout)
        self.assertEqual({e["type"] for e in entries}, {"movie", "tv"})


if __name__ == "__main__":
    unittest.main()
