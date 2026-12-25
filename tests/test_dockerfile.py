"""A new named volume copies the image directory's ownership; /config must be appuser's."""
import os
import unittest

DOCKERFILE = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "Dockerfile"))


class TestDockerfileConfigDir(unittest.TestCase):
    def test_config_dir_created_and_owned_before_user_switch(self):
        with open(DOCKERFILE, encoding="utf-8") as fh:
            before_user = fh.read().split("\nUSER appuser")[0]
        self.assertRegex(before_user, r"mkdir -p /config\b")
        self.assertRegex(before_user, r"chown -R appuser:appuser [^\n]*/config\b")


if __name__ == "__main__":
    unittest.main()
