import os
import shutil
import stat
import subprocess
import tempfile
import unittest

INSTALL = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "install.sh"))


class TestInstallScriptDbPath(unittest.TestCase):
    """install.sh writes the watcher unit; MM_DB_PATH must reach it as DB_PATH."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mm_install_")
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        # sudo runs the command unprivileged; systemctl is a no-op.
        for name, body in (("sudo", 'exec "$@"\n'), ("systemctl", "exit 0\n")):
            path = os.path.join(self.bin, name)
            with open(path, "w") as fh:
                fh.write("#!/bin/sh\n" + body)
            os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        self.unit = os.path.join(self.tmp, "watcher.service")
        self.envfile = os.path.join(self.tmp, "watcher.env")

    def _install(self, **extra):
        env = {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}",
               "MM_UNIT_FILE": self.unit, "MM_ENV_FILE": self.envfile}
        env.pop("MM_DB_PATH", None)
        env.update(extra)
        res = subprocess.run(["bash", INSTALL], env=env, capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        with open(self.unit) as fh:
            return fh.read()

    def test_db_path_written_to_unit(self):
        unit = self._install(MM_DB_PATH="/srv/shared/media.db")
        self.assertIn("Environment=DB_PATH=/srv/shared/media.db\n", unit)

    def test_no_db_path_by_default(self):
        self.assertNotIn("DB_PATH", self._install())

    def test_relative_db_path_rejected(self):
        env = {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}",
               "MM_UNIT_FILE": self.unit, "MM_ENV_FILE": self.envfile,
               "MM_DB_PATH": "rel/media.db"}
        res = subprocess.run(["bash", INSTALL], env=env, capture_output=True, text=True)
        self.assertNotEqual(res.returncode, 0)
        self.assertFalse(os.path.exists(self.unit))


class TestInstallScriptPython(unittest.TestCase):
    """The unit must run under the repo venv (system python lacks the deps)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mm_install_py_")
        self.proj = os.path.join(self.tmp, "proj")
        os.makedirs(os.path.join(self.proj, "media_manager"))
        shutil.copy(INSTALL, os.path.join(self.proj, "install.sh"))
        open(os.path.join(self.proj, "main.py"), "w").close()
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        for name, body in (("sudo", 'exec "$@"\n'), ("systemctl", "exit 0\n")):
            path = os.path.join(self.bin, name)
            with open(path, "w") as fh:
                fh.write("#!/bin/sh\n" + body)
            os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        self.unit = os.path.join(self.tmp, "watcher.service")

    def _install(self, **extra):
        env = {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}",
               "MM_UNIT_FILE": self.unit,
               "MM_ENV_FILE": os.path.join(self.tmp, "watcher.env")}
        env.pop("MM_PYTHON_BIN", None)
        env.update(extra)
        res = subprocess.run(["bash", os.path.join(self.proj, "install.sh")],
                             env=env, capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        with open(self.unit) as fh:
            return fh.read()

    def _make_venv(self):
        py = os.path.join(self.proj, ".venv", "bin", "python3")
        os.makedirs(os.path.dirname(py))
        with open(py, "w") as fh:
            fh.write("#!/bin/sh\n")
        os.chmod(py, 0o755)
        return py

    def test_uses_repo_venv_when_present(self):
        py = self._make_venv()
        self.assertIn(f"ExecStart={py} main.py watch\n", self._install())

    def test_falls_back_to_path_python(self):
        unit = self._install()
        self.assertRegex(unit, r"ExecStart=/\S*python3 main\.py watch\n")
        self.assertNotIn(f"ExecStart={self.proj}", unit)

    def test_override_wins(self):
        self._make_venv()
        unit = self._install(MM_PYTHON_BIN="/opt/py/bin/python3")
        self.assertIn("ExecStart=/opt/py/bin/python3 main.py watch\n", unit)


if __name__ == "__main__":
    unittest.main()
